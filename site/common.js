/* 动量罗盘 · 子页面共用：深浅色切换、悬浮提示、导航栏 */
(function () {
  const root = document.documentElement;
  try { const t = localStorage.getItem("mc-theme"); if (t) root.dataset.theme = t; } catch (e) {}
  const ICON = {
    sun: '<svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
    moon: '<svg class="i" viewBox="0 0 24 24"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>'
  };
  const PAGES = [["./", "选股表"], ["report.html", "每日简报"], ["theme.html", "主题热力"], ["rank.html", "排名突破研究"], ["sim.html", "模拟买入"], ["method.html", "方法说明"]];
  window.mcNav = function (active) {
    const nav = document.createElement("nav");
    nav.className = "nav";
    nav.innerHTML = '<div class="nav-in"><a class="brand" href="./"><svg width="28" height="28" viewBox="0 0 32 32"><rect width="32" height="32" rx="9" fill="var(--acc)"/><circle cx="16" cy="16" r="9" fill="none" stroke="#fff" stroke-opacity=".35" stroke-width="1.6"/><path d="M16 16 22.5 9.5" stroke="#fff" stroke-width="2.4" stroke-linecap="round"/><path d="m16 16-4 4" stroke="#fff" stroke-opacity=".55" stroke-width="2.4" stroke-linecap="round"/><circle cx="16" cy="16" r="2" fill="#fff"/></svg><div>动量罗盘<small>MOMENTUM COMPASS</small></div></a>' +
      '<div class="navlinks">' + PAGES.map(([h, t]) => `<a href="${h}" class="${h === active ? "on" : ""}">${t}</a>`).join("") + '</div>' +
      '<div class="nav-r"><span class="live"><i></i><span id="upd"></span></span><button class="ib" id="th" title="切换深色 / 浅色"></button></div></div>';
    document.body.prepend(nav);
    const btn = document.getElementById("th");
    const setIcon = () => btn.innerHTML = root.dataset.theme === "dark" ? ICON.sun : ICON.moon;
    setIcon();
    btn.onclick = () => {
      root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
      try { localStorage.setItem("mc-theme", root.dataset.theme); } catch (e) {}
      setIcon();
      if (window.onTheme) window.onTheme();
    };
    fetch("data/meta.json?v=" + Date.now(), { cache: "no-store" }).then(r => r.json())
      .then(m => { document.getElementById("upd").textContent = "更新于 " + m.updated.slice(5) + " 北京时间"; }).catch(() => {});
    const vt = document.createElement("div"); vt.className = "vtip"; document.body.appendChild(vt);
    document.addEventListener("mouseover", e => { const el = e.target.closest("[data-tip]"); if (!el) { vt.style.opacity = 0; return; } vt.innerHTML = el.dataset.tip; vt.style.opacity = 1; });
    document.addEventListener("mousemove", e => {
      if (vt.style.opacity !== "1") return;
      const w = vt.offsetWidth, h = vt.offsetHeight; let x = e.clientX + 14, y = e.clientY + 16;
      if (x + w > innerWidth - 8) x = e.clientX - w - 14; if (y + h > innerHeight - 8) y = e.clientY - h - 14;
      vt.style.left = x + "px"; vt.style.top = y + "px";
    });
  };
  window.mcEsc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  window.mcPct = (v, d = 1) => v == null || isNaN(v) ? "—" : (v >= 0 ? "+" : "") + (Math.abs(v) >= 1000 ? v.toFixed(0) : v.toFixed(d)) + "%";
  window.MN = { us: "美股", crypto: "加密", jp: "日股", cn: "A股", hk: "港股", kr: "韩股", tw: "台股" };
})();
