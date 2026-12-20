"use strict";
// Only these names can appear in history. Tickets, filters and content stay out of URLs.
const workspace = (() => {
  // Destinations remain independent hash routes, even when they share a section.
  const groups = [
    ["", [
      ["home", "总览", "House"],
      ["reviews", "待审核", "Inbox"],
      ["batches", "SOTA 审核", "Sparkles"],
      ["chat", "记忆问答", "MessageSquareText"],
    ]],
    ["内容", [
      ["projects", "项目档案", "FolderOpen"],
      ["list", "记忆", "List"],
      ["map", "记忆图谱", "Waypoints"],
      ["atlas", "记忆目录", "Layers", "graph", "life"],
      ["library", "资料库", "Files"],
      ["images", "图片检索", "Photo"],
    ]],
    ["管理", [
      ["desk", "运行记录", "History", "learning", "jobs", "stats", "events"],
      ["calls", "召回记录", "History"],
      ["curator", "手动整理", "Sparkles"],
      ["conflicts", "记忆治理", "ShieldCheck", "share", "policy", "access"],
    ]],
  ];
  const sections = {
    list: ["map", "atlas"],
    library: ["images"],
    desk: ["calls", "curator", "conflicts"],
  };
  const secondary = new Set(Object.values(sections).flat());
  const entries = groups.flatMap(([, rows]) => rows);
  const memory = ["map", "list", "calls"];
  const consoleRoutes = {
    ask: "assistant",
    jobs: "settings",
    ...Object.fromEntries(window.recallSettings.panelRoutes.map(key => [key,key])),
    privacy: "privacy",
    private: "private",
  };
  const entry = (key) => window.recallSettings.category(key) ? ["settings", "设置"] :
    entries.find(([id, , , ...more]) => id === (key === "assistant" ? "chat" : key) || more.includes(key));
  const deskRoute = (tab) => (tab === "home" ? "desk" : tab);
  const deskTabs = (tab) => {
    const [id, , , ...more] = entry(tab === "batches" ? "desk" : deskRoute(tab));
    if (id === "desk") more.splice(1, 0, "batches");
    return [id === "desk" ? "home" : id, ...more];
  };
  let current = "",
    pending = "",
    previousMemory = "",
    privacyDetail = "",
    homeRequest = 0;
  const mobile = matchMedia("(max-width: 1020px)");
  const page = () => document.getElementById("page");
  function reset() {
    branches.leave(true);
    clearTimeout(timer);
    ++homeRequest;
    current = pending = previousMemory = privacyDetail = "";
    document.title = "Recall Studio";
    $("#app").replaceChildren();
  }
  function initial(fragment) {
    if (!entry(fragment)) return false;
    if (!store) pending = fragment;
    return true;
  }
  function init() {
    $("#app").innerHTML = `<div id="shell"><header></header>
      <div id="rail"></div><button id="veil" data-cmd="menu" aria-label="收起目录" tabindex="-1"></button>
      <div id="memory" hidden></div><section id="page" tabindex="-1" role="main"></section></div>`;
    // An explicit link always wins. New accounts have no saved memory view.
    const preferred = store.prefs.view;
    const start = pending || (Number.isInteger(preferred) && memory[preferred]) || "home";
    pending = "";
    current = "";
    history.replaceState(null, "", "#" + start);
    navigate(start);
  }
  function menu(open = !$("#shell")?.classList.contains("expanded")) {
    const shell = $("#shell");
    if (!shell) return;
    open = mobile.matches && open;
    const returnFocus = $("#rail").contains(document.activeElement);
    shell.classList.toggle("expanded", open);
    $("#rail").inert = mobile.matches && !open;
    for (const node of [page(), $("#memory"), $("header")]) node.inert = open;
    $("#openMenu").setAttribute("aria-expanded", String(open));
    if (open) {
      const chosen = $("#rail [aria-current]");
      chosen?.focus();
    }
    else if (returnFocus && mobile.matches) $("#openMenu").focus();
  }
  mobile.addEventListener("change", () => menu(false));
  function destinations(parent) {
    const total = store.notes.filter(note => note.status === "draft" && note.scope === "private" && note.owner === store.user).length;
    function link([id, name, icon]) {
      if (id === "reviews" && store.decisions?.delegated) name = "审核记录";
      const count = id === "reviews" ? total : id === "library" ? archiveTotal() : 0;
      return `<button data-cmd="route ${id}" class="dest-${id}" aria-label="${name}${count ? "，" + count + " 条" : ""}" ${parent === id ? 'aria-current="page"' : ""}>
        ${I(icon)}<span>${name}</span>${count ? `<small>${count}</small>` : ""}</button>`;
    }
    function group(row) {
      const [id, name] = row;
      const children = sections[id];
      if (!children) return link(row);
      return `<div class="ws-group">
        ${link(row)}
        <div class="ws-children" id="links-${id}">
          ${children.map(key => link(entry(key))).join("")}
        </div>
      </div>`;
    }
    return groups.map(([title, rows]) =>
      (title ? `<h2>${title}</h2>` : "") + rows.filter(([id]) => !secondary.has(id)).map(group).join("")
    ).join("");
  }
  function chrome() {
    if (!$("#shell")) return;
    paint();
    const [parent, label] = entry(current);
    document.title = (window.recallSettings.category(current) || label) + " · Recall Studio";
    const choices = Object.entries(styles)
      .map(
        ([key, name]) =>
          `<button aria-pressed="${theme === key}" class="${theme === key ? "on" : ""}" data-cmd="setTheme ${key}">${name}</button>`,
      )
      .join("");
    $("header").innerHTML =
      `<button id="openMenu" class="icon" aria-label="打开导航" aria-controls="rail" data-cmd="menu">${I("Menu")}</button>
      <button class="crumb-project" data-cmd="spacesDialog" title="切换项目与管理成员">${I("Folder")}<span class="truncate">${esc(store.project)}</span></button>
      <span class="ws-label"><span aria-hidden="true">/</span>${label}</span><div class="fill"></div>
      <button class="ws-search" data-cmd="searchDialog" aria-label="检索记忆 ⌘K">${I("Search")}<span>检索记忆</span><kbd>⌘ K</kbd></button>
      ${current === "account" ? "" : `<div class="tabs" aria-label="布局" title="选择界面布局">${choices}</div>`}
      <button class="primary new" aria-label="新增记忆" data-cmd="edit">${I("Plus")}<span>新增记忆</span></button>`;
    const rail = $("#rail"),
      scroll = rail.querySelector("nav")?.scrollTop;
    rail.innerHTML = `<div class="ws-brand">${brand}${btn("X", "关闭导航", "menu")}</div>
      <nav aria-label="工作空间">${destinations(parent)}</nav>
      <button class="ws-user" aria-label="设置" data-cmd="route settings" ${parent === "settings" ? 'aria-current="page"' : ""}>
        ${I("Settings2")}设置<span class="truncate">${esc(store.user)}</span></button>`;
    rail.querySelector("nav").scrollTop = scroll || 0;
    menu(false);
    rail.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
  }
  function select(key) {
    if (!entry(key)) return;
    if (key !== "home") clearTimeout(timer);
    if (current !== key) {
      privacyDetail = current === "privacy" && ["access", "share", "projects"].includes(key) ? key : "";
      current = key;
      if (location.hash !== "#" + key) history.pushState(null, "", "#" + key);
    }
    chrome();
  }
  function mount(key, title, body, wide = false) {
    branches.leave();
    if (modal.open) modal.close();
    opened = false;
    $("#memory").hidden = true;
    $("#memory").replaceChildren();
    select(key);
    const host = page();
    host.hidden = false;
    host.dataset.route = key;
    const category = window.recallSettings.category(key);
    host.setAttribute("aria-label", category || title);
    if (category) window.recallSettings.mount(host, key, body);
    else host.innerHTML = wide
      ? body
      : `<div class="ws-content"><div class="split ws-title"><h2>${esc(title)}</h2></div>${body}<p class="err" role="alert"></p></div>`;
    host.scrollTop = 0;
    if (!host.querySelector("#settingsNav [aria-current]:focus")) host.focus({ preventScroll: true });
  }
  function showMemory() {
    previousMemory = memory[view];
    select(previousMemory);
    page().replaceChildren();
    page().hidden = true;
    $("#memory").hidden = false;
  }
  function navigate(key) {
    if (!store || !entry(key)) return;
    if (modal.open) modal.close();
    if (memory.includes(key)) return viewAs(memory.indexOf(key));
    if (key === "home") return dashboard();
    if (key === "reviews") return reviewInbox();
    if (key === "batches") return window.recallDesk(key, {group: $(".au-effect")?.dataset.returnGroup});
    if (key === "library") return libraryDialog();
    if (key === "images") return window.recallImages();
    if (key === "projects") return dossierDialog();
    if (key === "clients") return clients();
    if (key === "account") return window.recallSettings.account();
    if (key === "curator") return openCurator();
    const section = Object.keys(consoleRoutes).find(
      (k) => consoleRoutes[k] === key,
    );
    if (section) return window.agentConsole("", section);
    return window.recallDesk(key === "desk" ? "home" : key);
  }
  function escape() {
    if ($("#shell")?.classList.contains("expanded")) menu(false);
    else if (opened) dismiss();
    else if (current === "private" || (privacyDetail && current === privacyDetail)) navigate("privacy");
    else if (current === "assistant") navigate("chat");
    else if (current && current !== "home" && !memory.includes(current))
      navigate(previousMemory || "home");
  }
  function update() {
    if (current === "home") dashboard(true);
    else if (memory.includes(current)) render(true);
    else chrome();
  }
  function dashboard(keep = false) {
    const y = keep ? page().scrollTop : 0;
    const notes = store.notes.filter((n) => n.status === "active");
    const drafts = store.notes.filter((n) => n.owner === store.user && n.scope === "private" && n.status === "draft");
    const newest = drafts.reduce((last, n) =>
      !last || n.updated > last.updated ? n : last, null);
    const shared = notes.filter((n) => n.scope === "shared").length;
    const counts = Object.entries(kinds).map(([kind, name]) => [
      kind,
      name,
      notes.filter((n) => n.kind === kind).length,
    ]);
    const num = (n) => n.toLocaleString("zh-CN");
    const stat = (key, name, total, icon, detail) =>
      `<button data-cmd="${key}" class="ws-stat"><span>${I(icon)}${name}</span><strong>${num(total)}</strong><small>${detail}</small></button>`;
    const recent = notes
      .slice()
      .sort((a, b) => b.updated.localeCompare(a.updated))
      .slice(0, 6);
    const colors = [
      "var(--s)",
      "var(--d)",
      "var(--c)",
      "var(--p)",
      "#e5819b",
      "#96ad56",
    ];
    let offset = 0;
    const ring = counts
      .map(([, name, n], i) => {
        const ratio = (n * 100) / (notes.length || 1),
          start = offset;
        offset += ratio;
        return n
          ? `<circle pathLength="100" cx="60" cy="60" r="49" stroke="${colors[i]}" stroke-dasharray="${Math.max(0.1, ratio - (ratio < 100 ? 0.7 : 0))} 100" stroke-dashoffset="${-start}"/>`
          : "";
      })
      .join("");
    mount(
      "home",
      "空间总览",
      `<div class="ws-home">
      <div class="ws-welcome"><div><h1>空间总览</h1><p>${esc(store.project)} · 当前身份 ${esc(store.user)}</p></div>
      ${btn("RotateCcw", "刷新", "reloadData")}${action("问记忆", "route chat", "MessageSquareText", "primary")}</div>
      <div class="ws-inbox${newest ? " pending" : ""}">
        ${I("Inbox")}
        <div><h2>${store.decisions?.delegated ? "Astra 自动终审 · " + (newest ? num(drafts.length) + " 条草稿处理中" : "无需人工审核") : newest ? num(drafts.length) + " 条草稿待审核" : "暂无待审核草稿"}</h2>
        ${newest ? `<p class="truncate">最近一条 · ${esc(newest.title || "未命名草稿")}</p>` : ""}</div>
        ${action(store.decisions?.delegated ? "查看决定" : newest ? "开始审核" : "查看审核", "route reviews", "ArrowRight", newest ? "primary" : "action")}
      </div>
      <div id="wsAutomation" aria-label="学习与整理进展">正在核对授权和学习记录…</div>
      <div class="ws-stats">
        ${stat("toStatus active", "生效记忆", notes.length, "Layers", num(shared) + " 条项目共享")}
        ${stat("toStatus draft", "私人草稿", drafts.length, "Inbox", "在记忆列表中查看")}
        ${stat("route library", "资料库", archiveTotal(), "Files", "按主题与子类浏览")}
        ${stat("route clients", "已授权凭证", store.clients.length, "Cable", "查看客户端权限")}
      </div>
      <div class="ws-grid"><section class="ws-recent"><div class="split"><h2>最近生效与更新</h2>${action("全部记忆", "toStatus active", "ArrowRight", "action")}</div>
      ${recent.map((n) => `<button data-cmd="jumpGraph ${esc(n.id)}">${ico(kindsIcon[n.kind], visualKey(n))}<span class="truncate">${esc(n.title)}<small>${esc(kinds[n.kind])} · ${esc(n.client)} · ${scopeName(n)}</small></span><time>${fmt(n.updated)}</time></button>`).join("") || empty("还没有生效的记忆", "写下第一条事实、偏好或决定。", action("新增记忆", "edit", "Plus", "action"))}
      </section><section class="ws-kinds"><div class="split"><h2>记忆分布</h2>${action("查看图谱", "route map", "Waypoints", "action")}</div>
        <div class="ws-distribution"><div class="ws-ring"><svg aria-hidden="true" viewBox="0 0 120 120" stroke-width="14" fill="none"><circle cx="60" cy="60" r="49" stroke="var(--line)"/>${ring}</svg><strong>${num(notes.length)}</strong></div>
        <div>${counts.map(([kind, name, n], i) => `<button data-cmd="openCategory ${kind}" ${n ? "" : "disabled"}><i style="background:${colors[i]}"></i>${name}<b>${num(n)}</b></button>`).join("")}</div></div>
      </section><section class="ws-running"><div class="split"><h2>服务状态</h2>${action("后台整理", "route desk", "ArrowRight", "action")}</div><div id="wsService" role="status">正在读取…</div></section></div></div>`,
      true,
    );
    page().scrollTop = y;
    pollService();
  }
  // Keep the learning and project links in the same live region as the
  // existing controls. Move them first in the DOM for keyboard users too.
  function arrangeOverview(section) {
    const columns = section.querySelector(".au-columns");
    if (!columns) return;
    section.prepend(columns);
    const progress = columns.querySelector(".au-lines");
    if (progress) {
      const project = progress.querySelector('[data-cmd^="projectChange "], [data-cmd="route projects"]');
      const pending = progress.querySelector('[data-cmd="learning pending"]');
      if (pending) {
        pending.querySelector("span").textContent = store.decisions?.delegated ? "Astra 学习队列" : "学习待审";
        progress.prepend(pending);
      }
      if (project) progress.prepend(project);
      const heading = document.createElement("h2");
      heading.textContent = "项目与整理进展";
      progress.prepend(heading);
    }
  }
  let timer;
  function pollService() {
    clearTimeout(timer);
    if (current !== "home" || document.hidden) return;
    const node = $("#wsService"),
      request = ++homeRequest;
    if (!node) return;
    const live = () => request === homeRequest && node.isConnected;
    const section = $("#wsAutomation");
    if (!window.recallAutomation) {
      section.textContent = "后台整理组件未载入，请重新加载页面。";
      node.innerHTML = action("查看任务", "route jobs", "ArrowRight", "action");
      return;
    }
    window.recallAutomation.read(live)
      .then(data => {
        if (live() && !section.contains(document.activeElement) && !section.querySelector("details[open],.au-catalog[aria-busy]")) {
          section.innerHTML = window.recallAutomation.home(data);
          arrangeOverview(section);
          const catalog = window.recallAutomation.bindCatalog(section,data);
          window.recallAutomation.bindCurator(section,catalog);
        }
        if (!live() || node.contains(document.activeElement)) return;
        const worker = data.worker, auto = data.exceptions.patrol;
        const patrol = data.mode === "paused" ? "全局暂停" : typeof auto !== "boolean" ? "未知" :
          !auto ? "已关闭" : worker?.running === false ? "待服务启动" : "已开启";
        node.innerHTML = `<button data-cmd="route jobs"><span><i class="${worker?.running === true ? "running" : ""}"></i>任务服务</span><b>${typeof worker?.running !== "boolean" ? "未知" : worker.running ? "运行中" : "已停止"}</b></button>
        <button data-cmd="route jobs">待处理 Agent 任务<b>${esc(worker?.pending ?? "未知")}</b></button>
        <button data-cmd="route access">本地自动巡检<b>${patrol}</b></button>`;
      })
      .catch(error => {
        if (!live()) return;
        section.innerHTML = esc(window.recallAutomation.failure(error)) + action("重试", "route home", "RotateCcw", "action");
        node.innerHTML = "状态暂不可用 " + action("查看任务", "route jobs", "ArrowRight", "action");
      })
      .finally(() => {
        if (live()) timer = setTimeout(pollService, 60000);
      });
  }
  document.addEventListener("visibilitychange", pollService);
  async function clientDetails(list) {
    const live = () => list.isConnected;
    const read = (endpoint) =>
      api("studio/" + endpoint, { op: "overview" }, "POST", live);
    const [plans, access] = await Promise.allSettled([
      read("agent"),
      read("caretaker"),
    ]);
    if (!live()) return;
    const settings = access.value?.automation;
    const types = {
      incremental: "增量提炼",
      projects: "项目进展",
      deep: "深度复查",
      weekly: "偏好与关系",
    };
    const modes = {
      local: "本地",
      progressive: "逐级分析",
      flash: "Flash",
      astra: "Astra",
    };
    for (const row of list.querySelectorAll("[data-credential]")) {
      const key = row.dataset.credential;
      const grant = access.value?.clients?.find((c) => c.id === key);
      const permission = !grant
        ? "咨询权限未知"
        : !grant.enabled
          ? "未授权咨询"
          : settings?.cloud === true
            ? "已授权咨询"
            : settings?.cloud === false
              ? "已授权咨询 · 空间未开启"
              : "已授权咨询 · 空间状态未知";
      const assigned = plans.value?.plans?.filter((p) => p.client === key);
      const details = !assigned
        ? ["计划状态未知"]
        : assigned.length
          ? assigned.map((p) =>
              [
                types[p.kind] || "后台任务",
                p.authorized === true
                  ? modes[p.mode] || "模式未知"
                  : "授权已失效",
                "每 " + p.minutes + " 分钟",
                "待处理 " + p.pending + " 条",
              ].join(" · "),
            )
          : ["未设置后台计划"];
      row.replaceChildren(
        ...[permission, ...details].map((text) => {
          const label = document.createElement("small");
          label.textContent = text;
          return label;
        }),
      );
    }
  }
  return {
    clientDetails,
    init,
    initial,
    navigate,
    select,
    mount,
    showMemory,
    update,
    reset,
    menu,
    escape,
    chrome,
    deskTabs,
    deskRoute,
    consoleRoutes,
    get current() {
      return current;
    },
    get memory() {
      return memory.includes(current);
    },
  };
})();
