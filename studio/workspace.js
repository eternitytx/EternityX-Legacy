"use strict";
// Only these names can appear in history. Tickets, filters and content stay out of URLs.
const workspace = (() => {
  // Destinations remain independent hash routes, even when they share a section.
  // Keep every deep link addressable, but give each exactly one sidebar parent.
  const entries = [
    ["home", "首页", "House"],
    ["list", "记忆", "List"],
    ["projects", "项目", "FolderOpen"],
    ["library", "资料库", "Files"],
    ["map", "记忆图谱"],
    ["atlas", "记忆目录", null, "graph", "life"],
    ["images", "图片检索"],
    ["chat", "问记忆"],
    ["reviews", "审核记录"],
    ["batches", "整理建议"],
    ["desk", "全部活动", null, "learning", "jobs", "stats", "events"],
    ["calls", "召回记录"],
    ["curator", "手动整理"],
    ["conflicts", "记忆治理", null, "share", "policy", "access"],
  ];
  const mainRoutes = ["home", "list", "projects", "library"];
  const parentOf = id => ["map", "atlas"].includes(id) ? "list" :
    id === "images" ? "library" : mainRoutes.includes(id) || id === "settings" ? id : "home";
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
    lastView = "list",
    privacyDetail = "",
    homeRequest = 0;
  const mobile = matchMedia("(max-width: 1020px)");
  const page = () => document.getElementById("page");
  function reset() {
    branches.leave(true);
    clearTimeout(timer);
    ++homeRequest;
    lastView = "list";
    current = pending = previousMemory = privacyDetail = "";
    document.title = "EternityX Studio · 恒忆";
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
    lastView = preferred === 0 ? "map" : "list";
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
    return mainRoutes.map(key => {
      const [id, name, icon] = entry(key);
      const route = id === "list" ? lastView : id;
      return `<button data-cmd="route ${route}" class="dest-${id}" ${parent === id ? 'aria-current="page"' : ""}>
        ${I(icon)}<span>${name}</span></button>`;
    }).join("");
  }
  function chrome() {
    if (!$("#shell")) return;
    paint();
    const [id, label] = entry(current);
    const parent = parentOf(id);
    const activity = ["reviews","calls","curator","conflicts"].includes(id);
    document.title = (window.recallSettings.category(current) || label) + " · EternityX Studio";
    $("header").innerHTML =
      `<button id="openMenu" class="icon" aria-label="打开导航" aria-controls="rail" data-cmd="menu">${I("Menu")}</button>
      <button class="crumb-project" data-cmd="spacesDialog" title="切换项目与管理成员">${I("Folder")}<span class="truncate">${esc(store.project)}</span></button>
      ${activity ? '<button type="button" class="ws-return" data-cmd="route desk">全部活动</button>' : ""}
      ${id === "images" ? '<button type="button" class="ws-return" data-cmd="route library">资料库</button>' : ""}
      <span class="ws-label"><span aria-hidden="true">/</span>${label}</span><div class="fill"></div>
      ${current === "home" ? "" : `<button class="ws-search" data-cmd="searchDialog" aria-label="检索记忆 ⌘K">${I("Search")}<span>搜索或提问</span><kbd>⌘ K</kbd></button>`}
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
    if (["list", "map", "atlas"].includes(key)) lastView = key;
    if (["graph", "life"].includes(key)) lastView = "atlas";
    if (current !== key) {
      privacyDetail = current === "privacy" && ["access", "share", "projects"].includes(key) ? key : "";
      current = key;
      if (location.hash !== "#" + key) history.pushState(null, "", "#" + key);
    }
    chrome();
  }
  function mount(key, title, body, wide = false) {
    branches.leave();
    // Search refreshes Studio state while its results dialog is still open.
    if (modal.open && !(key === current && $("#lookup"))) modal.close();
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
  // Match exact revisions only. Never attribute a later manual edit to a
  // previous learning event, or offer its undo action on the newer version.
  function recentChanges(items = []) {
    const states = { added: "新增", updated: "更新", merged: "合并", restored: "恢复", retired: "停用", undone: "撤销" };
    const events = new Map();
    for (const item of items) {
      if (/^[a-f0-9]{32}$/.test(item.id) && item.note && Object.hasOwn(states, item.status) &&
          Number.isSafeInteger(item.revision) && !events.has(item.note)) events.set(item.note, item);
    }
    const rows = [];
    for (const note of store.notes) {
      const event = events.get(note.id);
      const match = event && note.owner === store.user && note.scope === "private" && event.revision === note.revision;
      if (event && event.revision > note.revision) continue;
      if (event) events.delete(note.id);
      if (note.status === "active" || match) {
        rows.push({ note, event: match ? event : null, updated: note.updated });
      }
    }
    // Polling may see an applied revision before the next Studio refresh.
    for (const event of events.values()) {
      const updated = event.updated || event.occurred_at;
      if (Number.isFinite(Date.parse(updated))) rows.push({ event, updated });
    }
    return rows.sort((a, b) => b.updated.localeCompare(a.updated)).slice(0, 5).map(({ note, event, updated }) => {
      const item = note || event;
      const learning = event && "learning all " + event.id;
      const open = note?.status === "active" ? "openRecent " + note.id : learning;
      const names = window.recallDevices;
      const source = event ? ["学习记录 · " + states[event.status], names.computer(event),
        names.program(event) || event.client, names.agent(event)] : [note.client];
      const info = [kinds[item.kind], ...source, scopeName(item)].filter(Boolean).join(" · ");
      const inspect = event?.can_undo ? "查看与撤销" : event?.can_restore ? "查看与恢复" : "学习详情";
      return `<div class="ws-change">
        <button data-cmd="${esc(open)}">${ico(kindsIcon[item.kind] || "FileText", visualKey(item))}
          <span class="truncate">${esc(item.title || "未命名记忆")}<small title="${esc(info)}">${esc(info)}</small></span>
          <time>${fmt(updated)}</time>
        </button>
        ${event && (open !== learning || event.can_undo || event.can_restore) ? action(inspect, learning, "", "action") : ""}
      </div>`;
    }).join("") || empty("还没有生效的记忆", "写下第一条事实、偏好或决定。", action("新增记忆", "edit", "Plus", "action"));
  }
  async function projectPanel() {
    const root = $("#wsProjects"), snapshot=store;
    if (!root) return;
    const live=()=>root.isConnected && snapshot===store;
    try {
      const data=await discoverySnapshot();
      if (!live()) return;
      const {journeys,suggestions,proposals}=projectOptions(data);
      const total=projectTotal(journeys);
      $("#wsProjectCount").textContent=total.toLocaleString("zh-CN");
      const lead=suggestions[0] || proposals[0] || journeys[0];
      const listed=[...proposals,...journeys].filter(p=>p!==lead).slice(0,3);
      const hint=p=>p.children?"Astra 推断 · "+p.children.length+" 个子项目":p.automatic?"Astra 自动建档":p.pending?"候选项目":p.rows.some(r=>r.n.record)?"已建档":"自动关联";
      root.innerHTML=`<div class="split"><h2>项目演化</h2>${action("全部项目","route projects","ArrowRight","action")}</div>
        ${dailyProjectStatus(data.auto_status)}
        ${lead ? `<div class="ws-lead">
          <small>${lead.children || lead.automatic ? hint(lead) :lead.pending?"建议关联":suggestions.length?"建议建档":"最近更新"} · ${lead.rows.length} 条依据</small>
          <h3 class="truncate">${esc(journeyName(lead))}</h3>
          <p class="truncate">${esc(lead.rows.at(-1).n.title)}</p>
          ${lead.rows.length>1?`<p class="truncate">→ ${esc(lead.rows[0].n.title)}</p>`:""}
          ${data.auto_status ? '<button class="primary" data-follow="0">查看项目演化</button>' : `<button class="primary" data-build="0">${lead.pending?"预览关联建议":"生成演化"}</button>
          ${!lead.pending?'<button data-follow="0">查看时间线</button>':""}`}</div>
          ${listed.map((p,i)=>`<button class="ws-follow" data-${p.pending?"build":"follow"}="${i+1}">
            <span class="truncate">${esc(journeyName(p))}</span><small>${hint(p)} · ${p.rows.length} 条</small>${I("ChevronRight")}</button>`).join("")}`
        : data.auto_status ? `<p class="description">找到有共同目标的独立依据后，Astra 会自动建档。</p>`
        : `<p class="description">${!data.enabled?"开启项目发现后，可以按私人记忆中的项目线索生成建议。":data.pending?"正在分析 "+Number(data.pending)+" 条记忆。":"暂无可合并的依据。先添加一条带项目名称的记录。"}</p>
           ${data.enabled ? action("新建项目记录","newMilestone","Plus","action") : action("配置项目发现","route projects","ArrowRight","action")}`}`;
      const visible=[lead,...listed];
      root.onclick=e=>{
        const b=e.target.closest("button");
        if (!b || !live()) return;
        if (b.hasAttribute("data-build")) evolutionPreview(data,visible[b.dataset.build]);
        if (b.hasAttribute("data-follow")) {
          const p=visible[b.dataset.follow];
          dossierDialog({topic:p.name,branch:p.branch,journey:p.key});
        }
      };
    } catch {
      if (live()) {
        $("#wsProjectCount").textContent="—";
        root.innerHTML='<h2>项目演化</h2><p class="description">暂时无法读取项目依据。</p>'+action("打开项目页","route projects","FolderOpen","action");
      }
    }
  }
  function dashboard(keep = false) {
    const y = keep ? page().scrollTop : 0;
    const expanded = keep && $("#wsDetails")?.open;
    const notes = store.notes.filter((n) => n.status === "active");
    const drafts = store.notes.filter((n) => n.owner === store.user && n.scope === "private" && n.status === "draft");
    const newest = !store.decisions?.delegated && drafts.reduce((last, n) =>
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
      "首页",
      `<div class="ws-home">
      <div class="ws-welcome"><h1>记忆中控台</h1><div class="fill"></div>
        ${btn("RotateCcw", "刷新", "reloadData")}</div>
      <form id="wsLookup" role="search">
        ${I("Search")}<input type="search" placeholder="搜索记忆或输入问题" aria-label="搜索记忆或输入问题" autocomplete="off" maxlength="2000">
        <button type="submit" value="search" class="primary">搜索</button>
        <button type="submit" value="ask">${I("MessageSquareText")}问记忆</button>
      </form>
      <div id="wsMode">正在读取后台状态…</div>
      ${newest ? `<div class="ws-inbox pending">${I("Inbox")}
        <div><h2>${num(drafts.length)} 条草稿待审核</h2><p class="truncate">${esc(newest.title || "未命名草稿")}</p></div>
        ${action("开始审核", "route reviews", "ArrowRight", "action")}</div>` : ""}
      <div class="ws-pulse">
        <button data-cmd="toStatus active">${I("Layers")}生效记忆<b>${num(notes.length)}</b></button>
        <button data-cmd="route projects">${I("FolderOpen")}跟踪项目<b id="wsProjectCount">—</b></button>
        <button data-cmd="route clients">${I("Monitor")}采集连接<b id="wsCaptureCount">—</b></button>
        <button data-cmd="route jobs">${I("Clock3")}后台任务<b id="wsTasks">—</b></button>
      </div>
      <div class="ws-monitor">
      <section id="wsProjects" aria-label="项目演化"><h2>项目演化</h2><small>正在核对当前空间的项目依据…</small></section>
      <section class="ws-recent" aria-label="最近变化">
        <div class="split"><h2>最近变化</h2>${action("全部活动", "route desk", "ArrowRight", "action")}</div>
        <div id="wsChanges">${recentChanges()}</div>
      </section></div>
      <details id="wsDetails"><summary>整理进展与统计</summary>
      <div id="wsAutomation" aria-label="学习与整理进展">正在核对授权和学习记录…</div>
      <div class="ws-stats">
        ${stat("toStatus active", "生效记忆", notes.length, "Layers", num(shared) + " 条项目共享")}
        ${stat("toStatus draft", "私人草稿", drafts.length, "Inbox", "在记忆列表中查看")}
        ${stat("route library", "资料库", archiveTotal(), "Files", "按主题与子类浏览")}
        ${stat("route clients", "已授权凭证", store.clients.length, "Cable", "查看客户端权限")}
      </div>
      <div class="ws-grid"><section class="ws-kinds"><div class="split"><h2>记忆分布</h2>${action("查看图谱", "route map", "Waypoints", "action")}</div>
        <div class="ws-distribution"><div class="ws-ring"><svg aria-hidden="true" viewBox="0 0 120 120" stroke-width="14" fill="none"><circle cx="60" cy="60" r="49" stroke="var(--line)"/>${ring}</svg><strong>${num(notes.length)}</strong></div>
        <div>${counts.map(([kind, name, n], i) => `<button data-cmd="openCategory ${kind}" ${n ? "" : "disabled"}><i style="background:${colors[i]}"></i>${name}<b>${num(n)}</b></button>`).join("")}</div></div>
      </section><section class="ws-running"><div class="split"><h2>服务状态</h2>${action("后台整理", "route desk", "ArrowRight", "action")}</div><div id="wsService" role="status">正在读取…</div></section></div></details></div>`,
      true,
    );
    $("#wsDetails").open = !!expanded;
    $("#wsLookup").onsubmit = e => {
      e.preventDefault();
      const query = e.currentTarget.querySelector("input").value.trim();
      if (e.submitter?.value === "ask") openMemoryQuestion(query);
      else searchDialog(query);
    };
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
  function showOverview(data) {
    const bar = $("#wsMode"), section = $("#wsAutomation"), node = $("#wsService"), changes = $("#wsChanges");
    const { mode, worker, exceptions, suspended, resume_mode: resume } = data;
    const modes = { paused: "后台已暂停", managed: "智能托管", local: "仅本地", legacy: "沿用旧设置" };
    const count = data.connections.filter(c => c.effective).length;
    $("#wsCaptureCount").textContent=String(count);
    $("#wsTasks").textContent=worker?.running===false ? "已停止" : worker?.pending ? worker.pending+" 项" : worker?.running ? "空闲" : "—";
    const learning = mode === "paused" ? "自动学习已暂停" : !exceptions.capture ? "采集已关闭" :
      count ? count + " 个连接可采集" : "暂无可采集连接";
    const grants = data.providers.filter(p => p.authorized).length;
    const cloud = mode === "paused" || mode === "local" ? "后台不外发" :
      mode === "legacy" ? "云端按单项授权" : grants ? "托管已授权 " + grants + " 个模型" : "托管模型未授权";
    const canSuspend = /^[a-f0-9]{64}$/.test(data.settings_version) && (mode === "paused"
      ? suspended === true && ["legacy", "managed", "local"].includes(resume)
      : suspended === false);
    if (!bar.contains(document.activeElement) || bar.querySelector(":disabled")) {
      bar.innerHTML = `${action(modes[mode], "route settings", "SlidersHorizontal")}
        ${action(learning, exceptions.capture ? "route clients" : "route settings")}${action(cloud, "route privacy", "ShieldCheck")}
        ${!data.connections.length ? action("添加设备", "route clients", "Plus", "action") : ""}
        ${canSuspend ? `<button data-setting="suspend">${suspended ? "恢复后台" : "暂停后台"}</button>` : ""}`;
      const toggle = bar.querySelector("[data-setting]");
      if (toggle) toggle.onclick = async () => {
        const live = () => toggle.isConnected && current === "home";
        ++homeRequest;
        clearTimeout(timer);
        toggle.disabled = true;
        try {
          const result = await window.recallAutomation.changeSetting(data, toggle, live);
          if (!live() || !result) return;
          notice(result.message);
          if (result.data) showOverview(result.data);
          else overviewFailure(result.message);
        } catch {
          if (live()) overviewFailure("无法确认后台状态，请刷新核对。");
        } finally {
          toggle.disabled = false;
          if (bar.isConnected) timer = setTimeout(pollService, 60000);
        }
      };
    }
    if (!changes.contains(document.activeElement)) changes.innerHTML = recentChanges(data.learning.items);
    if (!section.contains(document.activeElement) && !section.querySelector("details[open],.au-catalog[aria-busy]")) {
      section.innerHTML = window.recallAutomation.home(data);
      arrangeOverview(section);
      const catalog = window.recallAutomation.bindCatalog(section,data);
      window.recallAutomation.bindCurator(section,catalog);
    }
    if (node.contains(document.activeElement)) return;
    const auto = exceptions.patrol;
    const patrol = mode === "paused" ? "全局暂停" : typeof auto !== "boolean" ? "未知" :
      !auto ? "已关闭" : worker?.running === false ? "待服务启动" : "已开启";
    node.innerHTML = `<button data-cmd="route jobs"><span><i class="${worker?.running === true ? "running" : ""}"></i>任务服务</span><b>${typeof worker?.running !== "boolean" ? "未知" : worker.running ? "运行中" : "已停止"}</b></button>
      <button data-cmd="route jobs">待处理 Agent 任务<b>${esc(worker?.pending ?? "未知")}</b></button>
      <button data-cmd="route access">本地自动巡检<b>${patrol}</b></button>`;
  }
  function overviewFailure(message) {
    $("#wsMode").innerHTML = esc(message) + action("重试", "route home", "RotateCcw", "action");
    $("#wsCaptureCount").textContent=$("#wsTasks").textContent="—";
    $("#wsService").innerHTML = "状态暂不可用 " + action("查看任务", "route jobs", "ArrowRight", "action");
    $("#wsAutomation").textContent = message;
    $("#wsChanges").innerHTML = recentChanges();
  }
  let timer;
  async function pollService() {
    clearTimeout(timer);
    if (current !== "home" || document.hidden) return;
    const node = $("#wsService"), automation = window.recallAutomation;
    if (!node || $("#wsMode [data-setting]:disabled")) return;
    projectPanel();
    if (!automation) return overviewFailure("后台整理组件未载入，请重新加载页面。");
    const request = ++homeRequest;
    const live = () => request === homeRequest && node.isConnected;
    try {
      const data = await automation.read(live);
      if (live()) showOverview(data);
    } catch (error) {
      if (live()) overviewFailure(automation.failure(error));
    } finally {
      if (live()) timer = setTimeout(pollService, 60000);
    }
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
