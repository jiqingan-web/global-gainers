#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全球涨幅榜 —— 本地小服务器（只用 Python 自带库，无需安装任何东西）
数据：TradingView 选股器（全市场初筛） + Yahoo Finance / Binance 日线（精确计算 N 天涨幅）
"""
import re, subprocess, http.cookiejar, json, os, sys, time, threading, webbrowser, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = 8765
HERE = os.path.dirname(os.path.abspath(__file__))
UA = {"User-Agent": "Mozilla/5.0"}

MARKETS = {
    "us":     {"name": "美股",   "tv": "america",   "ccy": "USD", "ex": ["NASDAQ", "NYSE", "AMEX"]},
    "crypto": {"name": "加密货币", "tv": "coin",     "ccy": "USD", "ex": None},
    "jp":     {"name": "日本股市", "tv": "japan",    "ccy": "JPY", "ex": ["TSE"]},
    "cn":     {"name": "A股",    "tv": "china",     "ccy": "CNY", "ex": ["SSE", "SZSE", "BSE"]},
    "hk":     {"name": "港股",   "tv": "hongkong",  "ccy": "HKD", "ex": ["HKEX"]},
    "kr":     {"name": "韩国股市", "tv": "korea",    "ccy": "KRW", "ex": ["KRX"]},
    "tw":     {"name": "台湾股市", "tv": "taiwan",   "ccy": "TWD", "ex": ["TWSE", "TPEX"]},
}
PERIODS = (30, 90, 120, 180, 365, 730, 1095, 1825)
PERF_COL = {30: "Perf.1M", 90: "Perf.3M", 180: "Perf.6M", 365: "Perf.Y", 1095: "Perf.3Y", 1825: "Perf.5Y"}
FX_FALLBACK = {"USD": 1, "JPY": 155, "CNY": 7.2, "HKD": 7.8, "KRW": 1400, "TWD": 32}

_cache = {}
_lock = threading.Lock()

def cache_get(key, ttl):
    with _lock:
        v = _cache.get(key)
    if v and time.time() - v[0] < ttl:
        return v[1]
    return None

def cache_put(key, val):
    with _lock:
        _cache[key] = (time.time(), val)

def http_json(url, data=None, timeout=15):
    headers = dict(UA)
    if data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    for i in range(3):                      # 网络抖动自动重试
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code < 500 or i == 2:
                raise
        except (urllib.error.URLError, OSError, ValueError):
            if i == 2:
                raise
        time.sleep(1 + i)

# ---------- 汇率（把“最低市值(美元)”换算成本币） ----------
def fx_rate(ccy):
    if ccy == "USD":
        return 1.0
    key = "fx:" + ccy
    v = cache_get(key, 6 * 3600)
    if v:
        return v
    try:
        d = http_json("https://query1.finance.yahoo.com/v8/finance/chart/%s=X?range=5d&interval=1d" % ccy)
        v = float(d["chart"]["result"][0]["meta"]["regularMarketPrice"])
    except Exception:
        v = FX_FALLBACK.get(ccy, 1)
    cache_put(key, v)
    return v

# ---------- TradingView 初筛 ----------
COLS = ["name", "description", "close", "Perf.1M", "Perf.3M", "Perf.6M", "Perf.Y", "Perf.3Y", "Perf.5Y", "exchange", "currency"]
FIN_COLS = ["industry.tr", "sector.tr", "total_revenue_yoy_growth_fq", "net_income_yoy_growth_fq",
            "net_income_fq", "fiscal_period_current", "total_revenue_yoy_growth_ttm", "net_income_yoy_growth_ttm"]
CRYPTO_MIN_CAP = 3e8      # 加密货币：市值至少 3 亿美元
CRYPTO_MIN_VOL = 1e7      # 加密货币：24 小时成交额至少 1000 万美元
CRYPTO_EXCLUDE = {"stablecoins", "asset-backed-stablecoins", "fiat-stablecoins", "algorithmic-stablecoins",
                  "wrapped-tokens", "rehypothecated-crypto", "asset-backed-tokens"}

def tv_scan(mkey, sort_col, min_cap_usd, n, tickers=None):
    m = MARKETS[mkey]
    if mkey == "crypto":
        cols = COLS[:9] + ["exchange", "base_currency", "market_cap_calc", "crypto_common_categories", "24h_vol_cmc"]
        flt = [{"left": "market_cap_calc", "operation": "egreater", "right": max(min_cap_usd, CRYPTO_MIN_CAP)},
               {"left": "24h_vol_cmc", "operation": "egreater", "right": CRYPTO_MIN_VOL},
               {"left": sort_col, "operation": "nempty"}]
    else:
        cols = COLS + ["market_cap_basic"] + FIN_COLS
        flt = [{"left": "type", "operation": "equal", "right": "stock"},
               {"left": "typespecs", "operation": "has", "right": ["common"]},
               {"left": "is_primary", "operation": "equal", "right": True},
               {"left": "exchange", "operation": "in_range", "right": m["ex"]},
               {"left": sort_col, "operation": "nempty"}]
        if min_cap_usd > 0:
            flt.append({"left": "market_cap_basic", "operation": "egreater",
                        "right": min_cap_usd * fx_rate(m["ccy"])})
    if tickers:                                  # 按代码取（筛选条件照常生效）
        flt = [f for f in flt if f.get("operation") != "nempty"]
    body = {"columns": cols, "filter": flt, "range": [0, n if not tickers else len(tickers) + 5],
            "sort": {"sortBy": sort_col, "sortOrder": "desc"}, "options": {"lang": "zh"}}
    if tickers:
        body["symbols"] = {"tickers": tickers}
    d = http_json("https://scanner.tradingview.com/%s/scan" % m["tv"], body)
    out = []
    for row in d.get("data", []):
        r = dict(zip(cols, row["d"]))
        r["tv"] = row["s"]
        desc = r.get("description") or ""
        if "TEMP" in desc.upper().split():   # 港股临时并行交易柜台
            continue
        if mkey == "crypto" and (CRYPTO_EXCLUDE & set(r.get("crypto_common_categories") or [])
                                 or re.search(r"tokeni[sz]ed|xstock|wrapped|staked|bridged|\bgold\b", desc, re.I)):
            continue
        out.append(r)
    return out, d.get("totalCount", 0)

# ---------- 日线历史 ----------
def yahoo_symbol(mkey, r):
    code, ex = r["name"], r.get("exchange")
    if mkey == "us":
        return [code.replace(".", "-")]
    if mkey == "jp":
        return [code + ".T"]
    if mkey == "cn":
        return [code + {"SSE": ".SS", "SZSE": ".SZ", "BSE": ".BJ"}.get(ex, ".SS")]
    if mkey == "hk":
        return [(code.lstrip("0") or "0").zfill(4) + ".HK"]
    if mkey == "kr":
        return [code + ".KS", code + ".KQ"]
    if mkey == "tw":
        return [code + (".TWO" if ex == "TPEX" else ".TW")]
    if mkey == "crypto":
        return [(r.get("base_currency") or code[:-3]) + "-USD"]
    return []

def yahoo_hist(sym):
    d, err = None, None
    now = int(time.time())
    p1 = now - 1860 * 86400                                # 约 5.1 年日线，覆盖 1/2/3/5 年榜单并留周末节假日缓冲
    for i, host in enumerate(("query1", "query2", "query1")):
        try:
            d = http_json("https://%s.finance.yahoo.com/v8/finance/chart/%s?period1=%d&period2=%d&interval=1d"
                          % (host, urllib.parse.quote(sym), p1, now))
            break
        except urllib.error.HTTPError as e:
            err = e
            if e.code == 404:
                raise
            time.sleep((4 if e.code == 429 else 0.6) * (i + 1))   # 被限流要多等（2026-12-19 审核：0.6 秒重试几乎必失败）
    if d is None:
        raise err
    res = d["chart"]["result"][0]
    ts = res.get("timestamp") or []
    cl = res["indicators"]["quote"][0]["close"]
    pts = [(t, c) for t, c in zip(ts, cl) if c is not None]
    meta = res.get("meta", {})
    price, mt = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if price and mt and pts:
        if mt > pts[-1][0] + 20 * 3600:        # 最新成交还没出日线 → 补一根
            pts.append((int(mt), float(price)))
        elif mt >= pts[-1][0]:                 # 当天的日线 → 用最新价
            pts[-1] = (pts[-1][0], float(price))
    return pts

def _close_time(open_ts):
    """加密日线的时间戳是开盘时刻（UTC 0 点），收盘在 24 小时后；当天还没收盘的用现在（2026-12-19 审核：原来起点早算一天）"""
    return min(int(open_ts) + 86399, int(time.time()))


def binance_hist(base):
    # api.binance.com 拒绝美国 IP（GitHub Actions 在美国）→ 用币安官方公开行情镜像 data-api.binance.vision
    # 单次最多 1000 根，向前翻 2 页 ≈ 2000 天（覆盖 5 年 + 缓冲）
    out, end_param = [], ""
    for _ in range(2):
        d = http_json("https://data-api.binance.vision/api/v3/klines?symbol=%sUSDT&interval=1d&limit=1000%s" % (base, end_param))
        if not d:
            break
        out = [(_close_time(k[0] / 1000), float(k[4])) for k in d] + out
        if len(d) < 1000:
            break
        end_param = "&endTime=%d" % (int(d[0][0]) - 1)
    return out


def okx_hist(base):
    out = []
    after = ""
    cutoff = (time.time() - 1860 * 86400) * 1000
    for _ in range(20):                                  # 每次最多 100 根，最多翻 20 页 ≈ 2000 天，够 5 年即停
        d = http_json("https://www.okx.com/api/v5/market/history-candles?instId=%s-USDT&bar=1Dutc&limit=100%s" % (base, after))
        rows = d.get("data") or []
        if not rows:
            break
        out += [(_close_time(int(k[0]) / 1000), float(k[4])) for k in rows]
        if int(rows[-1][0]) <= cutoff:
            break
        after = "&after=%s" % rows[-1][0]
    return sorted(out)


def kraken_hist(base):
    d = http_json("https://api.kraken.com/0/public/OHLC?pair=%sUSD&interval=1440" % base)
    if d.get("error"):
        raise ValueError(d["error"])
    rows = next(v for k, v in d["result"].items() if k != "last")
    return [(_close_time(k[0]), float(k[4])) for k in rows]

def history(mkey, r):
    """→ (pts, 数据源, 状态)。状态：ok / short（有数据但不到 5 根，多半是新股）/ fail（全部数据源都取不到）/ mismatch（价格对不上）。
    2026-12-19 审核后：不再因为"单日 +200%/-75%"整条扔掉（会误杀真实暴涨股），改在算涨幅时和 TradingView 对照；
    加密不再用 Yahoo 兜底极低价币（Yahoo 只有 6 位小数）。"""
    key = "h3:" + r["tv"]
    v = cache_get(key, 600)
    if v is not None:
        return tuple(v)
    tries = []
    if mkey == "crypto":
        base = r.get("base_currency") or r["name"][:-3]
        tries += [("Binance", lambda: binance_hist(base)), ("OKX", lambda: okx_hist(base)), ("Kraken", lambda: kraken_hist(base))]
    for s in yahoo_symbol(mkey, r):
        tries.append(("Yahoo", (lambda s=s: yahoo_hist(s))))
    result, status = ([], None), "fail"
    for src, fn in tries:
        try:
            pts = fn()
        except Exception:
            continue
        pts = [p for p in pts if p[1] and p[1] > 0]
        if mkey == "crypto":
            if src == "Yahoo":
                pts = [(_close_time(t) if t < time.time() - 86400 else t, c) for t, c in pts]
                if pts and min(c for _, c in pts) < 1e-3:
                    status = "imprecise"; continue          # Yahoo 价格只到 6 位小数，极低价币不可信
        if len(pts) < 5:
            status = "short" if status == "fail" and pts else status
            continue
        close = r.get("close")
        if close and abs(pts[-1][1] / close - 1) > 0.3:   # 价格对不上 → 可能不是同一个标的
            status = "mismatch"; continue
        if mkey == "crypto" and result[0] and pts[0][0] >= result[0][0][0]:
            continue                                     # 加密：已有更长历史的数据源，这个不要
        result, status = (pts, src), "ok"
        if mkey != "crypto" or pts[0][0] <= time.time() - 1840 * 86400:
            break                                        # 加密：某交易所上市晚（如 VVV）或历史不够 5 年时，继续试别家，取历史最长的
    out = (result[0], result[1], status)
    cache_put(key, list(out))
    return out


def extreme_in(pts, start_ts):
    """窗口内有没有单日 +200% / -75%（多半是合股拆股没复权，也可能是真暴涨）"""
    seg = [c for t, c in pts if t >= start_ts - 3 * 86400]
    return any(not (-0.75 < seg[i] / seg[i - 1] - 1 < 2.0) for i in range(1, len(seg)))


def ret_since(pts, days):
    if not pts:
        return None, None
    target = pts[-1][0] - days * 86400
    if pts[0][0] > target + 3 * 86400:      # 上市/有数据还不到 N 天
        return None, None
    base = None
    for t, c in pts:
        if t <= target + 43200:
            base = (t, c)
        else:
            break
    if base is None and pts[0][0] <= target + 3 * 86400:
        base = pts[0]                       # 刚好上市约 N 天（晚 3 天以内）：用上市首日收盘当起点（2026-12-19 修：ANT 等新股被漏掉）
    if not base or base[1] <= 0:
        return None, None
    return (pts[-1][1] / base[1] - 1) * 100, base

STABLES = {"USDT", "USDC", "USDS", "DAI", "FDUSD", "TUSD", "USDE", "PYUSD", "USD1", "USDD", "BUSD", "USDP", "GUSD", "FRAX", "RLUSD", "USDF", "USDG", "USD0", "EURC"}

def is_stable(mkey, i):
    if mkey != "crypto":
        return False
    if i["code"][:-3] in STABLES:
        return True
    p = i.get("price") or 0
    vals = [v for v in i["periods"].values() if v is not None]
    return 0.97 < p < 1.03 and vals and all(abs(v) < 2 for v in vals)

# ---------- 简介：行业 + 主营一句话 + 业绩 + 新闻 ----------
PROFILE_FILE = os.path.join(HERE, "profiles.json")
_plock = threading.Lock()
try:
    with open(PROFILE_FILE, encoding="utf-8") as _f:
        PROFILES = json.load(_f)
except Exception:
    PROFILES = {}

def prof_get(key, ttl_days=30):
    with _plock:
        v = PROFILES.get(key)
    if v and time.time() - v.get("t", 0) < ttl_days * 86400:
        return v
    return None

def prof_put(key, val):
    val["t"] = time.time()
    with _plock:
        PROFILES[key] = val
        try:
            tmp = PROFILE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(PROFILES, f, ensure_ascii=False)
            os.replace(tmp, PROFILE_FILE)
        except Exception:
            pass

_TR_SEM = threading.Semaphore(3)
HAS_ZH = re.compile("[\u4e00-\u9fff]")

TR_STATS = {"cache": 0, "gtx": 0, "clients5": 0, "mymemory": 0, "fail": 0}

def _curl_json(u):
    out = subprocess.run(["curl", "-s", "-f", "-m", "10", u], capture_output=True, timeout=15).stdout
    return json.loads(out.decode("utf-8"))

def _tr_gtx(text):
    d = _curl_json("https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-CN&dt=t&q="
                   + urllib.parse.quote(text))
    return "".join(seg[0] for seg in d[0] if seg and seg[0])

def _tr_clients5(text):
    d = _curl_json("https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=auto&tl=zh-CN&q="
                   + urllib.parse.quote(text))
    return d[0][0] if isinstance(d[0], list) else d[0]

def _tr_mymemory(text):
    d = http_json("https://api.mymemory.translated.net/get?langpair=en|zh-CN&q=" + urllib.parse.quote(text[:480]))
    if d.get("quotaFinished"):
        raise RuntimeError("quota")
    return d["responseData"]["translatedText"]

def translate(text, force=False):
    """多个翻译通道依次尝试，成功的结果永久缓存。force=True 时含汉字的文本（如日文）也翻译。"""
    if not text or (HAS_ZH.search(text) and not force):
        return text
    key = "tr:" + text
    v = prof_get(key, 365)
    if v:
        TR_STATS["cache"] += 1
        return v["zh"]
    for name, fn in (("gtx", _tr_gtx), ("clients5", _tr_clients5), ("mymemory", _tr_mymemory)):
        for i in range(2):
            try:
                with _TR_SEM:
                    zh = fn(text).replace("\u200b", "").strip()
                if HAS_ZH.search(zh) and (force or zh != text):
                    TR_STATS[name] += 1
                    prof_put(key, {"zh": zh})
                    return zh
                break
            except Exception:
                time.sleep(1 + i)
    TR_STATS["fail"] += 1
    return text
    try:
        u = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-CN&dt=t&q="
             + urllib.parse.quote(text))
        d = http_json(u, timeout=10)
        return "".join(seg[0] for seg in d[0] if seg and seg[0]).replace("​", "")
    except Exception:
        return text

_yh = {"op": None, "crumb": None, "t": 0}
_yhlock = threading.Lock()

def yahoo_session():
    with _yhlock:
        if _yh["op"] is None or time.time() - _yh["t"] > 3600:
            cj = http.cookiejar.CookieJar()
            op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
            op.addheaders = [("User-Agent", "Mozilla/5.0")]
            try:
                op.open("https://fc.yahoo.com", timeout=10)
            except Exception:
                pass
            crumb = op.open("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=10).read().decode()
            _yh.update(op=op, crumb=crumb, t=time.time())
        return _yh["op"], _yh["crumb"]

def yahoo_profile(sym):
    op, crumb = yahoo_session()
    u = ("https://query2.finance.yahoo.com/v10/finance/quoteSummary/%s?modules=assetProfile,price&crumb=%s"
         % (urllib.parse.quote(sym), urllib.parse.quote(crumb)))
    d = json.loads(op.open(u, timeout=12).read().decode())
    res = d["quoteSummary"]["result"][0]
    return (res.get("assetProfile") or {}).get("longBusinessSummary") or "", (res.get("price") or {}).get("longName") or ""

ABBR = r"(?<!\bInc)(?<!\bCo)(?<!\bLtd)(?<!\bCorp)(?<!\bU\.S)(?<!\bN\.V)(?<!\bS\.A)(?<!\bL\.P)(?<!\bNo)(?<!\bSt)(?<!\bJr)"
VERBS = r"(develops|engages|provides|operates|designs|manufactures|is|focuses|offers|researches|produces|sells|discovers|engineers|owns|invests|explores|acts|distributes|supplies|specializes|operates)\b"

def en_first_sentence(text, names):
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    m = re.search(ABBR + r"\.\s+(?=[A-Z])", text)
    s = text[:m.start() + 1] if m else text
    s = re.sub(r",? (together with|along with|through) its subsidiar(y|ies),?", "", s)
    m2 = re.search(r"\b" + VERBS, s)          # 去掉公司名开头，只保留“做什么”
    if m2 and m2.start() < 90:
        s = s[m2.start():]
    if len(s) > 260:
        s = s[:260].rsplit(",", 1)[0]
    return s.rstrip(". ")

def zh_pick(text):
    text = re.sub(r"\s+", "", text or "")
    sents = [x for x in re.split(r"[。；;]", text) if x]
    if not sents:
        return ""
    keys = ("主要从事", "主营", "专注于", "致力于", "从事", "主要产品", "是一家", "提供", "研发")
    pick = next((x for x in sents if any(k in x for k in keys)), sents[0])
    pick = re.sub(r"^.*?(公司|集团)(主要|是一家)?", lambda m: "" if len(m.group(0)) < 25 else m.group(0), pick, count=1)
    pick = re.sub(r"^[（(][^）)]*[）)]", "", pick)
    return pick

def shorten(s, n=60):
    s = re.sub(r"^(是|作为)", "", (s or "").strip()).strip("，。,. ")
    if len(s) <= n:
        return s
    cut = s[:n]
    k = max(cut.rfind("，"), cut.rfind("、"), cut.rfind(","))
    return (cut[:k] if k > n * 0.5 else cut) + "…"

def em_json(u):
    return http_json(u, timeout=10)

def em_profile(mkey, r):
    code = r["name"]
    if mkey == "cn":
        pre = {"SSE": "SH", "SZSE": "SZ", "BSE": "BJ"}.get(r.get("exchange"), "SH")
        try:   # 主营构成：按产品拆分的收入占比，最能说明公司靠什么赚钱
            g = em_json("https://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/PageAjax?code=" + pre + code).get("zygcfx") or []
            g = [x for x in g if str(x.get("MAINOP_TYPE")) == "2"] or [x for x in g if str(x.get("MAINOP_TYPE")) == "1"]
            if g:
                last = max(x.get("REPORT_DATE") or "" for x in g)
                g = [x for x in g if x.get("REPORT_DATE") == last and x.get("ITEM_NAME") not in ("其他", "其他业务", "合计")]
                g.sort(key=lambda x: x.get("MBI_RATIO") or 0, reverse=True)
                parts = ["%s %d%%" % (x["ITEM_NAME"], round((x.get("MBI_RATIO") or 0) * 100)) for x in g if (x.get("MBI_RATIO") or 0) >= 0.03 and not x["ITEM_NAME"].startswith("其他")][:3]
                if parts:
                    return {"biz": "收入来自 " + "、".join(parts), "zhname": None}
        except Exception:
            pass
        j = em_json("https://emweb.securities.eastmoney.com/PC_HSF10/CompanySurvey/PageAjax?code=" + pre + code)["jbzl"][0]
        return {"biz": zh_pick(j.get("ORG_PROFILE")) or zh_pick(j.get("BUSINESS_SCOPE")), "zhname": None}
    base = "https://datacenter.eastmoney.com/securities/api/data/v1/get?columns=ALL&pageNumber=1&pageSize=1&client=PC&"
    if mkey == "hk":
        u = base + "reportName=RPT_HKF10_INFO_ORGPROFILE&source=F10&filter=" + urllib.parse.quote('(SECUCODE="%s.HK")' % code.zfill(5))
    elif mkey == "us":
        u = base + "reportName=RPT_USF10_INFO_ORGPROFILE&source=SECURITIES&filter=" + urllib.parse.quote('(SECURITY_CODE="%s")' % code)
    else:
        return None
    d = (em_json(u).get("result") or {}).get("data") or []
    if not d:
        return None
    j = d[0]
    return {"biz": zh_pick(j.get("ORG_PROFILE")), "zhname": j.get("SECURITY_NAME_ABBR") if mkey == "hk" else None}

CRYPTO_CAT = {"layer-1": "公链", "layer-2": "二层网络", "smart-contract-platforms": "智能合约平台", "defi": "DeFi",
    "derivatives": "衍生品", "real-world-assets": "RWA 现实资产", "cryptocurrencies": "加密货币", "exchange-based-tokens": "交易所平台币",
    "privacy": "隐私币", "data-management-ai": "AI / 数据", "interoperability": "跨链互操作", "web3": "Web3",
    "centralized-exchange": "中心化交易所", "payments": "支付", "decentralized-exchange": "去中心化交易所", "perpetuals": "永续合约",
    "scaling": "扩容", "depin": "DePIN", "dao": "DAO", "enterprise-solutions": "企业服务", "memecoins": "Meme 币",
    "lending-borrowing": "借贷", "distributed-computing-storage": "分布式算力/存储", "developments-tools": "开发工具", "oracles": "预言机",
    "collectibles-nfts": "NFT", "metaverse": "元宇宙", "gaming": "链游", "animal-memes": "动物 Meme", "internet-of-things": "物联网",
    "identity": "身份", "asset-management": "资产管理", "prediction-markets": "预测市场", "insurance": "保险", "energy": "能源",
    "analytics": "数据分析", "cybersecurity": "网络安全", "e-commerce": "电商", "sports": "体育", "real-estate": "房地产",
    "social-media-content": "社交/内容", "logistics": "物流", "iso-20022": "ISO 20022"}

_CG_SEM = threading.Semaphore(2)

def coingecko_desc(base, name):
    with _CG_SEM:
        return _coingecko_desc(base, name)

def _coingecko_desc(base, name):
    def cg(u):
        for i in range(3):
            try:
                return http_json(u, timeout=10)
            except urllib.error.HTTPError as e:
                if e.code != 429 or i == 2:
                    raise
                time.sleep(4 * (i + 1))
    d = cg("https://api.coingecko.com/api/v3/search?query=" + urllib.parse.quote(base))
    coins = [c for c in d.get("coins", []) if (c.get("symbol") or "").upper() == base.upper()]
    if not coins:
        return ""
    coins.sort(key=lambda c: c.get("market_cap_rank") or 99999)
    c = cg("https://api.coingecko.com/api/v3/coins/%s?localization=false&tickers=false&market_data=false"
           "&community_data=false&developer_data=false" % coins[0]["id"])
    en = re.sub(r"<[^>]+>", "", (c.get("description") or {}).get("en") or "")
    if re.search(r"coingecko|update request", en[:200], re.I):   # 占位/无效描述
        return ""
    return shorten(translate(en_first_sentence(en, [name])), 70)

def business(mkey, r):
    key = "biz:" + r["tv"]
    v = prof_get(key)
    if v:
        return v
    out = {"biz": "", "zhname": None}
    try:
        if mkey == "crypto":
            out["biz"] = coingecko_desc(r.get("base_currency") or r["name"][:-3], r.get("description") or "")
        elif mkey == "cn":
            out = em_profile(mkey, r) or out
            out["biz"] = shorten(out["biz"])
        else:
            if mkey == "hk":
                try:
                    e = em_profile(mkey, r)
                    if e:
                        out["zhname"] = e["zhname"]; out["em"] = e["biz"]
                except Exception:
                    pass
            text = ""
            for sym in yahoo_symbol(mkey, r):
                try:
                    text, _ = yahoo_profile(sym)
                    if text:
                        break
                except Exception:
                    continue
            if text:
                out["biz"] = shorten(translate(en_first_sentence(text, [r.get("description") or ""])))
            elif out.get("em"):
                out["biz"] = shorten(out["em"])
            elif mkey == "us":
                e = em_profile(mkey, r)
                out["biz"] = shorten(e["biz"]) if e else ""
            out.pop("em", None)
    except Exception:
        pass
    if out.get("biz") and HAS_ZH.search(out["biz"]):   # 翻译失败的不缓存，下次重试
        prof_put(key, out)
    return out

def latest_news(mkey, r):
    key = "news:" + r["tv"]
    v = cache_get(key, 3 * 3600)
    if v is not None:
        return v
    res = {}
    try:
        sym = yahoo_symbol(mkey, r)[0]
        d = http_json("https://query1.finance.yahoo.com/v1/finance/search?newsCount=6&quotesCount=0&q="
                      + urllib.parse.quote(sym), timeout=10)
        news = [n for n in d.get("news", []) if time.time() - n.get("providerPublishTime", 0) < 30 * 86400]
        news.sort(key=lambda n: n.get("providerPublishTime", 0), reverse=True)
        if news:
            n = news[0]
            res = {"title": translate(n["title"]), "url": n.get("link"), "pub": n.get("publisher"),
                   "date": datetime.fromtimestamp(n["providerPublishTime"]).strftime("%m-%d")}
    except Exception:
        pass
    if not res or HAS_ZH.search(res["title"]):
        cache_put(key, res)
    return res

def enrich(mkey, item):
    r = item["_r"]
    b = business(mkey, r)
    item["biz"] = b.get("biz") or ""
    if b.get("zhname"):
        item["name"] = b["zhname"]
    if mkey == "crypto":
        cats = [CRYPTO_CAT[c] for c in (r.get("crypto_common_categories") or []) if c in CRYPTO_CAT]
        item["tags"] = cats[:3]
        item["vol_usd"] = r.get("24h_vol_cmc")
    else:
        ind = r.get("industry.tr") or r.get("sector.tr")
        item["tags"] = [ind] if ind else []
        item["fin"] = {"period": r.get("fiscal_period_current"), "rev": r.get("total_revenue_yoy_growth_fq"),
                       "ni": r.get("net_income_yoy_growth_fq"), "ni_val": r.get("net_income_fq"),
                       "rev_ttm": r.get("total_revenue_yoy_growth_ttm"), "ni_ttm": r.get("net_income_yoy_growth_ttm")}
    item["news"] = latest_news(mkey, r)

# ---------- 全市场相对强度（RS）、市场宽度、行业热度 ----------
MS_COLS = ["name", "description", "close", "Perf.1M", "Perf.3M", "Perf.6M", "Perf.Y",
           "Perf.1M[1]", "Perf.3M[1]", "Perf.6M[1]", "Perf.Y[1]", "price_52_week_high", "SMA20",
           "average_volume_30d_calc"]
RS_W = (("Perf.1M", 0.2), ("Perf.3M", 0.4), ("Perf.6M", 0.2), ("Perf.Y", 0.2))

def _pct_map(vals):
    """{代码: 数值} → {代码: 全市场百分位 0~100}"""
    arr = sorted((v, s) for s, v in vals.items() if v is not None)
    n = len(arr)
    if n < 2:
        return {s: 50.0 for _, s in arr}
    return {s: 100.0 * i / (n - 1) for i, (_, s) in enumerate(arr)}

def _rs_raw(pc, s, suffix=""):
    tot = w = 0.0
    for f, wt in RS_W:
        v = pc[f + suffix].get(s)
        if v is not None:
            tot += v * wt; w += wt
    return tot / w if w >= 0.6 else None

def market_scan(mkey):
    """整个市场（股票：市值≥1亿美元的普通股；加密：同榜单门槛）一次拉全，算 RS 百分位等。"""
    v = cache_get("ms:" + mkey, 1800)
    if v:
        return v
    m = MARKETS[mkey]
    if mkey == "crypto":
        cols = MS_COLS + ["24h_vol_cmc", "crypto_common_categories"]
        flt = [{"left": "market_cap_calc", "operation": "egreater", "right": CRYPTO_MIN_CAP},
               {"left": "24h_vol_cmc", "operation": "egreater", "right": CRYPTO_MIN_VOL}]
        sort = "market_cap_calc"
    else:
        cols = MS_COLS + ["industry.tr"]
        flt = [{"left": "type", "operation": "equal", "right": "stock"},
               {"left": "typespecs", "operation": "has", "right": ["common"]},
               {"left": "is_primary", "operation": "equal", "right": True},
               {"left": "exchange", "operation": "in_range", "right": m["ex"]},
               {"left": "market_cap_basic", "operation": "egreater", "right": 1e8 * fx_rate(m["ccy"])}]
        sort = "market_cap_basic"
    d = http_json("https://scanner.tradingview.com/%s/scan" % m["tv"],
                  {"columns": cols, "filter": flt, "range": [0, 9000],
                   "sort": {"sortBy": sort, "sortOrder": "desc"}, "options": {"lang": "zh"}}, timeout=40)
    rows = {}
    for row in d.get("data", []):
        r = dict(zip(cols, row["d"]))
        desc = r.get("description") or ""
        if "TEMP" in desc.upper().split():
            continue
        if mkey == "crypto" and (CRYPTO_EXCLUDE & set(r.get("crypto_common_categories") or [])
                                 or re.search(r"tokeni[sz]ed|xstock|wrapped|staked|bridged|\bgold\b", desc, re.I)):
            continue
        rows[row["s"]] = r
    pc = {}
    for f, _ in RS_W:
        for suf in ("", "[1]"):
            pc[f + suf] = _pct_map({s: r.get(f + suf) for s, r in rows.items()})
    rs_now = _pct_map({s: _rs_raw(pc, s) for s in rows})
    rs_y = _pct_map({s: _rs_raw(pc, s, "[1]") for s in rows})
    fx = 1.0 if mkey == "crypto" else fx_rate(m["ccy"])
    syms = {}
    for s, r in rows.items():
        if mkey == "crypto":
            liq = r.get("24h_vol_cmc")
            groups = [CRYPTO_CAT[c] for c in (r.get("crypto_common_categories") or []) if c in CRYPTO_CAT
                      and c not in ("cryptocurrencies", "made-in-america", "made-in-china", "world-liberty-financial-portfolio")]
        else:
            av, cl = r.get("average_volume_30d_calc"), r.get("close")
            liq = av * cl / fx if av and cl else None
            groups = [r["industry.tr"]] if r.get("industry.tr") else []
        syms[s] = {"sym": s, "rs": None if s not in rs_now else max(1, min(99, int(round(rs_now[s])))),
                   "rs_y": None if s not in rs_y else max(1, min(99, int(round(rs_y[s])))),
                   "p30": pc["Perf.1M"].get(s), "p90": pc["Perf.3M"].get(s), "p180": pc["Perf.6M"].get(s),
                   "r90": r.get("Perf.3M"),          # 真实 3 个月涨幅（%）；p30/p90/p180 是排名百分位
                   "hi": r.get("price_52_week_high"), "sma20": r.get("SMA20"), "close": r.get("close"),
                   "liq": liq, "name": r.get("description") or r.get("name"), "code": r.get("name"), "g": groups}
    n = len(rows) or 1
    def share(cond):
        return round(100.0 * sum(1 for r in rows.values() if cond(r)) / n, 1)
    breadth = {"n": len(rows),
               "up90": share(lambda r: (r.get("Perf.3M") or 0) > 0),
               "up90_y": share(lambda r: (r.get("Perf.3M[1]") or 0) > 0),
               "near_high": share(lambda r: r.get("price_52_week_high") and r.get("close")
                                  and r["close"] >= 0.95 * r["price_52_week_high"]),
               "above20": share(lambda r: r.get("SMA20") and r.get("close") and r["close"] > r["SMA20"])}
    grp = {}
    for s, x in syms.items():
        for gname in x["g"]:
            grp.setdefault(gname, []).append(x)
    inds = []
    for gname, xs in grp.items():
        if len(xs) < 8:
            continue
        hot = sum(1 for x in xs if (x["rs"] or 0) >= 90)
        hot_y = sum(1 for x in xs if (x["rs_y"] or 0) >= 90)
        rss = sorted(x["rs"] for x in xs if x["rs"] is not None)
        top = sorted((x for x in xs if (x["rs"] or 0) >= 90), key=lambda x: -(x["rs"] or 0))[:5]
        inds.append({"name": gname, "hot": hot, "hot_y": hot_y, "size": len(xs),
                     "med": rss[len(rss) // 2] if rss else None,
                     "top": [{"sym": x["sym"], "code": x["code"], "name": x["name"], "rs": x["rs"],
                              "r90": None if x.get("r90") is None else round(x["r90"], 1)} for x in top]})   # 主题热力：每个行业最强 5 只
    ind_all = {i["name"]: [i["hot"], i["size"]] for i in inds}
    ind_top = {i["name"]: i["top"] for i in inds if i["top"]}            # 所有行业（≥8 只）的强势股数/总数
    inds = [i for i in inds if i["hot"] >= 3]
    inds.sort(key=lambda i: (i["hot"] / i["size"], i["hot"]), reverse=True)   # 强势股占比（全市场平均约 10%）
    res = {"syms": syms, "breadth": breadth, "ind": [{k: v for k, v in i.items() if k != "top"} for i in inds[:6]], "ind_all": ind_all, "ind_top": ind_top}
    cache_put("ms:" + mkey, res)
    return res

# ---------- 每日快照历史（GitHub Actions 里由 build.py 载入/写出；本地没有就跳过） ----------
HISTORY = {}          # {"2026-12-06": {"us": {"rs": {代码: RS}, "top": {"90_100000000": [代码...]}}}}

def today_bj():
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")

def _snap_before(days_back):
    """返回日期 ≤ 今天-days_back 的最近一份快照（days_back=1 即昨天或更早最近一份）。"""
    lim = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=days_back)).strftime("%Y-%m-%d")
    ds = [d for d in HISTORY if d <= lim]
    return (max(ds), HISTORY[max(ds)]) if ds else (None, None)

def hist_info(mkey, key, sym):
    out = {}
    d1, s1 = _snap_before(1)
    if not s1 or mkey not in s1:
        return out
    prev_top = s1[mkey].get("top", {}).get(key)
    if prev_top is not None:
        out["new"] = sym not in prev_top
        out["prev_rank"] = prev_top.index(sym) + 1 if sym in prev_top else None
    streak = 1
    for d in sorted((x for x in HISTORY if x < today_bj()), reverse=True):
        t = HISTORY[d].get(mkey, {}).get("top", {}).get(key)
        if t is None or sym not in t:
            break
        streak += 1
    out["streak"] = streak
    for k in (7, 30):
        dk, sk = _snap_before(k)
        if sk and mkey in sk:
            out["rs_%dd" % k] = sk[mkey].get("rs", {}).get(sym, 0)     # 0 = 当时 RS < 70
    return out

def dropped_from_hist(mkey, key, top_syms, ms, items_all):
    d1, s1 = _snap_before(1)
    if not s1 or mkey not in s1 or key not in s1[mkey].get("top", {}):
        return None
    cur = {it["symbol"]: (n + 1, it["ret"]) for n, it in enumerate(items_all)}
    out = []
    for n, sym in enumerate(s1[mkey]["top"][key]):
        if sym in top_syms:
            continue
        x = ms["syms"].get(sym) or {}
        out.append({"symbol": sym, "name": x.get("name") or sym.split(":")[-1], "prev": n + 1,
                    "now": cur.get(sym, (None,))[0], "rs": x.get("rs")})
    return {"date": d1, "items": out}

RESEARCH_NOTE = {
    "cn": "A股研究普遍发现：中长期动量弱、短期反转强（散户多、涨跌停、T+1），上榜更适合当观察名单而不是追涨信号。",
    "jp": "日本市场历史上横截面动量几乎不存在（Asness 等 2013），涨幅榜对未来收益的提示作用有限。",
    "crypto": "加密货币 1~4 周动量较明显（Liu-Tsyvinski 2021），但小币极端上涨后暴跌常见。",
    "kr": "韩国小盘题材股常见'彩票股效应'：极端涨幅后的平均收益偏低（Bali 等 2011）。",
    "tw": "台湾小盘题材股常见'彩票股效应'：极端涨幅后的平均收益偏低（Bali 等 2011）。",
    "hk": "港股小盘股流动性差、易被炒作，极端涨幅后的平均收益偏低（Bali 等 2011）。",
    "us": "美股 3~12 个月动量有长期正向证据（Jegadeesh-Titman 1993），但在熊市后急反弹时会'动量崩溃'。",
}
NOTE_30 = "30 天榜带'短期反转效应'：过去 1 个月涨最多的，下个月平均倾向回吐（Jegadeesh 1990）。"

def add_signals(mkey, item, pts, ms, key):
    s = ms["syms"].get(item["symbol"])
    sig, tags = {}, []
    if s:
        sig = {"rs": s["rs"], "rs_y": s["rs_y"],
               "p30": None if s["p30"] is None else round(s["p30"]),
               "p90": None if s["p90"] is None else round(s["p90"]),
               "p180": None if s["p180"] is None else round(s["p180"]), "liq": s["liq"]}
        price = item.get("price") or s["close"]
        hi = max(c for _, c in pts[-260:]) if pts else s["hi"]     # 优先用复权日线算，避免拆股失真
        if hi and price:
            sig["from_high"] = min(0.0, price / hi - 1)
        if s["sma20"] and price:
            sig["ma20"] = price / s["sma20"] - 1
    closes = [c for _, c in (pts or [])][-6:]
    if len(closes) >= 2:
        sig["maxday"] = max(closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)))
    sig.update(hist_info(mkey, key, item["symbol"]))
    p30, p90, p180 = sig.get("p30"), sig.get("p90"), sig.get("p180")
    def tag(t, k, tip):
        tags.append({"t": t, "k": k, "tip": tip})
    if sig.get("new"):
        tag("🆕 新上榜", "info", "昨天还不在这个榜的前十")
    if (sig.get("streak") or 0) >= 3:
        tag("👑 连续在榜 %d 天" % sig["streak"], "info", "按每日快照统计连续进入本榜前十的天数")
    if sig.get("rs_7d") is not None and (sig.get("rs") or 0) >= 90 and sig["rs_7d"] < 80:
        tag("🐎 新晋强势", "good", "7 天前全市场 RS %s，现在 %d：刚开始走强" % (sig["rs_7d"] or "<70", sig["rs"]))
    if None not in (p30, p90, p180) and min(p30, p90, p180) >= 80:
        tag("🎯 三周期共振", "good", "30/90/180 天涨幅都在全市场前 20%%（%d/%d/%d）：趋势持续性较好" % (p30, p90, p180))
    if p30 is not None and p180 is not None and p30 >= 95 and p180 < 50:
        tag("⚡ 仅短期暴涨", "warn", "1 个月涨幅全市场前 5%%，但 180 天只在第 %d 百分位：短期反转风险高" % p180)
    fh = sig.get("from_high")
    if fh is not None and fh >= -0.05:
        tag("📍 贴近52周新高", "good", "距 52 周最高价不到 5%：研究显示贴近新高的强势股延续性更好（George-Hwang 2004）")
    elif fh is not None and fh <= -0.25:
        tag("📉 高点回落 %d%%" % round(-fh * 100), "warn", "已从 52 周高点回落超过 25%：强势可能已经过去")
    if (sig.get("ma20") or 0) > 0.6 or (sig.get("maxday") or 0) > 0.5:
        tag("🔥 过热", "warn", "股价高出 20 日均线 60% 以上，或近 5 天有单日涨超 50%：波动与回吐风险大")
    if mkey != "crypto" and sig.get("liq") is not None and sig["liq"] < 1e6:
        tag("💧 低流动性", "warn", "近 30 日日均成交额不足 100 万美元：容易被操纵，大资金难进出")
    item["sig"], item["sigtags"] = sig, tags

# ---------- 中文名：美股(东方财富) / 台股(官方) / 日股、韩股(本地语言名→翻译) ----------
_TW_NAMES = {}

def tw_names():
    if _TW_NAMES:
        return _TW_NAMES
    try:
        for x in http_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=20):
            _TW_NAMES[x.get("Code")] = x.get("Name")
    except Exception:
        pass
    try:
        for x in http_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", timeout=20):
            _TW_NAMES[x.get("SecuritiesCompanyCode")] = x.get("CompanyName")
    except Exception:
        pass
    return _TW_NAMES

KANA = re.compile("[぀-ヿ]")
HANGUL = re.compile("[가-힯]")

def _clean_zh(s):
    s = re.sub(r"[\s.。,，、]+$", "", (s or "").strip())
    s = re.sub(r"株式会社|（普通股）|普通股$", "", s)
    s = re.sub(r"(股份)?有限公司$|公司$", "", s)
    return s.strip(" 、，,.")

def fill_zh_names(mkey, items):
    """给榜单条目补中文名：item['name'] 改为中文，原名放 item['name_en']。拿不到就保持原样。"""
    if mkey in ("cn", "hk", "crypto"):
        return
    todo = []
    for it in items:
        v = prof_get("zh:" + it["symbol"], 180)
        if v is not None:
            if v.get("zh"):
                it["name_en"], it["name"] = it["name"], v["zh"]
        else:
            todo.append(it)
    if not todo:
        return
    local = {}
    if mkey in ("jp", "kr"):      # 先拿日文 / 韩文原名
        try:
            m = MARKETS[mkey]
            d = http_json("https://scanner.tradingview.com/%s/scan" % m["tv"],
                          {"columns": ["name", "description"], "options": {"lang": "ja" if mkey == "jp" else "ko"},
                           "filter": [{"left": "name", "operation": "in_range", "right": [i["code"] for i in todo]}]})
            for row in d.get("data", []):
                local[row["s"]] = row["d"][1]
        except Exception:
            pass
    tw = tw_names() if mkey == "tw" else {}
    for it in todo:
        zh = None
        try:
            if mkey == "us":
                d = http_json("https://searchapi.eastmoney.com/api/suggest/get?type=14&count=5&token=D43BF722C8E33BDC906FB84D85E326E8&input="
                              + urllib.parse.quote(it["code"]), timeout=10)
                for x in ((d.get("QuotationCodeTable") or {}).get("Data") or []):
                    if x.get("Code") == it["code"].replace(".", "_") or x.get("Code") == it["code"]:
                        if x.get("Classify") == "UsStock" and HAS_ZH.search(x.get("Name") or ""):
                            zh = x["Name"]
                        break
            elif mkey == "tw":
                zh = tw.get(it["code"])
            elif mkey in ("jp", "kr"):
                src = local.get(it["symbol"])
                ok = src and (HANGUL.search(src) if mkey == "kr" else len(HAS_ZH.findall(src)) >= 2)
                if ok:                     # 日股：原名至少含 2 个汉字才翻（纯片假名音译容易错）
                    t = translate(src, force=True)
                    tok = re.split(r"[\s,.]", it["name"].strip())[0]
                    acronym = tok.isupper() and tok.isalpha() and len(tok) <= 6 and sum(c in "AEIOU" for c in tok) <= 1
                    if HAS_ZH.search(t) and not KANA.search(t) and not HANGUL.search(t) \
                            and not (acronym and not re.search("[A-Za-z]", t)):   # 缩写名被意译成长串中文的不要
                        zh = t
        except Exception:
            continue
        zh = _clean_zh(zh) if zh else None
        if zh and len(zh) > 1:
            prof_put("zh:" + it["symbol"], {"zh": zh})
            it["name_en"], it["name"] = it["name"], zh
        elif mkey != "us" or zh is None:
            prof_put("zh:" + it["symbol"], {"zh": None})


# ---------- 主逻辑 ----------
def top_list(mkey, days, min_cap_usd, fresh=False):
    ck = "top:%s:%s:%s" % (mkey, days, min_cap_usd)
    if not fresh:
        v = cache_get(ck, 300)
        if v:
            return v
    if days in (120, 730):
        c1, c2 = ("Perf.3M", "Perf.6M") if days == 120 else ("Perf.Y", "Perf.3Y")
        a, total = tv_scan(mkey, c1, min_cap_usd, 70)
        b, _ = tv_scan(mkey, c2, min_cap_usd, 70)
        seen, cands = set(), []
        for r in a + b:
            if r["tv"] not in seen:
                seen.add(r["tv"]); cands.append(r)
    else:
        cands, total = tv_scan(mkey, PERF_COL[days], min_cap_usd, 80)   # 原 35：TradingView 口径和我们差 1–3 天，排名会错位（ANT 排第 49 被挡掉）
    try:      # 昨天前 30 名的股票强制放回候选池，让它们的真实名次被算出来（避免“粗筛掉出 = 跌出榜外”的假象）
        _, s1 = _snap_before(1)
        prev = ((s1 or {}).get(mkey) or {})
        key0 = "%d_%d" % (days, int(min_cap_usd))
        want = (prev.get("top30") or {}).get(key0) or (prev.get("top") or {}).get(key0) or []
        have = {r["tv"] for r in cands}
        extra = [t for t in want if t not in have]
        if extra:
            sort_col = PERF_COL.get(days) or ("Perf.3Y" if days == 730 else "Perf.3M")
            more, _ = tv_scan(mkey, sort_col, min_cap_usd, len(extra), tickers=extra)
            cands += [r for r in more if r["tv"] not in have]
    except Exception:
        pass

    def work(r):
        pts, src, status = history(mkey, r)
        item = {"symbol": r["tv"], "code": r["name"], "name": r.get("description") or r["name"],
                "price": r.get("close"), "ccy": r.get("currency") or MARKETS[mkey]["ccy"],
                "src": src, "periods": {}, "_r": r, "_pts": pts, "_status": status}
        cap = r.get("market_cap_basic") or r.get("market_cap_calc")
        if cap:
            item["cap_usd"] = cap / fx_rate(MARKETS[mkey]["ccy"]) if mkey != "crypto" else cap
        # 只有"数据源取不到"才退回 TradingView 的数值；"有数据但太短"= 上市不足 N 天，按规则不进 N 天榜（2026-12-19 审核：LIS 上市 3 天进了 90 天榜）
        can_fallback = (not pts) and status in ("fail", "mismatch") and mkey != "crypto"

        def one(p):
            v, base = ret_since(pts, p)
            if v is not None and extreme_in(pts, base[0]) and p in PERF_COL:
                tv = r.get(PERF_COL[p])                  # 窗口里有极端日：和 TradingView 对照，差太多就用它的数
                if tv is not None and abs(v - tv) > max(30.0, 0.5 * abs(tv)):
                    return tv, None, "extreme_tv"
                return v, base, "extreme_ok"
            if v is None and can_fallback and p in PERF_COL and r.get(PERF_COL[p]) is not None:
                return r[PERF_COL[p]], None, "tv_fallback"
            return v, base, None

        for p in PERIODS:
            v, _, how = one(p)
            item["periods"][str(p)] = v
            if how in ("tv_fallback", "extreme_tv"):
                item["approx"] = True
        val, base, how = one(days)
        if val is not None:
            item["ret"] = val
            if how:
                item["how"] = how
            if base:
                item["base_date"] = datetime.fromtimestamp(base[0], timezone.utc).strftime("%Y-%m-%d")
                item["base_price"] = base[1]
                item["price"] = pts[-1][1]
                seg = [c for t, c in pts if t >= base[0]]
                step = max(1, len(seg) // 60)
                item["spark"] = seg[::step] + ([seg[-1]] if (len(seg) - 1) % step else [])
            else:
                item["approx"] = True
        else:
            item["drop"] = {"fail": "取不到日线", "short": "上市不足 %d 天" % days, "mismatch": "价格对不上",
                            "imprecise": "价格精度不够", "ok": "上市不足 %d 天" % days}.get(status, status)
        return item

    with ThreadPoolExecutor(max_workers=8) as ex:
        items = list(ex.map(work, cands))
    drops = [{"symbol": i["symbol"], "code": i["code"], "why": i["drop"],
              "tv": (lambda v: None if v is None else round(v, 1))(i["_r"].get(PERF_COL.get(days, "Perf.3Y" if days == 730 else "Perf.6M")))}
             for i in items if i.get("ret") is None and "drop" in i and not is_stable(mkey, i)]
    items = [i for i in items if i.get("ret") is not None and not is_stable(mkey, i)]
    items.sort(key=lambda i: i["ret"], reverse=True)
    key = "%d_%d" % (days, int(min_cap_usd))
    try:
        ms = market_scan(mkey)
    except Exception:
        ms = {"syms": {}, "breadth": None, "ind": []}
    for i in items[:10]:
        add_signals(mkey, i, i.get("_pts"), ms, key)
    dropped = dropped_from_hist(mkey, key, {i["symbol"] for i in items[:10]}, ms, items)
    for i in items:
        i.pop("_pts", None); i.pop("_status", None)
    nxt = [{"symbol": i["symbol"], "code": i["code"], "name": i["name"], "ret": round(i["ret"], 1), "rank": n,
            **({"approx": True} if i.get("approx") else {})}
           for n, i in enumerate(items[10:30], start=11)]     # 候补区：第 11~30 名（"约"值也保留并标注，原来直接删掉不补位）
    others = [{"symbol": i["symbol"], "code": i["code"], "ret": round(i["ret"], 1)} for i in items[30:80]]   # 30 名外也留记录，给自检对账用
    items = items[:10]
    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(lambda i: enrich(mkey, i), items))
    try:
        fill_zh_names(mkey, items)
    except Exception:
        pass
    for i in items:
        i.pop("_r", None)
    try:
        fill_zh_names(mkey, nxt)
    except Exception:
        pass
    out = {"market": mkey, "market_name": MARKETS[mkey]["name"], "days": days,
           "updated": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S"),
           "universe": total, "checked": len(cands), "items": items[:10],
           "dropped": dropped, "key": key, "next": nxt, "drops": drops, "others": others, "breadth": ms.get("breadth"), "industries": ms.get("ind"),
           "note": " ".join(x for x in (RESEARCH_NOTE.get(mkey), NOTE_30 if days == 30 else None) if x)}
    cache_put(ck, out)
    return out

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/top":
            q = urllib.parse.parse_qs(u.query)
            m = q.get("m", ["us"])[0]
            try:
                d = int(q.get("d", ["90"])[0]); cap = float(q.get("cap", ["1e8"])[0])
                if m not in MARKETS or d not in (30, 90, 120, 180):
                    raise ValueError("参数不对")
                res = top_list(m, d, cap, q.get("fresh", ["0"])[0] == "1")
                return self.send(200, json.dumps(res, ensure_ascii=False), "application/json; charset=utf-8")
            except Exception as e:
                return self.send(502, json.dumps({"error": str(e)}, ensure_ascii=False), "application/json; charset=utf-8")
        self.send(404, "not found", "text/plain")

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        r = top_list(sys.argv[2], int(sys.argv[3]), 1e8)
        for i in r["items"]:
            print("%-14s %-24s %7.1f%% %s | %s | %s | %s" % (i["symbol"], i["name"][:24], i["ret"], i.get("tags"), i.get("biz"), i.get("fin"), (i.get("news") or {}).get("title")))
        print("universe", r["universe"], "checked", r["checked"]); sys.exit()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError:
        print("服务已经在运行，直接打开网页。")
        webbrowser.open("http://127.0.0.1:%d/" % PORT); sys.exit()
    print("全球涨幅榜已启动：http://127.0.0.1:%d/   （关闭这个窗口即停止）" % PORT)
    threading.Timer(0.8, lambda: webbrowser.open("http://127.0.0.1:%d/" % PORT)).start()
    srv.serve_forever()
