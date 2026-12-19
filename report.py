#!/usr/bin/env python3
"""每日简报：全部用固定规则，根据当天榜单、全市场数据、每日快照历史、回测结果自动生成。"""
import json, os
from datetime import datetime, timedelta, timezone

NAMES = {"us": "美股", "crypto": "加密货币", "jp": "日股", "cn": "A股", "hk": "港股", "kr": "韩股", "tw": "台股"}
ORDER = ["us", "crypto", "jp", "cn", "hk", "kr", "tw"]
PERIODS = (30, 90, 120, 180)
GENERIC = {"加密货币", "公链", "智能合约平台", "DeFi", "杂项商业服务", "杂项制造业"}   # 太宽泛的不算主题

def bt_stat(bt, m, days, tag="top", h="60"):
    try:
        return bt["markets"][m]["res"][str(days)][tag][h]
    except Exception:
        return None

def sig(x):
    if not x or x.get("mean") is None or x.get("n", 0) < 30:
        return 0
    # 2026-12-18：平均区间 >0 且中位数 >0 才算显著跑赢（平均为正、中位为负 = 靠少数暴涨，多数上榜股跑输）
    return 1 if (x["lo"] > 0 and (x.get("med") or 0) > 0) else (-1 if x["hi"] < 0 else 0)

def regime(b):
    up, nh, a20 = b["up90"], b["near_high"], b["above20"]
    if up >= 50 and nh >= 15:
        base = "强势"
    elif up >= 35:
        base = "中性偏强"
    elif up >= 20:
        base = "中性偏弱"
    else:
        base = "弱势"
    short = ""
    if a20 - up >= 25:
        short = "短期反弹中"
    elif a20 < 25:
        short = "短期仍在走弱"
    return base, short

def snap_before(history, today, k):
    lim = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=k)).strftime("%Y-%m-%d")
    ds = sorted(d for d in history if d <= lim)
    return (ds[-1], history[ds[-1]]) if ds else (None, None)

def build_report(results, scans, history, bt, today):
    """results[(m, days, capkey)] = top_list 输出；scans[m] = market_scan 输出；history = {日期: 快照}"""
    rep = {"date": today, "generated": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
           "markets": [], "themes": [], "watch": [], "changes": [], "risks": [], "headline": []}
    d1, s1 = snap_before(history, today, 1)
    d7, s7 = snap_before(history, today, 7)

    # 1) 市场温度
    weak = []
    for m in ORDER:
        b = (scans.get(m) or {}).get("breadth")
        if not b:
            continue
        base, short = regime(b)
        row = {"m": m, "name": NAMES[m], "regime": base, "short": short, "up90": b["up90"],
               "near_high": b["near_high"], "above20": b["above20"], "n": b["n"]}
        for tag, s in (("d1", s1), ("d7", s7)):
            ob = (s or {}).get(m, {}).get("breadth")
            if ob:
                row[tag] = round(b["up90"] - ob["up90"], 1)
        e = bt_stat(bt, m, 90)
        row["bt"] = {"mean": e.get("mean"), "med": e.get("med"), "win": e.get("win"), "sig": sig(e)} if e and e.get("mean") is not None else None
        rep["markets"].append(row)
        if base in ("弱势", "中性偏弱"):
            weak.append(NAMES[m])
    strong = [r["name"] for r in rep["markets"] if r["regime"] in ("强势", "中性偏强")]
    rebound = [r["name"] for r in rep["markets"] if r["short"] == "短期反弹中"]
    falling = [r["name"] for r in rep["markets"] if r.get("d7") is not None and r["d7"] <= -3]
    h = "7 个市场里 %d 个偏弱（90 天上涨的股票不到 35%%）" % len(weak)
    if strong:
        h += "，相对健康的是" + "、".join(strong)
    rep["headline"].append(h + "。")
    if rebound:
        rep["headline"].append("、".join(rebound) + " 出现短期反弹：站上 20 日线的股票明显多于 90 天上涨的股票。")
    if falling:
        rep["headline"].append("、".join(falling) + " 近 7 天宽度明显变差。")

    # 2) 跨市场主题：同一行业在多个市场强势股占比 ≥ 20%
    agg = {}
    for m in ORDER:
        ia = (scans.get(m) or {}).get("ind_all") or {}
        for name, (hot, size) in ia.items():
            if name in GENERIC or size < 8 or hot < 3:
                continue
            share = hot / size
            if share >= 0.2:
                prev = None
                if s7 and m in s7 and name in (s7[m].get("ind") or {}):
                    ph, ps = s7[m]["ind"][name]
                    prev = round(100 * ph / ps) if ps else None
                agg.setdefault(name, []).append({"m": m, "share": round(100 * share), "hot": hot, "size": size, "prev7": prev})
    for name, lst in agg.items():
        if len(lst) >= 2:
            lst.sort(key=lambda x: -x["share"])
            ex = []
            for x in lst:      # 榜单上属于这个行业的代表股
                for days in (90, 180, 30):
                    r = results.get((x["m"], days, "1e9"))
                    for it in (r or {}).get("items", []):
                        if name in (it.get("tags") or []) and it["name"] not in [e["name"] for e in ex]:
                            ex.append({"m": x["m"], "name": it["name"], "symbol": it["symbol"], "ret": round(it["ret"], 1), "days": days})
            rep["themes"].append({"name": name, "markets": lst, "examples": ex[:6],
                                  "score": round(sum(x["share"] for x in lst))})
    rep["themes"].sort(key=lambda t: (-len(t["markets"]), -t["score"]))
    rep["themes"] = rep["themes"][:8]
    theme_names = {t["name"] for t in rep["themes"]}
    if rep["themes"]:
        t = rep["themes"][0]
        rep["headline"].append("最强的跨市场主题是「%s」：在 %s 同时走强。" % (
            t["name"], "、".join(NAMES[x["m"]] for x in t["markets"])))

    # 3) 关注名单：多维打分
    cand = {}
    for (m, days, ck), r in results.items():
        if ck != "1e9":
            continue
        for n, it in enumerate(r.get("items", [])):
            key = (m, it["symbol"])
            c = cand.setdefault(key, {"m": m, "it": it, "lists": [], "best": (n + 1, days)})
            c["lists"].append((days, n + 1))
            if (n + 1) < c["best"][0]:
                c["best"] = (n + 1, days); c["it"] = it
    watch, risky = [], []
    for (m, sym), c in cand.items():
        it = c["it"]
        if it.get("ret", 0) <= 0 or it.get("approx"):
            continue
        tags = [t["t"] for t in it.get("sigtags", [])]
        has = lambda p: any(t.startswith(p) for t in tags)
        s, why, warn = 0.0, [], []
        days = c["best"][1]
        e = bt_stat(bt, m, days)
        sg_ = sig(e)
        if sg_ > 0:
            s += 2; why.append("该市场%d天榜历史上后60天平均跑赢 %+.1f%%" % (days, e["mean"]))
        elif sg_ < 0:
            s -= 3; warn.append("该市场%d天榜历史上显著跑输（%+.1f%%），偏反向信号" % (days, e["mean"]))
        elif e and e.get("mean") is not None and e["mean"] > 0:
            s += 0.5
        if has("🎯"): s += 1.5; why.append("30/90/180 天都在全市场前 20%")
        if has("📍"): s += 1.5; why.append("贴近 52 周新高")
        if has("🐎"): s += 2; why.append("7 天前还不强、刚开始走强")
        if has("🆕"): s += 0.5; why.append("今天新进榜")
        streak = (it.get("sig") or {}).get("streak") or 0
        if streak >= 5: s += 0.5; why.append("连续在榜 %d 天" % streak)
        if has("🔥"): s -= 2; warn.append("过热")
        if has("⚡"): s -= 2; warn.append("只是短期暴涨")
        if has("💧"): s -= 3; warn.append("流动性低")
        if has("📉"): s -= 1; warn.append("已从高点明显回落")
        periods = sorted({d for d, _ in c["lists"]})
        if len(periods) >= 2:
            s += 0.5 * (len(periods) - 1); why.append("同时在 %s 天榜" % "/".join(map(str, periods)))
        f = it.get("fin") or {}
        if (f.get("rev") or 0) >= 20: s += 1; why.append("最新季度营收同比 %+.0f%%" % f["rev"])
        if (f.get("ni") or 0) >= 50 and (f.get("ni_val") or 0) > 0: s += 1; why.append("净利润同比 %+.0f%%" % f["ni"])
        if (f.get("ni_val") or 0) < 0: s -= 0.5; warn.append("仍在亏损")
        ind = (it.get("tags") or [None])[0]
        if ind in theme_names: s += 1; why.append("属于跨市场主题「%s」" % ind)
        row = {"m": m, "symbol": sym, "name": it["name"], "code": it["code"], "ret": round(it["ret"], 1), "days": days,
               "rank": c["best"][0], "rs": (it.get("sig") or {}).get("rs"), "biz": it.get("biz", ""), "ind": ind,
               "score": round(s, 1), "why": why, "warn": warn, "tags": tags, "cap": it.get("cap_usd")}
        if s >= 3 and not (sg_ < 0):
            watch.append(row)
        if has("🔥") or has("⚡") or has("💧"):
            risky.append(row)
    watch.sort(key=lambda r: -r["score"])
    per = {}
    for r in watch:
        if per.get(r["m"], 0) < 3 and len(rep["watch"]) < 10:
            rep["watch"].append(r); per[r["m"]] = per.get(r["m"], 0) + 1
    risky.sort(key=lambda r: -r["ret"])
    rep["risks"] = risky[:8]

    # 4) 今日变化（与上一份快照比，90/180 天榜，≥10亿美元）
    if s1:
        for m in ORDER:
            for days in (90, 180):
                key = "%d_%d" % (days, int(1e9))
                r = results.get((m, days, "1e9"))
                prev = (s1.get(m) or {}).get("top", {}).get(key)
                if not r or prev is None:
                    continue
                now = [i["symbol"] for i in r["items"]]
                new = [i for i in r["items"] if i["symbol"] not in prev]
                out = [x for x in (r.get("dropped") or {}).get("items", [])]
                if new or out:
                    rep["changes"].append({"m": m, "days": days, "since": d1,
                                           "new": [{"name": i["name"], "symbol": i["symbol"], "rank": now.index(i["symbol"]) + 1,
                                                    "ret": round(i["ret"], 1)} for i in new],
                                           "out": [{"name": x["name"], "symbol": x["symbol"], "prev": x["prev"], "now": x["now"]} for x in out]})
    rep["heat"] = {m: (scans.get(m) or {}).get("ind_all", {}) for m in ORDER}     # 主题热力图用（旧版）
    try:                                   # 主题热力 2.0（2026-12-19）：收缩倍数、z、趋势、阶段、代表股
        import heatx
        hl = heatx.hl_names(os.path.join(os.path.dirname(os.path.abspath(__file__)), "history", "hl_names.json"))
        rep["heatx"] = heatx.build(today, scans, history, hl)
    except Exception as e:
        rep["heatx_err"] = repr(e)[:200]
    rep["history_days"] = len(history)
    return rep
