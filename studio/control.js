"use strict";
// This console owns one workspace and one login. Never reuse a preview across either boundary.
window.agentConsole = function (initial = "", startSection = "ask") {
  const { user, project } = store,
    initialVersion = store.version,
    session = token;
  const route = Object.hasOwn(workspace.consoleRoutes, startSection) ? workspace.consoleRoutes[startSection] : "assistant";
  const panel = window.recallSettings.panel(route);
  const section = panel ? "jobs" : route === "assistant" ? "ask" : startSection;
  const usesPolicy = section === "jobs" || section === "privacy";
  const types = { incremental: "增量提炼", projects: "项目进展", deep: "深度复查", weekly: "偏好与关系" };
  const routes = { local: "仅本地", flash: "仅 Flash", astra: "仅 Astra", progressive: "逐级分析" };
  const channels = { flash: "DeepSeek Flash", astra: "OpenAI Astra" };
  const periods = {
    15: "每 15 分钟",
    30: "每 30 分钟",
    60: "每小时",
    120: "每 2 小时",
    360: "每 6 小时",
    720: "每 12 小时",
    1440: "每天 02:00",
    10080: "每周一 02:00",
  };
  const periodsFor = { incremental: 15, projects: 60, deep: 1440, weekly: 10080 };
  const mine = usesPolicy ? [] : store.notes.filter(
    (n) => n.owner === user && n.scope === "private" && n.status !== "archived",
  );
  const topics = section !== "ask" ? [] : [
    ...new Set(mine.filter((n) => n.record).map((n) => JSON.stringify([n.record.topic, n.record.branch]))),
  ].map((s) => JSON.parse(s));
  const format = (n) => Number(n).toLocaleString("zh-CN");
  const time = (s) =>
    new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).format(new Date(s * 1000));
  const button = (key, label, icon = "", more = "") =>
    `<button type="button" data-ac="${key}" ${more}>${icon ? I(icon) : ""}${esc(label)}</button>`;
  const choice = (data, selected) =>
    Object.entries(data)
      .map(
        ([k, v]) =>
          `<option value="${esc(k)}" ${String(selected) === k ? "selected" : ""}>${esc(v)}</option>`,
      )
      .join("");
  const picker = (name, title, options, selected) =>
    `<label>${esc(title)}<select name="${name}">${choice(options, selected)}</select></label>`;
  const badge = (txt, cls = "") => `<span class="ac-badge ${cls}">${esc(txt)}</span>`;
  const heading = (title, hint) => `<div class="ac-intro"><h3>${esc(title)}</h3><p>${esc(hint)}</p></div>`;
  let grant,
    state,
    automation,
    serial = 0,
    input = initial,
    group = "",
    result,
    plan,
    filter = "",
    busy = false,
    selected = new Set();
  workspace.mount(route, "选择原文提问",
    '<div id="agentConsole"><p role="status">正在读取当前空间…</p></div>',
  );
  const root = $("#agentConsole"),
    find = (s) => root.querySelector(s);
  const valid = (gen = serial) =>
    gen === serial &&
    root.isConnected &&
    store?.user === user &&
    store?.project === project &&
    session === token;
  const send = (op, args = {}, gen = serial) => api("studio/agent", { op, ...args }, "POST", () => valid(gen));
  const error = (text) => {
    const el = find(".ac-error");
    if (el) {
      el.textContent = text;
      if (text) el.scrollIntoView({ block: "nearest" });
    }
  };
  const locked = (n) => state.local_only.includes(n.id);
  const allowed = () =>
    Object.fromEntries(
      Object.entries(routes).filter(
        ([k]) =>
          k === "local" ||
          (k === "progressive" ? state.providers.flash && state.providers.astra : state.providers[k]),
      ),
    );
  const targets = (data) =>
    data.providers
      .map(
        (m) =>
          `<div class="ac-target">${I("Cloud")}<div><b>${esc(m.model)}</b><small>${esc(m.host)}</small></div></div>`,
      )
      .join("");
  async function load() {
    const generation = ++serial;
    const live = () => valid(generation);
    try {
      const [value, policy, learning] = await Promise.all([
        section === "privacy" ? null : send("overview"),
        usesPolicy ? window.recallAutomation?.optional(live) : null,
        section === "jobs" ? learningSettings(live) : null,
      ]);
      if (!live()) return;
      state = value;
      automation = policy;
      if (automation && section === "jobs") automation.learningSettings = learning;
      render();
      return true;
    } catch (e) {
      if (live()) root.innerHTML = `<p role="alert">${esc(e?.status === 403 ?
        "当前身份无权读取设置。" : "暂时无法读取当前空间，请重试。")}</p>${button("refresh", "重新读取", "RotateCcw")}`;
    }
  }
  // A lost receipt must never cause a second mutation. Refresh the server's
  // view before offering any more edits, including when the version changed.
  async function save(op, fields, accepts) {
    try {
      const value = await send(op, fields);
      if (!valid()) return;
      if (accepts(value)) return value;
    } catch (e) {
      if (!valid()) return;
      if (e?.status && e.status < 500 && ![408, 409].includes(e.status)) throw e;
    }
    if (await load()) error("未能确认提交结果。已重新读取当前设置，请核对后再操作。");
  }
  async function learningSettings(live) {
    try {
      return await window.recallLearning?.settings?.(live) ?? null;
    } catch {
      return null;
    }
  }
  function chrome() {
    const back = section === "ask" ? `<div class="ac-meta">
        <button type="button" data-cmd="route chat">${I("ArrowLeft")}记忆问答</button>
        ${button("curator", "整理与审核", "Layers")}</div>` :
      section === "private" ? `<div class="ac-meta"><button type="button" data-cmd="route privacy">${I("ArrowLeft")}隐私与例外</button>
        ${button("refresh", "刷新", "RotateCcw")}</div>` :
      panel ? `<div class="ac-meta"><button type="button" data-cmd="route settings">${I("ArrowLeft")}自动记忆</button></div>` : "";
    root.innerHTML = `${back}
    <div class="ac-error" role="alert"></div><div class="ac-main"></div>`;
  }
  function render() {
    if (!valid()) return;
    const open = Array.from(root.querySelectorAll("details[id][open]"), node => node.id);
    const top = $("#page").scrollTop;
    const first = !find(".ac-main");
    chrome();
    find(".ac-main").innerHTML = { ask: askView, jobs: jobsView, privacy: privacyView, private: privateView }[
      section
    ]();
    if (state?.config_error) error("云端绑定校验失败，请检查 EternityX 服务器上的加密配置。本地功能仍可用。");
    if (section === "ask" && result) showResults();
    if (section === "private") privacyRows();
    if (section==="jobs" && panel) {
      const pageId=["settingsMaintenance","settingsPlans"].includes(panel) ? "settingsAdvanced" : panel;
      for (const node of root.querySelectorAll(".au-controls > section, .ac-col > .settings-row")) {
        if (node.id!==pageId && !(pageId==="settingsWriting" && node.matches(".settings-global"))) node.remove();
      }
      const content=find(".au-controls");
      if (content && pageId!=="settingsWriting" && !automation?.settings_version) {
        find(".au-controls > [role=status]").textContent="无法核对设置版本，请刷新后再修改。";
      }
      if (content && !find("#"+pageId)) {
        const p=document.createElement("p");
        p.textContent="当前空间未提供此设置。";
        content.append(p);
      }
    }
    for (const node of root.querySelectorAll("details[id]")) node.open=open.includes(node.id);
    $("#page").scrollTop = top;
    if (first && ["plans","maintenance"].includes(route)) find("#"+panel)?.scrollIntoView({block:"nearest"});
  }
  function askView() {
    const opts = Object.fromEntries(topics.map(([t, b], i) => [String(i), t + " · " + (b || "未指定分支")]));
    const scope = topics.length
      ? `<label class="ac-scope"><span>检索范围</span><select name="scope"><option value="">当前项目</option>${choice(opts, group)}</select></label>`
      : `<span class="ac-light">${I("ShieldCheck")}仅在本地检索</span>`;
    return `<div class="ac-ask">
      <div class="ac-hero"><span>${I("BrainCircuit")}</span>${heading("想核对哪件事？", "先查本地记忆和项目证据。只有你选中的私人材料，才可以继续交给模型。")}</div>
      <form id="ac-query">
        <textarea name="query" required minlength="2" maxlength="400" aria-label="向记忆管家提问" rows="2" placeholder="例如，导出功能已经上线了吗？有验收记录吗？">${esc(input)}</textarea>
        <div class="ac-between">${scope}<button class="primary" type="submit">${I("Search")}查找依据</button></div>
      </form>
      <div id="ac-result" aria-live="polite"></div>
      ${
        result
          ? ""
          : `<div class="ac-samples"><p>用最近的记忆试试</p>${
              mine
                .filter((n) => n.status === "active")
                .slice(0, 3)
                .map((n) => button("sample", n.title, "ArrowUpRight", `data-id="${esc(n.id)}"`))
                .join("") || "<small>这个项目还没有生效的私人记忆。可先提交一条记录。</small>"
            }</div>`
      }
      </div>
      ${
        result
          ? ""
          : `<div class="ac-flow" aria-label="处理路径">
      <div title="${esc(store.model)}">${I("Cpu")}<b>本地检索</b><small>${esc(store.model.startsWith("bge-small-zh-v1.5") ? "BGE Small 中文" : store.model)} · ${format(store.dimensions)} 维</small></div>
        ${Object.keys(channels)
          .map(
            (k) =>
              `<div>${I(k === "flash" ? "Sparkles" : "Cloud")}<b>${channels[k]}</b><small>${state.providers[k] ? (k === "flash" ? "日常提炼" : "复杂问题复查") : "未配置"}</small></div>`,
          )
          .join("")}
      </div>`
      }`;
  }
  function showResults() {
    const sources = result.sources;
    const cloud = Object.fromEntries(Object.entries(allowed()).filter(([k]) => k !== "local"));
    const eligible = (s) =>
      s.scope === "private" && !locked(s) && mine.some((n) => n.id === s.id && n.revision === s.revision);
    for (const i of selected) if (!eligible(sources[i])) selected.delete(i);
    find("#ac-result").innerHTML = `<div class="ac-response">
        <div class="ac-between"><strong>${I("ScanLine")}本地查证</strong>${badge(result.needs_review ? "还需核对" : "找到依据", result.needs_review ? "ac-warn" : "ac-ok")}</div>
        <p>${esc(result.answer)}</p><small>${result.steps.map(esc).join("　→　")}</small></div>
        ${
          sources.length
            ? `<h4>来源 · ${sources.length}</h4>
        <div class="ac-sources">${sources
          .map(
            (s, i) => `<div>
           <label><input data-src="${i}" type="checkbox" ${eligible(s) ? "" : "disabled"} ${selected.has(i) ? "checked" : ""}>
           <span><b>[${i + 1}] ${esc(s.title)}</b><small>${esc([s.client, "v" + s.revision, s.topic, s.branch, eligible(s) ? "可选中" : s.scope === "shared" ? "共享 · 仅查阅" : "仅本地"].filter(Boolean).join(" · "))}</small></span></label>
           ${button("view", "查看", "Eye", `data-id="${esc(s.id)}"`)}</div>`,
          )
          .join("")}</div>`
            : ""
        }
        ${
          sources.some(eligible) && Object.keys(cloud).length
            ? `<form id="ac-cloud">
          <p>选中同一主题和分支的来源，预览问题及完整原文后再授权。</p>
          <div class="ac-between">${picker("mode", "进一步分析", cloud, "progressive")}<button class="primary" id="ac-prepare" type="submit" ${selected.size ? "" : "disabled"}>${I("Cloud")}预览发送</button></div>
        </form>`
            : ""
        }`;
  }
  function previewQuestion(data) {
    const content = JSON.parse(data.text);
    find(".ac-main").innerHTML = `<div class="ac-review">
      ${button("back", "返回核对", "ArrowLeft")}
      ${heading("确认这次发送", "只发送以下问题、标题与正文。逐级分析可能依次调用两家模型，每家最多一次。")}
      <div class="ac-grid">${targets(data)}</div>
      <p class="ac-quote">${esc(content.question)}</p>
      ${content.sources.map((s) => `<div class="ac-read"><b>${s.source}. ${esc(s.title)}</b><p>${esc(s.body)}</p></div>`).join("")}
      <details><summary>查看实际提示词和发送文本</summary><pre>${esc(data.system)}\n\n${esc(data.text)}</pre></details>
      <p class="ac-light">不会向云端提供记忆库访问权。服务商按各自政策处理数据，结果只供核对。</p>
      <div class="ac-end">${button("send", "仅授权本次并提问", "ArrowRight", 'class="primary"')}</div></div>`;
    $("#page").scrollTop = 0;
  }
  function settingsEditor(extra = {}) {
    const ui = window.recallAutomation;
    const renderSettings = section === "privacy" ? ui?.privacyView : ui?.settingsView;
    if (automation && ui?.privacyView && renderSettings) return renderSettings(automation, extra);
    const fallback = automation && ui?.modeBar ? ui.modeBar(automation) + (section === "jobs" ? ui.settingsView(automation) : "") :
      `<div role="status">暂时无法读取当前空间的整理设置。${button("refresh","重新读取","RotateCcw")}</div>`;
    if (section !== "jobs") return fallback;
    return fallback + window.recallSettings.row("settingsLimits","模型与预算","",extra.limits) +
      window.recallSettings.row("settingsAdvanced","高级设置","",extra.maintenance + extra.plans);
  }
  function privacyView() {
    return `${settingsEditor()}${window.recallSettings.privacyLinks(automation)}`;
  }
  function jobsView() {
    if (!panel && automation) return settingsEditor({overview:true,unlimited:state?.limits?.unlimited});
    const paused = automation?.mode === "paused";
    const maintenance = typeof state?.watch === "boolean" ? `
      <section class="mg-part" id="settingsMaintenance"><h3>本地维护</h3>
        <div class="ac-line"><div><b>自动检查新草稿</b>
          <small>${paused ? "后台整理已暂停，当前不会执行。" : "只在本地检查新建的私人草稿。"}</small></div>
          ${button("watch", state.watch ? "已开启" : "已关闭", "", `role="switch" aria-label="本地自动检查新草稿" aria-checked="${state.watch}"`)}
        </div></section>` : "";
    const limits = state?.providers && Object.keys(channels).every(k => state.limits?.[k] && state.budgets?.[k] && state.usage?.[k]?.by_day)
      ? limitsView() : `<p role="status">暂时无法读取用量与预算。${button("refresh","重新读取","RotateCcw")}</p>`;
    const plans = `<section class="mg-part" id="settingsPlans"><h3>旧版客户端计划</h3>${plansView()}</section>`;
    return `<div class="ac-col">${settingsEditor({limits,maintenance,plans,unlimited:state?.limits?.unlimited})}</div>`;
  }
  function plansView() {
    if (!Array.isArray(state?.plans))
      return `<p role="status">暂时无法读取客户端计划。${button("refresh","重新读取","RotateCcw")}</p>`;
    const replaced = automation && automation.mode !== "legacy";
    const devices = window.recallDevices;
    const writers = {};
    for (const group of devices.groups(store.clients.filter(c => c.private && c.access === "write"))) {
      for (const app of group.apps) for (const {c} of app.connections) {
        writers[c.id] = [(group.verified || group.declared) && group.name, (group.verified || group.declared) && app.name,
          devices.agent(c) || (group.name!==c.client && c.client),
          "尾号 " + c.id.slice(-6)].filter(Boolean).join(" · ");
      }
    }
    return `<div class="ac-col">
      <p class="ac-light">${replaced ? "全局模式已停用旧版客户端计划。原配置仍可查看或移除。" :
        "旧版计划按客户端处理新增私人记录。"}</p>
      ${
        state.plans.length
          ? `<div class="ac-active"><h4>${replaced ? "已停用的计划" : "已设置的计划"}</h4>${state.plans
              .map(
                (p) => `<div class="ac-line">
        <div><span class="ac-pair"><b>${types[p.kind]}</b>${badge(replaced ? "已停用" : p.authorized ? routes[p.mode] : "授权已失效", !replaced && p.authorized ? "ac-ok" : "ac-warn")}</span>
        <small>${esc(writers[p.client] || "原客户端")} · ${periods[p.minutes]}${replaced ? "" : " · 下次 " + time(p.due)}</small>
        <small>待处理 ${p.pending} 条 · 已生成 ${p.runs} 项任务 · 跳过 ${p.skipped} 条</small></div>
        ${button("disable", replaced ? "移除" : "停止", "", `data-id="${p.id}"`)}</div>`,
              )
              .join("")}</div>`
          : ""
      }
      ${!automation ? '<p class="ac-light">当前整理模式未确认，请重新读取后再新增计划。</p>' :
        replaced ? "" : `<div class="ac-new"><h4>添加增量计划</h4>
      ${
        Object.keys(writers).length
          ? `<form id="ac-schedule">
        <div class="ac-grid">
          ${picker("kind", "任务", types, "incremental")}
          ${picker("client", "从哪个客户端接收", writers)}
          ${picker("mode", "处理模式", allowed(), "local")}
          ${picker("minutes", "频率 · 北京时间", periods, 15)}
        </div>
        <div class="ac-between"><small>仅处理授权后由该凭证新建的私人记录，包括草稿和生效记忆。</small>
        <button type="submit" class="primary">核对范围${I("ArrowRight")}</button></div>
      </form>`
          : `<p>先接入一个有私人读写权限的客户端，才能为它安排后台任务。</p>${button("clients", "接入客户端", "Cable", 'class="ac-secondary"')}`
      }</div>
      <p class="ac-light">产出只供复核。计划只接收新记录，不会扫描旧资料或自动修改原文。停止后会清除未处理项，已发出的请求无法撤回。</p>`}
      </div>`;
  }
  function previewPlan(data) {
    const remote = data.providers.length > 0;
    find(".ac-main").innerHTML = `<div class="ac-review">
      ${button("back", "返回修改", "ArrowLeft")}
      ${heading("授权后台整理", data.goal)}
      <div class="ac-info">
        <p>${esc(project)} · ${esc(data.client)} · 凭证尾号 ${esc(plan.client.slice(-6))}</p>
        <p>${types[plan.kind]} · ${periods[plan.minutes]} · ${routes[plan.mode]}</p>
        <p>第一次检查预计在北京时间 ${time(data.next_due)}。</p>
      </div>
      <div class="ac-grid">${targets(data)}</div>
      <div class="ac-read">
      <b>${remote ? "持续联网授权" : "只在本机执行"}</b>
      <p>从现在开始，接收这个客户端在当前空间新建的私人记忆和草稿。${plan.kind === "projects" ? "仅限项目档案。" : ""}旧记录和后续修改不参与。</p>
      <p>${remote ? "允许在后台把符合条件的标题与正文自动发往上方服务，不再逐次询问。每组最多 8 条、2,000 字。敏感信息检测可能遗漏，私密内容请使用仅本地模式。" : "不会调用云端模型。"}</p>
      <p>已标为仅本地的记录不会进入云端。没有新记录时跳过本轮。删除客户端或停止计划后授权失效。</p>
      </div>
      <form id="ac-enable"><label class="ac-tick"><input type="checkbox" required name="accept">${remote ? "我同意在停止前，按上述范围持续发送新记录并消耗预算。" : "我同意在后台检查这些新记录。"}</label>
      <div class="ac-end"><button class="primary" type="submit">启用计划</button></div></form>
      </div>`;
    $("#page").scrollTop = 0;
  }
  const numeric = (label, key, value, min, max, step = 1, optional = false) =>
    `<label>${label}<input type="number" inputmode="${optional ? "decimal" : "numeric"}" name="${key}" value="${esc(value)}" min="${min}" max="${max}" step="${step}" ${optional ? 'placeholder="未设置"' : "required"}></label>`;
  function usageCard(k) {
    const { budgets, usage, limits, providers } = state,
      u = usage[k],
      b = budgets[k],
      r = limits[k];
    const high = Math.max(1, ...Object.values(u.by_day));
    const done = u.ok + u.errors;
    return `<section class="ac-usage" data-provider="${k}">
      <div class="ac-between"><strong>${channels[k]}</strong>${badge(providers[k] ? "已绑定" : "未配置", providers[k] ? "ac-ok" : "")}</div>
      <small>${esc(providers[k]?.host || "本机未启用")}</small>
      <div class="ac-count">${format(b.tokens)} <small>Token / 今日</small></div>
      ${limits.unlimited ? "" : `<div class="ac-track"><span style="width:${Math.min(100, (100 * (b.tokens + b.reserved)) / Math.max(1, b.token_limit))}%"></span></div>`}
      <p>已调用 ${format(b.calls)}${limits.unlimited ? " 次 · 每日不限额" : " / "+format(b.call_limit)+" 次"} · 预留 ${format(b.reserved)} Token</p>
      <div class="ac-bars" role="img" aria-label="近七天每天实际用量，${Object.entries(u.by_day)
        .map(([d, v]) => d + " 用量 " + v)
        .join("，")}">
        ${Object.entries(u.by_day)
          .map(
            ([d, v]) =>
              `<div title="${d} · ${format(v)} Token"><i style="height:${v ? Math.max(3, (v / high) * 48) : 2}px"></i><span>${d.slice(5).replace("-", "/")}</span></div>`,
          )
          .join("")}
      </div>
      <dl><div><dt>近 7 天调用</dt><dd>${format(u.calls)} 次 · ${done ? "成功 " + Math.round((100 * u.ok) / done) + "%" : "尚无已结算请求"}</dd></div>
      <div><dt>输入 / 输出</dt><dd>${format(u.inputs)} / ${format(u.outputs)}</dd></div>
      <div><dt>预估费用</dt><dd>${u.estimated_usd === null ? "待填写单价" : "$" + u.estimated_usd.toFixed(6)}</dd></div></dl>
      ${u.missing ? `<p>${format(u.missing)} 次用量待确认，未计入费用。</p>` : ""}
      <div class="ac-grid">
        ${numeric("每日次数", k + "Calls", r.calls, 0, 500)}${numeric("每日 Token", k + "Tokens", r.tokens, 0, 5000000)}
        ${numeric("输入单价", k + "In", r.input_rate, 0, 10000, "any", true)}${numeric("输出单价", k + "Out", r.output_rate, 0, 10000, "any", true)}
      </div></section>`;
  }
  function limitsView() {
    const unrestricted = state.limits.unlimited === true;
    const usage = ["astra","flash"].map(k => `${k === "astra" ? "Astra" : "Flash"} ${Number.isFinite(state.budgets[k].calls) ? format(state.budgets[k].calls) + " 次" : "未知"}`).join(" · ");
    return `<form id="ac-limits">
    ${typeof state.limits.unlimited==="boolean"?`<div class="ac-between"><label class="ac-quota"><input type="checkbox" name="unlimited" ${unrestricted?"checked":""}>每日不限额</label>
      <small>今日调用 · ${usage}</small></div>
    <p class="ac-light">同时适用于 SOTA 和 Flash。不限额时仍按实际调用计费，单次调用轮数限制保留。</p>`:""}
    <section id="settingsRates"><h3>用量明细、单价与分模型限额</h3>
    <div class="ac-col">
    <p class="ac-light">用量按北京时间零点重置。启用限额时，次数或 Token 设为 0 会阻止该模型的新请求。</p>
    <div class="ac-grid ac-cards">${Object.keys(channels).map(usageCard).join("")}</div>
    <p class="ac-light">单价单位为美元 / 百万 Token。按当前单价和近 7 天已返回的用量估算，未区分缓存和折扣。实际费用以供应商账单为准。</p>
    <div class="ac-grid">${numeric("单次任务 Token 上限", "task", state.limits.task_tokens, 0, 50000)}${picker("rounds", "单次最多调用", { 1: "1 次 · 不继续升级", 2: "2 次 · 可调查一次", 3: "3 次 · 可调查两次", 4: "4 次 · 可调查三次" }, state.limits.rounds)}</div>
    <small>后台任务也受限额约束。发送前按最大用量预留，未返回用量时保留当日额度。</small></div></section>
    <div class="ac-between"><small class="ac-ok" role="status"></small><button type="submit" class="primary">保存预算</button></div>
    </form>`;
  }
  function privateView() {
    return `<div class="ac-col">${heading("仅本地", "给指定记忆添加保护，手动提问和后台任务都不能把它发往云端。修改后保护依旧有效。")}
      <input type="search" id="ac-filter" aria-label="筛选本地保护" placeholder="按标题或客户端查找" autocomplete="off" value="${esc(filter)}">
      <div id="ac-privacy-rows"></div></div>`;
  }
  let amount = 50;
  function privacyRows() {
    const items = mine.filter((n) => (n.title + " " + n.client).toLowerCase().includes(filter.toLowerCase()));
    find("#ac-privacy-rows").innerHTML =
      `<div class="ac-light">已保护 ${mine.filter(locked).length} 条 · 当前匹配 ${items.length} 条</div>` +
      items
        .slice(0, amount)
        .map(
          (n) => `<div class="ac-line">
      <div><b>${esc(n.title)}</b><small>${esc(n.client)} · ${statuses[n.status]} · v${n.revision}</small></div>
      ${button("protect", locked(n) ? "仅本地" : "添加保护", locked(n) ? "LockKeyhole" : "ShieldCheck", `aria-pressed="${locked(n)}" data-id="${n.id}"`)}</div>`,
        )
        .join("") +
      (items.length > amount ? button("more", "再显示 50 条", "Plus") : "");
  }
  async function action(fn) {
    if (busy || !valid()) return;
    busy = true;
    const gen = serial;
    error("");
    root.setAttribute("aria-busy", "true");
    try {
      await fn();
    } catch (e) {
      if (valid(gen)) {
        find("#ac-result [role=status]")?.remove();
        error(
          {
            invalid_ask: "请检查提问，避免输入敏感信息。",
            ask_unavailable: "本地检索暂时不可用，请稍后重试。",
            unauthorized: "当前身份无权查询这些记录。",
          }[e?.message] ||
            e?.message ||
            "本次操作未完成，请刷新后重试。",
        );
      }
    } finally {
      busy = false;
      root.removeAttribute("aria-busy");
    }
  }
  root.addEventListener("toggle", e => {
    const box = e.target;
    if (!valid() || !box.isConnected) return;
    if (box.matches("details[data-reference]")) window.recallAutomation.inspectReference(automation, box);
    if (box.matches(".au-destinations") && !box.open)
      box.querySelectorAll("[data-reference]").forEach(item => { item.open = false; });
  }, true);
  async function gateway(button) {
    const gen=serial, active=()=>valid(gen) && button.isConnected;
    const op=button.dataset.gateway, id=button.dataset.ref;
    const send=(body,live=active)=>api("studio/model-gateway",body,"POST",live);
    const reload=async message=>{
      const fresh=await window.recallAutomation.read(active);
      if (!active()) return;
      fresh.learningSettings=automation.learningSettings;
      automation=fresh;
      render();
      const notice=find(".mg-panel [role=status]");
      if (notice) { notice.textContent=message; notice.focus(); }
    };
    if (op==="remove" || op==="logout") {
      if (!confirm(op==="remove"?"从当前空间移除此模型连接？":"退出此 ChatGPT 账号？使用此账号的角色会暂停调用，直到重新登录或切换模型。")) return;
      const r=await send(op==="remove"?{op,slot:id}:{op,account:id});
      if (active()) await reload(op==="remove"?"已移除连接。":r.revoked?"已退出 ChatGPT。":"已在本机退出，远端撤销未确认。请到 ChatGPT 设置检查授权。");
      return;
    }
    const oauth=op!=="api";
    let account=id, receipt="", attempt="", seq=0, timer, linked=false;
    const remote=!["localhost","127.0.0.1","[::1]"].includes(location.hostname);
    popup(oauth?"连接 ChatGPT":"接入 API",`<div class="mg-editor">
      ${op==="login"?`<div class="mg-auth">
        <p>授权后，所选模型的调用会使用你的 ChatGPT 套餐或余额。此操作不会切换 EternityX 账号。</p>
        <label>EternityX 服务运行在哪里？
          <select id="mg-location">
            <option value="local">这台电脑</option>
            <option value="mac" ${remote && /Mac/.test(navigator.platform) && navigator.maxTouchPoints<2?"selected":""}>另一台设备，当前使用 Mac</option>
          </select>
        </label>
        <div id="mg-help"><p>允许浏览器打开 Recall Login，授权后回到此页。</p>
          <button type="button" id="mg-download">下载 Mac 登录助手</button>
          <small>首次使用请解压，移至「应用程序」并打开一次。仅用于本人信任的自托管服务。</small>
        </div>
        <p id="mg-local">授权将通过本机浏览器完成。跨设备登录目前支持 Mac，也可以使用 API Key。</p>
        <div><button type="button" class="primary" id="mg-start">Continue with ChatGPT</button>
        <a id="mg-link" target="_blank" rel="noopener noreferrer" hidden>打开 OpenAI 授权页</a></div></div>`:""}
      <div class="mg-fields" ${op==="login"?"hidden":""}>
      ${oauth?'<p id="mg-plan">选择账号可用的模型。<a href="https://chatgpt.com/settings/usage" target="_blank" rel="noopener noreferrer">管理 ChatGPT 用量</a></p>':`
        <label>API 地址<input type="url" id="mg-base" placeholder="https://api.example.com/v1" autocomplete="off" spellcheck="false"></label>
        <label>API Key<input type="password" id="mg-key" maxlength="4096" autocomplete="off" placeholder="填写后自动拉取模型"></label>
        <label>接口协议<select id="mg-wire"><option value="flash">Chat Completions</option><option value="astra">Responses</option></select></label>`}
      <div class="mg-line"><label for="mg-model">模型</label><button type="button" id="mg-refresh">刷新列表</button></div>
      ${oauth?'<select id="mg-model"></select>':'<input list="mg-options" placeholder="选择或输入模型 ID" id="mg-model" autocomplete="off" spellcheck="false"><datalist id="mg-options"></datalist>'}
      <small>测试只发送固定 JSON 示例，可能消耗少量额度。保存后仍需单独切换角色。</small>
      <div class="mg-actions"><button type="button" id="mg-test">测试连接</button><button type="button" id="mg-save" class="primary" disabled>保存模型</button></div>
      </div><p role="status" aria-live="polite"></p></div>`);
    const box=modal.querySelector(".mg-editor"), q=s=>box.querySelector(s);
    const live=()=>active() && modal.open && box.isConnected;
    const base=q("#mg-base"), key=q("#mg-key"), model=q("#mg-model"), save=q("#mg-save"), test=q("#mg-test");
    const status=msg=>{q("[role=status]").textContent=msg;};
    const payload=()=>oauth?{account}:{base:base.value.trim(),key:key.value.trim(),wire:q("#mg-wire").value};
    const reset=()=>{seq++;receipt=""; save.disabled=true;test.disabled=false;status("");};
    const finish=async message=>{linked=false;box.remove();modal.close();await reload(message);};
    modal.addEventListener("close",()=>{
      clearTimeout(timer);
      if (key) key.value="";
      if (attempt && active()) send({op:"cancel",attempt}).catch(()=>{});
      if (linked && active()) reload("已连接 ChatGPT，可继续选择模型。").catch(()=>error("请刷新设置。"));
      box.remove();
    },{once:true});
    async function run(op) {
      const turn=++seq, current=()=>live() && turn===seq;
      clearTimeout(timer);
      try {
        if(op==="login" || op==="poll") {
          const a=q("#mg-link");
          q("#mg-start").disabled=true;
          status("正在等待 ChatGPT 授权，关闭此窗口可取消。");
          const locationField=q("#mg-location"), companion=locationField.value==="mac";
          locationField.disabled=true;
          const r=await send({op,attempt,account,companion},current);
          if(!current()) return;
          if(op==="login"){
            attempt=r.attempt;
            if (companion) {
              if (!/^[A-Za-z0-9_-]{43}$/.test(r.ticket||"")) throw Error("登录请求无效。");
              a.href="recall-chatgpt://login/"+r.ticket;
              a.removeAttribute("target");
              a.textContent="打开 Recall Login";
            } else {
              const url=new URL(r.url);
              if(url.origin!=="https://auth.openai.com" || url.pathname!=="/api/accounts/authorize") throw Error("授权地址异常。");
              a.href=url.href;
            }
            a.hidden=false;a.click();
          }
          if (r.launching) status("正在等待 Mac 登录助手。若未自动启动，请点击「打开 Recall Login」。");
          if (r.waiting && !r.launching && companion) a.hidden=true;
          if(op==="login" || r.waiting) {timer=setTimeout(()=>run("poll"),1500);return;}
          linked=true;account=r.account;attempt="";
          q(".mg-auth").remove();q(".mg-fields").hidden=false;
          if(r.welcome) q("#mg-plan").prepend("已连接。使用此模型的任务将消耗 ChatGPT 套餐或余额。");
          return run("list");
        }
        if(op!=="list" && !model.value.trim()) throw Error("请先选择模型。");
        status({test:"正在发送测试请求…",list:"正在获取模型…",save:"正在保存…"}[op]);
        save.disabled=true;
        test.disabled=op!=="list";
        const r=await send({...payload(),op,model:model.value.trim(),receipt},current);
        if(!current()) return;
        if(op==="list"){
          const options=oauth?model:q("#mg-options");
          options.replaceChildren(...r.models.map(m=>new Option(m.label,m.id)));
          if(!model.value && r.models.length) model.value=r.models[0].id;
          status(r.models.length?"可用模型 "+r.models.length+" 个":oauth?"该账号暂无可用模型。":"没有可列出的模型，可手动输入 ID。");
        } else if(op==="test"){
          receipt=r.receipt;save.disabled=false;status("测试通过 · "+r.model);
        } else {
          if(key) key.value="";
          await finish(r.duplicate?"此连接已存在，未重复添加。":"已保存。请在下方选择 Flash 或 SOTA 模型并保存角色。");
        }
      } catch(e){
        if(current()){
          status((e.message||"请求未完成。")+(op==="list"&&!oauth?" 可手动输入模型 ID。":""));
          if(q("#mg-start")) {q("#mg-start").disabled=false;q("#mg-location").disabled=false;q("#mg-link").hidden=true;
            if(attempt) send({op:"cancel",attempt}).catch(()=>{});
            attempt="";}
        } else if(active() && op==="save") error("请刷新设置核对保存结果。");
      } finally { if(current()) test.disabled=false; }
    }
    model.oninput=reset;
    q("#mg-refresh").onclick=()=>run("list");
    test.onclick=()=>run("test");save.onclick=()=>run("save");
    if(!oauth) {
      q("#mg-wire").onchange=reset;
      base.oninput=()=>{key.value="";model.value="";q("#mg-options").replaceChildren();clearTimeout(timer);reset();};
      key.oninput=e=>{
        reset();clearTimeout(timer);model.value="";q("#mg-options").replaceChildren();
        if (e.inputType==="insertFromPaste" && base.value && key.value) timer=setTimeout(()=>run("list"),350);
      };
      key.onchange=()=>{if(base.value && key.value && !q("#mg-options").childElementCount && !receipt) run("list");};

      key.onkeydown=e=>{if(e.key==="Enter") run("list");};
    } else if(op==="login") {
      const field=q("#mg-location");
      field.onchange=()=>{
        q("#mg-help").hidden=field.value!=="mac";
        q("#mg-local").hidden=field.value!=="local";
      };
      field.onchange();
      q("#mg-download").onclick=async ()=>{
        try {
          const response=await fetch(studioPath("studio/chatgpt-helper"),{
            headers:sessionHeaders(token),cache:"no-store",signal:AbortSignal.timeout(20000)
          });
          if (!response.ok || response.headers.get("content-type")!=="application/zip") throw Error();
          const blob=await response.blob();
          if (!live()) return;
          const a=document.createElement("a");
          a.href=URL.createObjectURL(blob);a.download="RecallLogin.zip";a.click();
          setTimeout(()=>URL.revokeObjectURL(a.href),30000);
        } catch {
          if (live()) status("此服务暂时无法下载登录助手。请检查自托管安装包和会话。");
        }
      };
      q("#mg-start").onclick=()=>run("login");
    }
    else run("list");
  }
  function updateSetting(element) {
    action(async () => {
      const gen = serial, live = () => valid(gen) && element.isConnected && usesPolicy;
      const result = await window.recallAutomation.changeSetting(automation, element, live);
      if (!result || !live()) return;
      automation = result.data;
      if (section === "jobs" && automation && !Object.hasOwn(automation, "learningSettings"))
        automation.learningSettings = await learningSettings(live);
      if (!live()) return;
      render();
      const notice = find(".au-settings > [role=status]");
      if (!notice) return error(result.message);
      notice.textContent = result.message;
      notice.focus();
    });
  }
  function reset() {
    grant = undefined;
    const draft = plan;
    plan = undefined;
    render();
    const schedule = find("#ac-schedule");
    if (draft && schedule) {
      for (const field of ["kind","client","mode","minutes"]) schedule.elements[field].value = draft[field];
      schedule.elements.kind.focus();
    }
  }
  root.addEventListener("input", (e) => {
    const field = e.target;
    if (field.form?.id === "ac-limits") {
      find("#ac-limits [role=status]").textContent = "";
    }
    if (field.id === "ac-filter") {
      filter = field.value;
      amount = 50;
      privacyRows();
    }
    if (field.name === "kind") field.form.elements.minutes.value = periodsFor[field.value];
    if (field.form?.id === "ac-query") {
      input = field.form.elements.query.value;
      group = field.form.elements.scope?.value || "";
      if (result) {
        result = undefined;
        selected.clear();
        find("#ac-result").replaceChildren();
      }
    }
    if (field.dataset.src !== undefined) {
      const i = Number(field.dataset.src);
      if (field.checked) selected.add(i);
      else selected.delete(i);
      if (find("#ac-prepare")) find("#ac-prepare").disabled = !selected.size;
    }
  });
  root.addEventListener("click", (e) => {
    const connection = e.target.closest("button[data-gateway]");
    if (connection) return action(()=>gateway(connection));
    const setting = e.target.closest("button[data-setting]");
    if (setting) return updateSetting(setting);
    const b = e.target.closest("[data-ac]");
    if (!b || b.disabled) return;
    action(async () => {
      const { ac, id } = b.dataset;
      switch (ac) {
        case "refresh":
          grant = plan = undefined;
          await refresh(false, false, valid);
          if (!valid()) return;
          if (store.version !== initialVersion) {
            window.agentConsole(input, startSection);
            return;
          }
          await load();
          break;
        case "curator":
          window.openCurator();
          break;
        case "clients":
          commands.clients();
          break;
        case "back":
          reset();
          break;
        case "more":
          amount += 50;
          privacyRows();
          break;
        case "sample": {
          const note = mine.find((n) => n.id === id);
          const box = find("#ac-query textarea");
          box.value = note.title + " 有哪些记录？";
          box.dispatchEvent(new Event("input", { bubbles: true }));
          box.focus();
          break;
        }
        case "view":
          if (noteFor(id)) {
            jump(id);
          } else error("来源已更新，请刷新后重试。");
          break;
        case "watch": {
          const enabled = !state.watch;
          if (!enabled && !confirm(`关闭「${project}」中 ${user} 的自动草稿检查？排队和检查中的草稿任务会取消，原草稿保留。`)) return;
          const v = await save("watch", { enabled }, value => value?.watch === enabled);
          if (valid() && v) {
            state.watch = v.watch;
            b.textContent = v.watch ? "已开启" : "已关闭";
            b.setAttribute("aria-checked", String(v.watch));
          }
          break;
        }
        case "send": {
          if (!grant) return;
          const job = await send("run", grant);
          if (valid()) {
            grant = undefined;
            window.openCurator(job.id);
          }
          break;
        }
        case "disable": {
          const item = state.plans.find(p => p.id === id);
          if (!item || !confirm(`移除「${project}」中 ${user} 的${types[item.kind]}计划（凭证尾号 ${item.client.slice(-6)}）？将清除 ${item.pending} 条未处理项。已发出的请求无法撤回。`)) return;
          const result = await save("plan_disable", { id }, value => value?.disabled === true);
          if (result && valid()) await load();
          break;
        }
        case "protect": {
          const note = mine.find((n) => n.id === id);
          if (!note) return;
          const enabled = !locked(note);
          const subject = `「${project}」中的《${note.title}》（v${note.revision}）`;
          if (!confirm(enabled ? `将${subject}设为仅本地？相关的云端任务会停止，待核对和已采纳的整理建议可能失效。已发出的请求无法撤回。` :
            `解除${subject}的仅本地保护？后台可按现有授权处理这条记忆，手动发送仍需授权。`)) return;
          const next = await save("private", { note: id, revision: note.revision, enabled },
            value => Array.isArray(value?.local_only) && value.local_only.includes(id) === enabled);
          if (valid() && next) {
            state = next;
            privacyRows();
            find(`[data-id="${id}"]`)?.focus({ preventScroll: true });
          }
          break;
        }
      }
    });
  });
  root.addEventListener("submit", (e) => {
    e.preventDefault();
    const form = e.target;
    if (form.dataset.setting) return updateSetting(form);
    const data = Object.fromEntries(new FormData(form));
    action(async () => {
      if (form.id === "ac-query") {
        const prompt = data.query.trim();
        const scope = data.scope ? topics[Number(data.scope)] : null;
        if (prompt.length < 2) throw new Error("请输入至少两个字。");
        input = prompt;
        group = data.scope || "";
        selected.clear();
        find("#ac-result").innerHTML = '<p role="status">正在核对本地记录…</p>';
        const answer = await api("ask", {
          query: prompt,
          ...(scope ? { topic: scope[0], branch: scope[1] } : {}),
        });
        if (!valid()) return;
        if (
          form.elements.query.value.trim() !== prompt ||
          (form.elements.scope?.value || "") !== (data.scope || "")
        ) {
          find("#ac-result").replaceChildren();
          return;
        }
        result = answer;
        render();
        find("#ac-result").scrollIntoView({ block: "nearest" });
      }
      if (form.id === "ac-cloud") {
        const notes = [...selected]
          .sort((a, b) => a - b)
          .map((i) => {
            const { id, revision } = result.sources[i];
            return { id, revision };
          });
        const request = { goal: "question", question: input, mode: data.mode, notes };
        const v = await send("preview", request);
        if (!valid() || !form.isConnected) return;
        grant = {
          ...request,
          consent: true,
          fingerprint: v.fingerprint,
          request_id: crypto.randomUUID().replaceAll("-", ""),
        };
        previewQuestion(v);
      }
      if (form.id === "ac-schedule") {
        const details = { ...data, minutes: Number(data.minutes) };
        const v = await send("plan_preview", details);
        if (valid()) {
          plan = { ...details, fingerprint: v.fingerprint };
          previewPlan(v);
        }
      }
      if (form.id === "ac-enable" && plan && data.accept) {
        const saved = await save("plan_enable", { ...plan, consent: true }, value => !!value?.id);
        if (valid() && saved) {
          plan = undefined;
          if (await load() && valid()) {
            find("#settingsPlans").scrollIntoView({ block: "nearest" });
          }
        }
      }
      if (form.id === "ac-limits") {
        const number = (key) => (data[key] === "" ? null : Number(data[key]));
        const limit = (k) => ({
          calls: number(k + "Calls"),
          tokens: number(k + "Tokens"),
          input_rate: number(k + "In"),
          output_rate: number(k + "Out"),
        });
        const limits = {
          ...(typeof state.limits.unlimited==="boolean"?{unlimited:!!data.unlimited}:{}),
          flash: limit("flash"),
          astra: limit("astra"),
          task_tokens: number("task"),
          rounds: number("rounds"),
        };
        if (limits.unlimited && !state.limits.unlimited && !confirm(`取消「${project}」中 ${user} 的每日次数和每日、单次任务 Token 上限？后台任务也将使用此设置，可能增加费用。`)) return;
        const next = await save("settings", { previous: state.previous, limits }, value =>
          value?.limits && Object.entries(limits).every(([key, v]) => typeof v === "object"
            ? Object.entries(v).every(([field, n]) => value.limits[key]?.[field] === n)
            : value.limits[key] === v));
        if (valid() && next) {
          state = next;
          form.outerHTML = limitsView();
          const summary = find("#settingsLimits .settings-value");
          if (summary && automation && window.recallAutomation?.modelSummary)
            summary.textContent = window.recallAutomation.modelSummary(automation,state.limits.unlimited);
          find("#ac-limits [role=status]").textContent = "已保存本空间的预算设置。";
          find("#ac-limits [type=submit]").focus({ preventScroll: true });
        }
      }
    });
  });
  load();
};
