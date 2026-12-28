"""边界情况测试（2026-12-19 审核后加）：新股、拆股/极端日、极低价币、数据源失败。不联网。"""
import os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gainers as g

D = 86400


def series(start_days_ago, n, p0=100.0, step=0.01):
    now = time.time()
    return [(now - (start_days_ago - i) * D, p0 * (1 + step) ** i) for i in range(n)]


class TestRetSince(unittest.TestCase):
    def test_normal(self):
        pts = series(200, 201)
        v, base = g.ret_since(pts, 30)
        self.assertAlmostEqual(v, (1.01 ** 30 - 1) * 100, places=0)

    def test_ipo_within_grace(self):
        pts = series(29, 30)                     # 上市日比 30 天前晚 1 天：用上市首日收盘当起点（ANT）
        v, base = g.ret_since(pts, 30)
        self.assertIsNotNone(v)
        self.assertEqual(base, pts[0])

    def test_ipo_too_new(self):
        self.assertEqual(g.ret_since(series(20, 21), 30), (None, None))   # 上市不足 30 天：不进 30 天榜

    def test_empty(self):
        self.assertEqual(g.ret_since([], 30), (None, None))

    def test_multi_year_periods(self):
        pts = series(1900, 1901, step=0.001)
        for d in (365, 730, 1095, 1825):
            v, base = g.ret_since(pts, d)
            self.assertIsNotNone(v, msg=f"period {d} should have value")
            self.assertAlmostEqual(v, (1.001 ** d - 1) * 100, places=0)
        short = series(800, 801, step=0.001)
        self.assertIsNotNone(g.ret_since(short, 730)[0])
        self.assertEqual(g.ret_since(short, 1095), (None, None))
        self.assertEqual(g.ret_since(short, 1825), (None, None))


class TestExtreme(unittest.TestCase):
    def test_extreme_only_in_window(self):
        pts = series(300, 301)
        pts[10] = (pts[10][0], pts[9][1] * 4)    # 很早以前的单日 +300%
        self.assertFalse(g.extreme_in(pts, pts[-30][0]))   # 不在 30 天窗口内：不影响
        self.assertTrue(g.extreme_in(pts, pts[5][0]))


class TestHistoryStatus(unittest.TestCase):
    def setUp(self):
        self._yh, self._bh, self._oh, self._kh = g.yahoo_hist, g.binance_hist, g.okx_hist, g.kraken_hist
        self._cg = g.cache_get
        g.cache_get = lambda k, ttl: None
        g.cache_put = lambda k, v: None

    def tearDown(self):
        g.yahoo_hist, g.binance_hist, g.okx_hist, g.kraken_hist = self._yh, self._bh, self._oh, self._kh
        g.cache_get = self._cg

    def test_short_is_not_fail(self):
        g.yahoo_hist = lambda s: series(3, 3)    # 新股只有 3 根：short，不能退回 TradingView 数值
        pts, src, st = g.history("us", {"tv": "X:NEW", "name": "NEW", "close": None})
        self.assertEqual((pts, st), ([], "short"))

    def test_fail(self):
        def boom(s):
            raise IOError("down")
        g.yahoo_hist = boom
        pts, src, st = g.history("us", {"tv": "X:A", "name": "A", "close": None})
        self.assertEqual(st, "fail")

    def test_crypto_prefers_longest_and_rejects_tiny_yahoo(self):
        g.binance_hist = lambda b: series(100, 101)          # 币安上市晚
        g.okx_hist = lambda b: series(300, 301)              # OKX 历史更长 → 选它
        g.kraken_hist = lambda b: (_ for _ in ()).throw(IOError("x"))
        pts, src, st = g.history("crypto", {"tv": "C:ABCUSD", "name": "ABCUSD", "base_currency": "ABC", "close": None})
        self.assertEqual((src, st), ("OKX", "ok"))

    def test_crypto_keeps_searching_for_5y(self):
        g.binance_hist = lambda b: series(400, 401)          # 超过 1 年但不足 5 年，继续试别家
        g.okx_hist = lambda b: series(1900, 1901)            # OKX 有 5 年以上 → 选它
        g.kraken_hist = lambda b: series(700, 701)
        pts, src, st = g.history("crypto", {"tv": "C:OLDUSD", "name": "OLDUSD", "base_currency": "OLD", "close": None})
        self.assertEqual((src, st), ("OKX", "ok"))

    def test_crypto_tiny_price_yahoo_rejected(self):
        for n in ("binance_hist", "okx_hist", "kraken_hist"):
            setattr(g, n, lambda b: (_ for _ in ()).throw(IOError("x")))
        g.yahoo_hist = lambda s: [(t, 1.3e-6) for t, _ in series(200, 201)]
        pts, src, st = g.history("crypto", {"tv": "C:HTXUSD", "name": "HTXUSD", "base_currency": "HTX", "close": None})
        self.assertEqual((pts, st), ([], "imprecise"))


class TestCryptoCloseTime(unittest.TestCase):
    def test_close_time(self):
        t0 = 1795000000 - 1795000000 % D
        self.assertEqual(g._close_time(t0), t0 + 86399)
        self.assertLessEqual(g._close_time(time.time()), time.time() + 1)


if __name__ == "__main__":
    unittest.main()
