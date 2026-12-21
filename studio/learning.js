"use strict";

// This view owns no credentials. The server chooses the user, project and
// available actions. Only the currently mounted request may update the page.
window.recallLearning = function ({ panel, scroll, message, live, target = {} }) {
  const root = document.createElement("section");
  root.id = "learning";
  root.setAttribute("aria-label", "自动记忆");
  panel.append(root);
  const { user, project } = store;
  const lanes = {
    all: "最近记录", pending: "待审核", history: "变更历史",
    ignored: "已忽略", queued: "任务队列", failed: "失败",
  };
  const statuses = {
    queued: "排队中", running: "处理中", failed: "处理失败", ignored: "已忽略",
    pending: "待审核", added: "已新增", updated: "已更新", merged: "已合并",
    retired: "已停用", undone: "已撤销", rejected: "已驳回", restored: "已恢复",
  };
  const actions = { add: "新增", update: "更新", merge: "合并", retire: "停用", ignore: "忽略" };
  const channels = { codex: "Codex", hermes: "Hermes", api: "API" };
  const controls = {
    approve: "采纳", reject: "驳回", retry: "重试", undo: "撤销", restore: "重做",
    restore_version: "恢复此版",
  };
  const today = { added: "今日新增", updated: "更新", merged: "合并", ignored: "忽略" };
  const isId = v => typeof v === "string" && /^[0-9a-f]{32}$/.test(v);
  const number = v => Number.isSafeInteger(v) && v >= 0;
  const count = v => number(v) ? v.toLocaleString("zh-CN") : "未知";
  const percent = v => Number.isFinite(v) && v >= 0 && v <= 1
    ? (v * 100).toLocaleString("zh-CN", { maximumFractionDigits: 2 }) + "%" : "未评估";
  const date = v => v && Number.isFinite(Date.parse(v)) ?
    new Date(v).toLocaleString("zh-CN", { hourCycle: "h23" }) : "时间未知";
  const channel = v => Object.hasOwn(channels, v) ? channels[v] : "未指定";
  const computer = c => window.recallDevices.computer(c) || "设备未标注";
  const program = c => window.recallDevices.program(c) || channel(c.channel);
  const agent = c => window.recallDevices.agent(c) || "Agent 未标注";
  const sourceLine = c => [computer(c), program(c), agent(c)].map(esc).join(" · ");
  const origin = v => v === "user" ? "用户陈述" : v === "assistant" ? "助手建议" : "来源未标注";
  const modelName = v => v === "rules" ? "本地规则" : v === "flash" ? "Flash" : "未标注";
  const actionName = v => Object.hasOwn(actions, v) ? actions[v] : "待处理";
  const status = item => item.status === "pending" && item.conflict ? "冲突待审" : statuses[item.status];
  const headline = item => item.title || item.body || item.reason || status(item);
  const find = selector => root.querySelector(selector);
  const button = (cmd, label, icon = "", cls = "", disabled = false) =>
    `<button type="button" data-learn="${cmd}" class="${cls}" ${disabled ? "disabled" : ""}>${icon ? I(icon) : ""}${esc(label)}</button>`;
  const selected = new Set();
  let data, automation, confirmation, generation = 0, saving = false, lane = "all", offset = 0, focus = 0, timer;
  if (Object.hasOwn(lanes, target.lane)) lane = target.lane;
  const current = id => id === generation && live() && root.isConnected && user === store?.user && project === store?.project;
  const request = (payload, id) => api("studio/learning", payload, "POST", () => current(id));
  const dialogOpen = () => !!find("dialog[open]");
  const managed = () => automation && automation.mode !== "legacy";
  const grants = () => data.clients.filter(c => c.enabled && c.eligible);
  const record = item => `<span class="lm-state" data-state="${item.status}">${status(item)}</span>`;

  function valid(d) {
    const list = items => Array.isArray(items) && items.every(i => isId(i?.id)) &&
      new Set(items.map(i => i.id)).size === items.length;
    return number(d?.version) && typeof d.enabled === "boolean" &&
      (!Object.hasOwn(d, "user") || d.user === user) && (!Object.hasOwn(d, "project") || d.project === project) &&
      ["balanced","review","explicit"].includes(d.policy) && ["rules", "flash"].includes(d.model) &&
      Number.isFinite(d.threshold) && d.threshold >= .9 && d.threshold <= 1 &&
      Array.isArray(d.providers) && d.usage && d.today && d.queue &&
      number(d.total) && number(d.offset) && number(d.limit) && d.limit > 0 && d.limit <= 50 &&
      list(d.clients) && d.clients.every(c => typeof c.enabled === "boolean" && typeof c.eligible === "boolean") &&
      list(d.items) && d.items.length <= d.limit &&
      d.items.every(i => typeof i.status === "string" && Object.hasOwn(statuses, i.status));
  }

  function failure(error) {
    if (error?.status === 403 || error?.status === 401) return "当前会话没有此项权限，请核对登录身份。";
    if ([404, 405].includes(error?.status)) return "当前服务未提供自动记忆管理，请检查服务版本。";
    if (error?.status === 409) return "记录或授权已变化，请重新核对。";
    return "无法读取当前状态，请刷新后重试。";
  }

  function displayError(text) {
    clearTimeout(timer);
    data = confirmation = null;
    selected.clear();
    root.innerHTML = button("reload", "重新读取", "RotateCcw");
    message(text, true);
  }

  async function reload(notice = "", warning = false, keep = false) {
    if (!current(generation) || saving || dialogOpen()) return;
    const id = ++generation;
    clearTimeout(timer);
    const prior = (target.lane !== "clients" && target.id) || (keep && data?.items[focus]?.id);
    const top = keep ? scroll.scrollTop : 0;
    const detailTop = keep ? find(".lm-detail")?.scrollTop : 0;
    selected.clear();
    root.inert = true;
    if (!keep) message("正在读取自动记忆…");
    try {
      const [result, policy] = await Promise.all([
        request({ op: "overview", lane, offset, limit: 20 }, id),
        window.recallAutomation?.optional(() => current(id)),
      ]);
      if (!current(id)) return;
      if (!valid(result)) throw Error();
      if (result.total && !result.items.length && offset >= result.total) {
        offset = Math.floor((result.total - 1) / result.limit) * result.limit;
        return reload(notice, warning);
      }
      data = result;
      automation = policy;
      offset = data.offset;
      focus = Math.max(0, data.items.findIndex(i => i.id === prior));
      render();
      if (target.lane !== "clients" && target.id && data.items[focus]?.id !== target.id)
        message("所选记录已变化，请核对最新列表。", true);
      else message(notice, warning);
      if (target.lane === "clients") clients(target.id);
      if (target.lane === "settings") return workspace.navigate("settings");
      target = {};
      if (!notice) scroll.scrollTop = top;
      if (detailTop && data.items[focus]?.id === prior) find(".lm-detail").scrollTop = detailTop;
      schedule();
    } catch (e) {
      if (current(id)) displayError(notice ? notice + " " + failure(e) : failure(e));
    } finally {
      if (current(id)) root.inert = false;
    }
  }
  function schedule() {
    if (data.queue.queued || data.queue.running) timer = setTimeout(poll, 10000);
    else if (data.enabled && grants().length) timer = setTimeout(poll, 30000);
  }
  function poll() {
    if (!current(generation) || !data || saving) return;
    if (document.hidden || modal.open || dialogOpen() || selected.size || root.contains(document.activeElement)
        || !document.getSelection()?.isCollapsed) schedule();
    else reload("", false, true);
  }

  async function apply(payload) {
    if (!data || !current(generation) || saving || payload.version !== data.version) return;
    const id = ++generation;
    clearTimeout(timer);
    saving = root.inert = true;
    const expected = payload.ids?.length || 1;
    let changed;
    message("正在提交…");
    try {
      const result = await request(payload, id);
      if (!current(id)) return;
      if (result?.ok !== true || !number(result.changed)) throw Error();
      changed = result.changed;
      if (payload.ids && payload.op !== "retry") await refresh(false, false, () => current(id));
    } catch (e) {
      if (!current(id)) return;
      saving = root.inert = false;
      if (e.status === 409) return reload(payload.op === "undo" && expected > 1
        ? "记录或授权已变化，整批均未撤销。请核对最新状态后重新选择。"
        : "记录或授权已变化，已取消本次操作。请核对最新状态。", true);
      if (e.status === 401 || e.status === 403) return displayError(failure(e));
      if (changed !== undefined) return reload("操作已提交，但记忆列表未能同步。请刷新后核对。", true);
      if (e.status === 422 || e.status === 400) return reload("未能提交，请核对设备、策略或所选记录。", true);
      return reload("未能确认操作结果，已重新读取。请核对后再决定是否重试。", true);
    }
    if (!current(id)) return;
    saving = root.inert = false;
    const done = payload.ids
      ? `${controls[payload.op]}完成，已处理 ${changed} / ${expected} 条。`
      : changed ? "设置已更新。" : "设置未变化。";
    await reload(done, changed < expected);
  }

  function render() {
    const { queue, usage } = data;
    const wait = queue.oldest_seconds > 0 ? `，最早已等待 ${count(queue.oldest_seconds)} 秒` : "";
    const heading = window.recallAutomation?.modeBar(automation) || action("自动记忆设置","route settings","SlidersHorizontal","action");
    root.innerHTML = `
      <div class="lm-record-head lm-heading"><h2>今日自动记忆</h2>
        <span>排队 ${count(queue.queued)} 条，处理中 ${count(queue.running)} 条，失败 ${count(queue.failed)} 条${wait}</span>
      </div>
      <div class="lm-totals" aria-label="今日自动记忆统计">
        ${Object.entries(today).map(([key, name]) =>
          `<div><small>${name}</small><strong>${count(data.today[key])}</strong></div>`).join("")}
        ${managed() ? `<button type="button" data-cmd="route stats"><small>模型累计用量 ${I("ChevronRight")}</small>
          <strong>${automation.usage.unknown ? "已知 " : ""}${count(automation.usage.known_tokens)} <span>Token</span></strong>
          ${automation.usage.unknown ? `<small>${count(automation.usage.unknown)} 次用量未知</small>` : ""}</button>` :
          `<button type="button" data-cmd="route settings"><small>单条提炼累计用量 ${I("ChevronRight")}</small>
          <strong>${usage.unknown ? "已知 " : ""}${count(usage.total_tokens)} <span>Token</span></strong>
          ${usage.unknown > 0 ? `<small>${count(usage.unknown)} 次未返回用量</small>` : ""}</button>`}
      </div>
      ${heading}
      <div class="lm-queue">
      <div class="lm-filters" role="group" aria-label="自动记忆筛选">
        ${Object.entries(lanes).map(([key, name]) =>
          `<button type="button" data-lane="${key}" aria-pressed="${lane === key}">${name}${key === "failed" && queue.failed ? " " + count(queue.failed) : ""}</button>`).join("")}
      </div>
        <small>${lanes[lane]}共 ${count(data.total)} 条</small>
      </div>
      ${data.items.length ? records() : empty()}
      <dialog aria-labelledby="lm-title"></dialog>`;
    if (data.items.length) detail();
  }

  function empty() {
    const hints = {
      all: "还没有自动提炼记录", pending: "没有待审核的记忆", history: "还没有变更",
      ignored: "没有忽略记录", queued: "后台队列已清空", failed: "没有失败的任务",
    };
    const setup = lane === "all" && (!data.enabled || !grants().length || !automation?.connections.some(c => c.effective));
    return `<div class="lm-empty"><h3>${hints[lane]}</h3>
      ${lane === "all" && automation ? action("核对设备上报与跳过原因", "captureStatus", "Monitor", "action") : ""}
      ${setup ? `<p>请核对采集授权、客户端配对和当前整理模式。</p>
        ${action("设备与密钥", "route clients", "Cable", "primary")}` : ""}
    </div>`;
  }

  function records() {
    const history = lane === "history";
    const pickable = i => history ? allowed("undo", i) : i.status === "pending";
    const pending = data.items.some(pickable);
    return `<div class="lm-columns">
      <div class="lm-feed">
        ${pending ? `<div class="lm-batch">
          <label><input type="checkbox" id="lm-all">${history ? "本页可撤销" : "本页待审"}</label>
          <span id="lm-count" aria-live="polite"></span>
          ${history ? button("undo", "批量撤销写入", "Undo2", "", true) :
            button("approve", "批量采纳", "", "", true) + button("reject", "批量驳回", "", "", true)}
        </div>` : ""}
        <div class="lm-list">${data.items.map((i, index) => `<div class="lm-item">
          ${pickable(i) ? `<input type="checkbox" data-pick="${index}" aria-label="选择${esc(headline(i))}">` : ""}
          <button type="button" data-index="${index}" aria-pressed="${index === focus}">
            <span><strong>${esc(headline(i))}</strong>${record(i)}</span>
            <small>${sourceLine(i)} · ${date(i.occurred_at || i.created)}</small>
          </button>
        </div>`).join("")}</div>
        ${data.total > data.limit ? `<div class="lm-pages">
          ${button("prev", "上一页", "ChevronLeft", "", offset === 0)}
          <span>${Math.floor(offset/data.limit) + 1} / ${Math.ceil(data.total/data.limit)}</span>
          ${button("next", "下一页", "ChevronRight", "", offset + data.limit >= data.total)}
        </div>` : ""}
      </div>
      <section class="lm-detail" aria-label="提炼详情"></section>
    </div>`;
  }

  function compare(i) {
    const previous = i.previous ? `<div class="lm-copy"><small>原记忆${i.previous_revision ? " · v" + count(i.previous_revision) : ""}</small>
      <p>${esc(i.previous)}</p></div>` : "";
    const label = i.status === "pending"
      ? i.action === "ignore" ? "待核对内容" : "建议" + actionName(i.action)
      : i.status === "undone" ? "已撤销内容" : "提炼内容";
    const version = i.revision && !["undone", "pending"].includes(i.status) ? " · v" + count(i.revision) : "";
    const change = i.body ? `<div class="lm-copy"><small>${label}${version}</small>
      <p>${esc(i.body)}</p></div>` : "";
    return previous && change ? `<div class="lm-pair">${previous}${change}</div>` : previous + change;
  }
  function versions(i) {
    return `<div class="lm-versions">
      <div><small>当前${i.current_status === "archived" ? "已停用" : "生效"} · v${count(i.current_revision)}</small>
        <p>${esc(i.current)}</p></div>
      <div><small>目标版本 · v${count(i.applied_revision)}</small><p>${esc(i.body)}</p></div>
    </div>`;
  }
  function allowed(op, i) {
    if (op === "restore_version") return i.can_restore_version === true &&
      ["added", "updated", "merged", "restored", "undone"].includes(i.status) &&
      ["active", "archived"].includes(i.current_status) &&
      number(i.current_revision) && number(i.applied_revision) &&
      i.current_revision > i.applied_revision && i.applied_revision > 0 &&
      typeof i.current === "string" && !!i.current && typeof i.body === "string" && !!i.body;
    if (op === "approve") return i.status === "pending" && i.can_approve === true &&
      (i.action === "add" || (["update", "merge", "retire"].includes(i.action) && !!i.previous));
    if (op === "reject") return i.status === "pending";
    if (op === "retry") return i.status === "failed" && i.can_retry === true;
    return (op === "undo" || op === "restore") && i["can_" + op] === true;
  }
  function detail() {
    const i = data.items[focus];
    const opts = Object.entries(controls).filter(([op]) => allowed(op, i));
    const n = isId(i.note) && noteFor(i.note);
    const own = n && n.owner === user && n.scope === "private";
    const facts = [
      ["来源设备", computer(i)], ["客户端程序", program(i)],
      ["Agent 名称", agent(i)], ["绑定设备", i.device || "未标注"],
      ["来源凭证", (i.client || "未提供") + (isId(i.client_id) ? " · 尾号 " + i.client_id.slice(-6) : "")],
      ["所属空间", project + " / " + user],
      ["项目档案", own && n.record?.topic ? n.record.topic : "未标注"],
      ["发生时间", date(i.occurred_at)],
      ["接收时间", date(i.created)],
      ["最近处理", date(i.updated)],
      ["记忆类型", Object.hasOwn(kinds, i.kind) ? kinds[i.kind] : "未分类"],
      ["提炼方式", modelName(i.model)],
      ["置信度", ["queued", "running", "failed"].includes(i.status) ? "未评估" : percent(i.confidence)],
    ];
    if (i.retrieval) {
      const note = {new:"本轮新增", returned:"已返回修订前的版本", not_returned:"未返回修订前的版本"};
      facts.push(["同轮召回", "返回 " + count(i.retrieval.returned) + " 条 · " +
        (Object.hasOwn(note, i.retrieval.target) ? note[i.retrieval.target] : "关联结果未知")]);
    }
    if (i.revision && i.status === "undone") facts.push(["撤销后版本", "v" + count(i.revision)]);
    if (i.attempts) facts.push(["处理次数", count(i.attempts)]);
    const disabled = i.status === "pending" ? "当前无法采纳。请核对原记录或驳回此条。"
      : i.status === "failed" ? "当前不可重试。"
      : ["queued", "running"].includes(i.status) ? "正在等待后台处理。" : "当前没有可撤销或恢复的操作。";
    const panel = find(".lm-detail");
    panel.scrollTop = 0;
    panel.innerHTML = `
      <div class="lm-record-head">
        <span>${record(i)} · ${origin(i.origin)}</span>
        ${opts.length ? `<div class="lm-tools">${opts.map(([op,label]) =>
          button("one-" + op, label, op === "undo" ? "Undo2" : "", ["approve", "retry"].includes(op) ? "primary" : "lm-secondary")).join("")}</div>` : ""}
      </div>
      <div class="lm-record-head"><h3>${esc(headline(i))}</h3>
        ${own ? action("版本历史", "historyFor " + i.note, "History") : ""}</div>
      ${i.conflict ? '<p class="lm-warn">与原记忆存在冲突，请核对差异。</p>' : ""}
      ${allowed("restore_version", i) ? versions(i) : compare(i)}
      ${i.failure ? `<div class="lm-warn"><strong>失败原因</strong><p>${esc(i.failure)}</p></div>` : ""}
      ${i.reason ? `<div><small>判断依据</small><p>${esc(i.reason)}</p></div>` : ""}
      ${i.evidence ? `<div><small>来源片段</small><blockquote>${esc(i.evidence)}</blockquote></div>` : ""}
      ${automation && isId(i.client_id) ? action("核对该来源的上报", "captureStatus " + i.client_id, "Monitor", "action") : ""}
      <dl>${facts.map(([k,v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
      ${opts.length === 0 || (i.status === "pending" && !allowed("approve", i)) ? `<small>${disabled}</small>` : ""}`;
  }
  function batch() {
    const checkboxes = root.querySelectorAll("[data-pick]");
    const n = selected.size;
    for (const box of checkboxes) box.checked = selected.has(data.items[Number(box.dataset.pick)].id);
    find("#lm-all").checked = n === checkboxes.length;
    find("#lm-all").indeterminate = n > 0 && n < checkboxes.length;
    if (lane === "history") {
      find("#lm-count").textContent = n ? `已选 ${n} 条` : "";
      find('[data-learn="undo"]').disabled = !n;
      return;
    }
    const blocked = data.items.some(i => selected.has(i.id) && !allowed("approve", i));
    find("#lm-count").textContent = !n ? "" : `已选 ${n} 条${blocked ? "，含不可采纳项" : ""}`;
    find('[data-learn="approve"]').disabled = !n || blocked;
    find('[data-learn="reject"]').disabled = !n;
  }

  function popup(title, content, footer, submit = "") {
    const dialog = find("dialog");
    confirmation = null;
    dialog.innerHTML = `<form data-popup="${submit}">
      <div class="lm-dialog-head">
        <h2 id="lm-title">${esc(title)}</h2>
        <button type="button" data-learn="close" aria-label="关闭" autofocus>${I("X")}</button>
      </div>
      <div class="lm-dialog-body">${content}<p class="lm-error" role="alert"></p></div>
      <div class="lm-tools lm-dialog-buttons">${footer}</div>
    </form>`;
    if (!dialog.open) dialog.showModal();
    else find('[data-learn="close"]').focus();
  }
  function confirmChange(title, info, payload, label) {
    popup(title, `<p class="lm-scope">${esc(project)} / ${esc(user)}</p>${info}`,
      button("close", "取消") + button("confirm", label, "", "primary"));
    confirmation = { ...payload, version: data.version };
  }
  function review(op, items) {
    if (!items.length || items.length > 30 || !items.every(i => allowed(op, i))) return;
    const size = items.length;
    if (op === "restore_version") {
      if (size !== 1) return;
      const [i] = items;
      return confirmChange("恢复到 v" + count(i.applied_revision),
        `<p>用所选历史版本替换当前内容，并创建一条立即生效的新修订。所有历史版本都会保留。</p>
          <article class="lm-review"><strong>${esc(headline(i))}</strong>
            <small>${sourceLine(i)} · ${date(i.occurred_at)}</small>
            ${versions(i)}
          </article>`,
        { op, ids: [i.id], current_revision: i.current_revision }, "确认恢复此版");
    }
    const intro = {
      approve: "采纳后，以下变更将在本人的当前项目中生效。",
      reject: "驳回后将清除候选正文和来源片段，已生效的记忆保持不变。",
      undo: "新增的记忆将停止生效，变更的记忆将回到之前的内容。" +
        (size > 1 ? "如有任何记录或授权变化，整批均不撤销。" : ""),
      restore: "恢复上次撤销前的内容及生效状态，创建新修订并保留旧版本。",
      retry: "将此任务重新加入后台队列。若已授权云端提炼，可能产生模型用量。",
    };
    const list = items.map(i => `<article class="lm-review">
      <strong>${esc(headline(i))}</strong><small>${actionName(i.action)} · ${sourceLine(i)} · ${date(i.occurred_at)}</small>
      <small>${origin(i.origin)} · ${modelName(i.model)}${i.status === "pending" ? " · 置信度 " + percent(i.confidence) : ""}</small>
      ${i.conflict ? '<p class="lm-warn">与原记忆存在冲突</p>' : ""}
      ${compare(i)}
      ${i.evidence ? `<blockquote>${esc(i.evidence)}</blockquote>` : ""}
    </article>`).join("");
    confirmChange(controls[op] + (size > 1 ? " " + size + " 条记录" : "此条记录"),
      `<p>${intro[op]}</p>${list}`, { op, ids: items.map(i => i.id) }, "确认" + controls[op]);
  }

  const radio = (name, value, active, label, desc, disabled = false) =>
    `<label class="lm-radio"><input type="radio" name="${name}" value="${value}" ${active === value ? "checked" : ""} ${disabled ? "disabled" : ""} required>
      <span>${esc(label)}${desc ? `<small>${esc(desc)}</small>` : ""}</span></label>`;
  function distribution(title, group) {
    const totals = new Map();
    if (!Array.isArray(data.sources)) return `<section><h3>${title}</h3><p>暂无分布统计</p></section>`;
    for (const c of data.sources) {
      if (!number(c?.events) || !c.events) continue;
      const label = group(c);
      totals.set(label, (totals.get(label) || 0) + c.events);
    }
    const groups = [...totals].sort((a, b) => b[1] - a[1]);
    return `<section><h3>${title}</h3>${groups.map(([label, value]) =>
      `<div class="lm-distribution"><span>${esc(label)}</span>
        <meter min="0" max="${groups[0][1]}" value="${value}" aria-label="${esc(label)}"></meter>
        <strong>${count(value)} 条</strong></div>`).join("") || "<p>暂无记录</p>"}</section>`;
  }
  const clientName = c => esc(c.client) + " · 尾号 " + c.id.slice(-6);
  function clients(focusId) {
    const target = isId(focusId) && data.clients.find(c=>c.id===focusId);
    popup(target ? "管理连接" : "来源与客户端", `<p>${esc(project)} / ${esc(user)}。仅授权本人独用的凭证。${target ? "" : "统计保留接收时的名称。"}</p>
      <div class="lm-sources" ${target || data.sources?.length === 0 ? "hidden" : ""}>
        ${distribution("按设备", computer)}
        ${distribution("按客户端程序", program)}
        ${distribution("按 Agent", agent)}
      </div>
      <section>${target ? "" : "<h3>私人读写凭证</h3>"}
        ${window.recallDevices.sectioned(target ? [target] : data.clients, (c, index, grouped) => {
          const k = target ? data.clients.indexOf(target) : index;
          const known = c.device || c.host || c.computer;
          return `<div class="lm-client" data-connection="${c.id}" tabindex="-1">
          <div><strong>${known ? grouped ? esc(program(c)) : esc(computer(c)) : clientName(c)}</strong>
            ${known ? `<div class="lm-names">${grouped ? "" : esc(program(c)) + " · "}${esc(agent(c))}</div>
              <small>${clientName(c)} · 累计 ${count(c.events)} 条</small>` : "<small>尚未绑定设备</small>"}
            <small>${!c.eligible ? "当前凭证不可用" : !c.enabled ? "未授权" : data.enabled ? "已授权" : "已授权，总开关已关闭"}${c.updated ? " · " + date(c.updated) : ""}</small>
          </div>
          ${c.device ? button("names-" + k, "编辑来源", "", "lm-secondary", !c.eligible) : ""}
          ${button("client-" + k, c.enabled ? "关闭" : automation?.suspended ? "暂停中" : "设置并开启", "", "lm-secondary", !c.eligible || !c.enabled && automation?.suspended)}
        </div>`;
        }, {fold:true,focus:focusId}) || '<p>暂无可授权的私人读写凭证。请先在「接入客户端」创建。</p>'}
      </section>`, (target ? button("clients","所有连接") : "") + button("close", "完成"));
    if (isId(focusId)) {
      const row = find(`[data-connection="${focusId}"]`);
      if (row) {
        row.focus({preventScroll:true});
        row.scrollIntoView({block:"center"});
      } else find(".lm-error").textContent = "此连接已不可用，请核对当前空间。";
    }
  }
  function editSource(index) {
    const c = data.clients[index];
    if (!c?.eligible || !c.device) return;
    popup("编辑来源", `<p>${clientName(c)} · ${channel(c.channel)} · ${esc(c.device)}</p>
      <label>设备名称<input name="computer" maxlength="80" value="${esc(c.computer || "")}" placeholder="${esc(c.device)}"></label>
      <label>客户端程序<input name="program" maxlength="60" value="${esc(c.program || "")}" placeholder="${channel(c.channel)}"></label>
      <label>Agent 名称<input name="agent" maxlength="60" value="${esc(c.agent || "")}" placeholder="填写名称或配置档，未知时留空"></label>
      <p>仅影响今后接收的记录。不会更改设备绑定、权限或历史记录。不同 Agent 请分别使用独立凭证。</p>`,
      button("clients", "返回") + '<button class="primary" type="submit">保存名称</button>', "names-" + index);
  }
  function setClient(index) {
    const c = data.clients[index];
    if (!c?.eligible) return;
    if (c.enabled) return clientChange(c, c.channel, c.device);
    if (automation?.suspended) return;
    popup("设置客户端", `<p>${clientName(c)}</p>
      <fieldset><legend>客户端类型</legend>
        <div class="lm-tools">${Object.entries(channels).map(([v, label]) => radio("channel", v, "", label, "")).join("")}</div>
      </fieldset>
      <label>来源设备<input name="device" maxlength="60" value="${esc(c.device)}" required autocomplete="off" placeholder="输入方便识别的设备名称"></label>
      <p>仅授权本人独立使用的凭证。多人共用身份时，请先分别配置独立凭证。API 提交的候选需本人审核。</p>`,
      button("clients", "返回") + '<button class="primary" type="submit">核对授权</button>', "client-" + index);
  }
  function clientChange(c, source, device) {
    const enabled = !c.enabled;
    const hint = enabled && managed() ? "授权后仍需在此客户端完成配对，采集受全局模式限制。模型外发需另行授权。"
      : !enabled ? "将停止接收此凭证的自动提炼请求，并清除其排队中、处理中及失败任务的片段。已写入和待审核记录仍保留。"
      : data.enabled ? "该凭证可以向当前个人空间提交自动提炼片段。"
      : "总开关尚未开启。授权后仍需开启总开关才会接收片段。";
    const label = enabled ? "开启" : "关闭";
    confirmChange(label + "客户端自动记忆", `<dl>
      <dt>凭证</dt><dd>${clientName(c)}</dd>
      <dt>客户端</dt><dd>${channel(source)}</dd>
      <dt>来源设备</dt><dd>${esc(device)}</dd></dl>
      <p>${hint}</p>${!managed() && enabled && data.model === "flash" ?
        '<p class="lm-warn">当前策略允许将待判断的最小片段发送给 Flash，可能产生费用。</p>' : ""}`,
      { op: "client", client: c.id, channel: source, device, enabled },
      enabled ? "确认本人独用并开启" : "确认关闭");
  }

  root.addEventListener("keydown", e => {
    if (dialogOpen()) e.stopPropagation();
  });
  root.addEventListener("submit", e => {
    e.preventDefault();
    e.stopPropagation();
    if (!current(generation) || saving || !data || !dialogOpen()) return;
    const form = e.target, action = form.dataset.popup;
    const input = Object.fromEntries(new FormData(form));
    const error = text => { find(".lm-error").textContent = text; };
    if (action.startsWith("names-")) {
      const c = data.clients[Number(action.slice(6))];
      if (!c?.eligible || !c.device) return;
      find("dialog").close();
      return apply({op:"source_names", version:data.version, client:c.id,
        computer:input.computer.trim(), program:input.program.trim(), agent:input.agent.trim()});
    }
    if (action.startsWith("client-")) {
      const c = data.clients[Number(action.slice(7))];
      const device = input.device?.trim();
      if (!c?.eligible || c.enabled || !Object.hasOwn(channels, input.channel))
        return error("凭证不可用或未指定客户端。");
      if (!device || device.length > 60) return error("请填写来源设备，最多 60 个字。");
      if (!/^[\p{L}\p{N}_ ().@+-]+$/u.test(device)) return error("请使用简短的设备名称，支持文字、数字、空格及 _ ( ) . @ + -。");
      clientChange(c, input.channel, device);
    }
  });
  root.addEventListener("change", e => {
    if (!current(generation) || saving || !data) return;
    const el = e.target;
    if (el.id !== "lm-all" && !el.hasAttribute("data-pick")) return;
    const list = el.id === "lm-all" ? data.items : [data.items[Number(el.dataset.pick)]];
    for (const i of list) {
      if (!i || (lane === "history" ? !allowed("undo", i) : i.status !== "pending")) continue;
      if (!el.checked) selected.delete(i.id);
      else if (selected.size < 30) selected.add(i.id);
    }
    batch();
  });
  root.addEventListener("click", e => {
    const btn = e.target.closest("button");
    if (!btn || btn.disabled || !current(generation) || saving || root.inert) return;
    const { learn, lane: next, index } = btn.dataset;
    if (learn === "reload") return reload();
    if (!data || btn.type === "submit") return;
    if (Object.hasOwn(lanes, next) || learn === "prev" || learn === "next") {
      if (next === lane) return;
      if (selected.size && !confirm("切换列表将清空已选项，继续吗？")) return;
      offset = next ? 0 : Math.max(0, offset + data.limit * (learn === "prev" ? -1 : 1));
      lane = next || lane;
      return reload();
    }
    if (index !== undefined) {
      focus = Number(index);
      if (!data.items[focus]) return;
      for (const row of root.querySelectorAll("[data-index]"))
        row.setAttribute("aria-pressed", String(row === btn));
      detail();
      return;
    }
    if (learn === "clients") return clients();
    if (learn === "settings") return workspace.navigate("settings");
    if (learn === "close") return find("dialog").close();
    if (learn === "confirm" && confirmation && dialogOpen()) {
      const payload = confirmation;
      confirmation = null;
      find("dialog").close();
      return apply(payload);
    }
    if (learn?.startsWith("names-")) return editSource(Number(learn.slice(6)));
    if (learn?.startsWith("client-")) return setClient(Number(learn.slice(7)));
    if (learn?.startsWith("one-")) return review(learn.slice(4), [data.items[focus]]);
    if (["approve", "reject", "undo"].includes(learn))
      return review(learn, data.items.filter(i => selected.has(i.id)));
  });
  return {
    reload() {
      if (selected.size && !confirm("刷新将清空已选项，继续吗？")) return;
      return reload();
    },
    close() {
      generation++;
      clearTimeout(timer);
      if (dialogOpen()) find("dialog").close();
      confirmation = data = null;
      root.remove();
    },
  };
};

// The Studio settings page owns the only policy editor. It uses the existing
// learning endpoint, whose version is independent of the automation generation.
(() => {
  const policies = {
    balanced: ["按置信度入库", "达到最低置信度的本人确认内容可自动生效，助手建议和冲突仍需审核。"],
    review: ["先审核", "除明确要求记住的内容外，其他候选先交给你审核。"],
    explicit: ["仅明确要求", "只处理你明确要求记住的内容。"],
  };
  const apiView = window.recallLearning;
  const percent = value => Number((value * 100).toFixed(6));
  const count = n => Number.isSafeInteger(n) && n >= 0 ? n.toLocaleString("zh-CN") : "未知";
  const legacy = d => d.mode === "legacy" || d.suspended && d.resume_mode === "legacy";
  const flash = s => s.providers.some(p => p?.key === "flash" && p.available === true);
  const usable = s => !!s && Number.isSafeInteger(s.version) && s.version >= 0 &&
    typeof s.enabled === "boolean" && Object.hasOwn(policies,s.policy) &&
    Number.isFinite(s.threshold) && s.threshold >= .9 && s.threshold <= 1 &&
    ["rules","flash"].includes(s.model) && Array.isArray(s.clients) && Array.isArray(s.providers) &&
    s.queue && s.usage;
  apiView.settings = async live => {
    const login = token, {project, user} = store;
    const current = () => live() && login === token && project === store?.project && user === store?.user;
    if (!current()) return;
    const s = await api("studio/learning", {op:"overview",limit:1}, "POST", current);
    if (!current()) return;
    if (!usable(s) || s.user && s.user !== user || s.project && s.project !== project)
      throw Error("无法核对当前空间的入库策略。");
    // Keep no evidence, excerpt or credential with a settings snapshot.
    const {version, enabled, policy, threshold, model, providers, clients, queue, usage} = s;
    return {version, enabled, policy, threshold, model, providers, clients, queue, usage, project, user};
  };
  const valid = (d,s) => usable(s) && s.project === d.project && s.user === d.owner &&
    (d.learning?.version === undefined || d.learning.version === s.version) &&
    (d.exceptions?.capture === undefined || d.exceptions.capture === s.enabled);

  apiView.policySummary = d => {
    const s = d.learningSettings;
    if (!valid(d,s)) return "入库策略待核对";
    return [!s.enabled || d.mode === "paused" ? "保留策略" : "", policies[s.policy][0],
      s.policy === "balanced" ? `最低 ${percent(s.threshold)}%` : ""].filter(Boolean).join(" · ");
  };
  apiView.settingsView = (d, writable) => {
    const s = d.learningSettings;
    if (!valid(d,s)) return '<section><h3>自动入库策略</h3><small>入库策略暂时无法核对，请刷新设置。</small></section>';
    const {enabled, policy, model, usage:u} = s;
    const effective = d.connections.filter(c => c.effective).length;
    const source = !enabled ? "空间采集已关闭" : d.mode === "paused" ? "空间采集已授权，后台暂停中" :
      effective ? `当前有 ${count(effective)} 个连接可采集` : "空间采集已开启，暂无可采集的连接";
    const radio = (name, key, label, checked, disabled=false) =>
      `<label><input type="radio" name="${name}" value="${key}" ${checked ? "checked" : ""} ${disabled ? "disabled" : ""}>${label}</label>`;
    const custom = legacy(d);
    const ready = writable && d.mode !== "paused";
    return window.recallSettings.row("settingsWriting", "自动入库策略", apiView.policySummary(d), `<section class="lm-policy">
      <div class="au-setting-row"><div><h3>空间采集</h3><small>${source}</small></div>
        <div class="au-actions">${action("管理连接","route clients","Monitor","action")}
        ${writable && (enabled || ready) ? `<button type="button" data-setting="learning_capture">${enabled ? "关闭空间采集" : "开启空间采集"}</button>` : ""}</div>
      </div>
      <form data-setting="learning_policy">
        <fieldset ${ready ? "" : "disabled"}><legend>选择自动入库策略</legend>
          ${Object.entries(policies).map(([key,[name]])=>radio("policy",key,name,key===policy)).join("")}
        </fieldset>
        ${ready ? '<button type="submit" formnovalidate>保存策略</button>' : ""}
        <div class="lm-policy-detail">
          ${Object.entries(policies).map(([key,[,description]])=>`<small data-policy="${key}">${description}</small>`).join("")}
          <details id="au-learning-advanced" class="${custom || u.calls || u.unknown ? "" : "lm-threshold-only"}">
            <summary>高级设置</summary>
            <div class="lm-threshold"><label>最低置信度
              <input type="number" min="90" max="100" step="any" name="threshold" value="${percent(s.threshold)}" ${ready ? "" : "disabled"}>%
            </label><small>仅按置信度入库时适用，可设为 90% 至 100%。</small></div>
            ${custom ? `<fieldset ${ready ? "" : "disabled"}><legend>旧版单条提炼</legend>
              ${radio("model","rules","本地规则",model==="rules")}${radio("model","flash","Flash",model==="flash",!flash(s))}
            </fieldset><small>${flash(s) ? "Flash 只接收需要判断的片段，建议进入待审核区。" : "当前空间的 Flash 暂不可用。"}</small>` :
              ""}
            ${custom || u.calls || u.unknown ? `<small>旧版单条提炼累计调用 ${count(u.calls)} 次，输入 ${count(u.input_tokens)}、输出 ${count(u.output_tokens)}，已知合计 ${count(u.total_tokens)} Token。${u.unknown ? count(u.unknown)+" 次未返回用量。" : ""}</small>` : ""}
          </details>
        </div>
      </form>
    </section>`);
  };

  apiView.settingsChange = (d,element) => {
    const s = d.learningSettings;
    if (!valid(d,s)) return;
    const toggle = element.dataset.setting === "learning_capture";
    const input = toggle ? {} : Object.fromEntries(new FormData(element));
    const enabled = toggle ? !s.enabled : s.enabled;
    const policy = toggle ? s.policy : input.policy;
    if (!Object.hasOwn(policies,policy) || d.mode === "paused" && (!toggle || enabled)) return;
    const threshold = !toggle && policy === "balanced" ? Number(input.threshold)/100 : s.threshold;
    if (!Number.isFinite(threshold) || threshold < .9 || threshold > 1)
      throw Error("最低置信度应在 90% 到 100% 之间。");
    const retireFlash = toggle && !enabled && s.model === "flash" && !flash(s);
    const model = retireFlash ? "rules" : !toggle && legacy(d) ? input.model : s.model;
    if (model !== "rules" && (model !== "flash" || !flash(s)))
      throw Error("Flash 暂不可用。请核对模型配置后再保存。");
    if (!toggle && model === s.model && policy === s.policy && threshold === s.threshold)
      throw Error("策略没有变化。");
    const clients = s.clients.filter(c => c.enabled && c.eligible);
    const queue = s.queue.queued || s.queue.running || s.queue.failed;
    const effects = [`修改「${d.project}」中 ${d.owner} 的${toggle ? "空间采集授权" : "自动入库策略"}？`];
    if (toggle) effects.push(enabled
      ? `为 ${clients.length} 个获准连接开启采集。${clients.map(c=>c.computer || c.device || c.client).filter(Boolean).join("、")}`
      : "所有连接停止提交新片段，未使用的配对邀请失效。已入库和待审核记录保留。");
    else effects.push(policies[policy][0] + (policy === "balanced" ? `，最低置信度 ${percent(threshold)}%` : "") + "。");
    if (toggle && !enabled && d.deep_lookup?.granted)
      effects.push("关闭空间采集会撤回自动深查授权。" + (d.optimization?.enabled ? "检索优化也将关闭。" : "") + "如需临时停用，请改用暂停后台。");
    if (retireFlash) effects.push("旧版 Flash 已不可用。关闭采集会同时把旧版提炼改为本地规则。");
    if (legacy(d) && model === "flash") effects.push(enabled
      ? "允许 Flash 处理必要的私人片段，可能产生费用，结果先交给你审核。" : "关闭期间不发送单条片段。");
    if (queue) effects.push("保存将取消排队中和正在处理的采集任务，清除这些任务及失败任务的片段。待审核记录保留。");
    return {body:{op:"settings",version:s.version,enabled,policy,threshold,model}, prompt:effects.join("\n"),
      matches: fresh => valid(fresh,fresh.learningSettings) &&
        ["enabled","policy","threshold","model"].every(k=>fresh.learningSettings[k] === ({enabled,policy,threshold,model})[k])};
  };
})();
