#!/usr/bin/env python3
"""GitHub Actions 每小时运行：
1) 把 7 个市场 × 8 个周期（30/90/120/180 天、1/2/3/5 年）× 4 档市值的前十算好，写到 site/data/；
2) 读写 history/snap/YYYY-MM-DD.json 每日快照（全市场 RS + 各榜前十），用于在榜天数、新上榜、7/30 天 RS 变化。"""
import glob, json, os, sys, time
import gainers as g
import report

_orig = g.cache_get
g.cache_get = lambda k, ttl: _orig(k, 10 ** 9)      # 一次运行内数据复用

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "site", "data")
SNAP = os.path.join(ROOT, "history", "snap")
os.makedirs(OUT, exist_ok=True)
os.makedirs(SNAP, exist_ok=True)

today = g.today_bj()
for f in sorted(glob.glob(os.path.join(SNAP, "*.json")))[-45:]:
    d = os.path.basename(f)[:-5]
    if d < today:
        try:
            g.HISTORY[d] = json.load(open(f, encoding="utf-8"))
        except Exception:
            pass
print("载入历史快照 %d 天" % len(g.HISTORY))

CAPS = {"1e8": 1e8, "1e9": 1e9, "5e9": 5e9, "1e10": 1e10}
markets = sys.argv[1:] or list(g.MARKETS)
ok, fail = 0, []
snap = {}
results = {}
t0 = time.time()
for m in markets:
    for d in g.PERIODS:
        for ck, cap in CAPS.items():
            name = "%s_%d_%s.json" % (m, d, ck)
            try:
                res = g.top_list(m, d, cap, fresh=True)
                if not res["items"]:
                    raise RuntimeError("空结果")
                with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
                    json.dump(res, f, ensure_ascii=False, separators=(",", ":"))
                sm = snap.setdefault(m, {"rs": {}, "top": {}, "top30": {}})
                sm["top"][res["key"]] = [i["symbol"] for i in res["items"]]
                sm["top30"][res["key"]] = [i["symbol"] for i in res["items"]] + [x["symbol"] for x in res.get("next", [])]
                nm = sm.setdefault("names", {})
                for x in res["items"] + res.get("next", []):
                    nm[x["symbol"]] = x.get("name")
                results[(m, d, ck)] = res
                ok += 1
                print("ok  ", name, len(res["items"]), "%.0fs" % (time.time() - t0), flush=True)
            except Exception as e:
                fail.append(name)
                print("FAIL", name, repr(e), flush=True)
    if m in snap:
        try:
            ms = g.market_scan(m)
            snap[m]["rs"] = {s: x["rs"] for s, x in ms["syms"].items() if (x["rs"] or 0) >= 70}
            snap[m]["breadth"] = ms["breadth"]
            snap[m]["ind"] = ms.get("ind_all", {})
        except Exception as e:
            print("RS 快照失败", m, repr(e))

# 2026-12-19（主题热力审核）：快照只在各市场"收盘状态"下更新，避免把盘中数据当成当天收盘（美股原来是开盘后 1 小时的盘中值）
from zoneinfo import ZoneInfo
from datetime import datetime as _dt
SESS = {"us": ("America/New_York", (9, 30), (16, 15)), "jp": ("Asia/Tokyo", (9, 0), (15, 45)),
        "cn": ("Asia/Shanghai", (9, 15), (15, 15)), "hk": ("Asia/Hong_Kong", (9, 30), (16, 25)),
        "kr": ("Asia/Seoul", (9, 0), (15, 45)), "tw": ("Asia/Taipei", (9, 0), (13, 45))}
def market_open(m, now=None):
    if m not in SESS:
        return False                                   # 加密 24 小时：不限制
    tz, a, b = SESS[m]
    t = (now or _dt.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz))
    return t.weekday() < 5 and a <= (t.hour, t.minute) < b
for m in list(snap):
    if market_open(m):
        print("快照：%s 正在交易，本次不写入当天快照" % m)
        snap.pop(m)

# 今天的快照：每小时覆盖，当天最后一次（收盘状态的）运行结果留下
if snap:
    path = os.path.join(SNAP, today + ".json")
    old = {}
    if os.path.exists(path):
        try:
            old = json.load(open(path, encoding="utf-8"))
        except Exception:
            pass
    # 2026-12-19 审核：原来按市场整体覆盖，当天最后一次运行部分失败会抹掉早些时候的榜单和 RS → 改为逐项合并，空的不覆盖
    for m, sv in snap.items():
        om = old.setdefault(m, {})
        for k, v in sv.items():
            if isinstance(v, dict) and isinstance(om.get(k), dict):
                om[k].update({kk: vv for kk, vv in v.items() if vv})
            elif v:
                om[k] = v
    with open(path, "w", encoding="utf-8") as f:
        json.dump(old, f, ensure_ascii=False, separators=(",", ":"))

bt = os.path.join(ROOT, "history", "bt", "backtest.json")     # 每周回测结果，随网页一起发布
import shutil
if os.path.exists(bt):
    shutil.copy(bt, os.path.join(OUT, "backtest.json"))
rb = os.path.join(ROOT, "history", "bt", "rankbt.json")    # 市值排名突破研究结果
rb_alerts = []
if os.path.exists(rb):                                     # 结论由 rbsum 按数据自动生成（不再手写）；分级变了就报警
    try:
        import rbsum
        rb_alerts = rbsum.attach(rb, os.path.join(OUT, "rankbt.json"), os.path.join(ROOT, "history", "bt", "rbsum_hist.json"))
    except Exception as e:
        import traceback; traceback.print_exc()
        shutil.copy(rb, os.path.join(OUT, "rankbt.json"))
        rb_alerts = ["排名研究结论生成失败：%s" % repr(e)[:60]]

# 选股表用的整表数据：每档市值一个文件，含 7 个市场 × 8 个周期
KEEP = ["symbol", "code", "name", "name_en", "ret", "price", "ccy", "biz", "tags", "sigtags", "sig", "fin", "cap_usd", "vol_usd",
        "news", "periods", "spark", "base_date", "base_price", "approx"]
for ck in CAPS:
    tbl = {"lists": {}}
    for (m, d, c), res in results.items():
        if c != ck:
            continue
        tbl["lists"]["%s_%d" % (m, d)] = {"universe": res["universe"], "updated": res["updated"],
                                          "items": [{k: i.get(k) for k in KEEP if i.get(k) is not None} for i in res["items"]],
                                          "next": res.get("next", []), "drops": res.get("drops", [])}
    if tbl["lists"]:
        with open(os.path.join(OUT, "table_%s.json" % ck), "w", encoding="utf-8") as f:
            json.dump(tbl, f, ensure_ascii=False, separators=(",", ":"))

# 每日简报（固定规则自动生成）
try:
    btj = json.load(open(bt, encoding="utf-8")) if os.path.exists(bt) else {}
    scans = {}
    for m in markets:
        try:
            scans[m] = g.market_scan(m)
        except Exception:
            pass
    rp = report.build_report(results, scans, g.HISTORY, btj, today)
    RDIR = os.path.join(ROOT, "history", "report")
    os.makedirs(RDIR, exist_ok=True)
    os.makedirs(os.path.join(OUT, "reports"), exist_ok=True)
    for path in (os.path.join(RDIR, today + ".json"), os.path.join(OUT, "report.json")):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rp, f, ensure_ascii=False, separators=(",", ":"))
    dates = sorted(os.path.basename(x)[:-5] for x in glob.glob(os.path.join(RDIR, "*.json")))[-90:]
    for d in dates:
        shutil.copy(os.path.join(RDIR, d + ".json"), os.path.join(OUT, "reports", d + ".json"))
    with open(os.path.join(OUT, "reports", "index.json"), "w", encoding="utf-8") as f:
        json.dump(dates[::-1], f)
    print("简报：关注 %d 只，主题 %d 个" % (len(rp["watch"]), len(rp["themes"])))
except Exception as e:
    import traceback; traceback.print_exc()

# ---------- 模拟买入：价格记录 + 规则自动模拟（2026-12-19） ----------
paper_err = []
try:
    import paper
    paper.px_capture(results)
    paper.auto_sim(results)
    paper.publish_px()
    import kline                                        # 模拟买入点开看 K 线：补历史日线（每只一次）+ 发布
    print("K 线：补 %d 只、失败 %d 只" % kline.backfill(), "；发布 %d 个文件" % kline.publish())
except Exception as e:
    import traceback; traceback.print_exc()
    paper_err.append("模拟买入数据更新失败：%s" % repr(e)[:60])
try:
    dups = paper.dup_trades(json.load(open(os.path.join(paper.PAPER, "ledger.json"), encoding="utf-8")))
    if dups:
        paper_err.append("模拟买入重复记账 %d 处：%s" % (len(dups), "；".join(dups[:2])))
    for m, day, want in paper.stale_markets():
        paper_err.append("模拟买入：%s 最新价格停在 %s（应到 %s），≥2 个工作日没更新（节假日可忽略）" % (m, day, want))
except Exception as e:
    paper_err.append("模拟买入价格新鲜度检查出错：%s" % repr(e)[:60])

# ---------- 自检哨兵（2026-12-19 审核后加：ANT 漏榜这类"看起来正常、其实错了"的问题，要让系统自己喊出来） ----------
alerts = []
try:        # 已人工核实、确认是对方数据错的：不再报警（每条写明核实日期和理由）
    IGNORE = {k: v for k, v in json.load(open(os.path.join(ROOT, "sentinel_ignore.json"), encoding="utf-8")).items() if not k.startswith("_")}
except Exception:
    IGNORE = {}
def _sentinel():
    for (m, d, ck), res in results.items():
        items, nxt, drops = res["items"], res.get("next", []), res.get("drops", [])
        name = "%s %d天 ≥%s" % (g.MARKETS[m]["name"], d, ck)
        if len(items) < 10 and drops:       # 符合条件的本来就不足 10 个（如加密 ≥100 亿）不算问题；有候选被丢才报
            alerts.append("%s 前十只有 %d 个，另有 %d 个候选因数据原因被丢" % (name, len(items), len(drops)))
        chk = res.get("checked") or 0
        if chk and len(drops) > 0.4 * chk:
            alerts.append("%s 有 %d/%d 个候选因数据原因被丢弃" % (name, len(drops), chk))
        if ck != "1e9" or d not in g.PERF_COL:
            continue
        # 对账：TradingView 自己排的前 10 名，每一只都必须在我们这里有下落（上榜/候补/丢弃并写明原因）
        try:
            tv, _ = g.tv_scan(m, g.PERF_COL[d], CAPS[ck], 12)
        except Exception as e:
            alerts.append("%s 对账失败：%s" % (name, repr(e)[:40])); continue
        seen = {i["symbol"] for i in items} | {x["symbol"] for x in nxt} | {x["symbol"] for x in drops}
        mine = {i["symbol"]: i for i in items + nxt + res.get("others", [])}
        n = 0
        for r in tv:
            if n >= 10:
                break
            if m == "crypto" and (g.is_stable(m, {"code": r["name"], "price": r.get("close"),
                                                  "periods": {str(k): r.get(c) for k, c in g.PERF_COL.items()}})
                                  or (0.97 < (r.get("close") or 0) < 1.03 and abs(r.get(g.PERF_COL[d]) or 0) < 2)):   # 锚定 1 美元、TradingView 缺涨幅的稳定币
                continue
            n += 1
            if r["tv"] in IGNORE:
                continue
            it = mine.get(r["tv"])
            tvv = r.get(g.PERF_COL[d])
            if r["tv"] not in seen and not it:
                alerts.append("%s：TradingView 第 %d 名 %s（%+.0f%%）在我们这里下落不明" % (name, n, r["name"], tvv or 0))
            elif it and tvv is not None and abs(it["ret"] - tvv) > max(40.0, 0.6 * abs(tvv)):
                alerts.append("%s：%s 我们算 %+.0f%%、TradingView %+.0f%%，差太多（需人工核实谁对）" % (name, r["name"], it["ret"], tvv))
try:
    _sentinel()
except Exception as e:
    alerts.append("自检本身出错：%s" % repr(e)[:60])
if fail:
    alerts.insert(0, "%d 个榜单本次没算出来" % len(fail))
alerts += paper_err + rb_alerts
print("自检：%d 条" % len(alerts)); [print("  ", a) for a in alerts]

with open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8") as f:
    json.dump({"updated": time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + 8 * 3600)),
               "ok": ok, "fail": fail, "history_days": len(g.HISTORY), "alerts": alerts[:40]}, f, ensure_ascii=False)
print("翻译统计", g.TR_STATS)
print("done ok=%d fail=%d in %.0fs" % (ok, len(fail), time.time() - t0))
sys.exit(1 if ok == 0 else 0)
