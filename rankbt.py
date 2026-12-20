#!/usr/bin/env python3
"""美股大盘股「市值排名突破」研究（GitHub Actions 上跑）。
用法: python rankbt.py 输出.json

股票池: TradingView 今天市值≥1亿美元的美股普通股（全量，排名要用全市场算）。
日线: Yahoo 10 年 close(仅拆股调整, 算市值) / adjclose(含分红, 算收益) / volume。
两种历史市值:
  cur  = 当日 close × 今天总股本
  hist = 当日 close × 今天总股本 × Yahoo 历史股本/最新股本（季报滞后60天、年报90天生效；
         Yahoo 只有约 4 年股本，更早用最早一期回填 → 2022 年以前 hist ≈ cur）
只研究「有关注度」的大盘股: 事件发生时市值排名在前 TIER(500) 名以内（或刚进入）。
事件:
  enterN / exitN  首次进入 / 跌出前N名（过去120个交易日都在外 / 都在内）, N=20,50,100,200,300,500
  jumpX           60天前排名 / 今天排名 ≥ X（如 400→200 为 2 倍），今天在前500，首次触发、60天冷却
  high            市值排名比过去 250 日最好名次再提升 10% 以上，今天在前500，60天冷却
  mom             纯动量基准: 每 20 个交易日，前500名中 60天涨幅前 10%
收益: 事件次日收盘买入, 持有 h=20/60/120 天, 前1000名内每日 1%/99% 截尾。
  mkt = 收益 - 成本 - 当日前500名等权平均
  ctl = 收益 - 成本 - 对照组平均（同日、60天涨幅在前1000名中同一十分位、排名在 N/2~2N 或 R/2~2R、当天无同类事件）
显著性: 按 max(20,h) 个交易日分块的自助法 95% 区间。
"""
import datetime, json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import gainers as g

MK = "us"
RANGE = os.environ.get("RB_RANGE", "10y")
COST = 0.001
INDEX = "^GSPC"
TIER = 500
WIDE = 1000
NS = (20, 50, 100, 200, 300, 500)
JUMPS = (1.5, 2.0)
HS = (20, 60, 120)
LOOK = 120
HOLD = 60
SPLIT_DATE = datetime.date(2022, 7, 1).toordinal() - 719163     # 之后才有真实历史股本

def day2str(d):
    return str(datetime.date.fromordinal(int(d) + 719163))

def universe():
    m = g.MARKETS[MK]
    cols = ["name", "description", "close", "market_cap_basic", "sector", "exchange"]
    flt = [{"left": "type", "operation": "equal", "right": "stock"},
           {"left": "typespecs", "operation": "has", "right": ["common"]},
           {"left": "is_primary", "operation": "equal", "right": True},
           {"left": "exchange", "operation": "in_range", "right": m["ex"]},
           {"left": "market_cap_basic", "operation": "egreater", "right": 1e8}]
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
            return g.http_json(url, timeout=25)
        except g.urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(2 + 3 * i)
        except Exception:
            time.sleep(1 + i)
    return None

def chart(sym):
    d = yget("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=1d&events=split"
             % (g.urllib.parse.quote(sym), RANGE))
    try:
        res = d["chart"]["result"][0]
        ts = res.get("timestamp") or []
        q = res["indicators"]["quote"][0]
        adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or q["close"]
        out = [(t // 86400, c, a, v or 0) for t, c, a, v in zip(ts, q["close"], adj, q["volume"]) if c and a]
        splits = [(s["date"] // 86400, s["numerator"] / s["denominator"])
                  for s in ((res.get("events") or {}).get("splits") or {}).values() if s.get("denominator")]
    except Exception:
        return None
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
                    day = datetime.date(y, mo, dd).toordinal() - 719163
                    pts.append((day + lag, day, float(x["reportedValue"]["raw"])))
    except Exception:
        return []
    return sorted(pts)

def fetch(rows):
    def one(r):
        for sym in g.yahoo_symbol(MK, r):
            c = chart(sym)
            if c and len(c[0]) > 150 and abs(c[0][-1][1] / r["close"] - 1) < 0.35:
                return r["tv"], (c, shares_hist(sym))
        return r["tv"], None
    with ThreadPoolExecutor(max_workers=6) as ex:
        return {k: v for k, v in ex.map(one, rows) if v}

def rowrank(X):
    """每行降序名次（1=最大），NaN 保持 NaN"""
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
    n = len(lst)
    if n < 20:
        return {"n": n}
    ks = np.array([k for k, _ in lst]); vs = np.array([v for _, v in lst])
    blk = ks // max(20, h)
    ub, inv = np.unique(blk, return_inverse=True)
    s = np.bincount(inv, vs); c = np.bincount(inv)
    rng = np.random.default_rng(42)
    idx = rng.integers(0, len(ub), (2000, len(ub)))
    boots = np.sort(s[idx].sum(1) / c[idx].sum(1))
    return {"n": n, "blocks": int(len(ub)), "mean": round(float(vs.mean()) * 100, 2),
            "med": round(float(np.median(vs)) * 100, 2), "win": round(float((vs > 0).mean()) * 100, 1),
            "lo": round(float(boots[50]) * 100, 2), "hi": round(float(boots[1949]) * 100, 2)}

def first_hits(hit, start, cool=60):
    """每只股票: 条件首次成立（前一天不成立）且距上次触发 > cool 天"""
    T, N = hit.shape
    ev = np.zeros((T, N), bool)
    for j in range(N):
        lastk = -999
        for k in np.nonzero(hit[:, j])[0]:
            if k >= start and k - lastk > cool and not hit[k - 1, j]:
                ev[k, j] = True
                lastk = k
    return ev

def run():
    t0 = time.time()
    rows = universe()
    print("股票池", len(rows), flush=True)
    data = fetch(rows)
    print("有日线", len(data), "%.0fs" % (time.time() - t0), flush=True)
    meta = {r["tv"]: r for r in rows if r["tv"] in data}
    syms = list(meta)
    bad = set()
    for s in syms:
        a = np.array([p[2] for p in data[s][0][0]])
        rr = a[1:] / a[:-1] - 1
        if len(rr) and (rr.max() >= 1.5 or rr.min() <= -0.75):
            bad.add(s)
    syms = [s for s in syms if s not in bad]
    cnt = {}
    for s in syms:
        for p in data[s][0][0]:
            cnt[p[0]] = cnt.get(p[0], 0) + 1
    mx = max(cnt.values())
    ref = np.array(sorted(d for d, c in cnt.items() if c >= 0.3 * mx))
    T, N = len(ref), len(syms)
    C = np.full((T, N), np.nan); A = C.copy(); V = np.zeros((T, N)); SH = np.full((T, N), np.nan)
    share_ok = 0
    for j, s in enumerate(syms):
        (pts, splits), sh = data[s]
        days = np.array([p[0] for p in pts])
        pos = np.searchsorted(ref, days)
        okm = (pos < T) & (ref[np.minimum(pos, T - 1)] == days)
        C[pos[okm], j] = np.array([p[1] for p in pts])[okm]
        A[pos[okm], j] = np.array([p[2] for p in pts])[okm]
        V[pos[okm], j] = np.array([p[1] * p[3] for p in pts])[okm]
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
                for sd, sr in splits:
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
    CUR_SH = np.array([meta[s]["market_cap_basic"] / meta[s]["close"] for s in syms])
    caps = {"hist": C * SH, "cur": C * CUR_SH[None, :]}
    print("矩阵", T, "x", N, "剔除", len(bad), "有历史股本", share_ok, "%.0fs" % (time.time() - t0), flush=True)

    D = np.vstack([np.full((1, N), np.nan), A[1:] / A[:-1] - 1])
    D = np.clip(D, -0.5, 1.0)
    Fraw = {}
    for h in HS:
        f = np.full((T, N), np.nan)
        f[:T - 1 - h] = A[1 + h:] / A[1:T - h] - 1
        Fraw[h] = f
    R60 = np.full((T, N), np.nan); R60[60:] = A[60:] / A[:-60] - 1
    Vz = np.nan_to_num(V)
    dv20 = wsum(Vz, 20); dv20[:-1] = dv20[1:]
    dvp = np.full((T, N), np.nan); dvp[20:] = wsum(Vz, 60)[:-20]
    with np.errstate(invalid="ignore", divide="ignore"):
        vr = (dv20 / 20) / (dvp / 60)
    regime = np.full(T, np.nan); iser = np.full(T, np.nan)
    ic = chart(INDEX)
    if ic and len(ic[0]) > 300:
        ip = {p[0]: p[2] for p in ic[0]}
        iser = np.array([ip.get(d, np.nan) for d in ref])
        for k in range(1, T):
            if np.isnan(iser[k]):
                iser[k] = iser[k - 1]
        for k in range(200, T):
            w = iser[k - 199:k + 1]
            if not np.isnan(iser[k]) and np.isnan(w).sum() <= 20:
                regime[k] = 1.0 if iser[k] >= np.nanmean(w) else 0.0
    sector = [meta[s].get("sector") or "其他" for s in syms]
    start = 251
    out = {}
    evsets = {}
    for ver, CAP in caps.items():
        R, _ = rowrank(CAP)
        valid = ~np.isnan(R)
        wide = valid & (R <= WIDE)
        tier = valid & (R <= TIER)
        # 前1000名内的 60天涨幅十分位、截尾与基准
        with np.errstate(invalid="ignore"):
            rr, nn = rowrank(np.where(wide, R60, np.nan))
            dec = np.floor((rr - 1) / np.maximum(nn[:, None], 1) * 10)
        F, BM = {}, {}
        for h in HS:
            fw = np.where(wide, Fraw[h], np.nan)
            with np.errstate(invalid="ignore"):
                lo = np.nanpercentile(fw, 1, axis=1, keepdims=True)
                hi = np.nanpercentile(fw, 99, axis=1, keepdims=True)
                F[h] = np.clip(Fraw[h], lo, hi)
                BM[h] = np.nanmean(np.where(tier, F[h], np.nan), 1)
        vcount = wsum(valid.astype(float), LOOK)
        events = {}
        for Nn in NS:
            inN = valid & (R <= Nn)
            win = wsum(inN.astype(float), LOOK)
            ent = inN & (win == 0) & (vcount >= LOOK - 10)
            ext = valid & ~inN & (win == LOOK)
            ent[:start] = False; ext[:start] = False
            events["enter%d" % Nn] = (ent, "N", Nn)
            events["exit%d" % Nn] = (ext, "N", Nn)
        Rp = np.full((T, N), np.nan); Rp[60:] = R[:-60]
        with np.errstate(invalid="ignore"):
            ratio = Rp / R
        for x in JUMPS:
            events["jump%g" % x] = (first_hits(tier & (np.nan_to_num(ratio) >= x), start), "R", None)
        best = np.full((T, N), np.nan)
        Rinf = np.where(valid, R, np.inf)
        for k in range(250, T):
            best[k] = Rinf[k - 250:k].min(0)
        newhi = tier & (R < 0.9 * best) & (wsum(valid.astype(float), 250) >= 240)
        events["high"] = (first_hits(newhi, start), "R", None)
        mom = np.zeros((T, N), bool)
        for k in range(start, T, 20):
            mom[k] = tier[k] & (dec[k] == 0)
        events["mom"] = (mom, "M", None)

        res, cond, strat = {}, {}, {}
        for key, (EV, kind, Nn) in events.items():
            ks, js = np.nonzero(EV)
            evsets[(ver, key)] = set(zip(ks.tolist(), js.tolist()))
            buy = not key.startswith("exit")
            c = COST if buy else 0.0
            mkt = {h: [] for h in HS}; ctl = {h: [] for h in HS}; cb = {}
            for k, j in zip(ks, js):
                if np.isnan(dec[k, j]) and kind != "N":
                    continue
                d0 = dec[k, j]
                if kind == "N":
                    cm = (R[k] >= Nn / 2) & (R[k] <= Nn * 2) & (dec[k] == d0) & ~EV[k]
                elif kind == "R":
                    cm = (R[k] >= R[k, j] / 2) & (R[k] <= R[k, j] * 2) & (dec[k] == d0) & ~EV[k]
                else:
                    cm = None
                tags = ["per:" + ("2016-2022.6（股本回填）" if ref[k] < SPLIT_DATE else "2022.7-（真实历史股本）")]
                if buy:
                    v = vr[k, j]
                    if not np.isnan(v):
                        tags.append("vol:" + ("放量" if v >= 1.5 else "未放量"))
                    r6 = R60[k, j]
                    if not np.isnan(r6):
                        tags.append("run:" + ("<10%" if r6 < 0.1 else "10-30%" if r6 < 0.3 else "≥30%"))
                    tags.append("sec:" + sector[j])
                    if not np.isnan(regime[k]):
                        tags.append("reg:" + ("标普在200日线上" if regime[k] else "标普在200日线下"))
                    rk = R[k, j]
                    tags.append("size:" + ("前100" if rk <= 100 else "101-200" if rk <= 200 else "201-500" if rk <= 500 else "500名外"))
                for h in HS:
                    fv = F[h][k, j]
                    if np.isnan(fv) or np.isnan(BM[h][k]):
                        continue
                    m_ = fv - c - BM[h][k]
                    mkt[h].append((k, m_))
                    cv_ = None
                    if cm is not None:
                        cv = F[h][k][cm]; cv = cv[~np.isnan(cv)]
                        if len(cv) >= 3:
                            cv_ = fv - c - cv.mean()
                            ctl[h].append((k, cv_))
                    for tg in tags:
                        cb.setdefault(tg, {x: ([], []) for x in HS})
                        cb[tg][h][0].append((k, m_))
                        if cv_ is not None:
                            cb[tg][h][1].append((k, cv_))
            res[key] = {str(h): {"mkt": stats(mkt[h], h), "ctl": stats(ctl[h], h)} for h in HS}
            cond[key] = {tg: {str(h): {"mkt": stats(v[h][0], h), "ctl": stats(v[h][1], h)} for h in HS}
                         for tg, v in cb.items()}
            if buy:
                strat[key] = simulate(ks, js, D, tier, ref, iser)
        out[ver] = {"events": res, "cond": cond, "strat": strat}
        if ver == "hist":
            speed = speed_study(events, R, tier, wide, dec, A, D, ref, iser)
            print("速度研究完成", "%.0fs" % (time.time() - t0), flush=True)
        print(ver, "完成", {k: len(evsets[(ver, k)]) for k in events}, "%.0fs" % (time.time() - t0), flush=True)
    overlap = {}
    for key in out["hist"]["events"]:
        a, b = evsets[("hist", key)], evsets[("cur", key)]
        bj = {}
        for k, j in b:
            bj.setdefault(j, []).append(k)
        near = sum(1 for k, j in a if any(abs(k - x) <= 10 for x in bj.get(j, ())))
        overlap[key] = {"hist": len(a), "cur": len(b), "near10": near}
    # 当前各名次对应的市值（美元），帮助理解门槛
    lastcap = np.sort(caps["hist"][-1][~np.isnan(caps["hist"][-1])])[::-1]
    capat = {str(n): round(float(lastcap[n - 1]) / 1e9, 1) for n in (20, 50, 100, 200, 300, 500, 1000) if n <= len(lastcap)}
    return {"pool": len(rows), "used": N, "bad": len(bad), "shares_hist": share_ok,
            "span": "%s ~ %s" % (day2str(ref[start]), day2str(ref[-1])), "start": day2str(ref[0]),
            "capat": capat, "overlap": overlap, "versions": out, "speed": speed}

SP_HS = (5, 10, 20, 40, 60, 90, 120)
SP_FACTOR = 1.25
SP_BUCKETS = ("快", "中", "慢")

def build_time(R, k, j, back=250):
    """突破用时: 事件日排名 r；往回找最后一次排名 ≥ 1.25r（或不在榜）的日子，返回相隔天数；一年内都在 1.25r 以内返回 None"""
    r = R[k, j]
    lo = max(0, k - back)
    w = R[lo:k, j]
    hit = np.nonzero(~(w < SP_FACTOR * r))[0]  # NaN 也算“在榜外”
    return None if len(hit) == 0 else int(k - (lo + hit[-1]))

def speed_bucket(tb, cut):
    tb = 999 if tb is None else tb
    return SP_BUCKETS[0] if tb <= cut[0] else SP_BUCKETS[1] if tb <= cut[1] else SP_BUCKETS[2]

def speed_study(events, R, tier, wide, dec, A, D, ref, iser):
    """突破速度 vs 动量持续时间：① 各速度组买入后 5~120 天的累计超额（看峰值在哪天）
    ② 持有规则对比：固定 / 按突破用时比例 / 跌破20日均线离场；与“同平均天数的固定持有”逐笔配对"""
    T, N = A.shape
    MA20 = np.full((T, N), np.nan)
    cs = np.vstack([np.zeros((1, N)), np.nancumsum(A, 0)])
    MA20[19:] = (cs[20:] - cs[:-20]) / 20
    # 事件集合
    sets = {}
    allent = []
    for key, (EV, kind, Nn) in events.items():
        if key.startswith("enter"):
            allent += list(zip(*np.nonzero(EV)))
    allent.sort()
    last = {}
    pooled = []
    for k, j in allent:
        if k - last.get(j, -999) > 20:
            pooled.append((k, j))
        last[j] = k
    sets["enterAny"] = pooled
    for key in ("enter300", "jump1.5", "high"):
        sets[key] = sorted(zip(*np.nonzero(events[key][0])))
    ctlmask = {}
    def window_ex(k, j, s, e, cm):
        """买入 s 收盘、卖出 e 收盘：返回 (个股收益, 前500等权收益, 对照组收益)，横截面 1%/99% 截尾"""
        rr = A[e] / A[s] - 1
        ok = wide[k] & ~np.isnan(rr)
        if not ok.any() or np.isnan(rr[j]):
            return None
        lo, hi = np.percentile(rr[ok], [1, 99])
        rc = np.clip(rr, lo, hi)
        bm = rc[tier[k] & ~np.isnan(rr)]
        cv = rc[cm & ~np.isnan(rr)] if cm is not None else np.array([])
        return float(rc[j]), float(bm.mean()) if len(bm) else np.nan, float(cv.mean()) if len(cv) >= 3 else np.nan
    out = {}
    for name, evs in sets.items():
        EVm = np.zeros((T, N), bool)
        for k, j in evs:
            EVm[k, j] = True
        info = []
        for k, j in evs:
            if k + 2 + 5 >= T or np.isnan(dec[k, j]):
                continue
            r = R[k, j]
            cm = (R[k] >= r / 2) & (R[k] <= r * 2) & (dec[k] == dec[k, j]) & ~EVm[k]
            info.append((k, j, build_time(R, k, j), cm))
        # ① 期限结构（按突破用时三分位分组）
        tbv = np.array([999 if tb is None else tb for _, _, tb, _ in info])
        cut = (float(np.percentile(tbv, 100 / 3)), float(np.percentile(tbv, 200 / 3))) if len(tbv) else (0, 0)
        terms = {b: {h: ([], []) for h in SP_HS} for b in SP_BUCKETS}
        for k, j, tb, cm in info:
            b = speed_bucket(tb, cut)
            for h in SP_HS:
                s, e = k + 1, k + 1 + h
                if e >= T:
                    continue
                w = window_ex(k, j, s, e, cm)
                if not w or np.isnan(w[1]):
                    continue
                terms[b][h][0].append((k, w[0] - COST - w[1]))
                if not np.isnan(w[2]):
                    terms[b][h][1].append((k, w[0] - COST - w[2]))
        early = lambda lst: [x for x in lst if ref[x[0]] < SPLIT_DATE]
        late = lambda lst: [x for x in lst if ref[x[0]] >= SPLIT_DATE]
        # 区块长度 = 持有天数（2026-12-20 修：以前一律 60 天，120 天持有的重叠没去干净，区间偏窄）
        tstat = {b: {str(h): {"mkt": stats(v[h][0], h), "ctl": stats(v[h][1], h),
                              "p1": stats(early(v[h][1]), h), "p2": stats(late(v[h][1]), h)} for h in SP_HS}
                 for b, v in terms.items()}
        tbs = [tb for _, _, tb, _ in info]
        dist = {b: sum(1 for tb in tbs if speed_bucket(tb, cut) == b) for b in SP_BUCKETS}
        qs = np.percentile(tbv, [10, 25, 50, 75, 90]).round().tolist() if len(tbv) else []
        none_pct = round(float((tbv == 999).mean()) * 100, 1) if len(tbv) else 0
        # ② 持有规则
        def hold_of(rule, k, j, tb):
            s = k + 1
            if rule.startswith("fix"):
                return int(rule[3:])
            if rule.startswith("prop"):
                kk = float(rule[4:])
                return 120 if tb is None else int(min(120, max(5, round(kk * tb))))
            if rule == "ma20":
                for d in range(s + 5, min(T - 1, s + 120) + 1):
                    if A[d, j] < MA20[d, j]:
                        return d - s
                return 120
        rules = ["fix10", "fix20", "fix40", "fix60", "fix120", "prop0.5", "prop1", "prop2", "ma20"]
        per_rule = {}
        trade_rows = {}
        for rule in rules:
            rows_ = []
            for k, j, tb, cm in info:
                H = hold_of(rule, k, j, tb)
                s, e = k + 1, k + 1 + H
                if e >= T:
                    continue
                w = window_ex(k, j, s, e, cm)
                if not w or np.isnan(w[1]):
                    continue
                rows_.append((k, j, H, w[0] - COST - w[1], w[0] - COST - w[2] if not np.isnan(w[2]) else None))
            trade_rows[rule] = rows_
        # 与“同平均持有天数的固定持有”配对（动态规则才有）
        for rule in rules:
            rows_ = trade_rows[rule]
            if not rows_:
                continue
            avgH = float(np.mean([x[2] for x in rows_]))
            BL = int(rule[3:]) if rule.startswith("fix") else 120      # 区块长度取最长持有，保守
            def summ(sub):
                return {"mkt": stats([(x[0], x[3]) for x in sub], BL),
                        "ctl": stats([(x[0], x[4]) for x in sub if x[4] is not None], BL)}
            p1 = [x for x in rows_ if ref[x[0]] < SPLIT_DATE]; p2 = [x for x in rows_ if ref[x[0]] >= SPLIT_DATE]
            mk = np.mean([x[3] for x in rows_])
            d = {"hold": round(avgH, 1), "all": summ(rows_), "p1": summ(p1), "p2": summ(p2),
                 "per20": round(float(mk) / avgH * 20 * 100, 2)}
            if not rule.startswith("fix"):
                Hm = int(round(avgH))
                pair = []
                for k, j, H, ex, _ in rows_:
                    e = k + 1 + Hm
                    if e >= T:
                        continue
                    cm = None
                    w = window_ex(k, j, k + 1, e, cm)
                    if not w or np.isnan(w[1]):
                        continue
                    pair.append((k, ex - (w[0] - COST - w[1])))
                d["vsfix"] = {"H": Hm, "all": stats(pair, BL),
                              "p1": stats([x for x in pair if ref[x[0]] < SPLIT_DATE], BL),
                              "p2": stats([x for x in pair if ref[x[0]] >= SPLIT_DATE], BL)}
            ks_ = np.array([x[0] for x in rows_]); js_ = np.array([x[1] for x in rows_]); hs_ = np.array([x[2] for x in rows_])
            sim = simulate(ks_, js_, D, tier, ref, iser, holds=hs_)
            d["strat"] = {k_: v for k_, v in sim.items() if k_ != "yearly"} if sim else {}
            per_rule[rule] = d
        out[name] = {"n": len(info), "dist": dist, "cut": [round(c) for c in cut], "q": qs, "none_pct": none_pct,
                     "terms": tstat, "rules": per_rule}
        print("  速度", name, len(info), "三分位切点", cut, "分位数", qs, "一年内未曾在1.25r外%", none_pct, flush=True)
    return out

def simulate(ks, js, D, tier, ref, iser, holds=None):
    """信号次日收盘买入、每笔等额、不再平衡、持有 HOLD 天；空仓日按基准计。
    基准 = 当时前500名等权、每 HOLD 天再平衡（≈等权标普500）。另给标普500指数作参考。"""
    T, N = D.shape
    Dz = np.nan_to_num(D)
    before = np.zeros(T); after = np.zeros(T); cn = np.zeros(T); trades = []
    for idx, (k, j) in enumerate(zip(ks, js)):
        if k + 2 >= T:
            continue
        a, b = k + 2, min(T, k + 2 + (HOLD if holds is None else int(holds[idx])))
        gv = np.cumprod(1 + Dz[a:b, j])
        prev = np.concatenate([[1.0], gv[:-1]])
        before[a:b] += prev; after[a:b] += gv; cn[a:b] += 1
        after[a] -= COST
        trades.append(gv[-1] - 1 - COST)
    bench = np.zeros(T)
    for a in range(1, T, HOLD):
        b = min(T, a + HOLD)
        sel = tier[a - 1]
        gv = np.cumprod(1 + Dz[a:b][:, sel], 0)
        prev = np.vstack([np.ones((1, gv.shape[1])), gv[:-1]])
        bench[a:b] = gv.sum(1) / prev.sum(1) - 1
    with np.errstate(invalid="ignore", divide="ignore"):
        port = np.where(cn > 0, after / np.maximum(before, 1e-9) - 1, bench)
    s0 = 252
    port, bench_, cn_ = port[s0:], bench[s0:], cn[s0:]
    if len(port) < 100 or not trades:
        return {}
    ex = port - bench_
    yrs = len(port) / 252
    cp, cb = np.cumprod(1 + port), np.cumprod(1 + bench_)
    rel = cp / cb
    mdd = float((rel / np.maximum.accumulate(rel) - 1).min())
    spx = None
    if not np.isnan(iser[s0]) and not np.isnan(iser[-1]):
        spx = round(((iser[-1] / iser[s0]) ** (1 / yrs) - 1) * 100, 1)
    curve = [[day2str(ref[s0 + i])[:7], round(float(cp[i]), 3), round(float(cb[i]), 3)]
             for i in range(0, len(cp), 21)] + [[day2str(ref[-1])[:7], round(float(cp[-1]), 3), round(float(cb[-1]), 3)]]
    yearly = {}
    for i in range(len(port)):
        y = day2str(ref[s0 + i])[:4]
        yearly.setdefault(y, [1.0, 1.0])
        yearly[y][0] *= 1 + port[i]; yearly[y][1] *= 1 + bench_[i]
    sd = ex.std()
    tr = np.array(trades)
    # t 值按不重叠的 HOLD 天区块算（2026-12-20 修：日度超额有自相关，直接 ×√天数 会高估）
    nb = len(ex) // HOLD
    bx = np.array([np.prod(1 + port[i * HOLD:(i + 1) * HOLD]) / np.prod(1 + bench_[i * HOLD:(i + 1) * HOLD]) - 1 for i in range(nb)])
    tb = float(bx.mean() / bx.std(ddof=1) * np.sqrt(nb)) if nb > 2 and bx.std() > 0 else 0.0
    return {"ann": round((cp[-1] ** (1 / yrs) - 1) * 100, 1), "bench": round((cb[-1] ** (1 / yrs) - 1) * 100, 1),
            "spx": spx, "ir": round(float(ex.mean() / sd * np.sqrt(252)) if sd > 0 else 0, 2),
            "t": round(tb, 2), "t_daily": round(float(ex.mean() / sd * np.sqrt(len(ex))) if sd > 0 else 0, 2),
            "mdd": round(mdd * 100, 1), "invested": round(float((cn_ > 0).mean()) * 100, 1),
            "avg_n": round(float(cn_[cn_ > 0].mean()) if (cn_ > 0).any() else 0, 1),
            "trades": len(tr), "trade_med": round(float(np.median(tr)) * 100, 1),
            "trade_win": round(float((tr > 0).mean()) * 100, 1),
            "top10": round(float(np.sort(tr)[-10:].sum() / tr.sum() * 100)) if tr.sum() > 0 else None,
            "yearly": {y: round((v[0] / v[1] - 1) * 100, 1) for y, v in yearly.items()},
            "curve": curve}

if __name__ == "__main__":
    out_path = sys.argv[1]
    small = int(os.environ.get("RB_SMALL", "0"))
    if small:
        _u = universe
        universe = lambda: _u()[:small]
    r = run()
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"generated": time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600)),
                   "market": MK, "cost": COST, "tier": TIER, **r}, f, ensure_ascii=False, separators=(",", ":"))
    print("写出", out_path)
