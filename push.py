#!/usr/bin/env python3
"""微信推送（PushPlus），在 GitHub Actions 每次更新后运行，北京时间 8 点后每天只检查一次：
- 平日：只在长周期榜（90/120/180 天，市值≥10亿美元）有变化时推送——新进前十、跌出前十、前十内名次大变、逼近前十；
  没有变化就不推。
- 周一：推送周报（与 7 天前比），不管有没有变化都推。
FORCE_PUSH=1 时立刻按当天规则推一次（没有变化也推）。推送码来自环境变量 PUSHPLUS_TOKEN（仓库 Secrets）。
2026-12-18 起合并成一条"早报"：最上面是热点雷达的一句话结论（读雷达公开的 themes.json，同一份雷达结果只推一次），
下面是动量罗盘的长周期榜变动；雷达有新结果时，即使涨幅榜没变化也推。"""
import glob, json, os, urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
SITE = "https://jiqingan-web.github.io/global-gainers/"
STATE = os.path.join(ROOT, "history", "push_last.txt")
SNAP = os.path.join(ROOT, "history", "snap")
DATA = os.path.join(ROOT, "site", "data")
ORDER = ["us", "jp", "kr", "tw", "hk", "cn", "crypto"]
MN = {"us": "美股", "crypto": "加密", "jp": "日股", "cn": "A股", "hk": "港股", "kr": "韩股", "tw": "台股"}
PERIODS = (90, 120, 180)
RADAR = "https://jiqingan-web.github.io/money-flow-radar-site/"
RADAR_STATE = os.path.join(ROOT, "history", "push_radar_last.txt")
CAP = "1e9"
UP, DN, MU, ACC, WARN = "#e23b3b", "#0e9a57", "#8790a0", "#2563eb", "#b86e00"


def esc(s):
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def pct(v):
    return "—" if v is None else ("+" if v >= 0 else "") + ("%.0f" % v if abs(v) >= 100 else "%.1f" % v) + "%"


def load_snaps():
    out = {}
    for f in glob.glob(os.path.join(SNAP, "*.json")):
        try:
            out[os.path.basename(f)[:-5]] = json.load(open(f, encoding="utf-8"))
        except Exception:
            pass
    return out


def pick(snaps, today, back):
    """返回日期 ≤ 今天-back 的最近一份快照（back=1 即上一份）。"""
    lim = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=back)).strftime("%Y-%m-%d")
    ds = sorted(d for d in snaps if d <= lim)
    return (ds[-1], snaps[ds[-1]]) if ds else (None, None)


def events(table, base, m):
    """当前榜单 vs 某份快照：按股票汇总 90/120/180 天榜的进出与名次变化。"""
    if not base or m not in base:
        return None
    ev, any_period = {}, False
    names = dict((base[m].get("names") or {}))
    for d in PERIODS:
        L = table["lists"].get("%s_%d" % (m, d))
        key = "%d_%d" % (d, int(float(CAP)))
        prev10 = (base[m].get("top") or {}).get(key)
        if not L or prev10 is None:
            continue
        any_period = True
        prev30 = (base[m].get("top30") or {}).get(key) or prev10
        has30 = bool((base[m].get("top30") or {}).get(key))
        now = L["items"] + L.get("next", [])
        syms = [x["symbol"] for x in now]
        top10 = [x["symbol"] for x in L["items"]]
        for x in now:
            names[x["symbol"]] = x.get("name") or names.get(x["symbol"])
        ret = {x["symbol"]: x.get("ret") for x in now}
        pr = lambda s_: prev30.index(s_) + 1 if s_ in prev30 else None
        nr = lambda s_: syms.index(s_) + 1 if s_ in syms else None
        def add(s_, kind, p, n):
            e = ev.setdefault(s_, {"ret": ret.get(s_), "items": []})
            e["items"].append((d, kind, p, n))
            if ret.get(s_) is not None:
                e["ret"] = ret[s_]
        for s_ in top10:
            if s_ not in prev10:
                p = pr(s_)
                add(s_, "in" if (p is None or p > 15) else "edge_in", p if has30 or p is not None else None, nr(s_))
            elif abs(pr(s_) - nr(s_)) >= 3:
                add(s_, "move", pr(s_), nr(s_))
        for s_ in prev10:
            if s_ not in top10:
                n = nr(s_)
                add(s_, "out" if (n is None or n > 15) else "edge_out", pr(s_), n)
        if has30:
            for x in L.get("next", [])[:5]:
                p = pr(x["symbol"])
                if x["rank"] <= 15 and (p is None or p - x["rank"] >= 5):
                    add(x["symbol"], "near", p, x["rank"])
    if not any_period:
        return None
    for s_, e in ev.items():
        e["name"] = names.get(s_) or s_.split(":")[-1]
    return ev


def _rk(v, none="30名外"):
    return ("第%d" % v) if v else none


def render_market(m, ev, wk=False):
    """把一个市场的事件排成几行；返回 (html, 实质变化数)。"""
    ins, outs, nears, moves, edges = [], [], [], [], []
    for s_, e in ev.items():
        kinds = {k for _, k, _, _ in e["items"]}
        per = lambda k: [it for it in e["items"] if it[1] == k]
        if "in" in kinds:
            it = per("in")
            ins.append('<span style="color:%s">🆕 %s</span> 闯入%s天榜（%s，此前%s）<span style="color:%s">%s</span>' % (
                UP, esc(e["name"]), "/".join(str(x[0]) for x in it), "/".join(_rk(x[3]) for x in it),
                "/".join(_rk(x[2], "30名外") for x in it), UP, pct(e["ret"])))
        if "out" in kinds:
            it = per("out")
            outs.append('<span style="color:%s">📉 %s</span> 跌出%s天榜（%s→%s）' % (
                DN, esc(e["name"]), "/".join(str(x[0]) for x in it), "/".join(_rk(x[2]) for x in it), "/".join(_rk(x[3]) for x in it)))
        if "near" in kinds and not wk:
            it = per("near")
            nears.append('<span style="color:%s">🔜 %s</span> 逼近%s天榜（升至%s，此前%s）' % (
                ACC, esc(e["name"]), "/".join(str(x[0]) for x in it), "/".join(_rk(x[3]) for x in it), "/".join(_rk(x[2]) for x in it)))
        for d, k, p, n in per("move"):
            moves.append("%s %d天 %s→%s" % (esc(e["name"]), d, _rk(p), _rk(n)))
        for d, k, p, n in per("edge_in") + per("edge_out"):
            edges.append("%s %d天%s（%s→%s）" % (esc(e["name"]), d, "进" if k == "edge_in" else "出", _rk(p), _rk(n)))
    rows = ['<div style="margin:2px 0 2px 8px;font-size:13px">%s</div>' % x for x in ins + outs + nears]
    if moves:
        rows.append('<div style="margin:2px 0 2px 8px;font-size:12.5px;color:#555">↕ 名次大变：%s</div>' % "；".join(moves[:6]))
    if edges:
        rows.append('<div style="margin:2px 0 2px 8px;font-size:12px;color:%s">边缘进出（第10名上下换位）：%s</div>' % (MU, "；".join(edges[:8])))
    return "".join(rows), len(ins) + len(outs) + (0 if wk else len(nears)), len(ins), len(outs), len(nears)


def html_frame(title_line, body):
    return ('<div style="font-family:-apple-system,PingFang SC,sans-serif;font-size:14px;line-height:1.65;color:#1a1d23">'
            '<div style="font-size:12px;color:%s">%s</div>%s'
            '<p style="margin-top:14px"><a href="%s" style="color:%s">打开选股表 →</a>　<a href="%sreport.html" style="color:%s">完整简报 →</a></p>'
            '<p style="font-size:11px;color:%s">长周期榜：90/120/180 天涨幅前十，市值≥10亿美元。规则自动生成，不构成投资建议。</p></div>'
            % (MU, title_line, body, SITE, ACC, SITE, ACC, MU))


def daily(table, snaps, today, force):
    d1, s1 = pick(snaps, today, 1)
    secs, N = [], [0, 0, 0]
    for m in ORDER:
        ev = events(table, s1, m)
        if not ev:
            continue
        html, mat, a, b, c = render_market(m, ev)
        N[0] += a; N[1] += b; N[2] += c
        if mat:
            secs.append('<div style="margin-top:10px"><b>%s</b>%s</div>' % (MN[m], html))
    if not secs and not force:
        return None
    title = "动量罗盘 %s：长周期榜闯入%d · 跌出%d · 逼近%d" % (today[5:], N[0], N[1], N[2])
    body = ('<div style="font-size:12px;color:%s">对比 %s。只列实质变化：🆕 从第15名外闯入前十　📉 从前十跌到第15名外　🔜 第11~15名里快速上升（比前一天升5名以上）</div>' % (MU, d1)
            + ("".join(secs) or "<p>各市场长周期榜没有实质变化。</p>"))
    return title, html_frame("动量罗盘 · 长周期榜单变动 · %s" % today, body)


def weekly(table, snaps, report, today):
    d7, s7 = pick(snaps, today, 7)
    if not s7:                                   # 不足 7 天时，用最早的一份
        ds = sorted(d for d in snaps if d < today)
        d7, s7 = (ds[0], snaps[ds[0]]) if ds else (None, None)
    secs, ti, to = [], 0, 0
    for m in ORDER:
        ev = events(table, s7, m)
        html, mat, a, b, _ = render_market(m, ev, wk=True) if ev else ("", 0, 0, 0, 0)
        ti += a; to += b
        L = table["lists"].get("%s_90" % m)
        lead = []
        if L:
            ls = sorted(L["items"], key=lambda x: -((x.get("sig") or {}).get("streak") or 0))[:3]
            lead = ["%s（%d天）" % (esc(x["name"]), (x.get("sig") or {}).get("streak")) for x in ls if (x.get("sig") or {}).get("streak")]
        mk = next((x for x in (report or {}).get("markets", []) if x["m"] == m), None)
        temp = (' <span style="font-size:12px;color:%s">%s · 90天上涨 %s%%</span>' % (MU, esc(mk["regime"]), mk["up90"])) if mk else ""
        secs.append('<div style="margin-top:12px"><b>%s</b>%s%s%s</div>' % (
            MN[m], temp, html or '<div style="margin:2px 0 2px 8px;font-size:13px;color:%s">本周长周期榜没有实质变化</div>' % MU,
            ('<div style="margin:2px 0 2px 8px;font-size:12px;color:%s">90天榜在榜最久：%s</div>' % (MU, "、".join(lead))) if lead else ""))
    th = (report or {}).get("themes") or []
    theme = ('<div style="margin-top:12px"><b>跨市场主题</b><div style="font-size:13px;margin-left:8px">%s</div></div>'
             % "<br>".join("%s：%s" % (esc(t["name"]), "、".join("%s %d%%" % (MN[x["m"]], x["share"]) for x in t["markets"])) for t in th[:4])) if th else ""
    head = "".join("<li>%s</li>" % esc(x) for x in (report or {}).get("headline", []))
    body = ('<ul style="margin:6px 0;padding-left:18px">%s</ul>' % head if head else "") + \
           '<div style="font-size:12px;color:%s">本周对比 %s：长周期榜实质闯入 %d 只、跌出 %d 只</div>' % (MU, d7, ti, to) + "".join(secs) + theme
    title = "动量罗盘 周报 %s：长周期榜闯入%d · 跌出%d" % (today[5:], ti, to)
    return title, html_frame("动量罗盘 · 周报 · %s（对比 %s）" % (today, d7), body)


def radar_news():
    """热点雷达最新一句话 → (雷达日期, html, 标题短语)；拿不到或已经推过返回 (None, "", "")"""
    try:
        req = urllib.request.Request(RADAR + "themes.json", headers={"User-Agent": "Mozilla/5.0"})
        d = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
    except Exception as e:
        print("热点雷达：没拿到 themes.json", repr(e)[:80]); return "FAIL", "", ""
    rd = d.get("date")
    last = open(RADAR_STATE).read().strip() if os.path.exists(RADAR_STATE) else ""
    if not rd or rd == last or not d.get("headline"):
        return None, "", ""
    res = [t["name"] for t in d.get("themes", []) if t.get("stage") == "确认"]
    short = ("共振 " + "、".join(res[:3])) if res else "无共振"
    html = ('<div style="margin:6px 0 12px;padding:8px 10px;background:#f4f7fb;border-left:4px solid %s">'
            '<b>热点雷达</b>（美股收盘 %s）<div style="font-size:13px;margin-top:3px">%s</div>'
            '<a href="%s" style="color:%s;font-size:13px">打开热点雷达 →</a></div>'
            % (ACC, esc(rd), esc(d["headline"].split("】", 1)[-1]), RADAR, ACC))
    return rd, html, short


SMART = "https://jiqingan-web.github.io/smart-money-live/"


def smart_news():
    """聪明钱昨夜（2026-12-21）：读手机版看板的公开数据（不含私密部分），最多 3 行。
    近 24 小时开仓/加仓/反手按币+方向合并（不含掉榜续盯钱包），取钱包数最多的 2 组 + 多空最一边倒的币；拿不到返回 ""。"""
    try:
        req = urllib.request.Request(SMART + "live.json", headers={"User-Agent": "Mozilla/5.0"})
        d = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
    except Exception as e:
        print("聪明钱：没拿到 live.json", repr(e)[:80]); return ""
    import time as _t
    if _t.time() - (d.get("t") or 0) > 3 * 3600:
        return '<div style="margin:6px 0;font-size:13px;color:%s">⚠️ 聪明钱手机版数据已超过 3 小时没更新</div>' % WARN
    G = {}
    for e in d.get("events", []):
        if not any(k in e["kind"] for k in ("开", "加", "反手")) or e.get("srcs") == ["掉榜续盯"]:
            continue
        k = (e["coin"], 1 if "多" in e["kind"] else -1)
        g = G.setdefault(k, {"w": set(), "sum": 0})
        g["w"].add(e["addr"]); g["sum"] += e["dntl"]
    top = sorted(G.items(), key=lambda kv: (-len(kv[1]["w"]), -kv[1]["sum"]))[:2]
    usd = lambda v: "$%.0f万" % (v / 1e4) if v < 1e8 else "$%.2f亿" % (v / 1e8)
    lines = ["%s %s：%d 个钱包、%s" % (c, "做多" if dr > 0 else "做空", len(g["w"]), usd(g["sum"])) for (c, dr), g in top]
    cons = [x for x in (d.get("cons") or {}).get("", []) if x["nl"] + x["ns"] >= 8]
    if cons:
        b = max(cons, key=lambda x: abs(x["nl"] - x["ns"]) / (x["nl"] + x["ns"]))
        lines.append("最一边倒：%s %s（%d 人对 %d 人）" % (b["coin"], "多" if b["nl"] > b["ns"] else "空", max(b["nl"], b["ns"]), min(b["nl"], b["ns"])))
    if not lines:
        lines = ["昨夜没有新开仓"]
    return ('<div style="margin:6px 0 12px;padding:8px 10px;background:#f4f7fb;border-left:4px solid %s">'
            '<b>聪明钱昨夜</b><div style="font-size:13px;margin-top:3px">%s</div>'
            '<div style="font-size:12px;color:%s">只是信息，不是开单理由（跟单检验见看板"战绩"）</div>'
            '<a href="%s" style="color:%s;font-size:13px">打开聪明钱看板 →</a></div>' % (ACC, "<br>".join(esc(x) for x in lines), MU, SMART, ACC))


def send(token, title, content):
    body = json.dumps({"token": token, "title": title, "content": content, "template": "html"}).encode()
    req = urllib.request.Request("https://www.pushplus.plus/send", data=body, headers={"Content-Type": "application/json"})
    res = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
    print("PushPlus 返回：", res.get("code"), res.get("msg"))
    return res.get("code") == 200


def main():
    token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    if not token:
        print("未配置 PUSHPLUS_TOKEN，跳过推送"); return
    now = datetime.now(timezone(timedelta(hours=8)))
    today = now.strftime("%Y-%m-%d")
    force = os.environ.get("FORCE_PUSH") in ("1", "true", "True")
    last = open(STATE).read().strip() if os.path.exists(STATE) else ""
    if not force and (now.hour < 8 or last == today):
        print("今天已检查过或未到 8 点，跳过（上次 %s）" % last); return
    try:
        table = json.load(open(os.path.join(DATA, "table_%s.json" % CAP), encoding="utf-8"))
    except Exception:
        print("没有榜单数据，跳过"); return
    try:
        report = json.load(open(os.path.join(DATA, "report.json"), encoding="utf-8"))
    except Exception:
        report = None
    snaps = load_snaps()
    try:
        rd, rhtml, rshort = radar_news()
    except Exception as e:                       # 雷达数据格式变了也不能拖垮整个更新
        print("热点雷达解析失败：", repr(e)[:120]); rd, rhtml, rshort = "FAIL", "", ""
    if rd == "FAIL":
        if now.hour < 11 and not force:
            print("热点雷达还没取到，11 点前每小时再试，先不推"); return
        rd, rhtml, rshort = None, "", ""
    msg = weekly(table, snaps, report, today) if now.weekday() == 0 else daily(table, snaps, today, force or bool(rd))
    try:                                         # 全部看板一键自检（服务器 07:45 写入 history/verify/latest.json，2026-12-19）
        vf = json.load(open(os.path.join(ROOT, "history", "verify", "latest.json"), encoding="utf-8"))
    except Exception:
        vf = None
    if msg and vf and vf.get("date") == today:
        t, c = msg
        if vf["fail"] or vf["warn"]:
            vline = ('<div style="margin:6px 0;font-size:13px"><b>看板自检</b>（%s）：通过 %d · 提醒 %d · <b style="color:%s">失败 %d</b><br>%s</div>'
                     % (esc(vf["t"][11:]), vf["ok"], vf["warn"], UP if vf["fail"] else MU, vf["fail"], "<br>".join("· " + esc(x) for x in vf["items"][:5])))
        else:
            vline = '<div style="margin:6px 0;font-size:13px;color:%s">看板自检：全部 %d 项通过</div>' % (MU, vf["ok"])
        msg = (t, c.replace('</div>', '</div>' + vline, 1))
    elif msg and vf is not None and vf.get("date") != today:
        t, c = msg
        msg = (t, c.replace('</div>', '</div><div style="margin:6px 0;font-size:13px;color:%s">⚠️ 今天的看板自检没有跑（最近一次 %s），服务器可能出问题了</div>' % (WARN, esc(vf.get("t", "—"))), 1))
    try:                                         # 数据自检有问题：早报里提一句（2026-12-19）
        al = json.load(open(os.path.join(DATA, "meta.json"), encoding="utf-8")).get("alerts") or []
    except Exception:
        al = []
    if msg and al:
        t, c = msg
        msg = (t, c.replace('</div>', '</div><div style="margin:6px 0;color:%s;font-size:13px">⚠️ 动量罗盘数据自检发现 %d 个问题（如：%s），榜单可能不完整，网页顶部可查看。</div>' % (WARN, len(al), esc(al[0])), 1))
    try:
        shtml = smart_news()
    except Exception as e:
        print("聪明钱段落失败：", repr(e)[:120]); shtml = ""
    if msg and shtml:                            # 聪明钱昨夜（放在雷达下面）
        t, c = msg
        msg = (t, c.replace('</div>', '</div>' + shtml, 1))
    if msg and rd:                               # 合并成一条早报：雷达在上，涨幅榜在下
        t, c = msg
        msg = ("早报 %s｜雷达：%s｜%s" % (today[5:], rshort, t.split("：", 1)[-1]),
               c.replace('</div>', '</div>' + rhtml, 1))
    ok = True
    if msg:
        try:
            ok = send(token, *msg)
        except Exception as e:
            print("推送失败：", repr(e)); ok = False
    else:
        print("长周期榜没有变化，今天不推送")
    if ok:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        open(STATE, "w").write(today)
        if rd and msg:
            open(RADAR_STATE, "w").write(rd)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:                       # 推送失败不能让快照、网站部署跟着失败（2026-12-19 审核）
        import traceback; traceback.print_exc()
