#!/usr/bin/env python3
"""市值排名突破研究（GitHub Actions 上跑，一个市场一个 job）。
用法: python rankbt.py 输出.json us|cn|hk

股票池: TradingView 今天市值≥1亿美元的普通股（全量，不抽样，因为排名必须用全市场）。
日线: Yahoo 5 年 close(仅拆股调整, 用来算市值) / adjclose(含分红, 用来算收益) / volume。
两种历史市值:
  cur  = 当日 close × 今天的总股本（简单，但股本变动有前视；排名变化≈相对涨跌）
  hist = 当日 close × 今天的总股本 × Yahoo 历史股本/最新股本（季报滞后60天、年报滞后90天才生效，最早一期往前回填）
事件:
  enterN  首次进入前N名: 今天≤N, 过去120个交易日都在N名外
  exitN   跌出前N名:     今天>N,  过去120个交易日都在N名内
  riseX   60天市值排名百分位上升≥X个百分点（首次触发，同一只60天冷却）
收益: 事件日 t 的次日收盘买入, 持有 h=20/60/120 个交易日, adjclose 收益, 每日全池 1%/99% 截尾。
  mkt = 收益 - 成本 - 全池等权平均
  ctl = 收益 - 成本 - 对照组平均（同日、60天涨幅同一全市场十分位、排名在 N/2~2N（rise 事件: 同一排名十分位）、当天无同类事件）
显著性: 按 max(20,h) 个交易日分块的自助法 95% 区间（处理同期事件相关和持有期重叠）。
"""
import json, os, sys, time, random
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import gainers as g

COST = {"us": 0.001, "cn": 0.003, "hk": 0.003, "jp": 0.001, "kr": 0.003, "tw": 0.004}
INDEX = {"us": "^GSPC", "cn": "000001.SS", "hk": "^HSI", "jp": "^N225", "kr": "^KS11", "tw": "^TWII"}
LIMIT_UP = {"cn": 0.095, "tw": 0.095}
NS = (50, 100, 300, 500)
RISES = (10, 20, 40)
HS = (20, 60, 120)
LOOK = 120
HOLD = 60

def universe(mk):
    m = g.MARKETS[mk]
    cols = ["name", "description", "close", "market_cap_basic", "sector", "exchange"]
    flt = [{"left": "type", "operation": "equal", "right": "stock"},
           {"left": "typespecs", "operation": "has", "right": ["common"]},
           {"left": "is_primary", "operation": "equal", "right": True},
           {"left": "exchange", "operation": "in_range", "right": m["ex"]},
           {"left": "market_cap_basic", "operation": "egreater", "right": 1e8 * g.fx_rate(m["ccy"])}]
    d = g.http_json("https://scanner.tradingview.com/%s/scan" % m["tv"],
                    {"columns": cols, "filter": flt, "range": [0, 9000],
                     "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"}}, timeout=40)
    rows = []
    for row in d["data"]:
        r = dict(zip(cols, row["d"])); r["tv"] = row["s"]
        if r.get("close") and r.get("market_cap_basic"):
            rows.append(r)
    return rows

def yget(url):
    for i in range(4):
        try:
            return g.http_json(url, timeout=20)
        except g.urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(2 + 3 * i)
        except Exception:
            time.sleep(1 + i)
    return None

def chart(sym):
    d = yget("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=5y&interval=1d&events=split"
             % g.urllib.parse.quote(sym))
    try:
        res = d["chart"]["result"][0]
    except Exception:
        return None
    try:
        ts = res.get("timestamp") or []
        q = res["indicators"]["quote"][0]
        adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or q["close"]
        out = [(t // 86400, c, a, v or 0) for t, c, a, v in zip(ts, q["close"], adj, q["volume"]) if c and a]
    except Exception:
        return None
    splits = [(s["date"] // 86400, s["numerator"] / s["denominator"])
              for s in ((res.get("events") or {}).get("splits") or {}).values() if s.get("denominator")]
    return out, splits

def shares_hist(sym):
    d = yget("https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/%s"
             "?type=quarterlyOrdinarySharesNumber,annualOrdinarySharesNumber&period1=1400000000&period2=1900000000"
             % g.urllib.parse.quote(sym))
    pts = []
    try:
        for r in d["timeseries"]["result"]:
            t = r["meta"]["type"][0]
            lag = 60 if t.startswith("quarterly") else 90
            for x in r.get(t) or []:
                if x and x.get("reportedValue", {}).get("raw"):
                    y, mo, dd = map(int, x["asOfDate"].split("-"))
                    import datetime
                    day = datetime.date(y, mo, dd).toordinal() - 719163
                    pts.append((day + lag, day, float(x["reportedValue"]["raw"])))
    except Exception:
        return []
    return sorted(pts)

def fetch(mk, rows):
    def one(r):
        for sym in g.yahoo_symbol(mk, r):
            c = chart(sym)
            if c and len(c[0]) > 150 and abs(c[0][-1][1] / r["close"] - 1) < 0.35:
                return r["tv"], (c, shares_hist(sym))
        return r["tv"], None
    with ThreadPoolExecutor(max_workers=6) as ex:
        return {k: v for k, v in ex.map(one, rows) if v}

def rowrank(X):
    """每行降序名次（1=最大），NaN 保持 NaN；以及每行有效个数"""
    T, N = X.shape
    Y = np.where(np.isnan(X), -np.inf, X)
    order = np.argsort(-Y, axis=1, kind="stable")
    R = np.empty((T, N))
    R[np.arange(T)[:, None], order] = np.arange(1, N + 1)
    R[np.isnan(X)] = np.nan
    return R, (~np.isnan(X)).sum(1)

def wsum(B, w):
    """B[k] 之前 w 天（不含 k）的和"""
    cs = np.vstack([np.zeros((1, B.shape[1])), np.cumsum(B, 0)])
    out = np.full(B.shape, np.nan)
    out[w:] = cs[w:-1] - cs[:-w - 1]
    return out

def stats(lst, h):
    """lst: [(k, v)]"""
    n = len(lst)
    if n < 20:
        return {"n": n}
    ks = np.array([k for k, _ in lst]); vs = np.array([v for _, v in lst])
    blk = ks // max(20, h)
    ub, inv = np.unique(blk, return_inverse=True)
    s = np.bincount(inv, vs); c = np.bincount(inv)
    rng = np.random.default_rng(42)
    idx = rng.integers(0, len(ub), (1000, len(ub)))
    boots = np.sort(s[idx].sum(1) / c[idx].sum(1))
    return {"n": n, "blocks": int(len(ub)), "mean": round(float(vs.mean()) * 100, 2),
            "med": round(float(np.median(vs)) * 100, 2), "win": round(float((vs > 0).mean()) * 100, 1),
            "lo": round(float(boots[25]) * 100, 2), "hi": round(float(boots[974]) * 100, 2)}

def run(mk):
    t0 = time.time()
    rows = universe(mk)
    print(mk, "股票池", len(rows), flush=True)
    data = fetch(mk, rows)
    print(mk, "有日线", len(data), "%.0fs" % (time.time() - t0), flush=True)
    meta = {r["tv"]: r for r in rows if r["tv"] in data}
    syms = list(meta)
    # 剔除疑似错误序列
    bad = set()
    for s in syms:
        a = np.array([p[2] for p in data[s][0][0]])
        rr = a[1:] / a[:-1] - 1
        if len(rr) and (rr.max() >= 1.5 or rr.min() <= -0.75):
            bad.add(s)
    syms = [s for s in syms if s not in bad]
    print(mk, "剔除疑似错误", len(bad), flush=True)
    cnt = {}
    for s in syms:
        for p in data[s][0][0]:
            cnt[p[0]] = cnt.get(p[0], 0) + 1
    mx = max(cnt.values())
    ref = np.array(sorted(d for d, c in cnt.items() if c >= 0.3 * mx))
    T, N = len(ref), len(syms)
    C = np.full((T, N), np.nan); A = C.copy(); V = np.zeros((T, N))
    SH = np.full((T, N), np.nan)
    share_ok = 0
    for j, s in enumerate(syms):
        (pts, splits), sh = data[s]
        days = np.array([p[0] for p in pts])
        pos = np.searchsorted(ref, days)
        okm = (pos < T) & (ref[np.minimum(pos, T - 1)] == days)
        C[pos[okm], j] = np.array([p[1] for p in pts])[okm]
        A[pos[okm], j] = np.array([p[2] for p in pts])[okm]
        V[pos[okm], j] = np.array([p[1] * p[3] for p in pts])[okm]
        # 前向填充最多 5 天（停牌/假期不一致）
        first = pos[okm][0] if okm.any() else T
        last_i = -99; lastc = lasta = np.nan
        for k in range(first, T):
            if not np.isnan(C[k, j]):
                last_i, lastc, lasta = k, C[k, j], A[k, j]
            elif k - last_i <= 5:
                C[k, j], A[k, j] = lastc, lasta
        cur_sh = meta[s]["market_cap_basic"] / meta[s]["close"]
        ratio = np.ones(T)
        if sh:
            latest = sh[-1][2]
            vals = []
            for eff, asof, v in sh:
                f = v / latest
                for sd, sr in splits:          # 若 Yahoo 股本没做拆股调整，按拆股比例还原
                    if sd > asof and abs(f * sr - 1) < abs(f - 1) and abs(f * sr - 1) < 0.15:
                        f *= sr
                vals.append((eff, f))
            vals = [(e, f) for e, f in vals if 0.2 <= f <= 5]
            if vals:
                share_ok += 1
                effs = np.array([e for e, _ in vals]); fs = np.array([f for _, f in vals])
                ii = np.searchsorted(effs, ref, side="right") - 1
                ratio = np.where(ii >= 0, fs[np.maximum(ii, 0)], fs[0])
        SH[:, j] = cur_sh * ratio
        SH[:, j] = np.where(np.isnan(SH[:, j]), cur_sh, SH[:, j])
    dev = np.nanmax(np.abs(np.log(SH / SH[-1:, :])), 0)
    share_dev = {"gt10": int((dev > np.log(1.1)).sum()), "gt30": int((dev > np.log(1.3)).sum()), "n": N}
    CUR_SH = np.array([meta[s]["market_cap_basic"] / meta[s]["close"] for s in syms])
    caps = {"cur": C * CUR_SH[None, :], "hist": C * SH}
    print(mk, "矩阵", T, "x", N, "有历史股本", share_ok, "%.0fs" % (time.time() - t0), flush=True)

    # 收益
    D = A[1:] / A[:-1] - 1
    D = np.vstack([np.full((1, N), np.nan), D])
    D = np.clip(D, -0.5, 1.0)
    F = {}
    for h in HS:
        f = np.full((T, N), np.nan)
        if T > h + 1:
            f[:T - 1 - h] = A[1 + h:] / A[1:T - h] - 1
        lo = np.nanpercentile(f, 1, axis=1, keepdims=True)
        hi = np.nanpercentile(f, 99, axis=1, keepdims=True)
        f = np.clip(f, lo, hi)
        F[h] = f
    BM = {h: np.nanmean(F[h], 1) for h in HS}
    nobuy = np.zeros((T, N), bool)
    if mk in LIMIT_UP:
        nb = np.full((T, N), False)
        nb[:-1] = (A[1:] / A[:-1] - 1) >= LIMIT_UP[mk]
        nobuy = nb
    R60 = np.full((T, N), np.nan); R60[60:] = A[60:] / A[:-60] - 1
    with np.errstate(invalid="ignore"):
        rr60, n60 = rowrank(R60)
        dec60 = np.floor((rr60 - 1) / np.maximum(n60[:, None], 1) * 10)        # 0=涨幅最大
    # 成交额放量: 近20日均额 / 之前60日均额
    Vz = np.nan_to_num(V)
    dv20 = wsum(Vz, 20); dv20[:-1] = dv20[1:]          # 含当天的近 20 日
    dvp = np.full((T, N), np.nan); dvp[20:] = wsum(Vz, 60)[:-20] if T > 20 else np.nan
    with np.errstate(invalid="ignore", divide="ignore"):
        vr = (dv20 / 20) / (dvp / 60)                   # 日均成交额之比
    # 大盘环境
    regime = np.full(T, np.nan)
    ic = chart(INDEX[mk])
    if ic and len(ic[0]) > 300:
        ip = {p[0]: p[1] for p in ic[0]}
        iser = np.array([ip.get(d, np.nan) for d in ref])
        for k in range(1, T):
            if np.isnan(iser[k]):
                iser[k] = iser[k - 1]
        for k in range(200, T):
            w = iser[k - 199:k + 1]
            if np.isnan(iser[k]) or np.isnan(w).sum() > 20:
                continue
            regime[k] = 1.0 if iser[k] >= np.nanmean(w) else 0.0
    sector = [meta[s].get("sector") or "其他" for s in syms]
    cost = COST[mk]
    start = max(LOOK, 61)

    out_ver = {}
    evsets = {}
    for ver, CAP in caps.items():
        with np.errstate(invalid="ignore"):
            R, n = rowrank(CAP)
            P = 100 * (1 - (R - 1) / np.maximum(n[:, None] - 1, 1))
        valid = ~np.isnan(R)
        vcount = wsum(valid.astype(float), LOOK)
        events = {}     # key -> list of (k, j)
        band = {}
        for Nn in NS:
            if Nn * 1.2 > N:
                continue
            inN = valid & (R <= Nn)
            win = wsum(inN.astype(float), LOOK)
            ent = inN & (win == 0) & (vcount >= LOOK - 10)
            ext = valid & ~inN & (win == LOOK)
            ent[:start] = False; ext[:start] = False
            events["enter%d" % Nn] = (ent, (Nn / 2, Nn * 2))
            events["exit%d" % Nn] = (ext, (Nn / 2, Nn * 2))
        dP = np.full((T, N), np.nan); dP[60:] = P[60:] - P[:-60]
        for th in RISES:
            hit = np.nan_to_num(dP) >= th
            ev = np.zeros((T, N), bool)
            for j in range(N):
                ks = np.nonzero(hit[:, j])[0]
                lastk = -999
                for k in ks:
                    if k >= start and k - lastk > 60 and not hit[k - 1, j]:
                        ev[k, j] = True
                        lastk = k
            events["rise%d" % th] = (ev, None)
        with np.errstate(invalid="ignore"):
            pdec = np.floor((100 - np.nan_to_num(P, nan=-1)) / 10.0001)
        res, cond, strat = {}, {}, {}
        for key, (EV, bd) in events.items():
            ks, js = np.nonzero(EV)
            evsets[(ver, key)] = set(zip(ks.tolist(), js.tolist()))
            mkt = {h: [] for h in HS}; ctl = {h: [] for h in HS}
            cbuck = {}
            buy = key.startswith(("enter", "rise"))
            for k, j in zip(ks, js):
                if buy and nobuy[k, j]:
                    continue
                if np.isnan(dec60[k, j]):
                    continue
                if bd:
                    cm = (dec60[k] == dec60[k, j]) & (R[k] >= bd[0]) & (R[k] <= bd[1]) & ~EV[k]
                else:
                    cm = (dec60[k] == dec60[k, j]) & (pdec[k] == pdec[k, j]) & ~EV[k]
                c = cost if buy else 0.0
                tags = []
                if buy:
                    v = vr[k, j]
                    if not np.isnan(v):
                        tags.append("vol:" + ("放量" if v >= 1.5 else "未放量"))
                    r6 = R60[k, j]
                    tags.append("run:" + ("<20%" if r6 < 0.2 else "20-50%" if r6 < 0.5 else "≥50%"))
                    tags.append("sec:" + sector[j])
                    if not np.isnan(regime[k]):
                        tags.append("reg:" + ("大盘在200日线上" if regime[k] else "大盘在200日线下"))
                for h in HS:
                    fv = F[h][k, j]
                    if np.isnan(fv):
                        continue
                    m_ = fv - c - BM[h][k]
                    mkt[h].append((k, m_))
                    cv = F[h][k][cm]
                    cv = cv[~np.isnan(cv)]
                    if len(cv) >= 3:
                        ctl[h].append((k, fv - c - cv.mean()))
                        for tg in tags:
                            cbuck.setdefault(tg, {x: [] for x in HS})[h].append((k, m_, fv - c - cv.mean()))
            res[key] = {str(h): {"mkt": stats(mkt[h], h), "ctl": stats(ctl[h], h)} for h in HS}
            if cbuck:
                cond[key] = {tg: {str(h): {"mkt": stats([(a, b) for a, b, _ in v[h]], h),
                                           "ctl": stats([(a, c_) for a, _, c_ in v[h]], h)} for h in HS}
                             for tg, v in cbuck.items()}
            if buy:
                strat[key] = simulate(ks, js, D, nobuy, cost, ref)
        out_ver[ver] = {"events": res, "cond": cond, "strat": strat}
        print(mk, ver, "完成", {k: len(v) for k, v in [(kk, evsets[(ver, kk)]) for kk in events]},
              "%.0fs" % (time.time() - t0), flush=True)
    overlap = {}
    for key in out_ver["hist"]["events"]:
        a, b = evsets.get(("hist", key), set()), evsets.get(("cur", key), set())
        bj = {}
        for k, j in b:
            bj.setdefault(j, []).append(k)
        near = sum(1 for k, j in a if any(abs(k - x) <= 10 for x in bj.get(j, ())))
        overlap[key] = {"hist": len(a), "cur": len(b), "both": len(a & b), "near10": near}
    import datetime
    dd = lambda k: str(datetime.date.fromordinal(int(ref[k]) + 719163))
    return {"pool": len(rows), "used": N, "bad": len(bad), "shares_hist": share_ok, "share_dev": share_dev,
            "span": "%s ~ %s" % (dd(start), dd(T - 1)), "start": dd(0), "overlap": overlap,
            "bench_ann": None, "versions": out_ver}

def simulate(ks, js, D, nobuy, cost, ref):
    """信号次日收盘买入、每笔等额资金、买入后不再平衡、持有 HOLD 天；空仓日按基准计（超额 0）。
    基准 = 全池等权、每 HOLD 天再平衡一次（与事件研究的买入持有口径一致，避免每日再平衡的价差反弹假收益）"""
    T, N = D.shape
    Dz = np.nan_to_num(D)
    before = np.zeros(T); after = np.zeros(T); cn = np.zeros(T); trades = []
    for k, j in zip(ks, js):
        if nobuy[k, j] or k + 2 >= T:
            continue
        a, b = k + 2, min(T, k + 2 + HOLD)
        gv = np.cumprod(1 + Dz[a:b, j])
        prev = np.concatenate([[1.0], gv[:-1]])
        before[a:b] += prev; after[a:b] += gv; cn[a:b] += 1
        after[a] -= cost                      # 往返成本在买入时一次扣
        trades.append(gv[-1] - 1 - cost)
    bench = np.zeros(T)
    for a in range(1, T, HOLD):
        b = min(T, a + HOLD)
        alive = ~np.isnan(D[a:b]).all(0)
        gv = np.cumprod(1 + Dz[a:b][:, alive], 0)
        prev = np.vstack([np.ones((1, gv.shape[1])), gv[:-1]])
        bench[a:b] = gv.sum(1) / prev.sum(1) - 1
    with np.errstate(invalid="ignore", divide="ignore"):
        port = np.where(cn > 0, after / np.maximum(before, 1e-9) - 1, bench)
    s0 = LOOK + 2
    port, bench_, cn_ = port[s0:], bench[s0:], cn[s0:]
    if len(port) < 100:
        return {}
    ex = port - bench_
    yrs = len(port) / 252
    cp, cb = np.cumprod(1 + port), np.cumprod(1 + bench_)
    rel = cp / cb
    mdd = float((rel / np.maximum.accumulate(rel) - 1).min())
    import datetime
    curve = [[str(datetime.date.fromordinal(int(ref[s0 + i]) + 719163))[:7], round(float(cp[i]), 3), round(float(cb[i]), 3)]
             for i in range(0, len(cp), 21)] + [[str(datetime.date.fromordinal(int(ref[-1]) + 719163))[:7],
                                                  round(float(cp[-1]), 3), round(float(cb[-1]), 3)]]
    # 按年超额
    yearly = {}
    for i in range(len(port)):
        y = str(datetime.date.fromordinal(int(ref[s0 + i]) + 719163))[:4]
        yearly.setdefault(y, [1.0, 1.0])
        yearly[y][0] *= 1 + port[i]; yearly[y][1] *= 1 + bench_[i]
    sd = ex.std()
    return {"ann": round((cp[-1] ** (1 / yrs) - 1) * 100, 1), "bench": round((cb[-1] ** (1 / yrs) - 1) * 100, 1),
            "ir": round(float(ex.mean() / sd * np.sqrt(252)) if sd > 0 else 0, 2),
            "t": round(float(ex.mean() / sd * np.sqrt(len(ex))) if sd > 0 else 0, 2),
            "mdd": round(mdd * 100, 1), "invested": round(float((cn_ > 0).mean()) * 100, 1),
            "avg_n": round(float(cn_[cn_ > 0].mean()) if (cn_ > 0).any() else 0, 1),
            "trades": len(trades), "trade_med": round(float(np.median(trades)) * 100, 1) if trades else None,
            "trade_win": round(float((np.array(trades) > 0).mean()) * 100, 1) if trades else None,
            "top10": round(float(np.sort(trades)[-10:].sum() / np.sum(trades) * 100)) if trades and np.sum(trades) > 0 else None,
            "yearly": {y: round((v[0] / v[1] - 1) * 100, 1) for y, v in yearly.items()},
            "curve": curve}

if __name__ == "__main__":
    out_path, mk = sys.argv[1], sys.argv[2]
    small = int(os.environ.get("RB_SMALL", "0"))
    if small:
        _u = universe
        universe = lambda m: _u(m)[:small]
    r = run(mk)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"generated": time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600)),
                   "market": mk, "cost": COST[mk], **r}, f, ensure_ascii=False, separators=(",", ":"))
    print("写出", out_path)
