#!/usr/bin/env python3
"""涨幅榜信号回测（GitHub Actions 每周跑一次）。
每个市场：从 TradingView 取市值≥1亿美元的普通股，按市值分层抽 ~500 只（加密取 ~150 个），拉 Yahoo 5 年复权日线；
每 5 个交易日模拟一次“当时的榜单前十 + 标签”，次日收盘买入，统计后 20/60 个交易日相对全池等权平均的超额收益。
局限：股票池是“今天还在的”股票（有幸存者偏差）；成本按市场粗略估计。"""
import bisect, json, os, random, sys, time
from concurrent.futures import ThreadPoolExecutor
import gainers as g

POOL_N = {"crypto": 150}
DEFAULT_POOL = 500
COST = {"us": 0.001, "jp": 0.001, "crypto": 0.002, "cn": 0.003, "hk": 0.003, "kr": 0.003, "tw": 0.004}
LIMIT_UP = {"cn": 0.095, "tw": 0.095}          # 次日涨停买不进 → 跳过
PERIODS = (30, 90, 120, 180)
HS = (20, 60)
TAGS = ("top", "gong", "high", "short", "fall", "hot", "clean")

def pool(mkey):
    m = g.MARKETS[mkey]
    if mkey == "crypto":
        cols = ["name", "description", "close", "base_currency", "market_cap_calc", "crypto_common_categories"]
        flt = [{"left": "market_cap_calc", "operation": "egreater", "right": g.CRYPTO_MIN_CAP},
               {"left": "24h_vol_cmc", "operation": "egreater", "right": g.CRYPTO_MIN_VOL}]
        sort = "market_cap_calc"
    else:
        cols = ["name", "description", "close", "exchange", "market_cap_basic"]
        flt = [{"left": "type", "operation": "equal", "right": "stock"},
               {"left": "typespecs", "operation": "has", "right": ["common"]},
               {"left": "is_primary", "operation": "equal", "right": True},
               {"left": "exchange", "operation": "in_range", "right": m["ex"]},
               {"left": "market_cap_basic", "operation": "egreater", "right": 1e8 * g.fx_rate(m["ccy"])}]
        sort = "market_cap_basic"
    d = g.http_json("https://scanner.tradingview.com/%s/scan" % m["tv"],
                    {"columns": cols, "filter": flt, "range": [0, 9000],
                     "sort": {"sortBy": sort, "sortOrder": "desc"}}, timeout=40)
    rows = []
    for row in d["data"]:
        r = dict(zip(cols, row["d"])); r["tv"] = row["s"]
        desc = r.get("description") or ""
        if mkey == "crypto" and (g.CRYPTO_EXCLUDE & set(r.get("crypto_common_categories") or [])
                                 or g.re.search(r"tokeni[sz]ed|xstock|wrapped|staked|bridged|\bgold\b", desc, g.re.I)):
            continue
        rows.append(r)
    n = POOL_N.get(mkey, DEFAULT_POOL)
    if len(rows) > n:                       # 按市值分层等距抽样，大中小盘都有
        step = len(rows) / n
        rows = [rows[int(i * step)] for i in range(n)]
    return rows

def yahoo5y(sym):
    for i in range(3):
        try:
            d = g.http_json("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=5y&interval=1d"
                            % g.urllib.parse.quote(sym), timeout=20)
            res = d["chart"]["result"][0]
            ts = res.get("timestamp") or []
            adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or res["indicators"]["quote"][0]["close"]
            return [(t // 86400, c) for t, c in zip(ts, adj) if c]
        except g.urllib.error.HTTPError as e:
            if e.code == 404:
                return []
            time.sleep(2 + 2 * i)
        except Exception:
            time.sleep(1 + i)
    return []

def binance5y(base):
    """币安公开行情镜像（GitHub Actions 在美国也能用）翻页取约 5 年日线；2026-12-19 起加密回测改用它（Yahoo 只映射到 39 个币）"""
    out, start = [], int((time.time() - 5 * 365 * 86400) * 1000)
    for _ in range(3):
        try:
            d = g.http_json("https://data-api.binance.vision/api/v3/klines?symbol=%sUSDT&interval=1d&limit=1000&startTime=%d" % (base, start), timeout=20)
        except Exception:
            break
        if not d:
            break
        out += [(int(k[0] / 1000) // 86400, float(k[4])) for k in d]
        if len(d) < 1000:
            break
        start = int(d[-1][0]) + 86400000
    return out

def load(mkey, rows):
    def one(r):
        if mkey == "crypto":
            pts = binance5y(r.get("base_currency") or r["name"][:-3])
            if len(pts) > 300 and r.get("close") and abs(pts[-1][1] / r["close"] - 1) < 0.35:
                return r["tv"], pts
        for sym in g.yahoo_symbol(mkey, r):
            pts = yahoo5y(sym)
            if len(pts) > 300 and r.get("close") and abs(pts[-1][1] / r["close"] - 1) < 0.35:
                return r["tv"], pts
        return r["tv"], None
    with ThreadPoolExecutor(max_workers=6) as ex:
        out = dict(x for x in ex.map(one, rows) if x[1])
    bad = [s for s, pts in out.items()            # 单日 +150% / -75% 多半是合股拆股没复权等数据错误
           if any(not (-0.75 < pts[i][1] / pts[i - 1][1] - 1 < 1.5) for i in range(1, len(pts)))]
    for s in bad:
        out.pop(s)
    print(mkey, "剔除疑似错误数据", len(bad), flush=True)
    return out

def pct_map(vals):
    arr = sorted((v, k) for k, v in vals.items() if v is not None)
    n = len(arr)
    return {k: (100.0 * i / (n - 1) if n > 1 else 50.0) for i, (_, k) in enumerate(arr)}

def run_market(mkey):
    t0 = time.time()
    rows = pool(mkey)
    S = load(mkey, rows)
    print(mkey, "池", len(rows), "有日线", len(S), "%.0fs" % (time.time() - t0), flush=True)
    if len(S) < 30:
        return None
    days = {s: [p[0] for p in v] for s, v in S.items()}
    px = {s: [p[1] for p in v] for s, v in S.items()}
    cnt = {}
    for v in days.values():
        for d in v:
            cnt[d] = cnt.get(d, 0) + 1
    ref = sorted(d for d, c in cnt.items() if c >= 0.5 * len(S))
    def at(s, d, tol=5):
        i = bisect.bisect_right(days[s], d) - 1
        if i < 0 or d - days[s][i] > tol:
            return None, None
        return i, px[s][i]
    obs = {(p, t): {h: [] for h in HS} for p in PERIODS for t in TAGS}   # [(日期序号, 超额)]
    rs90 = {h: [] for h in HS}
    start = next(i for i, d in enumerate(ref) if d - ref[0] >= 380)
    for k in range(start, len(ref) - max(HS) - 1, 5):
        t, t1 = ref[k], ref[k + 1]
        feats, fwd = {}, {}
        for s in S:
            i, c = at(s, t)
            if i is None or i < 25:
                continue
            f = {}
            for p in (30, 90, 120, 180, 365):
                j = bisect.bisect_right(days[s], t - p) - 1
                f[p] = c / px[s][j] - 1 if j >= 0 and t - p - days[s][j] <= 7 and px[s][j] > 0 else None
            j365 = bisect.bisect_left(days[s], t - 365)
            f["hi"] = max(px[s][j365:i + 1])
            f["ma20"] = sum(px[s][i - 19:i + 1]) / 20
            f["maxday"] = max(px[s][x] / px[s][x - 1] - 1 for x in range(i - 4, i + 1))
            f["c"] = c
            feats[s] = f
            i1, c1 = at(s, t1)
            if i1 is None:
                continue
            if mkey in LIMIT_UP and c1 / c - 1 >= LIMIT_UP[mkey]:
                f["nobuy"] = True
            fr = {}
            for h in HS:
                kk = k + 1 + h
                if kk < len(ref):
                    _, ch = at(s, ref[kk])
                    if ch:
                        fr[h] = ch / c1 - 1
            fwd[s] = fr
        if len(feats) < 25:
            continue
        pc = {p: pct_map({s: f[p] for s, f in feats.items()}) for p in (30, 90, 180, 365)}
        raw = {}
        for s in feats:
            parts = [(pc[30].get(s), .2), (pc[90].get(s), .4), (pc[180].get(s), .2), (pc[365].get(s), .2)]
            w = sum(wt for v, wt in parts if v is not None)
            raw[s] = sum(v * wt for v, wt in parts if v is not None) / w if w >= .6 else None
        rs = pct_map(raw)
        bench = {h: sorted(fr[h] for fr in fwd.values() if h in fr) for h in HS}
        if any(len(v) < 20 for v in bench.values()):
            continue
        clip = {h: (v[int(len(v) * .01)], v[int(len(v) * .99) - 1]) for h, v in bench.items()}   # 1%/99% 截尾
        for fr in fwd.values():
            for h in list(fr):
                fr[h] = min(max(fr[h], clip[h][0]), clip[h][1])
        bmean = {h: sum(min(max(x, clip[h][0]), clip[h][1]) for x in v) / len(v) for h, v in bench.items()}
        cost = COST[mkey]
        def add(key, s):
            if s not in fwd or feats[s].get("nobuy"):
                return
            for h in HS:
                if h in fwd[s]:
                    key[h].append((k, fwd[s][h] - cost - bmean[h]))
        for s, v in rs.items():
            if v >= 90:
                add(rs90, s)
        for p in PERIODS:
            cand = sorted((f[p], s) for s, f in feats.items() if f[p] is not None)[-10:]
            for _, s in cand:
                f = feats[s]
                p30, p90, p180 = pc[30].get(s), pc[90].get(s), pc[180].get(s)
                fh = f["c"] / f["hi"] - 1
                tg = {"top": True,
                      "gong": None not in (p30, p90, p180) and min(p30, p90, p180) >= 80,
                      "high": fh >= -0.05,
                      "short": p30 is not None and p180 is not None and p30 >= 95 and p180 < 50,
                      "fall": fh <= -0.25,
                      "hot": f["c"] / f["ma20"] - 1 > 0.6 or f["maxday"] > 0.5}
                tg["clean"] = not (tg["short"] or tg["fall"] or tg["hot"])
                for t_, on in tg.items():
                    if on:
                        add(obs[(p, t_)], s)
    def stats(lst, h=60):
        if len(lst) < 30:
            return {"n": len(lst)}
        vals = [v for _, v in lst]
        by = {}
        for k_, v in lst:
            by.setdefault(k_, []).append(v)
        keys = sorted(by)
        # 2026-12-19 审核：持有 h 天、每 5 天调仓 → 相邻调仓日的持有期重叠。按"连续 h/5 个调仓日"为一块整块重抽（分块自助法），
        # 同时处理同一天多只股票相关和相邻样本重叠；原来只按单个调仓日重抽，区间偏窄、"显著"偏乐观。
        B = max(1, h // 5)
        blocks = [keys[i:i + B] for i in range(0, len(keys), B)]
        rnd = random.Random(42)
        boots = []
        for _ in range(400):
            sm = n_ = 0
            for blk in (rnd.choice(blocks) for _ in blocks):
                for kk in blk:
                    sm += sum(by[kk]); n_ += len(by[kk])
            boots.append(sm / n_)
        boots.sort()
        sv = sorted(vals)
        return {"n": len(vals), "dates": len(keys), "mean": round(sum(vals) / len(vals) * 100, 2),
                "med": round(sv[len(sv) // 2] * 100, 2), "win": round(100.0 * sum(1 for v in vals if v > 0) / len(vals), 1),
                "lo": round(boots[10] * 100, 2), "hi": round(boots[389] * 100, 2)}
    res = {str(p): {t_: {str(h): stats(obs[(p, t_)][h], h) for h in HS} for t_ in TAGS} for p in PERIODS}
    res["rs90"] = {str(h): stats(rs90[h], h) for h in HS}
    from datetime import date
    span = "%s ~ %s" % (date.fromordinal(ref[start] + 719163), date.fromordinal(ref[len(ref) - max(HS) - 2] + 719163))
    print(mkey, "完成", span, "%.0fs" % (time.time() - t0), flush=True)
    return {"pool": len(S), "span": span, "res": res}

if __name__ == "__main__":
    out_path = sys.argv[1] if len(sys.argv) > 1 else "backtest.json"
    mk = sys.argv[2:] or list(g.MARKETS)
    if os.environ.get("BT_SMALL"):
        DEFAULT_POOL = POOL_N["crypto"] = int(os.environ["BT_SMALL"])
    out = {"generated": time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600)),
           "cost": COST, "markets": {}}
    for m in mk:
        try:
            r = run_market(m)
            if r:
                out["markets"][m] = r
        except Exception as e:
            print("FAIL", m, repr(e), flush=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("写出", out_path, list(out["markets"]))
