#!/usr/bin/env python3
"""模拟买入的数据底座 + 规则自动模拟（2026-12-19 上线；2026-12-20 按用户反馈修订）。由 build.py 每小时调用。

1) 价格记录 px_capture：凡是上过任何榜（前 30）的股票 + 每个市场一只指数基金（对照基准），记 250 天；
   history/px/<市场>/<交易日>.json = {代码: [开, 高, 低, 收]}。"交易日"按各市场当地时间：周末、开盘前都归到上一个交易日
   （12-20 修：原来按"当地今天"起名，周六把周五收盘记成了周六）。交易时段内每小时覆盖当天文件（盘中价），收盘后定格。
   和上一个交易日几乎一样（节假日）就不存，所以文件数 = 交易日数。状态（是否盘中、截至何时）写 history/px/_status.json。
2) 规则自动模拟 auto_sim：每天北京时间 7 点后，每个市场"有新交易日"时，90 天榜（市值 ≥10 亿美元）前十各买 1 万美元，按最新收盘价：
     A 照回测：持有 60 个交易日后卖出
     B 照用户纪律：−5% 止损 / +20% 止盈（日内高低点判断，同一天都碰到按先止损算，保守；跳空按开盘价），最长 60 个交易日
   每笔扣往返成本（与回测同口径 ×2）、对照同期该市场指数基金（超额 = 净收益 − 指数收益）；
   A股、台股收盘涨幅 ≥9.5%（涨停）买不进，跳过；同一玩法已持有的不重复买。
   账本 history/paper/ledger.json，网页读 site/data/paper.json。
"""
import json, os, time, glob
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import gainers as g

ROOT = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(ROOT, "history")
PXD = os.path.join(HIST, "px")
PAPER = os.path.join(HIST, "paper")
OUT = os.path.join(ROOT, "site", "data")
# 各市场：时区、开盘、收盘（当地时间）；加密 24 小时按 UTC 日
SESS = {"us": ("America/New_York", (9, 30), (16, 0)), "jp": ("Asia/Tokyo", (9, 0), (15, 30)),
        "cn": ("Asia/Shanghai", (9, 30), (15, 0)), "hk": ("Asia/Hong_Kong", (9, 30), (16, 10)),
        "kr": ("Asia/Seoul", (9, 0), (15, 30)), "tw": ("Asia/Taipei", (9, 0), (13, 30)), "crypto": ("UTC", (0, 0), (24, 0))}
BENCH = {"us": "AMEX:SPY", "jp": "TSE:1306", "cn": "SSE:510300", "hk": "HKEX:2800", "kr": "KRX:069500",
         "tw": "TWSE:0050", "crypto": "CRYPTO:BTCUSD"}                 # 对照基准：各市场指数基金（加密用 BTC）
COST = {"us": 0.001, "jp": 0.001, "crypto": 0.002, "cn": 0.003, "hk": 0.003, "kr": 0.003, "tw": 0.004}   # 单边，与 backtest.py 同
LIMIT_UP = {"cn": 0.095, "tw": 0.095}
KEEP_DAYS = 250
NOTIONAL = 10000.0
HOLD = 60
STOP, TAKE = -0.05, 0.20
SIM_KEY = "90_1000000000"


def _load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(p + ".tmp", p)


def session_day(m, now=None):
    """→ (交易日, 是否盘中)。周末归到周五；开盘前归到上一个工作日；加密按 UTC 日、永远"盘中"。不考虑节假日（节假日由"和上一份一样就不存"兜住）。"""
    tz, a, b = SESS[m]
    t = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(tz))
    if m == "crypto":
        return t.strftime("%Y-%m-%d"), True
    d = t.date()
    hm = (t.hour, t.minute)
    if d.weekday() >= 5:
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d.isoformat(), False
    if hm < a:
        d -= timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d.isoformat(), False
    return d.isoformat(), hm < b


def local_day(m):                       # 旧名字保留给其他地方用
    return session_day(m)[0]


def tv_ohlc(m, syms):
    """按代码批量取当天开高低收（TradingView 选股器），每批 300 只"""
    out = {}
    cols = ["open", "high", "low", "close"]
    syms = list(syms)
    for i in range(0, len(syms), 300):
        part = syms[i:i + 300]
        body = {"columns": cols, "symbols": {"tickers": part}, "range": [0, len(part) + 5]}
        try:
            d = g.http_json("https://scanner.tradingview.com/%s/scan" % g.MARKETS[m]["tv"], body, timeout=40)
        except Exception as e:
            print("价格记录：%s 第 %d 批失败 %r" % (m, i // 300, e))
            continue
        for row in d.get("data", []):
            v = row["d"]
            if v[3]:
                out[row["s"]] = [round(x, 8) if x is not None else None for x in v]
    return out


def dup_trades(led):
    """不变量：同一玩法、同一标的、同一买入日只能有一笔；同一玩法同一标的同时只能持有一笔 → 重复的说明列表"""
    seen, held, out = set(), set(), []
    for w in ("open", "closed"):
        for p in led.get(w, []):
            k = (p["rule"], p["sym"], p["date"])
            if k in seen:
                out.append("%s %s %s 买入记了两次" % k)
            seen.add(k)
            if w == "open":
                if k[:2] in held:
                    out.append("%s %s 同时持有两笔" % k[:2])
                held.add(k[:2])
    return out


def migrate():
    """一次性修正（12-20）：周六 12-19 记下的股票价格其实是周五 12-18 的收盘 → 文件和账本日期改回 12-18。可重复运行。"""
    for m in SESS:
        if m == "crypto":
            continue
        a, b = os.path.join(PXD, m, "2026-12-19.json"), os.path.join(PXD, m, "2026-12-18.json")
        if not os.path.exists(a):
            continue
        if os.path.exists(b):                        # 两份都有：12-19 是周六记下的最终收盘，覆盖到 12-18 上再删掉
            px = _load(b, {})
            px.update({k: v for k, v in _load(a, {}).items() if v})
            _save(b, px)
            os.remove(a)
        else:
            os.replace(a, b)
        print("迁移：%s 价格 12-19 → 12-18（周六记下的周五收盘）" % m)
    ybench = {"us": "SPY", "jp": "1306.T", "cn": "510300.SS", "hk": "2800.HK", "kr": "069500.KS", "tw": "0050.TW", "crypto": "BTC-USD"}
    for m in SESS:                                   # 早于 12-20 的价格文件没有基准：用 Yahoo 当天收盘补上
        for f in sorted(glob.glob(os.path.join(PXD, m, "*.json"))):
            px = _load(f, {})
            if BENCH[m] in px:
                continue
            day = os.path.basename(f)[:-5]
            try:
                pts = g.yahoo_hist(ybench[m])
                tz = ZoneInfo(SESS[m][0])
                c = [cl for t, cl in pts if datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d") == day]
                if c:
                    px[BENCH[m]] = [c[-1]] * 4
                    _save(f, px)
                    print("迁移：%s %s 补基准 %s = %s" % (m, day, BENCH[m], c[-1]))
            except Exception as e:
                print("迁移：%s %s 补基准失败 %r" % (m, day, e))
    p = os.path.join(PAPER, "ledger.json")
    led = _load(p, None)
    if led:
        n = 0
        for x in led.get("open", []) + led.get("closed", []):
            if x.get("m") != "crypto" and x.get("date") == "2026-12-19":
                x["date"] = "2026-12-18"; n += 1
        back = [x for x in led.get("closed", []) if x.get("m") != "crypto" and x.get("exit_date") == "2026-12-19"]
        for x in back:                               # 用同一天（周五）的最低价判了收盘买入的止损 → 假止损，恢复持仓
            led["closed"].remove(x)
            led["open"].append({k: v for k, v in x.items() if k not in ("exit", "exit_date", "why", "days", "net", "bench", "excess")})
            n += 1
        seen = set()                                 # 12-22 修：恢复假止损时系统已按规则重买过，11 笔玩法 B 重复记账 → 每笔只留一份
        for w in ("open", "closed"):
            keep = []
            for x in led.get(w, []):
                k = (x["rule"], x["sym"], x["date"])
                if x["date"] == "2026-12-18" and k in seen:
                    n += 1
                    continue
                seen.add(k); keep.append(x)
            led[w] = keep
        for x in led.get("closed", []):              # 老记录没有净收益：补上（没基准就不算超额）
            if x.get("net") is None and x.get("exit") and x.get("entry"):
                x["net"] = round(x["exit"] / x["entry"] - 1 - 2 * COST.get(x["m"], 0.003), 5); n += 1
        if n:
            _save(p, led)
            print("迁移：账本修正 %d 处（日期 12-19→12-18、假止损恢复、去重复、补净收益）" % n)


HL_MIN_VOL = 1e5          # HL 股票永续 24 小时成交额门槛（美元）
HL_MAX_DIFF = 0.3         # 和交易所收盘差 >30% 视为对错了（代码撞名/拆股），不用


def hl_capture(ref_close):
    """美股周末、盘后照常在 Hyperliquid（股票永续，7×24）和 IBKR 周末盘交易，但 TradingView 只给交易所收盘价。
    这里取 HL 各 HIP-3 交易所里成交额最大的那份标记价，作为"HL 实时价"单独显示；开仓/止损仍按交易所收盘价。
    ref_close: {代码: 交易所最新收盘} 用来剔除对不上的。→ 写 history/px/_hl.json {t, px:{代码:[价, 成交额, dex]}}"""
    import urllib.request
    def post(b):
        req = urllib.request.Request("https://api.hyperliquid.xyz/info", json.dumps(b).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    best = {}
    try:
        for dx in [x["name"] for x in post({"type": "perpDexs"}) if x]:
            m = post({"type": "metaAndAssetCtxs", "dex": dx})
            for u, c in zip(m[0]["universe"], m[1]):
                if u.get("isDelisted"):
                    continue
                n, px, vol = u["name"].split(":", 1)[-1], float(c.get("markPx") or 0), float(c.get("dayNtlVlm") or 0)
                if px > 0 and vol >= HL_MIN_VOL and vol > best.get(n, [0, 0])[1]:
                    best[n] = [px, round(vol), dx]
    except Exception as e:
        print("HL 实时价失败：%r" % e)
        return None
    out = {n: v for n, v in best.items() if n in ref_close and ref_close[n] and abs(v[0] / ref_close[n] - 1) <= HL_MAX_DIFF}
    doc = {"t": time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + 8 * 3600)), "px": out}
    _save(os.path.join(PXD, "_hl.json"), doc)
    return doc


def px_capture(results):
    """results: build.py 的 {(m, d, ck): res}"""
    tr = _load(os.path.join(PAPER, "tracked.json"), {})
    today = g.today_bj()
    for (m, d, ck), res in results.items():
        for x in res["items"] + res.get("next", []):
            tr[x["symbol"]] = {"m": m, "seen": today, "code": x.get("code"), "name": x.get("name")}
    for m, s in BENCH.items():
        tr[s] = {"m": m, "seen": today, "code": s.split(":")[-1], "name": "对照基准", "bench": True}
    cut = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    tr = {k: v for k, v in tr.items() if v["seen"] >= cut or v.get("bench")}
    _save(os.path.join(PAPER, "tracked.json"), tr)
    st = _load(os.path.join(PXD, "_status.json"), {})
    written = {}
    for m in g.MARKETS:
        syms = [k for k, v in tr.items() if v["m"] == m]
        if not syms:
            continue
        px = tv_ohlc(m, syms)
        if not px:
            continue
        day, live = session_day(m)
        d = os.path.join(PXD, m)
        prev_files = sorted(f for f in glob.glob(os.path.join(d, "*.json")) if os.path.basename(f)[:-5] < day)
        prev = _load(prev_files[-1], {}) if prev_files else {}
        common = [s for s in px if s in prev]
        same = sum(1 for s in common if prev[s] == px[s])
        if common and same >= 0.95 * len(common):
            continue                                  # 和上一个交易日一样：节假日没开市
        _save(os.path.join(d, day + ".json"), px)
        st[m] = {"day": day, "live": bool(live), "t": time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + 8 * 3600))}
        written[m] = (day, len(px), "盘中" if live and m != "crypto" else "")
        for f in prev_files[:-KEEP_DAYS]:
            os.remove(f)
    _save(os.path.join(PXD, "_status.json"), st)
    print("价格记录：", written or "无新交易日")
    day, last = latest_px("us")
    ref = {(tr.get(k) or {}).get("code") or k.split(":")[-1]: v[3] for k, v in last.items() if v and v[3]}
    hl = hl_capture(ref)
    if hl:
        print("HL 实时价：%d 只美股" % len(hl["px"]))
    return written


def px_days(m, after):
    """某市场 after 之后的交易日价格（按日期升序）"""
    fs = sorted(f for f in glob.glob(os.path.join(PXD, m, "*.json")))
    return [(os.path.basename(f)[:-5], f) for f in fs if os.path.basename(f)[:-5] > after]


def latest_px(m):
    fs = sorted(glob.glob(os.path.join(PXD, m, "*.json")))
    return (os.path.basename(fs[-1])[:-5], _load(fs[-1], {})) if fs else (None, {})


def _step(pos, bars):
    """按日推进一个持仓；bars=[(日期, [开,高,低,收], 基准收盘)]。净收益扣往返成本，超额 = 净收益 − 同期基准涨跌"""
    e = pos["entry"]
    cost = 2 * COST.get(pos["m"], 0.003)
    be = pos.get("bench_entry")
    n = 0

    def fin(day, px, why, bc):
        net = px / e - 1 - cost
        br = (bc / be - 1) if (be and bc) else None
        return dict(pos, exit_date=day, exit=px, why=why, days=n, net=round(net, 5),
                    bench=None if br is None else round(br, 5), excess=None if br is None else round(net - br, 5))
    for day, b, bc in bars:
        if not b or b[3] is None:
            continue
        n += 1
        o, h, l, c = [(x if x is not None else b[3]) for x in b]
        if pos["rule"] == "B":
            if l <= e * (1 + STOP):
                return fin(day, min(o, e * (1 + STOP)), "止损", bc)
            if h >= e * (1 + TAKE):
                return fin(day, max(o, e * (1 + TAKE)), "止盈", bc)
        if n >= HOLD:
            return fin(day, c, "到期", bc)
        net = c / e - 1 - cost
        br = (bc / be - 1) if (be and bc) else None
        pos = dict(pos, last=c, last_date=day, days=n, net=round(net, 5),
                   bench=None if br is None else round(br, 5), excess=None if br is None else round(net - br, 5))
    return pos


def auto_sim(results, force=False):
    migrate()
    led = _load(os.path.join(PAPER, "ledger.json"), {"open": [], "closed": [], "last": ""})
    if "last_day" not in led:                        # 首次启用"有新交易日才开仓"：当前最新交易日算已处理，避免把周末换进来的票按周五价补买
        led["last_day"] = {m: latest_px(m)[0] for m in g.MARKETS if latest_px(m)[0]}
    led.setdefault("skipped", [])
    now_bj = datetime.now(timezone(timedelta(hours=8)))
    today = now_bj.strftime("%Y-%m-%d")
    cache = {}

    def bars(m, after):
        if (m, after) not in cache:
            cache[(m, after)] = [(d, _load(f, {})) for d, f in px_days(m, after)]
        return cache[(m, after)]
    still = []
    for p in led["open"]:
        bm = BENCH.get(p["m"])
        if not p.get("bench_entry"):                   # 老仓位补上买入日的基准价
            f = _load(os.path.join(PXD, p["m"], p["date"] + ".json"), {})
            if f.get(bm):
                p["bench_entry"] = f[bm][3]
        q = _step({k: v for k, v in p.items() if k not in ("last", "last_date", "days", "net", "bench", "excess")},
                  [(d, px.get(p["sym"]), (px.get(bm) or [None] * 4)[3]) for d, px in bars(p["m"], p["date"])])
        (led["closed"] if "exit" in q else still).append(q)
    led["open"] = still
    if force or now_bj.hour >= 7:
        held = {(p["rule"], p["sym"]) for p in led["open"]}
        n_new = n_skip = 0
        for m in g.MARKETS:
            day, last_px = latest_px(m)
            if not day or day == led["last_day"].get(m):
                continue                                 # 这个市场没有新交易日（周末/节假日）：不开新仓
            live = (_load(os.path.join(PXD, "_status.json"), {}).get(m) or {}).get("live")
            if live and m != "crypto":
                continue                                 # 盘中价不当收盘价用：等收盘后再开
            res = next((r for (mm, d, ck), r in results.items() if mm == m and r.get("key") == SIM_KEY), None)
            if not res:
                continue
            prev_files = [f for d_, f in [(os.path.basename(x)[:-5], x) for x in sorted(glob.glob(os.path.join(PXD, m, "*.json")))] if d_ < day]
            prev = _load(prev_files[-1], {}) if prev_files else {}
            bm = BENCH[m]
            for rank, it in enumerate(res["items"][:10], 1):
                b = last_px.get(it["symbol"])
                price = b[3] if b and b[3] else None
                if not price:
                    continue
                pb = prev.get(it["symbol"])
                if m in LIMIT_UP and pb and pb[3] and price / pb[3] - 1 >= LIMIT_UP[m]:
                    n_skip += 1
                    led["skipped"].append({"m": m, "sym": it["symbol"], "code": it.get("code"), "date": day, "why": "涨停买不进"})
                    continue
                for rule in ("A", "B"):
                    if (rule, it["symbol"]) in held:
                        continue
                    led["open"].append({"rule": rule, "m": m, "sym": it["symbol"], "code": it.get("code"), "name": it.get("name"),
                                        "rank": rank, "ret90": round(it.get("ret") or 0, 1), "date": day, "entry": price, "opened": today,
                                        "bench_entry": (last_px.get(bm) or [None] * 4)[3]})
                    n_new += 1
            led["last_day"][m] = day
        led["skipped"] = led["skipped"][-500:]
        led["last"] = today
        if n_new or n_skip:
            print("规则自动模拟：新开 %d 笔，涨停买不进 %d 只" % (n_new, n_skip))
    _save(os.path.join(PAPER, "ledger.json"), led)
    publish(led)
    return led


def publish(led):
    """→ site/data/paper.json：每种玩法 × 每个市场的汇总（平均净收益、平均超额、胜率）+ 持仓（带最新价）/平仓"""
    st = _load(os.path.join(PXD, "_status.json"), {})
    lp = {m: latest_px(m) for m in g.MARKETS}
    HL = _load(os.path.join(PXD, "_hl.json"), {})

    def slim(p):
        x = {k: p.get(k) for k in ("rule", "m", "sym", "code", "name", "rank", "ret90", "date", "entry", "last", "last_date",
                                   "days", "exit", "exit_date", "why", "net", "bench", "excess")}
        if "exit" not in p:                              # 持仓：永远给最新价（哪怕还没有买入后的新交易日）
            day, px = lp.get(p["m"], (None, {}))
            b = px.get(p["sym"])
            if b and b[3]:
                x["now"], x["now_date"] = b[3], day
                x["now_live"] = bool((st.get(p["m"]) or {}).get("live")) and p["m"] != "crypto" and day == (st.get(p["m"]) or {}).get("day")
                h = (HL.get("px") or {}).get(p.get("code")) if p["m"] == "us" else None
                if h:                                    # HL 实时价（周末/盘后也在交易）：只显示和提醒，不触发止损
                    x["hl"], x["hl_t"] = h[0], HL.get("t")
                    x["hl_net"] = round(h[0] / p["entry"] - 1 - 2 * COST.get(p["m"], 0.003), 5)
                    x["hl_warn"] = ("已碰 −5% 止损线" if h[0] <= p["entry"] * (1 + STOP) else
                                    "已碰 +20% 止盈线" if h[0] >= p["entry"] * (1 + TAKE) else None) if p["rule"] == "B" else None
                if x.get("net") is None and day == p["date"]:   # 还在买入当天：按最新价算，指数同日不变
                    x["net"] = round(b[3] / p["entry"] - 1 - 2 * COST.get(p["m"], 0.003), 5)
                    x["bench"], x["excess"] = 0.0, x["net"]
        return x
    OPEN = [slim(p) for p in led["open"]]
    summ = {}
    for rule in ("A", "B"):
        for m in list(g.MARKETS) + ["all"]:
            op = [p for p in OPEN if p["rule"] == rule and (m == "all" or p["m"] == m)]
            cl = [p for p in led["closed"] if p["rule"] == rule and (m == "all" or p["m"] == m)]
            avg = lambda xs: round(100 * sum(xs) / len(xs), 2) if xs else None
            nc = [p["net"] for p in cl if p.get("net") is not None]
            xc = [p["excess"] for p in cl if p.get("excess") is not None]
            no = [p["net"] for p in op if p.get("net") is not None]
            xo = [p["excess"] for p in op if p.get("excess") is not None]
            summ["%s_%s" % (rule, m)] = {"open": len(op), "closed": len(cl), "avg_closed": avg(nc), "ex_closed": avg(xc),
                                         "win": round(100 * sum(1 for x in nc if x > 0) / len(nc), 1) if nc else None,
                                         "beat": round(100 * sum(1 for x in xc if x > 0) / len(xc), 1) if xc else None,
                                         "avg_open": avg(no), "ex_open": avg(xo)}

    _save(os.path.join(OUT, "paper.json"), {"updated": time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + 8 * 3600)),
                                            "since": min([p["opened"] for p in led["open"] + led["closed"]] or [""]),
                                            "rules": {"A": "照回测：持有 60 个交易日", "B": "照纪律：−5% 止损 / +20% 止盈，最长 60 个交易日"},
                                            "cost": COST, "bench": BENCH, "status": st,
                                            "summary": summ, "open": OPEN,
                                            "closed": [slim(p) for p in sorted(led["closed"], key=lambda p: p.get("exit_date") or "")[-300:]],
                                            "skipped": led.get("skipped", [])[-50:]})


def publish_px():
    """把价格记录复制到网站（网页的"我的模拟"用），附索引、状态、汇率、基准代码、成本"""
    idx = {}
    for m in g.MARKETS:
        fs = sorted(glob.glob(os.path.join(PXD, m, "*.json")))
        if not fs:
            continue
        od = os.path.join(OUT, "px", m)
        os.makedirs(od, exist_ok=True)
        for f in fs:
            with open(f, "rb") as a, open(os.path.join(od, os.path.basename(f)), "wb") as b:
                b.write(a.read())
        idx[m] = [os.path.basename(f)[:-5] for f in fs]
    fx = {}
    for c in {"USD", "JPY", "CNY", "HKD", "KRW", "TWD"}:
        try:
            fx[c] = g.fx_rate(c)
        except Exception:
            pass
    _save(os.path.join(OUT, "px", "index.json"), {"days": idx, "fx": fx, "status": _load(os.path.join(PXD, "_status.json"), {}),
                                                  "bench": BENCH, "cost": COST,
                                                  "hl": _load(os.path.join(PXD, "_hl.json"), {})})


def stale_markets(now=None):
    """自检用：股票市场最新价格文件落后于应有交易日 ≥2 个工作日 → [(市场, 最新, 应为)]（节假日可能误报）"""
    out = []
    for m in SESS:
        if m == "crypto":
            continue
        want, _ = session_day(m, now)
        day, _ = latest_px(m)
        if not day:
            continue
        d0, d1 = datetime.fromisoformat(day).date(), datetime.fromisoformat(want).date()
        gap = sum(1 for k in range(1, (d1 - d0).days + 1) if (d0 + timedelta(days=k)).weekday() < 5)
        if gap >= 2:
            out.append((m, day, want))
    return out
