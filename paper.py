#!/usr/bin/env python3
"""模拟买入的数据底座 + 规则自动模拟（2026-12-19，用户要求）。由 build.py 每小时调用。

1) 价格记录 px_capture：凡是上过任何榜（前 30）的股票，记 250 天；每个市场按"当地交易日"存一份开高低收
   history/px/<市场>/<日期>.json = {代码: [开, 高, 低, 收]}。和上一份几乎一样（周末/节假日/开盘前）就不存，
   所以文件数 = 交易日数。网页的"我的模拟"和下面的自动模拟都用它判断止损止盈。
2) 规则自动模拟 auto_sim：每天北京时间 7 点后第一次运行（美股已收盘、亚洲未开盘），
   每个市场 90 天榜（市值 ≥10 亿美元）前十各"买入" 1 万美元，按最新收盘价，两种玩法同时记账：
     A 照回测：持有 60 个交易日后卖出
     B 照用户纪律：−5% 止损 / +20% 止盈（用日内高低点判断，同一天都碰到按先止损算，保守），最长 60 个交易日
   同一玩法里已经持有的不重复买。账本 history/paper/ledger.json，网页读 site/data/paper.json。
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
TZ = {"us": "America/New_York", "jp": "Asia/Tokyo", "cn": "Asia/Shanghai", "hk": "Asia/Hong_Kong",
      "kr": "Asia/Seoul", "tw": "Asia/Taipei", "crypto": "UTC"}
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


def local_day(m):
    return datetime.now(ZoneInfo(TZ[m])).strftime("%Y-%m-%d")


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


def px_capture(results):
    """results: build.py 的 {(m, d, ck): res}"""
    tr = _load(os.path.join(PAPER, "tracked.json"), {})
    today = g.today_bj()
    for (m, d, ck), res in results.items():
        for x in res["items"] + res.get("next", []):
            tr[x["symbol"]] = {"m": m, "seen": today, "code": x.get("code"), "name": x.get("name")}
    cut = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    tr = {k: v for k, v in tr.items() if v["seen"] >= cut}
    _save(os.path.join(PAPER, "tracked.json"), tr)
    written = {}
    for m in g.MARKETS:
        syms = [k for k, v in tr.items() if v["m"] == m]
        if not syms:
            continue
        px = tv_ohlc(m, syms)
        if not px:
            continue
        day = local_day(m)
        d = os.path.join(PXD, m)
        prev_files = sorted(f for f in glob.glob(os.path.join(d, "*.json")) if os.path.basename(f)[:-5] < day)
        prev = _load(prev_files[-1], {}) if prev_files else {}
        common = [s for s in px if s in prev]
        same = sum(1 for s in common if prev[s] == px[s])
        if common and same >= 0.95 * len(common):
            continue                                  # 和上一个交易日一样：今天没开市（或还没开盘）
        _save(os.path.join(d, day + ".json"), px)
        written[m] = (day, len(px))
        for f in prev_files[:-KEEP_DAYS]:
            os.remove(f)
    print("价格记录：", written or "无新交易日")
    return written


def px_days(m, after):
    """某市场 after 之后的交易日价格（按日期升序）"""
    fs = sorted(glob.glob(os.path.join(PXD, m, "*.json")))
    return [(os.path.basename(f)[:-5], f) for f in fs if os.path.basename(f)[:-5] > after]


def _step(pos, bars):
    """按日推进一个持仓；bars=[(日期, [开,高,低,收])]"""
    e = pos["entry"]
    n = 0
    for day, b in bars:
        if not b or b[3] is None:
            continue
        n += 1
        o, h, l, c = [(x if x is not None else b[3]) for x in b]
        if pos["rule"] == "B":
            if l <= e * (1 + STOP):
                return dict(pos, exit_date=day, exit=min(o, e * (1 + STOP)), why="止损", days=n)
            if h >= e * (1 + TAKE):
                return dict(pos, exit_date=day, exit=max(o, e * (1 + TAKE)), why="止盈", days=n)
        if n >= HOLD:
            return dict(pos, exit_date=day, exit=c, why="到期", days=n)
        pos = dict(pos, last=c, last_date=day, days=n)
    return pos


def auto_sim(results, force=False):
    led = _load(os.path.join(PAPER, "ledger.json"), {"open": [], "closed": [], "last": ""})
    now_bj = datetime.now(timezone(timedelta(hours=8)))
    today = now_bj.strftime("%Y-%m-%d")
    # 每小时都按最新价格重算持仓（便宜：只读本地价格文件）
    cache = {}

    def bars(m, after):
        if (m, after) not in cache:
            cache[(m, after)] = [(d, _load(f, {})) for d, f in px_days(m, after)]
        return cache[(m, after)]
    still = []
    for p in led["open"]:
        q = _step({k: v for k, v in p.items() if k not in ("last", "last_date", "days")}, [(d, px.get(p["sym"])) for d, px in bars(p["m"], p["date"])])
        (led["closed"] if "exit" in q else still).append(q)
    led["open"] = still
    # 每天一次：北京 7 点后第一次运行开新仓
    if force or (now_bj.hour >= 7 and led.get("last") != today):
        held = {(p["rule"], p["sym"]) for p in led["open"]}
        n_new = 0
        for m in g.MARKETS:
            res = next((r for (mm, d, ck), r in results.items() if mm == m and r.get("key") == SIM_KEY), None)
            if not res:
                continue
            fs = sorted(glob.glob(os.path.join(PXD, m, "*.json")))
            last_px = _load(fs[-1], {}) if fs else {}
            day = os.path.basename(fs[-1])[:-5] if fs else local_day(m)
            for rank, it in enumerate(res["items"][:10], 1):
                b = last_px.get(it["symbol"])
                price = (b[3] if b and b[3] else None) or it.get("price")
                if not price:
                    continue
                for rule in ("A", "B"):
                    if (rule, it["symbol"]) in held:
                        continue
                    led["open"].append({"rule": rule, "m": m, "sym": it["symbol"], "code": it.get("code"), "name": it.get("name"),
                                        "rank": rank, "ret90": round(it.get("ret") or 0, 1), "date": day, "entry": price, "opened": today})
                    n_new += 1
        led["last"] = today
        print("规则自动模拟：新开 %d 笔" % n_new)
    _save(os.path.join(PAPER, "ledger.json"), led)
    publish(led)
    return led


def publish(led):
    """→ site/data/paper.json：每种玩法 × 每个市场的汇总 + 最近的持仓/平仓"""
    def r_(p):
        x = p.get("exit", p.get("last"))
        return (x / p["entry"] - 1) if x else None
    summ = {}
    for rule in ("A", "B"):
        for m in list(g.MARKETS) + ["all"]:
            op = [p for p in led["open"] if p["rule"] == rule and (m == "all" or p["m"] == m)]
            cl = [p for p in led["closed"] if p["rule"] == rule and (m == "all" or p["m"] == m)]
            ro = [r_(p) for p in op if r_(p) is not None]
            rc = [r_(p) for p in cl if r_(p) is not None]
            summ["%s_%s" % (rule, m)] = {"open": len(op), "closed": len(cl),
                                         "open_pnl": round(sum(ro) * NOTIONAL, 0), "real_pnl": round(sum(rc) * NOTIONAL, 0),
                                         "win": round(100 * sum(1 for x in rc if x > 0) / len(rc), 1) if rc else None,
                                         "avg_closed": round(100 * sum(rc) / len(rc), 2) if rc else None,
                                         "avg_open": round(100 * sum(ro) / len(ro), 2) if ro else None}
    slim = lambda p: {k: p.get(k) for k in ("rule", "m", "sym", "code", "name", "rank", "ret90", "date", "entry", "last", "last_date",
                                            "days", "exit", "exit_date", "why")}
    _save(os.path.join(OUT, "paper.json"), {"updated": g.today_bj(), "since": min([p["opened"] for p in led["open"] + led["closed"]] or [""]),
                                            "rules": {"A": "照回测：持有 60 个交易日", "B": "照纪律：−5% 止损 / +20% 止盈，最长 60 个交易日"},
                                            "summary": summ, "open": [slim(p) for p in led["open"]],
                                            "closed": [slim(p) for p in sorted(led["closed"], key=lambda p: p.get("exit_date") or "")[-300:]]})


def publish_px():
    """把价格记录复制到网站（网页的"我的模拟"用），附索引"""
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
    _save(os.path.join(OUT, "px", "index.json"), {"days": idx, "fx": fx})
