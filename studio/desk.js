"use strict";
// The desk is a view of the active Studio session. Nothing is persisted in browser storage.
window.recallDesk = function (initial = "home", target = {}) {
  if (!store || !token) return;
  const pages = {
    home: ["全部活动", "History"],
    chat: ["对话", "MessageSquareText"],
    atlas: ["记忆目录", "FolderOpen"],
    graph: ["关系明细", "Network"],
    conflicts: ["冲突核对", "GitBranch"],
    life: ["记忆演化", "Layers"],
    learning: ["最近学习", "BrainCircuit"],
    batches: ["整理建议", "Layers"],
    jobs: ["任务队列", "Clock3"],
    policy: ["策略实验", "SlidersHorizontal"],
    share: ["共享管理", "Share2"],
    stats: ["用量统计", "Activity"],
    access: ["授权管理", "ShieldCheck"],
    events: ["活动审计", "History"],
  };
  const layers = { L0: "核心保护", L1: "长期", L2: "项目", L3: "短期", L4: "情景" };
  const depths = { auto: "自动", fast: "极速", smart: "智能", deep: "深度", explore: "探索" };
  const words = {
    ready: "待启用",
    insufficient: "样本不足",
    previous: "曾生效",
    published: "已发布",
    superseded: "已被替代",
    activate: "启用策略",
    evaluate: "评估策略",
    rollback: "回退策略",
    grant: "授权共享",
    share: "发布副本",
    duplicate: "重复",
    same_evidence: "相同证据",
    same_topic: "同一专题",
    local_only: "仅本地",
    restricted: "限制处理",
    sensitive: "含敏感信息",
    unclassified_path: "未能安全归类的位置",
    agrees: "一致",
    stage_context: "不同阶段",
    depends_on: "依赖",
    based_on: "基于",
    cites: "引用",
    possible_replacement: "可能替代",
    queued: "排队中",
    checking: "检查中",
    thinking: "模型处理中",
    verifying: "核对中",
    cancelled: "已停止",
    stale: "已失效",
    watch: "新草稿检查",
    active: "生效",
    protected: "受保护",
    expired: "已过期",
    pending: "待处理",
    done: "已完成",
    finished: "已完成",
    open: "待处理",
    closed: "已关闭",
    inactive: "已停用",
    demoted: "已降权",
    suggested: "建议",
    inferred: "推断",
    confirmed: "已确认",
    related: "相关",
    reviewed_relation: "关系线索",
    semantic_cross: "跨项目关联",
    semantic_dependency: "项目依赖",
    semantic_project: "项目归属",
    semantic_fact: "事实关联",
    conflict: "冲突",
    contradicts: "矛盾",
    supports: "支持",
    supersedes: "取代",
    manual: "手动",
    explicit: "明确关联",
    scan: "扫描",
    resolve: "解决冲突",
    layer: "调整层级",
    undo: "撤销",
    accepted: "已采纳",
    automatic: "SOTA 自动关联",
    rejected: "未采纳",
    applied: "已应用",
    revoked: "已撤销",
    withdrawn: "已撤回",
    rolled_back: "已回退",
    shared: "已共享",
    success: "成功",
    failed: "未完成",
    read: "读取",
    write: "写入",
    local: "本地",
    flash: "Flash",
    astra: "Astra",
    progressive: "逐级分析",
    question: "问记忆",
    organize: "综合整理",
    audit: "深度复查",
    relations: "偏好与关系",
    progress: "项目进展",
    preferences: "提取偏好",
    unknown: "用途未知",
    "全局整理 · organize": "全局整理 · 语义整理",
    "全局整理 · audit": "全局整理 · 冲突复核",
    "全局整理 · relations": "全局整理 · 偏好与关系",
    "全局整理 · progress": "全局整理 · 项目进展",
  };
  const { user, project } = store,
    loginToken = token;
  let tab = Object.hasOwn(pages, initial) ? initial : "home",
    seq = 0,
    busy = false,
    model = {},
    learning = null,
    automationState,
    startPack = null,
    accessOpen = false,
    directory,
    preview,
    focusId,
    layerFilter = "",
    graphFilter = "",
    pageNo = 0,
    depth = "auto",
    draft = tab === "chat" && typeof target.query === "string" ? target.query : "",
    conversation = [],
    cloud = false,
    provider = "",
    auditFilter = "";
  const arr = (a) => (Array.isArray(a) ? a : []);
  const safe = (v) => (["string", "number"].includes(typeof v) ? esc(v) : "");
  const word = (v) => safe(Object.hasOwn(words, v) ? words[v] : v);
  const count = (n) => (Number.isFinite(n) ? n.toLocaleString("zh-CN") : "—");
  const date = (v) =>
    v && Number.isFinite(Date.parse(v)) ? new Date(v).toLocaleString("zh-CN", { hourCycle: "h23" }) : "";
  const title = (id) => noteFor(id)?.title || "记录暂不可见";
  const own = (n) => n?.owner === user && n.scope === "private" && n.status === "active";
  const btn = (cmd, label, icon = "", val = "", cls = "") =>
    `<button type="button" data-d="${cmd}" data-value="${esc(val)}" class="${cls}">${icon ? I(icon) : ""}${esc(label)}</button>`;
  const go = (k, label = pages[k][0]) => btn("page", label, pages[k][1], k);
  const select = (name, label, entries, value) =>
    `<label class="dk-select"><span>${esc(label)}</span><select name="${name}">${entries.map(([k, l]) => `<option value="${esc(k)}" ${String(value) === String(k) ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>${I("ChevronRight")}</label>`;
  const none = (t) => `<p class="dk-empty">${esc(t)}</p>`;
  const note = (id, rev, opened = false) => {
    const n = noteFor(id);
    if (!n || (rev && n.revision !== rev)) return none("来源已变化，请刷新后重新核对。");
    return `<details class="dk-note"${opened ? " open" : ""}><summary>${esc(n.title)} · v${esc(n.revision)}</summary><p class="dk-text">${esc(n.body)}</p><small>${esc(n.client)} · ${date(n.updated)}</small>${n.record ? `<p>${esc(n.record.topic)} / ${esc(n.record.branch || "空分支")} · ${esc(recordLabel(n.record))}</p><p>证据　${esc(n.record.evidence || "未提供")}</p>` : ""}</details>`;
  };
  workspace.mount(workspace.deskRoute(tab),
    pages[tab][0],
    `<div id="desk"><div class="dk-body">
      <div class="dk-head"><nav aria-label="本页导航"></nav>${btn("refresh", "刷新", "RotateCcw")}</div>
      <div class="dk-content"><div role="status" id="dkStatus"></div><div id="dkPanel" tabindex="-1"></div></div></div></div>`, true,
  );
  const root = $("#desk"),
    find = (s) => root.querySelector(s),
    panel = find("#dkPanel"),
    status = find("#dkStatus"),
    scroll = find(".dk-content");
  root.setAttribute("role", "region");
  const live = (n = seq) =>
    n === seq &&
    root.isConnected &&
    loginToken === token &&
    project === store?.project &&
    user === store?.user;
  const call = (op, fields = {}, n = seq) =>
    api("studio/caretaker", { op, ...fields }, "POST", () => live(n));
  const agent = (op, n) => api("studio/agent", { op }, "POST", () => live(n));
  function message(text, error = false) {
    status.classList.toggle("dk-error", error);
    status.textContent = text;
    if (text) scroll.scrollTop = 0;
  }
  function health() {
    const states = {
      ok: "上次调用成功",
      error: "上次调用失败",
      invalid: "上次结果无效",
      running: "调用中",
      interrupted: "上次调用中断",
    };
    const hints = {
      timeout: "等待模型响应超时，无法确认请求是否完成或计费。",
      auth: "请核对服务授权。",
      rate: "服务限流，请稍后再试。",
      mismatch: "返回版本未经核验。",
    };
    return `<section class="dk-diagnostics">
      <h3>${I("Activity")}最近模型调用</h3>
      <section class="dk-health"><div class="dk-row">
        <small>仅显示历史记录，不代表当前可用。刷新不会调用模型。</small>${go("stats", "查看用量")}</div>
      <div class="dk-columns">${["flash", "astra"]
        .map((k) => {
          const h = model.health?.[k],
            configured =
              h?.configured ??
              (model.providers?.[k] ? true : model.providers?.[k] === null ? false : null);
          const last = date(h?.last);
          const missing = model.usage?.[k]?.missing;
          const state = Object.hasOwn(states, h?.status) ? states[h.status] : "";
          const hint = Object.hasOwn(hints, h?.diagnostic) ? hints[h.diagnostic] : "";
          return `<div><div class="dk-row"><strong>${word(k)}</strong><small>${configured === null ? "配置未知" : configured ? "已配置" : "未配置"}</small></div>
          <p>${state || "暂无调用状态"}${last ? " · " + last : ""}</p>
          ${h?.model ? `<small>实际使用的版本 · ${safe(h.model)}</small>` : ""}
          ${missing > 0 ? `<small>近 7 天有 ${count(missing)} 次用量待确认</small>` : ""}
          ${hint ? `<p class="dk-caution">${hint}</p>` : ""}</div>`;
        })
        .join("")}</div>
      </section></section>`;
  }
  function overview() {
    const { worker, automation } = model;
    const tasks = arr(model.goals).filter(
      (g) => !["done", "finished", "closed", "completed"].includes(g.state),
    );
    const drafts = store.notes.filter(n => n.owner === user && n.scope === "private" && n.status === "draft").length;
    const empty = !store.notes.length;
    const service =
      worker?.running === true
        ? "任务服务运行中"
        : worker?.running === false
          ? "任务服务未运行"
          : "任务服务状态未知";
    const patrol =
      automationState?.mode === "paused" ? "全局暂停" : automation?.enabled === false
        ? "已关闭"
        : automation?.enabled !== true
          ? "状态未知"
          : worker?.running === false
            ? "待服务启动"
            : "已开启";
    const delegated = store.decisions?.delegated === true;
    const draftLabel = delegated ? "Astra 决定与草稿" : "私人草稿与审核记录";
    const draftState = drafts ? count(drafts) + (delegated ? " 条私人草稿" : " 条待审核") : "查看依据或撤销";
    const decision = (route, icon, label, hint) =>
      `<button type="button" data-cmd="route ${route}">${I(icon)}<span>${label}<small>${hint}</small></span>${I("ChevronRight")}</button>`;
    return `${empty ? `<section class="dk-intro"><div><h3>从第一条记忆开始</h3>
        <p>写下一个决定和它的依据，或接入客户端开始学习。</p></div>
        <div class="dk-actions">${btn("clients", "接入客户端", "Cable")}${btn("create", "新增记忆", "Plus", "", "primary")}</div></section>` : ""}
      <div class="dk-columns dk-activity">
        <section><div class="dk-row"><h3>最近动态</h3>${go("events", "活动审计")}</div>
          ${events(arr(model.events).slice(0, 6))}
          ${action("查看召回记录", "route calls", "History")}
        </section>
        <section><div class="dk-row"><h3>审核与决定</h3>${action("手动整理", "route curator", "Layers")}</div>
          <div class="dk-decisions">
            ${decision("reviews", "Inbox", draftLabel, draftState)}
            ${decision("batches", "Layers", "整理建议", "自动关联与采纳记录")}
            ${decision("conflicts", "GitBranch", "冲突核对", "查看原文与演化记录")}
          </div>
          ${tasks.length ? `<div class="dk-row"><h3>待办目标</h3>${go("jobs", "全部任务")}</div>${goals(tasks.slice(0, 5))}` : ""}
        </section>
      </div>
      <details class="dk-runtime"><summary>${service}${worker?.pending ? " · " + count(worker.pending) + " 个任务未完成" : ""} · 运行详情</summary>
        <div class="dk-row"><small>${esc(project)} / ${esc(user)}${model.release ? " · " + safe(model.release) : ""}</small>
          <span>本地自动巡检 · <b>${patrol}</b></span></div>
        ${window.recallAutomation?.modeBar(automationState) || ""}
        ${health()}
      </details>`;
  }
  function goals(items) {
    return `<form data-form="goal" class="dk-inline"><input name="text" aria-label="新增待办目标" placeholder="添加待办目标" maxlength="240" required><button class="dk-add" aria-label="添加目标">${I("Plus")}</button></form>
      ${items.map((g) => `<div class="dk-entry dk-row"><span>${safe(g.text)}</span>${["done", "finished", "closed", "completed"].includes(g.state) ? "已完成" : btn("finish", "完成", "Check", g.id)}</div>`).join("") || none("暂无待办目标")}`;
  }
  function events(list) {
    return `<ol class="dk-flow">${
      list
        .map(
          (
            e,
          ) => `<li><small>${date(e.time || e.created || e.updated)}</small><strong>${word(e.kind || e.action || e.op || e.type)}</strong>
      <p>${safe(e.detail || e.reason || e.summary || e.text)}</p>${e.job_id ? btn("job", "查看任务", "ArrowUpRight", e.job_id) : ""}</li>`,
        )
        .join("") || none("暂无活动记录")
    }</ol>`;
  }
  function audit() {
    const all = arr(model.events);
    return `<div class="dk-row">${select("event", "活动类型", [["", "全部"], ...Array.from(new Set(all.map((e) => e.kind)), (k) => [k, words[k] || k])], auditFilter)}${btn("calls", "召回记录", "History")}</div>
    ${events(all.filter((e) => !auditFilter || e.kind === auditFilter))}`;
  }
  function jobs() {
    return `${window.recallAutomation?.modeBar(automationState) || ""}${automationState ? window.recallAutomation.queue(automationState) : ""}
    <div class="dk-row"><h3>本地巡检</h3>${btn("run", "执行一次", "ScanLine")}</div>
    <div class="dk-actions">${go("access", "巡检与主动咨询授权")}${btn("console", "自动记忆", "Clock3", "jobs")}${btn("curator", "整理与复核", "Layers")}</div>
    <div class="dk-columns"><section><h3>目标清单</h3>${goals(arr(model.goals))}</section>
    <section><h3>近期任务</h3>${
      model.jobs
        ? arr(model.jobs.items)
            .map(
              (j) =>
                `<div class="dk-entry">${btn("job", j.title || words[j.goal] || "任务详情", "ChevronRight", j.id)}<small>${date(j.created)} · ${word(j.mode)} · ${word(j.state)}</small></div>`,
            )
            .join("") || none("暂无整理任务")
        : none("暂时无法读取整理任务")
    }</section></div>`;
  }
  function automation() {
    const a = model.automation;
    if (!a) return none("当前服务未提供自动处理设置");
    const available = !!(model.providers?.flash && model.providers?.astra);
    return `<form data-form="automation" class="dk-form">
      <label><input type="checkbox" name="enabled" ${a.enabled ? "checked" : ""}> 开启本地自动巡检</label>
      <label><input type="checkbox" name="cloud" ${a.cloud ? "checked" : ""} ${available || a.cloud ? "" : "disabled"}> 允许本人私人空间使用云端咨询</label>
      <p>${automationState?.mode === "paused" ? "后台整理已暂停，开启巡检也不会自动执行。" : "巡检按当前后台整理模式执行。"}主动咨询单独授权，普通检索只查本地。</p>
      ${available ? destinations() : "<small>开启云端咨询需要同时绑定 Flash 和 Astra。</small>"}<button class="primary">保存自动处理设置</button></form>`;
  }
  function destinations() {
    const targets = Object.values(model.providers || {}).filter((p) => p?.host && p?.model);
    return targets.map((p) => `<small>${esc(p.model)} · ${esc(p.host)}</small>`).join("");
  }
  function startup(c) {
    if (c.access !== "read") return "";
    if (!startPack || startPack.client !== c.id)
      return btn("startList", "启动记忆", "BookOpen", c.id);
    const { items, unavailable, pending, chars, budget, limit } = startPack;
    const pinned = [...items, ...unavailable];
    const options = store.notes
      .filter((n) => own(n) && !pinned.some((p) => p.id === n.id))
      .map((n) => [n.id, n.title + " · v" + n.revision]);
    return `<section id="dkStartup" aria-label="启动记忆">
      <div class="dk-row"><h4>启动记忆 · ${pending ? "预览" : "已固定"} ${count(pinned.length)}/${count(limit)}</h4>
      <small>${count(chars)} / ${count(budget)} 字符</small>${btn("startClose", "收起", "ChevronUp")}</div>
      <p>仅供这把只读凭证使用。启动钩子会在第一条提问前把内容交给宿主，即使首句要求不召回。改稿、删除或设为仅本地会解除固定。</p>
      ${items.map((item) => {
        const proposed = pending === item.id;
        return `<details class="dk-note"${proposed ? " open" : ""}><summary>${proposed ? "待确认 · " : ""}${safe(item.title)} · v${safe(item.revision)}</summary>
          <p class="dk-text">${safe(item.content)}</p>
          <small>${safe(item.source)} · ${safe(item.kind)} · ${date(item.updated)} · ${safe(item.id)}</small>
          ${pending ? "" : btn("startRemove", "解除固定", "X", item.id)}</details>`;
      }).join("")}
      ${unavailable.map((item) => `<div class="dk-row"><small>该版本当前不可用，已停止下发</small>${pending ? "" : btn("startRemove", "解除固定", "X", item.id)}</div>`).join("")}
      ${pending ? `<div class="dk-actions">${btn("startPin", "确认固定此版本", "Check", pending, "primary")}${btn("startList", "取消", "", c.id)}</div>`
        : pinned.length < limit && options.length
          ? `<form class="dk-form" data-form="startup">${select("note", "本人已生效的私人记忆", [["", "选择一条记忆"], ...options], "")}<button>预览下发内容</button></form>`
          : none(pinned.length >= limit ? "已到条数上限，请先解除不再需要的记录。" : "当前没有其他可选择的私人记忆。")}
    </section>`;
  }
  async function changeStartup(op, client, item) {
    if (!live() || busy || tab !== "access") return;
    if (op !== "list" && (!item?.id || !item.revision)) return message("请先选择一条记忆。", true);
    const n = ++seq;
    const fields = { op, client };
    if (item) Object.assign(fields, { note: item.id, revision: item.revision });
    busy = root.inert = true;
    message("正在核对凭证和记忆版本…");
    try {
      const res = await api("studio/startup", fields, "POST", () => live(n));
      if (!live(n)) return;
      if (res?.client !== client || !Array.isArray(res.items) || !Array.isArray(res.unavailable))
        throw new Error();
      startPack = { ...res, pending: op === "preview" ? item.id : null };
      render();
      message(({ pin: "已固定此版本。", remove: "已解除固定。", preview: "核对内容后再确认固定。" })[op] || "");
      find("#dkStartup")?.scrollIntoView({ block: "nearest" });
    } catch (e) {
      if (live(n)) message(failure(e), true);
    } finally {
      busy = root.inert = false;
    }
  }
  function access() {
    const clients = arr(model.clients);
    const allowed = clients.filter(c=>c.enabled).length;
    return `<div class="dk-row"><h3>空间授权</h3>${btn("console", "仅本地记忆", "LockKeyhole", "private")}</div>
    ${automation()}<details class="settings-fold" id="dkClientAccess" ${accessOpen ? "open" : ""}>
    <summary>按凭证管理 · ${count(allowed)} / ${count(clients.length)} 已授权咨询</summary>
    <p>空间允许云端咨询后，只有获准的凭证可以使用。启动记忆单独授权。</p>
    <div class="dk-row"><h3>私人客户端</h3>${btn("clients", "设备与密钥", "Cable")}</div>
    ${
      window.recallDevices.sectioned(clients,
          (c) => `<div class="dk-entry"><strong>${window.recallDevices.title(c)}</strong>
       <small>${word(c.access)} · 编号尾号 ${esc(String(c.id).slice(-6))} · ${c.enabled ? "已授权咨询" : "未授权咨询"}</small>
       ${!model.automation?.cloud && !c.enabled ? "" : btn("grantClient", c.enabled ? "撤回咨询授权" : "授权主动咨询", "ShieldCheck", c.id)}${startup(c)}</div>`,
        ) || none("暂无已授权客户端")
    }</details>`;
  }
  function pager(items, render, empty) {
    const size = tab === "graph" ? 6 : 20;
    pageNo = Math.min(pageNo, Math.max(0, Math.ceil(items.length / size) - 1));
    return (
      (items
        .slice(pageNo * size, (pageNo + 1) * size)
        .map(render)
        .join("") || none(empty)) +
      (items.length > size
        ? `<div class="dk-row">${pageNo ? btn("prev", "上一页", "ChevronLeft") : ""}<small>${pageNo + 1} / ${Math.ceil(items.length / size)}</small>${(pageNo + 1) * size < items.length ? btn("next", "下一页", "ChevronRight") : ""}</div>`
        : "")
    );
  }
  function atlas() {
    const data = preview || model,
      nodes = arr(data.nodes);
    const tree = new Map(),
      seen = new Set();
    for (const n of nodes) {
      const parent = n.parent ?? "";
      if (!tree.has(parent)) tree.set(parent, []);
      tree.get(parent).push(n);
    }
    const branch = (n, level) => {
      if (seen.has(n.id) || level > 30) return "";
      seen.add(n.id);
      const children = tree.get(n.id) || [];
      const row = `<button data-d="directory" data-value="${esc(n.id)}" aria-pressed="${directory === n.id}">${I(n.locked ? "LockKeyhole" : "Folder")}<span>${esc(n.name)}</span><small>${count(n.count)}</small></button>`;
      return `<li>${row}${children.length ? `<ul>${children.map((c) => branch(c, level + 1)).join("")}</ul>` : ""}</li>`;
    };
    const current = nodes.find((n) => n.id === directory);
    if (!current) directory = "";
    const descendants = new Set();
    const include = (id) => {
      if (descendants.has(id)) return;
      descendants.add(id);
      for (const n of tree.get(id) || []) include(n.id);
    };
    if (directory) include(directory);
    const items = arr(data.items).filter((x) => !directory || descendants.has(x.node));
    return `<div class="dk-row"><h3>${preview ? (preview.undo ? "撤销预演" : "目录预演") : "当前目录"} · ${items.length} 条</h3><div class="dk-actions">${preview ? btn("discard", "取消预演") + (preview.undo ? btn("confirmUndo", "确认撤销", "Undo2", "", "primary") : btn("apply", "应用目录", "Check", "", "primary")) : btn("preview", "预演整理", "ScanLine") + (model.batch ? btn("undoAtlas", "撤销整理", "Undo2") : "")}</div></div>
      ${preview ? "<p>以下是预演结果，应用前不会改变目录。</p>" : ""}
      ${
        data.excluded
          ? `<details class="dk-note"><summary>另有 ${count(data.excluded)} 条未纳入目录</summary>
        <p>${Object.entries(data.excluded_by_reason || {})
          .filter(([, n]) => n > 0)
          .map(([k, n]) => word(k) + " " + count(n) + " 条")
          .join(" · ")}</p></details>`
          : ""
      }
      <div class="dk-browser"><div class="dk-tree"><button data-d="directory" data-value="" aria-pressed="${!directory}">${I("Layers")}全部记忆</button>
      <ul>${[...(tree.get("") || []), ...nodes].map((n) => branch(n, 0)).join("")}</ul></div><section>
      ${current && !preview ? `<form class="dk-inline" data-form="rename"><input name="name" aria-label="目录名称" required maxlength="80" value="${esc(current.name)}"><button>改名</button>${btn("lock", current.locked ? "解锁" : "锁定", "LockKeyhole")}</form>` : ""}
      ${pager(
        items,
        (x) =>
          x.redacted
            ? `<article class="dk-entry"><h4>${safe(x.summary)}</h4><small>仅按类别整理 · v${count(x.revision)}</small>
              ${own(noteFor(x.id)) && noteFor(x.id).revision === x.revision ? btn("original", "查看原文", "BookOpen", x.id) : ""}</article>`
            : `<article class="dk-entry"><h4>${esc(title(x.id))}</h4>${x.summary !== title(x.id) ? `<p>${safe(x.summary)}</p>` : ""}
        ${arr(x.atoms).length ? `<ul>${x.atoms.map((a) => `<li>${safe(a)}</li>`).join("")}</ul>` : ""}${note(x.id, x.revision)}</article>`,
        "暂无记录。可先预演整理，核对后再应用。",
      )}</section></div>`;
  }
  function effect(job) {
    return arr(model.reviewed).find(item => item.job === job && window.recallAutomation?.visibleEffect(item));
  }
  function graph() {
    const edges = arr(model.edges),
      items = arr(model.items);
    if (graphFilter && !edges.some(e => e.kind === graphFilter)) graphFilter = "";
    const linked = edges.filter((e) => !graphFilter || e.kind === graphFilter);
    const ids = [
      ...new Set([...linked.flatMap((e) => [e.source, e.target]), ...items.map((n) => n.id)]),
    ].filter((id) => noteFor(id));
    if (!ids.includes(focusId)) focusId = ids[0];
    const neighbors = linked.filter((e) => e.source === focusId || e.target === focusId);
    const other = (e) => (e.source === focusId ? e.target : e.source);
    const shown = neighbors.slice(pageNo * 6, pageNo * 6 + 6);
    return `<div class="dk-actions">${select(
      "focus",
      "中心记忆",
      ids.map((id) => [id, title(id)]),
      focusId,
    )}
      ${select("edge", "关系", [["", "全部"], ...Array.from(new Set(edges.map((e) => e.kind)), (k) => [k, words[k] || k])], graphFilter)}
      ${btn("scan", "扫描关系", "ScanLine")}</div>
      ${
        !focusId
          ? none("还没有可见的记忆。")
          : `<div class="dk-map">
        <div class="dk-center">${I("Network")}<strong>${esc(title(focusId))}</strong><small>${neighbors.length} 条直接关系</small></div>
        <div class="dk-leaves">${shown.map((e) => `<button data-d="focus" data-value="${esc(other(e))}"><small>${e.kind==="reviewed_relation" && e.status==="accepted" ? "已采纳的关系线索" : word(e.kind)} · ${word(e.status)}</small><strong>${esc(title(other(e)))}</strong></button>`).join("") || none("暂无此类关系")}</div>
      </div>${note(focusId)}`
      }
      <div class="dk-row"><h3>关系依据</h3>${go("conflicts")}</div><p>推断关系仅供核对，不能作为事实依据。</p>
      ${focusId ? btn("impact", "查看影响范围", "Network", focusId) : ""}<div id="dkImpact" role="status"></div>
      ${pager(
        neighbors,
        (
          e,
        ) => `<article class="dk-entry"><div class="dk-row"><strong>${word(e.kind)} · ${word(e.status)}</strong>${btn("focus", "以此为中心", "Focus", other(e))}</div>
        <p>${esc(title(e.source))} ${e.direction === "undirected" || e.kind === "reviewed_relation" ? "↔" : "→"} ${esc(title(e.target))}</p><p>${safe(e.evidence) || "暂未提供证据"}</p><small>${date(e.discovered)}</small>${e.kind === "reviewed_relation" ? window.recallAutomation?.effectLink(effect(e.job)) || "" : ""}${note(other(e))}</article>`,
        "暂无关系证据",
      )}`;
  }
  const scanBar = () =>
    `<div class="dk-row"><span>${count(arr(model.items).length)} 条记忆 · ${count(arr(model.conflicts).length)} 项冲突</span>${btn("scan", "扫描变化", "ScanLine")}</div>`;
  async function impact(id) {
    const n = ++seq;
    const target = find("#dkImpact");
    target.textContent = "正在检查影响范围…";
    try {
      const data = await call("evolution.impact", { id }, n);
      if (!live(n) || !target.isConnected) return;
      target.innerHTML =
        arr(data.impacts)
          .map(
            (x) => `<div class="dk-entry"><strong>${esc(title(x.id))}</strong>
        <small>经由 ${esc(title(x.via))} · ${safe(x.depth)} 层 · ${x.needs_review ? "含推断，待核对" : "明确关系"}</small>${btn("focus", "查看关系", "Focus", x.id)}</div>`,
          )
          .join("") || none("未发现依赖此记录的记忆。");
    } catch (e) {
      if (live(n)) target.textContent = failure(e);
    }
  }
  function conflictCurrent(c) {
    return (
      c &&
      [c.left, c.right].every((id) => {
        const n = noteFor(id);
        return own(n) && arr(model.items).some((x) => x.id === id && x.revision === n.revision);
      })
    );
  }
  function conflicts() {
    return (
      scanBar() +
      `<p>展开记录核对时间、阶段与原文。确认前不会替你选择结论。</p>` +
      pager(
        arr(model.conflicts),
        (c) =>
          `<section class="dk-box"><h3>${safe(c.reason) || "需要人工核对"}</h3><div class="dk-columns">${[
            c.left,
            c.right,
          ]
            .map((id) => {
              const n = noteFor(id);
              return `<section>${note(id, arr(model.items).find((x) => x.id === id)?.revision)}${conflictCurrent(c) ? `<p class="dk-text">${esc(n.body)}</p><small>${date(n.updated)} · ${esc(n.client)}</small>${btn("resolve", "采用「" + n.title + "」", "Check", JSON.stringify([c.id, id]))}` : ""}</section>`;
            })
            .join("")}</div></section>`,
        "目前没有待核对的冲突。",
      ) +
      go("life", "查看演化和撤销记录")
    );
  }
  function records(list, cmd) {
    return (
      arr(list)
        .map(
          (
            h,
          ) => `<div class="dk-entry"><div class="dk-row"><strong>${word(h.kind || h.action || h.op || h.type || h.status)}</strong>
      ${h.id && h.can_undo === true && !h.undone ? btn(cmd, cmd === "undoEvolution" ? "撤销" : "回退", "Undo2", h.id) : ""}</div>
      <small>${date(h.time || h.created || h.updated || h.at)} ${h.note ? esc(title(h.note)) : ""}</small>
      <p>${h.before ? esc(h.before.layer) + " → " + esc(h.after.layer) + " · " : ""}${h.peer ? "采用「" + esc(title(h.peer)) + "」" : ""}${safe(h.reason || h.detail || h.summary || h.text || h.after?.reason)} ${h.undone || h.reverted ? "已撤销" : ""}</p></div>`,
        )
        .join("") || none("尚无变更记录")
    );
  }
  function life() {
    const list = arr(model.items);
    const revised = list.filter(row=>{
      const n=noteFor(row.id);
      return own(n) && n.revision===row.revision && row.revision>1;
    }).sort((a,b)=>String(b.updated).localeCompare(String(a.updated)));
    const versions = revised.length ? `<details class="dk-box dk-revisions"><summary>原文修订 · ${count(revised.length)} 条</summary>
      <small>按同一条记忆的版本记录排列。修订时间不代表事实生效时间。</small>
      ${revised.map(n=>`<div class="dk-entry"><div class="dk-row"><strong>${esc(title(n.id))}</strong>
        ${action("比较版本","historyFor "+n.id,"History","action")}</div>
        <small>v${n.revision-1} → v${n.revision} · ${date(n.updated)} · ${word(n.state)}</small></div>`).join("")}</details>` : "";
    return (
      scanBar() +
      `<div class="dk-layers">${Object.entries(layers)
        .map(
          ([k, v]) =>
            `<button data-d="layerFilter" data-value="${k}" aria-pressed="${layerFilter === k}">${k} ${v}<strong>${list.filter((x) => x.layer === k).length}</strong></button>`,
        )
        .join("")}</div>
    ${versions}
    ${arr(model.history).length ? `<details class="dk-box"><summary>演化历史与撤销 · ${arr(model.history).length}</summary>${records(model.history, "undoEvolution")}</details>` : ""}
    ${pager(
      list.filter((x) => !layerFilter || x.layer === layerFilter),
      (n) => `<div class="dk-entry">
      <small>${n.protected ? "核心保护 · " : ""}${word(n.state)} ${safe(n.reason)}</small>
      ${note(n.id, n.revision)}
      ${arr(n.classifications).map(c => window.recallAutomation?.effectLink(c)).join("")}
      ${
        noteFor(n.id)?.revision === n.revision && n.layer !== "L0" && n.state !== "superseded"
          ? `<form data-form="layer" class="dk-inline" data-id="${esc(n.id)}">${select(
              "layer",
              "层级",
              Object.entries(layers)
                .filter(([k]) => !n.protected || !["L3", "L4"].includes(k))
                .map(([k, v]) => [k, k + " " + v]),
              n.layer,
            )}<button>调整层级</button></form>`
          : ""
      }</div>`,
      "此层级暂无记忆",
    )}`
    );
  }
  function policy() {
    const trials = arr(model.trials),
      q = model.quality || {};
    return `<div class="dk-row"><h3>手动检索策略</h3>${btn("evaluate", "运行评估", "Activity")}</div>
      <div class="dk-box"><small>语义权重</small><h3>${safe(model.policy?.semantic_weight) || "未提供"}</h3><p>1 为中性权重。手动启用的策略优先。自动召回的实际策略请在「设置 → 自动记忆 → 智能检索」查看。</p></div>
      <p>已观察 ${count(q.samples)} 次检索　平均命中 ${count(q.hits)} 条　平均耗时 ${count(q.ms)} ms</p>
      <h3>实验记录</h3>${
        trials
          .map(
            (
              t,
            ) => `<div class="dk-entry"><div class="dk-row"><strong>${word(t.state)} · 权重 ${safe(t.baseline)} → ${safe(t.semantic_weight)}</strong>
        ${t.state === "ready" ? btn("activate", "启用策略", "Check", t.id) : model.policy?.trial === t.id ? btn("rollback", "回退策略", "Undo2", t.id) : ""}</div>
        <small>${date(t.created)} · 训练 ${count(t.train)} 条 · 独立验证 ${count(t.holdout)} 条</small>
        <p>验证得分 ${count(t.before)} → ${count(t.after)}　退步 ${count(t.regressions)} 条</p></div>`,
          )
          .join("") || none("还没有实验，运行评估后查看结果。")
      }
      <h3>策略与共享历史</h3>${events(arr(model.history))}`;
  }
  function share() {
    const grants = arr(model.grants);
    const cards = arr(model.candidates).filter(
      (c) =>
        c.fingerprint &&
        own(noteFor(c.id)) &&
        noteFor(c.id).revision === c.revision &&
        !grants.some(
          (g) =>
            g.note === c.id && g.revision === c.revision && ["published", "pending"].includes(g.state),
        ),
    );
    return `<h3>待授权的经验副本</h3>
      <p>授权后，后台可以直接向「${esc(project)}」成员发布下面的副本并标明作者。私人原文不会随副本发布。</p>
      ${pager(
        cards,
        (c) => `<section class="dk-box"><h4>${esc(c.title)}</h4><p class="dk-text">${esc(c.body)}</p>
        <small>作者　${esc(user)} · 原文版本 v${safe(c.revision)}</small>${note(c.id, c.revision)}
        ${btn("grant", "授权此副本", "Share2", c.id)}</section>`,
        "暂无符合条件的通用经验副本",
      )}
      <h3>我的授权</h3>${
        grants
          .map(
            (g) => `<div class="dk-entry"><strong>${esc(title(g.note))} · v${safe(g.revision)}</strong>
        <small>${word(g.state)} · ${date(g.updated)}</small>
        <div class="dk-actions">${g.state === "pending" ? btn("publish", "立即发布", "Share2", g.id) : ""}${["pending", "published"].includes(g.state) ? btn("revoke", "撤销授权", "Undo2", g.id) : ""}</div></div>`,
          )
          .join("") || none("尚未授权")
      }
      <h3>空间共享经验</h3>${
        arr(model.shares)
          .map(
            (s) => `<div class="dk-entry"><strong>${safe(s.title)}</strong>
        <p class="dk-text">${safe(s.body)}</p><small>${safe(s.author)} · ${date(s.created)}</small>
        ${s.mine === true ? btn("withdraw", "撤回共享", "Undo2", s.id) : ""}</div>`,
          )
          .join("") || none("尚无共享经验")
      }`;
  }
  function stats() {
    const all = arr(model.rows);
    const rows = all.filter((r) => !provider || provider === r.provider);
    const sum = (key) => {
      const values = rows.map((r) => r[key]).filter(Number.isFinite);
      return values.length || !rows.length ? values.reduce((a, b) => a + b, 0) : null;
    };
    return `<div class="dk-row">${select("provider", "模型服务", [["", "全部"], ...Array.from(new Set(all.map((r) => r.provider)), (k) => [k, words[k] || k])], provider)}
      ${btn("console", "用量与预算", "SlidersHorizontal", "limits")}</div>
      <div class="dk-facts">${[
        ["调用次数", count(sum("calls"))],
        ["输入 / 输出 Token", count(sum("inputs")) + " / " + count(sum("outputs"))],
        ["用量待确认", count(sum("missing"))],
      ]
        .map(([k, v]) => `<div><small>${k}</small><strong>${v}</strong></div>`)
        .join("")}</div>
      ${automationState && !provider ? `<p>累计用量　${window.recallAutomation.spend(automationState.usage)}</p>` : ""}
      ${sum("missing") ? `<p class="dk-caution">有 ${count(sum("missing"))} 次调用未返回完整用量。Token 合计只包含已知数据，缺失部分不代表零消耗。费用请核对供应商账单。</p>` : ""}
      ${pager(
        rows,
        (
          r,
        ) => `<div class="dk-entry"><div class="dk-row"><strong>${safe(r.model) || word(r.provider)}</strong><small>${safe(r.day)}</small></div>
        <small>${safe(r.project)} · ${word(r.goal)} · 成功 ${count(r.ok)} / ${count(r.calls)} 次 · ${count(r.ms)} ms</small>
        <p>输入 ${count(r.inputs)} · 输出 ${count(r.outputs)} · 待确认 ${count(r.missing)} · ${r.missing ? "用量不全，暂不估价" : Number.isFinite(r.cost) ? "预估 $" + r.cost.toFixed(6) : "费用未提供"}</p></div>`,
        "尚无用量记录",
      )}`;
  }
  // LocalAnswer exposes routing as keeper steps. Consent alone never proves dispatch.
  function routeLabel(turn) {
    if (!turn.cloud) return "仅本地 · 未发云";
    const steps = arr(turn.steps).filter((t) => typeof t === "string");
    const calls = steps.filter((t) => /^(flash|astra) · [a-z_]+ · [0-9]+ ms$/i.test(t));
    const fallback = steps.some((t) => t.includes("保留本地结果")) ? " · 保留本地结果" : "";
    const timeout = calls.some((t) => t.includes(" · timeout · "));
    if (calls.some((t) => / · (ok|invalid|mismatch|auth|rate) · /.test(t)))
      return "已发云" + (timeout ? " · 部分请求超时" : "") + fallback;
    if (calls.length)
      return (timeout ? "云端请求超时 · 送达未确认" : "已尝试云端咨询 · 送达未确认") + fallback;
    if (steps.some((t) => typeof t === "string" && t.endsWith("本次仅在本地检索。")))
      return "仅本地 · 未发云";
    return "已授权咨询 · 是否发云未确认";
  }
  function sourceCard(s, i, review) {
    const n = noteFor(s.id);
    const current = n && n.revision === s.revision && n.status === "active";
    const excerpt = typeof s.excerpt === "string" ? s.excerpt : "";
    const full =
      current &&
      [n.body, n.record?.evidence].find((text) => typeof text === "string" && text.includes(excerpt));
    const partial = full && excerpt && full !== excerpt;
    const label = !excerpt ? "片段未提供" : partial || s.truncated === true ? "原文有省略" : "引用片段";
    return `<details class="dk-note"><summary>[${i + 1}] ${safe(s.title)} · v${safe(s.revision)} · ${review ? "待核对 · " : ""}${label}</summary>
      <small>${safe(s.client)} ${safe(s.topic)} ${safe(s.branch)} ${Object.hasOwn(stages, s.stage) ? esc(stages[s.stage]) : ""}</small>
      <p class="dk-text">${esc(excerpt)}</p>
      ${full && full !== excerpt ? `<details><summary>查看同版本${full === n.body ? "原文" : "证据"}</summary><p class="dk-text">${esc(full)}</p></details>` : ""}</details>`;
  }
  function chat() {
    const allowed = model.automation?.cloud === true && depth !== "fast";
    if (!allowed) cloud = false;
    return `<div class="dk-row"><h3>问记忆</h3>${btn("console", "选择原文提问", "ScanLine", "ask")}</div>
      <div class="dk-talk">${
        conversation
          .map(
            (turn) => `<div class="dk-prompt">${esc(turn.query)}</div>
        <article><small>${routeLabel(turn)} · ${depths[turn.depth]}</small>
        ${turn.needs_review ? "<strong>依据不足，以下内容待核对</strong>" : ""}
        <p class="dk-text">${safe(turn.answer)}</p>
        ${arr(turn.sources)
          .map((s, i) => sourceCard(s, i, turn.needs_review || s.needs_review))
          .join("")}
        ${
          arr(turn.steps).length
            ? `<details><summary>检索过程</summary>${arr(turn.steps)
                .map((t) => `<p class="dk-text">${safe(t)}</p>`)
                .join("")}</details>`
            : ""
        }</article>`,
          )
          .join("") || `<div class="dk-starters"><h3>想找回哪段记忆？</h3>
          <p>输入问题，从当前空间查找原文和证据。</p>
          <div>${["最近确认了哪些决定？","上次约定的交付范围是什么？","哪些项目还有待办？"].map(q=>btn("example",q,"",q)).join("")}</div></div>`
      }</div>
      <form class="dk-form" data-form="ask"><textarea aria-label="问题" name="query" minlength="2" maxlength="400" required rows="3" placeholder="例如，上次确认的交付范围是什么？">${esc(draft)}</textarea>
      <div class="dk-actions">${select("depth", "检索深度", Object.entries(depths), depth)}
      <label><input name="cloud" type="checkbox" ${cloud ? "checked" : ""} ${allowed ? "" : "disabled"}> 云端咨询</label>
      <button class="primary">${cloud ? "确认咨询" : "本地查询"}</button></div>
      <small>${depth === "fast" ? "极速只查本地。" : !allowed ? "本空间未开启云端咨询。" : cloud ? "服务端按授权范围选取材料，可能产生费用。" : "当前仅查本地。"} 每次单独提问，离开对话页后清空本页对话。</small></form>
      ${conversation.length ? btn("clearChat", "清空对话", "X") : ""}`;
  }
  const views = {
    home: overview,
    events: audit,
    atlas,
    graph,
    conflicts,
    life,
    jobs,
    policy,
    share,
    stats,
    chat,
    access,
  };
  function render() {
    const summary = target.job && ["graph", "life"].includes(tab)
      ? window.recallAutomation.effectPanel(effect(target.job)) : "";
    const shelf = !preview && window.recallAutomation?.shelf?.(tab);
    panel.innerHTML = summary + (shelf || "") + views[tab]();
    const clients = panel.querySelector("#dkClientAccess");
    if (clients) clients.ontoggle = () => {
      if (clients.isConnected) accessOpen = clients.open;
    };
    if (shelf) window.recallAutomation.bindCurator(panel);
    const review = panel.querySelector(".au-effect");
    if (review) review.recheck = () => { if (!busy && !modal.open) load(tab); };
    if (tab === "chat" && conversation.length) scroll.scrollTop = scroll.scrollHeight;
    if (tab === "chat" && target.query) {
      target = {};
      find('textarea[name="query"]').focus();
    }
  }
  function failure(e) {
    if (e.status === 409) return "记录已变化，操作未完成。请刷新后重新核对。";
    if ([404, 405].includes(e.status)) return "当前服务暂不支持此功能。";
    if (e.status === 403) return "当前身份无操作权限，请核对授权。";
    return e.status && e.status < 500 ? e.message : "未能确认结果，请刷新核对。";
  }
  function fail(e) {
    panel.innerHTML = btn("refresh", "重新读取", "RotateCcw");
    message(failure(e), true);
  }
  async function load(next = tab, notice = "", sync = false) {
    if (!live() || busy || !Object.hasOwn(pages, next)) return;
    if (tab === next && learning) return learning.reload();
    learning?.close();
    learning = null;
    const n = ++seq;
    if (next !== tab) {
      accessOpen = false;
      target = {};
      preview = null;
      pageNo = 0;
    }
    tab = next;
    startPack = null;
    workspace.select(workspace.deskRoute(tab));
    $("#page").setAttribute("aria-label", pages[tab][0]);
    $("#page").dataset.route = workspace.deskRoute(tab);
    root.setAttribute("aria-label", pages[tab][0]);
    const tabs = workspace.deskTabs(tab);
    const directoryView = tabs.includes("atlas");
    // Decisions and the full audit are opened from the activity overview.
    // Keep their deep links and show the selected destination on detail pages.
    const links = tabs.filter(k => k !== "atlas" && (k === tab || !["events", "batches"].includes(k)));
    find("nav").innerHTML = (directoryView ? memoryViews("atlas") : "") + links.map(k => go(k)).join("");
    for (const b of root.querySelectorAll('nav [data-d="page"]'))
      b.setAttribute("aria-pressed", String(b.dataset.value === tab));
    panel.replaceChildren();
    scroll.scrollTop = 0;
    panel.focus({ preventScroll: true });
    message("正在读取…");
    if (tab === "batches") {
      if (!window.recallAutomation) return fail({ status: 404 });
      learning = window.recallAutomation.batches({ panel, scroll, message, initialGroup: target.group, live: () => live(n) });
      return learning.reload();
    }
    if (tab === "learning") {
      if (!window.recallLearning) return fail({ status: 404 });
      learning = window.recallLearning({ panel, scroll, message, target, live: () => live(n) });
      target = {};
      return learning.reload();
    }
    const op =
      {
        atlas: "atlas.tree",
        graph: "evolution.overview",
        life: "evolution.overview",
        conflicts: "evolution.overview",
        share: "adaptation.overview",
        policy: "adaptation.overview",
        stats: "usage.report",
      }[tab] || "overview";
    try {
      const [data, recent, policy] = await Promise.all([
        call(op, {}, n),
        tab === "jobs" ? agent("list", n).catch(() => null) : null,
        ["home", "jobs", "stats", "access"].includes(tab)
          ? window.recallAutomation?.optional(() => live(n)) : null,
        sync ? refresh(false, false, () => live(n)) : null,
      ]);
      if (!live(n)) return;
      if (!data || !Object.keys(data).length) throw new Error();
      model = data;
      if (tab === "graph" && target.job && !focusId) {
        const selected = effect(target.job);
        if (selected?.effect === "relation") {
          focusId = selected.refs[0].id;
          graphFilter = "reviewed_relation";
        }
      }
      automationState = policy;
      if (tab === "jobs") model.jobs = recent;
      render();
      message(notice);
    } catch (e) {
      if (!live(n)) return;
      if (tab !== "chat") return fail(e);
      model = {};
      cloud = false;
      render();
      message("暂时无法读取授权状态，仍可用自动档在本地提问。", true);
    }
  }
  async function perform(op, fields, warning, success) {
    if (busy || !live() || (warning && !confirm(warning))) return;
    const n = ++seq;
    busy = true;
    root.inert = true;
    message("正在处理…");
    let saved = false;
    try {
      const result = await call(op, fields, n);
      if (!live(n)) return;
      if (!result || !Object.keys(result).length || result?.ok === false || result?.error)
        throw new Error();
      if (op === "atlas.preview" || fields.preview) {
        if (
          (!fields.preview && !result?.fingerprint) ||
          !Array.isArray(result.nodes) ||
          !Array.isArray(result.items)
        )
          throw new Error();
        preview = { ...result, undo: !!fields.preview };
        directory = "";
        pageNo = 0;
        render();
        message("预演完成，请核对目录和来源。");
        return;
      }
      saved = true;
      preview = null;
      if (
        [
          "atlas.apply",
          "atlas.undo",
          "evolution.resolve",
          "evolution.undo",
          "evolution.scan",
          "run",
          "adaptation.withdraw",
          "adaptation.share",
        ].includes(op)
      )
        await refresh(false, false, () => live(n));
      if (!live(n)) return;
      busy = false;
      await load(tab, success || "已更新。");
    } catch (e) {
      if (live(n)) {
        preview = null;
        fail(e);
        if (saved) message("操作已提交，但读取最新状态失败。请刷新核对。", true);
      }
    } finally {
      busy = false;
      root.inert = false;
      if (live()) panel.focus({ preventScroll: true });
    }
  }
  async function ask(data) {
    const query = data.query.trim();
    if (query.length < 2) return message("请输入至少两个字。", true);
    const online = depth !== "fast" && model.automation?.cloud === true && !!data.cloud;
    if (
      online &&
      !confirm("本次咨询可能向云端发送问题和服务端从已授权材料中选出的内容，可能产生费用。继续吗？")
    )
      return;
    const n = ++seq;
    const form = find('[data-form="ask"]');
    form.inert = true;
    message(online ? "正在咨询…" : "正在检索…");
    try {
      const fields = { query, ...(depth !== "auto" || online ? { depth } : {}) };
      const result = online
        ? await call("consult", fields, n)
        : await api("ask", fields, "POST", () => live(n));
      if (!live(n)) return;
      if (typeof result?.answer !== "string") throw new Error();
      conversation.push({ ...result, query, depth, cloud: online });
      draft = "";
      cloud = false;
      message("");
      render();
      find("textarea").focus({ preventScroll: true });
    } catch (e) {
      if (live(n))
        message(
          online && ([408, 504].includes(e.status) || e.name === "TimeoutError")
            ? "咨询等待超时，无法确认是否已发云或计费。请先查看最近模型调用和用量，系统不会自动重试。"
            : failure(e),
          true,
        );
    } finally {
      form.inert = false;
    }
  }
  root.addEventListener("click", (e) => {
    const retry = e.target.closest("[data-replay]");
    if (retry && live() && !busy && tab === "jobs" && automationState)
      return window.recallAutomation.replay(automationState, retry.dataset.replay, panel,
        (info, failed) => failed ? message(info, true) : load(tab, info));
    const b = e.target.closest("[data-d]");
    if (!b || !live() || busy) return;
    const { d, value: v } = b.dataset;
    switch (d) {
      case "page":
        return load(v);
      case "refresh":
        preview = null;
        return load(tab, "", true);
      case "console":
        return window.agentConsole("", v);
      case "curator":
        return window.openCurator();
      case "job":
        return window.openCurator(v);
      case "create":
        return edit();
      case "clients":
        return commands.clients();
      case "calls":
        return commands.viewAs("2");
      case "prev":
      case "next":
        pageNo += d === "prev" ? -1 : 1;
        break;
      case "original": {
        const item = arr((preview || model).items).find((x) => x.id === v && x.redacted);
        const n = noteFor(v);
        if (!item || !own(n) || item.revision !== n.revision)
          return message("来源已变化，请刷新后重新核对。", true);
        const details = b.nextElementSibling;
        if (details) details.remove();
        else b.insertAdjacentHTML("afterend", note(v, item.revision, true));
        b.textContent = details ? "查看原文" : "收起原文";
        return;
      }
      case "directory":
        directory = v;
        pageNo = 0;
        break;
      case "focus":
        focusId = v;
        pageNo = 0;
        break;
      case "layerFilter":
        layerFilter = layerFilter === v ? "" : v;
        pageNo = 0;
        break;
      case "example": {
        const field = find('textarea[name="query"]');
        if (tab !== "chat" || !field) return;
        if (field.value.trim() && !confirm("用示例问题替换当前输入？")) return;
        field.value = draft = v;
        field.focus();
        return;
      }
      case "clearChat":
        seq++;
        conversation = [];
        draft = "";
        cloud = false;
        break;
      case "discard":
        preview = null;
        directory = "";
        pageNo = 0;
        break;
      case "preview":
        return perform("atlas.preview", {});
      case "apply":
        if (preview?.fingerprint)
          return perform(
            "atlas.apply",
            { fingerprint: preview.fingerprint },
            "应用刚才核对的目录整理结果？原文会保留。",
            "已应用目录整理。",
          );
        return;
      case "undoAtlas":
        return perform("atlas.undo", { batch: model.batch, preview: true });
      case "confirmUndo":
        if (!preview?.undo) return;
        return perform("atlas.undo", { batch: model.batch }, "撤销本批目录整理？");
      case "lock": {
        const n = arr(model.nodes).find((x) => x.id === directory);
        if (n)
          return perform(
            "atlas.lock",
            { id: n.id, locked: !n.locked },
            n.locked ? "解锁后此目录可参与自动整理，继续吗？" : "",
          );
        return;
      }
      case "finish":
        return perform("goal.finish", { id: v }, "将这项目标标记为已完成？");
      case "run":
        return perform(
          "run",
          {},
          "现在整理目录、扫描记忆变化并运行策略评估？已授权的共享副本也可能发布。",
          "已提交本次处理。",
        );
      case "impact":
        return impact(v);
      case "scan":
        return perform("evolution.scan", {}, "扫描当前空间的记录并更新关系、层级和冲突？");
      case "resolve": {
        const [id, winner] = JSON.parse(v);
        if (!conflictCurrent(model.conflicts.find((c) => c.id === id)))
          return message("记录已变化，请刷新后核对。", true);
        return perform(
          "evolution.resolve",
          { id, winner },
          "确认采用「" + title(winner) + "」作为当前结论？请先核对双方原文和时间。",
        );
      }
      case "undoEvolution":
        return perform("evolution.undo", { id: v }, "撤销这次演化变更？");
      case "evaluate":
        return perform("adaptation.evaluate", {}, "运行独立评估？通过验证的策略仍需单独确认启用。");
      case "activate":
        return perform(
          "adaptation.evaluate",
          { id: v, confirm: true },
          "确认启用此策略？后续检索会使用新的语义权重。",
        );
      case "rollback":
        return perform("adaptation.rollback", { id: v }, "回退此策略变更？");
      case "revoke":
        return perform("adaptation.revoke", { id: v }, "撤销授权并撤回已发布的副本？");
      case "withdraw":
        return perform("adaptation.withdraw", { id: v }, "撤回这条已共享的经验？");
      case "grant": {
        const c = model.candidates.find((x) => x.id === v);
        if (!c?.fingerprint || noteFor(v)?.revision !== c.revision) return;
        return perform(
          "adaptation.grant",
          { id: v, revision: c.revision, fingerprint: c.fingerprint, confirm: true },
          "确认授权向「" + project + "」发布以下署名副本？后台可自动发布。\n\n" + c.title + "\n" + c.body,
        );
      }
      case "publish":
        return perform("adaptation.share", { id: v }, "立即发布此授权对应的副本？");
      case "startList":
        return changeStartup("list", v);
      case "startClose":
        startPack = null;
        render();
        return;
      case "startPin":
        if (v === startPack?.pending)
          return changeStartup("pin", startPack.client, startPack.items.find((item) => item.id === v));
        return;
      case "startRemove":
        if (startPack && !startPack.pending)
          return changeStartup("remove", startPack.client, [...startPack.items, ...startPack.unavailable].find((item) => item.id === v));
        return;
      case "grantClient": {
        const c = arr(model.clients).find((x) => x.id === v);
        if (c)
          return perform(
            "client.grant",
            { id: v, enabled: !c.enabled },
            (c.enabled ? "撤回" : "授予") +
              "「" +
              c.client +
              "」（尾号 " +
              v.slice(-6) +
              "）的主动云端咨询权限？普通 /ask 仍只查本地。",
          );
        return;
      }
      default:
        return;
    }
    render();
    scroll.scrollTop = 0;
    panel.focus({ preventScroll: true });
  });
  root.addEventListener("change", (e) => {
    if (!live() || busy) return;
    const f = e.target;
    switch (f.name) {
      case "focus":
        focusId = f.value;
        break;
      case "edge":
        graphFilter = f.value;
        break;
      case "provider":
        provider = f.value;
        break;
      case "event":
        auditFilter = f.value;
        break;
      case "depth":
        depth = f.value;
        break;
      case "cloud":
        if (tab !== "chat") return;
        cloud = f.checked;
        break;
      default:
        return;
    }
    pageNo = 0;
    render();
    find('[name="' + f.name + '"]')?.focus({ preventScroll: true });
  });
  root.addEventListener("input", (e) => {
    if (e.target.name === "query") draft = e.target.value;
  });
  root.addEventListener("submit", (e) => {
    e.preventDefault();
    if (busy || !live() || e.target.inert) return;
    const f = e.target,
      data = Object.fromEntries(new FormData(f));
    switch (f.dataset.form) {
      case "startup":
        if (startPack && !startPack.pending)
          return changeStartup("preview", startPack.client, noteFor(data.note));
        return;
      case "ask":
        return ask(data);
      case "goal":
        if (data.text.trim()) return perform("goal.add", { text: data.text.trim() });
        return;
      case "automation": {
        const a = { enabled: !!data.enabled, cloud: !!data.cloud };
        return perform(
          "automation",
          a,
          "本地自动巡检设置将" +
            (a.enabled ? "开启" : "关闭") +
            "，空间云端咨询将" +
            (a.cloud ? "开启" : "关闭") +
            "。" +
            (model.automation.cloud && !a.cloud
              ? "关闭咨询将清除客户端咨询授权，并取消相关待处理请求。"
              : "") +
            "不改变已有计划、手动预览或普通 /ask。确认保存？",
        );
      }
      case "rename":
        if (data.name.trim()) return perform("atlas.rename", { id: directory, name: data.name.trim() });
        return;
      case "layer": {
        const x = arr(model.items).find((n) => n.id === f.dataset.id);
        if (x && x.layer !== data.layer)
          return perform(
            "evolution.layer",
            { id: x.id, revision: x.revision, layer: data.layer },
            "将「" +
              title(x.id) +
              "」从 " +
              x.layer +
              " 调整为 " +
              data.layer +
              " " +
              layers[data.layer] +
              "？" +
              (data.layer === "L0" ? "进入核心保护后，只能通过可用的历史撤销操作恢复。" : "") +
              (x.protected ? "受保护的记忆不可降为短期或情景。" : ""),
          );
        return message("请选择不同的层级。");
      }
    }
  });
  load();
};
