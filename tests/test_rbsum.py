"""排名研究自动结论（rbsum）的测试：统一显著判断、分级、变化报警"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import rbsum as R


def st(mean, lo, hi, med=None, blocks=40):
    return {"n": 100, "blocks": blocks, "mean": mean, "lo": lo, "hi": hi, "med": mean if med is None else med}


class TestRbsum(unittest.TestCase):
    def test_sig_symmetric(self):
        self.assertEqual(R.sig(st(2, 0.5, 4)), 1)
        self.assertEqual(R.sig(st(2, 0.5, 4, med=-1)), 0)      # 中位数反向不算显著
        self.assertEqual(R.sig(st(-2, -4, -0.5)), -1)
        self.assertEqual(R.sig(st(-2, -4, -0.5, med=1)), 0)    # 负的也要求中位数同向（以前不对称）
        self.assertEqual(R.sig(st(1, -1, 3)), 0)

    def test_grade(self):
        a, pos, neg, flat = st(-3, -5, -1), st(-3, -6, -0.5), st(2, -1, 5), st(-1, -4, 2)
        self.assertEqual(R.grade(a, pos, pos), "可靠")
        self.assertEqual(R.grade(a, pos, flat), "线索")
        self.assertEqual(R.grade(a, pos, neg), "不稳")
        self.assertEqual(R.grade(flat, pos, pos), "不显著")

    def test_changes(self):
        self.assertEqual(
            R.changes(
                {"x": "可靠", "y": "不显著", "z": "线索"},
                {"x": "不显著", "y": "不稳", "z": "不显著"},
            ),
            ["x：可靠 → 不显著"],
        )

    def test_annotate(self):
        d = {"a": {"b": st(2, 0.5, 4, blocks=10)}}
        R.annotate(d)
        self.assertEqual((d["a"]["b"]["sig"], d["a"]["b"]["few"]), (1, True))


if __name__ == "__main__":
    unittest.main()
