"use strict";
// Each page owns its requests. Leaving a view stops polling, not the underlying job.
function openCurator(jobId) {
  const goals = {
    organize: "综合整理",
    progress: "项目进展",
    preferences: "提取偏好",
    audit: "深度复查",
    relations: "偏好与关系",
    question: "问记忆",
  };
  const modes = {
    local: "仅本地",
    flash: "Flash",
    astra: "Astra",
    progressive: "逐级分析",
    watch: "新草稿检查",
  };
  const phases = {
    queued: "等待处理",
    checking: "核对记录",
    thinking: "等待模型返回",
    verifying: "校验原文",
    ready: "已完成",
    failed: "未完成",
    cancelled: "已停止",
    stale: "需重新检查",
  };
  const descriptions = {
    organize: "检查重复和同名差异，查找相关记忆，提取原文中明确标注的要点。",
    progress: "检查重复和差异，提取标有“进展”“决定”或“待办”的原句。",
    preferences: "检查重复和差异，提取标有“偏好”或“习惯”的原句。",
    audit: "对照原文复查冲突和过时的决定，区分计划、现状和待确认事项。",
    relations: "核对多条记忆中的偏好与关系，建立关联前需你确认。",
  };
  let mode = "local";
  const channels = { flash: "Flash", astra: "Astra" };
  const routes = { local: [], flash: ["flash"], astra: ["astra"], progressive: ["flash", "astra"] };
  const guidance = {
    local: "只在本机核对原文，不发送到云端。",
    flash: "仅用 Flash 提炼，适合快速整理。",
    astra: "直接交给 Astra 深度分析。",
    progressive: "先在本地检查，再按需调用 Flash、Astra。",
  };
  const diagnostics = {
    mismatch: "实返版本未核验",
    auth: "模型服务认证失败",
    rate: "模型服务已限流",
    timeout: "模型请求超时",
  };
  const diagnosticHelp = {
    mismatch: "模型实际返回的版本未通过核验，请检查模型配置。",
    auth: "模型服务认证失败，请检查授权。",
    rate: "模型服务已限流，请稍后重试。",
    timeout: "模型请求超时，请稍后重试。",
  };
  const reasons = {
    ...diagnostics,
    duplicate: "发现重复内容",
    conflict: "记录有冲突",
    evidence: "需核对证据",
    attribution: "需核对归属",
    uncertain: "结论不确定",
    progress: "涉及项目进展",
    preference: "涉及个人偏好",
    invalid: "结果未通过校验",
    budget: "预算不足",
    model: "模型响应异常",
    unavailable: "服务不可用",
  };
  const stepState = {
    running: "处理中",
    ok: "完成",
    invalid: "未通过校验",
    error: "请求失败",
    interrupted: "已中断",
  };
  const number = (n) => (Number.isFinite(n) ? n.toLocaleString("zh-CN") : "未返回");
  const legacy = () => !Object.hasOwn(history, "providers");
  const provider = (k) =>
    legacy() ? (k === "astra" ? history.assistant : null) : history.providers?.[k];
  const configured = (k) => !!(provider(k)?.host && provider(k)?.model);
  const unlimited = k => history.limits?.unlimited === true || history.unlimited === true ||
    history.budgets?.[k]?.unlimited === true || history.budgets?.[k]?.call_limit === null;
  function exhausted(k) {
    if (unlimited(k)) return false;
    const b = history.budgets?.[k];
    return b && (b.calls >= b.call_limit || b.tokens + b.reserved >= b.token_limit);
  }
  function blocked(key) {
    const missing = routes[key].filter((k) => !configured(k));
    if (missing.length) return missing.map((k) => channels[k]).join(" 和 ") + " 未配置";
    const spent = routes[key].find(exhausted);
    return spent ? channels[spent] + " 今日额度已用尽" : "";
  }
  function budget(k) {
    const b = history.budgets?.[k];
    if (!configured(k)) return "";
    const heading = `<strong>${channels[k]}</strong><small>${esc(provider(k).model)}</small>`;
    if (!b) return `<div>${heading}<small>服务未提供预算数据</small></div>`;
    if (unlimited(k)) return `<section>${heading}<p>每日不限额</p><p>今日 ${number(b.calls)} 次 · 已用 ${number(b.tokens)} Token</p><small>预留 ${number(b.reserved)} Token</small></section>`;
    const percent = (n) => Math.min(100, Math.max(0, (n / b.token_limit) * 100));
    // Two native meters avoid inline style attributes under Studio CSP.
    return `<section>${heading}
      <div class="ag-line"><span>调用次数</span><span>${number(b.calls)} / ${number(b.call_limit)}</span></div>
      <div class="ag-line"><span>已用 Token</span><span>${number(b.tokens)} / ${number(b.token_limit)}</span></div>
      <div class="ag-line"><span>预留 Token</span><span>${number(b.reserved)}</span></div>
      ${b.token_limit > 0 ? `<div class="ag-meter"><progress aria-label="${channels[k]} 已用与预留" max="100" value="${percent(b.tokens + b.reserved)}"></progress><progress aria-label="${channels[k]} 已用" max="100" value="${percent(b.tokens)}"></progress></div>` : ""}
      <small>${exhausted(k) ? "今日额度已用尽" : "可用 " + number(Math.max(0, b.token_limit - b.tokens - b.reserved)) + " Token"}</small></section>`;
  }
  function settings() {
    const available = Object.keys(channels).some(configured);
    if (blocked(mode)) mode = "local";
    return `<section class="ag-settings">
      <fieldset><legend>处理方式</legend>
      <div class="ag-modes">${Object.keys(routes)
        .map(
          (k) => `<label>
        <input type="radio" name="agentMode" value="${k}" aria-label="${modes[k]}" ${mode === k ? "checked" : ""} ${blocked(k) ? "disabled" : ""}>
        <span>${modes[k]}</span></label>`,
        )
        .join("")}</div></fieldset>
      <p class="ag-hint" id="modeHelp" role="status">${guidance[mode]}</p>
      <small class="ag-limit">${["flash", "astra"].map(blocked).filter(Boolean).join("，")}</small>
      <div id="agentStart"></div></section>
      ${
        available
          ? `<section class="ag-budgets"><h3>今日云端用量与预算</h3>
        <div class="ag-ledger">${budget("flash")}${budget("astra")}</div>
        <small>按北京时间零点重置。预留包含处理中或用量未确认的请求。</small></section>`
          : ""
      }
    `;
  }
  function updateMode() {
    $a("#agentStart").innerHTML =
      mode === "local"
        ? button("local", "本地整理", "ScanLine", 'class="ag-start primary"')
        : button("preview", "预览发送内容", "Cloud", 'class="ag-start primary"');
  }
  function usage(u = {}) {
    const fields = [
      ["input_tokens", "输入"],
      ["output_tokens", "输出"],
      ["total_tokens", "合计"],
    ];
    const values = fields
      .filter(([key]) => Number.isFinite(u?.[key]))
      .map(([key, label]) => label + " " + number(u[key]));
    return values.length ? values.join(" · ") + " Token" : "未返回用量";
  }
  function trace(j) {
    const steps = Array.isArray(j.steps) ? j.steps : [];
    const outcome = j.route?.outcome;
    const review = outcome === "review";
    const why = (j.route?.reasons || [])
      .filter((code) => !steps.some((s) => s.diagnostic === code))
      .map((k) => (Object.hasOwn(reasons, k) ? reasons[k] : "需核对"))
      .join("，");
    const local =
      j.state === "queued"
        ? "等待处理"
        : j.state === "checking"
          ? "正在核对记录"
          : Number.isInteger(j.searches)
            ? "向量检索 " + number(j.searches) + " 次"
            : outcome === "local"
              ? "本地完成"
              : "";
    const line = (title, status, info = "", state = "") => `<li data-state="${esc(state)}">
      <strong>${esc(title)}</strong><span>${esc(status)}</span>${info ? `<small>${esc(info)}</small>` : ""}</li>`;
    const localLine = local ? line("本地", local) : "";
    const calls = steps
      .map((s) =>
        line(
          channels[s.provider] || "模型",
          stepState[s.status] || "未知",
          [
            s.returned_model && s.returned_model !== s.model
              ? "请求 " + s.model + " · 实际返回 " + s.returned_model
              : s.model,
            Object.hasOwn(reasons, s.diagnostic) ? reasons[s.diagnostic] : "",
            Number.isFinite(s.elapsed_ms) ? number(s.elapsed_ms) + " ms" : "",
            s.status === "running" ? "" : usage(s.usage),
          ]
            .filter(Boolean)
            .join(" · "),
          s.status,
        ),
      )
      .join("");
    const decision = review
      ? "需人工核对"
      : outcome === "local"
        ? "本地处理"
        : channels[outcome]
          ? "采用 " + channels[outcome] + " 结果"
          : "";
    const legacyUsage =
      !steps.length && j.model && (!j.route || j.usage?.total_tokens != null)
        ? line(j.model, "", usage(j.usage))
        : "";
    return `<section class="ag-trace" aria-label="实际处理记录">
      <ol>${localLine}${calls}${legacyUsage}</ol>
      ${decision || why ? `<p class="${review ? "ag-review" : ""}"><strong>${esc(decision || "处理依据")}</strong> ${esc(why)}</p>` : ""}
      ${review && j.state === "ready" ? "<p>处理未全部完成，请人工核对原文和已有结果。</p>" : ""}
      </section>`;
  }
  const owner = store.user,
    project = store.project,
    session = token;
  const selection = new Map();
  let query = "",
    goal = "organize",
    page = 0,
    limit = 60,
    current,
    epoch = 0;
  let preview,
    history,
    busy = false,
    timer,
    pending,
    lastId;
  workspace.mount("curator",
    "整理与审核",
    '<div id="curator" role="region" aria-label="记忆助手"><p role="status">正在读取任务…</p></div>',
  );
  const root = $("#curator");
  const consoleLink = document.createElement("button");
  if (typeof window.agentConsole === "function") {
    consoleLink.type = "button";
    consoleLink.className = "ag-console";
    consoleLink.textContent = "按原文提问";
    consoleLink.onclick = () => {
      if (!live() || typeof window.agentConsole !== "function") return;
      clearTimeout(timer);
      ++epoch;
      window.agentConsole();
    };
    $("#page h2").after(consoleLink);
  }
  const $a = (sel) => root.querySelector(sel);
  const live = (id) =>
    root.isConnected &&
    session === token &&
    store?.user === owner &&
    store?.project === project &&
    (id === undefined || id === epoch);
  const button = (cmd, label, icon = "", attrs = "") =>
    `<button type="button" data-agent="${cmd}" ${attrs}>${icon ? I(icon) : ""}${esc(label)}</button>`;
  const send = (op, args = {}) => {
    const gen = epoch;
    return api("studio/agent", { op, ...args }, "POST", () => live(gen));
  };
  const jobRunning = (j) => ["queued", "checking", "thinking", "verifying"].includes(j.state);
  const pickable = (n) =>
    n.owner === owner && n.scope === "private" && ["draft", "active"].includes(n.status);
  const noteRefs = () => [...selection].map(([id, revision]) => ({ id, revision }));
  const mainErr = () => $("#page .ws-content > .err");
  const tabs = (active) => `<div class="ag-head">
    <nav aria-label="助手视图">${["开始整理", "任务记录"]
      .map((label, i) =>
        button(i ? "history" : "home", label, i ? "History" : "Layers", `aria-pressed="${active === i}"`),
      )
      .join("")}</nav>
    <span class="ag-project" title="${esc(project)}">${I("Folder")}${esc(project)}</span></div>`;
  const back = (cmd, label) => button(cmd, label, "ChevronLeft", 'class="ag-back"');
  function paint(html, reset = true) {
    if (!live()) return;
    clearTimeout(timer);
    root.innerHTML = html;
    if (reset) {
      $("#page").scrollTop = 0;
      root.tabIndex = -1;
      root.focus({ preventScroll: true });
    }
    mainErr().textContent = "";
  }
  const validPolicy = (ids) => Array.isArray(ids) && ids.every((id) => typeof id === "string");
  const restricted = (id) => history.local_only?.includes(id);
  function updateSelection() {
    // Search may hide selected rows. Enforce policy over the full selection.
    const localOnly = [...selection.keys()].some(restricted);
    if (localOnly && mode !== "local") {
      mode = "local";
      $a("[name=agentMode][value=local]").checked = true;
      updateMode();
    }
    for (const radio of root.querySelectorAll("[name=agentMode]")) {
      radio.disabled = radio.value !== "local" && (localOnly || !!blocked(radio.value));
    }
    $a("#modeHelp").textContent = localOnly
      ? "已选内容包含仅本地记忆。取消选择这些记忆后才能使用云端。"
      : guidance[mode];
    const count = selection.size;
    $a("#agentCount").textContent = `已选 ${count} / 8 条`;
    $a('[data-agent="clear"]').hidden = !count;
    for (const box of root.querySelectorAll("[data-note]")) {
      box.disabled = !selection.has(box.dataset.note) && count === 8;
      box.checked = selection.has(box.dataset.note);
    }
    for (const b of root.querySelectorAll(".ag-start")) b.disabled = !count;
  }
  function options() {
    const available = store.notes.filter(pickable);
    const q = query.trim().toLowerCase();
    const rows = available
      .filter(
        (n) =>
          !q ||
          [n.title, n.body, n.client, n.record?.topic, n.record?.branch].some((v) =>
            v?.toLowerCase().includes(q),
          ),
      )
      .sort((a, b) => (b.status === "draft") - (a.status === "draft"));
    $a("#agentOptions").innerHTML =
      rows
        .slice(0, limit)
        .map(
          (n) =>
            `<label class="ag-source">
        <input data-note="${esc(n.id)}" type="checkbox" aria-label="${esc(n.title)}${restricted(n.id) ? "，仅本地" : ""}"/>
        <span><strong>${restricted(n.id) ? '<span class="ag-private">仅本地</span>' : ""}${esc(n.title)}</strong><small>${esc(n.body)}</small></span>
        <span class="ag-origin">${esc(n.client)}<small>${statuses[n.status]} · v${n.revision}</small></span>
       </label>`,
        )
        .join("") +
      (rows.length > limit ? button("more", "再显示 60 条") : "") +
      (!rows.length
        ? `<p class="ag-empty">${available.length ? "没有匹配的私人记忆。" : "暂无私人记忆。可以先新增记忆，或让客户端提交一条私人草稿。"}</p>`
        : "");
    updateSelection();
  }
  function home() {
    if (current) mode = "local";
    current = preview = undefined;
    let dropped = 0;
    for (const [id, rev] of selection) {
      const n = noteFor(id);
      if (!n || !pickable(n) || n.revision !== rev) {
        selection.delete(id);
        dropped++;
      }
    }
    paint(`${tabs(0)}
      <div class="ag-work"><section class="ag-collection"><div class="ag-goals" role="group" aria-label="整理目标">
        ${Object.keys(descriptions)
          .map((k) => button("goal", goals[k], "", `data-goal="${k}" aria-pressed="${goal === k}"`))
          .join("")}
      </div>
      <p class="ag-hint" id="agentHint">${descriptions[goal]}</p>
      <div class="ag-pick">
        <div>${I("Search")}<input id="agentQuery" type="search" aria-label="搜索私人记忆" placeholder="搜索私人记忆" value="${esc(query)}" autocomplete="off"/></div>
        <small id="agentCount" aria-live="polite"></small>${button("clear", "清空")}
      </div>
      <div id="agentOptions" aria-label="本人的私人记忆"></div>
      </section>${settings()}</div><div class="ag-watch">
        <div><strong>自动检查新草稿</strong><p>由当前空间的全局设置管理。</p></div>
        ${action("本地维护","route maintenance","Settings2","action")}
      </div>
`);
    updateMode();
    options();
    if (dropped) mainErr().textContent = "部分记录已变动，请重新选择。";
  }
  function taskList() {
    current = preview = undefined;
    mode = "local";
    paint(`${tabs(1)}
      <div class="ag-line"><h3>整理任务</h3>${button("refresh", "刷新", "RotateCcw")}</div>
      <div class="ag-jobs">${
        history.items
          .map(
            (j) =>
              `<button data-agent="job" data-job="${esc(j.id)}">
          ${I(routes[j.mode]?.length ? "Cloud" : j.mode === "watch" ? "Inbox" : "ScanLine")}
          <span><strong>${esc(j.title || goals[j.goal])}${j.count > 1 ? " 等 " + j.count + " 条" : ""}</strong>
            <small>${fmt(j.created)} · ${modes[j.mode]} · ${goals[j.goal]}</small></span>
          <span>${j.route?.outcome === "review" ? "需核对" : phases[j.state]}</span>${I("ChevronRight")}</button>`,
          )
          .join("") || '<p class="ag-empty">还没有任务。选择几条私人记忆，开始第一次整理。</p>'
      }</div>
      <div class="ag-pages">${page ? button("prev", "上一页", "ChevronLeft") : ""}${history.more ? button("next", "下一页", "ChevronRight") : ""}</div>`);
  }
  function materials(text, notes) {
    const raw = `<pre class="ag-payload" tabindex="0">${esc(text)}</pre>`;
    let rows;
    try {
      rows = JSON.parse(text);
    } catch {
      return raw;
    }
    if (
      !Array.isArray(rows) ||
      rows.length !== notes.length ||
      !rows.every(
        (row, i) =>
          row?.source === i + 1 &&
          typeof row.title === "string" &&
          typeof row.body === "string" &&
          Object.keys(row).length === 3,
      )
    )
      return raw;
    return (
      rows
        .map(
          (row) => `<section class="ag-note"><strong>${row.source}. ${esc(row.title)}</strong>
      <p class="ag-body">${esc(row.body)}</p></section>`,
        )
        .join("") + `<details><summary>查看原始发送内容</summary>${raw}</details>`
    );
  }
  function cloud(data, request) {
    const recipients = legacy() ? [{ key: "astra", host: data.host, model: data.model }] : data.providers;
    const expected = routes[request.mode];
    if (
      !Array.isArray(recipients) ||
      recipients.length !== expected.length ||
      !expected.every((k) =>
        recipients.some(
          (p) => p.key === k && p.model === provider(k).model && p.host === provider(k).host,
        ),
      ) ||
      ![data.fingerprint, data.text, data.system].every((v) => typeof v === "string" && v.trim())
    ) {
      throw new Error("预览不完整或接收方已变化，请刷新后重新选择。");
    }
    preview = { ...request, fingerprint: data.fingerprint };
    paint(`${back("home", "返回选择")}
       <h3>确认本次发送范围</h3>
       <p class="ag-hint">${goals[goal]} · 已选 ${selection.size} 条私人记忆。${request.mode === "progressive" ? "本次同时授权两个服务按需接收同一份材料。" : "仅授权下方服务接收本次材料。"}数据保留及训练用途由接收方政策决定。</p>
       <div class="ag-recipients">${expected
         .map(
           (k) => `<section><strong>${channels[k]}</strong>
         <p>${esc(provider(k).host)}</p><small>${esc(provider(k).model)}</small></section>`,
         )
         .join("")}</div>
       <h4>发送原文</h4>${materials(data.text, request.notes)}
       <details><summary>查看整理指令</summary><p class="ag-body">${esc(data.system)}</p></details>
       <div class="ag-foot"><p>发送后无法收回。保存和归档需另行确认。</p>
       ${button("send", mode === "progressive" ? "授权 Flash 与 Astra" : "授权 " + channels[mode] + " 并发送", "Cloud", 'class="primary"')}</div>`);
  }
  function noteBlock(n, label) {
    return `<section class="ag-note"><div class="ag-caption">${esc(label)} · ${esc(n.client)} · v${n.revision}</div>
      <strong>${esc(n.title)}</strong><p class="ag-body">${esc(n.body)}</p>
      ${n.topic ? `<small>${esc(n.topic)} · ${esc(n.branch || "未指定分支")}</small>` : ""}
    </section>`;
  }
  function receipt(change) {
    return `<div class="ag-receipt"><span>${
      change.reverted
        ? "已撤销"
        : change.action === "draft"
          ? "已存为私人草稿"
          : change.action === "link"
            ? "已建立双向关联"
            : "已归档重复草稿"
    }</span>
      ${
        change.can_undo && !change.reverted
          ? button("undo", "撤销", "Undo2", `data-slot="${change.slot}"`)
          : change.reverted
            ? ""
            : "<small>记录已变化，无法撤销。</small>"
      }</div>`;
  }
  function evidence(p, j) {
    return `<div class="ag-line"><h4>${I("PencilLine")}${esc(p.title)}</h4><small>${kinds[p.kind]}</small></div>
          <p class="ag-body">${esc(p.body)}</p>
          ${p.evidence
            .map((e) => {
              const n = j.notes[e.source - 1];
              return `<blockquote class="ag-quote">${esc(e.quote)}</blockquote>
              <details class="ag-evidence"><summary>对照原文 · ${esc(n.title)} · ${esc(n.client)} · v${n.revision}</summary>
              <p class="ag-body">${esc(n.body)}</p></details>`;
            })
            .join("")}`;
  }
  function canLink(f) {
    return f?.rule === "related" && f.linkable === true;
  }
  function finding(f, i, j) {
    const done = (j.changes || []).find((c) => c.slot === i);
    const action = done
      ? receipt(done)
      : canLink(f)
        ? button("link", "建立关联", "Link2", `data-slot="${i}" class="ag-apply"`)
        : f.rule === "related" || f.op === "inspect"
          ? ""
          : button(
              "apply",
              f.op === "draft" ? "存为私人草稿" : "归档重复草稿",
              f.op === "draft" ? "Inbox" : "Archive",
              `data-slot="${i}" class="ag-apply"`,
            );
    let content;
    if (f.rule === "proposal") {
      const tip = f.sharing;
      const advice =
        tip && ["shared", "private"].includes(tip.suggested)
          ? `<div class="ag-sharing"><strong>${tip.suggested === "shared" ? "可考虑共享" : "建议仅自己可见"}</strong>
        <p>${esc(tip.reason)}</p><small>仅供参考。此处只保存私人草稿。</small></div>`
          : "";
      content = evidence(f.proposal, j) + advice + action;
    } else {
      const [title, why, icon] = {
        duplicate: ["正文重复", "已生效的记忆有相同正文，请核对两条记录的来源。", "Files"],
        conflict: ["内容有差异", "标题相同，正文不同。核实适用时间与依据后再处理。", "TriangleAlert"],
        related: ["可能相关", "本地检索找到了内容相近的生效记忆。", "Link2"],
      }[f.rule];
      const n = j.notes[f.source - 1];
      const review =
        !done && n.status === "draft" && f.op === "inspect"
          ? button("review", "复核草稿", "PencilLine", `data-source="${f.source}" class="ag-apply"`)
          : "";
      content = `<h4>${I(icon)}${title}</h4><p class="ag-hint">${why}</p>
          <div class="ag-compare">${noteBlock(n, statuses[n.status])}${noteBlock(f.target, "已生效")}</div>${action}${review}`;
    }
    return `<article>${content}</article>`;
  }

  function detail(j, reset = true) {
    if (!j?.id || !Object.hasOwn(phases, j.state) || !Object.hasOwn(modes, j.mode)) throw new Error();
    current = j;
    const label = modes[j.mode] + " · " + goals[j.goal];
    const reason = {
      stale: "原记录、相关版本或授权已变更。请重新选择内容后再检查。",
      failed: Object.hasOwn(diagnosticHelp, j.error)
        ? diagnosticHelp[j.error]
        : j.error === "budget"
          ? "云端预算不足，请查看今日额度或改用本地整理。"
          : j.error === "unavailable"
            ? "服务暂不可用，请改用本地整理或稍后重试。"
            : j.error === "invalid"
              ? "模型返回的内容或证据未通过校验，未保存建议。"
              : j.error === "model"
                ? "模型未按要求返回。请核对连接、凭证与模型后，重新预览。"
                : "本地任务没有完成。请检查服务状态和本地索引后重试。",
      cancelled: routes[j.mode]?.length
        ? "已停止处理。已发出的内容无法收回，迟到的结果不会保存。"
        : "已停止处理，没有修改记忆。",
    };
    let html = `${back("all", "任务记录")}
      <div class="ag-line"><h3>${label}</h3><small>${fmt(j.created)}</small></div>${trace(j)}`;
    if (jobRunning(j)) {
      html += `<div class="ag-progress" role="status">${I("Activity")}<strong>${phases[j.state]}…</strong>
        <p>关闭窗口后仍会继续，可在任务记录查看结果。</p>
        ${button("cancel", "停止任务")}</div>`;
    } else if (j.state === "ready") {
      const answers = (Array.isArray(j.answers) ? j.answers : []).filter(
        (p) =>
          typeof p?.body === "string" &&
          p.body.trim() &&
          Array.isArray(p.evidence) &&
          p.evidence.length &&
          p.evidence.every(
            (e) =>
              Number.isInteger(e?.source) &&
              typeof e.quote === "string" &&
              e.quote.trim() &&
              j.notes?.[e.source - 1]?.body?.includes(e.quote),
          ),
      );
      if (answers.length)
        html += `<h4>回答与依据</h4>${answers.map((p) => `<article class="ag-answer">${evidence(p, j)}</article>`).join("")}`;
      else if (j.goal === "question")
        html +=
          '<p class="ag-empty" role="status">没有通过原文核验的答案。请查看检查依据，或补充材料后重新提问。</p>';
      const items = j.findings || [];
      if (j.goal !== "question") {
        html += `<p class="ag-hint">检查 ${j.count} 条，得到 ${items.length} 条建议。${j.skipped ? "已跳过 " + j.skipped + " 条重复提议。" : ""}
        ${!j.route && j.model ? "由 " + esc(j.model) + " 生成，请对照原文核实。" : ""}</p>
        ${items.map((f, i) => finding(f, i, j)).join("") || (j.route?.outcome === "review" ? '<p class="ag-empty">没有可用建议，请展开检查依据核对原文。</p>' : '<p class="ag-empty">本次未发现需要处理的内容。原记忆保持不变。</p>')}
        `;
      }
      html += `<details class="ag-log"><summary>查看检查依据</summary>
          <p>仅检查本人当前空间，项目档案按主题和分支精确匹配。</p>
          ${j.notes.map((n) => noteBlock(n, statuses[n.status])).join("")}
        </details>`;
    } else {
      html += `<p class="ag-empty" role="status">${reason[j.state]}</p>${j.goal === "question" ? "" : (j.changes || []).map(receipt).join("")}`;
    }
    if (!jobRunning(j)) {
      html += `<div class="ag-foot"><p>${j.goal === "question" ? "回答仅供核对，不会写入记忆。" : ["watch", "local"].includes(j.mode) ? "本地任务，不发送到云端。" : "保存或归档前请核实原文。"}</p>${button("home", "继续整理", "Layers")}</div>`;
    }
    const y = $("#page").scrollTop;
    const focused = document.activeElement?.dataset.agent;
    paint(html, reset);
    if (!reset) {
      $("#page").scrollTop = y;
      if (["cancel", "all"].includes(focused))
        ($a('[data-agent="' + focused + '"]') || root).focus({ preventScroll: true });
    }
    if (jobRunning(j)) {
      const gen = epoch;
      timer = setTimeout(() => {
        if (live(gen)) dispatch("poll", { job: j.id });
      }, 900);
    }
  }
  async function dispatch(cmd, data = {}) {
    if (!live() || (busy && !(busy === "poll" && ["all", "cancel"].includes(cmd)))) return;
    clearTimeout(timer);
    const gen = ++epoch;
    const ident = current?.id;
    const previousFocus = document.activeElement;
    const valid = () => live(gen);
    busy = cmd;
    const lock = (on) => {
      root.setAttribute("aria-busy", String(on));
      if (cmd === "poll") return;
      consoleLink.disabled = on;
      root.querySelectorAll("button:not(:disabled),input:not(:disabled)").forEach((b) => {
        if (on) {
          b.dataset.agentLocked = "1";
          b.disabled = true;
        }
      });
      if (!on)
        root.querySelectorAll("[data-agent-locked]").forEach((b) => {
          delete b.dataset.agentLocked;
          b.disabled = false;
        });
    };
    mainErr().textContent = "";
    lock(true);
    try {
      switch (cmd) {
        case "init":
        case "home":
        case "history":
        case "all":
        case "next":
        case "prev":
        case "refresh":
          const nextPage =
            cmd === "history"
              ? 0
              : cmd === "next"
                ? page + 1
                : cmd === "prev"
                  ? Math.max(0, page - 1)
                  : page;
          if (cmd === "init" || cmd === "home") {
            await refresh();
            if (!valid()) return;
          }
          const fresh = await send("list", { offset: nextPage * 12 });
          if (!valid()) return;
          if (
            !Array.isArray(fresh?.items) ||
            typeof fresh.watch !== "boolean" ||
            (fresh.local_only !== undefined && !validPolicy(fresh.local_only))
          )
            throw new Error();
          // Older list responses expose counters but omit the unlimited switch.
          if ((cmd === "init" || cmd === "home") && fresh.local_only && !fresh.limits && fresh.unlimited === undefined) {
            const info = await send("overview").catch(() => null);
            if (!valid()) return;
            if (info?.limits) fresh.limits = info.limits;
          }
          history = fresh;
          page = nextPage;
          if (valid()) cmd === "init" || cmd === "home" ? home() : taskList();
          break;
        case "goal":
          goal = data.goal;
          for (const b of root.querySelectorAll("[data-goal]"))
            b.setAttribute("aria-pressed", String(goal === b.dataset.goal));
          $a("#agentHint").textContent = descriptions[goal];
          break;
        case "clear":
          selection.clear();
          updateSelection();
          break;
        case "more":
          limit += 60;
          options();
          break;
        case "preview": {
          if (mode === "local" || [...selection.keys()].some(restricted)) return;
          const request = { notes: noteRefs(), goal, mode };
          const value = await send("preview", legacy() ? { notes: request.notes, goal } : request);
          if (valid()) cloud(value, request);
          break;
        }
        case "local":
        case "send": {
          if (cmd === "send" && !preview) return;
          const request =
            cmd === "send" ? { ...preview, consent: true } : { notes: noteRefs(), goal, mode: "local" };
          if (cmd === "send" && history.local_only !== undefined) {
            const fresh = await send("list", { offset: 0 });
            if (!valid()) return;
            if (
              !validPolicy(fresh?.local_only) ||
              request.notes.some((n) => fresh.local_only.includes(n.id))
            ) {
              preview = undefined;
              paint(
                `${tabs(-1)}<p role="alert">本地限制已更改或无法核实，未发送。请返回开始整理重新选择。</p>`,
              );
              return;
            }
          }
          const key = JSON.stringify(request);
          if (pending !== key) {
            pending = key;
            lastId = Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) =>
              x.toString(16).padStart(2, "0"),
            ).join("");
          }
          const r = await send("run", { ...request, request_id: lastId });
          if (!valid()) return;
          if (!r?.id) throw new Error();
          pending = preview = undefined;
          const res = await send("get", { id: r.id });
          if (valid() && res?.id !== r.id) throw new Error();
          if (valid()) detail(res);
          break;
        }
        case "job":
        case "poll":
        case "cancel": {
          const j = await send(cmd === "cancel" ? "cancel" : "get", { id: data.job || ident });
          if (valid() && j?.id !== (data.job || ident)) throw new Error();
          if (valid()) detail(j, cmd === "job");
          break;
        }
        case "review": {
          const n = current.notes[Number(data.source) - 1];
          await refresh();
          if (!valid()) return;
          const now = noteFor(n.id);
          if (!now || now.revision !== n.revision || now.status !== "draft" || !pickable(now))
            throw new Error("草稿已更新，请重新检查。");
          if (now.record && commands.reviews) commands.reviews(n.id);
          else edit(n.id);
          break;
        }
        case "link":
        case "apply":
        case "undo": {
          const slot = Number(data.slot);
          const f = current.findings?.[slot];
          const change = (current.changes || []).find((c) => c.slot === slot);
          if (current.goal === "question" || (cmd === "link" && (!canLink(f) || change))) return;
          const msg =
            cmd === "link"
              ? `在「${current.notes[f.source - 1].title}」与「${f.target.title}」之间建立双向关联？两条记忆都将显示对方。`
              : cmd === "undo" && change.action === "link"
                ? "撤销本次建立的双向关联？两条记忆都会保留。"
                : cmd === "undo"
                  ? change.action === "draft"
                    ? "撤销保存？本次新建的草稿会归档。"
                    : "撤销归档？原记录会恢复为私人草稿。"
                  : f.op === "draft"
                    ? `将“${f.proposal.title}”存为私人草稿？复核前不会进入召回。`
                    : `归档草稿“${current.notes[f.source - 1].title}”？已生效的记录保持不变。`;
          if (!confirm(msg)) return;
          const j = await send(cmd, { id: ident, slot });
          if (!valid()) return;
          if (j?.id !== ident) throw new Error();
          detail(j, false);
          await refresh();
          break;
        }
      }
    } catch (e) {
      if (!valid()) return;
      if (cmd === "job" && !current && !history)
        paint(`${tabs(-1)}<p class="ag-empty">此任务无法打开，请查看当前空间的任务记录。</p>`);
      if (cmd === "init") paint(`<div class="ag-empty">${button("init", "重新读取", "RotateCcw")}</div>`);
      if (
        preview ||
        ["local", "send", "link", "apply", "undo", "cancel", "poll", "all", "review"].includes(
          cmd,
        )
      ) {
        preview = undefined;
        paint(`${tabs(-1)}<p class="ag-empty">请在任务记录核对最新状态，避免重复操作。</p>`);
      }
      mainErr().textContent =
        e.status === 409
          ? "记录或授权已变化，请重新选择。"
          : e.status || e.message?.startsWith("预览不完整") || e.message?.startsWith("草稿已更新")
            ? e.message
            : cmd === "preview"
              ? "未能生成预览，尚未发送。请检查连接后重试。"
              : "暂时无法确认结果，请重新读取。";
      mainErr().scrollIntoView({ block: "nearest" });
    } finally {
      if (valid()) {
        lock(false);
        busy = false;
        if ($a("#agentCount")) updateSelection();
        if (
          cmd !== "poll" &&
          root.contains(previousFocus) &&
          !previousFocus.disabled &&
          !mainErr().textContent
        )
          previousFocus.focus({ preventScroll: true });
      }
    }
  }
  root.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-agent]");
    if (b && !b.disabled) dispatch(b.dataset.agent, b.dataset);
  });
  root.addEventListener("input", (e) => {
    if (e.target.id !== "agentQuery" || busy) return;
    query = e.target.value;
    limit = 60;
    options();
    $a("#agentOptions").scrollTop = 0;
  });
  root.addEventListener("change", (e) => {
    if (e.target.name === "agentMode" && !busy) {
      mode = e.target.value;
      updateMode();
      updateSelection();
      return;
    }
    const id = e.target.dataset.note;
    if (!id || busy) return;
    const note = noteFor(id);
    if (e.target.checked && note && selection.size < 8) selection.set(id, note.revision);
    else selection.delete(id);
    updateSelection();
  });
  if (typeof jobId === "string" && jobId) dispatch("job", { job: jobId });
  else dispatch("init");
}
