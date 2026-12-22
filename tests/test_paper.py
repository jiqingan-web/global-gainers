"""模拟买入（paper.py）的测试：交易日归属、成本与超额、价格过期报警（不联网）"""
import os, sys, unittest
from datetime import datetime, timezone
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import paper as P


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


class TestSessionDay(unittest.TestCase):
    def test_weekend_maps_to_friday(self):
        # 2026-12-19 是周六：股票归到周五 12-18（这正是之前错标 12-19 的坑）
        self.assertEqual(P.session_day("us", utc(2026, 12, 19, 15)), ("2026-12-18", False))
        self.assertEqual(P.session_day("cn", utc(2026, 12, 20, 3)), ("2026-12-18", False))

    def test_before_open_is_previous_day(self):
        # 周一东京 8:00（UTC 周日 23:00）还没开盘 → 上周五
        self.assertEqual(P.session_day("jp", utc(2026, 12, 20, 23)), ("2026-12-18", False))

    def test_intraday_flag(self):
        # 周一纽约 10:00 = UTC 15:00 → 盘中
        self.assertEqual(P.session_day("us", utc(2026, 12, 21, 15)), ("2026-12-21", True))
        self.assertEqual(P.session_day("us", utc(2026, 12, 21, 22)), ("2026-12-21", False))

    def test_crypto_utc_day(self):
        self.assertEqual(P.session_day("crypto", utc(2026, 12, 19, 23, 59))[0], "2026-12-19")


class TestStep(unittest.TestCase):
    def pos(self, rule="A"):
        return {"rule": rule, "m": "us", "entry": 100.0, "bench_entry": 500.0, "code": "X", "date": "2026-12-18"}

    def test_cost_and_excess(self):
        r = P._step(self.pos(), [("2026-12-21", [100, 112, 99, 110], 510.0)])
        self.assertAlmostEqual(r["net"], 0.10 - 2 * P.COST["us"], places=5)   # 扣往返成本
        self.assertAlmostEqual(r["bench"], 0.02, places=5)
        self.assertAlmostEqual(r["excess"], r["net"] - 0.02, places=5)
        self.assertEqual((r["last"], r["last_date"]), (110, "2026-12-21"))   # 最新价要记下来

    def test_stop_loss(self):
        r = P._step(self.pos("B"), [("2026-12-21", [98, 99, 90, 92], 500.0)])
        self.assertEqual(r["why"], "止损"); self.assertAlmostEqual(r["exit"], 95.0)

    def test_gap_down_fills_at_open(self):
        r = P._step(self.pos("B"), [("2026-12-21", [90, 91, 88, 89], 500.0)])
        self.assertEqual(r["exit"], 90)                                       # 跳空低开按开盘价，不按 −5%

    def test_no_bench(self):
        p = self.pos(); p["bench_entry"] = None
        r = P._step(p, [("2026-12-21", [100, 101, 99, 100], None)])
        self.assertIsNone(r["excess"])


class TestStale(unittest.TestCase):
    def test_stale_after_two_workdays(self):
        lp = lambda m: ("2026-12-16", None)
        with mock.patch.object(P, "latest_px", lp):
            out = P.stale_markets(utc(2026, 12, 19, 12))       # 周六，应有 12-18
        self.assertIn("us", [m for m, _, _ in out])

    def test_weekend_not_stale(self):
        lp = lambda m: ("2026-12-18", None)
        with mock.patch.object(P, "latest_px", lp):
            self.assertEqual(P.stale_markets(utc(2026, 12, 20, 12)), [])


class TestHL(unittest.TestCase):
    def test_pick_max_volume_and_drop_mismatch(self):
        import tempfile, json, io
        resp = {"perpDexs": [None, {"name": "a"}, {"name": "b"}],
                "a": [{"universe": [{"name": "a:ANT"}, {"name": "a:NVDA"}, {"name": "a:THIN"}]},
                      [{"markPx": "151", "dayNtlVlm": "1e8"}, {"markPx": "140", "dayNtlVlm": "3e7"}, {"markPx": "10", "dayNtlVlm": "50"}]],
                "b": [{"universe": [{"name": "b:ANT"}]}, [{"markPx": "160", "dayNtlVlm": "1e6"}]]}
        def fake(req, timeout=0):
            b = json.loads(req.data); return io.BytesIO(json.dumps(resp["perpDexs"] if b["type"] == "perpDexs" else resp[b["dex"]]).encode())
        d = tempfile.mkdtemp()
        with mock.patch.object(P, "PXD", d), mock.patch("urllib.request.urlopen", fake):
            out = P.hl_capture({"ANT": 155.0, "NVDA": 210.0, "THIN": 10.0})
        self.assertEqual(out["px"]["ANT"][0], 151.0)        # 取成交额最大的那家
        self.assertNotIn("NVDA", out["px"])                 # 和交易所差 >30%：对错了，丢掉
        self.assertNotIn("THIN", out["px"])                 # 成交额太小


class TestMigrate(unittest.TestCase):
    def test_merge_when_both_exist(self):
        import tempfile, json
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "us"))
        json.dump({"X": [1, 1, 1, 1], "AMEX:SPY": [5, 5, 5, 5]}, open(os.path.join(d, "us", "2026-12-18.json"), "w"))
        json.dump({"X": [1, 2, 1, 2], "Y": [3, 3, 3, 3]}, open(os.path.join(d, "us", "2026-12-19.json"), "w"))
        with mock.patch.object(P, "PXD", d), mock.patch.object(P, "PAPER", d), mock.patch.object(P.g, "yahoo_hist", lambda s: []):
            P.migrate()
        self.assertFalse(os.path.exists(os.path.join(d, "us", "2026-12-19.json")))
        x = json.load(open(os.path.join(d, "us", "2026-12-18.json")))
        self.assertEqual(x["X"], [1, 2, 1, 2]); self.assertIn("Y", x); self.assertIn("AMEX:SPY", x)

    def test_fake_stop_restored(self):
        import tempfile, json
        d = tempfile.mkdtemp()
        led = {"open": [], "closed": [{"rule": "B", "m": "us", "sym": "X", "date": "2026-12-18", "entry": 10, "exit": 9.5, "exit_date": "2026-12-19", "why": "止损"},
                                       {"rule": "B", "m": "crypto", "sym": "C", "date": "2026-12-19", "entry": 10, "exit": 9.5, "exit_date": "2026-12-20", "why": "止损"}]}
        json.dump(led, open(os.path.join(d, "ledger.json"), "w"))
        with mock.patch.object(P, "PXD", d), mock.patch.object(P, "PAPER", d):
            P.migrate()
        x = json.load(open(os.path.join(d, "ledger.json")))
        self.assertEqual([p["sym"] for p in x["open"]], ["X"]); self.assertNotIn("exit", x["open"][0])
        self.assertAlmostEqual(x["closed"][0]["net"], -0.054)            # 加密那笔是真止损，补净收益

    def test_duplicates_removed_and_detected(self):
        import tempfile, json
        d = tempfile.mkdtemp()
        t = {"rule": "B", "m": "us", "sym": "X", "date": "2026-12-18", "entry": 10}
        later = dict(t, date="2026-12-21")
        led = {"open": [t, dict(t), later], "closed": [dict(t, sym="Y", exit=9.5, exit_date="2026-12-21", net=-.05)] * 2}
        self.assertTrue(P.dup_trades(led))
        json.dump(led, open(os.path.join(d, "ledger.json"), "w"))
        with mock.patch.object(P, "PXD", d), mock.patch.object(P, "PAPER", d):
            P.migrate(); P.migrate()
        x = json.load(open(os.path.join(d, "ledger.json")))
        self.assertEqual((len(x["open"]), len(x["closed"])), (2, 1))         # 不同日期的重买不动
        self.assertEqual(P.dup_trades(x), ["B X 同时持有两笔"])                # 真出现就会报警


if __name__ == "__main__":
    unittest.main()
