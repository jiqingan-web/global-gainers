#!/usr/bin/env python3
"""模拟买入的 K 线（2026-12-21）：点开持仓看 K 线、标出买入/卖出位置。

数据怎么拼（省流量、省 git 空间）：
- 买入之前的历史：每只上过榜的股票，从 Yahoo 补一次过去 6 个月日线 → history/k/<市场>/<代码>.json，补过就不再重下（只补一次）。
- 之后每天的 K 线：直接用 paper.py 每小时记录的价格文件 history/px/<市场>/<日期>.json（本来就有开高低收）。
网页把两段拼起来，同一天以价格文件为准。
每次运行最多补 BUDGET 只（Yahoo 限流），优先：自动模拟的持仓 → 最近上榜的。失败的 3 天后再试。
"""
import json, os, time, urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
import gainers as g
import paper as P

KD = os.path.join(P.HIST, "k")
BUDGET = 150
RETRY_DAYS = 3


def fname(m, sym):
    return os.path.join(KD, m, sym.replace(":", "_").replace("/", "_") + ".json")


def ysyms(m, sym, code):
    ex = sym.split(":")[0]
    r = {"name": code, "exchange": {"TPEX": "TPEX", "SSE": "SSE", "SZSE": "SZSE", "BSE": "BSE"}.get(ex, ex)}
    if m == "crypto":
        r["base_currency"] = code[:-3] if code.endswith("USD") else code
    return g.yahoo_symbol(m, r)


def yahoo_ohlc(ysym, tz):
    d = g.http_json("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=6mo&interval=1d" % urllib.parse.quote(ysym))
    res = d["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    out = []
    for i, t in enumerate(res.get("timestamp") or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c) or c <= 0:
            continue
        out.append([datetime.fromtimestamp(t, ZoneInfo(tz)).strftime("%Y-%m-%d"), round(o, 6), round(h, 6), round(l, 6), round(c, 6)])
    return out


def fetch_one(m, sym, code):
    tz = P.SESS[m][0]
    for ys in ysyms(m, sym, code):
        try:
            bars = yahoo_ohlc(ys, tz)
        except Exception:
            continue
        if len(bars) >= 3:
            return ys, bars
    return None, None


def backfill(budget=None):
    """→ (补了几只, 失败几只)"""
    budget = BUDGET if budget is None else budget
    tr = P._load(os.path.join(P.PAPER, "tracked.json"), {})
    led = P._load(os.path.join(P.PAPER, "ledger.json"), {})
    fail = P._load(os.path.join(KD, "_fail.json"), {})
    now = time.time()
    held = {p["sym"] for p in led.get("open", [])}
    todo = []
    for sym, v in tr.items():
        if v.get("bench") or os.path.exists(fname(v["m"], sym)):
            continue
        if now - fail.get(sym, 0) < RETRY_DAYS * 86400:
            continue
        todo.append((0 if sym in held else 1, v.get("seen") or "", sym, v))
    todo.sort(key=lambda t: t[1], reverse=True)          # 最近上榜的先补
    todo.sort(key=lambda t: t[0])                        # 自动模拟持仓最优先（稳定排序）
    todo = todo[:budget]
    ok = bad = 0

    def job(t):
        _, _, sym, v = t
        return sym, v, fetch_one(v["m"], sym, v.get("code") or sym.split(":")[-1])
    with ThreadPoolExecutor(4) as ex:
        for sym, v, (ys, bars) in ex.map(job, todo):
            if bars:
                P._save(fname(v["m"], sym), {"sym": sym, "y": ys, "bars": bars})
                fail.pop(sym, None); ok += 1
            else:
                fail[sym] = now; bad += 1
    P._save(os.path.join(KD, "_fail.json"), fail)
    return ok, bad


def publish():
    """复制到网站 site/data/k/<市场>/…（只复制，不改）"""
    n = 0
    for m in os.listdir(KD) if os.path.isdir(KD) else []:
        src = os.path.join(KD, m)
        if not os.path.isdir(src):
            continue
        dst = os.path.join(P.OUT, "k", m)
        os.makedirs(dst, exist_ok=True)
        for f in os.listdir(src):
            with open(os.path.join(src, f), "rb") as a, open(os.path.join(dst, f), "wb") as b:
                b.write(a.read())
            n += 1
    return n


if __name__ == "__main__":
    print(backfill(int(os.environ["K_BUDGET"]) if "K_BUDGET" in os.environ else None), publish())
