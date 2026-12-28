#!/usr/bin/env python3
"""排名突破研究：结论自动生成（2026-12-20 改版，10 个 agent 讨论后的方案）。
页面上的结论不再手写——每周数据重算后，这里按同一套规则重新判定，数字和"可靠/线索"都从数据里取。

统一显著判断（全站只此一处）：
  sig = +1：95% 区间整段 >0 且中位数 >0；sig = −1：区间整段 <0 且中位数 <0；否则 0。
  few = 区块数 <30（样本少，区间不稳，页面标灰）。
分级（看"相对动量对照"，即扣掉同样涨了这么多的别的股之后）：
  可靠 = 全样本显著，且 2016–2022.6、2022.7– 两段都显著、方向相同
  线索 = 全样本显著，两段方向相同但不都显著
  不稳 = 全样本显著，但两段方向相反
  不显著 = 其余
注意：规则和两段切点是看完数据后定的，"两段一致"是稳健性检查，不是真正的样本外。
"""
import json, os

P1, P2 = "per:2016-2022.6（股本回填）", "per:2022.7-（真实历史股本）"
HS = ("20", "60", "120")
NAME = {"enter20": "首次进前20名", "enter50": "首次进前50名", "enter100": "首次进前100名", "enter200": "首次进前200名",
        "enter300": "首次进前300名", "enter500": "首次进前500名", "exit20": "跌出前20名", "exit50": "跌出前50名",
        "exit100": "跌出前100名", "exit200": "跌出前200名", "exit300": "跌出前300名", "exit500": "跌出前500名",
        "jump1.5": "60天内排名升1.5倍", "jump2": "60天内排名翻倍", "high": "排名创一年新高", "mom": "纯动量（对照）",
        "enterAny": "进入前N名（合并）"}
BUY = ["enter20", "enter50", "enter100", "enter200", "enter300", "enter500", "jump1.5", "jump2", "high"]
SPEED = {"快": "冲得快的", "中": "速度中等的", "慢": "慢慢爬上来的"}


def sig(s):
    if not s or s.get("lo") is None:
        return 0
    if s["lo"] > 0 and s.get("med", 0) > 0:
        return 1
    if s["hi"] < 0 and s.get("med", 0) < 0:
        return -1
    return 0


def annotate(x):
    """给 JSON 里每个统计块加 sig/few（页面直接读，不再自己判断）"""
    if isinstance(x, dict):
        if "lo" in x and "hi" in x and "n" in x:
            x["sig"] = sig(x)
            x["few"] = x.get("blocks", 0) < 30
        for v in x.values():
            annotate(v)
    elif isinstance(x, list):
        for v in x:
            annotate(v)


def grade(a, p1, p2):
    s = sig(a)
    if not s:
        return "不显著"
    s1, s2 = sig(p1), sig(p2)
    if s1 == s and s2 == s:
        return "可靠"
    m1, m2 = (p1 or {}).get("mean"), (p2 or {}).get("mean")
    if m1 is not None and m2 is not None and (m1 > 0) == (m2 > 0) == (s > 0):
        return "线索"
    return "不稳"


def summarize(D):
    V = D["versions"]["hist"]
    items = []
    for k in BUY:
        for h in HS:
            a = V["events"][k][h]["ctl"]
            c = V["cond"].get(k, {})
            p1, p2 = (c.get(P1) or {}).get(h, {}).get("ctl"), (c.get(P2) or {}).get(h, {}).get("ctl")
            items.append({"id": "%s/%s" % (k, h), "kind": "event", "key": k, "h": int(h), "name": NAME[k],
                          "mean": a.get("mean"), "lo": a.get("lo"), "hi": a.get("hi"), "n": a.get("n"),
                          "p1": (p1 or {}).get("mean"), "p2": (p2 or {}).get("mean"), "grade": grade(a, p1, p2)})
    for k, sp in (D.get("speed") or {}).items():
        for b, terms in sp["terms"].items():
            for h, t in terms.items():
                items.append({"id": "speed/%s/%s/%s" % (k, b, h), "kind": "speed", "key": k, "b": b, "h": int(h),
                              "name": "%s · %s" % (NAME.get(k, k), SPEED[b]), "mean": t["ctl"].get("mean"),
                              "lo": t["ctl"].get("lo"), "hi": t["ctl"].get("hi"), "n": t["ctl"].get("n"),
                              "p1": t["p1"].get("mean"), "p2": t["p2"].get("mean"), "grade": grade(t["ctl"], t["p1"], t["p2"])})
    ev = [x for x in items if x["kind"] == "event"]
    cnt = {g: sum(1 for x in items if x["grade"] == g) for g in ("可靠", "线索", "不稳", "不显著")}
    rel_pos = [x for x in items if x["grade"] == "可靠" and x["mean"] > 0]
    rel_neg = [x for x in items if x["grade"] == "可靠" and x["mean"] < 0]
    clues = sorted([x for x in items if x["grade"] == "线索"], key=lambda x: -abs(x["mean"] or 0))
    ev_sig = [x for x in ev if x["grade"] != "不显著"]
    # 策略
    st = [(k, V["strat"][k]) for k in BUY if V["strat"].get(k)]
    best = max(st, key=lambda kv: kv[1]["ann"]) if st else None
    mom = V["strat"].get("mom") or {}
    if any(x["kind"] == "event" for x in rel_pos):
        verdict = "有可靠的买入信号：" + "、".join("%s（%d天 %+.1f%%）" % (x["name"], x["h"], x["mean"]) for x in rel_pos if x["kind"] == "event")
        tone = "green"
    else:
        verdict = "大盘股的「市值排名突破」不能当买入信号"
        tone = "red"
    why = ("%d 种买入类事件 × 3 个持有期 = %d 个检验，扣掉「同样涨了这么多的别的股」之后，"
           "%d 个显著，其中前后两段都成立的 %d 个。" % (len(BUY), len(ev), len(ev_sig),
                                                  sum(1 for x in ev if x["grade"] == "可靠")))
    if best:
        k, s = best
        sline = "最好的策略「%s」年化 %.1f%%，等权前500 %.1f%%、标普500 %s%%；t=%.2f%s，最大落后 %.0f%%。" % (
            NAME[k], s["ann"], s["bench"], s.get("spx"), s["t"], "（不显著）" if abs(s["t"]) < 2 else "", s["mdd"])
    else:
        sline = ""
    return {"tone": tone, "verdict": verdict, "why": why, "strategy": sline,
            "best": best[0] if best else None, "mom": {k: mom.get(k) for k in ("ann", "bench", "t", "mdd")},
            "counts": cnt, "tested": len(items), "red": rel_neg[:6], "green": rel_pos[:6], "yellow": clues[:6],
            "grades": {x["id"]: x["grade"] for x in items}, "items": items}


def changes(prev, cur):
    """和上一版数据比：哪些检验的分级变了（只报涉及「可靠」的实质变化，避免边缘项在「线索↔不显著」之间来回晃动刷屏）"""
    out = []
    for k, g in cur.items():
        p = prev.get(k)
        if p and p != g and "可靠" in (p, g):
            out.append("%s：%s → %s" % (k, p, g))
    return out


def attach(rb_path, out_path, hist_path):
    """build.py 调用：读研究结果 → 加 sig/few + summary → 写到网站；按数据日期记录分级，变了就报警（返回报警列表）"""
    D = json.load(open(rb_path, encoding="utf-8"))
    annotate(D)
    S = summarize(D)
    H = {}
    try:
        H = json.load(open(hist_path, encoding="utf-8"))
    except Exception:
        pass
    gen = D.get("generated", "")
    if H.get(gen) != S["grades"]:                     # 同一天重算也覆盖
        H[gen] = S["grades"]
        H = dict(sorted(H.items())[-12:])
        os.makedirs(os.path.dirname(hist_path), exist_ok=True)
        json.dump(H, open(hist_path, "w", encoding="utf-8"), ensure_ascii=False)
    older = [d for d in sorted(H) if d < gen]
    S["changes"] = changes(H[older[-1]], S["grades"]) if older else []
    S["prev"] = older[-1] if older else None
    del S["grades"]
    D["summary"] = S
    json.dump(D, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    return ["排名研究结论变化（%s 对比 %s）：%s" % (gen, S["prev"], "；".join(S["changes"][:3]))] if S["changes"] else []


if __name__ == "__main__":
    import sys
    D = json.load(open(sys.argv[1], encoding="utf-8"))
    annotate(D)
    S = summarize(D)
    print(S["verdict"]); print(S["why"]); print(S["strategy"]); print(S["counts"])
    for c in ("red", "yellow", "green"):
        for x in S[c]:
            print(c, x["name"], x["h"], x["mean"], x["grade"], x["p1"], x["p2"])
