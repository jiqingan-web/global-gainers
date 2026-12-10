#!/usr/bin/env python3
"""每天把简报推送到微信（PushPlus）。在 GitHub Actions 里每次更新后运行：
北京时间 8 点后、当天还没推过才推；FORCE_PUSH=1 时强制推一次。推送码来自环境变量 PUSHPLUS_TOKEN（仓库 Secrets）。"""
import json, os, sys, urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
SITE = "https://jiqingan-web.github.io/global-gainers/"
STATE = os.path.join(ROOT, "history", "push_last.txt")
MN = {"us": "美股", "crypto": "加密", "jp": "日股", "cn": "A股", "hk": "港股", "kr": "韩股", "tw": "台股"}


def esc(s):
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def pct(v, d=1):
    return "—" if v is None else ("+" if v >= 0 else "") + ("%.0f" % v if abs(v) >= 1000 else ("%." + str(d) + "f") % v) + "%"


def build_html(r):
    up, dn, mu = "#e23b3b", "#0e9a57", "#8790a0"
    h = ['<div style="font-family:-apple-system,PingFang SC,sans-serif;font-size:14px;line-height:1.6;color:#1a1d23">']
    h.append('<div style="font-size:12px;color:%s">动量罗盘 · %s · 生成于 %s</div>' % (mu, r["date"], r["generated"][5:]))
    h.append('<h3 style="margin:8px 0 6px">今日要点</h3><ul style="margin:0;padding-left:18px">')
    h += ["<li>%s</li>" % esc(x) for x in r["headline"]]
    h.append("</ul>")
    # 市场温度
    h.append('<h3 style="margin:14px 0 6px">市场温度 <span style="font-size:12px;color:%s;font-weight:400">90天上涨占比 · 较昨天</span></h3>' % mu)
    h.append('<table style="border-collapse:collapse;width:100%;font-size:13px">')
    for m in r["markets"]:
        c = up if m["regime"] in ("强势", "中性偏强") else dn if m["regime"] == "弱势" else mu
        d1 = m.get("d1")
        dd = "" if d1 is None else '<span style="color:%s">%s%.1f</span>' % (up if d1 > 0 else dn if d1 < 0 else mu, "↑" if d1 > 0 else "↓" if d1 < 0 else "", abs(d1))
        h.append('<tr><td style="padding:3px 0">%s</td><td style="color:%s">%s</td><td style="text-align:right">%s%%</td><td style="text-align:right;width:52px">%s</td></tr>'
                 % (esc(m["name"]), c, esc(m["regime"] + ("·" + m["short"] if m.get("short") else "")), m["up90"], dd))
    h.append("</table>")
    # 关注
    if r.get("watch"):
        h.append('<h3 style="margin:14px 0 6px">建议关注 Top 5</h3>')
        for i, w in enumerate(r["watch"][:5]):
            h.append('<div style="padding:7px 0;border-top:1px solid #eee"><b>%d. %s</b> <span style="color:%s;font-size:12px">%s · %s</span> <b style="color:%s;float:right">%s</b>'
                     % (i + 1, esc(w["name"]), mu, MN.get(w["m"], ""), esc(w.get("ind") or ""), up if w["ret"] >= 0 else dn, pct(w["ret"])))
            if w.get("biz"):
                h.append('<div style="font-size:12px;color:#555">%s</div>' % esc(w["biz"][:40]))
            reasons = "；".join(w["why"][:3])
            h.append('<div style="font-size:12px;color:#2563eb">✓ %s</div>' % esc(reasons))
            if w.get("warn"):
                h.append('<div style="font-size:12px;color:#b86e00">⚠ %s</div>' % esc("；".join(w["warn"][:2])))
            h.append("</div>")
    # 主题
    if r.get("themes"):
        h.append('<h3 style="margin:14px 0 6px">跨市场主题</h3>')
        for t in r["themes"][:4]:
            h.append('<div style="font-size:13px"><b>%s</b>：%s</div>' % (esc(t["name"]), "、".join("%s %d%%" % (MN.get(x["m"], ""), x["share"]) for x in t["markets"])))
    # 新上榜
    new = [(c["m"], x) for c in r.get("changes", []) if c["days"] == 90 for x in c["new"] if (x.get("ret") or 0) > 0]
    if new:
        new.sort(key=lambda z: -z[1]["ret"])
        h.append('<h3 style="margin:14px 0 6px">今日新上榜（90天榜）</h3><div style="font-size:13px">')
        h.append("、".join("%s %s <span style='color:%s'>%s</span>" % (MN.get(m, ""), esc(x["name"]), up, pct(x["ret"])) for m, x in new[:6]))
        h.append("</div>")
    h.append('<p style="margin-top:16px"><a href="%s" style="color:#2563eb">打开动量罗盘选股表 →</a>　<a href="%sreport.html" style="color:#2563eb">完整简报 →</a></p>' % (SITE, SITE))
    h.append('<p style="font-size:11px;color:%s">规则自动生成，仅供参考，不构成投资建议。</p></div>' % mu)
    return "".join(h)


def main():
    token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    if not token:
        print("未配置 PUSHPLUS_TOKEN，跳过推送"); return
    now = datetime.now(timezone(timedelta(hours=8)))
    today = now.strftime("%Y-%m-%d")
    force = os.environ.get("FORCE_PUSH") in ("1", "true", "True")
    last = open(STATE).read().strip() if os.path.exists(STATE) else ""
    if not force and (now.hour < 8 or last == today):
        print("今天已推送或未到 8 点，跳过（上次 %s）" % last); return
    rp = os.path.join(ROOT, "site", "data", "report.json")
    if not os.path.exists(rp):
        print("没有简报数据，跳过"); return
    r = json.load(open(rp, encoding="utf-8"))
    title = "动量罗盘 %s：%s" % (today[5:], (r["headline"][0] if r["headline"] else "每日简报")[:40])
    body = json.dumps({"token": token, "title": title, "content": build_html(r), "template": "html"}).encode()
    req = urllib.request.Request("https://www.pushplus.plus/send", data=body, headers={"Content-Type": "application/json"})
    try:
        res = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
    except Exception as e:
        print("推送失败：", repr(e)); return
    print("PushPlus 返回：", res.get("code"), res.get("msg"))
    if res.get("code") == 200:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        open(STATE, "w").write(today)


if __name__ == "__main__":
    main()
