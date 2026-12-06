#!/usr/bin/env python3
"""GitHub Actions 每小时运行：把 7 个市场 × 4 个周期 × 2 档市值的前十算好，写到 site/data/。"""
import json, os, sys, time
import gainers as g

# 一次运行内，日线、汇率等都复用，不过期
_orig = g.cache_get
g.cache_get = lambda k, ttl: _orig(k, 10 ** 9)

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "site", "data")
os.makedirs(OUT, exist_ok=True)
CAPS = {"1e8": 1e8, "1e9": 1e9}
markets = sys.argv[1:] or list(g.MARKETS)
ok, fail = 0, []
t0 = time.time()
for m in markets:
    for d in (30, 90, 120, 180):
        for ck, cap in CAPS.items():
            name = "%s_%d_%s.json" % (m, d, ck)
            try:
                res = g.top_list(m, d, cap, fresh=True)
                if not res["items"]:
                    raise RuntimeError("空结果")
                with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
                    json.dump(res, f, ensure_ascii=False, separators=(",", ":"))
                ok += 1
                print("ok  ", name, len(res["items"]), "%.0fs" % (time.time() - t0), flush=True)
            except Exception as e:      # 失败就保留上一版文件（由工作流从线上恢复）
                fail.append(name)
                print("FAIL", name, repr(e), flush=True)
with open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8") as f:
    json.dump({"updated": time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + 8 * 3600)),
               "ok": ok, "fail": fail}, f, ensure_ascii=False)
print("翻译统计", g.TR_STATS)
print("done ok=%d fail=%d in %.0fs" % (ok, len(fail), time.time() - t0))
sys.exit(1 if ok == 0 else 0)
