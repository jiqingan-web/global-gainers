#!/usr/bin/env python3
"""主题热力 2.0 的统计（2026-12-19，三个 agent 讨论后的方案）。纯函数，report.py 调用，结果放 report.json 的 heatx。

口径（量化 agent 用 13 天快照验证过；只做"发现"，不是买入信号）：
- 强势股 = 本市场 RS≥90。市场平均 b_m = 该市场所有行业强势股合计 / 股票合计（≈10%）。
- 格子（市场×行业）：hot/size；收缩热度倍数 = ((hot + K·b) / (size + K)) / b（K=20，小行业往平均拉）；
  二项 z = (hot − size·b) / sqrt(size·b·(1−b))。
- 全球合并：H=Σhot，N=Σsize，E=Σsize·b，V=Σsize·b·(1−b)；z=(H−E)/√V；倍数=(H+K·b̄)/(E+K·b̄)（b̄=E/N）。
  "全球主题"= z≥3 且至少 3 个市场格子 z≥1.5。
- 趋势：合并强势占比的每日序列；7 天变化（百分点）。有效趋势要同时满足：N≥40、强势股数变化≥3 只、最近 5 个日变化里≥3 个同方向。
- 阶段：共识（热且升温）、萌芽（不热但升温）、拥挤（热、没在升温）、退潮（降温）、平淡。热 = 倍数≥1.3 且 z≥2。
"""
import math
from datetime import date, timedelta

K = 20
MIN_N_TREND = 40


def _base(ind):
    h = sum(v[0] for v in ind.values())
    n = sum(v[1] for v in ind.values())
    return (h / n) if n else 0.1


def cell(hot, size, b):
    b = min(max(b, 0.01), 0.5)
    ratio = ((hot + K * b) / (size + K)) / b
    z = (hot - size * b) / math.sqrt(size * b * (1 - b)) if size else 0.0
    return round(ratio, 2), round(z, 2)


def series_for(days, name):
    """days: [(日期, {市场: {行业: [hot,size]}})] → [(日期, H, N)]（只合并当天有这个行业的市场）"""
    out = []
    for d, mk in days:
        H = N = 0
        for m, ind in mk.items():
            v = ind.get(name)
            if v:
                H += v[0]; N += v[1]
        if N:
            out.append((d, H, N))
    return out


def trend(ser):
    """→ (7 天变化百分点, 方向 'up'/'down'/None, 7 天前强势数变化)"""
    if len(ser) < 3:
        return None, None, None
    d_now, h_now, n_now = ser[-1]
    # 7 天前：日期 ≤ 今天−7 的最近一天；不够 7 天就用最早一天
    lim = (date.fromisoformat(d_now) - timedelta(days=7)).isoformat()
    past = [x for x in ser if x[0] <= lim] or [ser[0]]
    d0, h0, n0 = past[-1]
    chg = 100.0 * (h_now / n_now - h0 / n0)
    dh = h_now - h0
    diffs = [ser[i][1] / ser[i][2] - ser[i - 1][1] / ser[i - 1][2] for i in range(max(1, len(ser) - 5), len(ser))]
    same = sum(1 for x in diffs if (x > 0) == (chg > 0) and abs(x) > 1e-9)
    ok = n_now >= MIN_N_TREND and abs(dh) >= 3 and same >= 3 and abs(chg) >= 1.5 * _sd(diffs)
    return round(chg, 1), (("up" if chg > 0 else "down") if ok else None), dh


def _sd(diffs):
    """日变化的标准差（百分点）：7 天变化要明显大于日常抖动才算趋势（防来回震荡）"""
    if len(diffs) < 2:
        return 0.0
    m = sum(diffs) / len(diffs)
    return 100 * (sum((x - m) ** 2 for x in diffs) / (len(diffs) - 1)) ** 0.5


def stage(hot_flag, tr):
    if tr == "up":
        return "共识" if hot_flag else "萌芽"
    if tr == "down":
        return "退潮"
    return "拥挤" if hot_flag else "平淡"


def build(today, scans, history, hl_names=None, markets=("us", "jp", "cn", "hk", "kr", "tw")):
    """scans[m] 需有 ind_all={行业:[hot,size]}、ind_top={行业:[股票…]}；history={日期: 快照}（快照[m]['ind']）"""
    hl_names = hl_names or set()
    now = {m: (scans.get(m) or {}).get("ind_all") or {} for m in markets}
    base = {m: _base(ind) for m, ind in now.items() if ind}
    days = []
    for d in sorted(history):
        if d < today:
            days.append((d, {m: (history[d].get(m) or {}).get("ind") or {} for m in markets}))
    days.append((today, now))
    names = sorted({n for ind in now.values() for n in ind})
    out = []
    for name in names:
        cells, H, N, E, V, mk_hot = {}, 0, 0, 0.0, 0.0, 0
        for m in markets:
            v = now.get(m, {}).get(name)
            if not v or m not in base:
                continue
            h, n = v
            b = base[m]
            r, z = cell(h, n, b)
            # 单格 7 天变化（百分点）
            chg_m = None
            for dd, mk in days[::-1]:
                if dd != today and (mk.get(m) or {}).get(name):
                    if dd <= (date.fromisoformat(today) - timedelta(days=7)).isoformat() or dd == days[0][0]:
                        ph, pn = mk[m][name]
                        chg_m = round(100.0 * (h / n - ph / pn), 1)
                        break
            cells[m] = [h, n, r, z, chg_m]
            H += h; N += n; E += n * b; V += n * b * (1 - b)
            if z >= 1.5:
                mk_hot += 1
        if not N:
            continue
        bbar = E / N
        ratio = (H + K * bbar) / (E + K * bbar)
        zg = (H - E) / math.sqrt(V) if V else 0.0
        ser = series_for(days, name)
        chg, tr, dh = trend(ser)
        hot_flag = ratio >= 1.3 and zg >= 2 and N >= 30            # 样本 <30 只的行业不判"热"
        tops = []
        for m in markets:
            for x in ((scans.get(m) or {}).get("ind_top") or {}).get(name, []):
                trade = "HL" if (m == "us" and x.get("code") in hl_names) else ("IBKR" if m in ("us", "hk", "jp", "kr") else "")
                tops.append(dict(x, m=m, trade=trade))
        tops.sort(key=lambda x: (-(x.get("rs") or 0), -(x.get("r90") or 0)))
        out.append({"name": name, "H": H, "N": N, "ratio": round(ratio, 2), "z": round(zg, 2),
                    "global": bool(zg >= 3 and mk_hot >= 3), "mk_hot": mk_hot, "hot": hot_flag,
                    "chg7": chg, "trend": tr, "dh": dh, "stage": stage(hot_flag, tr) if N >= 30 else "平淡",
                    "series": [round(100.0 * h / n, 1) for _, h, n in ser][-30:], "cells": cells, "top": tops[:8]})
    out.sort(key=lambda r: -r["z"])
    glob = [r for r in out if r["global"]]
    up = sorted([r for r in out if r["trend"] == "up"], key=lambda r: -(r["chg7"] or 0))
    dn = sorted([r for r in out if r["trend"] == "down"], key=lambda r: (r["chg7"] or 0))
    head = []
    if glob:
        head.append("全球同时走强：" + "、".join("%s（%d 个市场）" % (r["name"], r["mk_hot"]) for r in glob[:3]))
    else:
        head.append("今天没有统计上站得住的全球主题")
    if up:
        head.append("正在升温：" + "、".join(r["name"] for r in up[:3]))
    if dn:
        head.append("正在降温：" + "、".join(r["name"] for r in dn[:3]))
    return {"date": today, "days": [d for d, _ in days], "base": {m: round(100 * b, 1) for m, b in base.items()},
            "headline": "；".join(head) + "。", "ind": out,
            "global": [r["name"] for r in glob], "up": [r["name"] for r in up[:8]], "down": [r["name"] for r in dn[:8]]}


def hl_names(cache_path, max_age=12 * 3600):
    """Hyperliquid 上能交易的股票永续名字（各家 HIP-3 dex，当天成交额 ≥10 万美元）；12 小时缓存，失败用旧缓存。
    同类代码另一份：money-flow-radar/radar/hl.py（改口径时两边一起改）"""
    import json, os, time, urllib.request
    try:
        if time.time() - os.path.getmtime(cache_path) < max_age:
            return set(json.load(open(cache_path)))
    except Exception:
        pass
    def post(b):
        req = urllib.request.Request("https://api.hyperliquid.xyz/info", json.dumps(b).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    try:
        names = set()
        for d in [x["name"] for x in post({"type": "perpDexs"}) if x]:
            m = post({"type": "metaAndAssetCtxs", "dex": d})
            for u, c in zip(m[0]["universe"], m[1]):
                if not u.get("isDelisted") and float(c.get("dayNtlVlm") or 0) >= 1e5:
                    names.add(u["name"].split(":", 1)[-1])
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        json.dump(sorted(names), open(cache_path, "w"))
        return names
    except Exception:
        try:
            return set(json.load(open(cache_path)))
        except Exception:
            return set()

