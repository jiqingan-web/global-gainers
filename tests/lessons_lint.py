#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""教训检查器（2026-12-19，按土豆姐"每纠正一次就变成自动检查"）：把踩过的坑写成规则，报错直接告诉你怎么改。
唯一来源：smart-money/ops/lessons_lint.py；各仓库 tests/lessons_lint.py 是复制品（用 `python3 ops/lessons_lint.py --sync` 同步），
由各仓库 tests/test_lessons.py 在每次测试时运行，违反就测试失败、不上线。
确属例外的行尾加 `lesson-ok: 规则名`（写明理由）。
用法：python3 lessons_lint.py [仓库目录]      检查
      python3 lessons_lint.py --sync          把本文件复制到四个仓库的 tests/
"""
import ast, os, re, shutil, sys

RULES = {}


def rule(name, doc):
    def deco(f):
        RULES[name] = (doc, f)
        return f
    return deco


def files(root, exts):
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if x not in (".git", "node_modules", "__pycache__", "cache", "data", "history", "databranch", "site-build")]
        for f in fs:
            if f.endswith(exts) and f not in ("lessons_lint.py", "test_lessons_rules.py"):   # 检查器自己和它的反例不查
                yield os.path.join(d, f)


def lines(p):
    try:
        return open(p, encoding="utf-8", errors="replace").read().splitlines()
    except Exception:
        return []


def ok(line, name):
    return "lesson-ok: " + name in line or "lesson-ok:" + name in line


@rule("pkill-f", "不要用 pkill -f / pgrep -f：会匹配到自己的命令行把自己杀掉。改用 PID 文件或 `kill $PID`。")
def r_pkill(root):
    for p in files(root, (".sh", ".py", ".yml", ".command")):
        if p.endswith("lessons_lint.py"):
            continue
        for i, l in enumerate(lines(p), 1):
            if re.search(r"\bp(kill|grep)\s+-\w*f", l) and not l.strip().startswith("#") and not ok(l, "pkill-f"):
                yield p, i, l.strip()


@rule("const-default", "函数默认参数引用了模块级数值常量（如 k=FWD）：默认值在定义时就固定，之后改常量不生效。改成 k=None，函数里写 `k = k or 常量`。")
def r_const_default(root):
    for p in files(root, (".py",)):
        try:
            tree = ast.parse(open(p, encoding="utf-8").read())
        except Exception:
            continue
        consts = {t.id for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                  and isinstance(n.value.value, (int, float)) and not isinstance(n.value.value, bool)
                  for t in n.targets if isinstance(t, ast.Name) and t.id.isupper()}
        src = lines(p)
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in n.args.defaults + [x for x in n.args.kw_defaults if x is not None]:
                    if isinstance(d, ast.Name) and d.id in consts:
                        l = src[n.lineno - 1] if n.lineno <= len(src) else ""
                        if not ok(l, "const-default"):
                            yield p, n.lineno, l.strip()


@rule("zsh-glob", "mac sh（zsh）里的通配符没加 (N)：匹配不到时 zsh 直接报错；`ls 无参数` 还会列出整个目录导致误删。写成 `f=(*.pdf(N)); [ ${#f} -gt 0 ] && ...`。")
def r_zsh_glob(root):
    for p in files(root, (".sh",)):
        for i, l in enumerate(lines(p), 1):
            if "mac sh" in l and re.search(r"\*\.[A-Za-z0-9]+\b(?!\(N\))", l) and not ok(l, "zsh-glob"):
                yield p, i, l.strip()


@rule("gdelt-short", "GDELT 关键词太短（≤4 个字母的单词，如 HBM、OPEC）会被拒（phrase is too short）。改成更长的短语，如 \"high bandwidth memory\"、\"OPEC output\"。")
def r_gdelt(root):
    p = os.path.join(root, "themes", "attention.csv")
    if not os.path.exists(p):
        return
    import csv
    for i, r in enumerate(csv.DictReader(open(p, encoding="utf-8")), 2):
        for ph in re.findall(r'"([^"]+)"', r.get("news", "")):
            if len(ph.replace(" ", "")) <= 4:
                yield p, i, "%s：%s" % (r.get("id"), ph)


@rule("git-add-paths", "工作流里 git add 列了多个具体目录：其中一个不存在时 git add 直接失败（12-18 选股器没上线）。改成 git add 它们的父目录。")
def r_git_add(root):
    for p in files(os.path.join(root, ".github"), (".yml", ".yaml")):
        for i, l in enumerate(lines(p), 1):
            m = re.search(r"git add ([^&;|#]+)", l)
            if m and len([x for x in m.group(1).split() if not x.startswith("-")]) > 1 and not ok(l, "git-add-paths"):
                yield p, i, l.strip()


@rule("binance-us", "api.binance.com 拒绝美国 IP（GitHub Actions 在美国）。改用币安公开行情镜像 https://data-api.binance.vision 。")
def r_binance(root):
    for p in files(root, (".py", ".js", ".html")):
        if p.endswith("lessons_lint.py"):
            continue
        for i, l in enumerate(lines(p), 1):
            if "api.binance.com" in l and not l.strip().startswith(("#", "//", "*")) and not ok(l, "binance-us"):
                yield p, i, l.strip()


@rule("yahoo-ua", "请求 Yahoo 的 User-Agent 要用短的 'Mozilla/5.0'，长 UA 会被 429 限流。")
def r_yahoo_ua(root):
    for p in files(root, (".py",)):
        src = "\n".join(lines(p))
        if "yahoo.com" not in src:
            continue
        for i, l in enumerate(lines(p), 1):
            if re.search(r"Mozilla/5\.0 \(", l) and not ok(l, "yahoo-ua"):
                yield p, i, l.strip()


MAC_PATHS = ("monitor", os.path.join("research", "label_tool"))


@rule("py39", "这个文件在用户 Mac 上运行（Python 3.9），用了 3.10+ 语法（match、X | Y 类型注解等）。改成 3.9 兼容写法。")
def r_py39(root):
    for sub in MAC_PATHS:
        d = os.path.join(root, sub)
        if not os.path.isdir(d):
            continue
        for p in files(d, (".py",)):
            try:
                ast.parse(open(p, encoding="utf-8").read(), feature_version=(3, 9))
            except SyntaxError as e:
                yield p, e.lineno or 0, str(e.msg)


def run(root):
    out = []
    for name, (doc, f) in RULES.items():
        for p, i, l in f(root):
            out.append((name, doc, os.path.relpath(p, root), i, l[:160]))
    return out


def report(viol):
    return "\n".join("[%s] %s:%d  %s\n    → %s" % (n, p, i, l, d) for n, d, p, i, l in viol)


if __name__ == "__main__":
    if "--sync" in sys.argv:
        here = os.path.abspath(__file__)
        for r in ("smart-money", "stock-screener", "money-flow-radar", "global-gainers"):
            dst = os.path.join(os.path.expanduser("~/claude-work"), r, "tests", "lessons_lint.py")
            if os.path.isdir(os.path.dirname(dst)) and os.path.abspath(dst) != here:
                shutil.copy(here, dst)
                print("已同步 →", dst)
        sys.exit(0)
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    v = run(root)
    print(report(v) if v else "教训检查：全部通过（%d 条规则）" % len(RULES))
    sys.exit(1 if v else 0)
