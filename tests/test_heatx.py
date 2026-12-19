"""主题热力 2.0 统计的测试（不联网）"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import heatx as H


class TestHeatx(unittest.TestCase):
    def test_small_sample_shrunk(self):
        r_small, z_small = H.cell(3, 8, 0.1)       # 3/8 = 37.5%，样本小
        r_big, z_big = H.cell(33, 100, 0.1)        # 33/100 = 33%，样本大
        self.assertLess(r_small, r_big)            # 收缩后小样本不能排在前面
        self.assertLess(z_small, z_big)

    def test_trend_needs_consistency(self):
        days = ["2026-12-%02d" % d for d in range(1, 15)]
        rising = [(d, 10 + i, 100) for i, d in enumerate(days)]
        chg, tr, dh = H.trend(rising)
        self.assertEqual(tr, "up"); self.assertGreater(chg, 0)
        noisy = [(d, 10 + (5 if i % 2 else 0), 100) for i, d in enumerate(days)]
        self.assertIsNone(H.trend(noisy)[1])       # 来回跳：方向不成立
        small = [(d, 1 + i // 3, 20) for i, d in enumerate(days)]
        self.assertIsNone(H.trend(small)[1])       # 样本 <40：方向不成立

    def test_build_global_and_stage(self):
        ind = lambda h: {"IT服务": [h, 60], "银行": [6, 60], "其他": [30, 600]}
        scans = {m: {"ind_all": ind(20), "ind_top": {"IT服务": [{"sym": "X:A", "code": "A", "name": "A", "rs": 99, "r90": 50}]}} for m in ("us", "jp", "cn", "hk")}
        hist = {"2026-12-%02d" % d: {m: {"ind": ind(10 + d // 2)} for m in ("us", "jp", "cn", "hk")} for d in range(5, 19)}
        out = H.build("2026-12-19", scans, hist, {"A"})
        it = next(r for r in out["ind"] if r["name"] == "IT服务")
        self.assertTrue(it["global"])
        self.assertEqual(it["stage"], "共识")
        self.assertEqual(it["top"][0]["trade"], "HL")
        self.assertIn("IT服务", out["headline"])


if __name__ == "__main__":
    unittest.main()
