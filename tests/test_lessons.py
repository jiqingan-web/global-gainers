"""教训检查（2026-12-19，土豆姐"每纠正一次就变成自动检查"）：tests/lessons_lint.py 是 smart-money/ops/lessons_lint.py 的复制品。
违反就测试失败；报错里写了怎么改。确属例外在行尾加 `lesson-ok: 规则名`。"""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lessons_lint as LL  # noqa: E402


class TestLessons(unittest.TestCase):
    def test_no_known_mistakes(self):
        v = LL.run(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
        self.assertFalse(v, "\n" + LL.report(v))


if __name__ == "__main__":
    unittest.main()
