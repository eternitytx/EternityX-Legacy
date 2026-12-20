"use strict";

// Settings pages share navigation only. Replace the whole editor on
// every route change so a previous page or identity cannot finish into it.
window.recallSettings = (() => {
  const titles = {
    settings:"自动记忆", sota:"模型与审核", daily:"每日整理", retrieval:"智能检索", limits:"用量与预算",
    clients:"设备与密钥", privacy:"隐私与例外", account:"账户与外观", advanced:"归档与维护",
  };
  const icons = {settings:"Inbox",sota:"SlidersHorizontal",daily:"Clock3",retrieval:"Search",limits:"Activity",
    clients:"KeyRound",privacy:"ShieldCheck",account:"Users",advanced:"Archive"};
  const panels = { plans: "settingsPlans", limits: "settingsLimits", retrieval: "settingsRetrieval",
    daily: "settingsDaily", sota:"settingsSota", advanced: "settingsAdvanced", writing: "settingsWriting", maintenance: "settingsMaintenance" };
  const panel = key => Object.hasOwn(panels, key) ? panels[key] : "";
  const destination = key => ({writing:"settings",private:"privacy",maintenance:"advanced",plans:"advanced"})[key] || key;
  const category = key => Object.hasOwn(titles, destination(key)) ? titles[destination(key)] : "";

  function row(id, title, value, body) {
    return `<section class="settings-row" id="${id}">
      <header><h2>${esc(title)}</h2><small class="settings-value">${esc(value)}</small></header>
      <div class="settings-editor">${body}</div>
    </section>`;
  }

  function mount(host, key, body) {
    const selected = destination(key);
    let shell = host.querySelector(".ws-settings");
    if (!shell) {
      host.innerHTML = `<div class="ws-content ws-settings">
        <div class="ws-title"><h2>设置</h2><span></span></div>
        <nav id="settingsNav" aria-label="设置分类">
          ${Object.entries(titles).map(([route, title]) => action(title, "route " + route, icons[route])).join("")}
        </nav>
        <div id="settingsBody"></div>
        <p class="err" role="alert"></p>
      </div>`;
      shell = host.firstElementChild;
    }
    const identity = shell.querySelector(".ws-title span");
    identity.textContent = selected === "account" ? "" : `账号 ${store.user} · 空间 ${store.project}`;
    for (const button of shell.querySelectorAll("#settingsNav button")) {
      if (button.dataset.cmd === "route " + selected) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
    const nav=shell.querySelector("#settingsNav");
    nav.onkeydown=event=>{
      const buttons=[...nav.querySelectorAll("button")], i=buttons.indexOf(event.target);
      const pos={ArrowDown:i+1,ArrowUp:i-1,ArrowRight:i+1,ArrowLeft:i-1,Home:0,End:buttons.length-1}[event.key];
      if (i<0 || !Number.isInteger(pos)) return;
      event.preventDefault();
      buttons[(pos+buttons.length)%buttons.length].focus();
    };
    shell.querySelector(".err").textContent = "";
    shell.querySelector("#settingsBody").innerHTML = body;
  }

  function current(root) {
    const { user, project } = store, session = token;
    return () => root.isConnected && session === token && store?.user === user && store?.project === project;
  }

  function account() {
    const activate = !webStudio && store.can_open_login;
    const password = activate || store.personal_login
      ? `<button type="button" class="action" id="change-member-password">${activate ? "开通个人登录" : "修改个人口令"}</button>`
      : "<small>当前登录方式不支持修改个人口令。</small>";
    workspace.mount("account", titles.account, `
      <section id="settingsAccount">
        <div class="settings-line"><div><small>本人账号</small><strong>${esc(store.user)}</strong></div>${password}</div>
        <div class="settings-line"><div><small>当前空间</small><strong>${esc(store.project)}</strong></div>
          ${action("空间与成员", "spacesDialog", "", "action")}</div>
        <form id="settings">
          <fieldset><legend>布局</legend>${choices("theme", styles, theme)}</fieldset>
          <fieldset><legend>外观</legend>${choices("mode", modes, mode)}</fieldset>
          <div class="settings-apply"><small role="status"></small><button type="submit" class="primary">应用</button></div>
        </form>
        <section class="local-models">
          <h3>本地模型与向量</h3>
          <dl>
            <dt>本地模型</dt><dd>${esc(store.model || "未提供")}</dd>
            <dt>辅助模型</dt><dd>${store.assistant ? esc(store.assistant.model || "未提供") : "未启用"}</dd>
            <dt>向量维度</dt><dd>${esc(store.dimensions ?? "未提供")}</dd>
          </dl>
        </section>
        ${action("退出登录", "logout", "", "muted")}
      </section>`);
    const root = $("#settingsAccount"), live = current(root);
    const change = root.querySelector("#change-member-password");
    if (change) change.onclick = () => { if (live()) changeMemberPassword(); };
    const status = root.querySelector("[role=status]");
    root.querySelector("form").onchange = () => { status.textContent = ""; };
    task("#settings", async (data, form) => {
      if (!live() || !Object.hasOwn(styles, data.theme) || !Object.hasOwn(modes, data.mode)) return;
      mode = data.mode;
      theme = data.theme;
      workspace.update();
      status.textContent = "正在保存…";
      form.inert = true;
      try {
        const saved = await remember();
        if (live()) status.textContent = saved ? "已保存。" : "当前页面已应用，未能确认保存。请重试。";
      } finally {
        form.inert = false;
      }
    });
  }

  function privacyLinks(d) {
    const e = d?.exceptions;
    const protectedCount = Number.isSafeInteger(e?.private) ? `已保护 ${e.private} 条记忆。` : "";
    const link = (cmd, label, hint) => `<button type="button" class="settings-line" data-cmd="${cmd}">
      <span><strong>${label}</strong><small>${hint}</small></span>${I("ChevronRight")}</button>`;
    return `<div id="settingsPrivacy">
      ${link("route private", "仅本地保护", protectedCount + "受保护的内容不发往云端。")}
      ${link("route access", "主动咨询与启动记忆", "设置空间咨询权限和单个凭证的访问范围。")}
      ${link("route projects", "项目例外", "为指定项目单独设置摘要模型。")}
      ${link("route share", "共享管理", "查看共享副本及授权。")}
    </div>`;
  }
  return { category, mount, account, privacyLinks, row, panel, panelRoutes: Object.keys(panels) };
})();
