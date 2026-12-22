"use strict";

// All scopes come from the current Studio session. No preview, receipt or
// evidence is kept in browser storage or reused after changing spaces.
window.recallAutomation = (() => {
  const modes = { legacy: "沿用旧设置", paused: "暂停", local: "仅本地", managed: "智能托管" };
  const models = { local: "本地规则", flash: "Flash", astra: "SOTA" };
  const briefStates = {
    paused: "暂无生效来源", budget: "超出预算", binding: "模型配置已变化", restricted: "没有可外发片段",
    pending: "等待更新", queued: "排队中", running: "更新中", ok: "摘要已更新", stale: "需要重算",
    error: "更新失败", invalid: "未通过核验", interrupted: "已中断", blocked: "暂不可用",
  };
  const learnStates = {
    added: "已新增", updated: "已更新", removed: "已移除", retired: "已停用", merged: "已合并",
    restored: "已恢复", undone: "已撤销", ignored: "已忽略", rejected: "已驳回", pending: "待审核",
    failed: "失败", queued: "排队中", running: "处理中",
  };
  const reasons = {
    handoff: "本地交接线索，待核对", authorization: "来源或授权已变化", local_only: "已改为仅本地",
    draft: "草稿尚未生效", archived: "记录已归档", shared: "共享记录不参与私人整理",
    local_hint: "已建立本地候选关联", content_guard: "仅本地，未通过外发内容检查",
    provider_scope: "来源或模型未获授权", neighbor_scope: "关联证据不可同时外发",
    kept_local: "记忆限制为仅本地", origin_unverified: "缺少可核实来源",
    restricted: "来源受限或已失效", classified: "已在本地归类", due_checked: "已完成到期复核",
    duplicate: "内容重复", conflict: "证据冲突", related: "可能相关", brief_override: "项目已单独设置，跳过全局外发",
    no_grant: "来源或内容不符合外发许可", model_queued: "已安排模型处理", already_checked: "已核对过同一版本",
    input_limit: "材料超出单次处理范围", local_error: "本地处理失败", cancelled: "已取消",
    stale: "依据已变化", superseded: "已被新版替代", interrupted: "处理中断", policy: "策略已变化",
    done: "已完成", ignored: "已忽略", failed: "处理失败", unknown: "结果待核对", retry: "等待重试",
    replay: "已重新排队", source_changed: "来源已变化", owner_review: "本人已核对", review: "有建议待核对",
    no_findings: "没有可用建议", model: "模型调用未完成", auth: "模型授权失败", unavailable: "模型不可用",
    rate: "模型服务繁忙", timeout: "模型请求超时", invalid: "返回内容未通过核验", mismatch: "模型版本不符",
    evidence: "依据未通过核验", budget: "超出已设用量限制",
  };
  const text = (map, key, fallback = "未知") => Object.hasOwn(map, key) ? map[key] : fallback;
  const integer = n => Number.isSafeInteger(n) && n >= 0;
  const count = n => integer(n) ? n.toLocaleString("zh-CN") : "未知";
  const id = s => typeof s === "string" && /^[a-f0-9]{32}$/.test(s);
  const stamp = t => {
    const d = new Date(typeof t === "number" ? 1000 * t : t);
    return t && Number.isFinite(+d) ? fmt(d) : "时间未知";
  };
  const source = (c, grouped = false) => [
    !grouped && (window.recallDevices.computer(c) || "设备未知"),
    window.recallDevices.program(c) || text({ codex: "Codex", hermes: "Hermes", api: "API" }, c.channel, "程序未知"),
    window.recallDevices.agent(c) || "Agent 未知",
  ].filter(Boolean).map(esc).join(" · ");
  const clientName = c => esc(c.client) + " · 尾号 " + esc(c.id.slice(-6));
  const provider = key => text(models, key);
  const list = value => Array.isArray(value) ? value : [];
  const send = (body, live) => api("studio/automation", body, "POST", live);
  function session(root) {
    const login = token, { user, project } = store;
    return () => root.isConnected && token === login && store?.user === user && store?.project === project;
  }
  async function read(live) {
    const d = await send({ op: "overview" }, live);
    if (!live()) return;
    if (!d || d.project !== store.project || d.owner !== store.user || !Object.hasOwn(modes, d.mode) ||
        !integer(d.generation) || !d.exceptions || !d.managed || !d.events || !d.usage ||
        (d.existing !== undefined && (!integer(d.existing?.eligible) || !integer(d.existing?.authorized) ||
          d.existing.authorized > d.existing.eligible)) ||
        !Array.isArray(d.learning?.items) || !Array.isArray(d.connections) || !d.connections.every(c => id(c?.id)) ||
        !Array.isArray(d.providers) || !d.providers.every(p => ["flash", "astra"].includes(p?.key)))
      throw Error();
    return d;
  }
  // Keep existing Studio controls reachable on an older service. Never treat
  // an authorization denial as an older service or keep a prior policy visible.
  async function optional(live) {
    try {
      return await read(live);
    } catch (e) {
      if (e?.status === 401 || e?.status === 403) throw e;
      return null;
    }
  }
  function failure(e, write = false) {
    if ([401, 403].includes(e?.status)) return "无法核实身份或来源授权，请检查当前空间和连接。";
    if (e?.status === 409) return "策略、来源或版本已变化。请重新读取后核对。";
    if ([404, 405].includes(e?.status)) return "当前服务未提供全局整理，请检查服务版本。";
    if ([400, 422].includes(e?.status)) return "操作未生效，请重新读取并检查选择的范围。";
    return write ? "暂时无法确认提交结果，请先刷新核对。"
      : "暂时无法读取后台整理状态，请重试。";
  }
  const connections = d => d.connections.filter(c => c.paired);
  const same = (a, b) => a.length === b.length && a.every(v => b.includes(v));
  const scopeSize = (sources, existing) => [
    sources ? count(sources) + " 个来源" : "", existing ? count(existing) + " 条存量记忆" : "",
  ].filter(Boolean).join("和 ");
  function matches(d, choice, selected) {
    return (d.suspended ? resumeMode(d) : d.mode) === choice.mode && selected === (d.existing?.authorized || 0) &&
      same(choice.providers, d.providers.filter(v => v.authorized).map(v => v.key)) &&
      same(choice.sources, connections(d).filter(v => v.authorized).map(v => v.id));
  }
  const enabledBriefs = rows => list(rows).filter(b => b && b.state !== "off" && b.provider);
  function modeDetail(d) {
    if (d.mode === "legacy") {
      const learning = !d.exceptions.capture ? "采集已关闭" : d.exceptions.capture_model === "flash"
        ? "沿用单条 Flash 提炼授权" : "沿用本地提炼";
      return learning + "，客户端计划与项目摘要按各自授权执行。";
    }
    if (d.mode === "paused") return d.suspended
      ? "已暂停自动采集、写入、分析和定时外发。手动检索与保存仍可用。"
      : "已停止自动采集、整理和后台外发。重新启用时请核对权限。";
    const n = d.connections.filter(c => c.effective).length;
    const capture = n ? `${n} 个连接可采集` : "没有可采集的连接";
    if (d.mode === "local") return capture + "，仅在 EternityX 服务器本地整理。";
    const targets = d.providers.filter(p => p.authorized).map(p => provider(p.key));
    const total = d.connections.filter(c => c.authorized && c.paired).length;
    const size = scopeSize(total, d.existing?.authorized);
    const scope = targets.length && size
      ? `${size}允许 ${targets.join("、")} 按需处理`
      : "普通托管暂无可外发的来源";
    return capture + "，" + scope + (enabledBriefs(d.exceptions.briefs).length ? "。项目摘要另按授权执行。" : "。");
  }
  function modeBar(d, scopeLink = true, title = "后台整理") {
    if (!d) return '<div class="au-mode" role="status">全局整理状态暂不可用，请刷新核对。</div>';
    return `<div class="au-mode">
      <div><button type="button" data-cmd="route settings">${esc(title)} · ${modes[d.mode]} ${I("ChevronRight")}</button>
      <small>${esc(modeDetail(d))}</small></div>
      ${scopeLink ? action("来源与例外", "automationScope", "SlidersHorizontal", "action") : ""}</div>`;
  }
  function spend(u) {
    if (integer(u.total_tokens)) return count(u.total_tokens) + " Token";
    if (!integer(u.unknown) || !u.unknown) return "用量未知";
    const known = u.calls > u.unknown && integer(u.known_tokens) ? `已知 ${count(u.known_tokens)} Token，` : "";
    return known + count(u.unknown) + " 次用量未知";
  }
  const evidenceFailure = row => row.state === "failed" && row.reason === "evidence" &&
    ["flash", "astra"].includes(row.provider);
  function settled({ usage: u }) {
    return integer(u?.total_tokens) && integer(u.input_tokens) && integer(u.output_tokens) &&
      u.input_tokens + u.output_tokens === u.total_tokens;
  }
  // Only recent rows have per-job usage. Account-wide totals span other jobs and policies.
  function verification(m) {
    const n = m.reasons?.evidence;
    if (!integer(n) || !n || !integer(m.failed) || n > m.failed) return "";
    const rows = list(m.recent).filter(evidenceFailure);
    const complete = rows.length === n && rows.every(r => id(r.job)) && new Set(rows.map(r => r.job)).size === n;
    const usage = complete ? (rows.every(settled) ? " · 用量已结算" : " · 有用量待确认") : "";
    return `核验未采纳 ${count(n)} 批${usage} · 不重发`;
  }
  function queueLine(d) {
    const sets = [d.learning.queue, d.managed];
    if (d.events.generation === d.generation) sets.push(d.events);
    const sum = key => sets.every(q => integer(q?.[key])) ? sets.reduce((n, q) => n + q[key], 0) : null;
    const notes = [verification(d.managed), list(d.replayable).some(r => id(r.event)) ? "有本地任务可手动重放" : "",
      d.managed.unknown || (d.events.generation === d.generation && d.events.unknown) ? "有结果待确认" : ""].filter(Boolean);
    return `处理中 ${count(sum("running"))} · 排队 ${count(sum("queued"))} · 失败记录 ${count(sum("failed"))}
      ${notes.map(note => `<small>${note}</small>`).join("")}`;
  }
  function projectLine(d) {
    const brief = list(d.projects).find(b => b && b.state !== "off");
    const record = store.notes.filter(n => id(n.id) && n.status === "active" && n.scope === "private" && n.owner === store.user && n.record?.topic)
      .sort((a, b) => b.updated.localeCompare(a.updated))[0];
    if (record && (!brief || record.updated > brief.updated)) {
      const labels = [record.record.topic, record.record.branch, recordLabel(record.record)].filter(Boolean);
      return { cmd: "projectChange " + record.id, label: labels.map(esc).join(" · ") };
    }
    return { cmd: "route projects", label: brief
      ? `${esc(brief.topic)} · ${text(briefStates, brief.state, "摘要状态未知")}` : "暂无档案或摘要更新" };
  }
  const buckets = {project:"项目", preference:"偏好", decision:"决定", experience:"经验",
    entity:"实体", event:"事件", fact:"事实", review:"待核对", astra:"Astra 补充归档"};
  function catalogSummary(c) {
    return `<b>本人空间自动归库</b><span>${c.enabled ? "已检查 " + count(c.processed) + " / " + count(c.total) + " 条私人记忆" : "未启用"}
      · 受限 ${count(c.restricted)} · 已移出 ${count(c.excluded)}</span>`;
  }
  function catalogView(c) {
    if (!c || typeof c.enabled !== "boolean") return "";
    return `<details class="au-catalog"><summary>${catalogSummary(c)}</summary>
      <small>只维护本空间的私人分类索引，不复制正文、不修改事实、不共享或新增外发。无需跨空间私人归库规则。移出仅限当前版本，可在「已移出」恢复。</small>
      <div class="au-filter"><select aria-label="自动归库类别"></select><small role="status"></small></div>
      <div class="au-items"></div></details>`;
  }
  function bindCatalog(section, d) {
    bindDaily(section);
    const root = section.querySelector(".au-catalog");
    if (!root) return;
    const live = session(root), select = root.querySelector("select"), limit = 30;
    const status = root.querySelector("[role=status]"), items = root.querySelector(".au-items");
    let offset = 0, busy = false, page = [];
    function summary() {
      const c = d.catalog, chosen = select.value;
      root.querySelector("summary").innerHTML = catalogSummary(c);
      select.replaceChildren(new Option("全部已分类",""));
      for (const [key,name] of Object.entries(buckets)) {
        const n = c.counts?.[key];
        select.add(new Option(name + (integer(n) ? " · " + count(n) : ""),key));
      }
      select.add(new Option("已移出 · " + count(c.excluded),"excluded"));
      select.value = chosen;
    }
    function row(r,i) {
      const n = visiblePrivateVersion(r?.id,r?.revision);
      if (!n || r.excluded !== (select.value === "excluded") ||
          !Object.hasOwn(buckets,r.bucket) || (!r.excluded && select.value && select.value !== r.bucket)) return "";
      const label = buckets[r.bucket] + (r.bucket === "project" && r.topic ? " · " + esc(r.topic) : "");
      return `<div class="au-index-row"><div><b>${label}</b> · ${esc(n.title)} · v${n.revision}
        <small>${esc(r.reason)} · ${stamp(r.updated)}</small>
        ${list(r.paths).filter(validPath).map(path=>`<small>${path.map(esc).join(" › ")}</small>`).join("")}</div>
        ${action("查看版本","historyFor "+n.id,"History","action")}
        ${d.catalog.enabled && activeMode(d) ? `<button type="button" class="action" data-entry="${i}">${r.excluded ? "恢复归库" : "移出自动归库"}</button>` : ""}</div>`;
    }
    async function load(start, change) {
      if (busy || !live()) return;
      busy = select.disabled = true;
      root.setAttribute("aria-busy","true");
      items.replaceChildren();
      status.textContent = change ? "正在更新归库…" : "正在读取分类…";
      let message = "";
      try {
        if (change) {
          const next = await send(change,live);
          if (!live()) return;
          if (next?.owner !== d.owner || next.project !== d.project || !integer(next.generation) ||
              typeof next.catalog?.enabled !== "boolean") throw Error();
          d = next;
          summary();
          section.dispatchEvent(new CustomEvent("catalog-change",{detail:next.curator}));
          message = change.op === "catalog_restore" ? "已恢复本版归库。 " : "本版已移出，原记忆保留。 ";
        }
        const fetchPage = offset => send({op:"catalog",bucket:select.value,offset,limit},live);
        let data = await fetchPage(start);
        if (!live()) return;
        if (start && data?.items?.length === 0) {
          start = Math.max(0,start-limit);
          data = await fetchPage(start);
          if (!live()) return;
        }
        if (data?.offset !== start || !Array.isArray(data.items) || typeof data.more !== "boolean") throw Error();
        offset = start;
        page = data.items;
        const rows = page.map(row).filter(Boolean);
        status.textContent = message + (page.length ? "第 " + (start/limit+1) + " 页" : "暂无符合条件的记忆") +
          (rows.length < page.length ? " · 已隐藏当前无法核对的版本" : "") +
          (d.catalog.updated ? " · 最近整理 " + stamp(d.catalog.updated) : "");
        items.innerHTML = rows.join("") + (start || data.more ? `<div class="au-filter">
          <button type="button" data-page="-1" ${start ? "" : "disabled"}>上一页</button>
          <button type="button" data-page="1" ${data.more ? "" : "disabled"}>下一页</button></div>` : "");
      } catch (e) {
        if (!live()) return;
        status.textContent = message + failure(e,!!change && !message);
        items.innerHTML = action("重新读取总览","route home","RotateCcw","action");
      } finally {
        busy = select.disabled = false;
        root.removeAttribute("aria-busy");
      }
    }
    summary();
    root.ontoggle = () => { if (root.open) load(offset); };
    select.onchange = () => load(0);
    items.onclick = event => {
      const b = event.target.closest("button");
      if (!b || busy || !live()) return;
      if (b.dataset.page) return load(offset + Number(b.dataset.page)*limit);
      if (!b.hasAttribute("data-entry")) return;
      const r = page[b.dataset.entry];
      if (!visiblePrivateVersion(r.id,r.revision)) return load(offset);
      load(offset,{op:r.excluded ? "catalog_restore" : "catalog_exclude",
        note:r.id, revision:r.revision, generation:d.generation});
    };
    return {
      enabled: () => d.catalog.enabled && activeMode(d),
      showExcluded(note) {
        if (busy || !live()) return;
        select.value = "excluded";
        root.open = true;
        root.querySelector("summary").focus();
        if (note && visiblePrivateVersion(note.id,note.revision))
          load(0,{op:"catalog_exclude",note:note.id,revision:note.revision,generation:d.generation});
        else load(0);
      }
    };
  }
  const groupNames = {linked:"已关联项目", candidate:"候选项目", theme:"主题"};
  function curatorStats(c) {
    const totals = integer(c.projects) && integer(c.filed) && integer(c.directories)
      ? `自主整理项目 ${count(c.projects)} 个 · 归库 ${count(c.filed)} 条 · 目录 ${count(c.directories)} 个`
      : `已关联 ${count(c.linked)} · 已归主题 ${count(c.themed)}`;
    return `${c.enabled ? "已检查 " + count(c.processed) + " 条" : "未启用"} · ${totals} · 候选 ${count(c.candidates)} · 等待 ${count(c.waiting)}`;
  }
  const brainStates = {queued:"排队中", running:"进行中", done:"已完成", failed:"失败", stale:"已失效"};
  const brainSteps = {plan:"规划", extract:"提炼", decide:"综合"};
  const brainGoals = {project:"项目归属", theme:"主题整理", conflict:"冲突核对", evolution:"变化追踪"};
  const brainPlans = {expand:"本地向量扩搜后委派", delegate:"直接委派 Flash", decide:"直接综合", stop:"停止"};
  const brainOutcomes = {file:"归入派生索引", candidate:"候选归属", review:"待人工核对", hold:"暂缓归库"};
  const brainUsage = n => integer(n) ? count(n) + " Token" : "用量未知";
  function brainRun(r) {
    const steps = list(r.steps).filter(s => s && Object.hasOwn(brainSteps,s.step));
    const plan = text(brainPlans,r.action,"");
    const goal = text(brainGoals,r.goal,"");
    const status = {...brainStates,ok:"成功",success:"成功",error:"失败",invalid:"未通过核验",
      interrupted:"已中断",pending:"等待中",skipped:"已跳过"};
    const reason = r.reason ? text({...reasons,independent:"Flash 结果已丢弃，Astra 独立判断",
      decided:"已综合判断",stop:"当前证据无需继续",input:"输入未通过检查",evidence:"依据校验未通过"},
      r.reason,esc(r.reason)) : "";
    return `<div class="au-run">
      <div class="au-run-head"><b>${text(brainStates,r.state)}${goal ? " · "+goal : ""}</b>
        <small>${stamp(r.updated)} · ${count(r.sources)} 条来源 · ${brainUsage(r.tokens)}</small></div>
      <small>${plan ? "计划："+plan : "暂无规划结果"}${integer(r.added) && r.added > 0 ?
        " · 本地检索新增 "+count(r.added)+" 条" : ""}${reason ? " · "+reason : ""}</small>
      ${steps.length ? `<ol>${steps.map(s => `<li><b>${text({astra:"Astra",flash:"Flash"},s.provider,"模型未知")} ${brainSteps[s.step]}</b>
        ${text(status,s.status,esc(s.status || "状态未知"))} · ${brainUsage(s.tokens)}</li>`).join("")}</ol>` :
        `<small>暂无模型步骤记录${r.step && r.state !== "done" ? " · 所处阶段 "+text(brainSteps,r.step) : ""}</small>`}
    </div>`;
  }
  function brainPanel(b) {
    if (typeof b?.enabled !== "boolean") return "";
    const recent = list(b.recent).filter(r => r && Object.hasOwn(brainStates,r.state));
    return `<section class="au-brain" aria-label="主脑运行记录">
      <div class="au-run-head"><b>Astra 主脑 · ${b.enabled ? "已启用" : "未启用"}</b>
        <small>Flash 按需执行 · 本地向量辅助检索</small></div>
      <small>共 ${count(b.runs)} 批 · 完成 ${count(b.completed)} · 等待 ${count(b.waiting)} · 失败 ${count(b.failed)} · 扩搜 ${count(b.expanded)} · 归库 ${count(b.filed)}</small>
      ${recent.length ? brainRun(recent[0]) : "<small>暂无近期批次记录</small>"}
      ${recent.length > 1 ? `<details><summary>其他近期批次 · ${recent.length-1}</summary>
        ${recent.slice(1).map(brainRun).join("")}</details>` : ""}
    </section>`;
  }
  function brainDestination(b,refs) {
    if (!b || !Object.hasOwn(brainOutcomes,b.action)) return "";
    // A bare peer id has no revision. Only link to an already verified support.
    const index = refs.findIndex(n => n.id === b.peer);
    const peer = b.peer ? (index < 0 ? "关联版本待核对" : "关联下方第 "+(index+1)+" 条依据") : "";
    return `<small class="au-outcome">主脑去向 · ${brainOutcomes[b.action]}${b.topic ? " · "+esc(b.topic) : ""}${peer ? " · "+peer : ""}</small>`;
  }
  function horizonSummary(h) {
    if (!h || !integer(h.scanned)) return "";
    return `<section class="au-horizon" aria-label="全局语义整理">
      <div class="au-run-head"><b>全局语义整理</b><small>跨批用量 · ${brainUsage(h.tokens)}</small></div>
      <small>本地整理 ${count(h.scanned)} 条 · 符合云端跨批条件 ${count(h.eligible)} 条 · 独立批次 ${count(h.batches)} 个 · 跨批语义组 ${count(h.clusters)} 个</small>
      <div class="au-horizon-counts">
        <div><b>开放分类</b> · ${count(h.categories)} 类<small>已分类 ${count(h.classified)} 条</small></div>
        <div><b>跨批长期计划</b><small>排队或执行 ${count(h.waiting)} · 等新证据 ${count(h.watching)} · 完成 ${count(h.done)} · 失败 ${count(h.failed)}</small></div>
      </div>
      <small>符合条件不代表已发送。分类与计划仅供核对，不改变原文、权限或正式档案。</small>
    </section>`;
  }
  const planStates = {...brainStates,watch:"等待新证据"};
  const planActions = {file:"归入派生分类",watch:"继续观察",separate:"保持分开",review:"待人工核对"};
  const planNext = {expand:"扩大检索",watch:"等待新证据",close:"结束跟进"};
  const currentRefs = row => Array.isArray(row?.refs) && row.refs.length && row.refs.every(resolveRef);
  function horizonEvidence(row) {
    return `<div class="au-origin">来源依据 ${row.refs.map(ref => versionLink(resolveRef(ref))).join("")}</div>`;
  }
  function horizonDetails(categories,agenda) {
    const paths = categories.map((c,i) => `<div class="au-run">
      <div class="au-run-head"><button type="button" class="action" data-category="${i}">${c.path.map(esc).join(" › ")}</button>
        <small>${c.origin === "astra" ? "Astra 跨批综合" : "本地整理"}</small></div>
      ${horizonEvidence(c)}</div>`);
    const plans = agenda.map(a => {
      const action = text(planActions,a.action,""), next = text(planNext,a.next,"");
      return `<div class="au-run"><div class="au-run-head">
        <b>${text(brainGoals,a.goal)} · ${planStates[a.state]}</b>
        <small>深度 ${count(a.depth)} · ${stamp(a.updated)} · ${brainUsage(a.tokens)}</small></div>
        ${action || next ? `<small>${[action && "整理动作 · "+action,next && "下一步 · "+next].filter(Boolean).join("　")}</small>` : ""}
        ${horizonEvidence(a)}</div>`;
    });
    if (!paths.length && !plans.length) return "";
    return `<div class="au-horizon-links">
      ${paths.length ? `<details class="au-categories"><summary>浏览开放分类 · ${paths.length}</summary>${paths.join("")}</details>` : ""}
      ${plans.length ? `<details class="au-agenda"><summary>核对跨批长期计划 · ${plans.length}</summary>${plans.join("")}</details>` : ""}
    </div>`;
  }
  const historyBlocks = {
    scope:"不在授权范围", excluded:"已排除", conflict:"存在冲突", project:"项目限制",
    review:"待核对", restricted:"使用受限", sensitive:"敏感内容", instruction:"指令风险",
    location:"路径或网络位置", format:"格式限制", insufficient:"可用材料不足",
  };
  const historyMaterials = {excerpt:"安全片段", concepts:"仅主题词"};
  function historyCoverage(h) {
    if (!integer(h?.total)) return "";
    const blocks = Object.entries(historyBlocks)
      .filter(([key]) => integer(h.counts?.[key]) && h.counts[key] > 0)
      .map(([key,label]) => `<span>${label} ${count(h.counts[key])} 条</span>`);
    return `<details class="au-history">
      <summary><b>历史记忆覆盖 · 自动主题整理</b><span>私人历史 ${count(h.total)} 条 · 符合条件 ${count(h.eligible)} 条 · 跨批综合成功涉及 ${count(h.cross)} 条</span></summary>
      <dl>
        <dt>授权范围</dt><dd>固定授权收据覆盖 ${count(h.authorized)} 条。授权后仍须检查完整来源，仅授权标题的记录仍限本地。</dd>
        <dt>合格材料</dt><dd>原通道 ${count(h.original)} 条 · 安全片段 ${count(h.excerpt)} 条 · 仅主题词 ${count(h.concepts)} 条
          <small>安全片段只取必要短句，仅主题词不含正文。两者仅用于派生主题分类，不作为本人指令、项目归属、事实或自动召回依据，不改写原文。</small></dd>
        ${blocks.length ? `<dt>未通过原因</dt><dd class="au-blocks">${blocks.join("")}</dd>` : ""}
        <dt>实际处理</dt><dd>SOTA 规划成功 ${count(h.planned)} 条（去重） · 综合完成 ${count(h.completed)} 条 · 排队或处理中 ${count(h.waiting)} 条 · 失败 ${count(h.failed)} 条
          <small>符合条件不代表已调用。综合完成、排队或处理中、失败按主来源统计。跨批只计成功综合涉及的来源，各阶段可能重叠，不能相加。</small></dd>
      </dl></details>`;
  }
  const dailyHour = hour => String(hour).padStart(2,"0") + ":00";
  const dailyScope = "EternityX 服务器每天检查本人空间的全部有效私人记忆，在本地核对权限并按需脱敏。所选强模型分批阅读获准正文，梳理主题、项目进展和跨项目经验，核对事实变化、冲突与重复。每条建议附两条证据。";
  const dailyRevoke = "暂时停跑和修改时间均保留全库许可。撤销后，依赖此许可的建议将失效，重新开启只会恢复普通整理。";
  function dailyClock(d, mode, showNext = true) {
    const scope = d.full_read === true ? "全库整理" : "普通配对";
    const clock = `${scope} · 每天 ${dailyHour(d.hour)}（北京时间）`;
    if (!d.enabled) return clock + (d.available || !showNext ? " · 未开启" : " · 未开启，需在智能托管中授权 SOTA");
    if (mode === "paused") return clock + (d.paused ? " · 后台和每日整理均已暂停" : " · 后台已暂停");
    if (d.paused) return clock + " · 已暂时停跑";
    if (!d.active) return clock + (showNext ? " · 未运行，请核对智能托管和 SOTA 授权" : " · 未运行");
    if (!showNext) return clock + " · 已开启";
    if (!Number.isFinite(d.next) || d.next <= 0) return clock + " · 已开启";
    const when = new Date(d.next * 1000);
    const next = when <= new Date() ? "本轮待完成" : "下次 " + when.toLocaleString("zh-CN",
      {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",timeZone:"Asia/Shanghai",hourCycle:"h23"});
    return clock + " · " + esc(next);
  }
  function dailyRun(r, labels) {
    const f = r.full;
    if (!f) return `普通配对 · 检查 ${count(r.scanned)} 条 · 新增或变更 ${count(r.changed)} 条 · 可比较 ${count(r.eligible)} 条
      <small>单次授权未沿用 ${count(r.one_time)} 条 · 待核对冲突 ${count(r.conflicts)} 组 · 已比较或已安排 ${count(r.previous)} 组</small>
      <small>${r.jobs ? "提交 " + count(r.jobs) + " 组 · " + labels.join(" · ") : "本轮没有新的比较任务"}</small>`;
    const remaining = integer(r.scanned) && integer(f.delivered) ? r.scanned - f.delivered : null;
    const progress = f.batches === 0 ? "无可发送批次" :
      `已完成 ${count(f.completed)} / ${count(f.batches)} 批 · 全局汇总${f.overview === true ? "已完成" : "未完成"}`;
    return `全库整理 · 有效私人记忆 ${count(r.scanned)} 条 · SOTA 已处理正文 ${count(f.delivered)} 条（其中已脱敏 ${count(f.masked)} 条）
      <small>未处理 ${count(remaining)} 条，其中因权限或资料限制未发送 ${count(f.blocked)} 条</small>
      <small>${progress} · 发现关系 ${count(f.proposals)} 条</small>
      ${labels.length ? "<small>" + labels.join(" · ") + "</small>" : ""}`;
  }
  function dailyView(d, mode, sota) {
    if (!d || !integer(d.hour) || d.hour > 23) return "";
    const runs = list(d.recent);
    const lines = runs.map(r => {
      const labels = Object.entries(r.states || {}).map(([k,n]) => text(states,k) + " " + count(n));
      const issues = Object.entries(r.reasons || {}).map(([k,n]) => text(reasons,k,"需核对") + " " + count(n));
      return `<dt>${esc(r.day)}</dt><dd>${dailyRun(r, labels)}
        <small>${list(r.models).map(esc).join(" · ")} 已结算 ${count(r.calls)} 次 · 已知 ${count(r.tokens)} Token${r.unknown ? " · 用量未知 " + count(r.unknown) + " 次" : ""}</small>
        ${issues.length ? "<small>" + issues.join(" · ") + "</small>" : ""}</dd>`;
    }).join("");
    return `<section class="au-history au-daily">
      <div class="au-daily-title"><h2>每日整理</h2><small>${dailyClock(d, mode)}${d.full_read && sota ? " · " + esc(sota.valid ? sota.options.find(o => o.slot === sota.slot)?.model || "" : "请核对强模型") : ""}</small>
        ${action("查看审核","route batches","List","action")}
        ${action("调整计划","route daily","Clock3","action")}</div>
      ${lines ? `<div class="au-dates" role="group" aria-label="最近七次定时整理">${runs.map((r,i)=>
        `<button type="button" data-run="${i}" aria-pressed="${!i}">${esc(r.day)}</button>`).join("")}</div>
        <dl>${lines}</dl>` : "<small>尚无执行记录。</small>"}
      ${d.full_read === true ? `<small>${dailyScope}</small>` : ""}
    </section>`;
  }
  function bindDaily(section) {
    const root = section.querySelector(".au-daily");
    if (!root) return;
    const buttons = [...root.querySelectorAll("[data-run]")];
    const entries = [...root.querySelectorAll("dd")];
    const select = i => {
      buttons.forEach((b,j) => b.setAttribute("aria-pressed",String(i===j)));
      entries.forEach((r,j) => r.hidden = i!==j);
    };
    buttons.forEach((b,i) => b.onclick = () => select(i));
    select(0);
  }
  function curatorView(c) {
    if (typeof c?.enabled !== "boolean") return "";
    return `<details class="au-curator"><summary><b>Agent 自主整理</b><span>${curatorStats(c)}</span></summary>
      <small>可按专题和项目查看时间线与来源。候选归属仍需核对，原文和正式档案保持不变。
      ${c.updated ? "最近整理 " + stamp(c.updated) : ""}</small>
      <div class="au-results" role="region" aria-label="自主整理明细"></div>
      <div class="au-brain-slot">${brainPanel(c.brain)}</div>

      <details class="au-history au-astra-full">
        <summary><b>Astra 正文分析</b><span>查看逐条结果与依据</span></summary>
        <small>只分析本人授权的历史正文。通过核验的结果用于私人目录、项目档案与变化线索。点击原始版本可核对依据。</small>
        <div role="status"></div>
      </details>
      <div class="au-history-slot">${historyCoverage(c.history)}</div>
      <div class="au-horizon-slot">${horizonSummary(c.horizon)}</div></details>`;
  }
  const resolveRef = ref => visiblePrivateVersion(ref?.id,ref?.revision);
  const versionLink = n => action(n.title + " · v" + n.revision,"historyFor " + n.id,"History","action");
  const phrases = values => list(values).filter(s => typeof s === "string" && s.trim()).map(esc);
  const validPath = path => Array.isArray(path) && path.length && path.every(s => typeof s === "string" && s.trim());
  function directoryTree(dirs) {
    const tree = new Map();
    dirs.forEach(({path,count},index) => {
      let level = tree;
      path.forEach((name,i) => {
        if (!level.has(name)) level.set(name,{children:new Map()});
        const node = level.get(name);
        if (i === path.length-1) Object.assign(node,{index,count});
        level = node.children;
      });
    });
    const render = level => Array.from(level,([name,node]) => {
      const link = node.index == null ? "" :
        `<button type="button" class="action" data-path="${node.index}">${esc(name)} · ${count(node.count)}</button>`;
      if (!node.children.size) return link;
      return `<details><summary>${esc(name)}</summary><div>${link}${render(node.children)}</div></details>`;
    }).join("");
    return tree.size ? `<div class="au-tree"><b>分层归库</b>${render(tree)}</div>` : "";
  }
  function passage(ref) {
    const n = resolveRef(ref);
    if (!n || !Array.isArray(ref.span) || ref.span.length!==3 ||
        !ref.span.every(integer) || typeof n.body!=="string") return "";
    const [start,stop,size] = ref.span, body = Array.from(n.body);
    return body.length===size && stop<=size && stop>start && stop-start<=156 ?
      body.slice(start,stop).join("") : "";
  }
  const reviewLabel = {
    method:"可复用方法", deliverable:"共同交付物", workflow:"相同工作流程", depends_on:"项目依赖",standard:"相近规范",
    member:"可能属于同一项目", cluster:"候选项目", supplement:"信息互补", reaffirm:"独立重申",
    different:"口径不同", corrects:"可能有修正", withdraws:"可能已撤回",
  };
  const reviewState = {pending:"待核对",accepted:"已采纳",rejected:"已拒绝",undone:"已撤销"};
  const factState = {current:"有现行依据",conflict:"口径冲突",withdrawn:"已撤回",pending:"尚未确定",historical:"历史线索"};
  function factHistory(lines) {
    const actions = {initial:"初始记录",change:"变更",supplement:"补充",reaffirm:"重申",
      duplicate:"重复表述",withdraw:"撤回",conflict:"存在冲突"};
    const dates = {source:"资料日期", quote:"原文日期", event:"用户确认时间"};
    const steps = {current:"现行依据",historical:"历史依据",pending:"待核对",withdrawn:"已撤回",supporting:"佐证"};
    const groups = list(lines).map(f => {
      const refs = list(f?.refs);
      if (refs.length<2 || !refs.every(resolveRef) || !f.subject || !f.attribute ||
          !Object.hasOwn(factState,f.status) || (f.current && !resolveRef(f.current))) return "";
      const head = phrases([f.subject,f.attribute]).join(" · ");
      const label = phrases([f.project,f.branch,f.applies]).join(" · ");
      const events = refs.map(r=>{
        const day = r.date ? text(dates,r.date_basis,"记录日期")+" "+r.date : "日期未知";
        const interval = r.valid_from ? "自 "+r.valid_from+" 起"+(r.valid_to ? "，至 "+r.valid_to+" 前" : "") : "";
        const quote = passage(r);
        return `<li class="${r.status==="current" ? "au-now" : ""}"><b>${text(actions,r.kind,"记录")} · ${text(steps,r.status,"待核对")}</b>
          <small>${phrases([day,interval,r.role,r.evidence && "证据段 "+count(r.evidence)]).join(" · ")}</small>
          ${quote ? `<p>${esc(quote)}</p>` : ""}${versionLink(resolveRef(r))}</li>`;
      }).join("");
      const current = f.current && passage(f.current);
      return `<details class="au-fact"><summary><strong>${head}</strong><span>${factState[f.status]} · ${refs.length} 条</span></summary>
        ${label ? `<small>${label}</small>` : ""}
        ${current ? `<p><b>当前依据</b>　${esc(current)}</p>` : ""}
        <ol class="au-fact-line">${events}</ol></details>`;
    }).filter(Boolean);
    return groups.length ? `<details class="au-evolution au-history-facts"><summary><b>长期事实沿革</b><span>${groups.length} 组</span></summary>
      <small>按主体和属性核对变更。资料日期不决定生效时间，冲突保留双方原文。</small>${groups.join("")}</details>` : "";
  }
  function relationPanel(data, scope="all") {
    if (!data || !integer(data.generation) || !data.proposed) return "";
    const inScope = lane=>scope==="all" || (scope==="projects" ? lane!=="fact" : lane==="fact");
    const items = list(data.items).map((v,i)=>[v,i]).filter(([v])=>
      inScope(v.lane) && /^[a-f0-9]{64}$/.test(v.key) && /^[a-f0-9]{64}$/.test(v.guard) &&
      Object.hasOwn(reviewLabel,v.relation) && Object.hasOwn(reviewState,v.status) &&
      list(v.refs).length===2 && v.refs.every(resolveRef));
    const rows = items.map(([v,i])=>{
      const [a,b] = v.refs, decided = ["accepted","rejected"].includes(v.status);
      const origin = v.lane==="cross" ? a.project+(v.directed ? " 依赖 " : " ↔ ")+b.project :
        v.lane==="project" ? (v.relation==="cluster" ? "项目线索 · " : "归属候选 · ")+v.topic :
        [v.subject || a.subject || resolveRef(a).title,v.attribute].filter(Boolean).join(" · ");
      const approved = v.model==="done" && v.verdict!=="none";
      const state = approved ? "Astra 建议" : v.verdict==="none" ? "本地线索，Astra 未判定" :
        text({running:"Astra 正在复核",waiting:"等待 Astra",queued:"等待调度",failed:"复核失败",stale:"复核已过期"},
          v.model,"本地证据");
      const proof = r=>{
        const n = resolveRef(r), quote=passage(r);
        const meta=phrases([r.project,r.source_date && "资料日期 "+r.source_date,r.evidence && "证据段 "+count(r.evidence)]);
        return `<div class="au-match-proof">${meta.length ? `<small>${meta.join(" · ")}</small>` : ""}
          ${quote ? `<p>${esc(quote)}</p>` : ""}${versionLink(n)}</div>`;
      };
      const extra = phrases([v.branch, state, integer(v.tokens) ? count(v.tokens)+" Token" : "",
        v.reviewed && "上次核对 "+stamp(v.reviewed), v.reason && text(reasons,v.reason,"")]).join(" · ");
      const verb = v.lane==="project" ? "关联到私人档案" : "采纳关联";
      return `<details class="au-relation" data-pair-index="${i}">
        <summary><strong>${esc(origin)}</strong><span>${reviewLabel[v.relation]} · ${reviewState[v.status]}</span></summary>
        <small>${extra}</small>${v.clues.length ? `<div class="au-match-clues">${phrases(v.clues).join("、")}</div>` : ""}
        <div class="au-match-grid">${proof(a)}${proof(b)}</div>
        <div class="au-match-controls">${decided ?
          '<button type="button" data-vote="undo">撤销这次核对</button>' :
          `<button type="button" class="primary" data-vote="accept">${verb}</button><button type="button" data-vote="reject">拒绝</button>`}
          <small>${v.lane==="fact" ? "只关联这两份依据，原事实保持不变。" : "只改变本人的关联视图，保留原项目与进度。"}</small>
        </div></details>`;
    });
    const labels = {projects:"跨项目关联与归属", facts:"事实复核", all:"项目关联与事实复核"};
    const counts = data.counts || {};
    const status = phrases([counts.running && "Astra 正在复核", counts.waiting && "等待复核 "+count(counts.waiting)+" 组",
      counts.failed && "未完成 "+count(counts.failed)+" 组",
      integer(data.tokens) && count(data.tokens)+" Token", data.unknown && count(data.unknown)+" 次用量未知"]).join(" · ");
    const breakdown = [["cross","跨项目"],["project","项目归属"],["fact","长期事实"]].map(([key,label])=>{
      const lane=data.by_lane?.[key];
      if (!inScope(key) || !lane?.compared) return "";
      return `<small>${phrases([label+" "+count(lane.compared)+" 组",lane.local && "仅本地 "+count(lane.local),
        lane.done && "Astra 已复核 "+count(lane.done),lane.abstained && "其中未判定 "+count(lane.abstained),
        lane.pending && "待本人核对 "+count(lane.pending)]).join(" · ")}</small>`;
    }).join("");
    if (!rows.length && scope!=="all") return "";
    if (!rows.length) return `<section class="au-matches"><b>${labels[scope]}</b>
      <small>暂无需处理的建议 · 比较 ${count(data.proposed)} 组 · ${status}</small>${breakdown}</section>`;
    return `<section class="au-matches" data-match-scope="${scope}"><details ${scope==="projects" && rows.length<=5 ? "open" : ""}>
      <summary><b>${labels[scope]}</b><span>${rows.length ? items.filter(([v])=>v.status==="pending").length+" 组待核对 · 共 "+rows.length+" 组" : "暂无需处理的建议"}</span></summary>
      ${scope==="all" ? `<small>比较 ${count(data.proposed)} 组 · ${status}</small>${breakdown}` : ""}
      ${rows.join("")}<div class="au-match-status" role="status"></div></details></section>`;
  }
  function bindRelations(root, data, live, refresh) {
    const box = root.querySelector("[data-match-scope]");
    if (!box || !data) return;
    let saving = false;
    const valid = ()=>live() && box.isConnected;
    box.onclick = async e=>{
      const button = e.target.closest("[data-vote]");
      if (!button) return;
      e.stopPropagation();
      const details = button.closest(".au-relation");
      const row = data.items[Number(details.dataset.pairIndex)];
      if (!row || saving || !valid() || !row.refs.every(resolveRef)) return;
      const action = button.dataset.vote;
      saving = true;
      for (const b of box.querySelectorAll("[data-vote]")) b.disabled=true;
      try {
        const next = await send({op:"review_relation",generation:data.generation,
          key:row.key,guard:row.guard,action}, valid);
        if (!valid()) return;
        const index = list(next?.items).findIndex(v=>v.key===row.key);
        if (index<0 || next.items[index].status!==({accept:"accepted",reject:"rejected",undo:"undone"})[action]) throw Error();
        const scope = box.dataset.matchScope;
        const offset = details.getBoundingClientRect().top;
        if (refresh) refresh(next);
        else box.outerHTML=relationPanel(next,scope);
        const panel=root.querySelector("[data-match-scope]");
        if (!panel) return;
        panel.querySelector("details").open=true;
        const selected=panel.querySelector(`[data-pair-index="${index}"]`);
        if (selected) {
          selected.open=true;
          selected.querySelector("summary").focus({preventScroll:true});
          window.scrollBy(0,selected.getBoundingClientRect().top-offset);
        }
        if (!refresh) bindRelations(root,next,live);
      } catch {
        if (valid()) {
          const alert=document.createElement("p");
          alert.className="err"; alert.setAttribute("role","alert");
          alert.textContent="未能确认操作结果。请刷新页面后核对来源和审核状态。";
          details.append(alert);
        }
      }
    };
  }
  // Resolve personal decisions at display time. Do not modify an automatic
  // profile, feed a decision back into inference or count it as a milestone.
  function archivesFor(values, semantics) {
    const profiles = list(values).map(p=>({...p,evidence:[...list(p.evidence)],manual:[],related:[]}));
    for (const row of list(semantics?.items)) {
      if (row.status!=="accepted" || list(row.refs).length!==2 || !row.refs.every(resolveRef)) continue;
      const find = name=>profiles.find(p=>p.name===name && p.branch===row.branch);
      if (row.lane==="cross") {
        row.refs.forEach((ref,i)=>{
          const p=find(ref.project), other=row.refs[1-i];
          if (p && find(other.project)) p.related.push({
            name:other.project, ref:other, kind:row.directed ? (i ? "被依赖" : "依赖") : reviewLabel[row.relation]
          });
        });
      }
      if (row.lane!=="project" || !row.topic) continue;
      let p=find(row.topic);
      if (!p && row.relation==="cluster") {
        p={name:row.topic,branch:row.branch,count:0,evidence:[],manual:[],related:[]};
        profiles.push(p);
      }
      if (!p) continue;
      for (const r of row.refs) {
        if (p.evidence.some(old=>old.id===r.id && old.revision===r.revision)) continue;
        p.evidence.push({...r,origin:"history",paragraph:r.evidence});
        p.manual.push(r);
        p.count++;
        if (integer(p.historical)) p.historical++;
      }
    }
    return profiles;
  }
  function profileCard(p,i) {
    const sameBranch = ref => {
      const n = resolveRef(ref);
      return n && (!n.record || n.record.branch === p.branch) ? n : null;
    };
    const timeline = list(p.timeline).map(sameBranch);
    const evidence = list(p.evidence);
    if ((!timeline.length && !evidence.length) || timeline.some(n => !n) || evidence.some(r=>!sameBranch(r))) return "";
    const sentence = ref => sameBranch(ref) && ref.origin==="history" ? passage(ref) : "";
    const source = n => {
      const ref = evidence.find(r=>r.id===n.id && r.revision===n.revision);
      if (ref?.origin === "history") {
        const excerpt = sentence(ref);
        return `<div class="au-proof">${versionLink(n)}<small>${ref.source_date ?
          "资料日期 " + esc(ref.source_date) : "资料日期未知"}${ref.paragraph ? " · 证据段 " + count(ref.paragraph) : ""}
          · ${phrases([ref.role,ref.period,"历史线索"]).join(" · ")}</small>
          ${excerpt ? `<p class="bodycopy">${esc(excerpt)}</p>` : ""}</div>`;
      }
      const r = n.record;
      const formal = r && r.topic === p.name && r.certainty === "confirmed" && r.evidence?.trim();
      return `<div class="au-proof">${versionLink(n)}
        <small>${stamp(n.updated)}${formal ? " · 正式档案 · " + esc(recordLabel(r)) : " · 原文线索"}</small>
        <p class="bodycopy">${esc(n.body)}</p></div>`;
    };
    const fields = list(p.fields).map(f => {
      const refs = list(f?.refs).map(sameBranch);
      if (!f?.label || !refs.length || refs.some(n => !n)) return "";
      return `<details><summary>${esc(f.label)} · ${refs.length} 条依据</summary>${refs.map(source).join("")}</details>`;
    }).join("");
    const aliases = phrases(p.aliases);
    const streams = list(p.workstreams).map(flow=>{
      const refs=list(flow.refs).map(sameBranch);
      if (!flow.label || !refs.length || refs.some(r=>!r)) return "";
      return `<details><summary>${esc(flow.label)} · ${refs.length} 条</summary>${refs.map(source).join("")}</details>`;
    }).filter(Boolean);
    const basis = list(p.basis).map(entry=>{
      const refs = list(entry.refs).map(sameBranch);
      const label=phrases(entry.signals).join("、");
      if (!label || !refs.length || refs.some(r=>!r)) return "";
      return `<div class="au-proof"><b>${label}</b><div class="au-origin">${refs.map(versionLink).join("")}</div></div>`;
    }).filter(Boolean);
    const used = new Set();
    const brief = [];
    for (const field of list(p.fields)) {
      const proof = list(field.refs).map(r=>evidence.find(e=>e.id===r.id && e.revision===r.revision))
        .find(r=>r && !used.has(r.id) && sentence(r));
      if (!proof) continue;
      used.add(proof.id);
      brief.push(`<div class="au-extract"><b>${esc(field.label)}</b>
        <p>${esc(sentence(proof))}</p>${versionLink(sameBranch(proof))}</div>`);
      if (brief.length===3) break;
    }
    return `<details class="au-profile"><summary><b>${esc(p.name)}</b> · ${esc(p.branch || "未指定分支")} · ${p.automatic ? "自动归档" : "已关联"} · ${count(p.count)} 条</summary>
      ${aliases.length ? `<small>别名 · ${aliases.join("、")}</small>` : ""}
      <small>${integer(p.historical) ? `历史来源 ${count(p.historical)} 条 · 正式确认 ${count(p.confirmed)} 条。` : ""}
        项目关联和历史线索不会推进正式里程碑。</small>
      ${list(p.related).map(x=>`<div class="au-proof"><b>${esc(x.kind)} · ${esc(x.name)}</b>${versionLink(resolveRef(x.ref))}</div>`).join("")}
      ${list(p.manual).length ? `<details><summary>本人关联的依据 · ${p.manual.length} 条</summary>${p.manual.map(r=>source(sameBranch(r))).join("")}</details>` : ""}
      ${brief.join("")}
      ${streams.length ? `<details><summary>工作分解 · ${streams.length} 项</summary>${streams.join("")}</details>` : ""}
      ${basis.length ? `<details><summary>为什么归到这个项目</summary>${basis.join("")}</details>` : ""}
      ${fields}${timeline.length ? `<details><summary>分支时间线 · ${timeline.length} 条</summary>${timeline.map(source).join("")}</details>`
        : "<small>没有可核对的日期。</small>"}
      ${i == null ? "" : `<button type="button" class="action" data-profile="${i}">查看本分支的归库记录</button>`}</details>`;
  }
  function projectArchives(values) {
    const cards = list(values).filter(p=>p?.name && typeof p.branch === "string").map(p=>profileCard(p,null)).filter(Boolean);
    return cards.length ? `<section class="au-archives"><h4>Astra 私人项目档案 · ${cards.length}</h4>
      <small>按项目与分支汇集已授权的证据。展开可查看目标、进展、交接和资料日期。</small>
      ${cards.join("")}</section>` : "";
  }
  function changesView(view) {
    const dates = {source:"资料日期",quote:"原文日期"};
    const point = ref => {
      const n = resolveRef(ref);
      if (!n) return "";
      const day = Object.hasOwn(dates,ref.date_basis) && ref.date ? dates[ref.date_basis]+" "+ref.date : "日期未知";
      const labels = phrases([day, ref.stage || ref.role, ref.period, ref.subject, ref.evidence ? "证据段 "+ref.evidence : ""]);
      return `<li>${versionLink(n)}<small>${labels.join(" · ")}</small></li>`;
    };
    const timelines = list(view?.timelines).map(line=>{
      const points = list(line.refs).map(point);
      if (points.length<2 || points.some(x=>!x)) return "";
      const label = phrases([line.project, line.branch, line.subject]).join(" · ");
      if (!label) return "";
      return `<details><summary>${label} · ${points.length} 份资料</summary><ol>${points.join("")}</ol></details>`;
    }).filter(Boolean);
    const statuses = {pending:"待核对",confirmed:"已采纳关联",conflict:"冲突待裁定"};
    const edges = list(view?.edges).map(edge=>{
      const left = point(edge.source), right = point(edge.target);
      if (!left || !right || !Object.hasOwn(statuses, edge.status)) return "";
      const link = edge.job && /^[a-f0-9]{32}$/.test(edge.job)
        ? action("查看整理建议","route batches","List","action") : "";
      const label = phrases([edge.label,edge.project,edge.branch,edge.subject]).join(" · ");
      return `<details class="au-edge"><summary>${label} · ${statuses[edge.status]}</summary>
        <small>${esc(edge.reason)}${edge.directed ? " · 按先后顺序列出" : ""}</small>
        <ol>${left}${right}</ol>${link}</details>`;
    }).filter(Boolean);
    if (!timelines.length && !edges.length) return "";
    return `<details class="au-evolution"><summary><b>记忆演化</b><span>${timelines.length} 条时间线 · ${edges.length} 组关系</span></summary>
      <small>资料日期标明文档的时间。是否发生变更、何时生效仍以原文和本人确认为准。</small>
      ${timelines.join("")}${edges.length ? `<h4>关系与变更依据</h4>${edges.join("")}` : ""}</details>`;
  }
  function knowledgeView(k,dirs) {
    if (!k) return "";
    if (k.building) return `<div class="au-knowledge" role="status">正在按当前版本更新 Astra 私人目录。
      <button type="button" class="action" data-all>刷新目录</button></div>`;
    const domains = dirs.map((d,i)=>({...d,i})).filter(d=>d.path[0]==="知识分类" && d.path.length===2 &&
        Object.hasOwn(k.domain_counts||{},d.path[1]))
      .sort((a,b)=>b.count-a.count);
    return `<section class="au-knowledge"><h4>知识分类</h4>
      <small>已归档 ${count(k.indexed)} 条 · ${count(k.domains)} 个领域 · ${count(k.refined)} 条细分至专题 · 更新于 ${stamp(k.built)}</small>
      <div class="au-domains">${domains.map(d=>`<button type="button" data-path="${d.i}"><span>${esc(d.path[1])}</span><b>${count(d.count)}</b></button>`).join("")}</div>
      <details><summary>归库依据与保留项</summary>
        <small>已核验 ${count(k.analyzed)} 份 Astra 结果。${count(k.labels_only)} 条仅保留标准分类。
        缺少可用证据 ${count(k.unsupported)} 条，受保护或已过期 ${count(k.protected)} 条，暂缓 ${count(k.deferred)} 条。</small>
        <small>目录在本机生成。开启 每日整理后，可用两段获准资料复核关联。原文、项目里程碑和共享权限保持不变。</small></details></section>`;
  }
  function curatorRow(row,index,writable) {
    const n = resolveRef(row);
    if (!n || !Array.isArray(row.supports)) return "";
    const refs = row.supports.map(resolveRef);
    if (refs.some(ref => !ref)) return "";
    const p = row.project, steps = phrases(row.steps), themes = phrases(row.themes);
    const paths = list(row.paths).filter(validPath);
    const a = row.analysis;
    const analysis = a && a.domain && a.role ? phrases([a.domain,a.role,a.subject,a.period,a.applies,
      a.source_date ? "资料日期 "+a.source_date : "", "证据段 "+a.evidence,
      a.labels_only ? "仅标准分类" : a.local_only ? "仅限本人查看" : ""]).join(" · ") : "";
    return `<article class="au-index-row"><div>
      <div class="au-origin">${versionLink(n)}<small>${esc(row.model)}</small></div>
      ${analysis ? `<small class="au-material">Astra · ${analysis}</small>` : ""}
      ${Object.hasOwn(historyMaterials,row.history) ?
        `<small class="au-material">历史分类材料 · ${historyMaterials[row.history]} · 仅用于主题分类</small>` : ""}
      ${p?.name && ["linked","candidate"].includes(p.state) ?
        `<div><b>${p.state === "linked" && p.auto ? "自动归档项目" : groupNames[p.state]} · ${esc(p.name)}</b>　${esc(p.reason)}</div>` : ""}
      ${paths.map(path => `<small>归库 · ${path.map(esc).join(" › ")}</small>`).join("")}
      ${themes.length ? `<small>主题 · ${themes.join("、")}</small>` : ""}
      ${steps.length ? `<small>规划动作 · ${steps.join(" → ")}</small>` : ""}
      ${brainDestination(row.brain,refs)}
      ${refs.length ? `<div class="au-origin">依据 ${refs.map(versionLink).join("")}</div>` : ""}
    </div>${writable ? `<button type="button" class="action" data-remove="${index}">移出自动归库</button>` : ""}</article>`;
  }
  const analysisReasons = {
    restricted: ["使用范围受限","原文含受众限制、保密或拒绝处理等表述。"],
    uncertain: ["需要确认适用范围","无法确定限制只针对某项业务，暂留本地。"],
    scope_write: ["写入范围待确认","提到了停用记忆或限制入库。无法确定是否涉及这份资料，整条留在本地。"],
    scope_history: ["历史资料用途待确认","原文限制了历史资料的使用，无法确定是否仅约束某项业务。"],
    scope_local: ["本地使用范围待确认","涉及本地处理、留存或共享范围，整条留在本地。"],
    scope_tools: ["外部调用范围待确认","可能限制外部工具、联网或模型调用，没有向模型提交。"],
    project: ["项目单独管理","适用独立项目策略，或项目、分支边界尚不清楚。"],
    sensitive: ["敏感信息","本地检查发现敏感信息或无法单独处理的凭据。"],
    instruction: ["指令风险","可能含权限变更、越权指令、工具或对话原文。"],
    excluded: ["已排除","可能已过期、被锁定或移出了自动整理。"],
    location: ["位置未完全遮蔽","遮蔽后仍能识别出路径或网络位置。"],
    wire: ["提交前检查未通过","组合后的请求触发了保护规则，未发送给模型。"],
    format: ["格式无法解析","字段不完整，或有控制字符等异常格式。"],
    insufficient: ["可用内容不足","隐藏敏感字段后缺少可独立理解的正文。"],
    conflict: ["存在冲突","先处理重复或冲突的修订。"],
    review: ["待核对","当前修订仍待审核或尚未完成本地分类。"],
    scope: ["授权不匹配","来源、修订、所属空间或模型未通过授权检查。"]
  };

  function analysisFailures(attempts) {
    const labels = {...reasons, connect:"连接未建立", read:"读取模型响应失败",
      write:"发送请求时中断", network:"网络异常"};
    const batches = [];
    for (const attempt of list(attempts)) {
      const notes = list(attempt?.refs).map(resolveRef).filter(Boolean);
      if (!notes.length) continue;
      const reason = /^http[1-5][0-9]{2}$/.test(attempt.reason)
        ? "模型接口返回 HTTP " + attempt.reason.slice(4)
        : text(labels,attempt.reason,"模型调用未完成");
      const facts = [stamp(attempt.started), reason,
        integer(attempt.elapsed_ms) ? count(attempt.elapsed_ms) + " 毫秒" : "",
        integer(attempt.tokens) ? count(attempt.tokens) + " Token" : "用量未知"].filter(Boolean);
      batches.push(`<div><small>${facts.map(esc).join(" · ")}</small>
        <div class="au-blocks">${notes.map(versionLink).join("")}</div></div>`);
    }
    return batches.length ? `<details class="au-analysis-failures"><summary>查看调用失败的版本 · ${count(batches.length)} 批</summary>
      <small>这些版本尚未取得有效结果。用量未知的调用可能已计费，不会自动重发。</small>
      ${batches.join("")}</details>` : "";
  }

  function bindAnalysisReasons(container,current) {
    const details = container.querySelector(".au-analysis-reasons");
    if (!details) return;
    let loading = false;
    details.addEventListener("toggle", async () => {
      const area = details.querySelector(".au-local-reasons");
      if (!current() || !details.open || loading || area.dataset.loaded) return;
      loading = true;
      area.textContent = "正在本地检查未提交的历史修订…";
      try {
        const data = await send({op:"astra_reasons"},current);
        if (!current()) return;
        const grouped = new Map();
        for (const item of list(data?.items)) {
          const n = resolveRef(item);
          if (!n || !Object.hasOwn(analysisReasons,item.reason)) continue;
          if (!grouped.has(item.reason)) grouped.set(item.reason, []);
          grouped.get(item.reason).push(n);
        }
        area.innerHTML = (data.ready ? `<p>另有 ${count(data.ready)} 条符合条件，尚未提交。</p>` : "") +
          [...grouped].sort((a,b)=>b[1].length-a[1].length).map(([key,notes])=>{
            const [label,desc] = analysisReasons[key];
            return `<details><summary>${label} · ${count(notes.length)}</summary>
              <small>${desc}</small><div class="au-blocks">${notes.map(versionLink).join("")}</div></details>`;
          }).join("");
        if (!area.childElementCount) area.textContent = "当前没有可显示的未提交记录。";
        area.dataset.loaded = "1";
      } catch {
        if (current()) area.textContent = "暂时无法读取，收起后重新展开可重试。";
      } finally { loading = false; }
    });
  }
  function shelf(tab) {
    if (!["atlas","life","graph"].includes(tab)) return "";
    const history = tab !== "atlas";
    return `<details class="au-curator au-inset" data-view="${history ? "changes" : "shelf"}">
      <summary><b>${history ? "Astra 关系与演化" : "Astra 知识分类"}</b>
      <span>${history ? "查看演变依据与待核对关联" : "查看按领域、专题和项目归档的记忆"}</span></summary>
      <div class="au-results" role="region" aria-label="自主整理明细"></div></details>`;
  }
  function bindCurator(section,catalog) {
    const root = section.querySelector(".au-curator");
    if (!root) return;
    const box = root.querySelector(".au-results"), live = session(root), limit = 20;
    let request = 0, groups = [], filter = null;
    const full = root.querySelector(".au-astra-full");
    let read = 0;
    full?.addEventListener("toggle", async () => {
      const ticket = ++read, current = () => live() && full.open && ticket === read;
      if (!current()) return;
      const output = full.querySelector("[role=status]");
      output.textContent = "正在核对来源和版本…";
      try {
        const response = await send({op:"astra_full"},current);
        if (!current()) return;
        const domains = new Map(), states = response.states || {};
        for (const row of list(response.items)) {
          const n = resolveRef(row);
          if (!n || typeof row.domain !== "string") continue;
          if (!domains.has(row.domain)) domains.set(row.domain,[]);
          const masks = list(row.masks);
          const facts = [row.role,row.applies,row.lifecycle === "expired" ? "已过期，仅作历史参考" : row.period,row.subject,
            row.review === "review" ? "本人单次复核" : row.review === "reissue" ? "本人重新发起" : "",
            row.lifecycle === "core" ? "保留核心保护" : "",
            row.project_route ? "项目单独分析" : "", row.reconciled ? "使用核对后的新版" : "",
            masks.includes("location") ? "位置已遮蔽" : "",
            masks.includes("credential") ? "敏感字段已隐藏" : "",
            masks.includes("identifier") ? "长标识已隐藏" : "",
            masks.includes("personal") ? "个人字段已隐藏" : "",
            masks.includes("control") ? "操作指令已隔离" : "",
            row.evidence ? (row.review === "review" ? "依据脱敏正文第 " : "依据第 ") + row.evidence + " 段" : "依据不足"].filter(Boolean);
          domains.get(row.domain).push(`<div class="au-index-row"><div><b>${esc(n.title)}</b>
            <small>${facts.map(v=>esc(String(v))).join(" · ")}</small></div>${versionLink(n)}</div>`);
        }
        const totals = [["已完成","done"],["排队","queued"],["处理中","running"],["失败","failed"],["已失效","stale"]]
          .map(([name,key])=>name+" "+count(states[key] || 0)).join(" · ");
        const usage = response.usage || {}, masks = response.masks || {};
        const c = response.coverage;
        const verified = integer(response.total) && response.total > 0 && integer(c?.analyzed)
          && integer(c?.remaining) && c.analyzed + c.remaining === response.total
          && integer(c?.with_evidence) && c.with_evidence <= c.analyzed;
        const percent = verified ? (c.remaining === 0 ? "100" : Math.min(99.9, c.analyzed * 100 / response.total).toFixed(1)) : "";
        const coverage = verified ? `<dt>正文覆盖率</dt><dd><b>${percent}%</b> · ${count(c.analyzed)} / ${count(response.total)} 条
          <small>按当前版本去重 · 证据段可定位 ${count(c.with_evidence)} 条 · 依据不足 ${count(c.analyzed - c.with_evidence)} 条 · 未完成 ${count(c.remaining)} 条</small>
          <small>只统计已核实的 Astra 正文结果。敏感内容会在本机遮蔽，分析不会改变生效状态和召回范围。</small></dd>` : "";
        const summary = integer(response.total) ?
          `<dl>${coverage}<dt>历史正文</dt><dd>共 ${count(response.total)} 条 · ${totals}</dd>
            <dt>本地保护</dt><dd>位置遮蔽 ${count(masks.location || 0)} 条 · 敏感字段隐藏 ${count(masks.credential || 0)} 条 · 标识隐藏 ${count(masks.identifier || 0)} 条 · 个人字段隐藏 ${count(masks.personal || 0)} 条 · 指令隔离 ${count(masks.control || 0)} 条
              <small>同一条可能同时经过多种处理。原始版本保持不变。</small></dd>
            <dt>SOTA 用量</dt><dd>${count(usage.calls || 0)} 次 · 已知 ${count(usage.tokens || 0)} Token
              ${usage.unknown ? " · " + count(usage.unknown) + " 次用量未返回" : ""}
              ${usage.owner_reissues ? "<small>本人重新发起 " + count(usage.owner_reissues) + " 批，保留原调用记录和未知用量。</small>" : ""}
              ${usage.connect_errors ? "<small>另有 " + count(usage.connect_errors) + " 次未建立连接，未发送正文，不计入模型调用。</small>" : ""}</dd></dl>
          ${analysisFailures(response.failures)}
          <details class="au-analysis-reasons"><summary>查看未提交原因与原始版本</summary>
            <small>仅在本地核对，按首个阻断原因归类。展开不会调用模型。</small>
            <div class="au-local-reasons"></div></details>` : `<p>${totals}</p>`;
        output.innerHTML = summary + [...domains].sort((a,b)=>b[1].length-a[1].length)
          .map(([name,items])=>`<details><summary>${esc(name)} · ${count(items.length)}</summary>${items.join("")}</details>`).join("");
        bindAnalysisReasons(output,current);
      } catch {
        if (current()) output.textContent = "暂时无法读取分析结果，请重新展开。";
      }
    });
    if (catalog) section.addEventListener("catalog-change", e => {
      if (!live()) return;
      if (e.detail) root.querySelector("summary span").textContent = curatorStats(e.detail);
      root.querySelector(".au-brain-slot").innerHTML = brainPanel(e.detail?.brain);
      root.querySelector(".au-history-slot").innerHTML = historyCoverage(e.detail?.history);
      root.querySelector(".au-horizon-slot").innerHTML = horizonSummary(e.detail?.horizon);
      if (root.open) load();
    });
    async function load(offset = 0) {
      const ticket = ++request;
      const current = () => live() && root.open && request === ticket;
      const body = {op:"curator",offset,limit};
      if (filter?.path) body.path = filter.path;
      else if (filter?.query) body.query = filter.query;
      else if (filter) Object.assign(body,{group:filter.name,state:filter.state});
      if (filter?.branch != null) body.branch = filter.branch;
      box.textContent = "正在读取整理依据…";
      try {
        const data = await send(body,current);
        if (!current()) return;
        if (data?.offset !== offset || !Array.isArray(data.items) || typeof data.more !== "boolean") throw Error();
        if (root.dataset.view==="changes") {
          box.innerHTML = factHistory(data.evolution?.facts) + relationPanel(data.semantics) + changesView(data.evolution) || (data.knowledge?.building ?
            "<small>正在更新关系，稍后重新展开。</small>" : "<small>尚无可展示的演化关系。</small>");
          const timeline = box.querySelector(".au-evolution");
          if (timeline) timeline.open = true;
          bindRelations(box, data.semantics, current);
          return;
        }
        groups = list(data.groups).filter(g => typeof g?.name === "string" && g.name.trim() &&
          Object.hasOwn(groupNames,g.state) && integer(g.count) && Array.isArray(g.timeline) &&
          g.timeline.length && g.timeline.every(resolveRef));
        const selected = groups.find(g => g.name === filter?.name && g.state === filter.state);
        const dirs = list(data.directories).filter(d => validPath(d?.path) && integer(d.count));
        const profiles = list(data.profiles).filter(p => p?.name && typeof p.branch === "string" &&
          (!filter || (filter.state === "linked" && p.name === filter.name &&
            (filter.branch == null || p.branch === filter.branch))));
        const cards = profiles.map(profileCard).join("");
        const entries = data.items.map((row,i) => curatorRow(row,i,catalog?.enabled())).filter(Boolean);
        const categories = list(data.categories).filter(c => validPath(c?.path) &&
          ["local","astra"].includes(c.origin) && currentRefs(c));
        const agenda = list(data.agenda).filter(a => Object.hasOwn(planStates,a?.state) &&
          Object.hasOwn(brainGoals,a.goal) && currentRefs(a));
        const caption = filter?.query ? "搜索 · "+esc(filter.query) : filter?.path ? filter.path.map(esc).join(" › ") :
          filter ? [groupNames[filter.state],esc(filter.name),
            filter.branch == null ? "" : esc(filter.branch||"未指定分支")].filter(Boolean).join(" · ") : "";
        box.innerHTML = `<form class="au-lookup">
          <input type="search" aria-label="搜索知识分类和项目" placeholder="搜索专题、项目或证据主题" maxlength="80" value="${esc(filter?.query||"")}">
          <button type="submit" class="action">搜索</button>
          ${filter ? `<button type="button" data-all>全部记录</button><b>${caption}${integer(data.total) ? " · "+count(data.total)+" 条" : ""}</b>` : ""}
          </form>
          ${filter ? "" : knowledgeView(data.knowledge,dirs) + factHistory(data.evolution?.facts)
            + relationPanel(data.semantics) + changesView(data.evolution)}
          <div class="au-shelves">
          ${cards ? `<div><b>项目档案</b>${cards}</div>` : ""}
          ${filter ? "" : directoryTree(dirs)}</div>
          ${filter ? "" : horizonDetails(categories,agenda)}
          <div class="au-filter">
          ${catalog ? '<button type="button" class="action" data-excluded>查看及恢复已移出版本</button>' : ""}
          ${filter ? "" :
            groups.map((g,i) => `<button type="button" data-group="${i}">${groupNames[g.state]} · ${esc(g.name)} (${count(g.count)})</button>`).join("")}
          </div>
          ${selected ? `<details><summary>时间线依据</summary><div class="au-origin">${selected.timeline.map(r => versionLink(resolveRef(r))).join("")}</div></details>` : ""}
          <small role="status">${data.items.length ? "第 " + (offset/limit+1) + " 页" : "暂无整理明细"}
          ${entries.length < data.items.length ? " · 已隐藏无法核对当前版本或依据的条目" : ""}</small>
          ${entries.join("")}
          ${offset || data.more ? `<div class="au-filter">
            <button type="button" data-step="-1" ${offset ? "" : "disabled"}>上一页</button>
            <button type="button" data-step="1" ${data.more ? "" : "disabled"}>下一页</button></div>` : ""}`;
        bindRelations(box, data.semantics, current);
        box.querySelector(".au-lookup").onsubmit = e => {
          e.preventDefault();
          e.stopPropagation();
          if (!current()) return;
          const query = e.target.querySelector("input").value.trim();
          filter = query ? {query} : null;
          load();
        };
        box.onclick = e => {
          const button = e.target.closest("button");
          if (!button || !current()) return;
          if (button.dataset.step) return load(offset + Number(button.dataset.step)*limit);
          if (button.hasAttribute("data-excluded")) return catalog.showExcluded();
          if (button.hasAttribute("data-remove")) {
            const n = resolveRef(data.items[button.dataset.remove]);
            if (!n) return load();
            if (confirm("将「"+n.title+"」v"+n.revision+" 移出自动归库？只影响本版派生索引，原文保留，可恢复。"))
              catalog.showExcluded(n);
            return;
          }
          if (button.hasAttribute("data-category")) {
            const category = categories[button.dataset.category];
            if (!currentRefs(category)) return load();
            filter = {path:category.path};
          } else if (button.hasAttribute("data-path")) filter = {path:dirs[button.dataset.path].path};
          else if (button.hasAttribute("data-profile")) {
            const p = profiles[button.dataset.profile];
            filter = {name:p.name,branch:p.branch,state:"linked"};
          }
          else if (button.hasAttribute("data-all")) filter = null;
          else if (button.hasAttribute("data-group")) {
            const g = groups[button.dataset.group];
            if (!g.timeline.every(resolveRef)) return load();
            filter = {name:g.name,state:g.state};
          } else return;
          load();
        };
      } catch (e) {
        if (!current()) return;
        box.innerHTML = esc(failure(e)) + ' <button type="button">重新读取</button>';
        box.onclick = e => { if (current() && e.target.closest("button")) load(); };
      }
    }
    root.ontoggle = () => {
      if (root.open) return load();
      request++;
      filter = null;
      groups = [];
      box.onclick = null;
      box.replaceChildren();
    };
  }
  const flashRoute = route => text({
    standard:"直接补查", compact:"本地精简问题预查", anchor:"本地关键名称预查",
  }, route);
  const weight = n => typeof n === "number" && Number.isFinite(n) ? String(n) : "未知";
  const policyLine = p => `向量权重 ${weight(p?.weight)}，Flash 补查方式为「${flashRoute(p?.flash)}」`;
  const trialState = (r, o) => {
    if (r.state === "active") return id(r.id) && r.id === o.policy?.id ? "当前生效" : "暂未使用";
    return text({checking:"检查样本中", deciding:"Astra 选择方案中", validating:"独立验证中",
      previous:"已被新版替代", rolled_back:"已回退", kept:"沿用原策略", insufficient:"样本不足",
      rejected:"未通过验证", failed:"优化未完成", stale:"已失效", unchanged:"无需调整"}, r.state);
  };
  const trialReason = r => text({
    manual:r.state === "rolled_back" ? "本人回退" : "优先使用手动策略",
    regression:"检索效果下降", latency:"预查过慢或多次出错", evidence:"验证依据已变化", scope:"授权范围已变化",
    unchanged:"没有新增依据", error:"处理失败", unsafe:"未通过安全检查", insufficient:"可用样本不足",
    no_gain:"改善不足", keep:"Astra 选择保留", disabled:"已关闭自动优化",
  }, r.reason, text(reasons,r.reason,""));
  function optimizationState(o) {
    if (!o.enabled) return "未开启";
    if (o.active) return o.policy?.id ? "新策略已生效" : "已开启，沿用原策略";
    return text({manual:"手动策略优先", paused:"已暂停", scope:"待核对授权范围"},o.reason,"暂不可用");
  }
  function trialHistory(o) {
    const rows = list(o.history).filter(r => id(r?.id));
    if (!rows.length) return o.active ? "<small>尚无优化记录，等待每日整理。</small>" : "";
    return `<details class="au-optimization-history">
      <summary>优化记录<span> · ${esc(rows[0].day)} ${trialState(rows[0],o)}</span></summary>
      ${rows.map(r => {
        const why = trialReason(r), report = r.report, train = r.training;
        const usage = r.called ? integer(r.tokens) ? `SOTA 使用 ${count(r.tokens)} Token` : "SOTA 用量未知" : "未调用 SOTA";
        const diff = r.choice && r.choice !== "keep" && r.before && r.after
          ? r.before.weight !== r.after.weight
            ? `向量权重从 ${weight(r.before.weight)} 调整为 ${weight(r.after.weight)}`
            : `Flash 从「${flashRoute(r.before.flash)}」调整为「${flashRoute(r.after.flash)}」` : "";
        const result = integer(report?.n) && report.n > 0 ?
          `<small>独立回放 ${count(report.n)} 个样本，首条命中目标 ${count(report.before)} → ${count(report.after)}，无需 Flash 即命中 ${count(report.saved_before)} → ${count(report.saved_after)}，退步 ${count(report.regressions)}，风险 ${count(report.unsafe)}。</small>` : "";
        return `<div><strong>${esc(r.day)} · ${trialState(r,o)}</strong>${why && !(r.reason === "insufficient" && r.state === "insufficient") ? " · " + why : ""}
          ${diff ? `<small>候选改动 · ${diff}</small>` : ""}
          <small>训练集 ${count(r.train)} 个样本，独立验证集 ${count(r.holdout)} 个样本。${usage}。</small>
          ${integer(train?.n) && train.n > 0 ? `<small>训练回放首条命中目标 ${count(train.before)} → ${count(train.after)}，无需 Flash 即命中 ${count(train.saved_before)} → ${count(train.saved_after)}。</small>` : ""}
          ${result}<small>记录 ${r.id.slice(0,8)} · ${stamp(r.updated)} 更新</small></div>`;
      }).join("")}
    </details>`;
  }
  function optimization(d, write, settings = false) {
    const o = d.optimization;
    if (!o || typeof o.enabled !== "boolean" || typeof o.active !== "boolean") return "";
    const p = o.policy, usage = o.usage;
    const version = id(p?.id) ? `版本 ${p.id.slice(0,8)} · ` : "";
    const current = o.active ? `<small>${version}${policyLine(p)}。适用于 ${count(o.connections)} 个已配对连接。</small>` :
      o.reason === "manual" ? "<small>自动优化不会覆盖手动启用的排序策略。</small>" :
      o.reason === "scope" ? o.available && o.enabled ? "<small>授权范围已变。请关闭自动优化，核对连接后再开启。</small>" : "<small>请核对自动深查的连接、模型授权与每日整理状态。</small>" :
      o.reason === "paused" ? "<small>请核对后台和每日整理的暂停状态。</small>" :
      !o.available ? "<small>需要启用智能托管、自动深查和 每日整理。</small>" : "";
    const metrics = version && usage ? `<small>近 72 小时使用此版本 ${count(usage.reads)} 轮，本地预查 ${count(usage.preflight)} 轮，其中 ${count(usage.saved)} 轮省去 Flash，${count(usage.errors)} 轮出现异常。</small>` : "";
    const heading = `SOTA 检索优化 · ${optimizationState(o)}`;
    const history = trialHistory(o);
    if (!settings) return `<div class="au-optimization"><strong>${heading}</strong>${current}${metrics}${history}</div>`;
    const change = write && (o.enabled || (o.available && d.mode === "managed"));
    return `<div id="au-optimization" class="au-optimization">
      <div class="au-setting-row"><div><h3>${heading}</h3>${current}
        <small>每日最多调整一项。通过本地独立验证后自动启用，效果下降时自动回退。</small>
      </div><div class="au-actions">
        ${write && o.active && version ? `<button type="button" data-setting="optimization_rollback" data-policy="${p.id}">回退当前版本</button>` : ""}
        ${change ? `<button type="button" data-setting="optimization" data-enable="${o.enabled ? "no" : "yes"}">${o.enabled ? "关闭" : "开启"}自动优化</button>` : ""}
      </div></div>${metrics}${history}</div>`;
  }
  function feedback(d) {
    const f = d.learning?.feedback, r = d.deep_lookup?.review;
    if (!f || !integer(f.reads)) return "";
    const focus = {observe:"继续积累样本", scope:"核对项目范围和检索条件", revision:"核对修订后旧值是否退出",
      alias:"复查已确认的项目简称", rewrite:"复查 Flash 改写的效果", latency:"检查深查耗时", coverage:"核对新增知识能否在本地找到"};
    const summary = r?.state === "ok" ? text(focus, r.focus, "待核对") : text(briefStates,r?.state);
    const tokens = f.unknown_usage ? "，另有 " + count(f.unknown_usage) + " 次用量未知" : "";
    return `<details class="au-feedback">
      <summary><strong>读写联动</strong> · 近 ${count(f.hours)} 小时 · ${count(f.reads)} 轮读取 · ${count(f.written)} 轮写入生效</summary>
      <div>
        <p>本地直达 ${count(f.local)} 轮，Flash 补查 ${count(f.flash)} 轮，SOTA 深查 ${count(f.astra)} 轮。共 ${count(f.returned)} 轮返回记忆，其中 ${count(f.supplemented)} 轮通过补查增加了候选。</p>
        <p>${count(f.linked)} 轮收到同轮写入，${count(f.pending)} 轮有待审核内容。新增知识 ${count(f.new)} 条。发生修订时，原版本已返回 ${count(f.prior_returned)} 条，未返回 ${count(f.prior_absent)} 条。</p>
        <p>已确认的项目简称参与 ${count(f.alias)} 轮检索。自动深查超时 ${count(f.timeout)} 轮，已知用量 ${count(f.known_tokens)} Token${tokens}。</p>
        ${r ? `<p>Astra 复盘 · ${esc(r.day)} · ${summary}。本次依据为 ${count(r.counts?.reads)} 轮已确认的读写，${integer(r.tokens) ? count(r.tokens) + " Token" : "用量未知"}。</p>` : ""}
        <small>每个已配对连接最多保留最近 ${count(f.capacity)} 轮关联。客户端是否采用结果未知，新增和修订不计为漏召。</small>
        ${optimization(d,false)}
        <div class="au-actions">${action("召回记录","route calls","History","action")}${action("学习记录","route learning","ArrowRight","action")}
          ${d.optimization ? action("检索优化设置","route retrieval","SlidersHorizontal","action") : ""}</div>
      </div></details>`;
  }

  function home(d) {
    const { learning, events, managed } = d;
    const project = projectLine(d);
    const hints = sourceClues(d.recovery_hints, {related:"可能相关", duplicate:"可能重复", review:"需要复核"});
    const recent = learning.items.filter(i => id(i.id)).slice(0, 3);
    const ignored = learning.items.find(i => id(i.id) && i.status === "ignored" && i.reason);
    const skips = Object.entries(events.generation === d.generation ? events.reasons || {} : {}).filter(([k, n]) =>
      n && ["draft", "archived", "shared", "restricted", "no_grant", "input_limit", "superseded", "already_checked", "brief_override",
        "content_guard", "provider_scope", "neighbor_scope", "kept_local", "origin_unverified"].includes(k));
    const skip = ignored ? esc(ignored.reason) : skips.length
      ? text(reasons, skips[0][0]) + " × " + count(skips[0][1]) : "暂无近期跳过记录";
    const line = (cmd, label, value) => `<button type="button" data-cmd="${cmd}"><span>${label}</span><strong>${value}</strong>${I("ChevronRight")}</button>`;
    return `${modeBar(d,true,"全局自动整理")}
      ${feedback(d)}
      ${dailyView(d.daily, d.mode, d.sota)}
      ${catalogView(d.catalog)}
      ${curatorView(d.curator)}
      <div class="au-columns">
        <section class="au-recent"><div class="split"><h2>最近学习</h2><div>${action("为何没记录", "captureStatus", "", "action")}${action("全部记录", "route learning", "ArrowRight", "action")}</div></div>
        ${recent.map(i => `<button type="button" data-cmd="learning all ${i.id}">
          <span class="truncate">${esc(i.title || i.body || i.reason || text(learnStates, i.status))}</span>
          <b>${i.conflict && i.status === "pending" ? "冲突待审" : text(learnStates, i.status)}</b>
          <small class="truncate">${source(i)}</small><time>${stamp(i.occurred_at || i.created)}</time></button>`).join("")
        || `<p>暂无学习记录。${action("查看连接和上报情况", "automationScope", "", "action")}</p>`}</section>
        <section class="au-lines" aria-label="整理进展">
          ${line("route jobs", "后台任务", queueLine(d))}
          ${line("learning pending", d.sota?.delegated ? "Astra 学习队列" : "待审核记忆", `${count(learning.pending)} 条，含冲突 ${count(learning.conflicts)} 条`)}
          ${line("route batches", "SOTA 审核", "待核对与自动关联")}
          ${line(project.cmd, "项目变化", project.label)}
          ${line(ignored ? "learning ignored " + ignored.id : skips.length ? "route jobs" : "learning ignored", "跳过原因", skip)}
          ${line("route stats", "累计用量", spend(d.usage))}
        </section>
      </div>
      ${hints.length ? `<details class="au-recovery"><summary>可人工核对的历史线索 · ${hints.length} 条</summary>
        ${hints.join("")}</details>` : ""}`;
  }

  function captureStatus(d, c) {
    if (d.mode === "paused") return "全局暂停";
    if (!d.exceptions.capture) return "采集已关闭";
    if (!c.enabled) return "来源已关闭或未授权";
    if (!c.paired) return "配对未完成或已失效";
    if (!c.effective) return "当前不可采集";
    if (!c.activity) return "可采集，尚未收到上报";
    if (c.activity.pending > 0) return "上报时仍有待投递片段";
    if (c.activity.waiting > 0) return "上报时仍有待核对片段";
    return "可采集";
  }
  function activityReasons(reasons) {
    if (!reasons) return "";
    const labels = {
      missing_event: "会话或轮次标识缺失、无效", untrusted: "子会话或身份来源受限",
      unavailable: "本机身份信息暂时无法核验", scope: "工作目录或配置不符",
      unqualified: "没有适合长期保存的内容", incomplete: "缺少轮末同步",
      branch: "分支不明确或不受支持", consent: "明确拒绝或本轮暂停",
    };
    const rows = Object.entries(labels).filter(([k]) => integer(reasons[k]) && reasons[k] > 0);
    if (!rows.length) return "";
    return `<div class="au-diagnostics">
      <small>累计原因可能重叠，不能相加推算对话数或入库率。</small>
      <dl>${rows.map(([k,label]) => `<div><dt>${label}</dt><dd>${count(reasons[k])} 次</dd></div>`).join("")}</dl>
    </div>`;
  }
  function activity(c) {
    const a = c.activity;
    if (!a) return "<small>尚无设备上报，采集情况未知。</small>";
    const fields = {
      started: "启动", finished: "轮末", queued: "设备入队", accepted: "服务端接收", skipped: "跳过",
      blocked: "主动拒绝", identity: "身份或范围不符", offline: "离线", replayed: "补送",
      duplicate: "重复", filtered: "服务端过滤", disabled: "已禁用", expired: "过期", error: "错误",
    };
    return `<small>${stamp(a.received)} 收到设备快照，当时待核对 ${count(a.waiting)}，待投递 ${count(a.pending)}。</small>
      <small>累计上报 · ${Object.entries(fields).filter(([k]) => a[k] || ["started", "finished", "accepted"].includes(k))
        .map(([k, label]) => label + " " + count(a[k])).join(" · ")}</small>
      ${activityReasons(a.reasons)}`;
  }
  const activeMode = d => ["local","managed"].includes(d.mode);
  function filingRows(d) {
    return list(d.filing?.recent).filter(r => id(r?.note) && integer(r.revision) && r.source &&
      (r.source === d.project ? ["filed","private","review"].includes(r.state) :
        r.state === "filed" && r.target === d.project && d.mode !== "paused"));
  }
  async function inspectReference(d, box) {
    const output = box.querySelector("[role=status]");
    output.replaceChildren();
    if (!box.open) return;
    const ref = filingRows(d)[Number(box.dataset.reference)];
    if (!ref || ref.source === d.project) return;
    const text = document.createElement("p");
    output.append(text);
    text.textContent = "正在核对引用权限…";
    const current = session(text);
    const live = () => current() && box.open && box.closest(".au-destinations").open;
    try {
      const fresh = await read(live);
      if (!live()) return;
      const match = filingRows(fresh).find(r => r.note === ref.note && r.revision === ref.revision &&
        r.source === ref.source && r.target === ref.target && r.topic === ref.topic);
      text.textContent = !match ? "引用已变化或不可见，请刷新。" :
        typeof match.excerpt === "string" && match.excerpt ? Array.from(match.excerpt).slice(0,240).join("") : "暂无可见原文。";
    } catch {
      if (live()) text.textContent = "暂时无法核对引用，请稍后再试。";
    }
  }
  const filingScope = "仅处理授权后本人主会话的新私人记忆，须有已配对客户端的可核验学习回执，且项目明确。普通 API 写入不会自动归库。项目不明确时，记忆只保留在原库。";
  function filingView(d, writable) {
    const f = d.filing;
    if (!f) return "";
    const rules = list(f.rules).filter(r => id(r.id));
    const unused = list(f.topics).filter(t => t && !rules.some(r => r.topic === t));
    const targets = list(f.targets).filter(t => t && t !== d.project);
    const options = items => items.map(v => `<option value="${esc(v)}">${esc(v)}</option>`).join("");
    const labels = {filed:"已归库", private:"保留原库", review:"待核对"};
    const recent = filingRows(d);
    return `<section>
      <div class="ac-between"><h3>跨空间私人归库</h3><small>${rules.length} 条规则</small></div>
      <small>${filingScope}目标空间仅保留本人可见的私人引用，不共享。</small>
      ${recent.length ? `<details class="au-destinations"><summary>核对最近去向 · ${recent.length} 条</summary>
        ${recent.map((r,i) => {
          const n = id(r.note) && noteFor(r.note);
          const canRead = r.source === d.project && n && n.scope === "private" && n.owner === d.owner &&
            n.status === "active" && n.revision === r.revision;
          return `<div class="ac-line"><div><b>${esc(r.title)} · v${count(r.revision)}</b>
            <small>${labels[r.state]} · ${esc(r.topic || "项目待核对")} · ${esc(r.source)}${r.state === "filed" && r.target ? " → " + esc(r.target) : ""}</small>
            <small>${esc(r.reason || "未提供归库原因")}</small>
            ${r.source !== d.project ? `<details data-reference="${i}"><summary>只读引用 · 查看原句</summary>
              <div role="status"></div><small>如需查看历史或修改，请切换到来源空间「${esc(r.source)}」。</small>
              ${action("切换空间","spacesDialog","Folder","action")}</details>` : ""}</div>
            ${canRead ? action("版本依据","historyFor " + r.note,"History","action") : ""}</div>`;
        }).join("")}</details>` : "<small>暂无可核对的归库记录。</small>"}
      ${rules.map(r => `<div class="ac-line"><div><b>${esc(r.topic)}</b><small>${esc(d.project)} → ${esc(r.target)}</small></div>
        ${writable ? `<button type="button" data-setting="unfile_rule" data-rule="${r.id}">撤销规则</button>` : ""}</div>`).join("")}
      ${!targets.length ? "<small>没有已授权的其他私人空间，记忆仍可保存在本空间。</small>" : !unused.length ? "<small>暂无可新增规则的项目。</small>" :
        writable && activeMode(d) ? `<form data-setting="file_rule"><label>来源项目<select name="topic" required>
          <option value="">选择项目</option>${options(unused)}</select></label>
          <label>目标空间<select name="target" required><option value="">选择空间</option>${options(targets)}</select></label>
          <button type="submit">授权归库</button></form>` : ""}
    </section>`;
  }
  const archiveScope = "包含已授权且来源可核验的当前私人存量记忆，敏感和受限内容不入档。仅有云端授权不会自动开启档案。";
  function archiveCoverage(a) {
    if (a.available !== true || a.enabled !== true || a.pending !== false || a.error !== "" || !a.coverage) return "";
    const {total, scope, content, conflict} = a.coverage;
    if (![a.count, total, scope, content, conflict].every(integer) ||
        a.count + scope + content + conflict !== total) return "";
    const labels = {format:"格式限制", sensitive:"敏感内容", instruction:"指令类内容", other:"其他限制"};
    const reasons = a.coverage.reasons;
    const parts = reasons && typeof reasons === "object" && !Array.isArray(reasons) ? Object.entries(reasons) : [];
    const valid = content > 0 && parts.every(([key,n]) => Object.hasOwn(labels,key) && integer(n)) &&
      parts.reduce((sum,[,n]) => sum+n,0) === content;
    return `<small class="au-coverage">当前有效私人记忆共 ${count(total)} 条。未入档的记忆中，来源、权限等条件未满足 ${count(scope)} 条、内容限制 ${count(content)} 条、冲突待确认 ${count(conflict)} 条。</small>
      ${valid ? `<section class="au-exclusions"><h3>内容限制明细</h3>
        <small>${parts.filter(([,n]) => n).map(([key,n]) => labels[key]+" "+count(n)+" 条").join(" · ")}</small></section>` : ""}`;
  }
  const writableSettings = d => d && /^[a-f0-9]{64}$/.test(d.settings_version) && integer(d.generation);
  const resumeMode = d => d.mode === "paused" && d.suspended === true &&
    ["legacy","local","managed"].includes(d.resume_mode) ? d.resume_mode : "";
  const statusLine = '<small role="status" tabindex="-1"></small>';
  function modelState(d, key) {
    const p = d.providers.find(item => item.key === key);
    if (!p) return "状态未知";
    if (!p.configured && !p.authorized) return p.configured === false ? "未配置" : "配置待核对";
    if (p.available === false || p.configured === false) return "暂不可用";
    if (d.roles?.[key]?.valid === false) return "需核对绑定";
    if (p.authorized !== true) return "已配置，未授权";
    if (d.mode === "paused") return "已授权，后台暂停";
    if (d.mode !== "managed") return "已授权，托管未启用";
    return "已授权";
  }
  function modelRows(d) {
    return `<dl class="au-models">
      <dt>SOTA</dt><dd>规划复杂检索，整理长期变化与冲突</dd><dd>${modelState(d,"astra")}</dd>
      <dt>Flash</dt><dd>改写查询，提炼片段与分类</dd><dd>${modelState(d,"flash")}</dd>
      <dt>本地向量</dt><dd>检索相近记忆，辅助比对</dd><dd>仅本地处理</dd>
    </dl>`;
  }
  function lookupSummary(d) {
    const l = d.deep_lookup, opt = d.optimization;
    if (!Array.isArray(l?.active) || !integer(l.granted)) return "检索状态待核对";
    return [
      l.active.length ? `${count(l.active.length)} 个连接开启深查` : l.granted ? "深查已暂停" : "本地召回",
      opt && (opt.active ? "SOTA 自动优化" : "检索优化" + optimizationState(opt))
    ].filter(Boolean).join(" · ");
  }
  function managedLink(d) {
    return d.suspended ? action("查看暂停状态","route settings","ArrowRight","action") :
      action("智能托管授权","automation","ShieldCheck","action");
  }
  function lookupSettings(d, write) {
    const l = d.deep_lookup;
    if (!l || !integer(l.granted) || !Array.isArray(l.active) || !Array.isArray(l.eligible)) return "";
    const n = l.active.length, available = l.eligible.length;
    const state = n ? `${count(n)} 个连接已开启` : l.granted ? "已暂停" : "未开启";
    const labels = connections(d).filter(c => l.eligible.includes(c.id));
    const details = labels.map(c => `<small>${source(c)} · ${l.active.includes(c.id) ? "已开启" : "仅本地召回"}</small>`).join("");
    return window.recallSettings.row("settingsRetrieval","智能检索",lookupSummary(d),`<section id="au-deep-lookup">
      <div class="au-setting-row"><div><h3>自动深查 · ${state}</h3>
        <small>优先在本地召回。证据不足时由 Flash 补查，跨期决策由 SOTA 规划检索。</small>
      </div><div class="au-actions">
        ${write && available > n && labels.length === available && d.mode === "managed"
          ? `<button type="button" data-setting="deep_lookup" data-enable="yes">${n ? "纳入新连接" : "开启自动深查"}</button>` : ""}
        ${write && l.granted ? '<button type="button" data-setting="deep_lookup" data-enable="no">关闭自动深查</button>' : ""}
      </div></div>
      <section><h3>范围与外发内容</h3>
        ${details || `<small>需要为已配对的 Codex 或 Hermes 授权两个模型。</small>${managedLink(d)}`}
        <small>仅发送本轮通过检查的短问题。记忆正文留在本地核对。每日整理开启时，SOTA 还可复盘读写汇总数字。两类调用分别计费。</small>
        <small>新增和重新配对的连接需要另行开启。当轮要求仅本地或拒绝召回时，自动深查停用。</small>
      </section>${optimization(d,write,true)}</section>`);
  }
  function privacyView(d) {
    if (!d) return '<div class="au-settings"><small role="status" tabindex="-1">暂时无法读取模型授权，请刷新。</small></div>';
    const sources = connections(d).filter(c => c.authorized).length;
    const change = d.suspended ? resumeMode(d) === "managed" : true;
    return `<div class="au-settings au-privacy">${statusLine}
      <section><div class="au-setting-row"><div><h3>全局授权 · ${modes[d.mode]}</h3>
        <small>${d.suspended ? "后台已暂停，当前仅能撤回授权。" : esc(modeDetail(d))}</small></div>
        <div class="au-actions">
          ${change ? action(d.suspended ? "撤回托管授权" : "管理授权","automation","ShieldCheck","action") : ""}
        </div></div>
        ${d.daily?.full_read ? "<small>已授权每日全库读取，与普通托管独立。</small>" : ""}
      </section>
      ${window.recallSettings.row("settingsGrants","模型与来源",`${count(sources)} 个已授权来源`,`
        ${modelRows(d)}
        <small>普通托管已授权 ${count(sources)} 个已配对来源${d.existing ? "和 " + count(d.existing.authorized) + " 条存量记忆" : ""}。调用前会再次核对授权和内容限制。</small>
        <small>每日${integer(d.daily?.hour) && d.daily.hour <= 23 ? dailyClock(d.daily,d.mode) : "整理范围待核对"}。${d.daily?.full_read ? "全库读取已单独授权，所选强模型可分批读取获准的历史正文，不限于普通托管范围。" : ""}</small>
        <div class="au-actions">${action("查看来源与例外","automationScope","SlidersHorizontal","action")}
        ${d.deep_lookup ? action(`自动深查 · ${count(d.deep_lookup.active?.length)} 个连接`,"route retrieval","ArrowRight","action") : ""}</div>`)}
      </div>`;
  }
  function gatewayView(g,write) {
    if (!g) return "<h2>模型角色与审核</h2>";
    if (g.error) return "<p>无法读取已加密的模型连接，请检查服务端密钥。</p>";
    const button=(op,title,id="")=>`<button type="button" data-gateway="${op}" data-ref="${esc(id)}" ${write?"":"disabled"}>${title}</button>`;
    return `<div class="mg-panel">
      <div class="mg-line"><h2>模型角色与审核</h2><div class="mg-actions">${button("api","接入 API")}${button("login","Continue with ChatGPT")}</div></div>
      <small>接入 OpenAI 兼容接口，或通过 ChatGPT 授权使用套餐额度。</small>
      ${g.accounts.map(a=>`<div class="mg-line"><span>ChatGPT · ${esc(a.id.slice(-6))} · ${a.active?"已登录":"已退出"}</span>
        <div class="mg-actions">${a.active?button("account","选择模型",a.id)+button("logout","退出",a.id):button("login","重新登录",a.id)}</div></div>`).join("")}
      ${g.accounts.length?'<a href="https://chatgpt.com/settings/usage" target="_blank" rel="noopener noreferrer">管理 ChatGPT 用量</a>':""}
      ${g.routes.map(r=>`<div class="mg-line"><div>${esc(r.model)}<small>${esc(r.host)} · ${esc(r.channel)} ${esc(r.account.slice(-6))} · 连接 ${esc(r.ref)}</small></div>${button("remove","移除",r.slot)}</div>`).join("")}
      <small role="status" tabindex="-1"></small>
    </div>`;
  }
  function rolePicker(d, role, write) {
    const state = d.roles?.[role];
    if (!Array.isArray(state?.options)) return "";
    const light = role === "flash", label = light ? "Flash" : "SOTA";
    const current = state.valid && state.options.find(o => o.slot === state.slot);
    const enabled = write && state.available && state.options.length;
    const unconfigured = !state.options.length && d.providers.some(p => p.key === role && p.configured === false);
    const hint = current ? "当前使用 " + esc(current.model) + " · " + esc(current.host) :
      unconfigured ? "未配置，请先接入模型。" : "绑定需核对，已停止此角色的新调用。";
    const description = light ? "片段分类、关联初筛和查询改写" : "草稿审核、入库关联、全库整理和复杂检索";
    return `<form class="role-picker" data-setting="model_role" data-role="${role}">
      <div><label for="model-${role}">${label} · ${light ? "快速处理" : "深度分析"}</label>
        <small>${description}</small></div>
      <div class="role-select"><select id="model-${role}" name="slot" required ${enabled ? "" : "disabled"}>
        ${current ? "" : '<option selected disabled value="">请选择已接入的模型</option>'}
        ${state.options.map(o => `<option value="${esc(o.slot)}" ${current===o ? "selected" : ""}>${esc(o.model)} · ${esc(o.host)}${o.ref?" · "+esc(o.channel)+" "+esc(o.ref):""}</option>`).join("")}
      </select>
      <small>${hint}</small></div>
      <button type="submit" ${enabled ? "" : "disabled"}>保存 ${label}</button>
      ${!unconfigured && !state.available ? `<small>${modelState(d,role)}</small>` : ""}
    </form>`;
  }
  function strongReview(d,write) {
    const s = d.sota;
    if (!s || !Array.isArray(s.options)) return "";
    const options = s.options, active = s.valid && options.find(o => o.slot === s.slot);
    const eligible = write && s.available && !!active;
    const editors = rolePicker(d,"flash",write) + rolePicker(d,"astra",write);
    return `<section class="model-settings" id="settingsSota">
      ${gatewayView(d.gateway,write)}
      ${editors}
      ${managedLink(d)}
      <small>两个角色可使用同一模型。按角色沿用预算，实际费用取决于所选模型。单独授权的问答、图片和旧版计划保持原设置。</small>
      <div class="dk-row"><h3>SOTA 审核</h3>
      ${action("查看审核","route batches","ArrowRight","action")}</div>
      ${active && active.slot!==d.roles?.astra?.slot ? `<small>已单独指定审核模型 ${esc(active.model)}，保存 SOTA 角色后统一生效。</small>` : ""}
      ${s.instant ? `<p>入库关联 · ${s.valid && s.available && s.automatic ? "已启用" : "已暂停"}<small>私人记忆生效后，后台最多选取 6 条相关记忆交给强模型核对。每日全库整理继续补漏。</small></p>` : ""}
      <form data-setting="sota_review">
        <input type="hidden" name="slot" value="${esc(s.slot)}">
        <fieldset ${eligible ? "" : "disabled"}><legend>低风险关系</legend>
          <label><input type="radio" name="mode" value="auto" ${s.automatic ? "checked" : ""}>自动关联到私人图谱</label>
          <label><input type="radio" name="mode" value="manual" ${s.automatic ? "" : "checked"}>逐条人工复核</label>
        </fieldset>
        <fieldset ${eligible ? "" : "disabled"}><legend>私人草稿</legend>
          <label><input type="checkbox" name="drafts" ${s.drafts ? "checked" : ""}>自动审核已核对来源的 Codex 项目需求</label>
          <small>只发送通过外发检查的精选需求和对应用户原话。来源核验通过的低风险需求可以生效，完全重复的草稿归档。</small>
          <label><input type="checkbox" name="delegated" ${s.delegated ? "checked" : ""} ${active?.slot==="astra" ? "" : "disabled"}>由 Astra 做最终决定</label>
          <small>接管本空间现有和新增的私人草稿、学习候选与整理建议。依据不足时不采纳，受限内容仅在本地处理。原文和决定可追溯。关闭后恢复原审核方式。</small>
        </fieldset>
        ${eligible ? '<button type="submit" class="primary">保存审核设置</button>' : `<small>需先核对全库整理授权与运行状态。</small>${action("每日整理","route daily","ArrowRight","action")}`}
      </form></section>`;
  }
  function dailySettings(d, write) {
    const daily = d.daily;
    if (!daily || !integer(daily.hour) || daily.hour > 23)
      return '<section><h3>每日整理</h3><small>暂时无法读取计划，请刷新后核对。</small></section>';
    const available = write && daily.available === true && d.mode === "managed";
    const full = daily.full_read === true;
    return window.recallSettings.row("settingsDaily","每日整理","",`<section class="au-daily-setting">
      <div class="au-setting-row"><div><h3>整理时间</h3>
        <small>${dailyClock(daily,d.mode)}</small></div>
        ${available ? `<form data-setting="astra_daily">
          <label><span>北京时间</span><select name="hour">
            ${Array.from({length:24},(_,h)=>`<option value="${h}" ${daily.hour === h ? "selected" : ""}>${dailyHour(h)}</option>`).join("")}
          </select></label>
          <button type="submit">${daily.enabled ? "保存时间" : "开启每日整理"}</button>
          ${daily.enabled && typeof daily.paused === "boolean" ? `<button type="button" data-setting="daily_pause">${daily.paused ? "恢复每日整理" : "暂时停跑"}</button>` : ""}
        </form>` : managedLink(d)}
      </div>
      <section id="au-daily-access"><h3>${full ? "全库授权与撤销" : "整理范围与授权"}</h3>
        <small>${full ? dailyScope : "普通整理仅将当前空间获准的证据配对交给 SOTA 复核。"}</small>
        ${full ? `<small>${dailyRevoke}</small>` : ""}
        ${write && daily.enabled ? `<button type="button" class="au-revoke" data-setting="astra_daily">${full ? "撤销全库授权并关闭" : "关闭每日整理"}</button>` : ""}
      </section>
    </section>`);
  }
  function modelSummary(d, unlimited) {
    const enabled = key => d.providers.some(p => p.key === key && p.authorized && p.configured && p.available !== false);
    const roles = [enabled("astra") && "SOTA 规划", enabled("flash") && "Flash 执行", "本地向量检索"];
    const budget = typeof unlimited === "boolean" ? unlimited ? "每日不限额" : "已设预算" : "";
    const role = d.mode === "managed" ? roles.filter(Boolean).join(" · ") : d.mode === "paused" ? "后台已暂停" : modes[d.mode];
    return [role,budget].filter(Boolean).join(" · ");
  }
  // Only the overview is mounted by default. Each link keeps its existing
  // hash and loads its own editable snapshot after navigation.
  function settingsIndex(d, unlimited, advanced) {
    const link = (key, title, hint) => `<button type="button" data-cmd="route ${key}">
      <strong>${title}</strong><small>${esc(hint)}</small>${I("ChevronRight")}</button>`;
    const daily = d.daily;
    const schedule = integer(daily?.hour) && daily.hour <= 23 ? dailyClock(daily,d.mode,false) : "计划待核对";
    const roles = `SOTA 规划（${modelState(d,"astra")}） · Flash 执行（${modelState(d,"flash")}） · 本地向量检索`;
    return `<div class="settings-index">
      ${link("writing","采集与入库策略",window.recallLearning?.policySummary?.(d) || "入库策略待核对")}
      ${link("daily","每日整理",schedule)}
      ${link("sota","模型与审核",roles)}
      ${link("retrieval","智能检索",lookupSummary(d))}
      ${link("limits","用量与预算",typeof unlimited !== "boolean" ? "预算待核对" : unlimited ? "每日不限额" : "已设预算")}
      ${link("advanced","归档与维护",advanced || "复核周期、私人归库与档案")}
    </div>`;
  }
  function settingsView(d, extra = {}) {
    if (!d) return '<div class="au-settings"><small role="status" tabindex="-1">暂时无法读取后台整理状态，请刷新。</small></div>';
    const { archive:a, cadence:c } = d;
    const write = writableSettings(d);
    const editing = write && activeMode(d);
    const resume = resumeMode(d);
    const days = (name, title, value) => `<label>${title}（天）<input type="number" name="${name}"
      min="1" max="90" step="1" required value="${integer(value) ? value : ""}" ${editing ? "" : "disabled"}></label>`;
    const row = window.recallSettings.row;
    const effective = d.connections.filter(c => c.effective).length;
    const scope = d.exceptions.capture === false ? "空间采集已关闭" :
      effective ? `${count(effective)} 个连接可采集` : "暂无可采集的连接";
    const excluded = d.connections.filter(c => c.updated && c.enabled === false && ["codex","hermes"].includes(c.channel)).length;
    const hint = activeMode(d) ? `${scope}${excluded ? `，${count(excluded)} 个连接已单独关闭` : ""}。设备和项目的例外设置优先。` : modeDetail(d);
    const advanced = [
      a?.error && "档案同步未完成", d.filing?.rules?.length && `${count(d.filing.rules.length)} 条归库规则`,
      a?.enabled && "已启用归档"
    ].filter(Boolean).join(" · ");
    const globalRow = `<section class="au-setting-row settings-global"><div><h3>全局模式 · ${modes[d.mode]}</h3>
        <small>${esc(hint)}</small>
        ${!write ? "<small>无法核对设置版本，请刷新后再修改。</small>" : ""}
      </div><div class="au-actions">
        ${write && typeof d.suspended === "boolean" && (resume || d.mode !== "paused") ?
          `<button type="button" data-setting="suspend">${resume ? "恢复" + modes[resume] : "暂停后台"}</button>` : ""}
        ${!d.suspended ? action("模式与授权","automation","SlidersHorizontal","action") : ""}
      </div></section>`;
    const body = extra.overview ? settingsIndex(d,extra.unlimited,advanced) : `
      ${window.recallLearning?.settingsView?.(d,write) || "<section><h3>自动入库策略</h3><small>暂时无法读取，请刷新设置。</small></section>"}
      ${strongReview(d,write)}
      ${dailySettings(d,write)}
      ${lookupSettings(d,write)}
      ${row("settingsLimits","用量与预算",modelSummary(d,extra.unlimited),`
        <div class="au-setting-row"><h3>模型分工</h3>${action("隐私与例外","route privacy","ShieldCheck","action")}</div>
        ${modelRows(d)}${extra.limits || ""}`)}
      ${row("settingsAdvanced","归档与维护",advanced || "复核、归库与维护",`
      ${c ? `<section class="mg-part" id="au-cadence"><h3>本地复核周期</h3>
        <small>${editing ? "每 1 至 90 天复核一次，冲突间隔不能长于常规间隔。" : "仅本地或智能托管模式可修改复核周期。"}</small>
        <form data-setting="cadence">${days("review_days","常规复核",c.review_days)}${days("conflict_days","冲突复核",c.conflict_days)}
          ${editing ? '<button type="submit">保存周期</button>' : ""}</form></section>` : ""}
      ${d.filing ? `<section class="mg-part" id="au-filing"><h3>跨空间私人归库</h3>${filingView(d,write)}</section>` : ""}
      ${a ? `<section class="mg-part" id="au-archive"><h3>受管 Markdown 档案</h3>
        <section class="ac-between"><div><small>${a.enabled ? "已启用" : "未启用"} · ${count(a.count)} 份副本${a.pending ? " · 等待同步" : ""}
        ${a.error ? " · 同步未完成，请核对服务状态" : ""}</small>
        ${archiveCoverage(a)}
        <small>${archiveScope}</small>
        <small>${!a.available ? "服务端档案目录不可用。" : d.suspended ? "暂时停止同步，已有授权和受管副本保留。" :
          "副本保存在 EternityX 服务器的私人目录，关闭归档时会清理副本并保留原记忆。"}</small></div>
        ${write && a.available && (a.enabled || editing) && typeof a.enabled === "boolean" ? `<button type="button" ${a.enabled ? 'class="au-revoke"' : ""} data-setting="archive">${a.enabled ? "关闭并清理副本" : "启用档案"}</button>` : ""}
      </section></section>` : ""}
      ${extra.maintenance || ""}${extra.plans || ""}`)}`;
    return `<div class="au-settings au-controls">${statusLine}${globalRow}${body}</div>`;
  }
  // Consent binds to this mounted view and its exact settings version. Never
  // replay an ambiguous write or preserve stale permissions after a conflict.
  const committing = new WeakSet();
  async function changeSetting(d, element, mounted) {
    if (!writableSettings(d) || committing.has(d)) return;
    const validSession = session(element);
    const live = () => mounted() && validSession() && d.project === store.project && d.owner === store.user;
    if (!live()) return;
    const op = element.dataset.setting;
    const stopDaily = op === "astra_daily" && element.tagName === "BUTTON" && d.daily?.enabled;
    const stopOptimization = op === "optimization" && d.optimization?.enabled === true;
    const learning = op === "learning_capture" || op === "learning_policy";
    if (!activeMode(d) && op !== "suspend" && !learning && op !== "unfile_rule" && !stopDaily && !stopOptimization &&
        !(op === "archive" && d.archive?.enabled) && !(op === "deep_lookup" && d.deep_lookup?.granted)) return;
    const body = {op, generation:d.generation, settings_version:d.settings_version, consent:true};
    const scope = `「${d.project}」中 ${d.owner}`;
    let prompt, change;
    if (op === "suspend") {
      const resume = resumeMode(d);
      if (typeof d.suspended !== "boolean" || d.mode === "paused" && !resume || d.suspended && !resume) return;
      body.paused = !resume;
      prompt = resume ? `恢复${scope}的「${modes[resume]}」？系统会重新核对来源、版本和授权，只恢复仍有效的任务。` +
        (resume === "local" ? "后台仅在本地处理。" : "获准的后台模型任务可能产生费用。") +
        (d.daily?.paused ? "每日整理仍保持停跑。" : "") :
        `暂停${scope}的后台整理？所有连接将停止自动采集、写入、分析和定时外发。保留既有授权、计划、建议和档案，手动查询与保存仍可用。已发出的调用按实际用量计费。`;
    } else if (op === "optimization" && d.optimization) {
      const o = d.optimization;
      body.enabled = element.dataset.enable === "yes";
      if (body.enabled === o.enabled || typeof o.enabled !== "boolean") return;
      if (body.enabled) {
        if (d.mode !== "managed" || o.available !== true || !integer(o.connections) || !o.connections) return;
        prompt = `为${scope}开启 SOTA 检索优化？适用于已开启自动深查的 ${count(o.connections)} 个配对连接。\n\n每日整理时，所选 SOTA 模型可根据汇总数字选择一项向量排序或 Flash 补查路径调整。优化请求只发送统计和策略选项，调用可能产生费用。\n\n本地独立验证通过后自动启用，效果下降时自动回退。手动排序策略优先。`;
      } else {
        prompt = `关闭${scope}的检索优化？自动调整将停止，恢复原有检索策略。手动策略和自动深查设置保留，已发出的请求按实际用量计费。`;
      }
    } else if (op === "optimization_rollback" && d.optimization) {
      const o = d.optimization, current = o.policy;
      if (!o.enabled || !o.active || !id(current?.id) || current.id !== element.dataset.policy) return;
      body.id = current.id;
      const prior = list(o.history).find(r => r?.id === body.id)?.before;
      const previous = prior ? `上一版为${policyLine(prior)}。` : "";
      prompt = `回退${scope}当前的检索策略 ${body.id.slice(0,8)}？\n\n当前为${policyLine(current)}。${previous}\n\n只回退当前版本，若上一版已失效，则恢复原有策略。每日自动优化保持开启。`;
    } else if (op === "deep_lookup" && d.deep_lookup) {
      const l = d.deep_lookup;
      body.enabled = element.dataset.enable === "yes";
      const clients = connections(d).filter(c => l.eligible.includes(c.id));
      if (body.enabled && (!clients.length || clients.length !== l.eligible.length || d.mode !== "managed")) return;
      const labels = clients.map(c => [
        window.recallDevices.computer(c) || "设备未知", window.recallDevices.program(c) || c.channel,
        window.recallDevices.agent(c) || "Agent 未知", "尾号 " + c.id.slice(-6),
      ].join(" · ")).join("\n");
      prompt = body.enabled ? `为${scope}的以下连接开启自动深查？\n\n${labels}\n\n本地证据不足或需要核对复杂决策时，EternityX 可将本轮合规短问题发送至所选 Flash 或 SOTA 模型。实际检索在本地完成。开启每日整理后，SOTA 还可收到读写汇总数字。调用可能产生费用。新连接需另行授权。${d.optimization?.enabled ? "更改范围将关闭自动优化，需重新开启。" : ""}` :
        `关闭${scope}所有连接的自动深查和读写复盘？${d.optimization?.enabled ? "自动检索优化也将停止。" : ""}本地召回与原有每日整理保留，已发出的调用仍按实际用量计费。`;
    } else if (op === "model_role") {
      const role=element.dataset.role, state=d.roles?.[role], slot=new FormData(element).get("slot");
      const picked=state?.options?.find(o => o.slot===slot);
      if (!state?.available || !picked || !["flash","astra"].includes(role)) return;
      if (state.valid && state.slot===slot && (role==="flash" || d.sota?.slot===slot && d.sota.valid))
        throw Error("当前已在使用这个模型。");
      Object.assign(body,{role,slot});
      const purpose=role==="flash" ? "Flash 片段分类、关联初筛和查询改写" :
        "SOTA 草稿审核、入库关联、每日全库整理、复杂检索及检索优化";
      prompt=`确认将${scope}的${purpose}切换至 ${picked.model}？\n\n服务地址 ${picked.host}${picked.ref?" · "+picked.channel+" · 连接 "+picked.ref:""}\n已获准的相关文本和检索信息将按原范围发送到此服务。可能产生费用，保留原有预算与审核规则。不会重发历史任务。`;
    } else if (op === "sota_review") {
      const form = new FormData(element), s = d.sota;
      const model = s?.options?.find(o => o.slot === form.get("slot"));
      if (!s?.available || !model) return;
      body.slot = model.slot;
      body.automatic = form.get("mode") === "auto";
      body.delegated = form.has("delegated");
      body.drafts = body.delegated || form.has("drafts");
      const switching = !s.valid || s.slot !== body.slot;
      if (!switching && body.automatic === s.automatic && body.drafts===!!s.drafts && body.delegated===!!s.delegated) throw Error("审核设置没有变化。");
      prompt = (switching ? `确认授权 ${model.host} 上的 ${model.model} 从下一轮起审核${scope}的每日全库范围？获准正文会按原规则脱敏后发送，可能产生模型费用。不会重发历史任务。` :
        `确认修改${scope}的 SOTA 审核设置？`) +
        (body.drafts ? "允许发送精选需求和经核验的对应用户原话供强模型审核，可能产生费用，低风险草稿可自动生效。" : "关闭新草稿自动审核。") +
        (body.delegated ? "授权 Astra 审核现有和未来的学习片段与整理建议，自动采纳或不采纳，无需逐条确认。" : "") +
        (body.automatic ? "有依据的低风险关系自动显示在私人图谱。" : "已有自动关联也会回到人工复核，保留本人决定。");
    } else if (op === "daily_pause") {
      if (!d.daily?.enabled || !d.daily.available || d.mode !== "managed" || typeof d.daily.paused !== "boolean") return;
      body.paused = !d.daily.paused;
      const daily = `每日${d.daily.full_read ? "全库整理" : "普通配对"}`;
      prompt = body.paused ? `暂停${scope}的 ${daily}？${d.optimization?.enabled ? "检索优化也将暂停。" : ""}保留北京时间 ${dailyHour(d.daily.hour)} 的计划和原授权，其他后台任务继续运行。` :
        `恢复${scope}的 ${daily}？每天北京时间 ${dailyHour(d.daily.hour)} 按有效授权处理，可能产生模型费用。当天已完成的任务不会重复执行。`;
    } else if (learning) {
      change = window.recallLearning?.settingsChange(d,element);
      if (!change) return;
      prompt = change.prompt;
    } else if (op === "file_rule") {
      const { topic, target } = Object.fromEntries(new FormData(element));
      if (!topic || !target || target === d.project || !d.filing.targets.includes(target) ||
          !d.filing.topics.includes(topic) || d.filing.rules.some(r => r.topic === topic)) throw Error("请重新核对项目和目标空间。");
      Object.assign(body,{topic,target});
      prompt = `授权${scope}将「${topic}」自动归入「${target}」？${filingScope}仅建立本人可见的私人引用，不移动原文，不共享。临时暂停会保留归库规则。`;
    } else if (op === "unfile_rule") {
      const rule = d.filing.rules.find(r => r.id === element.dataset.rule);
      if (!rule) return;
      body.id = rule.id;
      prompt = `撤销${scope}的「${rule.topic}」归库规则？「${rule.target}」中的对应引用将立即隐藏，原文保留。`;
    } else if (op === "archive" && d.archive.available) {
      body.enabled = !d.archive.enabled;
      prompt = body.enabled ? `为${scope}启用持续归档？EternityX 服务器将在限本人访问的目录持续写入可读的 Markdown 副本。${archiveScope}退出登录后仍会同步。` :
        `停止${scope}的归档并清理受管 Markdown 副本？原记忆保留，重新启用需要再次授权。`;
    } else if (op === "astra_daily" && d.daily) {
      const value = stopDaily ? d.daily.hour : new FormData(element).get("hour");
      if (value === "" || value === null || !integer(Number(value)) || Number(value) > 23 ||
          !stopDaily && (!d.daily.available || d.mode !== "managed")) return;
      const hour = Number(value);
      if (!stopDaily && d.daily.enabled && d.daily.hour === hour) throw Error("整理时间没有变化。");
      Object.assign(body,{hour,enabled:!stopDaily});
      const full = d.daily.full_read === true;
      prompt = stopDaily ? `关闭${scope}的 每日整理？${full ? "这将撤销全库读取授权，重新开启只会恢复普通整理。" : ""}${d.optimization?.enabled ? "检索优化将关闭，恢复原有策略。" : ""}待发任务停止，依赖此授权的建议失效。原文和已发生的用量保留。` :
        `将${scope}的${full ? "全库整理" : "普通配对"}设为每天北京时间 ${dailyHour(hour)}？` +
        (d.daily.paused ? "计划保持停跑，原授权保留。" : "按现有授权处理，可能产生模型费用。当天已完成的任务不会重复执行。");
    } else if (op === "cadence") {
      const review = element.elements.review_days.valueAsNumber, conflict = element.elements.conflict_days.valueAsNumber;
      if (!integer(review) || !integer(conflict) || conflict < 1 || conflict > review || review > 90)
        throw Error("请输入 1 到 90 的整数，冲突间隔不能长于常规间隔。");
      Object.assign(body,{review_days:review,conflict_days:conflict});
      prompt = `将${scope}的常规复核改为每 ${review} 天，冲突复核改为每 ${conflict} 天？不改变已授权的来源和模型。`;
    } else return;
    if (!live() || !confirm(prompt) || !live()) return;
    committing.add(d);
    try {
      let failureMessage = "";
      try {
        if (change) await api("studio/learning",change.body,"POST",live);
        else await send(body,live);
      } catch (e) {
        if (!live()) return;
        if (e?.status === 401 || e?.status === 403) return {data:null,message:failure(e)};
        failureMessage = e?.status === 409 ? "设置已变化，本次未提交。请核对最新设置。" : failure(e,true);
      }
      if (!live()) return;
      const data = await read(live);
      if (!live()) return;
      if (Object.hasOwn(d,"learningSettings") && window.recallLearning?.settings) {
        try {
          data.learningSettings = await window.recallLearning.settings(live);
        } catch (e) {
          if (!live()) return;
          if ([401,403].includes(e?.status)) return {data:null,message:failure(e)};
          data.learningSettings = null;
        }
      }
      if (!live()) return;
      if (failureMessage) return {data,message:failureMessage.replace("请先刷新核对","已重新读取，请核对当前状态")};
      const verified = change ? change.matches(data) : matchesSetting(d, data, body);
      const note = verified && op === "suspend" && !body.paused && data.mode === "managed" &&
        !data.providers.some(p => p.authorized) ? " 当前未核实有效的全局模型授权，请检查隐私与例外。" : "";
      const saved = op === "optimization_rollback" ? `已回退检索策略 ${body.id.slice(0,8)}。${data.optimization?.policy?.id ? "当前为" + policyLine(data.optimization.policy) + "。" : "已恢复原有策略。"}` :
        op === "optimization" ? body.enabled ? "已开启 SOTA 检索优化。" : "已关闭自动优化，恢复原有检索策略。" : "设置已保存。" + note;
      return {data,message:verified ? saved : "读回的设置与提交内容不一致，请核对当前状态。"};
    } catch {
      if (live()) return {data:null,message:"无法核对提交结果，请刷新后再决定是否重试。"};
    } finally {
      committing.delete(d);
    }
  }
  function matchesSetting(before, after, body) {
    const daily = after.daily;
    switch (body.op) {
      case "model_role": return after.roles?.[body.role]?.valid && after.roles[body.role].slot===body.slot &&
        (body.role!=="astra" || !after.sota?.available || after.sota.valid && after.sota.slot===body.slot);
      case "sota_review": return after.sota?.valid && after.sota.slot === body.slot && after.sota.automatic === body.automatic && !!after.sota.drafts === body.drafts && !!after.sota.delegated === body.delegated;
      case "optimization": return after.optimization?.enabled === body.enabled &&
        (body.enabled ? after.optimization.active === true && after.optimization.connections === before.optimization.connections :
          after.optimization.active === false && after.optimization.policy?.id === "");
      case "optimization_rollback": return after.optimization?.enabled === true &&
        (after.optimization.policy?.id === "" || id(after.optimization.policy?.id)) &&
        after.optimization.policy.id !== body.id && list(after.optimization.history).some(r =>
          r?.id === body.id && r.state === "rolled_back" && r.reason === "manual");
      case "deep_lookup": return body.enabled
        ? Array.isArray(after.deep_lookup?.active) && same(before.deep_lookup.eligible, after.deep_lookup.active)
        : after.deep_lookup?.granted === 0;
      case "suspend": return after.suspended === body.paused &&
        (body.paused ? after.mode === "paused" && after.resume_mode === before.mode : after.mode === before.resume_mode);
      case "daily_pause": return daily?.enabled && daily.paused === body.paused &&
        daily.hour === before.daily.hour && daily.full_read === before.daily.full_read;
      case "astra_daily": return daily?.enabled === body.enabled && (body.enabled
        ? daily.hour === body.hour && !!daily.paused === !!before.daily.paused &&
          !!daily.full_read === !!before.daily.full_read : !daily.full_read);
      case "cadence": return after.cadence?.review_days === body.review_days && after.cadence.conflict_days === body.conflict_days;
      case "archive": return after.archive?.enabled === body.enabled;
      case "file_rule": return after.filing?.rules?.some(r=>r.topic === body.topic && r.target === body.target);
      case "unfile_rule": return after.filing?.rules?.every(r=>r.id !== body.id);
      default: return false;
    }
  }

  function exceptions(e, target) {
    const briefs = enabledBriefs(e.briefs);
    return `<div class="au-lines">
      ${action(`采集与入库策略 · ${e.capture ? "已开启" : "已关闭"}`, "route settings", "BrainCircuit", "action")}
      ${action(`客户端计划 · ${count(e.plans)} 项${target === "legacy" ? "" : "已停用"}`, "route plans", "Clock3", "action")}
      ${action(`仅本地记忆 · ${count(e.private)} 条`, "route private", "ShieldCheck", "action")}
      ${action(`本地巡检与主动咨询授权`, "route access", "Settings2", "action")}
      ${action(`独立授权的项目摘要 · ${briefs.length} 项`, "route projects", "FolderOpen", "action")}
      ${briefs.map(b => `<small>${esc(b.topic)} · ${provider(b.provider)} · ${["legacy", "managed"].includes(target)
        ? text(briefStates, b.state, "状态未知") : "全局模式禁止后台外发"}</small>`).join("")}</div>`;
  }
  function details(d, focus) {
    const history = list(d.history);
    return `${modeBar(d, false)}<section><div class="split"><h3>已接入的私人来源</h3>${action("管理连接", "route clients", "Cable", "action")}</div>
      <p>启动、跳过和接收为累计次数。服务端接收后仍会核对内容和权限，不能仅凭计数确定某次对话是否已入库。</p>
      ${focus && !d.connections.some(c => c.id === focus) ? '<p role="status">此来源已不在当前可见连接中。</p>' : ""}
      ${window.recallDevices.sectioned(d.connections, (c,_,grouped) => {
        const recent = d.learning.items.find(i => i.client_id === c.id && id(i.id));
        return `<div class="au-connection" data-source-id="${c.id}" tabindex="-1">
          <div class="split"><b>${source(c,grouped)}</b><span>${captureStatus(d,c)}</span></div>
          <small>${clientName(c)} · 学习记录 ${count(c.events)} 条 · ${c.authorized && d.providers.some(p => p.authorized) ? "允许全局模型处理" : "未授权全局模型处理"}${c.updated ? " · " + stamp(c.updated) + " 更新授权" : ""}</small>
          ${activity(c)}
          ${recent ? action("查看最近记录 · " + text(learnStates, recent.status), "learning all " + recent.id, "ChevronRight", "action") : ""}
        </div>`;
      },{fold:true,focus}) || "<p>尚未接入私人读写凭证。</p>"}
      <div class="au-source-links">${action("已忽略的记录", "learning ignored", "", "action")}${action("排队与失败", "route jobs", "", "action")}</div>
      ${d.existing ? `<div class="au-connection"><b>已核验来源的存量私人记忆</b>
        <small>符合来源要求 ${count(d.existing.eligible)} 条，已授权全局模型 ${count(d.existing.authorized)} 条。调用前还会核对版本与权限。</small></div>` : ""}</section>
      <section><h3>按范围管理</h3>${d.settings_version ? action("私人归库、Markdown 与复核周期", "route advanced", "SlidersHorizontal", "action") : ""}${exceptions(d.exceptions, d.mode)}</section>
      <section><h3>最近的模式变更</h3>
      ${history.map(h => `<div class="au-connection">${text(modes, h.previous)} → ${text(modes, h.mode)}
          <small>${stamp(h.changed)} · 第 ${count(h.generation)} 版 · ${list(h.providers).map(provider).join("、") || "未授权全局模型"} · ${count(h.source_count)} 个配对来源</small></div>`).join("")
        || "<p>当前沿用原有授权。尚未切换全局模式。</p>"}</section>`;
  }
  async function open(scope = false, focus = "") {
    popup(scope ? "来源与例外" : "后台整理模式", '<div class="au-dialog"><p role="status">正在核对当前授权…</p></div>');
    const root = $("#modal .au-dialog"), current = session(root);
    const live = () => modal.open && current();
    try {
      const d = await read(live);
      if (!live()) return;
      const identity = `<p>空间 ${esc(d.project)} · 当前身份 ${esc(d.owner)}${scope ? "" : " · " + modes[d.mode]}</p>`;
      if (scope) {
        root.innerHTML = identity + details(d, focus);
        if (id(focus)) root.querySelector(`[data-source-id="${focus}"]`)?.focus();
      } else {
        configure(root, d, identity, live);
      }
    } catch (e) {
      if (live()) root.innerHTML = esc(failure(e)) + action("重试", scope ? "automationScope" : "automation", "RotateCcw", "action");
    }
  }
  function configure(root, d, identity, live) {
    const find = s => root.querySelector(s);
    const paired = connections(d);
    const { eligible = 0, authorized = 0 } = d.existing || {};
    const revokeOnly = d.suspended === true;
    if (revokeOnly && resumeMode(d) !== "managed") {
      root.innerHTML = identity + "<p>请先在自动记忆设置中恢复后台，再切换模式。</p>" + action("自动记忆设置","route settings");
      return;
    }
    const complete = (d.mode === "managed" || revokeOnly) && eligible > 0 && eligible === authorized;
    const partial = authorized > 0 && authorized < eligible;
    const options = {
      local: "在 EternityX 服务器上整理，后台不发云。",
      managed: "按任务选择获准的模型，项目摘要沿用单独授权。",
    };
    const modelsUI = ["astra", "flash"].map(k => {
      const p = d.providers.find(p => p.key === k);
      const purpose = k === "flash" ? "提炼与分类" : "规划与复核";
      const role = d.roles?.[k];
      const target = role?.options?.find(o => o.slot === role.slot);
      const configured = role && (!role.valid || !target) ? "请核对角色绑定" :
        target ? target.model + " · " + target.host : p?.model;
      return `<label><input type="checkbox" name="provider" value="${k}" ${p?.authorized ? "checked" : ""} ${!p?.configured || revokeOnly && !p.authorized ? "disabled" : ""}>
        <span>${provider(k)}<small>${p?.configured ? purpose + " · " + esc(configured) : "当前身份未配置"}</small></span></label>`;
    }).join("");
    root.innerHTML = `<div class="au-scroll">${identity}
      ${revokeOnly ? "<p>后台暂停中。取消勾选可撤回相应授权，保存后仍保持暂停。</p>" :
      `<fieldset class="au-options"><legend>选择模式</legend>${Object.entries(options).map(([key, desc]) =>
        `<label><input type="radio" name="mode" value="${key}" ${d.mode === key ? "checked" : ""}>
        <span>${modes[key]}<small>${desc}</small></span></label>`).join("")}</fieldset>`}
      <section class="au-grant" hidden><fieldset><legend>允许处理必要片段的模型</legend>
        <div class="au-options">${modelsUI}</div></fieldset>
        <p>所选模型可接收已授权来源的私人记忆片段，可能产生费用。模型建议需核对。</p>
        ${partial ? `<fieldset><legend>普通存量记忆授权</legend>
          <label><input type="radio" name="retention" value="keep" checked>保留当前 ${count(authorized)} 条</label>
          ${revokeOnly ? "" : `<label><input type="radio" name="retention" value="all">授权全部 ${count(eligible)} 条合格记忆</label>`}
          <label><input type="radio" name="retention" value="none">撤回当前 ${count(authorized)} 条授权</label></fieldset>` :
          d.existing ? `<label class="au-existing">
          <input type="checkbox" name="existing" ${complete ? "checked" : ""} ${!eligible || revokeOnly && !complete ? "disabled" : ""}>
          <span>已核验来源的存量私人记忆 · ${count(eligible)} 条
            <small>${eligible ? "授权数量为上限，仅限本次核验的原修订。执行前还会排除敏感、仅本地、已撤权及受项目限制的内容。" : "当前没有来源与原修订均可核验的存量。"}</small>
          </span></label>` : ""}
        ${d.daily?.full_read ? "<small>每日全库授权与普通存量授权独立管理。撤回 SOTA 将同时关闭每日整理并撤销全库授权。</small>" : ""}
        ${paired.length && !revokeOnly ? `<label class="au-source-all">
          <input type="checkbox" name="allSources" aria-controls="au-source-list">
          <span>全部已配对连接 <span class="au-total"></span>
            <small>仅选择当前列表中的来源。自动深查、主动咨询和共享需单独授权。</small></span>
        </label>` : ""}
        <details id="au-source-list"><summary>按连接调整${revokeOnly || !paired.length ? ' <span class="au-total"></span>' : ''}</summary>
          ${window.recallDevices.sectioned(paired,(c,_,grouped) => `<label><input type="checkbox" name="source" value="${c.id}" ${c.authorized ? "checked" : ""} ${revokeOnly && !c.authorized ? "disabled" : ""}>
          <span>${source(c,grouped)}<small>${clientName(c)}</small></span></label>`) || "<p>尚无已授权并配对的来源。</p>"}
        </details></section>
      <div class="au-preview" role="status"></div></div>
      <div class="au-buttons">${action("取消", "close")}<button type="button" class="primary" disabled>先选择模式</button></div>`;
    const panel = find(".au-preview"), apply = find(".au-buttons .primary");
    const migration = find('[name="existing"]');
    const allSources = find('[name="allSources"]');
    const checked = name => Array.from(root.querySelectorAll(`[name="${name}"]:checked`), e => e.value);
    let version = 0, reviewed, saving = false;
    async function preview() {
      reviewed = null;
      const n = ++version;
      const valid = () => live() && n === version;
      const mode = revokeOnly ? "managed" : checked("mode")[0];
      const providers = mode === "managed" ? checked("provider") : [];
      const sources = providers.length ? checked("source") : [];
      const retention = checked("retention")[0];
      const existing = providers.length > 0 && (partial ? retention === "all" : !!migration?.checked);
      const preserve = providers.length > 0 && partial && retention === "keep";
      const selected = existing ? eligible : preserve ? authorized : 0;
      find(".au-grant").hidden = mode !== "managed";
      const selectedCount = checked("source").length;
      find(".au-total").textContent = `（已选 ${selectedCount} / ${paired.length}）`;
      if (allSources) {
        allSources.disabled = !providers.length;
        allSources.checked = selectedCount === paired.length;
        allSources.indeterminate = selectedCount > 0 && selectedCount < paired.length;
      }
      apply.disabled = true;
      if (!["managed","local"].includes(mode)) {
        panel.textContent = "现有授权继续生效。选择后可先预览影响。";
        return;
      }
      if (revokeOnly && (selected > authorized ||
          providers.some(k=>!d.providers.some(p=>p.key === k && p.authorized)) ||
          sources.some(uid=>!paired.some(c=>c.id === uid && c.authorized)))) {
        panel.textContent = "暂停期间只能撤回已授权的范围。";
        return;
      }
      const dailyOnly = d.daily?.full_read && providers.includes("astra") && !sources.length && !selected &&
        providers.every(k => d.providers.some(p => p.key === k && p.authorized));
      if (providers.length && !sources.length && !selected && !dailyOnly) {
        panel.textContent = "请至少选择一个可用来源，或取消模型授权。";
        apply.textContent = "等待选择来源";
        return;
      }
      apply.textContent = "正在预演…";
      panel.textContent = "正在核对影响范围…";
      const choice = { mode, providers, sources };
      if (d.existing) choice.existing = existing;
      if (partial) choice.preserve_existing = preserve;
      try {
        const p = await send({ op: "preview", ...choice }, valid);
        if (!valid()) return;
        const routes = list(p.providers);
        const cloud = list(p.connections).filter(c => c.cloud);
        if (p.current !== d.mode || p.mode !== mode || p.generation !== d.generation ||
            !/^[a-f0-9]{64}$/.test(p.fingerprint) || !Array.isArray(p.connections) ||
            (d.existing && (p.existing?.eligible !== eligible || p.existing?.selected !== selected)) ||
            (!d.existing && p.existing?.selected) ||
            !same(routes.map(r => r.key), providers) || !same(cloud.map(c => c.id), sources) ||
            routes.some(r => !d.providers.some(model => model.key === r.key && model.model === r.model)))
          throw { status: 409 };
        const unchanged = matches(d, choice, selected);
        const briefs = enabledBriefs(p.exceptions.briefs);
        const e = p.exceptions;
        const names = providers.map(provider).join("、");
        const removeAstra = d.providers.some(p=>p.key === "astra" && p.authorized) && !providers.includes("astra");
        const removed = d.providers.filter(p=>p.authorized && !providers.includes(p.key)).map(p=>provider(p.key));
        const unpaired = paired.filter(c=>c.authorized && !sources.includes(c.id));
        const added = paired.filter(c=>!c.authorized && sources.includes(c.id));
        const affectsLookup = d.deep_lookup?.granted && (removed.length ||
          unpaired.some(c => d.suspended || list(d.deep_lookup.active).includes(c.id)));
        panel.innerHTML = `<h3>${unchanged ? "当前范围" : revokeOnly ? "核对撤回范围" : d.mode === mode ? "核对授权变更" : modes[d.mode] + " → " + modes[mode]}</h3>
          <p>${count(p.active)} 条生效私人记忆，${count(e.private)} 条限制为仅本地。${revokeOnly || unchanged || !e.processing ? "" : "切换时将取消 " + count(e.processing) + " 项未完成采集。"}</p>
          <p>${revokeOnly ? "暂停期间停止采集和后台外发。" : p.connections.filter(c => c.capture).length + " 个连接可采集。"}${dailyOnly ? "普通托管没有可外发的来源。SOTA 仍保留独立的每日全库许可。" : names ? `${revokeOnly ? "恢复后允许" : "允许"} ${names} 处理 ${scopeSize(sources.length, selected)} 的必要片段。` : "全局整理不向模型发送片段。"}</p>
          ${removed.length ? `<p class="au-warning">撤回 ${removed.join("、")} 的全局模型授权。</p>` : ""}
          ${added.length ? `<p>新增云端处理来源为 ${added.map(c=>source(c)).join("、")}。</p>` : ""}
          ${unpaired.length ? `<p class="au-warning">撤回以下来源的全局模型授权。 ${unpaired.map(c=>source(c)).join("、")}</p>` : ""}
          ${removeAstra && d.daily?.enabled ? `<p class="au-warning">撤回 SOTA 将停止每日整理${d.daily.full_read ? "并撤销全库读取授权。重新开启只会恢复普通整理" : ""}。</p>` : ""}
          ${affectsLookup ? `<p class="au-warning">受影响的连接将失去自动深查授权。${d.optimization?.enabled ? "检索优化也会随深查撤权而关闭。" : ""}</p>` : ""}
          ${!selected && authorized ? `<p class="au-warning">撤回 ${count(authorized)} 条存量记忆的全局模型授权。</p>` : ""}
          ${p.connections.length ? `<details ${unchanged ? "" : "open"}><summary>各连接的生效范围</summary>${window.recallDevices.sectioned(p.connections.map(c=>({...c,host:d.connections.find(x=>x.id===c.id)?.host})),
            (c,_,grouped) => `<div class="au-source"><span>${source(c,grouped)} <small>${clientName(c)}</small></span>
            <b>${revokeOnly ? "暂停采集" : c.capture ? c.cloud ? "可采集、可发云" : "仅本地采集" : "停止采集"}</b></div>`)}</details>` : ""}
          ${!revokeOnly && mode === "managed" && briefs.length ? `<p class="au-warning">${briefs.length} 项独立摘要授权仍可外发。${briefs.map(b => esc(b.topic) + "（" + provider(b.provider) + "）").join("、")}</p>` : ""}
          ${names && list(p.excluded).length ? `<p>不外发的内容包括${p.excluded.map(esc).join("、")}。</p>` : ""}
          ${!revokeOnly ? `<p>${esc(p.note)}</p>` : ""}`;
        apply.textContent = unchanged ? "设置未变化" : revokeOnly ? "确认撤回所选授权" : dailyOnly ? "保留每日全库许可" : names
          ? `允许 ${providers.map(k => k === "flash" ? "Flash" : "SOTA").join("、")} 处理 ${scopeSize(sources.length, selected)}`
          : mode === "local" ? "切换为仅本地" : "启用托管，不授权全局模型";
        if (!unchanged) {
          reviewed = { ...choice, fingerprint: p.fingerprint };
          apply.disabled = false;
        }
      } catch (e) {
        if (valid()) {
          panel.textContent = failure(e);
          apply.textContent = "预演未完成";
          panel.insertAdjacentHTML("beforeend", action("重新读取", "automation", "RotateCcw", "action"));
        }
      }
    }
    root.onchange = event => {
      if (saving || !live()) return;
      if (allSources && event.target === allSources) {
        for (const source of root.querySelectorAll('[name="source"]:enabled')) source.checked = allSources.checked;
      }
      preview();
    };
    apply.onclick = async () => {
      if (!live() || !reviewed || saving) return;
      const payload = reviewed;
      reviewed = null;
      saving = apply.disabled = true;
      for (const el of root.querySelectorAll("input")) el.disabled = true;
      apply.textContent = "正在提交…";
      try {
        let receipt;
        try {
          receipt = await send({ op: "apply", consent: true, ...payload }, live);
        } catch (e) {
          if (!live()) return;
          if ([401,403,409,400,422].includes(e?.status)) throw e;
          // A lost receipt must never cause a second write. Check the effective state.
        }
        if (!live()) return;
        const actual = await read(live);
        if (!live()) return;
        const expected = revokeOnly ? "paused" : payload.mode;
        const generation = d.generation + (revokeOnly ? 0 : 1);
        const expectedCount = payload.existing ? eligible : payload.preserve_existing ? authorized : 0;
        if (receipt && (receipt.mode !== expected || receipt.generation !== generation) ||
            actual.mode !== expected || !!actual.suspended !== revokeOnly || actual.generation !== generation ||
            !matches(actual, payload, expectedCount) ||
            d.daily?.full_read && payload.providers.includes("astra") && !actual.daily?.full_read ||
            d.daily?.enabled && !payload.providers.includes("astra") && d.providers.some(p=>p.key==="astra" && p.authorized)
              && (actual.daily?.enabled || actual.daily?.full_read)) throw {status:409};
        modal.close();
        workspace.navigate(workspace.current);
        notice(revokeOnly ? "已撤回所选授权，后台仍暂停。" : "后台整理已更新为" + modes[actual.mode] + "。");
      } catch (e) {
        if (live()) {
          apply.textContent = "未确认生效";
          panel.innerHTML = `<p class="au-warning">${failure(e, true)}</p>` + action("重新读取", "automation", "RotateCcw", "action");
          panel.scrollIntoView({ block: "nearest" });
        }
      }
    };
    preview();
  }

  const tasks = { audit: "冲突复核", relations: "关系与偏好", organize: "语义整理", progress: "项目进展" };
  const triggers = { daily: "每日整理", curator: "自主整理", incremental: "新修订", historical: "存量整理", review: "到期复核" };
  const states = {
    queued: "排队中", running: "执行中", pending: "待核对", accepted: "已采纳", rejected: "已拒绝",
    undone: "已撤销", done: "已完成", failed: "失败", unknown: "结果未知", stale: "已失效", cancelled: "已取消",
  };
  const recommendation = { ...reasons, decision_change: "决定有变化", timeline: "跨期或阶段判断",
    neighbor: "关联记忆", project: "项目证据", semantic: "语义整理",
    daily_full: "全库正文处理", daily_map: "全局汇总", instant_map: "入库关联", daily_theme: "主题归类", daily_project: "项目关联",
    daily_progress: "项目进展", daily_cross: "跨项目经验", daily_evolution: "事实变化",
    daily_supplement: "事实补充", daily_conflict: "可能冲突", daily_duplicate: "可能重复" };
  function taskTitle(row) {
    if (row.trigger==="daily" && row.route?.startsWith("daily_"))
      return `${text(recommendation,row.route,"SOTA 审核")} · ${esc(row.model || "待核对模型")}`;
    const execution = row.provider === "local" ? "本地规则" : provider(row.provider) + " · " +
      (row.model ? esc(row.model) : "实返版本未知");
    const title = row.task === "audit" && row.route === "decision_change" ? "决定变更复核" : text(tasks, row.task, "整理");
    return `${title} · ${execution}`;
  }
  function taskMeta(row) {
    const outcome = evidenceFailure(row) ? `<small>原文核验未通过，未写入记忆。本次用量${settled(row) ? "已结算" : "待确认"}，本批不会重发。</small>` : "";
    const billing = row.provider === "local" || row.trigger==="daily" && row.route?.startsWith("daily_") && row.state==="pending" ? "" : `<small>输入 ${count(row.usage?.input_tokens)} · 输出 ${count(row.usage?.output_tokens)} · 合计 ${count(row.usage?.total_tokens)} Token
      · 等待 ${count(row.wait_ms)} ms · 执行 ${count(row.elapsed_ms)} ms</small>`;
    return `<small>${stamp(row.updated)} · ${text(triggers, row.trigger)} · ${text(recommendation, row.route, "未注明原因")}
      ${row.reason !== row.route && row.reason !== "review" ? " · " + text(recommendation, row.reason, "处理原因未知") : ""}</small>${outcome}${billing}`;
  }
  function queue(d) {
    const { events: e, managed: m, learning } = d;
    const active = d.mode === "local" || d.mode === "managed";
    const current = e.generation === d.generation;
    const phases = [
      ["自动采集", learning.queue, "learning queued"],
      ...(current ? [["本地整理", e, ""]] : []),
      ["整理批次", m, "route batches"],
    ];
    const recent = list(m.recent);
    const unaccepted = verification(m);
    const retry = list(d.replayable).filter(r => id(r.event));
    const why = Object.entries(current ? e.reasons || {} : {}).filter(([, n]) => n > 0);
    // Weak matches are counted per batch, separately from per-event outcomes.
    const hints = m.reasons?.local_hint;
    const progress = current && active ?
      `存量扫描${e.history_done ? "完成" : "进行中"}，已检查 ${count(e.scanned)} 条。到期复核 ${count(e.review_due)} 条，等待重试 ${count(e.retry)} 条，已手动重放 ${count(e.replays)} 次。` :
      active ? "正在等待存量扫描。" : d.mode === "paused" ? "全局整理已暂停。" : "尚未切换到全局整理。";
    return `<section class="au-queue"><div class="dk-row"><h3>当前任务</h3>${action("查看采集失败", "learning failed", "ChevronRight")}</div>
      <div class="au-phases">${phases.map(([name, group, cmd]) =>
        `<div><strong>${name}</strong><small>处理中 ${count(group.running)} · 排队 ${count(group.queued)} · 失败记录 ${count(group.failed)}</small>
          ${cmd ? action(name === "自动采集" ? "查看采集队列" : "查看建议", cmd, "ArrowRight") : ""}</div>`).join("")}</div>
      ${unaccepted ? `<div class="dk-entry au-verification"><strong>${unaccepted}</strong>
        <small>这些批次已结束，计入失败记录。建议未写入记忆，无需重新提交。系统不会自动重发，因此不会因重发再次计费。</small></div>` : ""}
      <p>${progress}</p>
      ${why.length ? `<h4>本地整理与跳过原因</h4><div class="au-reasons">${why.map(([k, n]) =>
        `<div><span>${text(reasons, k, "未注明原因")}</span><strong>${count(n)}</strong></div>`).join("")}</div>` : ""}
      ${active && integer(hints) && hints > 0 ? `<p class="au-hints">${reasons.local_hint} · ${count(hints)} 批。仅供本人查找，不计入待核对。</p>` : ""}
      ${m.unknown || (current && e.unknown) ? `<p class="dk-caution">${count(m.unknown)} 个批次和 ${count(current ? e.unknown : 0)} 项本地任务结果未知。请先核对用量及处理记录。</p>` : ""}
      ${retry.length ? "<h4>可手动重放的本地任务</h4>" : ""}
      ${retry.map(r => `<div class="dk-entry dk-row">
        <span>${stamp(r.received)} · ${text(reasons, r.reason, "本地处理失败")} · 事件尾号 ${r.event.slice(-6)}</span>
        <button type="button" data-replay="${r.event}">重新排队</button></div>`).join("")}
      ${recent.length ? `<h4>最近整理批次</h4>${recent.map(r =>
        `<div class="dk-entry"><div class="dk-row"><strong>${taskTitle(r)}</strong><span>${evidenceFailure(r) ? "失败 · 未采纳" : r.route === "handoff" && r.state === "done" ? "已生成线索" : text(states, r.state)}</span></div>${taskMeta(r)}</div>`).join("")}` : ""}
      </section>`;
  }
  async function replay(d, event, panel, done) {
    if (!id(event) || !list(d.replayable).some(item => item.event === event) || panel.inert) return;
    const current = session(panel);
    const root = panel.querySelector(".au-queue");
    const live = () => current() && root.isConnected;
    if (!confirm(`将 ${d.project} / ${d.owner} 的失败事件（尾号 ${event.slice(-6)}）重新排队？将重新核对版本和授权，获准的模型任务可能产生用量。`)) return;
    root.inert = true;
    try {
      const result = await send({ op: "replay", event, generation: d.generation }, live);
      if (live() && result?.status !== "queued") throw Error();
      if (live()) done("本地任务已重新排队。");
    } catch (e) {
      if (!live()) return;
      root.inert = false;
      done(failure(e, true), true);
    }
  }
  function evidenceCard(ref, d) {
    const entry = noteFor(ref.note);
    const readable = id(ref.note) && integer(ref.revision) && entry?.revision === ref.revision &&
      entry.scope === "private" && entry.owner === d.owner && entry.status === "active";
    if (!readable) return '<p>原文已更改或暂不可见，请刷新核对。</p>';
    const row = d.learning.items.find(r => r.id === ref.source_event && r.note === ref.note);
    const origin = row ? source(row) :
      text({ writer: "客户端写入", studio: "Studio 录入", system: "系统记录", historical: "历史记录",
        learning: "自动学习" }, ref.source, "未知来源");
    return `<div class="au-evidence">
      <div class="dk-row"><strong>${esc(entry.title)} · v${count(ref.revision)}</strong>
        ${action("版本历史", "historyFor " + ref.note, "History")}</div>
      <blockquote>${esc(ref.quote)}</blockquote>
      <small>${origin} · ${stamp(ref.occurred)}</small>
      ${row ? action("核对学习记录", "learning all " + row.id, "ArrowRight") : ""}
    </div>`;
  }
  const effects = { relation: "关系线索", classification: "分类参考" };
  function visibleEffect(effect) {
    if (!id(effect?.job) || !Object.hasOwn(effects, effect.effect) || !Array.isArray(effect.refs) ||
        !effect.refs.length) return false;
    return effect.refs.every(ref => {
      const note = id(ref?.id) && noteFor(ref.id);
      return note && note.owner === store.user && note.status === "active" && note.scope === "private" &&
        integer(ref.revision) && note.revision === ref.revision &&
        integer(ref.start) && integer(ref.stop) && ref.stop > ref.start && ref.stop - ref.start <= 120 &&
        ref.stop <= Array.from(note.body).length;
    });
  }
  function effectLink(effect) {
    if (!visibleEffect(effect)) return "";
    const page = effect.effect === "relation" ? "graph" : "life";
    const label = page === "graph" ? "查看关系线索" : "查看分类参考";
    return action(label, `reviewEffect ${page} ${effect.job}`, "ArrowRight");
  }
  function effectPanel(effect) {
    const back = action("返回整理建议", "route batches", "ArrowRight");
    if (!visibleEffect(effect)) return `<div class="dk-row"><p>当前无法核实此批建议或原版本，请刷新核对。</p>${back}</div>`;
    const explanation = effect.effect === "relation"
      ? "这条线索仅用于核对两条记忆之间的关联。"
      : "这项参考保留了原分类和目录位置。";
    return `<section class="dk-box au-effect" data-return-group="${effect.automatic ? "automatic" : "accepted"}">
      <div class="dk-row"><h3>${esc(effect.label || "已采纳的" + effects[effect.effect])}</h3>${back}</div>
      <small>${effect.automatic ? "SOTA" : provider(effect.provider)} · ${stamp(effect.updated)} · 批次尾号 ${effect.job.slice(-6)}</small>
      <p>${explanation}可在整理建议中撤销${effect.automatic ? "自动关联" : "本批采纳"}。</p>
      <div class="au-quotes">${effect.refs.map(ref => {
        const n = noteFor(ref.id);
        const quote = Array.from(n.body).slice(ref.start, ref.stop).join("");
        return `<div class="au-evidence"><div class="dk-row"><strong>${esc(n.title)} · v${count(n.revision)}</strong>
          ${action("版本历史", "historyFor " + ref.id, "History")}</div>
          <blockquote>${esc(quote)}</blockquote><small>${esc(n.client)} · ${stamp(ref.occurred)}</small></div>`;
      }).join("")}</div>
    </section>`;
  }
  function card(row, d) {
    const findings = list(row.suggestions);
    const labels = { ...kinds, conflict: "可能冲突", related: "可能相关", duplicate: "可能重复" };
    const accepted = row.state === "accepted" && row.effect?.job === row.job && visibleEffect(row.effect);
    const automatic = row.bucket === "automatic" && row.effect?.automatic === true && row.effect.job === row.job;
    const verb = automatic ? '<button type="button" data-review-batch="dismiss_link">撤销自动关联</button>' : row.state === "pending" ?
      '<button type="button" data-review-batch="reject">拒绝本批</button><button type="button" data-review-batch="accept" class="primary">采纳本批</button>' :
      '<button type="button" data-review-batch="undo">撤销本批采纳</button>';
    return `<article class="dk-box" data-batch="${row.job}">
      <div class="dk-row"><h3>${row.reason==="astra_review" ? "Astra 终审 · " : ""}${automatic ? esc(row.effect.label) : taskTitle(row)}</h3><span>${automatic ? "已自动处理" : text(states, row.state)}</span></div>
      ${automatic ? `<small>${esc(row.model || "强模型")} · ${stamp(row.created)} · 两条原文均已核对版本 · 仅用于私人图谱</small>` : taskMeta(row)}
      ${findings.map(f => `<section><h4>${text(labels, f.kind, "建议")} · ${list(f.evidence).length} 条依据</h4>
        <div class="au-quotes">${list(f.evidence).map(ref => evidenceCard(ref, d)).join("")}</div></section>`).join("")}
      ${automatic ? effectLink(row.effect) : ""}
      ${accepted ? `<div class="dk-row"><p>已显示为${effects[row.effect.effect]}。撤销采纳会移除这项参考。</p>${effectLink(row.effect)}</div>` : ""}
      <div class="dk-row"><small>${findings.length} 条建议 · 批次尾号 ${row.job.slice(-6)}</small><div class="dk-actions">${verb}</div></div>
    </article>`;
  }
  function batches({ panel, message, scroll, live, initialGroup }) {
    const root = document.createElement("section");
    root.id = "auBatches";
    panel.append(root);
    let offset = 0, serial = 0, busy = false, results, policy, bucket = "manual";
    const groups = {manual:"需要你判断", automatic:"SOTA 自动关联", accepted:"已采纳"};
    if (Object.hasOwn(groups,initialGroup)) bucket = initialGroup;
    const current = n => live() && n === serial && root.isConnected;
    function pagination(page) {
      return page.total > page.limit ? `<div class="dk-actions">
            <button type="button" data-batch-page="-1" ${!offset ? "disabled" : ""}>上一页</button>
            <span>${1 + offset / page.limit} / ${Math.ceil(page.total / page.limit)}</span>
            <button type="button" data-batch-page="1" ${offset + page.limit >= page.total ? "disabled" : ""}>下一页</button></div>` : "";
    }
    function checkPage(page, d, first) {
      const validCounts = page?.partial === true
        ? first && page.total === null && page.counts === null && page.items?.length === 10
        : Object.keys(groups).every(k => integer(page?.counts?.[k])) && page.total === page.counts[bucket];
      if (!validCounts || page?.bucket !== bucket || page.offset !== offset || page.limit !== 10 ||
          !Array.isArray(page.items) || !page.items.every(item => id(item?.job) &&
          item.generation === d.generation && ["pending", "accepted"].includes(item.state) &&
          list(item.suggestions).length)) throw Error();
    }
    async function reload(notice = "", warning = false) {
      if (!current(serial) || busy) return;
      const first = serial === 0 && offset === 0 && bucket !== "accepted";
      const n = ++serial;
      const valid = () => current(n);
      root.inert = true;
      root.replaceChildren();
      message("正在核对建议和来源…");
      try {
        const request = { op: "suggestions", offset, limit: 10, bucket };
        const [d, page] = await Promise.all([read(valid), send(first ? {...request, first_page:true} : request, valid)]);
        if (!valid()) return;
        checkPage(page, d, first);
        if (offset && !page.items.length) {
          offset = 0;
          return reload(notice, warning);
        }
        results = page;
        policy = d;
        groups.manual = d.sota?.delegated ? "Astra 处理中" : "需要你判断";
        const rows = page.items;
        root.innerHTML = `${modeBar(d)}
          <div class="dk-row"><h2>SOTA 审核</h2>${action("审核设置","route sota","Settings2")}${action("核对记忆冲突", "route conflicts", "GitBranch")}</div>
          <div class="au-buckets" role="group" aria-label="审核状态">${Object.entries(groups).map(([key,label]) =>
            `<button type="button" data-bucket="${key}" aria-pressed="${key===bucket}">${label} <b>${page.partial ? "…" : count(page.counts[key])}</b></button>`).join("")}</div>
          <p>${bucket==="automatic" ? "强模型根据两条有效原文建立私人关联。疑似重复的记忆各自保留，可随时撤销关联。" :
            bucket==="accepted" ? "这里保留已采纳的关系和分类。撤销后移除相应参考，原文保持不变。" :
            d.sota?.delegated ? "Astra 在后台核对依据并决定是否保留，不需要你逐条审核。" :
            d.sota?.automatic && d.sota.available ? "冲突优先显示。项目归属、进展和事实变化由你判断，低风险关联由强模型自动处理。" : "冲突优先显示。请核对来源后决定是否采纳。"}</p>
          ${rows.map(r => card(r, d)).join("") ||
            `<p class="dk-empty">${bucket==="manual" ? "当前没有需要你判断的整理建议。" : "当前没有可见记录。"}</p>`}
          <div data-pagination>${page.partial ? "正在核对其余建议…" : pagination(page)}</div>`;
        message(notice, warning);
        scroll.scrollTop = 0;
        if (!page.partial) return;
        root.inert = false;
        // Keep the first verified cards interactive. A decision or navigation
        // invalidates this read, and a changed snapshot must replace the cards.
        const full = await send(request, valid);
        if (!valid()) return;
        checkPage(full, d, false);
        if (JSON.stringify(full.items) !== JSON.stringify(page.items)) return reload(notice, warning);
        results = full;
        for (const el of root.querySelectorAll("[data-bucket]")) {
          el.querySelector("b").textContent = count(full.counts[el.dataset.bucket]);
        }
        root.querySelector("[data-pagination]").innerHTML = pagination(full);
      } catch (e) {
        if (!valid()) return;
        root.innerHTML = action("重新读取", "route batches", "RotateCcw", "action");
        message((notice ? notice + " " : "") + failure(e), true);
      } finally {
        if (valid()) root.inert = false;
      }
    }
    root.onclick = async e => {
      const button = e.target.closest("button");
      if (!button || root.inert || busy || !current(serial)) return;
      if (Object.hasOwn(groups,button.dataset.bucket)) {
        if (bucket === button.dataset.bucket) return;
        bucket = button.dataset.bucket;
        offset = 0;
        return reload();
      }
      if (button.dataset.batchPage) {
        offset = Math.max(0, offset + Number(button.dataset.batchPage) * results.limit);
        return reload();
      }
      const op = button.dataset.reviewBatch;
      if (!op) return;
      const row = results.items.find(i => i.job === button.closest("[data-batch]")?.dataset.batch);
      const expected = { accept: "accepted", reject: "rejected", undo: "undone", dismiss_link: "cancelled" };
      if (!row || !Object.hasOwn(expected, op) || (op === "undo") !== (row.state === "accepted")) return;
      const automatic = row.bucket === "automatic" && op === "dismiss_link";
      const label = automatic ? "撤销自动关联" : { accept: "采纳", reject: "拒绝", undo: "撤销采纳" }[op];
      const effect = automatic ? "移除这条私人图谱关联，相同修订不会再自动关联。" : op === "reject" ? "本批建议将移除，无法撤销拒绝。" :
        op === "accept" ? "采纳后可在关系图或记忆演化中核对适用的线索和分类参考，依据和授权有效时可撤销。" :
          "将撤销本批审核决定，移除这批建议对应的线索或分类参考。";
      if (!confirm(`${policy.project} / ${policy.owner}，${label}本批 ${row.suggestions.length} 条建议？${effect}原始记忆保持不变。`)) return;
      const n = ++serial, valid = () => current(n);
      root.inert = busy = true;
      let info, error = false;
      try {
        const data = await send({ op, job: row.job, generation: policy.generation }, valid);
        if (!valid()) return;
        if (data.job !== row.job || data.state !== expected[op]) throw Error();
        if (op === "accept") { offset = 0; bucket = "accepted"; }
        info = `已${label} ${row.suggestions.length} 条建议，原始记忆保持不变。`;
      } catch (e) {
        info = failure(e, true);
        error = true;
      } finally {
        if (valid()) {
          busy = false;
          reload(info, error);
        }
      }
    };
    root.recheck = () => { if (!busy && !modal.open) reload(); };
    return { reload, close() { ++serial; root.remove(); } };
  }
  return { read, optional, settingsView, privacyView, modelSummary, changeSetting, flashRoute, inspectReference, home, bindCatalog, bindCurator, projectArchives, archivesFor, relationPanel, bindRelations, shelf, modeBar, open, failure, spend, batches, queue, replay, visibleEffect, effectLink, effectPanel };
})();
