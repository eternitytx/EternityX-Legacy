"use strict";
const $ = (s) => document.querySelector(s);
const modal = $("#modal");
const esc = (x) =>
  String(x ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const I = (id) =>
  `<svg aria-hidden="true" class="ic"><use href="#i${id}"/></svg>`;
const narrow = () => innerWidth <= 880;
const kinds = {
  fact: "事实",
  decision: "决定",
  experience: "经验",
  preference: "偏好",
  entity: "对象",
  event: "事件",
};
const statuses = { active: "已生效", draft: "待确认", archived: "已归档" };
const kindsIcon = {
  fact: "FileText",
  decision: "GitBranch",
  experience: "BookOpen",
  preference: "Settings2",
  entity: "Box",
  event: "CalendarDays",
};
const styles = { a: "星图", b: "工作台" };
const modes = { dark: "深色", light: "浅色", system: "跟随系统" };
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
const fmt = (x) => dateFormat.format(new Date(x));
const visualKey = (n) =>
  n.kind === "decision"
    ? "d"
    : n.kind === "experience"
      ? "c"
      : n.kind === "preference"
        ? "p"
        : "s";
const scopeName = (n) => (n.scope === "shared" ? "项目成员" : "仅自己");
const webStudio = location.protocol === "https:";
let openingImages = false;
let token = webStudio ? "" : sessionStorage.getItem("recall-session") || "";
let store,
  theme = "a",
  mode = "dark",
  view = 0,
  idx = "",
  opened = false,
  log = "",
  filter = "active",
  category = "",
  categoryQuery = "",
  query = "",
  until = "",
  zoom = 1,
  dx = 0,
  dy = 0,
  events = [],
  noticeTimer;
const darkQuery = matchMedia("(prefers-color-scheme:dark)");
let lastPrefs = Promise.resolve();
function notice(text) {
  clearTimeout(noticeTimer);
  $("#notice").hidden = false;
  $("#notice").textContent = text;
  noticeTimer = setTimeout(() => ($("#notice").hidden = true), 4600);
}
function studioPath(path) {
  if (!webStudio) return "/v1/" + path;
  return path.startsWith("studio/") ? "/" + path : "/studio/" + path;
}
function sessionHeaders(id) {
  if (!webStudio) return { Authorization: "Bearer " + id };
  return { "X-Recall-Studio": "1", ...(id ? { "X-Recall-Session": id } : {}) };
}
function forgetSession() {
  ++refreshId;
  token = "";
  if (!webStudio) sessionStorage.removeItem("recall-session");
  workspace.reset();
  resetMemoryView();
  store = null;
  idx = category = categoryQuery = query = log = until = "";
  opened = false;
  clearTimeout(noticeTimer);
  $("#notice").hidden = true;
  $("#notice").replaceChildren();
  if (modal.open) modal.close();
  modal.replaceChildren();
}
async function api(path, body, method = body ? "POST" : "GET", stillCurrent, cancelSignal) {
  const sessionAtSend = token;
  const r = await fetch(studioPath(path), {
    method,
    credentials: webStudio ? "same-origin" : "omit",
    redirect: "error",
    cache: "no-store",
    signal: cancelSignal || AbortSignal.timeout(
      path === "studio/caretaker" && body?.op === "consult" ? 90000 :
      path === "studio/automation" && ["astra_full","astra_reasons","suggestions"].includes(body?.op) ? 60000 :
      path === "studio/discovery" ? 35000 :
      path === "studio/model-gateway" ? 55000 :
      path === "studio/refine" ? 32000 : 12000),
    headers: {
      ...sessionHeaders(sessionAtSend),
      "Content-Type": "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const d = await r.json().catch(() => ({}));
  // A superseded view request must not reset the active session on a late 401.
  if (stillCurrent && !stillCurrent()) return;
  if (!r.ok) {
    if (
      sessionAtSend &&
      sessionAtSend === token &&
      (((webStudio || path === "studio/images") && r.status === 401) ||
        ((r.status === 401 || r.status === 403) &&
          ["studio/state", "studio/version"].includes(path)))
    ) {
      forgetSession();
      login(
        webStudio
          ? "登录已过期或已切换项目，请刷新或重新登录。"
          : "登录已失效，请重新打开 EternityX。",
      );
    }
    const problem = new Error(
      typeof d.detail === "string"
        ? d.detail
        : "未能完成请求，请检查内容和权限。",
    );
    problem.status = r.status;
    throw problem;
  }
  if (sessionAtSend !== token) throw new Error("登录状态已更改，请刷新页面。");
  return d;
}
function login(info = "") {
  if (webStudio) return showEntry("login", info);
  $("#app").innerHTML =
    `<div class="welcome">${brand}<h1>打开记忆空间</h1><p class="muted">${esc(info || "通过启动器登录，或在这里输入一次性登录码。")}</p><form id="signin"><label>一次性登录码<input type="password" autocomplete="off" required maxlength="200"></label><button class="primary">登录</button><p class="err" role="alert"></p></form></div>`;
  handleEntry($("#signin"), (form) =>
    start(form.querySelector("input").value.trim()),
  );
}

function handleEntry(form, submitEntry) {
  const submit = form.querySelector('button:not([type="button"])'),
    err = form.querySelector(".err");
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    form.setAttribute("aria-busy", "true");
    err.textContent = "";
    try {
      await submitEntry(form);
    } catch (error) {
      if (!form.isConnected) return;
      const field = form.querySelector("#password") || form.querySelector("input:not(.account-name)");
      if (error.status === 401 || !webStudio) field.value = "";
      err.textContent =
        error instanceof TypeError || error.name === "TimeoutError"
          ? "暂时无法连接，请刷新页面确认状态。"
          : error.message;
      field.focus();
    } finally {
      submit.disabled = false;
      form.removeAttribute("aria-busy");
    }
  };
}

function displayPanel(contents) {
  document.body.className =
    "b " + (darkQuery.matches ? "dark" : "light") + " login-page";
  $("#app").innerHTML = `<main class="login-scene">
     <section class="signin-panel" aria-labelledby="access-title">
        ${brand}
        ${contents}
     </section>
   </main>`;
}

function passwordField(id, label, placeholder, autocomplete) {
  return `<label for="${id}">${label}</label>
   <div class="login-field">${I(id === "confirmation" ? "LockKeyhole" : "KeyRound")}
    <input id="${id}" name="${id}" type="password" autocomplete="${autocomplete}" placeholder="${placeholder}" required autocapitalize="none" spellcheck="false">
    <button type="button" class="reveal" aria-label="显示${label}" aria-controls="${id}" data-label="${label}" aria-pressed="false">${I("Eye")}</button>
   </div>`;
}

function memberName() {
  return `<label for="member-name">个人账号</label><div class="login-field">${I("Fingerprint")}
    <input id="member-name" name="username" autocomplete="username" spellcheck="false"
      autocapitalize="none" maxlength="64" placeholder="输入个人账号" required></div>`;
}

// Keep the kit key, activation code and local profile on this device.
async function membershipProof(files, password) {
  const message = "请同时选择 Recall.key 和 activation.code，或选择已配对的 access.json 或 recall.json。";
  if (!files.length || files.length > 2 || files.some(f => f.size > 65536)) throw Error(message);
  const bytes = s => new TextEncoder().encode(s);
  const hex = b => Array.from(new Uint8Array(b), n => n.toString(16).padStart(2, "0")).join("");
  const hash = s => crypto.subtle.digest("SHA-256", bytes(s));
  const sha = async s => hex(await hash(s));
  let key, invite, paired;
  if (files.length === 2) {
    const one = files.find(f => f.name === "Recall.key");
    const two = files.find(f => f.name === "activation.code");
    if (!one || !two) throw Error(message);
    key = (await one.text()).trim();
    invite = (await two.text()).trim();
    if (!/^[a-f0-9]{64}$/.test(invite)) throw Error(message);
    paired = await sha("recall-learning-v1:" + invite);
  } else {
    const file = files[0];
    if (!["access.json", "recall.json"].includes(file.name)) throw Error(message);
    let profile;
    try { profile = JSON.parse(await file.text()); } catch { throw Error(message); }
    if (profile?.url?.replace?.(/\/+$/, "") !== location.origin ||
        !/^[a-f0-9]{64}$/.test(profile.learning_proof))
      throw Error("当前配置没有本站配对证明，请改用个人安装包中的两个文件。");
    key = profile.token;
    paired = profile.learning_proof;
  }
  if (!/^rka_[\w-]{44}$/.test(key)) throw Error(message);
  const {nonce} = await api("member", {op:"challenge"});
  const fingerprint = await sha(key);
  const input = bytes(["Recall Studio member v1", location.origin, nonce, fingerprint, await sha(password)].join("\n"));
  const sign = async secret => {
    const cryptoKey = await crypto.subtle.importKey("raw", await hash(secret),
      {name:"HMAC", hash:"SHA-256"}, false, ["sign"]);
    return hex(await crypto.subtle.sign("HMAC", cryptoKey, input));
  };
  return {nonce, fingerprint, kit:invite ? await sign(invite) : "0".repeat(64), paired:await sign(paired)};
}

function memberReceipt(result) {
  if ((webStudio && !result.session) || !result.user || !/^rkr_[\w-]{43}$/.test(result.recovery)) throw Error("开通结果异常，请重新登录。");
  if (webStudio) forgetSession();
  else {
    if (modal.open) modal.close();
    workspace.reset();
    store = null;
  }
  displayPanel(`<h1 id="access-title">保存个人恢复码</h1>
    <p class="muted">登录账号为 <strong>${esc(result.user)}</strong>。忘记口令时，用下方恢复码自行重设。请存入私人密码管理器。</p>
    <div class="member-receipt"><code>••••••••••••••••</code>
      <button type="button" id="show-recovery">显示</button></div>
    <p class="entry-footnote" role="status">恢复码只在此处提供，旧恢复码已失效。</p>
    <button type="button" class="primary" id="copy-recovery">复制账号和恢复码</button>
    <button type="button" class="entry-cancel" id="member-ready">进入设备管理 ${I("ArrowRight")}</button>`);
  const box = $(".member-receipt code");
  $("#show-recovery").onclick = e => {
    const reveal = e.currentTarget.textContent === "显示";
    box.textContent = reveal ? result.recovery : "••••••••••••••••";
    e.currentTarget.textContent = reveal ? "隐藏" : "显示";
  };
  $("#copy-recovery").onclick = () => copyApi(
    "EternityX Studio\n账号：" + result.user + "\n恢复码：" + result.recovery, $(".entry-footnote"),
    "已复制，请保存到私人密码管理器。");
  $("#member-ready").onclick = () => {
    history.replaceState(null, "", "/#clients");
    location.reload();
  };
}

function memberEntry(recover) {
  displayPanel(`<h1 id="access-title">${recover ? "重设个人口令" : "开通个人登录"}</h1>
    <p class="muted">${recover ? "请输入账号和保存的恢复码。重设后，其他网页登录会退出，设备密钥不变。" :
      "仅限已有用户。请在个人安装包的「工具」目录同时选择 Recall.key 和 activation.code，或选择已配对的 access.json 或 recall.json。文件只在本机读取。"}</p>
    <form id="signin" method="post">
      ${recover ? memberName() + passwordField("member-code","个人恢复码","输入恢复码","off") :
        '<label for="kit-files">个人安装凭据</label><input type="file" id="kit-files" multiple required>'}
      ${passwordField("password","新个人口令","设置个人口令","new-password")}
      ${passwordField("confirmation","确认口令","再输入一次","new-password")}
      <p class="err" role="alert"></p>
      <button type="submit" class="primary">${recover ? "重设并登录" : "验证并开通"}${I("ArrowRight")}</button>
    </form><button class="entry-cancel" id="member-back" type="button">返回登录</button>`);
  const form = $("#signin");
  $("#member-back").onclick = () => { if (!form.hasAttribute("aria-busy")) loadEntry(); };
  revealFields(form);
  handleEntry(form, async () => {
    const password = $("#password").value, confirm = $("#confirmation").value;
    if (password.normalize() !== confirm.normalize()) throw Error("两次输入的口令不一致。");
    const payload = recover
      ? {op:"recover", user:$("#member-name").value.trim(), code:$("#member-code").value.trim()}
      : {op:"activate", ...await membershipProof([...$("#kit-files").files], password)};
    const result = await api("member", {...payload, password, confirm});
    form.reset();
    memberReceipt(result);
  });
}

function changeMemberPassword() {
  const local = !webStudio && store.can_open_login;
  popup(local ? "开通个人登录" : "修改个人口令", `<form id="member-password" method="post">
    <p>当前账号为 ${esc(store.user)}。${local ? "开通后使用此账号和新口令登录网页版。" : "修改后，其他网页登录会退出，设备密钥不变。"}</p>
    ${local ? "" : '<label>当前口令<input type="password" required name="current" autocomplete="current-password"></label>'}
    <label>新口令<input type="password" required name="password" autocomplete="new-password"></label>
    <label>确认口令<input type="password" required name="confirm" autocomplete="new-password"></label>
    <button class="primary" type="submit">${local ? "开通并获取恢复码" : "保存并更新恢复码"}</button></form>`);
  task("#member-password", async (data, form) => {
    const result = await api(local ? "studio/open-login" : "password", data);
    form.reset();
    memberReceipt(result);
  });
}

function revealFields(form) {
  form.querySelectorAll(".reveal").forEach((button) => {
    button.onclick = () => {
      const field = document.getElementById(
        button.getAttribute("aria-controls"),
      );
      const visible = field.type === "password";
      field.type = visible ? "text" : "password";
      button.setAttribute("aria-pressed", String(visible));
      button.setAttribute(
        "aria-label",
        (visible ? "隐藏" : "显示") + button.dataset.label,
      );
    };
  });
}

function showEntry(mode, info = "") {
  const verify = mode === "verify",
    setup = mode === "setup";
  let title, description, contents, submit, extra;
  if (verify) {
    title = "首次设置管理口令";
    description =
      "在已配对的 Mac 上双击「查看首次设置码」，输入窗口中显示的 12 位数字。";
    contents = `<label for="setup-code">首次设置码</label>
      <div class="login-field">${I("Fingerprint")}<input id="setup-code" type="text" name="setup-code" inputmode="numeric" autocomplete="one-time-code" autocapitalize="none" spellcheck="false" maxlength="16" placeholder="输入 12 位设置码" required></div>`;
    submit = "验证并继续";
    extra = `<p class="entry-footnote">设置码在 10 分钟内有效，只能使用一次。</p>
      <details><summary>正在使用已配对的 Mac？</summary>
       <p>双击「首次设置管理口令.command」即可在本机浏览器直接设置，无需手动输入设置码。</p></details>`;
  } else {
    title = setup ? "设置管理口令" : "登录记忆空间";
    description = setup
      ? "请设置一组不易猜到的口令，所有设备通用。"
      : "登录后管理自己的记忆、设备和密钥。";
    contents =
      (setup ? `<input class="account-name" name="username" autocomplete="username" aria-label="账户" readonly tabindex="-1" value="Recall Studio">` : memberName()) +
      passwordField(
        "password",
        setup ? "新管理口令" : "登录口令",
        setup ? "输入新管理口令" : "输入口令",
        setup ? "new-password" : "current-password",
      ) +
      (setup
        ? passwordField(
            "confirmation",
            "确认口令",
            "再输入一次管理口令",
            "new-password",
          )
        : "");
    submit = setup ? "设置并登录" : "登录";
    extra = setup
      ? `<button type="button" class="entry-cancel" id="cancel-setup">取消本次设置</button>`
      : `<div class="member-links"><button type="button" id="member-open">首次开通个人登录</button>
          <button type="button" id="member-reset">找回个人口令</button></div>
         <details><summary>忘记管理口令？</summary><p>管理账号仍使用 EternityX 服务器本机恢复命令，详见交付目录 docs 下的 https.md。</p></details>`;
  }
  displayPanel(`<h1 id="access-title">${title}</h1>
    <p class="muted">${description}</p>
    <form id="signin" data-mode="${mode}" method="post">
      ${contents}
      <p class="err" role="alert" aria-live="polite">${esc(info)}</p>
      <button type="submit" class="primary">${submit}${I("ArrowRight")}</button>
    </form>${extra}`);
  const form = $("#signin"),
    err = form.querySelector(".err");
  revealFields(form);
  for (const button of document.querySelectorAll(".member-links button")) {
    button.onclick = () => { if (!form.hasAttribute("aria-busy")) memberEntry(button.id === "member-reset"); };
  }
  if (setup)
    $("#cancel-setup").onclick = async () => {
      if (form.hasAttribute("aria-busy")) return;
      form.reset();
      try {
        await api("cancel-setup", {});
        await loadEntry();
      } catch {
        err.textContent = "取消失败，请刷新页面重试。";
      }
    };
  handleEntry(form, async () => {
    if (verify) {
      const code = $("#setup-code").value.replace(/[\s-]/g, "");
      if (!/^[0-9]{12}$/.test(code)) {
        $("#setup-code").focus();
        err.textContent = "请输入 12 位数字。";
        return;
      }
      return verifySetup(code);
    }
    const password = $("#password").value;
    if (setup) {
      const normalized = password.normalize("NFC");
      if (!normalized.trim()) {
        err.textContent = "管理口令不能为空或全是空格。";
        $("#password").focus();
        return;
      }
      if (normalized !== $("#confirmation").value.normalize("NFC")) {
        err.textContent = "两次输入的口令不一致，请重新确认。";
        $("#confirmation").select();
        return;
      }
    }
    try {
      const result = setup
        ? await api("setup", { password, confirm: $("#confirmation").value })
        : await api("login", {password, user:$("#member-name").value.trim()});
      form.reset();
      token = result.session;
      await refresh(true);
    } catch (error) {
      if (setup && [401, 409].includes(error.status))
        return loadEntry(error.message);
      if (token && !store) {
        forgetSession();
        return showEntry("login", "登录后加载失败，请刷新页面。");
      }
      throw error;
    }
  });
}

async function verifySetup(code) {
  try {
    await api("verify-setup", { code });
    showEntry("setup");
    $("#password").focus();
  } catch (error) {
    if (error.status === 409) return showEntry("login", error.message);
    if (error.status === 401) return showEntry("verify", error.message);
    throw error;
  }
}

async function loadEntry(info = "", code = "") {
  try {
    const { mode } = await api("status");
    if (!["verify", "setup", "login"].includes(mode)) throw new Error();
    if (code && mode !== "login") return await verifySetup(code);
    showEntry(mode, info);
  } catch {
    displayPanel(`<h1 id="access-title">无法读取登录状态</h1>
      <p class="muted">请检查网络连接，稍后再试。</p>
      <button class="primary" type="button" id="entry-retry">重新连接</button>`);
    $("#entry-retry").onclick = () => location.reload();
  }
}

let loginAttempt = 0;
async function start(ticket) {
  const attempt = ++loginAttempt;
  if (webStudio) {
    try {
      token = (await api("session")).session;
    } catch {
      return loadEntry("", ticket);
    }
  } else if (ticket) {
    const session = await api("login", { ticket }, "POST", () => loginAttempt === attempt);
    if (attempt !== loginAttempt) return;
    token = session.token;
    sessionStorage.setItem("recall-session", token);
  }
  if (!token) return login();
  await refresh(true);
}

function remember() {
  const prefs = { mode, theme, view };
  const session = token, scope = store?.project, owner = store?.user;
  const current = () => session && session === token && scope === store?.project && owner === store?.user;
  lastPrefs = lastPrefs
    .then(async () => {
      if (!current()) return false;
      await api("studio/preferences", prefs);
      return !!current();
    })
    .catch(() => {
      if (current()) notice("视图偏好保存失败，可稍后重试。");
      return false;
    });
  return lastPrefs;
}
// Search strings and unsaved edits live only in this document. The reload
// snapshot is tab-local, single-use, and contains only structured choices.
const paneSelection = ["", ""];
const reloadKey = "recall-memory-view";
let memoryScope = "", editRoute = "";
async function scopeForView(state) {
  try {
    const bytes = new TextEncoder().encode(JSON.stringify([state.project, state.user, token]));
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    return btoa(String.fromCharCode(...new Uint8Array(digest)));
  } catch {
    return ""; // No secure context means in-document navigation only.
  }
}
function resetMemoryView() {
  paneSelection.fill("");
  filter = "active";
  memoryScope = editRoute = "";
  try { sessionStorage.removeItem(reloadKey); } catch {}
}
window.addEventListener("pagehide", () => {
  if (!store || !token || !memoryScope || !workspace.memory) return;
  const selections = paneSelection.map(id => {
    const n = noteFor(id);
    return n && /^[0-9a-f]{32}$/.test(n.id) ? [n.id, n.revision] : null;
  });
  try {
    sessionStorage.setItem(reloadKey, JSON.stringify({
      scope: memoryScope, route: workspace.current, selections, filter, category, until,
      directory: branches.directory(), network: window.recallNetwork?.enabled,
    }));
  } catch {} // Storage is optional.
});
function restoreMemoryView(scope) {
  memoryScope = scope;
  try {
    const raw = sessionStorage.getItem(reloadKey);
    sessionStorage.removeItem(reloadKey);
    if (!raw || !scope || performance.getEntriesByType("navigation")[0]?.type !== "reload") return;
    const saved = JSON.parse(raw);
    if (saved.scope !== scope || "#" + saved.route !== location.hash) return;
    if (saved.network === false) window.recallNetwork?.restoreTree();
    if (Object.hasOwn(statuses, saved.filter)) filter = saved.filter;
    if (Object.hasOwn(kinds, saved.category)) {
      category = saved.category;
      if (/^[0-9a-f]{32}$/.test(saved.directory)) branches.focus(category + "/dir/" + saved.directory);
    }
    if (events.includes(saved.until)) until = saved.until;
    for (const i of [0, 1]) {
      const selected = saved.selections?.[i];
      const note = selected && noteFor(selected[0]);
      if (note && note.revision === selected[1]) paneSelection[i] = note.id;
    }
  } catch {} // Discard an unavailable or invalid snapshot.
}
let refreshId = 0,
  checking = false,
  failedChecks = 0;
async function refresh(initial = false, background = false, stillCurrent) {
  const current = ++refreshId;
  const saved = await api("studio/state", undefined, "GET", stillCurrent);
  const scope = initial ? await scopeForView(saved) : "";
  if (stillCurrent && !stillCurrent()) return;
  if (current !== refreshId || !token) return;
  if (background && (modal.open || document.hidden || userTyping())) return;
  if (store && (saved.user !== store.user || saved.project !== store.project)) {
    branches.leave(true);
    resetMemoryView();
    idx = category = categoryQuery = query = log = until = "";
  } else if (store && !$("#graph")) branches.invalidate();
  store = saved;
  if (initial) {
    theme = store.prefs.theme || "a";
    mode = store.prefs.mode || "dark";
    view = store.prefs.view || 0;
  }
  if (!store.calls.find((c) => c.id === log)) log = store.calls[0]?.id || "";
  if (idx && !store.notes.find((n) => n.id === idx)) idx = "";
  events = [
    ...new Set(
      store.notes.filter((n) => n.status === "active").map((n) => n.updated),
    ),
  ].sort();
  if (until && !events.includes(until)) until = "";
  if (initial) {
    restoreMemoryView(scope);
    workspace.init();
  } else {
    workspace.update();
    $("#reviewInbox")?.recheck?.();
    $("#discovery")?.recheck?.();
    $("#auBatches, .au-effect")?.recheck?.();
  }
}
function userTyping() {
  return $("#shell")?.classList.contains("expanded") || !!document.activeElement?.matches(
    "input,textarea,select,[contenteditable=true]",
  );
}
async function checkUpdates() {
  if (document.hidden || !store || !token || checking) return;
  checking = true;
  const previous = store;
  try {
    const current = await api("studio/version");
    if (modal.open) await $("#contextPreview")?.recheck?.();
    if (
      previous === store &&
      current.version !== store.version &&
      !modal.open &&
      !userTyping()
    ) {
      await refresh(false, true);
    }
    if (failedChecks >= 2) notice("已重新连接 EternityX。");
    failedChecks = 0;
  } catch {
    if ($("#contextPreview")) modal.close();
    if (token && ++failedChecks === 2)
      notice("暂时无法同步，请检查 EternityX 服务器连接。");
  } finally {
    checking = false;
  }
}
setInterval(checkUpdates, 5000);
document.addEventListener("visibilitychange", () => {
  if (document.hidden && $("#contextPreview")) modal.close();
  checkUpdates();
});
for (const event of ["hashchange", "pagehide"]) {
  window.addEventListener(event, () => {
    if ($("#contextPreview")) modal.close();
  });
}

function setTheme(t) {
  if (t === theme) return;
  theme = t;
  remember();
  workspace.update();
}
function matchesFilter(n, text) {
  const term = text.trim().toLowerCase();
  if (!term) return true;
  if (!searchText.has(n)) searchText.set(n, [n.title, n.client, n.owner, n.body].join(" ").toLowerCase());
  return searchText.get(n).includes(term);
}
function viewAs(v) {
  // Keep separate selections when the list and the graph have different
  // filters. A first visit can follow a compatible selection in the other pane.
  const previous = noteFor(idx);
  const resume = v === 0 && branches.resume();
  const overview = v === 0 && !resume && ["home", "calls"].includes(workspace.current);
  if (overview) {
    category = categoryQuery = until = paneSelection[0] = "";
    branches.focus();
  }
  const candidate = !overview && (noteFor(paneSelection[v]) || (!resume && view !== 2 && previous));
  view = v;
  idx = "";
  if (
    candidate &&
    ((v === 1 && candidate.status === filter && matchesFilter(candidate, query)) ||
      (v === 0 &&
        candidate.status === "active" &&
        (!until || candidate.updated <= until) &&
        (!category || category === candidate.kind) &&
        matchesFilter(candidate, categoryQuery)))
  ) idx = candidate.id;
  opened = false;
  remember();
  render();
}
function paint() {
  const d = mode === "dark" || (mode === "system" && darkQuery.matches);
  document.body.className =
    theme + " " + (d ? "dark" : "light") + (opened ? " showing" : "");
}
const navNames = ["记忆图谱", "记忆列表", "召回记录"];

const dot = (n) =>
  `<span class="dot" style="--cat:var(--${visualKey(n)})"></span>`;
const ico = (name, k = "s") =>
  `<span class="typeicon" style="--cat:var(--${k})">${I(name)}</span>`;
const action = (label, fn, icon, cls = "") =>
  `<button type="button" class="${cls}" data-cmd="${esc(fn)}">${icon ? I(icon) : ""}${esc(label)}</button>`;
// Dropping a state snapshot also drops its lookup tables, including on sign-out.
const noteIndexes = new WeakMap(), searchText = new WeakMap();
function noteFor(id) {
  if (!store || !id) return;
  if (!noteIndexes.has(store)) noteIndexes.set(store, new Map(store.notes.map(n => [n.id, n])));
  return noteIndexes.get(store).get(id);
}
const clientIcon = (name) =>
  name.toLowerCase().includes("codex")
    ? "SquareTerminal"
    : name.toLowerCase().includes("hermes")
      ? "Feather"
      : "Cable";
const active = () =>
  store.notes.filter(
    (n) => n.status === "active" && (view !== 0 || !until || n.updated <= until),
  );
function related(n) {
  const allowed = active();
  return allowed.filter(
    (m) =>
      m.id !== n.id && (m.related.includes(n.id) || n.related.includes(m.id)),
  );
}
function memoryViews(selected) {
  return `<div class="memory-views" role="group" aria-label="记忆视图">
    ${[["list","列表","List"],["map","图谱","Waypoints"],["atlas","目录","Layers"]].map(([key,name,icon]) =>
      `<button data-cmd="route ${key}" aria-pressed="${selected === key}">${I(icon)}${name}</button>`).join("")}
  </div>`;
}
function heading() {
  let info =
    view === 0
      ? active().length + " 条已生效"
      : view === 1
        ? store.notes.length + " 条记忆"
        : "最近 " + store.calls.length + " 次检索";
  const drafts = store.notes.filter(n => n.status === "draft").length;
  const switcher = view < 2 ? memoryViews(workspace.current) : "";
  return `<div class="heading"><div><h1>${navNames[view]}<small>${info}</small></h1></div>
 <div class="row">${switcher}${view === 0 && drafts && !store.decisions?.delegated ? action(drafts + " 条待确认", "toStatus draft", "Inbox", "action") : ""}${btn("RotateCcw", "刷新", "reloadData")}</div></div>`;
}
async function reloadData() {
  try {
    await refresh();
    notice("已更新");
  } catch (e) {
    notice(e.message);
  }
}
const empty = (title, text, button = "") =>
  `<div class="zero">${ico("Orbit", "p")}<h2>${title}</h2><p>${text}</p>${button}</div>`;
function render(keep = false) {
  if (!store) return;
  const scroll = keep ? $(".feed")?.scrollTop || 0 : 0,
    detail = keep ? $("aside")?.scrollTop || 0 : 0;
  if (!view) {
    if (idx) {
      const selected = active().find((n) => n.id === idx);
      if (selected) category = selected.kind;
      else idx = "";
    }
    if (!active().some((n) => n.kind === category)) category = categoryQuery = "";
  } else if (view === 1 && noteFor(idx)?.status !== filter) idx = "";
  if (view < 2) paneSelection[view] = idx;
  workspace.showMemory();
  $("#memory").innerHTML =
    `<main class="${!view ? "map" : ""}">${heading()}${!view && active().length ? window.recallNetwork?.switcher() || "" : ""}${!view ? graph() + timeline() : view === 1 ? listing() : audit()}</main><div class="shade" data-cmd="dismiss"></div><aside aria-label="详情">${details()}</aside>`;
  if (view === 1) updateRows();
  if ($("#graph")) wire();
  else branches.leave();
  if ($(".feed")) $(".feed").scrollTop = scroll;
  $("aside").scrollTop = detail;
  if (opened && narrow()) {
    $("main").inert = true;
    $("header").inert = true;
    $("#rail").inert = true;
    $("aside button")?.focus({ preventScroll: true });
  }
}
function changeFilter(s) {
  filter = s;
  idx = "";
  opened = false;
  render();
}
function toStatus(s) {
  view = 1;
  query = "";
  changeFilter(s);
  remember();
}
// A change of selection doesn't invalidate the feed, filters or navigation.
function selectEntry(cmd, id) {
  const feed = $("#memory .feed"), aside = $("#memory aside");
  if (!feed || !aside || !/^[a-z0-9_-]+$/i.test(id)) return false;
  const entry = feed.querySelector(`[data-cmd="${cmd} ${id}"]`);
  if (!entry) return false;
  feed.querySelector(".entry.on")?.classList.remove("on");
  entry.classList.add("on");
  if (view === 1) paneSelection[1] = idx;
  aside.innerHTML = details();
  aside.scrollTop = 0;
  paint();
  if (opened) {
    $("#memory main").inert = $("header").inert = $("#rail").inert = true;
    aside.querySelector("button")?.focus({ preventScroll: true });
  }
  return true;
}
function jump(id, graphOnly = false) {
  const n = noteFor(id);
  if (id && !n) return;
  if (view === 2 || graphOnly || (n && n.status !== "active")) {
    view = n?.status === "active" || !id ? 0 : 1;
    remember();
  }
  if (view === 1 && n) filter = n.status;
  if (!view && n && until && n.updated > until) until = "";
  if (!view && category !== n?.kind) categoryQuery = "";
  idx = id;
  opened = narrow();
  if (view === 1 && workspace.current === "list" && selectEntry("jump", id)) return;
  const y = $(".feed")?.scrollTop || 0;
  render();
  if ($(".feed")) $(".feed").scrollTop = y;
}
function dismiss() {
  opened = false;
  if (workspace.memory && view !== 0 && $("#memory .feed")) {
    paint();
    $("#memory main").inert = false;
    workspace.menu(false);
    $("#memory .entry.on")?.focus({ preventScroll: true });
    return;
  }
  render(true);
}
function item(n, extra = "", command = "jumpGraph") {
  return `<button class="item" data-cmd="${command} ${esc(n.id)}">${dot(n)}<span class="truncate">${esc(n.title)}</span><small>${esc(extra || kinds[n.kind])}</small>${I("ChevronRight")}</button>`;
}
function groups(cards) {
  const counts = new Map();
  for (const { kind } of cards) counts.set(kind, (counts.get(kind) || 0) + 1);
  return Object.keys(kinds).filter((kind) => counts.has(kind))
    .map((kind) => ({ kind, count: counts.get(kind) }));
}
function selectCategory(kind, key=kind) {
  branches.focus(key);
  if (kind !== category) categoryQuery = "";
  category = kind;
  idx = "";
  opened = narrow();
  render();
}
function categoryRows() {
  const term = categoryQuery.trim().toLowerCase();
  return (branches.selected()?.cards || active()).filter((n) => n.kind === category &&
    [n.title, n.body, n.client, n.owner].join(" ").toLowerCase().includes(term))
    .map((n) => item(n, fmt(n.updated))).join("") || '<p class="muted">没有匹配的记忆</p>';
}
function recallTrace(trace, props) {
  if (!trace)
    return '<p class="description">没有可查看的分步数据。宿主注入和实际采用情况未知。</p>';
  const ms = (us) => (us / 1000).toFixed(2) + " 毫秒";
  const deep = trace.lookup;
  const optimized = trace.optimization;
  const facts = [];
  if (deep) {
    const route = deep.provider === "astra" ? "Astra" : "Flash";
    const triggers = {empty:"本地未找到", weak:"本地匹配较弱", complex:"复杂决策或跨期变化"};
    const results = {expanded:"已按计划复查", no_plan:"没有可用改写", stale:"授权或来源已变化",
      timeout:"超时，保留本地结果", error:"补查失败，保留本地结果", busy:"队列忙，保留本地结果",
      budget:"已达用量限制"};
    const start = optimized?.preflight ? "本地 → 预查" : "本地";
    facts.push(["检索路径", deep.usage ? `${start} → ${route} → 本地核对` : `${start} · ${route} 未发出`],
      ["触发原因", Object.hasOwn(triggers,deep.reason) ? triggers[deep.reason] : "未知"],
      ["处理结果", Object.hasOwn(results,deep.state) ? results[deep.state] : "未知"]);
    if (typeof deep.directions === "string" && /^[a-f]{2}$/.test(deep.directions)) {
      const labels = {a:"决定与原因", b:"后续变更", c:"当前状态", d:"反例与冲突", e:"项目关系", f:"阶段与时间"};
      facts.push(["取证顺序", Array.from(deep.directions, key => labels[key]).join(" → ")]);
    }
    if (deep.state === "expanded")
      facts.push(["补查结果", `初查 ${deep.before} 条，补查 ${deep.probes} 次，新增候选 ${deep.added} 条`]);
    if (deep.usage) facts.push(["模型用量", Number.isSafeInteger(deep.usage.total_tokens)
      ? `${deep.usage.total_tokens} Token · ${deep.usage.elapsed_ms} 毫秒`
      : deep.usage.status === "running" ? "等待结算" : "用量未知"]);
  } else if (trace.automatic) facts.push(["检索路径", optimized?.preflight ? "本地召回 → 本地预查" : "本地召回"]);
  if (optimized && typeof optimized.id === "string" && /^[a-f0-9]{32}$/.test(optimized.id)) {
    facts.push(["检索策略", `Astra 优化版 ${optimized.id.slice(0,8)}`]);
    const actualWeight = trace.semantic_weight ?? optimized.weight;
    if (Number.isFinite(actualWeight)) {
      facts.push(["向量权重", actualWeight === optimized.weight ? actualWeight :
        `${actualWeight} · 本次沿用原排序`]);
    }
    if (optimized.preflight) {
      const result = optimized.error ? "预查异常" : optimized.saved ? "省去 Flash 调用" : "依据不足";
      const timing = Number.isSafeInteger(optimized.ms) ? ` · ${optimized.ms} 毫秒` : "";
      facts.push(["本地预查", window.recallAutomation.flashRoute(optimized.flash)],
        ["预查结果", result + timing]);
    }
  }
  if (trace.confirmed_alias) facts.push(["项目关联", "通过已确认的项目简称找到"]);
  if (!optimized && trace.semantic_weight && trace.semantic_weight !== 1) facts.push(["语义权重", trace.semantic_weight]);
  const extra = trace.ranked - trace.filtered + trace.shared - trace.returned;
  let reason = "";
  if (!trace.returned) {
    reason = !trace.indexed
      ? "当前可检索的索引为空，也没有匹配的共享经验。"
      : !trace.candidates
        ? "没有记录通过标题或正文的匹配条件。"
        : trace.restricted
          ? "候选中有需要留在本地的记录，没有可自动提供的内容。"
          : "候选未通过自动上下文的相关性检查。";
  }
  const elapsed = deep ? deep.ms + " 毫秒" : (optimized?.preflight ? "最后一次本地检索 " : "") + ms(trace.total_us);
  return `<section class="block" id="recallTrace"><h3>${trace.automatic ? "自动上下文" : "主动检索"} · ${esc(elapsed)}</h3>
    ${facts.length ? props(facts) : ""}
    <p class="description">服务端返回 ${esc(trace.returned)} 条，最多 ${esc(trace.limit)} 条。宿主是否注入、模型是否采用均未知。</p>
    ${reason ? `<p class="description">${reason}</p>` : ""}
    <details class="dk-note"><summary>查看筛选过程</summary>
    ${props([
      ["有权检索的索引", trace.indexed + " 条"],
      ["词项匹配", trace.lexical + " 条"],
      ["正文 / 标题", trace.passages + " / " + trace.headings + " 条"],
      ["合并去重", trace.candidates + " 条候选"],
      [trace.automatic ? "排序后检查" : "排序后保留", trace.ranked + " 条"],
      ["自动过滤", trace.filtered + " 条"],
      ...(trace.automatic && trace.restricted != null ? [
        ["仅本地或受限", trace.restricted + " 条"],
        ["匹配分数不足", trace.low_score + " 条"],
        ["未满足查询条件", trace.unrelated + " 条"],
        ["内容重复", trace.repeated + " 条"],
      ] : []),
      ["另匹配共享经验", trace.shared + " 条"],
      ["合并后超出上限", extra + " 条"],
    ])}
    <p class="description">正文和标题可能命中同一条。词项用于辅助评分，不能与候选相加。</p>
    ${props([
      ["查询向量", ms(trace.encode_us)],
      ["词项匹配", ms(trace.lexical_us)],
      ["向量评分", ms(trace.scoring_us)],
      ["排序去重", ms(trace.ranking_us)],
      ["筛选与组装", ms(trace.filter_us)],
    ])}
    <p class="description">${deep ? "分步数据来自最终本地核对。总耗时含模型等待，超时后的用量按实际回执结算。" :
      optimized?.preflight ? "分步数据来自本地预查，不含初次召回耗时。" :
        "总耗时含排队和权限筛选，不含网络传输和日志写入。"}</p></details></section>`;
}

function previewAction(call) {
  if (call.preview === "recorded")
    return `<section class="block">${action("预览当时的召回片段", "previewContext", "Eye", "linkwide")}
      <p class="description">按原顺序核对当前仍可见的版本。未保存问题或片段正文。</p></section>`;
  if (call.preview === "unavailable")
    return '<p class="description">原客户端凭证或权限已变化，无法预览当时的片段。</p>';
  if (!call.trace || call.trace.automatic)
    return '<p class="description">此记录没有重放元数据，无法还原当时的片段。</p>';
  return "";
}

function previewContext() {
  const call = store.calls.find(c => c.id === log);
  if (view !== 2 || call?.preview !== "recorded") return;
  popup("预览当时的召回片段", '<div id="contextPreview" role="status">正在核对当前权限和版本…</div>');
  const root = $("#contextPreview");
  const session = token;
  const live = () => session === token && log === call.id && view === 2 && modal.open && root.isConnected;
  let loading = false;
  root.recheck = async () => {
    if (!live() || loading) return;
    loading = true;
    try {
      const data = await api("studio/context-preview/" + encodeURIComponent(call.id), undefined, "GET", live);
      if (!live()) return;
      if (data.status === "unrecorded" || data.status === "unavailable") {
        root.textContent = data.status === "unrecorded" ? "没有重放元数据。" : "原凭证或授权已变化，片段已隐藏。";
        return;
      }
      if (!["complete", "partial", "empty"].includes(data.status) || !Array.isArray(data.items)) throw new Error();
      const hidden = data.returned - data.items.length;
      const summary = `<p class="description">${esc(call.client)} · ${esc(fmt(call.at))} · ${data.client_access === "write" ? "读写" : "只读"}凭证尾号 ${esc(data.client_suffix)}</p>
        <p>当时返回 ${esc(data.returned)} 条，当前可预览 ${data.items.length} 条</p>
        <p class="description">策略 ${esc(data.policy)} · 最多 ${esc(data.limit)} 条 · 每条最多 ${esc(data.budget)} 字符</p>
        <p class="description">仅还原服务端返回的片段。宿主是否注入、模型是否采用均未知。</p>`;
      const warning = hidden ? `<p class="description">${esc(hidden)} 条因权限、版本或可见性变化以及内容冲突等原因无法回看。</p>` : "";
      const cards = data.items.map(n => `<article class="milestone evidence-card">
        <strong>第 ${esc(n.position)} 条 · v${esc(n.revision)} · ${esc(n.source)}</strong>
        <h3>${esc(n.title)}</h3><p class="bodycopy">${esc(n.content)}</p></article>`).join("");
      const markup = summary + warning + cards;
      if (root.innerHTML !== markup) root.innerHTML = markup;
    } catch {
      if (live()) root.textContent = "当前无法核对权限和版本，未显示片段。请关闭后重试。";
    } finally {
      loading = false;
    }
  };
  root.recheck();
}

function details() {
  const header = (t) =>
    `<div class="asidehd split"><b class="line">${I("PanelRight")}${t}</b><div class="onlymobile">${btn("X", "关闭详情", "dismiss")}</div>${!view && idx && !window.recallNetwork?.enabled ? btn("ArrowLeft", "返回分类", "returnCategory") : idx || view === 2 || (!view && category) ? btn("ArrowLeft", "返回项目概览", "backProject") : ""}</div>`;
  const props = (pairs) =>
    `<div class="meta">${pairs.map(([k, v]) => `<div>${k}</div><div>${esc(v)}</div>`).join("")}</div>`;
  if (view === 2) {
    const call = store.calls.find((c) => c.id === log);
    if (!call)
      return header("召回依据") + '<p class="muted">还没有检索记录。</p>';
    return (
      header("召回依据") +
      `<div class="subject"><div class="row">${ico(clientIcon(call.client), "c")}<h2>${esc(call.client)}</h2></div></div>` +
      props([
        ["调用时间", fmt(call.at)],
        ["检索编号", call.query],
        ...(!call.preview ? [["可回看的结果", call.hits.length + " 条"]] : []),
      ]) +
      previewAction(call) +
      recallTrace(call.trace, props) +
      (call.preview ? "" : `<section class="block reasons"><h3>可回看的返回结果</h3>
  ${call.hits.map((h) => item(noteFor(h.id), (h.keyword ? "词项 + " : "") + "向量 " + Number(h.similarity).toFixed(2))).join("") || '<p class="description">没有仍可回看的结果。</p>'}</section>
  <section class="block"><p class="description">数值为向量相似度。已撤回、归档或变更的版本会隐藏。记录不含查询原文。</p></section>`)
    );
  }
  if (!view && !idx && window.recallNetwork?.enabled && active().length) return window.recallNetwork.panel();
  if (!view && category && !idx) {
    const group = branches.selected();
    return header(esc(group.name) + " · " + group.cards.length + " 条") +
      `<section class="block"><input type="search" aria-label="筛选分类记忆" placeholder="在此分类中搜索" data-field-action="category" value="${esc(categoryQuery)}"><div id="categoryRows">${categoryRows()}</div></section>`;
  }
  let n = noteFor(idx);
  if (!n) {
    const cards = active(),
      sh = cards.filter((m) => m.scope === "shared");
    return (
      header("项目档案") +
      `<div class="subject"><div class="row">${ico("Orbit", "p")}<h2>${esc(store.project)}</h2></div></div>` +
      props([
        ["成员", store.user],
        ["生效记忆", cards.length + " 条"],
        ["项目共享", sh.length + " 条"],
      ]) +
      `<section class="block"><h3>记忆分类</h3>${
        groups(cards).map(({ kind, count }) =>
          `<button class="item" data-cmd="openCategory ${kind}">${dot({ kind })}<span>${kinds[kind]}</span><small>${count} 条</small>${I("ChevronRight")}</button>`
        ).join("") || '<p class="muted">暂无生效记忆</p>'
      }</section>${action("查看项目", "route projects", "FolderOpen", "linkwide")}`
    );
  }
  const owner = n.owner === store.user,
    near = view ? related(n) : [];
  const called = store.calls.find((c) => c.hits.some((h) => h.id === n.id));
  return (
    header(kinds[n.kind]) +
    `<div class="subject"><div class="row">${ico(kindsIcon[n.kind], visualKey(n))}<h2>${esc(n.title)}</h2></div><p class="bodycopy">${esc(n.body)}</p></div>
 ${owner ? `<div class="crud">${privateRecord(n) && n.status === "draft" ? action("项目复核", "reviews " + n.id, "Inbox", "action") : ""}${privateRecord(n) ? action("证据版本", "recordHistory " + n.id, "History") : ""}${action(n.status === "draft" && !privateRecord(n) ? "复核" : "编辑", `edit ${n.id}`, "PencilLine", "action")}${action("版本", `historyFor ${n.id}`, "History")}${n.status !== "archived" ? action("归档", `archiveNote ${n.id}`, "Archive") : ""}</div>` : ""}
 ${props([
   ["状态", statuses[n.status]],
   ["记录来源", n.client],
   ["归属", n.owner],
   ["可见范围", scopeName(n)],
   ["更新", fmt(n.updated)],
   ["当前版本", "v" + n.revision],
   ...(n.record
     ? [
         ["项目主题", n.record.topic],
         ["记录阶段", recordLabel(n.record)],
         ["证据摘要", n.record.evidence || "未提供"],
         ["分支", n.record.branch || "未指定"],
       ]
     : []),
   ...(n.origin ? [["来源编号", n.origin]] : []),
 ])}
 ${owner && n.client === "OpenViking" ? action("核对原始来源", `showSources ${n.id}`, "FolderOpen", "linkwide") : ""}
 ${!view ? branches.relations(n.id) : `<section class="block"><h3>直接关联 <small>${near.length}</small></h3>${near.map((m) => item(m)).join("") || '<p class="muted">暂无关联</p>'}</section>`}
 ${called ? action("查看召回依据", `showCall ${called.id}`, "History", "linkwide") : ""}`
  );
}
function backProject() {
  if (view !== 1) category = categoryQuery = "";
  idx = "";
  opened = false;
  if (view === 2) {
    view = 0;
    remember();
  }
  render();
}
function listing() {
  return `<div class="catalog"><div class="split"><div class="tabs">${Object.entries(
    statuses,
  )
    .map(
      ([s, t]) =>
        `<button aria-pressed="${s === filter}" class="${s === filter ? "on" : ""}" data-cmd="changeFilter ${s}">${t} ${store.notes.filter((n) => n.status === s).length}</button>`,
    )
    .join("")}</div>
 <input aria-label="筛选当前列表" type="search" placeholder="按内容、来源或作者筛选" value="${esc(query)}" data-field-action="filter"></div></div><div class="feed"></div>`;
}
function updateRows() {
  const feed = $("#memory .feed");
  if (!feed) return;
  const notes = store.notes.filter(n => filter === n.status && matchesFilter(n, query));
  if (!notes.length) {
    feed.innerHTML = empty(
      query ? "没有匹配的记忆" : "暂无" + statuses[filter] + "记忆",
      query ? "试试缩短关键词。" : "可以在其他状态下继续查看。",
      query ? action("清除筛选", "clearQuery", "X", "action") : "",
    );
    return;
  }
  // Keep matching buttons in place as the query narrows. Newly matching
  // rows are drawn from the same snapshot and inserted in source order.
  if (!feed._entries || !notes.every(n => feed._entries.has(n))) {
    feed.innerHTML = notes.map(n => `<button class="entry ${n.id === idx ? "on" : ""}" data-cmd="jump ${n.id}">${ico(kindsIcon[n.kind], visualKey(n))}<div><strong>${esc(n.title)}</strong><small>${esc(n.body)}</small><small>${esc(n.client)} · ${scopeName(n)} · ${esc(n.owner)}</small></div><time>${fmt(n.updated)}</time>${I("ChevronRight")}</button>`).join("");
    feed._entries = new Map(notes.map((n, i) => [n, feed.children[i]]));
    return;
  }
  const keep = new Set(notes);
  for (const [n, node] of feed._entries) {
    if (!keep.has(n) && node.isConnected) node.remove();
  }
  feed.querySelector(".zero")?.remove();
  let prior = null;
  for (const n of notes) {
    const node = feed._entries.get(n);
    node.classList.toggle("on", n.id === idx);
    if (!node.isConnected) feed.insertBefore(node, prior ? prior.nextSibling : feed.firstChild);
    prior = node;
  }
}
function showCall(id) {
  view = 2;
  log = id;
  opened = narrow();
  remember();
  if (workspace.current === "calls" && selectEntry("showCall", id)) return;
  render(true);
}
function audit() {
  return `<div class="feed">${store.calls.map((c) => `<button class="entry ${log === c.id ? "on" : ""}" data-cmd="showCall ${c.id}">${ico(clientIcon(c.client), "c")}<div><strong>${esc(c.client)}</strong><small>${fmt(c.at)} · ${c.trace ? (c.trace.automatic ? "自动" : "检索") + "返回 " + esc(c.trace.returned) + " 条" : c.hits.length + " 条可回看"}</small></div><time>${esc(c.query)}</time>${I("ChevronRight")}</button>`).join("") || empty("还没有检索记录", "从这里搜索一次，或为客户端开通读取权限。", action("检索记忆", "searchDialog", "Search", "action"))}</div>`;
}

const brand = `<div class="brand">
  <div class="mark"><svg aria-hidden="true" viewBox="0 0 300 300">
    <g transform="translate(150 150) scale(1)">
    <path d="M44 -40 C77 -91 111 -109 130 -74 C153 -31 106 18 35 14 L34 2 C104 6 133 -37 118 -65 C106 -88 77 -63 44 -40Z" fill="var(--brand-blue)"/>
    <circle cx="124" cy="-70" r="10" fill="var(--brand-gold)"/>
    <g transform="rotate(180)">
    <path d="M44 -40 C77 -91 111 -109 130 -74 C153 -31 106 18 35 14 L34 2 C104 6 133 -37 118 -65 C106 -88 77 -63 44 -40Z" fill="var(--brand-blue)"/>
    <circle cx="124" cy="-70" r="10" fill="var(--brand-gold)"/>
    </g>
    <g transform="translate(-77 -66) scale(1.0)">
    <path d="M0 -11 Q1 -1 10 0 Q1 1 0 11 Q-1 1 -10 0 Q-1 -1 0 -11Z" fill="var(--brand-gold)"/>
    </g>
    <g transform="rotate(180)">
    <g transform="translate(-77 -66) scale(1.0)">
    <path d="M0 -11 Q1 -1 10 0 Q1 1 0 11 Q-1 1 -10 0 Q-1 -1 0 -11Z" fill="var(--brand-gold)"/>
    </g>
    </g>
    <path d="M-53 -73C-7.0000 -20.0000 7.0000 -20.0000 53.0000 -73.0000C54.3522 -74.5580 55.8701 -71.9930 54.9000 -70.4350C15.4000 -9.0000 15.4000 9.0000 54.9000 70.4350C55.8701 71.9930 54.3522 74.5580 53.0000 73.0000C7.0000 20.0000 -7.0000 20.0000 -53.0000 73.0000C-54.3522 74.5580 -55.8701 71.9930 -54.9000 70.4350C-15.4000 9.0000 -15.4000 -9.0000 -54.9000 -70.4350C-55.8701 -71.9930 -54.3522 -74.5580 -53.0000 -73.0000Z" fill="var(--brand-ink)"/>
    <g transform="translate(0 0) scale(1.8199999999999998)">
    <path d="M0 -11 Q1 -1 10 0 Q1 1 0 11 Q-1 1 -10 0 Q-1 -1 0 -11Z" fill="var(--brand-gold)"/>
    </g>
    </g>
  </svg></div>
  <div><svg class="wordmark" viewBox="0 0 532 160" role="img" aria-label="EternityX">
    <title>EternityX</title>
    <g transform="translate(-220 -10) scale(1 1) skewX(0)">
    <g transform="translate(236 35) scale(1 1) skewX(0)">
    <g transform="translate(0 0) scale(1)">
    <path fill-rule="evenodd" d="M67 31 C91 -5 27 -6 15 24 C9 39 21 46 35 45 C-14 50 -9 99 35 91 Q55 87 70 67 C37 98 3 87 17 62 Q25 48 52 44 L53 40 C0 47 49 -5 66 13 Q71 18 63 27Z" fill="var(--brand-ink)"/>
    </g>
    <g transform="translate(0 0) scale(1)">
    <path fill-rule="evenodd" d="M86 24 L99 20 L90 42 H106 L104 46 H88 L75 79 C72 88 82 86 95 71 L97 74 C78 98 55 96 64 76 L76 46 H66 L68 42 H78Z" fill="var(--brand-ink)"/>
    </g>
    <g transform="translate(0 0) scale(1)">
    <path fill-rule="evenodd" d="M105 70 C97 92 119 89 137 68 L139 71 C113 106 79 94 96 61 C111 32 145 34 131 55 Q124 66 105 70Z M106 66 C129 60 135 34 120 47 Q112 53 106 66Z" fill="var(--brand-ink)"/>
    </g>
    <g transform="translate(0 0) scale(1)">
    <path fill-rule="evenodd" d="M133 55 C152 31 164 39 154 59 C169 33 185 36 180 50 C175 60 165 54 170 47 C159 53 151 75 145 90 H132 L148 49 Q148 43 135 57Z" fill="var(--brand-ink)"/>
    </g>
    <g transform="translate(0 0) scale(1)">
    <path fill-rule="evenodd" d="M176 57 C194 31 209 38 198 60 C221 29 241 36 229 60 L220 80 C217 88 227 85 239 70 L241 73 C224 97 199 98 208 77 L219 52 C224 39 201 54 192 77 L187 90 H174 L191 49 Q190 44 178 59Z" fill="var(--brand-ink)"/>
    </g>
    <g transform="translate(0 0) scale(1)">
    <path fill-rule="evenodd" d="M236 56 C255 31 267 39 259 57 L248 80 C244 90 259 81 268 69 L270 72 C251 98 227 98 236 77 L249 49 Q248 44 238 58Z" fill="var(--brand-ink)"/>
    </g>
    <g transform="translate(12 0) scale(1)">
    <path fill-rule="evenodd" d="M268 42 H284 L294 20 L308 16 L296 42 H315 L313 46 H294 L279 80 Q274 94 301 71 L304 74 C281 102 257 98 267 76 L282 46 H266Z" fill="var(--brand-ink)"/>
    </g>
    <g transform="translate(12 0) scale(1)">
    <path fill-rule="evenodd" d="M300 73 C312 58 317 39 330 40 Q342 40 334 57 L324 79 C318 96 344 79 359 43 L372 40 L349 95 C336 130 284 127 299 103 Q304 96 321 95 Q298 109 311 115 Q325 121 340 89 L346 76 C326 103 304 97 311 78 L322 53 Q325 42 304 76Z" fill="var(--brand-ink)"/>
    </g>
    <g transform="translate(-10 0) scale(1)">
    <path fill-rule="evenodd" d="M405 37 C430 -5 447 7 448 36 L449 45 C464 24 479 0 493 8 C504 16 489 30 483 17 Q475 17 450 50 C452 92 467 98 497 68 C475 104 440 101 437 63 C413 96 395 101 390 90 C386 80 398 75 402 85 Q413 86 436 57 C432 13 426 12 407 39Z" fill="var(--brand-ink)"/>
    </g>
    <g transform="translate(260 24) scale(0.8)">
    <path d="M0 -11 Q1 -1 10 0 Q1 1 0 11 Q-1 1 -10 0 Q-1 -1 0 -11Z" fill="var(--brand-gold)"/>
    </g>
    </g>
    </g>
  </svg>
  <svg class="studio-script" viewBox="0 0 298 125" role="img" aria-label="Studio" fill="var(--brand-ink)">
    <title>Studio</title>
    <path d="M68 40 C95 8 53 5 39 24 C23 47 90 54 68 88 C51 115 -7 110 6 81 Q11 70 25 72 C-4 83 19 111 48 95 C83 75 6 61 29 27 C46 1 103 4 81 36 Q73 45 68 40Z"/>
    <path d="M80 48 H94 L104 26 L117 22 L105 48 H125 L123 52 H103 L87 89 Q83 102 111 77 L114 80 C88 109 66 107 77 84 L92 52 H78Z"/>
    <path d="M107 81 L122 49 L134 46 L115 88 Q111 104 143 70 L153 49 L165 46 L146 88 Q142 101 168 78 L171 81 Q138 117 134 93 L136 87 C111 114 95 102 107 81Z"/>
    <path fill-rule="evenodd" d="M204 53 L221 14 L234 10 L200 88 Q196 102 222 78 L225 81 Q194 116 188 94 L189 89 C168 115 151 100 164 72 C174 51 195 40 204 53Z M201 59 C191 41 164 89 176 94 Q188 96 201 59Z"/>
    <path d="M215 84 L231 49 L243 46 L225 87 Q220 103 246 78 L249 81 C227 108 204 109 215 84Z M237 33 Q239 24 247 26 Q254 29 247 36 Q236 43 237 33Z"/>
    <path fill-rule="evenodd" d="M282 68 C274 98 237 116 238 87 C239 60 276 33 283 56 L284 64 Q289 65 297 57 Q293 70 282 68Z M276 68 Q266 65 274 55 C259 48 239 102 256 94 Q269 88 276 68Z"/>
  </svg></div>
</div>`;
function btn(icon, title, act) {
  return (
    '<button class="icon" aria-label="' +
    title +
    '" title="' +
    title +
    '" data-cmd="' +
    esc(act) +
    '">' +
    I(icon) +
    "</button>"
  );
}
function graph() {
  const filtered = active();
  if (!filtered.length)
    return empty(
      archiveTotal() ? "这个空间收录了历史资料" : "从第一条记忆开始",
      archiveTotal()
        ? "资料库中的 " +
            archiveTotal().toLocaleString("zh-CN") +
            " 条记录仅供查阅，不会自动参与召回。"
        : "新建一条项目决定，或接入你常用的 AI 客户端。",
      archiveTotal()
        ? action("打开资料库", "libraryDialog", "Files", "primary")
        : `<div class="row">${action("新增记忆", "edit", "Plus", "primary")}${action("接入客户端", "clients", "Cable", "action")}</div>`,
    );
  branches.prepare();
  if(window.recallNetwork?.enabled) return window.recallNetwork.markup();
  return `<div id="graph"><div class="branch-bar"></div>
    <svg id="map" aria-label="记忆分支与关联"></svg><span class="branch-key" role="status"></span>
    <div class="tools">${btn("Minus", "缩小", "scaleBy .8")}${btn("Focus", "适应窗口", "fit")}${btn("Plus", "放大", "scaleBy 1.25")}</div></div>`;
}
function move() {
  const box=$("#map").viewBox.baseVal;
  const x=box.width/2, y=box.height/2;
  $("#world").setAttribute(
    "transform",
    `translate(${dx} ${dy}) translate(${x} ${y}) scale(${zoom}) translate(${-x} ${-y})`,
  );
}
function scaleBy(f) {
  zoom = Math.max(0.6, Math.min(3, zoom * f));
  move();
}
function fit() {
  zoom = 1;
  dx = dy = 0;
  move();
}
function wire() {
  if(window.recallNetwork?.enabled) return window.recallNetwork.mount();
  branches.mount();
  let svg = $("#map"),
    p;
  svg.onpointerdown = (e) => {
    if (e.button !== 0) return;
    p = {
      x: e.clientX,
      y: e.clientY,
      id: e.target.closest(".node")?.dataset.target,
      s: svg.getScreenCTM().inverse().a,
      u: dx,
      v: dy,
    };
    svg.setPointerCapture(e.pointerId);
  };
  svg.onpointermove = (e) => {
    if (!p) return;
    let x = e.clientX - p.x,
      y = e.clientY - p.y;
    if (Math.hypot(x, y) > 5) p.drag = true;
    if (!p.drag) return;
    dx = Math.max(-420 * zoom, Math.min(420 * zoom, p.u + x * p.s));
    dy = Math.max(-300 * zoom, Math.min(300 * zoom, p.v + y * p.s));
    move();
  };
  svg.onpointerup = () => {
    if (!p) return;
    const last = p;
    p = null;
    if (!last.drag && last.id !== undefined) branches.activate(last.id);
  };
  svg.onpointercancel = () => (p = null);
  svg.onkeydown = (e) => {
    const n = e.target.closest(".node");
    if (n && ["Enter", " "].includes(e.key)) {
      e.preventDefault();
      branches.activate(n.dataset.target);
      if (!narrow())
        $(".node[aria-pressed=true]")?.focus({ preventScroll: true });
    }
  };
}
function timeline() {
  const length = events.length;
  const step = until ? events.indexOf(until) : length - 1;
  return `<div class="timeline">
 <div class="line">${I("Clock3")}<span>更新截至</span></div>
 <div class="track"><div class="ticks" style="--pct:${length > 1 ? (step * 100) / (length - 1) : 100}%"></div>
 <input aria-label="按最后更新时间筛选" title="只显示在选定时间之前更新的当前版本" type="range" min="0" max="${Math.max(1, length - 1)}" value="${Math.max(length <= 1 ? 1 : 0, step)}" ${length <= 1 ? "disabled" : ""} data-field-action="timeline"></div>
 <time>${length ? fmt(events[step]) : "—"}</time><button ${until ? "" : "disabled"} data-cmd="latest">${until ? "最新" : "当前"}</button></div>`;
}
function applyTime(step) {
  until = step === events.length - 1 ? "" : events[step];
  idx = "";
  category = categoryQuery = "";
  render();
  $(".track input")?.focus();
}
function popup(title, body) {
  modal.innerHTML = `<div class="split"><h2>${esc(title)}</h2>${btn("X", "关闭", "close")}</div>${body}<p class="err" role="alert"></p>`;
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
}
function task(formID, run) {
  const form = $(formID);
  form.onsubmit = async (e) => {
    e.preventDefault();
    const b = form.querySelector("[type=submit]");
    b.disabled = true;
    try {
      await run(Object.fromEntries(new FormData(form)), form);
    } catch (e) {
      if (modal.open) $("#modal .err").textContent = e.message;
      else notice(e.message);
    } finally {
      b.disabled = false;
    }
  };
}
function choices(name, map, value) {
  return `<div class="options">${Object.entries(map)
    .map(
      ([key, v]) =>
        `<label><input required type="radio" name="${name}" value="${key}" ${key === value ? "checked" : ""}><span>${esc(v)}</span></label>`,
    )
    .join("")}</div>`;
}
const stages = {
  unknown: "阶段未知",
  proposed: "已提议",
  decided: "已决定",
  implemented: "已开发",
  tested: "已测试",
  released: "已上线",
  accepted: "已验收",
};
function recordLabel(record) {
  const stage =
    record.evidence?.trim() || record.stage === "proposed"
      ? stages[record.stage]
      : stages.unknown;
  return (
    stage + " · " + (record.certainty === "confirmed" ? "本人确认" : "自述")
  );
}

function privateRecord(note) {
  return (
    note?.owner === store.user &&
    note.scope === "private" &&
    typeof note.id === "string" &&
    note.id.length > 0 &&
    Number.isInteger(note.revision) &&
    note.revision > 0 &&
    typeof note.record?.topic === "string" &&
    note.record.topic.length > 0 &&
    typeof note.record.branch === "string"
  );
}
function sameRecordGroup(note, anchor) {
  return (
    privateRecord(note) &&
    note.record.topic === anchor.record.topic &&
    note.record.branch === anchor.record.branch
  );
}

// Only render fields intended for comparison, never raw revisions or links.
function decisionBasis(n, previous) {
  const change = n.decision_change;
  if (!change || !previous ||
      previous.revision !== n.revision - 1 ||
      change.previous_revision !== previous.revision ||
      ![n, previous].every(v => v.status === "active" && v.record.stage === "decided")) return "";
  const {field, reason} = change;
  const source = field === "body" ? n.body : field === "evidence" ? n.record.evidence : null;
  if (typeof reason !== "string" || !reason.trim() ||
      typeof source !== "string" || !source.includes(reason)) return "";
  return `<dt>决策替代</dt><dd class="decision-basis"><strong>本版替代 v${previous.revision}</strong>
    <div>${field === "body" ? "正文" : "证据"}原句 · ${esc(reason)}</div></dd>`;
}

function evidenceCard(n, label, basis = "", status = statuses[n.status]) {
  return `<article class="milestone evidence-card">
    <strong>${esc(label)} · v${n.revision} · ${esc(status)}</strong>
    <h3>${esc(n.title)}</h3><p class="bodycopy">${esc(n.body)}</p>
    <dl>
      <dt>主题</dt><dd>${esc(n.record.topic)}</dd>
      <dt>分支</dt><dd>${esc(n.record.branch || "未指定（空分支）")}</dd>
      <dt>阶段</dt><dd>${esc(recordLabel(n.record))}</dd>
      <dt>证据</dt><dd>${esc(n.record.evidence || "未提供")}</dd>
      ${basis}
      <dt>来源</dt><dd>${esc(n.client)}</dd>
      <dt>记录时间</dt><dd>${dossierTime(n.updated)}</dd>
    </dl></article>`;
}

function recordHistory(id) {
  showEvidence(noteFor(id));
}

async function showEvidence(note, back) {
  if (!privateRecord(note)) return;
  popup("证据版本", '<div id="recordHistory" role="status">读取中…</div>');
  const root = $("#recordHistory");
  const visible = () => root.isConnected && modal.open;
  try {
    const data = await api(
      "studio/record-history/" + encodeURIComponent(note.id),
      undefined,
      "GET",
      visible,
    );
    if (!visible()) return;
    if (data.version !== 1 || !Array.isArray(data.items)) throw new Error();
    // Preserve gaps so a filtered revision cannot bridge two decisions.
    const versions = data.items.map(n =>
      sameRecordGroup(n, note) && n.id === note.id && Object.hasOwn(statuses, n.status)
        ? n : null,
    );
    // A visible row alone cannot establish the current revision. Check the
    // original response head against the opened note and any newer local state.
    const known = noteFor(note.id);
    const latest = versions.reduce((max, v) => Math.max(max, v?.revision || 0), note.revision);
    const verified = versions[0]?.revision === note.revision &&
      versions[0].status === note.status && latest === note.revision &&
      (!known || known.revision < note.revision ||
        (known.revision === note.revision && known.status === note.status && sameRecordGroup(known, note))) &&
      versions.slice(1).every(v => !v || v.revision < note.revision);
    const bases = versions.map((n, i) => n && decisionBasis(n, versions[i + 1]));
    const cards = versions.map((n, i) => {
      if (!n) return "";
      const state = statuses[n.status];
      let status = verified && i === 0 ? "当前版本 · " + state :
        n.revision < latest ? "历史版本 · 当时" + state : "当时" + state + " · 最新版本未核验";
      if (bases[i - 1]) status += " · 已被 v" + versions[i - 1].revision + " 替代";
      return evidenceCard(n, "修订", bases[i], status);
    });
    root.innerHTML =
      '<p class="description">只读 · 仅显示本人在同一主题、同一分支下的私人档案版本。</p>' +
      (cards.join("") ||
        "暂无可查看的证据版本。");
  } catch (e) {
    if (!visible()) return;
    root.textContent = "无法读取证据版本。请检查记录权限或服务版本。";
  }
  if (back) {
    const button = document.createElement("button");
    button.textContent = "返回项目档案";
    button.onclick = back;
    root.prepend(button);
  }
}

const matchLabels = {
  duplicate: "内容重复",
  title_conflict: "标题冲突",
  property_conflict: "属性冲突",
};
const reviewLabels = {
  keep: "归档草稿",
  accept: "采纳草稿",
  replace: "采纳并替换",
};
function validReview(item) {
  const n = item?.candidate;
  return (
    privateRecord(n) &&
    n.status === "draft" &&
    ["clear", "duplicate", "conflict"].includes(item.rule) &&
    Array.isArray(item.matches) &&
    item.matches.every(
      (m) =>
        sameRecordGroup(m?.note, n) &&
        m.note.status === "active" &&
        m.note.id !== n.id &&
        Object.hasOwn(matchLabels, m.rule) &&
        typeof m.reason === "string",
    )
  );
}
function validReceipt(entry) {
  return (
    privateRecord(entry?.candidate) &&
    Object.hasOwn(reviewLabels, entry.action) &&
    typeof entry.receipt === "string" &&
    entry.receipt.length > 0 &&
    (entry.target === null
      ? entry.action !== "replace"
      : sameRecordGroup(entry.target, entry.candidate) &&
        entry.target.id !== entry.candidate.id)
  );
}

// The review queue is scoped to this mounted page. Never persist private text,
// filters, temporary deferrals or undo state in history or browser storage.
function reviewInbox() {
  workspace.mount("reviews", store.decisions?.delegated ? "审核记录" : "待审核", `
    <div id="reviewInbox">
      <div class="ri-top">
        <span id="riCount"></span>
        <button class="action" data-cmd="reviews">项目复核与撤销</button>
        <button class="action" data-cmd="route conflicts">冲突核对</button>
        <button id="riReload" class="action">刷新</button>
      </div>
      <div class="ri-status" role="status"></div>
      <div class="ri-auto"></div>
      <div class="ri-grid">
        <div class="ri-sidebar">
          <input aria-label="筛选待审草稿" type="search" placeholder="搜索标题、内容或来源" autocomplete="off">
          <div class="ri-list" aria-label="草稿列表"></div>
        </div>
        <div class="ri-detail" aria-label="草稿详情"></div>
      </div>
    </div>`);
  const box = $("#reviewInbox"), list = box.querySelector(".ri-list"),
    detail = box.querySelector(".ri-detail"), input = box.querySelector("input"),
    status = box.querySelector(".ri-status"), reload = $("#riReload"),
    deferred = new Set(), session = token;
  const live = () => box.isConnected && token === session;
  let selected, lastAction, busy = false, blocked = false;
  const normalized = s => String(s || "").normalize("NFKC").replace(/\s+/g, " ").trim().toLowerCase();

  function reviewSteps(record) {
    if (!Array.isArray(record?.steps)) return "";
    return record.steps.map(({tool,focus,count})=>{
      if (tool==="verified") return "已核对实际记录";
      if (tool==="decide") return "Astra 判断";
      if (!["search_history","inspect_turn"].includes(tool)) return "";
      const label = tool==="search_history" ? "查历史记忆" : "核对原话";
      const clause = /^C[1-9]\d?$/.test(focus) ? "第"+focus.slice(1)+"项 · " : "";
      return clause+label+"（匹配 "+count+" 条）";
    }).filter(Boolean).join(" → ");
  }

  function renderQueue() {
    if (!live() || busy) return;
    const items = store.notes.filter(n => n.owner === store.user && n.scope === "private" && n.status === "draft");
    const records = new Map();
    for (const r of [...(store.draft_reviews || []), ...(store.decisions?.items || [])]) {
      if (noteFor(r.id)?.revision===r.revision) records.set(r.id, {...records.get(r.id), ...r});
    }
    const labels = {pending:"待审",approved:"已生效",archived:"已归档",merged:"已合并",duplicate:"重复归档",manual:"模型建议复核",protected:"敏感决定",boundary:"外发受限",insufficient:"依据不足",
      conflict:"可能冲突",budget:"预算不足",failed:"审核中断",stale:"条件变更",running:"审核中",queued:"排队中"};
    const resolved = [...records.values()].filter(r=>{
      const n=noteFor(r.id);
      return n && n.revision===r.revision && n.scope==="private" && n.owner===store.user &&
        ((r.state==="approved" && n.status==="active") || (["duplicate","archived","merged","failed","pending"].includes(r.state) && n.status==="archived"));
    });
    const recent=box.querySelector(".ri-auto");
    recent.innerHTML=resolved.length ? `<div class="ri-summary"><b>审核记录 · ${resolved.length}</b>
      <select aria-label="草稿审核记录">${resolved.map((r,i)=>`<option value="${i}">${esc(r.outcome==="partial" ? "部分生效 · 待补证" : r.outcome==="retry" && r.state==="pending" ? "待补证" : labels[r.state] || "待审")}${r.model?" · "+esc(r.model):""}${r.reason?" · "+esc(r.reason):""} · ${esc(noteFor(r.id).title)}</option>`).join("")}</select>
      <button class="action" data-view>查看依据</button><button class="action" data-undo>撤销处理</button></div>
      <small data-review-steps aria-live="polite"></small>` : "";
    if (resolved.length) {
      const decision=()=>resolved[Number(recent.querySelector("select").value)];
      const chosen=()=>noteFor(decision().id);
      const canChange=()=>!["merged","pending","failed"].includes(decision().state);
      recent.querySelector("[data-view]").onclick=()=>historyFor(chosen().id);
      const undo = recent.querySelector("[data-undo]");
      function updateAction() {
        const trace = recent.querySelector("[data-review-steps]");
        trace.textContent = reviewSteps(decision());
        trace.hidden = !trace.textContent;
        undo.hidden = !canChange() && !(decision().state==="merged" && decision().related_id && noteFor(decision().related_id));
        undo.textContent = decision().state==="merged" ? "查看合并结果" : !store.decisions?.delegated ? "撤销处理" :
          chosen().record ? "查看档案" : chosen().status==="active" ? "撤销生效" : "恢复生效";
      }
      updateAction();
      recent.querySelector("select").onchange=updateAction;
      undo.onclick=()=>{
        if (!canChange()) {
          const r=decision();
          if (r.state==="merged" && r.related_id && noteFor(r.related_id)) historyFor(r.related_id);
          return;
        }
        const note=chosen();
        if (store.decisions?.delegated && note.record) return historyFor(note.id);
        change(note,store.decisions?.delegated ? note.status==="active"?"archived":"active" : "draft",note.id);
      };
    }
    const term = normalized(input.value);
    const queue = items.filter(n => !term || [n.title, n.body, n.client, n.record?.topic].some(v => normalized(v).includes(term)))
      .sort((a,b) => Number(deferred.has(a.id)) - Number(deferred.has(b.id)));
    $("#riCount").textContent = (term ? queue.length + " / " : "") + items.length + " 条私人草稿";
    const n = queue.find(x => x.id === selected) || queue[0];
    selected = n?.id;
    const y = list.scrollTop, x = list.scrollLeft;
    list.replaceChildren(...queue.map(row => {
      const b = document.createElement("button");
      b.innerHTML = `<b>${esc(row.title)}</b><small>${deferred.has(row.id) ? "稍后 · " : ""}${labels[records.get(row.id)?.state] || (row.record ? "项目" : esc(kinds[row.kind]))} · ${esc(row.client)}</small>`;
      if (row === n) b.setAttribute("aria-current", "true");
      b.onclick = () => {
        selected = row.id;
        renderQueue();
        list.querySelector("[aria-current]")?.focus({preventScroll:true});
      };
      return b;
    }));
    list.scrollTop = y;
    list.scrollLeft = x;
    if (document.activeElement !== input && !modal.open)
      list.querySelector("[aria-current]")?.scrollIntoView({block:"nearest", inline:"nearest"});
    detail.scrollTop = 0;
    if (!n) {
      detail.innerHTML = `<div class="ri-empty">${term ? "没有匹配的草稿" : store.decisions?.delegated ? "Astra 已接管私人记忆审核，当前没有待处理草稿。" : "当前没有待审核的私人草稿"}</div>`;
      return;
    }
    const title = normalized(n.title), body = normalized(n.body);
    const matches = store.notes.filter(m => m.status === "active" &&
      (normalized(m.title) === title || normalized(m.body) === body || n.related?.includes(m.id)));
    const same = matches.some(m => normalized(m.body) === body);
    const conflict = matches.some(m => normalized(m.title) === title);
    const project = !!n.record;
    const check=records.get(n.id);
    const steps=reviewSteps(check);
    const reason=check?.reason || ({protected:"涉及权限或重要决定",boundary:"未通过外发范围检查，仅限本人复核",insufficient:"来源对内容的支持不足",
      conflict:"与已有记忆可能重复或冲突",manual:"强模型建议人工复核",failed:"审核未完成，未自动重试",
      stale:"授权、来源或版本已变化",running:"正在审核",queued:"等待审核",budget:"超出审核预算"})[check?.state];
    detail.innerHTML = `
      <div class="ri-label">${project ? "项目草稿" : esc(kinds[n.kind])} · 仅自己可见 · 尚未生效</div>
      <h3>${esc(n.title)}</h3>
      ${reason ? `<div class="ri-why"><strong>${check.model ? esc(check.model) : "本地检查"} · ${esc(labels[check.state] || "待复核")}</strong>${Number.isInteger(check.count)?" · "+esc(check.count)+" 条来源":""}${check.contextual?" · 已核对原始上下文":""}<p>${esc(reason)}</p></div>` : ""}
      ${steps ? `<p class="ri-muted">${esc(steps)}</p>` : ""}
      <small>${esc(n.client)} · ${esc(n.owner)} · ${dossierTime(n.updated)} · v${esc(n.revision)}</small>
      <p class="bodycopy">${esc(n.body)}</p>
      ${privateRecord(n) ? `<p>主题 · ${esc(n.record.topic)}　分支 · ${esc(n.record.branch || "未指定")}</p><p>证据 · ${esc(n.record.evidence || "未提供")}</p>` : ""}
      <h4>已有记忆</h4>
      ${matches.map(m => `<details class="ri-match" open>
        <summary>${normalized(m.body) === body ? "正文相同" : normalized(m.title) === title ? "标题相同" : "已关联"} · ${esc(m.title)}</summary>
        <small>${esc(m.owner)} · ${esc(m.client)} · ${dossierTime(m.updated)}</small>
        <p class="bodycopy">${esc(m.body)}</p>
      </details>`).join("") || '<p class="ri-muted">当前没有同标题、同正文或已关联的生效记忆。</p>'}
      <p class="ri-muted">${project ? "进入项目复核后，会按主题与分支重新核对冲突。" :
        same || conflict ? "请先对照已有记忆，编辑或归档此草稿。" : "确认后仅在个人空间生效。"} 稍后处理会将草稿移到本页末尾。</p>
      <div class="ri-actions">
        ${project ? '<button id="riProject" class="primary">进入项目复核</button>' :
          `${same || conflict ? "" : '<button id="riAccept" class="primary">确认生效</button>'}
           <button id="riEdit" class="action">编辑</button>
           <button id="riArchive" class="action">归档草稿</button>`}
        <button id="riLater" class="action">${deferred.has(n.id) ? "移回待处理" : "稍后处理"}</button>
      </div>`;
    const next = () => queue[(queue.indexOf(n)+1) % queue.length]?.id;
    $("#riLater").onclick = () => {
      if (!deferred.delete(n.id)) {
        deferred.add(n.id);
        selected = next();
      }
      renderQueue();
    };
    if (project) {
      $("#riProject").onclick = () => reviews(n.id);
    } else {
      $("#riEdit").onclick = () => edit(n.id);
      $("#riArchive").onclick = () => change(n, "archived", next());
      if ($("#riAccept")) $("#riAccept").onclick = () => change(n, "active", next());
    }
    if (blocked) for (const b of detail.querySelectorAll("button")) b.disabled = true;
  }

  function message(text) {
    status.textContent = text;
    if (!lastAction || blocked) return;
    const {id, revision} = lastAction;
    const note = noteFor(id);
    if (note?.revision !== revision || note.owner !== store.user ||
        note.scope !== "private" || note.record || note.status !== lastAction.status) return;
    const undo = document.createElement("button");
    undo.className = "action";
    undo.textContent = "撤销上一步";
    undo.onclick = () => change(note, "draft", id);
    status.append(undo);
  }
  async function change(note, target, next) {
    if (!live() || busy || blocked || noteFor(note.id) !== note) return;
    const {id, revision, title, body, kind} = note;
    const action = {active:"确认仅对本人生效", archived:"归档草稿", draft:"恢复为私人草稿并停止召回"}[target];
    if (!confirm(action + "「" + title + "」？")) return;
    busy = true;
    reload.disabled = true;
    box.querySelector(".ri-grid").inert = true;
    status.textContent = "正在提交…";
    try {
      const result = await api("memories", {
        id, revision, title, body, kind, status:target, scope:"private",
        related:note.related || [], ...(target === "draft" ? { restore:revision-1 } : {}),
      }, "POST", live);
      if (!live()) return;
      if (result.id !== id || result.status !== target || result.revision !== revision + 1 ||
          result.scope !== "private" || result.owner !== store.user) throw new Error();
      selected = next;
      lastAction = target === "draft" ? null : {id, revision:result.revision, status:target};
      await refresh(false, false, live);
      if (!live()) return;
      if (noteFor(id)?.revision !== result.revision) throw new Error();
      message({active:"已生效",archived:"已归档",draft:"已恢复为草稿"}[target] + " · " + title);
    } catch {
      if (!live()) return;
      blocked = true;
      message("记录可能已变化，操作结果未确认。请刷新核对，勿重复提交。");
    } finally {
      busy = false;
      reload.disabled = false;
      box.querySelector(".ri-grid").inert = false;
      renderQueue();
    }
  }
  reload.onclick = async () => {
    reload.disabled = true;
    try {
      await refresh(false, false, live);
      blocked = false;
      message("已刷新");
      renderQueue();
    } catch { status.textContent = "刷新失败，请检查连接。"; }
    finally { reload.disabled = false; }
  };
  input.oninput = renderQueue;
  box.recheck = renderQueue;
  renderQueue();
}

async function reviews(id, message = "") {
  popup(
    "项目复核",
    '<div id="reviews"><p role="status">正在核对项目草稿…</p></div>',
  );
  const root = $("#reviews");
  const visible = () => root.isConnected && modal.open;
  let focusId = id;
  const reload = () => reviews(focusId);
  function problem(text) {
    root.innerHTML =
      '<p role="alert"></p><button class="action">重新读取复核列表</button>';
    root.querySelector("p").textContent = text;
    root.querySelector("button").onclick = reload;
    root.querySelector("button").focus();
  }

  let data;
  try {
    data = await api("studio/reviews", undefined, "GET", visible);
    if (!visible()) return;
    if (
      data.version !== 1 ||
      !Array.isArray(data.items) ||
      !Array.isArray(data.recent)
    )
      throw new Error();
  } catch (e) {
    if (visible())
      problem(message + "无法读取项目复核，请检查权限或更新服务。");
    return;
  }

  // Drop the entire comparison when any match is invalid. Filtering individual
  // matches could turn an ambiguous case into an actionable single match.
  const items = data.items.filter(validReview);
  const recent = data.recent.filter(validReceipt).slice(0, 20);
  const selected = items.findIndex((x) => x.candidate.id === id);
  if (
    items.length !== data.items.length ||
    recent.length !== data.recent.length
  )
    message += "部分记录无法核对，已隐藏。";
  root.innerHTML = `
    <div class="review-tools">
      <button data-cmd="dossierDialog">返回项目档案</button>
      <button id="reloadReviews">刷新复核</button>
      <button id="recentLink">可撤销（${recent.length}）</button>
    </div>
    <p role="status">${esc(message)}</p>
    <div class="libline"><label for="reviewChoice">私人草稿</label>
      <select id="reviewChoice"></select></div>
    <div id="comparison"></div>
    <section aria-labelledby="recentTitle"><h3 tabindex="-1" id="recentTitle">近期复核</h3>
      <p class="description">仅列出相关版本仍未改变的最近 20 项。</p>
      ${
        recent
          .map(
            (entry, i) => `<details class="review-recent">
        <summary>${esc(reviewLabels[entry.action])} · ${esc(entry.candidate.title)} · ${esc(entry.candidate.record.branch || "空分支")}</summary>
        <div class="review-pair">${entry.target ? evidenceCard(entry.target, "原记录") : ""}${evidenceCard(entry.candidate, "候选记录")}</div>
        <button class="action" data-undo="${i}">撤销复核</button>
      </details>`,
          )
          .join("") || "暂无可撤销的复核。"
      }
    </section>`;
  $("#reloadReviews").onclick = reload;
  $("#recentLink").onclick = () => $("#recentTitle").focus();
  const choice = $("#reviewChoice"),
    panel = $("#comparison");
  if (!items.length || (id && selected < 0))
    choice.add(
      new Option(id ? "此草稿已变化或不可复核" : "暂无待复核草稿", ""),
    );
  items.forEach(({ candidate: n }, i) =>
    choice.add(
      new Option(
        n.title +
          " · " +
          n.record.topic +
          " / " +
          (n.record.branch || "空分支"),
        String(i),
      ),
    ),
  );
  if (selected >= 0) choice.value = String(selected);
  choice.onchange = () => {
    panel.replaceChildren();
    if (!choice.value) return;
    const { candidate: n, matches, rule } = items[Number(choice.value)];
    focusId = n.id;
    const target = matches[0]?.note;
    const accept = !matches.length && rule === "clear";
    const replace =
      matches.length === 1 &&
      rule === "conflict" &&
      matches[0].rule !== "duplicate";
    const hint = accept
      ? "没有匹配，可将草稿设为私人已生效记录。"
      : replace
        ? "仅一条冲突。替换后原记录将归档，草稿将私有生效。"
        : matches.length > 1
          ? "匹配到多条记录，不能直接替换。请逐条核对或编辑草稿。"
          : "重复或无法唯一确认的记录不能替换，请编辑或归档草稿。";
    panel.innerHTML = `
      <p class="dossier-summary">${hint}</p>
      <div class="review-pair">
        ${matches.length ? `<div>${matches.map((m) => `<p class="review-reason">${matchLabels[m.rule]} · ${esc(m.reason)}</p>${evidenceCard(m.note, "原文")}`).join("")}</div>` : ""}
        <div>${matches.length ? '<p class="review-reason">待复核草稿</p>' : ""}${evidenceCard(n, "新文")}</div>
      </div>
      <div class="review-tools">
        <button id="editReview">编辑草稿</button>
        <button data-review="keep">${matches.length ? "保留原记录，归档草稿" : "归档草稿"}</button>
        ${accept ? '<button data-review="accept" class="primary">采纳草稿</button>' : ""}
        ${replace ? '<button data-review="replace" class="action">采纳并替换</button>' : ""}
      </div>`;
    $("#editReview").onclick = () => edit(n.id, undefined, n);
    for (const button of panel.querySelectorAll("[data-review]")) {
      button.onclick = () => {
        const action = button.dataset.review;
        const payload = { id: n.id, revision: n.revision, action };
        let effect =
          action === "keep"
            ? "草稿将归档，已有记录保持不变。"
            : "草稿将仅对本人私有生效。";
        if (action === "replace") {
          payload.target_id = target.id;
          payload.target_revision = target.revision;
          effect +=
            "同时归档原记录「" + target.title + "」v" + target.revision + "。";
        }
        if (
          confirm(
            reviewLabels[action] +
              "「" +
              n.title +
              "」v" +
              n.revision +
              "？\n" +
              effect,
          )
        )
          submit("resolve", payload);
      };
    }
  };
  choice.onchange();
  choice.focus({ preventScroll: true });
  for (const button of root.querySelectorAll("[data-undo]")) {
    const entry = recent[Number(button.dataset.undo)];
    button.onclick = () => {
      const effect =
        entry.action === "replace"
          ? "候选将回到草稿，原记录将恢复生效。"
          : "候选将回到草稿。";
      if (confirm("撤销「" + entry.candidate.title + "」的复核？\n" + effect))
        submit("undo", { receipt: entry.receipt });
    };
  }

  let busy = false;
  async function submit(operation, payload) {
    if (busy || !visible()) return;
    busy = true;
    root.innerHTML = '<p role="status">正在提交，请稍候…</p>';
    modal.scrollTop = 0;
    const close = modal.querySelector('[data-cmd="close"]');
    close.disabled = true;
    const lock = (event) => event.preventDefault();
    modal.addEventListener("cancel", lock);
    let result;
    try {
      result = await api(
        "studio/reviews/" + operation,
        payload,
        "POST",
        visible,
      );
      if (!visible()) return;
      if (
        result.version !== 1 ||
        (operation === "undo"
          ? result.undone !== true
          : typeof result.receipt !== "string" || !result.receipt)
      )
        throw new Error();
    } catch (e) {
      if (visible())
        problem(
          e.status === 409
            ? "记录或匹配已变化，本次操作未执行。请重新核对。"
            : "未能确认操作结果，请重新读取后核对，勿重复提交。",
        );
      return;
    } finally {
      close.disabled = false;
      modal.removeEventListener("cancel", lock);
    }
    const done = operation === "undo" ? "已撤销复核。" : "复核已完成。";
    try {
      await refresh();
      if (visible()) reviews(undefined, done);
    } catch {
      if (visible()) problem(done + "记忆列表刷新失败，请刷新 Studio。");
    }
  }
}

function dossierTime(value) {
  return new Date(value).toLocaleString("zh-CN", {
    hourCycle: "h23",
    timeZoneName: "short",
  });
}

function milestoneList(rows, branch, asOf) {
  const release = rows.find(
    ({ record }) => record.stage === "released" && record.evidence?.trim(),
  );
  return `
    <p class="dossier-summary">
      ${asOf ? "只读回看 · " + dossierTime(asOf) : "当前记录"}<br>
      ${esc(branch || "未指定分支")} · ${rows.length} 条记录 · ${
        release
          ? "最近上线记录 · " + esc(recordLabel(release.record))
          : "上线状态未知 · 未提供上线证据"
      }
    </p>
    ${rows.length ? "" : "<p>该时点没有可回看的记录。</p>"}
        ${rows
          .map(
            (n) => `<article class="milestone">
          <div class="split"><strong>${esc(recordLabel(n.record))}</strong><time>${dossierTime(n.updated)}</time></div>
          <h3>${esc(n.title)}</h3>
          <p class="bodycopy">${esc(n.body)}</p>
          <dl>
            <dt>证据</dt><dd>${esc(n.record.evidence || "未提供")}</dd>
            <dt>分支</dt><dd>${esc(n.record.branch || "未指定")}</dd>
            <dt>来源</dt><dd>${esc(n.client)} · v${esc(n.revision)}</dd>
          </dl>
          ${asOf ? "" : action("打开记忆", "openRecord " + n.id, "ChevronRight", "action")}
        </article>`,
          )
          .join("")}`;
}

function visiblePrivateVersion(id, revision) {
  if (typeof id !== "string" || !/^[a-f0-9]{32}$/.test(id) ||
      !Number.isSafeInteger(revision) || revision < 1) return null;
  const n = noteFor(id);
  return n && n.revision === revision && n.owner === store.user &&
    n.status === "active" && n.scope === "private" ? n : null;
}

function sourceClues(items, labels, lookup = visiblePrivateVersion) {
  if (!Array.isArray(items)) return [];
  return items.map(item => {
    if (!item || typeof item.kind !== "string" || !Object.hasOwn(labels, item.kind) ||
        typeof item.text !== "string" || !item.text.trim()) return "";
    const n = lookup(item.id, item.revision);
    if (!n) return "";
    return `<div class="source-clue"><span><b>${labels[item.kind]}</b> · ${esc(item.text)}</span>
      ${action(n.title + " · v" + n.revision, "historyFor " + n.id, "History", "action")}</div>`;
  }).filter(Boolean);
}

function projectNote(id, revision, topic, branch) {
  const n = visiblePrivateVersion(id, revision);
  if (!n) return null;
  const key = s => String(s || "").trim().normalize("NFKC").toLowerCase();
  return !n.record || (n.record.branch === branch && key(n.record.topic) === key(topic)) ? n : null;
}

function impactSummary(entity, branch, rows) {
  const groups = {deployed_on:[], planned_on:[]}, paths = [];
  const status = {explicit:"原文明示", confirmed:"已确认", inferred:"推断待核对"};
  function resolve(r) {
    if (!r?.topic || r.branch !== branch || !Object.hasOwn(groups,r.kind) ||
        !Object.hasOwn(status,r.status) || !r.evidence) return null;
    const source = projectNote(r.source,r.source_revision,r.topic,branch);
    const target = projectNote(r.target,r.target_revision,r.topic,branch);
    const note = projectNote(r.note,r.revision,r.topic,branch);
    if (!source || !target || !note) return null;
    return {source,target,note};
  }
  function evidence(r,{source,target,note}) {
    return `<div class="pd-evidence"><b>${esc(r.topic)}</b> · ${status[r.status]}
      <small>${esc(source.title)} · v${source.revision} → ${esc(target.title)} · v${target.revision}</small>
      <p class="bodycopy">${esc(r.evidence)}</p>
      ${action(note.title+" · v"+note.revision,"historyFor "+note.id,"History","action")}</div>`;
  }
  for (const r of rows) {
    if (!r || (r.source !== entity && r.target !== entity)) continue;
    if (r.kind !== "indirect") {
      const edge = resolve(r);
      if (edge) groups[r.kind].push(evidence(r,edge));
      continue;
    }
    // Never synthesize a path from adjacent names or fall back to one leg.
    if (r.status !== "inferred" || r.target !== entity || r.branch !== branch || !Array.isArray(r.path) || r.path.length !== 2) continue;
    const [a,b] = r.path;
    if (!r.path.every(x => x?.kind === "deployed_on" && ["explicit","confirmed"].includes(x.status)) ||
        a.topic !== r.topic || a.source !== r.source || a.source_revision !== r.source_revision ||
        b.target !== r.target || b.target_revision !== r.target_revision ||
        a.target !== b.source || a.target_revision !== b.source_revision ||
        new Set([a.source,a.target,b.target]).size !== 3) continue;
    const first = resolve(a), second = resolve(b);
    if (!first || !second || [first.source,first.target,second.target].some(n => n.kind !== "entity")) continue;
    paths.push(`<details><summary>${[first.source,first.target,second.target].map(n => esc(n.title)).join(" → ")}</summary>
      <div class="pd-steps">${evidence(a,first)}${evidence(b,second)}</div></details>`);
  }
  return [["deployed_on","部署依据"],["planned_on","部署计划"]].map(([kind,label]) =>
    `<section><strong>${label}</strong>${groups[kind].join("") || "<small>暂无可核对依据</small>"}</section>`).join("") +
    (paths.length ? `<section class="pd-indirect"><strong>间接影响线索</strong>
      <small>由两段部署依据推断，不代表直接部署或已上线。</small>${paths.join("")}</section>` : "");
}


// Never reuse another branch's result. Replacing the output also invalidates
// outstanding entity requests, even when the same topic is selected again.
function bindProjectReader(host, group, fixedBranch) {
  const {project,user} = store, auth = token;
  const current = node => node.isConnected && !node.closest("[hidden]") &&
    token === auth && store?.project === project && store?.user === user;
  const editable = fixedBranch === undefined;
  const names = new Set(group.links.filter(l => l.state !== "reject").map(l => l.branch));
  for (const n of store.notes) if (n.record?.topic === group.topic &&
      projectNote(n.id,n.revision,group.topic,n.record.branch)) names.add(n.record.branch);
  host.innerHTML = editable ? `<form class="pd-query">
    <label>交接分支<input maxlength="120" list="pd-branches" autocomplete="off" placeholder="留空只查未指定分支"></label>
    <datalist id="pd-branches">${[...names].filter(Boolean).map(v=>`<option value="${esc(v)}"></option>`).join("")}</datalist>
    <button type="submit">查看交接</button></form>` : '<button type="button" data-handover>查看本分支交接</button>';
  const input = host.querySelector("input");
  const output = document.createElement("div");
  host.append(output);
  if (editable) {
    output.innerHTML = projectHandover(group,"");
    input.oninput = () => {
      input.setCustomValidity("");
      output.textContent = "分支已变化，请重新查看交接。";
    };
    host.querySelector("form").onsubmit = e => {
      e.preventDefault();
      if (input.value !== input.value.trim() || /[\x00-\x1f\x7f]/.test(input.value)) {
        input.setCustomValidity("分支名不能包含首尾空白或控制字符。");
        input.reportValidity();
        return;
      }
      query(input.value);
    };
  } else host.querySelector("[data-handover]").onclick = () => query(fixedBranch);
  async function query(branch) {
    const message = document.createElement("p");
    message.setAttribute("role","status");
    message.textContent = "正在核对当前分支…";
    output.replaceChildren(message);
    const live = () => current(message);
    try {
      const data = await api("studio/discovery",{op:"handover",topic:group.topic,branch},"POST",live);
      if (!live()) return;
      const html = projectHandover({...group,handover:data?.handover}, branch);
      if (!html) throw Error();
      output.innerHTML = html;
    } catch {
      if (live()) message.textContent = "暂时无法核对该分支，请检查访问权限或服务版本。";
    }
  }
  host.addEventListener("toggle", async e => {
    const box = e.target;
    if (!box.matches("details[data-impact]")) return;
    const result = box.querySelector(".pd-impact");
    result.replaceChildren();
    if (!box.open) return;
    const {impact:id,revision} = box.dataset, branch = input?.value ?? fixedBranch;
    const message = document.createElement("p");
    result.append(message);
    const live = () => current(message) && box.open;
    const entity = () => projectNote(id,Number(revision),group.topic,branch)?.kind === "entity";
    message.textContent = "正在核对实体影响…";
    try {
      if (!live() || !entity()) throw Error();
      const data = await api("studio/discovery",{op:"impact",id,branch},"POST",live);
      if (!live()) return;
      if (!entity() || !Array.isArray(data?.relations)) throw Error();
      result.innerHTML = impactSummary(id,branch,data.relations);
    } catch {
      if (live()) message.textContent = "实体版本或权限无法核对，请刷新后重试。";
    }
  },true);
}


function projectHandover(group,branch) {
  const h = group.handover;
  if (!h || (!Array.isArray(h.progress) && !Array.isArray(h.updates))) return "";
  const rows = key => Array.isArray(h[key]) ? h[key] : [];
  const excluded = new Set(group.links.filter(l => l.state === "reject").map(l => l.id));
  const at = (id, revision) => !excluded.has(id) && projectNote(id,revision,group.topic,branch);
  const history = n => action(n.title + " · v" + n.revision, "historyFor " + n.id, "History", "action");
  const when = t => Number.isSafeInteger(t) ? " · " + dossierTime(t * 1000) : "";
  const source = {learning:"自动学习", writer:"客户端写入", studio:"Studio", system:"系统", historical:"存量记录"};
  function entry(item) {
    if (!item || item.branch !== branch || !at(item.id, item.revision) || !item.text || !Array.isArray(item.sources)) return "";
    const refs = item.sources.map(r => (r.branch == null || r.branch === branch) && at(r.id, r.revision));
    if (!refs.length || refs.some(n => !n)) return "";
    const evidence = item.sources.map((r,i) => `<div class="pd-ref">${history(refs[i])}
      <small>${Object.hasOwn(source,r.source) ? source[r.source] : "来源未知"}${when(r.occurred)}${r.client ? " · 原记录 " + esc(r.client) : ""}</small>
      ${Array.isArray(r.supports) && r.supports.length ? `<details><summary>重复来源回执 · 不增加确认度</summary>
        ${r.supports.map(x => `<small>${esc(x.channel)}${when(x.occurred)}</small>`).join("")}</details>` : ""}</div>`).join("");
    return `<details><summary>${esc(item.text)}</summary>
      <small>${item.certainty === "confirmed" ? "本人确认" : "自述待核对"}${when(item.occurred)} · ${refs.length} 处依据</small>
      ${evidence}</details>`;
  }
  const section = (id, title, empty) => {
    const entries = rows(id).map(entry).filter(Boolean);
    if (!entries.length && !empty) return "";
    return `<div class="pd-point" data-part="${id}"><strong>${title}</strong><div>${entries[0] || `<small>${empty}</small>`}
      ${entries.length > 1 ? `<details><summary>另有 ${entries.length-1} 条</summary>${entries.slice(1).join("")}</details>` : ""}</div></div>`;
  };
  function siteClues() {
    const labels = {pilot:"试运行安排", planned_on:"计划部署", deployed_on:"已部署记录", supersedes:"替代线索"};
    const sites = rows("sites").map(site => {
      if (!/^[a-f0-9]{64}$/.test(site?.id) || !site.name || !["device","service"].includes(site.kind) ||
          !Array.isArray(site.links)) return "";
      const columns = Object.entries(labels).map(([kind,label]) => {
        const entries = site.links.map(link => {
          if (link?.kind !== kind || link.branch !== branch || !link.subject || !link.evidence) return "";
          const n = at(link.note,link.revision);
          if (!n) return "";
          return `<div class="pd-site-note">
            <small>${esc(link.subject)}${when(link.occurred) || " · 时间未知"}</small>
            <div>${esc(link.evidence)}</div>${history(n)}</div>`;
        }).filter(Boolean);
        if (!entries.length) return "";
        return `<div data-site-kind="${kind}"><b>${label}</b>${entries[0]}
          ${entries.length > 1 ? `<details><summary>另有 ${entries.length-1} 条依据</summary>${entries.slice(1).join("")}</details>` : ""}</div>`;
      }).join("");
      return columns ? `<div class="pd-site"><div><strong>${esc(site.name)}</strong>
        <small>${site.kind === "device" ? "设备" : "服务"}</small></div><div class="pd-site-grid">${columns}</div></div>` : "";
    }).filter(Boolean);
    return sites.length ? `<section class="pd-sites" aria-label="运行位置线索">
      <div class="pd-head"><h4>运行位置线索</h4><small>来自原文，不作为上线证明。</small></div>
      ${sites[0]}${sites.length > 1 ? `<details><summary>其余 ${sites.length-1} 个目标</summary>${sites.slice(1).join("")}</details>` : ""}
    </section>` : "";
  }
  const types = {owns:"拥有", deployed_on:"部署于", planned_on:"计划部署于", supersedes:"取代", related:"相关"};
  const states = {explicit:"原文明示", confirmed:"已确认", inferred:"推断待核对"};
  const entities = rows("entities").filter(e => e.kind === "entity" && at(e.id, e.revision));
  const stale = new Set(rows("entities").filter(e => !at(e.id, e.revision)).map(e => e.id));
  const related = rows("relations").map(r => {
    const a = at(r.source,r.source_revision), b = at(r.target,r.target_revision), n = at(r.note,r.revision);
    if (!a || !b || !n || stale.has(r.source) || stale.has(r.target) || r.branch !== branch || !r.evidence ||
        !Object.hasOwn(types,r.kind) || !Object.hasOwn(states,r.status)) return "";
    return `<details><summary>${states[r.status]} · ${esc(a.title)} ${types[r.kind]} ${esc(b.title)}</summary>
      <p class="bodycopy">${esc(r.evidence)}</p><div class="pd-ref">${history(n)}<small>关系依据${when(r.occurred)}</small></div></details>`;
  }).filter(Boolean);
  const conflicts = rows("conflicts").map(c => {
    const a = at(c.left,c.left_revision), b = at(c.right,c.right_revision);
    return a && b ? `<details><summary>${esc(a.title)} 与 ${esc(b.title)}</summary>
      <p>${esc(c.reason || "需要核对双方版本")}</p><div class="pd-ref">${history(a)}${history(b)}</div></details>` : "";
  }).filter(Boolean);
  const updates = sourceClues(h.updates, {revised:"记录修订", closed:"事项关闭", changed:"内容变化"}, at);
  return `<section class="pd-brief pd-handover" aria-label="项目交接">
    <div class="pd-head"><h4>项目交接</h4><small>当前 · ${branch ? "分支 " + esc(branch) : "未指定分支"}</small></div>
    ${section("progress","进度","暂无进度依据")}${section("blockers","阻塞","暂无阻塞记录")}${section("todos","下一步","暂无待办记录")}
    ${conflicts.length ? `<div class="pd-point"><strong>冲突</strong><div><small>${conflicts.length} 处待核对</small>${conflicts.join("")}</div></div>` : ""}
    ${updates.length ? `<div class="pd-point" data-part="updates"><strong>近期变化</strong><div>${updates[0]}
      ${updates.length > 1 ? `<details><summary>另有 ${updates.length-1} 条</summary>${updates.slice(1).join("")}</details>` : ""}</div></div>` : ""}
    ${siteClues()}
    <details class="pd-context"><summary>项目背景与变化 · ${entities.length} 个实体，${related.length} 条关系</summary>
      ${section("goal","目标")}${section("environment","环境")}${section("decisions","决定")}${section("changes","变化")}
      ${entities.length ? `<div class="pd-point"><strong>实体</strong><div>${entities.map(e => `<details data-impact="${e.id}" data-revision="${e.revision}">
        <summary>${esc(e.name)} · 查看影响</summary>${history(at(e.id,e.revision))}<div class="pd-impact" aria-live="polite"></div></details>`).join("")}</div></div>` : ""}
      ${related.length ? `<div class="pd-point"><strong>关系</strong><div>${related.join("")}</div></div>` : ""}
      <small>只列当前可见依据。计划和推断不代表已上线。</small>
    </details></section>`;
}


function linkEvidence(group, link, visibleIds) {
  const dual = link.anchors != null && (!Array.isArray(link.anchors) || link.anchors.length > 0);
  const refs = dual ? link.anchors : link.support ? [link.support] : [];
  const own = projectNote(link.id,link.revision,group.topic,link.branch);
  const unavailable = {own, valid:false, html:"<small>关联依据已变化或不可用，请刷新核对。</small>"};
  if (!Array.isArray(refs) || (dual && refs.length !== 2) ||
      (dual && link.support && (refs[0]?.id !== link.support.id || refs[0]?.revision !== link.support.revision)) ||
      new Set([link.id,...refs.map(r => r?.id)]).size !== refs.length + 1) return unavailable;
  const notes = refs.map(r => {
    if (!r || (visibleIds && !visibleIds.has(r.id))) return null;
    const n = projectNote(r.id,r.revision,group.topic,link.branch);
    const origin = group.links.find(l => l.id === r.id);
    if (!n || (origin && (origin.state === "reject" || origin.revision !== r.revision || origin.branch !== link.branch))) return null;
    return n;
  });
  if (notes.some(n => !n)) return unavailable;
  const html = !visibleIds && notes.length ? `<div class="pd-anchors"><small>关联依据 · ${notes.length} 条</small>
    ${notes.map(n => `<div class="pd-ref">${action(n.title+" · v"+n.revision, "historyFor "+n.id, "History", "action")}
      <small>${esc(n.client)} · ${dossierTime(n.updated)}</small></div>`).join("")}</div>` : "";
  return {own, valid:!!own, html};
}

function projectJourneys(groups, archives, visibleIds, registered, families) {
  const map = new Map(), veto = new Set();
  const key = (name, branch) => JSON.stringify([name.normalize("NFKC").trim().toLowerCase(),branch || ""]);
  const reviews = new Map((store.draft_reviews || []).filter(d => ["approved","confirmed"].includes(d.state)).map(d => [d.id,d]));
  function add(name,branch,n,reason,ref) {
    if (!name || !n || (visibleIds && !visibleIds.has(n.id)) || (!ref && n.kind === "entity") || veto.has(key(name,branch)+n.id)) return;
    const k = key(name,branch);
    if (!map.has(k)) map.set(k,{name,branch,key:k,automatic:false,items:new Map()});
    const items = map.get(k).items;
    if (items.has(n.id)) return;
    const r = reviews.get(n.id);
    const proof = r?.revision===n.revision ? r : null;
    const at = Date.parse(proof?.at || n.updated);
    items.set(n.id,{n, reason, proof, role:ref?.role, changed:ref?.changed, at:Number.isFinite(at) ? at : 0});
  }
  if (registered) {
    // The daily register owns membership. Local clues can veto a source,
    // but a matching topic, cluster or set of anchors is never required.
    const rejected = new Set(), branches = new Map();
    for (const g of groups) for (const l of g.links) {
      if (l.state === "reject") rejected.add(l.id);
      if (noteFor(l.id)?.revision !== l.revision) continue;
      if (l.conflict) rejected.add(l.id);
      if (l.branch === undefined) continue;
      if (branches.has(l.id) && branches.get(l.id) !== l.branch) rejected.add(l.id);
      branches.set(l.id,l.branch);
    }
    for (const p of registered) {
      if (typeof p?.name !== "string" || !p.name.trim() ||
          typeof p.branch !== "string" || !Array.isArray(p.refs)) continue;
      const refs = new Map();
      for (const ref of p.refs) {
        if (!ref || rejected.has(ref.id) || (visibleIds && !visibleIds.has(ref.id)) ||
            (ref.branch !== undefined && ref.branch !== p.branch) ||
            (branches.has(ref.id) && branches.get(ref.id) !== p.branch)) continue;
        const own = projectNote(ref.id,ref.revision,p.name,p.branch);
        if (!own || (own.branch !== undefined && own.branch !== p.branch)) continue;
        if (ref.preview !== undefined) {
          if (typeof ref.preview?.title !== "string" || typeof ref.preview.body !== "string") continue;
          refs.set(ref.id,{own:{...own,title:ref.preview.title,body:ref.preview.body},ref});
        } else refs.set(ref.id,{own,ref});
      }
      if (refs.size < 2) continue;
      for (const {own,ref} of refs.values()) add(p.name,p.branch,own,ref.preview?"Astra 自动归档 · 脱敏摘要":"Astra 自动归档",ref);
      const project = map.get(key(p.name,p.branch));
      project.automatic = true;
      project.identity = p.identity;
      project.registeredRefs = refs;
      if (typeof p.previous_name === "string" && p.previous_name.trim() && p.previous_name !== p.name)
        project.previousName = p.previous_name;
    }
  }
  for (const g of groups) for (const l of g.links) {
    if (registered && (l.state!=="accept" || l.conflict)) continue;
    const {valid,own} = linkEvidence(g,l,visibleIds);
    if (!valid || !["auto","accept"].includes(l.state)) {
      veto.add(key(g.topic,l.branch)+l.id);
      continue;
    }
    add(g.topic,l.branch,own,l.state==="accept" ? "本人确认关联" : l.reason || "自动关联");
  }
  for (const p of registered ? [] : archives) {
    const refs = [...(p.evidence || []),...(p.timeline || [])];
    if (!p.name || !refs.every(r=>(!visibleIds || visibleIds.has(r.id)) && projectNote(r.id,r.revision,p.name,p.branch || ""))) continue;
    for (const r of refs) add(p.name,p.branch,visiblePrivateVersion(r.id,r.revision),"私人档案");
  }
  for (const n of store.notes) if (n.record && visiblePrivateVersion(n.id,n.revision)) {
    add(n.record.topic,n.record.branch,n,"正式里程碑");
  }
  const projects = [...map.values()].map(p=>({...p,rows:journeyRows([p])}))
    .sort((a,b)=>Number(b.automatic)-Number(a.automatic) || Number(b.rows.length>1)-Number(a.rows.length>1) || b.rows[0].at-a.rows[0].at);
  if (!Array.isArray(families) || !families.length) return projects;

  // Only the current, visible register can establish a relationship. Never
  // infer one from matching names, manual milestones or local suggestions.
  const byId = new Map(), grouped = new Map();
  for (const p of projects) if (typeof p.identity === "string" && p.identity.trim())
    byId.set(p.identity,byId.has(p.identity) ? null : p);
  for (const family of families) {
    if (typeof family?.name !== "string" || !family.name.trim() || typeof family.branch !== "string" ||
        typeof family.parent !== "string" || !Array.isArray(family.children)) continue;
    const k = key(family.name,family.branch);
    const parent = byId.get(family.parent);
    if (grouped.has(k) || (family.parent ? parent?.key !== k : map.has(k))) continue;
    const children = [];
    for (const edge of family.children) {
      const child = byId.get(edge?.identity);
      if (!child || child.branch !== family.branch || child === parent || grouped.has(child.key) ||
          !Array.isArray(edge.evidence) || !edge.evidence.length) continue;
      const evidence = edge.evidence.map(r=>child.registeredRefs.get(r?.id)?.own)
        .filter((n,i)=>n && n.revision===edge.evidence[i].revision);
      if (!evidence.length) continue;
      if (!children.some(p=>p.key===child.key)) children.push({...child,evidence});
    }
    if (children.length < (parent ? 1 : 2)) continue;
    const members = parent ? [parent,...children] : children;
    const root = {...(parent || {name:family.name,branch:family.branch,key:k}),
      children,ownRows:parent?.rows || [],rows:journeyRows(members)};
    grouped.set(k,root);
    for (const child of children) grouped.set(child.key,root);
  }
  return [...new Set(projects.map(p=>grouped.get(p.key) || p))];
}

function journeyRows(projects) {
  // A source can occur in several archives. Preserve its provenance while
  // counting each id once and retaining distinct copies for history links.
  const items = new Map(), seen = new Map();
  for (const p of projects) for (const item of p.items.values()) {
    const id = item.n.id;
    if (!items.has(id)) items.set(id,{...item,sources:new Set(),copies:[]});
    const row = items.get(id);
    row.sources.add(p.name);
    if (p.registeredRefs?.get(id)?.ref.preview) row.n=item.n;
  }
  for (const item of [...items.values()].sort((a,b)=>b.at-a.at)) {
    const fingerprint = JSON.stringify([item.n.title,item.n.body,item.n.record || null]);
    const row = seen.get(fingerprint);
    if (!row) seen.set(fingerprint,item);
    else {
      row.copies.push(item.n);
      for (const source of item.sources) row.sources.add(source);
    }
  }
  return [...seen.values()];
}

// Dashboard and graph share a read for one authorized state only. The project
// editor always asks for a fresh version before changing any links.
function discoveryView(data) {
  if (!Array.isArray(data?.groups) && !(data?.groups == null && Array.isArray(data?.auto_projects))) throw Error();
  if (data.auto_projects != null && !Array.isArray(data.auto_projects)) throw Error();
  if (!data.enabled) return {...data,groups:[],auto_projects:undefined,auto_status:undefined};
  return {...data,groups:data.groups || [],auto_projects:data.auto_projects ?? (data.auto_status ? [] : undefined)};
}
const discoveryReads = new WeakMap();
function discoverySnapshot() {
  const snapshot = store, session = token;
  const cached = discoveryReads.get(snapshot);
  if (cached && Date.now() - cached.at < 60000) return cached.request;
  const request = api("studio/discovery", {op:"overview", version:""}, "POST",
    () => store === snapshot && token === session).then(discoveryView).catch(e => {
      if (discoveryReads.get(snapshot)?.request === request) discoveryReads.delete(snapshot);
      throw e;
    });
  discoveryReads.set(snapshot, {at:Date.now(),request});
  return request;
}
const journeyName = p => p.name + (p.branch ? " / " + p.branch : "");
const journeyDate = r => r.at ? new Date(r.at+28800000).toISOString().slice(0,10) : "日期待核对";
const journeyLabel = r => r.role || (r.n.record ? recordLabel(r.n.record) : r.proof ? "需求" : kinds[r.n.kind] || "关联记忆");
const projectTotal = journeys => new Set(journeys.map(p=>p.name.trim().normalize("NFKC").toLowerCase())).size;
function projectOptions(data) {
  const groups = data.enabled ? data.groups : [];
  const archives = data.enabled ? window.recallAutomation.archivesFor(data.archives,data.semantics) : [];
  const journeys = projectJourneys(groups,archives,undefined,data.auto_projects,data.auto_status && data.auto_families);
  if (data.auto_status) return {journeys,archives,proposals:[],suggestions:[],options:[]};
  // Pending evidence can be previewed, but never appears on a live timeline.
  const candidates = new Map();
  for (const group of groups) for (const l of group.links) {
    if (l.state !== "pending" || l.conflict || l.derived || typeof l.branch !== "string") continue;
    const {own:n,valid} = linkEvidence(group,l);
    if (!valid || n.kind === "entity") continue;
    const key = JSON.stringify([group.topic.normalize("NFKC").trim().toLowerCase(),l.branch]);
    if (!candidates.has(key)) candidates.set(key,{key,name:group.topic,branch:l.branch,pending:true,rows:[]});
    const rows = candidates.get(key).rows;
    if (!rows.some(r=>r.n.id===n.id || (r.n.title===n.title && r.n.body===n.body)))
      rows.push({n,reason:l.reason,at:Date.parse(n.updated)});
  }
  const pending = [...candidates.values()];
  for (const p of pending) p.rows.sort((a,b)=>b.at-a.at);
  const ranked = (a,b) => b.rows.length-a.rows.length || b.rows[0].at-a.rows[0].at;
  const active = new Set(journeys.map(p=>p.key));
  const proposals = pending.filter(p=>!active.has(p.key)).sort(ranked);
  const suggestions = journeys.filter(p=>p.rows.length>=2 && !p.rows.some(r=>r.n.record)).sort(ranked);
  return {journeys,archives,proposals,suggestions,options:[...journeys,...pending.sort(ranked)]};
}
function evolutionPreview(data, initial) {
  const {options} = projectOptions(data);
  if (!options.length) return notice("当前没有可用依据，请刷新后重试。");
  const index = options.findIndex(p=>p.key===initial?.key && !!p.pending===!!initial?.pending);
  if (initial && index<0) return notice("项目来源已变化，请刷新后再试。");
  popup("生成项目演化", `<form id="evolutionBuilder">
    <label>项目与分支<select name="journey">${options.map((p,i)=>
      `<option value="${i}" ${i===index?"selected":""}>${esc(journeyName(p))} · ${p.pending?"建议关联":"已关联"} ${p.rows.length} 条</option>`).join("")}</select></label>
    <p class="description"></p><div class="evo-rows"></div>
    <div class="actions"><span role="status"></span><button class="primary" type="submit"></button></div>
  </form>`);
  const form = $("#evolutionBuilder"), selector = form.elements.journey, submit = form.querySelector("button");
  const snapshot = store, session = token;
  const live = () => form.isConnected && modal.open && token===session && store===snapshot;
  const chosen = () => [...form.querySelectorAll("input:checked")].map(c=>options[selector.value].rows[Number(c.value)]);
  function count() {
    const size=chosen().length;
    form.querySelector('[role="status"]').textContent = "已选 "+size+" 条"+(size>20?"，最多 20 条":"");
    submit.disabled=!size || size>20;
  }
  function draw() {
    const p=options[selector.value];
    form.querySelector("p").textContent = p.pending
      ? "仅为建议。确认后将所选原文关联到此项目，按记录时间生成演化。可在自动发现中撤销。"
      : "按记录时间排列。用所选依据生成可编辑的私人里程碑，核对并保存后才会写入。";
    form.querySelector(".evo-rows").innerHTML = p.rows.map(({n,reason,...r},i)=>
      `<label><input type="checkbox" value="${i}" ${i<20?"checked":""}>
        <span><small>${journeyDate(r)} · ${esc(journeyLabel({...r,n}))} · v${n.revision}</small>
        <strong>${esc(n.title)}</strong><small>${esc(reason)}</small><span>${esc(n.body.slice(0,180))}${n.body.length>180?"…":""}</span></span></label>`).reverse().join("");
    submit.textContent=p.pending?"确认关联并生成演化":"生成里程碑草案";
    $("#modal .err").textContent="";
    count();
  }
  selector.onchange=draw;
  form.oninput=count;
  draw();
  task("#evolutionBuilder",async()=>{
    const p=options[selector.value], rows=chosen().reverse();
    if (!live() || !rows.length || rows.length>20) throw Error("请刷新后重新选择依据。");
    const ids=rows.map(r=>r.n.id);
    if (p.pending) {
      form.inert=true;
      try {
        const next=await api("studio/discovery",{op:"accept",ids,version:data.version},"POST",live);
        if (!live()) return;
        discoveryReads.delete(store);
        branches.invalidate();
        const saved=projectOptions(next).journeys.find(q=>q.key===p.key);
        modal.close();
        dossierDialog({topic:p.name,branch:p.branch,journey:p.key});
        notice(saved?"已更新私人项目演化，可在自动发现中撤销。":"已提交关联，部分依据仍需核对。");
      } finally {form.inert=false;}
      return;
    }
    edit("",p.name);
    const editor=$("#edit"), fields=editor.elements;
    fields.branch.value=p.branch || "";
    fields.title.value=(journeyName(p)+" · 演化记录").slice(0,100);
    fields.kind.value="event";
    fields.stage.value="unknown";
    fields.evidence.value=rows.length+" 条关联记忆 · "+journeyDate(rows[0])+" 至 "+journeyDate(rows.at(-1));
    $("#withRecord").disabled=true;
    fields.body.value=rows.map((r,i)=>{
      const point = rows.length===1 ? "记录" : !i ? "起点" : i===rows.length-1 ? "最近" : "进展";
      return journeyDate(r)+"  "+point+" · "+journeyLabel(r)+" · "+r.n.title+"（v"+r.n.revision+"）";
    }).join("\n");
    for (const c of editor.querySelectorAll('[name="related"]')) c.checked=ids.includes(c.value);
    bindRecordFieldsPreview(editor, p, rows, session);
  });
}
// Recheck revision and visibility before saving a generated draft, including
// when another device has withdrawn a source since the preview was opened.
function bindRecordFieldsPreview(editor,p,rows,session) {
  const {user,project}=store;
  editor.checkSources=async()=>{
    const live=()=>editor.isConnected && token===session && store?.user===user && store?.project===project;
    if (!live()) throw Error("当前空间已变化。");
    const [current,formal]=await Promise.all([
      api("studio/discovery",{op:"overview"},"POST",live),
      rows.some(r=>r.n.record) ? api("studio/dossier",undefined,"GET",live) : null,
    ]);
    if (!live()) throw Error("当前空间已变化。");
    if (rows.some(r=>r.n.record && !formal?.items?.some(n=>n.id===r.n.id && n.revision===r.n.revision)))
      throw Error("里程碑已变化，请刷新后重新生成。");
    const q=projectOptions(current).journeys.find(q=>q.key===p.key);
    if (!q || rows.some(r=>!q.rows.some(t=>t.n.id===r.n.id && t.n.revision===r.n.revision)))
      throw Error("演化来源已变化，请刷新后重新生成。");
  };
}

function dailyProjectStatus(status) {
  if (!status) return "";
  const states = {waiting:"等待整理", running:"正在分析", done:"已完成", interrupted:"本轮中断",
    error:"本轮失败", budget:"本轮预算不足"};
  const time = Number.isInteger(status.hour) ? "每日北京时间 "+String(status.hour).padStart(2,"0")+":00" : "";
  const global = status.origin === "global";
  const label = global ? "Astra 全库建档" : "Astra 自动建档";
  const last = status.day ? "上次完成 "+status.day : "";
  const state = states[status.state] || "状态未知";
  const row = values => values.filter(Boolean).map(v=>`<span>${esc(v)}</span>`).join(" · ");
  const count = n => Number.isSafeInteger(n) && n >= 0 ? n.toLocaleString("zh-CN") : "—";
  const coverage = global ? row(["本轮扫描 "+count(status.scanned)+" 条","可分析 "+count(status.eligible)+" 条",
    "已分析 "+count(status.analyzed)+" 条","未送出 "+count(status.excluded)+" 条"]) : "";
  return `<div class="pj-status" role="status">${row([label+" · "+state,time,last])}
    ${coverage ? `<div>${coverage}</div>` : ""}</div>`;
}

function discoveryPanel(root, onSelect, preferred) {
  let view, policy, selected = "", filter = "", busy = false, timer;
  const names = {auto:"自动关联", accept:"本人确认", pending:"待核对", reject:"已排除"};
  const count = (g, state) => g.links.filter(l => l.state === state).length;
  const cloudStates = {queued:"等待整理", running:"正在整理", error:"调用失败", interrupted:"任务已中断",
    stale:"来源已变化", invalid:"缺少有效引用", paused:"暂无生效来源", budget:"超出预算",
    binding:"模型配置已变化", restricted:"没有可外发的片段", ok:"已整理"};
  let journeyKey = preferred?.journey || "", journeyLimit = 8, oldestFirst = false;
  const expandedFamilies = new Set();
  function drawJourney() {
    const area = root.querySelector(".pj-evolution");
    if (!area) return;
    const roots = area.projects, auto = view.auto_status;
    const projects = roots.flatMap(p=>[p,...(p.children || [])]);
    const indices = new Map(projects.map((p,i)=>[p,i]));
    const status = dailyProjectStatus(auto);
    const change = auto?.state === "done" ? "本轮更新" : "上次更新";
    if (!projects.length) {
      const suggested = projectOptions(view).proposals[0];
      area.innerHTML = '<h3>项目演化</h3>' + status + (auto ?
        '<p>还没有符合条件的项目。Astra 会从有共同目标和多条独立依据的记忆中自动建档。</p>' : suggested ?
        `<p>建议创建「${esc(journeyName(suggested))}」 · ${suggested.rows.length} 条候选依据</p><button class="primary">预览关联建议</button>` :
        '<p class="description">开启自动发现或添加正式里程碑后，这里会按时间串起项目变化。</p>');
      if (suggested) area.querySelector("button").onclick=()=>evolutionPreview(view,suggested);
      return;
    }
    const current = projects.find(p=>p.key===journeyKey) || projects[0];
    journeyKey = current.key;
    const {name,branch,rows,children} = current;
    const parent = roots.find(p=>p.children?.includes(current));
    if (parent) expandedFamilies.add(parent.key);
    const latest=rows[0], first=rows.at(-1);
    const date = journeyDate;
    const confirmed = (current.ownRows || rows).find(r=>r.n.record?.certainty==="confirmed" && r.n.record.evidence && r.n.record.stage!=="unknown");
    const label = journeyLabel;
    const sorted = oldestFirst ? [...rows].reverse() : rows;
    const history = (n,text)=>action(text+" · v"+n.revision,"historyFor "+n.id,"History","action");
    const totalChildren = projects.length-roots.length;
    const option = p=>esc(journeyName(p))+" · "+(p.children ? p.children.length+" 个子项目" : p.rows.length);
    const navButton = p=>`<button data-journey="${indices.get(p)}" aria-pressed="${p===current}"><span>${esc(journeyName(p))}</span><small>${p.children ? p.children.length+" 子项" : p.rows.length}</small></button>`;
    const tree = roots.map(p=>{
      if (!p.children) return navButton(p);
      const open = expandedFamilies.has(p.key);
      return `<div class="pj-family"><button data-expand="${indices.get(p)}" aria-label="${open?"收起":"展开"}${esc(p.name)}的子项目" aria-expanded="${open}">${I("ChevronRight")}</button>${navButton(p)}</div>
        ${open ? `<div class="pj-branches">${p.children.map(navButton).join("")}</div>` : ""}`;
    }).join("");
    const stage = confirmed ? (children ? "父项目确认 · " : "最近确认 · ")+esc(stages[confirmed.n.record.stage])
      : children ? "Astra 推断 · "+children.length+" 个子项目" : current.automatic ? "Astra · "+esc(label(latest)) : "阶段未确认";
    area.innerHTML = `<div class="pj-heading"><h3>项目演化</h3><small>${projectTotal(roots)} 个项目${totalChildren ? " · "+totalChildren+" 个子项目" : auto ? " · "+projects.filter(p=>p.automatic).length+" 份自动档案" : ""}</small>
      ${auto ? "" : '<button type="button" data-generate>生成演化</button>'}
      ${window.recallNetwork ? '<button type="button" data-project-network>查看脑图</button>' : ""}
      <select aria-label="查看项目演化">${projects.map((p,i)=>`<option value="${i}" ${p===current ? "selected" : ""}>${p.evidence?"↳ ":""}${option(p)}</option>`).join("")}</select></div>
      ${status}<div class="pj-frame"><nav aria-label="项目与分支">${tree}</nav>
      <div class="pj-track">${parent ? `<button class="pj-back" data-journey="${indices.get(parent)}">${I("ArrowLeft")}返回父项目 · ${esc(parent.name)}</button>` : ""}
      <div class="pj-summary"><div class="pj-heading"><h2>${esc(journeyName(current))}</h2><span>${stage}</span></div>
      <small>${current.previousName ? "原名「"+esc(current.previousName)+"」 · " : ""}${rows.length} 条记忆 · ${new Set(rows.map(date)).size} 个记录日 · ${date(first)}${date(first)!==date(latest)?" 至 "+date(latest):""}</small>
      <div class="pj-route">${rows.length===1 ? "" : `<div><small>最早记录</small><b>${esc(first.n.title)}</b></div><span aria-hidden="true">→</span>`}
      <div><small>最近更新</small><b>${esc(latest.n.title)}</b></div></div></div>
      ${children ? `<div class="pj-children">${children.map(p=>`<button data-journey="${indices.get(p)}"><span>${esc(p.name)}</span><small>${p.rows.length} 条</small>${I("ChevronRight")}</button>`).join("")}</div>` : ""}
      ${parent ? `<details class="pj-source pj-evidence"><summary>Astra 推断归属 · ${current.evidence.length} 条依据</summary>${current.evidence.map(n=>history(n,n.title)).join("")}</details>` : ""}
      <div class="pj-heading"><h4>${children ? "合并时间线" : "演化时间线"}</h4><button data-order>${oldestFirst ? "最早在前" : "最新在前"} ↕</button></div>
      <small>${children ? "父子关系由 Astra 推断。以下记录按当前分支合并去重，子项目进展不代表父项目的正式进度。" : "仅合并当前分支的生效依据。需求不代表已交付，记录时间不代表业务生效时间。"}</small>
      <ol>${sorted.slice(0,journeyLimit).map((r,i)=>{
        const {n,proof}=r;
        const copy=proof ? n.body.replace(/^\d{4}-\d\d-\d\d，Codex 项目需求「.*?」。/,"") : n.body;
        return `<li>${!i||date(r)!==date(sorted[i-1]) ? `<time>${date(r)}</time>` : ""}
          <div class="pj-heading"><b>${esc(n.title)}</b><span>${r.changed ? change+" · " : ""}${esc(label(r))}</span></div>
          <p class="bodycopy">${esc(copy.length>220 ? copy.slice(0,220)+"…" : copy)}</p>
          ${children ? `<small class="pj-origin">来源项目 · ${esc([...r.sources].join("、"))}</small>` : ""}
          <small>${esc(r.reason)} · ${proof ? proof.count+" 条用户消息 · 来源" : "记录"}于 ${date(r)} · ${esc(n.client)}</small>
          <div class="pj-source">${history(n,"查看依据")}${r.copies.map(m=>history(m,"同文来源")).join("")}</div></li>`;
      }).join("")}</ol>
      ${rows.length>journeyLimit ? '<button data-more>更多变化 · 余 '+(rows.length-journeyLimit)+' 条</button>' : ""}
      </div></div>`;
    const pick = i => {
      journeyKey=projects[Number(i)].key;
      journeyLimit=8;
      drawJourney();
      const target=area.querySelector("nav").offsetWidth ? area.querySelector('[aria-pressed="true"]') : area.querySelector("select");
      target?.focus({preventScroll:true});
    };
    area.querySelector("select").onchange=e=>pick(e.target.value);
    area.onclick=e=>{
      const b=e.target.closest("button");
      if (!b) return;
      if (b.hasAttribute("data-generate")) evolutionPreview(view,current);
      else if (b.hasAttribute("data-project-network")) window.recallNetwork.openProject(name,branch);
      else if (b.hasAttribute("data-expand")) {
        const p = projects[Number(b.dataset.expand)];
        if (expandedFamilies.has(p.key)) {
          expandedFamilies.delete(p.key);
          if (p===parent) return pick(indices.get(p));
        } else expandedFamilies.add(p.key);
        const top = area.querySelector("nav").scrollTop;
        drawJourney();
        area.querySelector("nav").scrollTop = top;
        area.querySelector(`[data-expand="${b.dataset.expand}"]`).focus({preventScroll:true});
      }
      else if (b.hasAttribute("data-journey")) pick(b.dataset.journey);
      else if (b.hasAttribute("data-order")) { oldestFirst=!oldestFirst; drawJourney(); }
      else if (b.hasAttribute("data-more")) { journeyLimit+=8; drawJourney(); }
    };
    const nav=area.querySelector("nav"), btn=nav.querySelector('[aria-pressed="true"]');
    if (btn) nav.scrollTop=btn.offsetTop-nav.clientHeight/2;
  }

  function handoffPanel(g) {
    if (filter || !Array.isArray(g.handoffs)) return "";
    const key = s => typeof s === "string" ? s.normalize("NFKC").trim().toLowerCase() : "";
    const sources = {learning:"自动学习", writer:"客户端写入", studio:"Studio 编辑", system:"系统记录"};
    const rows = g.handoffs.map(h => {
      if (!key(h?.topic) || key(h.topic) !== key(g.topic) || typeof h.branch !== "string" ||
          !["audit", "progress"].includes(h.task) || h.needs_review !== true ||
          !Array.isArray(h.evidence) || !h.evidence.length || h.evidence.length > 2) return "";
      const evidence = h.evidence.map(e => {
        const n = noteFor(e?.note);
        if (!n || n.owner !== store.user || n.status !== "active" || n.scope !== "private" ||
            n.revision !== e.revision || !Number.isSafeInteger(e.occurred)) return "";
        const link = g.links.find(l => l.id === n.id);
        if (link && (link.state === "reject" || link.revision !== n.revision)) return "";
        if (e.record) {
          if (!n.record || key(n.record.topic) !== key(h.topic) || n.record.branch !== h.branch) return "";
        } else if (!link || link.branch !== h.branch || (!link.direct && !["auto", "accept"].includes(link.state))) return "";
        const stage = e.stage === "released" ? "上线线索，待核对" : Object.hasOwn(stages, e.stage) ? stages[e.stage] + "线索" : "阶段待核对";
        const quote = typeof e.quote === "string" && e.quote && [n.body, n.record?.evidence].some(t => t?.includes(e.quote));
        return `<div class="pd-evidence">
          <strong>${esc(stage)}</strong> · ${esc(n.title)} · v${esc(n.revision)}
          <small>${dossierTime(e.occurred * 1000)} · ${Object.hasOwn(sources, e.source) ? sources[e.source] : "来源未知"} · ${e.record ? "项目记录" : "关联记忆"}</small>
          <p class="bodycopy">${quote ? esc(e.quote) : "未提供可核对片段，请查看原文版本。"}</p>
          ${action("版本历史", "historyFor " + n.id, "History", "action")}
        </div>`;
      });
      // Never present one side of a comparison when the other is no longer visible.
      if (evidence.some(item => !item)) return "";
      return `<div class="pd-change"><strong>${esc(g.topic)} · ${h.branch ? "分支 " + esc(h.branch) : "未指定分支"}</strong>
        <small>${h.task === "audit" ? "差异待核对" : "进展待核对"} · 按事件时间从新到旧</small>
        ${evidence.join("")}</div>`;
    }).join("");
    return rows ? `<section class="pd-brief pd-handoff"><h4>本地交接</h4>
      <small>仅供本人核对，不更改正式里程碑。</small>${rows}</section>` : "";
  }
  function briefPanel(g) {
    const disabled = g.brief_disabled === true || g.brief?.state === "off";
    const b = disabled || !g.brief?.provider ? null : g.brief, models = {astra:"Astra", flash:"Flash"};
    const blocked = policy?.mode === "local" || policy?.mode === "paused";
    const off = disabled ? "<small>本项目已停用云端摘要，全局整理不会自动恢复。</small>" : "";
    if (!b && (!g.active || !view.providers?.length)) return off;
    const topic = esc(g.topic);
    const points = (b?.items || []).map(p => {
      const l = g.links.find(l=>l.id===p.id && l.revision===p.revision);
      if (!l) return "";
      return `<div class="pd-point"><strong>${esc(p.section)}</strong><div>${esc(p.summary)}
        <details><summary>依据 · ${esc(l.title)} · v${l.revision}</summary>
        <p class="bodycopy">${esc(p.quote)}</p></details></div></div>`;
    }).join("");
    const buttons = view.providers.map(k=>op("brief_on",
      (b && b.provider===k ? "重新整理" : "启用 "+models[k]),k)).join("");
    return `<section class="pd-brief"><div class="pd-head"><h4>云端项目摘要</h4>
      ${b ? `<small>${esc(b.model || models[b.provider])} · ${esc(cloudStates[b.state])}</small>` : ""}</div>
      ${off}${points}
      ${b ? `<small>${dossierTime(b.updated)} · ${b.pages != null ? `已处理 ${esc(b.covered)} / ${esc(b.total)} 条，跳过 ${esc(b.omitted)} 条 · ${esc(b.pages)} 批 · ` : ""}
        ${b.unknown ? esc(b.unknown)+" 次用量未知" : b.tokens == null ? "暂无用量" : "合计 "+esc(b.tokens)+" Token"} · AI 整理，未经本人确认</small>` : ""}
      <div class="pd-head">${b ? op("brief_off","关闭并清除摘要",g.topic) : ""}
      ${blocked ? `<p class="description">当前${policy.mode === "paused" ? "已暂停后台整理" : "仅在本地整理"}，云端摘要暂停更新。</p>` :
        g.active && b?.state !== "running" && b?.state !== "queued" ?
        `<details><summary>${b ? "调整模型或重试" : "配置云端整理"}</summary>
        <p class="description">仅针对「${topic}」。启用后随来源变化分批更新。每批向所选模型发送最多 8 条生效记忆的标题和正文片段，共不超过 2,000 字符。调用可能产生费用。关闭后停止更新并清除摘要，已发出的请求无法撤回。</p>
        ${buttons}</details>` : ""}</div></section>`;
  }
  const op = (key, text, id = "") =>
    `<button type="button" data-discover="${key}" data-link="${esc(id)}">${text}</button>`;
  const session = token, {user,project} = store;
  const visible = () => root.isConnected && session === token && store?.project === project && store?.user === user;
  function render() {
    const {enabled, groups, pending} = view;
    const active = groups.filter(g => g.active);
    const {journeys,archives,proposals}=projectOptions(view);
    const projectCount = projectTotal(journeys);
    const waiting = groups.reduce((n,g) => n + count(g,"pending"), 0);
    const current = groups.find(g => g.topic === selected);
    const auto = view.auto_status;
    const expanded = selected || root.querySelector(".pj-sources")?.open;
    root.innerHTML = `<section class="pj-evolution"></section>
      ${auto ? `<details class="pj-sources" ${expanded?"open":""}><summary>发现线索与来源管理 · ${groups.length} 组</summary>` : ""}
      <div class="pd-head"><h3>自动发现</h3>
      ${enabled ? op("overview","刷新") + op("disable","关闭发现") : op("enable","开启发现")}</div>
      <p class="description">${auto?.origin === "global" ? "本地线索供核对和排除，未关联的记忆也可参与全库建档。" : auto ? "本地线索供核对和排除，无需逐条处理。" : enabled ?
        `${projectCount} 个项目${archives.length ? " · "+archives.length+" 份私人档案" : ""} · ${active.reduce((n,g)=>n+g.active,0)} 条生效关联 · ${waiting} 条待核对${pending ? " · 还有 " + pending + " 条待分析" : ""}` :
        "在本机分析当前空间的私人记忆，按项目名称和向量相似度关联。仅生效关联参与项目接续，可随时关闭。"}</p>
      ${journeys.length && proposals.length ? `<div class="pd-head"><h4>建档建议</h4>${proposals.slice(0,3).map((p,i)=>
        `<button type="button" data-proposal="${i}">${esc(journeyName(p))} · ${p.rows.length} 条候选</button>`).join("")}</div>` : ""}
      ${enabled ? window.recallAutomation?.projectArchives?.(archives) || "" : ""}
      ${enabled ? window.recallAutomation?.relationPanel?.(view.semantics,"projects") || "" : ""}
      ${groups.length ? `<div class="pd-grid">${groups.map((g,k) =>
        `<button type="button" data-topic="${k}" aria-pressed="${g===current}">
          <strong>${esc(g.topic)}</strong><small>${g.active ? g.active+" 条关联" : count(g,"pending") ? "候选项目" : !g.links.length && g.handover ? "项目交接" : "已排除"}${count(g,"pending") ? " · "+count(g,"pending")+(auto?" 条线索":" 条待核对") : ""}</small>
        </button>`).join("")}</div>` : ""}
      ${(view.inactive || []).map(t=>`<p>暂停整理 · ${esc(t)} ${op("brief_off","关闭并清除摘要",t)}</p>`).join("")}
      <div class="pd-links"></div>${auto?"</details>":""}<p class="err" role="alert"></p>`;
    if (auto) {
      const manual = root.parentNode.querySelector(".pj-manual");
      if (manual && !manual.dataset.ready) {
        manual.dataset.ready="1";
        if (!preferred?.topic || preferred.journey) manual.open=false;
      }
    }
    root.querySelector(".pj-evolution").projects = journeys;
    for (const b of root.querySelectorAll("[data-proposal]"))
      b.onclick=()=>evolutionPreview(view,proposals[b.dataset.proposal]);
    drawJourney();
    if (enabled) window.recallAutomation?.bindRelations?.(root,view.semantics,visible,next=>{
      view.semantics=next;
      render();
    });
    if (!current) return;
    const links = current.links.filter(l => !filter || l.state === filter);
    const facets = [...new Set(links.map(l=>l.facet))];
    root.querySelector(".pd-links").innerHTML = `<div class="pd-head"><h3>${esc(current.topic)}</h3>
      ${op("all","全部来源")}${op("pending","待核对 " + count(current,"pending"))}${op("collapse","收起")}</div>
      ${!filter && current.handover ? '<div class="pd-reader"></div>' : ""}
      ${handoffPanel(current)}
      ${briefPanel(current)}
      <p class="description">按记忆主题整理，未推断发布阶段。确认仅对所引版本有效，排除持续到本人撤销。</p>
      ${facets.map(f => `<h4>${esc(f)}</h4>${links.filter(l=>l.facet===f).map(l=>{
        const {own:n,valid,html} = linkEvidence(current,l);
        return `<article>
          <details><summary>${esc(l.title)} <small>· ${names[l.state]}</small></summary>
          <p class="bodycopy">${esc(n?.revision===l.revision && n.status==="active" ? n.body : "记忆版本已变化，请刷新页面。")}</p></details>
          <small>${l.branch ? "分支 " + esc(l.branch) + " · " : ""}${esc(l.reason)} · ${esc(l.client)} · v${l.revision} · ${dossierTime(l.updated)}</small>
          ${html}
          <div>${l.derived ? '<a href="#home">自动归档 · 前往总览的 Agent 自主整理中移出</a>' : `
          ${l.state==="pending" && valid ? op("accept","确认关联",l.id) : ""}
          ${l.state==="accept" || l.state==="reject" ? op("reset","撤销决定",l.id) : op("reject","排除关联",l.id)}`}</div>
        </article>`;
      }).join("")}`).join("") || '<p class="description">暂无待核对的来源。</p>'}`;
    const reader = root.querySelector(".pd-reader");
    if (reader) bindProjectReader(reader,current);
  }
  async function load(action="overview", id="") {
    if (!visible() || busy) return;
    clearTimeout(timer);
    busy = root.inert = true;
    try {
      const payload = {op:action,version:view?.version || ""};
      if (action==="accept") {
        const group = view.groups.find(g => g.topic === selected);
        const link = group?.links.find(l => l.id === id);
        if (link?.state !== "pending" || !linkEvidence(group,link).valid) {
          render();
          return;
        }
      }
      if (action==="brief_on") {
        const provider = {flash:"Flash", astra:"Astra"}[id];
        if (!provider || !confirm("确认启用「"+selected+"」的 "+provider+" 云端摘要？这会授权后续自动发送生效记忆片段，可能产生费用。")) return;
        Object.assign(payload,{topic:selected,provider:id});
      }
      else if (action==="brief_off") payload.topic=id;
      else if (id) payload.ids=[id];
      const fresh = () => api("studio/discovery",payload,"POST",visible);
      const data = await (!view && action==="overview" && !preferred?.discover ? discoverySnapshot() : fresh().then(discoveryView));
      const current = data?.auto_status ? {mode:"managed"} : await window.recallAutomation?.optional(visible);
      if (!visible()) return;
      discoveryReads.set(store,{at:Date.now(),request:Promise.resolve(data)});
      if (action !== "overview") branches.invalidate();
      else if (view && view.version !== data.version) window.recallNetwork?.reset();
      view = data;
      policy = current;
      if (!view.enabled) selected = "";
      render();
      const waiting = !["paused", "local"].includes(policy?.mode) && view.groups.some(g=>g.topic===selected && ["running","queued"].includes(g.brief?.state));
      if ((view.pending && !selected) || waiting || view.auto_status?.state==="running" || view.auto_status?.hierarchy==="running") timer = setTimeout(()=>load(), 5000);
    } catch (e) {
      if (visible()) {
        root.innerHTML = '<p role="alert">未能核对项目关联，请刷新后重试。</p>' + op("overview","刷新");
      }
    } finally {busy = root.inert = false;}
  }
  root.onclick = e => {
    const b = e.target.closest("button");
    if (!b || busy) return;
    const {topic,discover,link} = b.dataset;
    if (topic != null || ["all","pending","collapse"].includes(discover)) {
      // Only an explicit project click changes the formal selection. Polling,
      // filtering and refreshing discovery must leave the user's branch intact.
      if (topic != null) {
        selected = view.groups[Number(topic)].topic;
        const project = root.querySelector(".pj-evolution").projects.flatMap(p=>[p,...(p.children || [])]).find(p=>p.name===selected && !p.branch);
        if (project) { journeyKey=project.key; journeyLimit=8; }
        onSelect(selected);
      }
      if (discover === "collapse") selected = "";
      filter = discover === "pending" ? "pending" : "";
      render();
      if ((!selected && view.pending) ||
          view.groups.some(g=>g.topic===selected && ["running","queued"].includes(g.brief?.state))) load();
    } else if (discover) load(discover, link);
  };
  root.recheck = () => { if (visible() && !busy) load(); };
  load();
  return topic => {
    if (selected && selected !== topic) {
      selected = filter = "";
      render();
    }
  };
}

async function dossierDialog(preferred) {
  workspace.mount("projects", "项目档案", '<div id="dossier"><section id="discovery"><h3>项目演化</h3><p>正在读取项目依据…</p></section><details class="pj-manual" open><summary>手动里程碑与回看</summary><div id="pj-records"></div></details></div>');
  const root = $("#dossier");
  try {
    const visible = () => root.isConnected;
    let selectProject = () => {};
    const collapseOther = discoveryPanel(root.querySelector("#discovery"), topic=>selectProject(topic), preferred);
    const data = await api("studio/dossier", undefined, "GET", visible);
    if (!visible()) return;
    const { items } = data;
    const topics = [...new Set(items.map((n) => n.record.topic))];
    root.querySelector("#pj-records").innerHTML = `
      <div class="milestone-title"><h3>正式里程碑</h3><small>${items.length ? topics.length + " 个主题 · " + items.length + " 条记录" : "尚未手动登记"}</small></div>
      <div class="libline">
        ${topics.length ? '<select aria-label="筛选项目主题" id="topics"></select>' : ""}
        <button class="primary" id="addRecord">${I("Plus")} 新增记录</button>
      </div>
      ${
        topics.length
          ? `
        <div class="libline dossier-branch">
          <label for="branches">分支</label>
          <select id="branches"></select>
        </div>
        <div id="pd-formal"></div>
        <form id="replay">
          <label for="asOf">回看时间（${esc(Intl.DateTimeFormat().resolvedOptions().timeZone)}）</label>
          <div class="replay-controls">
            <input id="asOf" type="datetime-local" step="1" required aria-describedby="timeHelp">
            <button type="submit" class="primary">回看记录</button>
            <button type="button" id="present" hidden>回到当前</button>
          </div>
        </form>`
          : ""
      }
      <div id="reviewEntry">${action("项目复核", "reviews", "Inbox", "action")}<span class="description">对照草稿与原文 · 撤销近期复核</span></div>
      <p class="description" id="timeHelp">按系统记录时间回看，不代表业务生效时间。仅限当时和当前均在所选主题、分支下生效的本人私人记录。自述未经独立核实。</p>
      <div id="milestones" aria-live="polite"></div>`;
    const select = $("#topics"),
      branch = $("#branches"),
      list = $("#milestones"),
      add = $("#addRecord"),
      present = $("#present"),
      time = $("#asOf");
    let generation = 0, selectedTopic = "";
    selectProject = topic => {
      if (topic === selectedTopic) return;
      // A discovered name is only a temporary choice, never a saved record.
      if (select) {
        select.querySelector("[data-temporary]")?.remove();
        if (!topics.includes(topic)) {
          const option = new Option(topic, topic);
          option.dataset.temporary = "";
          select.add(option);
        }
        select.value = topic;
      }
      selectedTopic = topic;
      if (topics.includes(topic)) return chooseTopic();
      generation++;
      if (select) {
        branch.replaceChildren();
        branch.closest(".dossier-branch").hidden = true;
        $("#pd-formal").replaceChildren();
        time.value = "";
        time.setCustomValidity("");
        $("#replay").hidden = true;
        present.hidden = true;
      }
      $("#timeHelp").hidden = true;
      add.hidden = false;
      $("#reviewEntry").hidden = false;
      list.textContent = select ? "该项目暂无正式里程碑。" : "当前项目为「" + topic + "」。该项目暂无正式里程碑。";
    };
    add.onclick = () => edit("", selectedTopic);
    if (!topics.length) {
      $("#timeHelp").hidden = true;
      list.textContent =
        "还没有手动登记的里程碑。新增一条记录，或在编辑记忆时勾选「加入项目档案」。";
      return;
    }

    const selection = () => ({ topic: select.value, branch: branch.value });
    const matches = (n) =>
      n.record?.topic === select.value && n.record.branch === branch.value;
    function showCurrent() {
      generation++;
      present.hidden = true;
      root.querySelector("#discovery").hidden = false;
      add.hidden = false;
      $("#reviewEntry").hidden = false;
      time.value = "";
      time.setCustomValidity("");
      const reader = document.createElement("div");
      reader.className = "pd-reader";
      $("#pd-formal").replaceChildren(reader);
      bindProjectReader(reader,{topic:select.value,links:[]},branch.value);
      const current = items.filter(matches);
      list.innerHTML = milestoneList(current, branch.value);
      list.querySelectorAll(".milestone").forEach((card, i) => {
        const button = document.createElement("button");
        button.textContent = "证据版本";
        button.className = "action";
        button.onclick = () =>
          showEvidence(current[i], () => dossierDialog(selection()));
        card.append(button);
      });
    }
    function chooseTopic(initialBranch) {
      selectedTopic = select.value;
      branch.closest(".dossier-branch").hidden = false;
      $("#replay").hidden = false;
      $("#timeHelp").hidden = false;
      branch.replaceChildren();
      const names = new Set(
        items
          .filter((n) => n.record.topic === select.value)
          .map((n) => n.record.branch),
      );
      for (const name of names)
        branch.add(new Option(name || "未指定（空分支）", name));
      if (names.has(initialBranch)) branch.value = initialBranch;
      showCurrent();
    }
    for (const topic of topics) select.add(new Option(topic, topic));
    if (topics.includes(preferred?.topic)) select.value = preferred.topic;
    select.onchange = () => {
      if (!topics.includes(select.value)) return;
      collapseOther(select.value);
      select.querySelector("[data-temporary]")?.remove();
      chooseTopic();
    };
    branch.onchange = showCurrent;
    chooseTopic(preferred?.branch);
    if (preferred) select.focus();
    present.onclick = () => dossierDialog(selection());
    time.oninput = () => {
      time.setCustomValidity("");
      generation++;
      if (!present.hidden)
        list.textContent = "时间已更改，请重新选择「回看记录」。";
    };
    $("#replay").onsubmit = async (event) => {
      event.preventDefault();
      const date = new Date(time.value);
      if (
        !Number.isFinite(date.getTime()) ||
        date > new Date() ||
        date.getHours() !== Number(time.value.slice(11, 13))
      ) {
        time.setCustomValidity("请选择有效的本地时间，不能晚于现在。");
        time.reportValidity();
        return;
      }
      const request = ++generation;
      const active = () => request === generation && visible();
      present.hidden = false;
      root.querySelector("#discovery").hidden = true;
      $("#pd-formal").replaceChildren();
      add.hidden = true;
      $("#reviewEntry").hidden = true;
      list.textContent = "正在读取历史版本…";
      try {
        const result = await api(
          "studio/timeline",
          {
            ...selection(),
            as_of: date.toISOString(),
          },
          "POST",
          active,
        );
        if (!active()) return;
        if (
          result.version !== 1 ||
          !Array.isArray(result.items) ||
          Date.parse(result.as_of) !== date.getTime()
        ) {
          list.textContent = "当前服务未返回有效的回看记录，请检查服务版本。";
          return;
        }
        const rows = result.items.filter(
          (n) =>
            matches(n) &&
            n.owner === store.user &&
            n.scope === "private" &&
            n.status === "active" &&
            Date.parse(n.updated) <= date.getTime(),
        );
        list.innerHTML = milestoneList(rows, branch.value, result.as_of);
      } catch (error) {
        if (!active()) return;
        list.textContent = [404, 405, 501].includes(error.status)
          ? "当前服务暂不支持回看记录，请更新服务或回到当前。"
          : "未能读取回看记录，请重试或回到当前。";
      }
    };
  } catch (e) {
    if (root.isConnected) root.querySelector("#pj-records").textContent = "无法读取手动里程碑。";
  }
}

function recordFields(record) {
  return `<div>
    <label class="check"><input type="checkbox" id="withRecord" ${record ? "checked" : ""}>加入项目档案（仅自己可见）</label>
    <fieldset id="recordFields" hidden disabled>
      <label>项目主题<input name="topic" required maxlength="80" autocomplete="off" value="${esc(record?.topic)}"></label>
      <div class="libline">记录阶段<select name="stage" aria-label="记录阶段">
        ${Object.entries(stages)
          .map(
            ([k, v]) =>
              `<option value="${k}" ${record?.stage === k ? "selected" : ""}>${v}</option>`,
          )
          .join("")}
      </select></div>
      <label>证据摘要<input name="evidence" maxlength="300" autocomplete="off" placeholder="例如：隔离测试 run-42 通过" value="${esc(record?.evidence)}"></label>
      <label>分支（选填）<input name="branch" maxlength="120" value="${esc(record?.branch)}"></label>
      <label class="check"><input name="confirmed" type="checkbox">本人已核对本次记录和证据</label>
      <p class="description">不填写凭据、私人路径或对话原文。决定、开发、测试、上线和验收需分别提供证据。每次修改需重新确认，否则记为自述。</p>
    </fieldset></div>`;
}

function bindRecordFields(form) {
  const enabled = $("#withRecord"),
    fields = $("#recordFields");
  const shared = form.querySelector('[name="scope"][value="shared"]');
  const update = () => {
    fields.disabled = fields.hidden = !enabled.checked;
    shared.disabled = $("#checkScope").disabled = enabled.checked;
    if (enabled.checked) form.elements.scope.value = "private";
    form.elements.evidence.required =
      form.elements.confirmed.checked ||
      !["unknown", "proposed"].includes(form.elements.stage.value);
  };
  form.addEventListener("input", (event) => {
    if (event.target !== form.elements.confirmed)
      form.elements.confirmed.checked = false;
    update();
  });
  update();
}

function edit(id, topic, candidate) {
  const n = candidate || noteFor(id);
  const other = store.notes.filter((m) => m.status === "active" && m.id !== id);
  popup(
    n ? "编辑记忆" : "新增记忆",
    `<form id="edit">
 <label>标题<input name="title" maxlength="100" required autocomplete="off" value="${esc(n?.title)}"></label>
 <label>正文<textarea name="body" rows="5" maxlength="4000" required>${esc(n?.body)}</textarea></label>
 ${store.assistant ? '<button class="action" type="button" id="refine" data-cmd="refine">提炼建议</button><div id="suggestion"></div>' : ""}
 <fieldset><legend>记忆类型</legend>${choices("kind", kinds, n?.kind || "fact")}</fieldset>
 ${recordFields(n?.record || (topic !== undefined ? { topic } : null))}
 <fieldset><legend>可见范围</legend>${choices("scope", { private: "仅自己", shared: "项目共享" }, n?.scope || "private")}</fieldset>
 <p class="description">共享后，项目成员和获准客户端可见标题、正文、作者及来源。<button type="button" id="checkScope" class="hint-link">检查共享范围</button></p>
 <div id="scopeHint" role="status" hidden></div>
 ${other.length ? `<details><summary>关联其他记忆</summary><div class="relations">${other.map((m) => `<label class="check"><input type="checkbox" name="related" value="${m.id}" ${n?.related.includes(m.id) ? "checked" : ""}>${esc(m.title)}</label>`).join("")}</div></details>` : ""}
 <div class="actions"><button type="submit" value="draft" data-cmd="status draft">存为私人草稿</button><button type="submit" class="primary" data-cmd="status active">保存并生效</button></div></form>`,
  );
  const hint = $("#scopeHint"),
    panel = $("#edit");
  if (n?.id) {
    panel.dataset.source = n.id;
    panel.dataset.revision = n.revision;
  }
  bindRecordFields(panel);
  if (candidate) {
    // Recompute matches after editing instead of resolving with stale revisions.
    panel.querySelector('[data-cmd="status active"]').remove();
    panel.querySelector('[type="submit"]').textContent = "保存草稿并重新复核";
    $("#withRecord").disabled = true;
  }
  panel.addEventListener("input", () => {
    hint.hidden = true;
  });
  $("#checkScope").onclick = async () => {
    const button = $("#checkScope");
    const current = () =>
      Object.fromEntries(
        ["title", "body", "kind"].map((k) => [k, panel.elements[k].value]),
      );
    const source = current();
    if (!panel.reportValidity()) return;
    button.disabled = true;
    try {
      const result = await api("classify", source);
      if (
        JSON.stringify(source) !== JSON.stringify(current()) ||
        !panel.isConnected
      )
        return;
      hint.textContent =
        (result.suggested === "shared"
          ? "可考虑项目共享。"
          : "建议仅自己可见。") + result.reason;
      hint.hidden = false;
    } catch (e) {
      hint.textContent = e.message;
      hint.hidden = false;
    } finally {
      button.disabled = $("#withRecord")?.checked ?? false;
    }
  };
  task("#edit", async (values, form) => {
    const draft = !!candidate || form.dataset.status === "draft";
    const { topic, stage, evidence, branch, confirmed, ...note } = values;
    if (
      n?.record &&
      topic === undefined &&
      !confirm("本次修改将移除当前版本的项目记录。继续吗？")
    )
      return;
    const payload = {
      ...note,
      ...(topic !== undefined
        ? {
            record: {
              topic: topic.trim(),
              stage,
              evidence: evidence.trim(),
              branch: branch.trim(),
              certainty: confirmed ? "confirmed" : "reported",
            },
          }
        : {}),
      id: n?.id || "",
      revision: n?.revision || 0,
      status: draft ? "draft" : "active",
      scope: draft ? "private" : values.scope,
      related: new FormData(form).getAll("related"),
    };
    if (
      payload.scope === "shared" &&
      !confirm(
        "将这条记忆共享给「" + store.project + "」项目成员及获准客户端？",
      )
    )
      return;
    if (form.checkSources) {
      if (form.inert) return;
      form.inert=true;
      try {
        await form.checkSources();
        return await persist(payload);
      } finally { form.inert=false; }
    }
    if (!candidate) return persist(payload);
    const visible = () => modal.open && panel.isConnected;
    try {
      await api("memories", payload, "POST", visible);
    } catch (e) {
      if (!visible()) return;
      // Keep the typed text available for copying without allowing stale retries.
      panel.onsubmit = (event) => event.preventDefault();
      panel.querySelector(".actions").innerHTML =
        '<button type="button" id="recheckDraft">放弃本页输入并重新核对</button>';
      $("#recheckDraft").onclick = () => reviews(id);
      $("#modal .err").textContent =
        (e.status === 409 ? "草稿已变化，未保存。" : "未能确认保存结果。") +
        "请先复制需要保留的修改，再重新核对。";
      $("#recheckDraft").focus();
      return;
    }
    if (!visible()) return;
    reviews(id, "草稿已保存。");
    refresh().catch(() => notice("记忆列表刷新失败，请刷新 Studio。"));
  });
}
async function persist(payload) {
  const result = await api("memories", payload);
  modal.close();
  filter = result.status;
  idx = result.id;
  until = "";
  query = "";
  if (result.status !== "active" || view === 2) view = 1;
  opened = false;
  remember();
  await refresh();
  if (!view || !workspace.memory) jump(result.id);
  notice(
    result.status === "active"
      ? "已保存，向量索引已更新。"
      : result.status === "draft"
        ? "已存为私人草稿。"
        : "已归档，停止召回。",
  );
}
function resave(n, attrs) {
  const { title, body, id, revision, kind } = n;
  return persist({
    title,
    body,
    id,
    revision,
    kind,
    related: [],
    ...(n.record && !attrs.restore
      ? { record: { ...n.record, certainty: "reported" } }
      : {}),
    ...attrs,
  });
}
async function archiveNote(id) {
  const n = noteFor(id);
  if (confirm("归档后将停止召回并撤销共享，仍可从归档列表恢复。继续吗？")) {
    try {
      await resave(n, {
        status: "archived",
        related: n.related.filter((x) => noteFor(x)),
      });
    } catch (e) {
      notice(e.message);
    }
  }
}
// Compare only neighbouring revisions already opened by their owner. Keep
// the previous body out of all automatic, model and graph requests.
function revisionChanges(now, before) {
  if (!before || before.revision+1!==now.revision || before.id!==now.id ||
      [before,now].some(n=>n.owner!==store.user || n.scope!=="private")) return "";
  const differences=[];
  for (const [key,label] of [["title","标题"],["body","正文"]]) {
    if (before[key]===now[key] || typeof before[key]!=="string" || typeof now[key]!=="string") continue;
    const a=Array.from(before[key]), b=Array.from(now[key]);
    const common=Math.min(a.length,b.length);
    let head=0, tail=0;
    while (head<common && a[head]===b[head]) head++;
    while (tail<common-head && a[a.length-tail-1]===b[b.length-tail-1]) tail++;
    const part=(chars,tag)=>{
      const end=chars.length-tail;
      const prefix=(head>14?"…":"")+chars.slice(Math.max(0,head-14),head).join("");
      const suffix=chars.slice(end,end+14).join("")+(tail>14?"…":"");
      const changed=chars.slice(head,end).join("");
      const mark=changed ? `<${tag}>${esc(changed)}</${tag}>` : "";
      return `<p class="bodycopy">${esc(prefix)}${mark}${esc(suffix)}</p>`;
    };
    differences.push(`<div><b>${label} · v${before.revision} → v${now.revision}</b>
        ${part(a,"del")}${part(b,"ins")}</div>`);
  }
  return differences.length ? `<section class="revision-changes" aria-label="相邻版本变化">${differences.join("")}</section>` :
    "<small>本次修订未改动标题和正文。</small>";
}
async function historyFor(id) {
  try {
    const session = token, { user, project } = store;
    const page = workspace.current;
    const host = workspace.memory ? $("#memory") : $("#learning .lm-detail") || $("#auBatches") || $(".au-effect") || $("#page");
    const live = () => host?.isConnected && workspace.current === page && !modal.open &&
      session === token && store?.user === user && store?.project === project;
    const revisions = await api("studio/history/" + id, undefined, "GET", live);
    if (!live()) return;
    popup(
      "版本历史",
      `<p class="description">恢复会生成新的私人草稿，保留已有版本，并暂停对该条记忆的召回和共享。</p>${revisions.map((v, i) => `<div class="version"><small>v${v.revision} · ${fmt(v.updated)} · ${esc(v.actor)}</small><h3>${esc(v.title)}</h3>${revisionChanges(v,revisions[i+1])}<p class="bodycopy">${esc(v.body)}</p>${i ? action("恢复此版", `restoreNote ${id} ${v.revision}`, "Undo2", "action") : ""}</div>`).join("")}`,
    );
  } catch (e) {
    notice(e.message);
  }
}
async function restoreNote(id, restore) {
  if (confirm("将当前记忆替换为所选版本的私人草稿？")) {
    try {
      await resave(noteFor(id), { restore });
    } catch (e) {
      notice(e.message);
    }
  }
}
function openMemoryQuestion(question = "") {
  if (question.length > 400) return notice("问题最多 400 字，请缩短后再提问。");
  window.recallDesk("chat", { query: question });
}
function openRecent(id) {
  const note = noteFor(id);
  if (!note || note.status !== "active") return notice("这条记忆已变更，请刷新后查看。");
  view = 1;
  query = "";
  jump(id);
  remember();
  $("#memory .entry.on")?.scrollIntoView({block:"nearest"});
}
function searchDialog(initial = "") {
  popup(
    "检索生效记忆",
    `<form id="lookup"><div class="row"><input type="search" name="query" aria-label="检索关键词" maxlength="2000" required autocomplete="off" placeholder="输入关键词或一句话"><button type="submit" class="primary">检索</button></div></form>${archiveTotal() ? action("查阅历史资料", "libraryDialog", "Files", "linkwide") : ""}<div id="found"></div>`,
  );
  $("#lookup input").focus();
  const ask = document.createElement("button");
  ask.type = "button";
  ask.className = "linkwide";
  ask.innerHTML = I("MessageSquareText") + "问记忆，核对来源";
  ask.onclick = () => openMemoryQuestion($("#lookup input").value);
  $("#lookup").after(ask);
  task("#lookup", async (values, form) => {
    const d = await api("search", values);
    await refresh();
    if (!form.isConnected) return;
    $("#found").innerHTML =
      d.items.map((n) => item(n, n.keyword ? "词项与向量" : "向量", "openRecent")).join("") ||
      '<p class="muted">没有匹配的生效记忆。</p>';
    $("#found").addEventListener("click", (e) => {
      if (e.target.closest("button")) modal.close();
    });
  });
  if (initial.trim()) {
    $("#lookup input").value = initial;
    $("#lookup").requestSubmit();
  }
}
function preferences() {
  workspace.navigate("account");
}
async function logout() {
  try {
    await api("studio/logout", {});
  } catch (e) {
    if (webStudio) {
      if (store) notice("退出失败，请检查网络后重试。");
      return;
    }
  }
  forgetSession();
  history.replaceState(null, "", location.pathname + location.search);
  location.reload();
}
async function copyApi(value, status, ok) {
  try {
    await navigator.clipboard.writeText(value);
    status.textContent = ok;
  } catch {
    status.textContent = "复制失败，请检查浏览器的剪贴板权限后重试。";
  }
}
function networkCredential(p, key) {
  const url = store.network_url;
  popup(
    "HTTP API 密钥",
    `<section class="network-grant">
 <p class="description">${esc(p.client)} · ${p.access === "write" ? "个人读写" : p.private ? "含个人只读" : "只读共享"}</p>
 <label>API 地址</label><div class="api-address"><code>${esc(url)}/v1</code><button type="button" id="copyEndpoint" class="action">复制地址</button></div>
 <p>请复制到可信客户端。关闭窗口后无法再次复制这把新密钥。</p>
 <div class="api-address"><code>••••••••••••••••</code><button class="primary" id="copyAccess" type="button">复制密钥</button></div>
 <small role="status" id="apiAck"></small>
 <details><summary>调用方式</summary><p class="description">每次请求任选一个鉴权头。把下方的占位符替换为密钥，不要将密钥放进网址。</p>
 <pre>Authorization: Bearer &lt;API_KEY&gt;
X-API-Key: &lt;API_KEY&gt;</pre>
 <p class="description">查看接口权限</p><pre>GET /v1/capabilities</pre>
 <p class="description">Streamable HTTP 客户端使用完整的 MCP 地址。</p><pre>${esc(url)}/mcp</pre>
 </details></section>`,
  );
  const result = $("#apiAck");
  $("#copyEndpoint").onclick = () =>
    copyApi(url + "/v1", result, "已复制 API 地址。");
  $("#copyAccess").onclick = () =>
    copyApi(key, result, "已复制密钥，粘贴后请及时覆盖剪贴板。");
}
function deviceGrant({token:key, prompt:guide, config}, live) {
  if (!/^rka_[A-Za-z0-9_-]{44}$/.test(key) || typeof guide !== "string" || !guide ||
      typeof config !== "string" || !config) throw Error();
  popup("保存设备密钥", `<section id="deviceGrant">
    <p>先下载安装包，再把不含密钥的提示词发给 Codex 或 Hermes。</p>
    <p class="description">仅在自己的设备上输入密钥。密钥和设备 JSON 只在本窗口提供，不要粘贴到聊天中。关闭前请完成授权。</p>
    <div class="device-tools"><button class="primary" data-copy="prompt">复制提示词</button>
      <button data-kit>下载安装包</button><button data-download>下载 Markdown</button></div>
    <div class="device-tools"><button data-copy="token">复制密钥</button>
      <button data-copy="config">复制设备 JSON 配置</button></div>
    <small role="status"></small></section>`);
  const box = $("#deviceGrant");
  box.onclick = async e => {
    if (!live() || !modal.open || !box.isConnected) return;
    const button = e.target.closest("button");
    if (!button) return;
    if (button.hasAttribute("data-kit")) {
      button.disabled = true;
      const status = box.querySelector("small");
      try {
        const reply = await fetch("/v1/device-kit.zip", {credentials:"omit", redirect:"error",
          cache:"no-store", headers:{Authorization:"Bearer " + key}});
        if (!reply.ok || !reply.headers.get("content-type")?.startsWith("application/zip")) throw Error();
        const blob = await reply.blob();
        if (!live() || !modal.open || !box.isConnected) return;
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = "device-kit.zip";
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1500);
        status.textContent = "安装包已下载。请复制提示词，密钥仅在本机输入。";
      } catch {
        status.textContent = "未能下载，请检查服务地址和设备授权。";
      } finally {
        button.disabled = false;
      }
    } else if (button.hasAttribute("data-download")) {
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([guide],{type:"text/markdown;charset=utf-8"}));
      link.download = "EternityX-device.md";
      link.click();
      const url = link.href;
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      box.querySelector("small").textContent = "提示词已下载，不含设备密钥。";
    } else {
      const value = {prompt:guide, token:key, config}[button.dataset.copy];
      if (value) copyApi(value, box.querySelector("small"), "已复制，粘贴后请及时覆盖剪贴板。");
    }
  };
}
window.addEventListener("pagehide", () => {
  if ($("#deviceGrant")) {
    modal.close();
    modal.replaceChildren();
  }
});
function pairingDialog(result, live, refresh) {
  const {pair, user, project, prompt, expires_in: ttl} = result;
  if (user !== store.user || project !== store.project || !/^[a-f0-9]{32}$/.test(pair) ||
      typeof prompt !== "string" || ttl !== 600) throw Error();
  popup("一次性接入", `<section id="devicePair">
    <p>账号 <strong>${esc(user)}</strong> · 空间 <strong>${esc(project)}</strong></p>
    <p>将提示词发给新设备上的 Codex 或 Hermes。10 分钟内有效，仅可使用一次。请保留本窗口。</p>
    <button type="button" class="primary" data-pair-copy>复制一次性提示词</button>
    <small role="status"></small>
    <p data-peer>等待新设备发起配对…</p>
    <form hidden>
      <p>请核对设备和账号。确认后，该客户端可读取当前身份的私人记忆、提交草稿，自动记忆沿用已授权范围。</p>
      <label>新设备显示的 6 位确认码
        <input name="pin" required inputmode="numeric" autocomplete="off" maxlength="6" pattern="[0-9]{6}">
      </label>
      <button type="submit" class="primary">确认绑定</button>
    </form>
    <button type="button" data-pair-cancel>取消配对</button>
  </section>`);
  const box = $("#devicePair"), form = box.querySelector("form"), copy = box.querySelector("[data-pair-copy]");
  const status = box.querySelector("small"), peer = box.querySelector("[data-peer]");
  const current = () => live() && modal.open && box.isConnected;
  let timer, approved = false, busy = false;
  const deadline = Date.now() + ttl * 1000;
  const send = (op, extra = {}) => api("studio/devices", {op, pair, ...extra}, "POST", current);
  copy.onclick = () => copyApi(prompt, status, "已复制。仅发送给这台设备上可信的助手。");
  box.querySelector("[data-pair-cancel]").onclick = () => modal.close();
  modal.addEventListener("close", () => {
    clearTimeout(timer);
    if (!approved && live()) send("pair_cancel").catch(() => {});
    box.remove();
    if (approved && live()) refresh();
  }, {once:true});
  function expired() {
    form.hidden = copy.hidden = true;
    status.textContent = "";
    peer.textContent = "配对已失效，请关闭窗口后重新生成提示词。";
  }
  async function poll() {
    if (!current() || approved) return;
    if (Date.now() >= deadline) return expired();
    if (!busy) {
      try {
        const data = await send("pair_status");
        if (!current() || approved || busy) return;
        if (data.status === "claimed" && form.hidden) {
          const {computer, program, channel, system} = data.device;
          peer.textContent = [computer || "未命名设备", system, program, channel].filter(Boolean).join(" · ");
          form.hidden = false;
          copy.hidden = true;
          status.textContent = "";
        }
      } catch (e) {
        if (!current() || approved) return;
        if (e.status === 403) return expired();
        status.textContent = "正在重新核对配对状态…";
      }
    }
    timer = setTimeout(poll, 2500);
  }
  form.onsubmit = async e => {
    e.preventDefault();
    if (busy || !current() || approved || form.hidden) return;
    busy = true;
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const result = await send("pair_approve", {pin:form.elements.pin.value});
      if (!current() || result.status !== "approved") return;
      approved = true;
      clearTimeout(timer);
      form.reset();
      form.hidden = true;
      peer.textContent = "已授权，请在新设备查看安装结果。若安装失败，请在设备列表撤销该连接。";
      status.textContent = "";
      box.querySelector("[data-pair-cancel]").textContent = "关闭";
    } catch (error) {
      if (error.status === 403) expired();
      else status.textContent = error.status === 400 ? "确认码不匹配，请重新核对。" : "未收到确认结果，请核对设备列表。";
    } finally {
      busy = false;
      button.disabled = false;
    }
  };
  poll();
}

function deviceManager() {
  const root = $("#deviceManager"), live = clientView(root), {user,project} = store;
  const form = root.querySelector("form"), status = root.querySelector("[role=status]");
  const list = root.querySelector(".device-list"), legacy = $("#legacyClients");
  const add = root.querySelector("[data-add-device]");
  const connect = root.querySelector("[data-pair-device]");
  connect.onclick = async () => {
    if (busy || !live() || connect.hidden) return;
    connect.disabled = true;
    try {
      const result = await api("studio/devices", {op:"pair_start", label:form.elements.label.value.trim()}, "POST", live);
      if (live()) pairingDialog(result, live, refreshDevices);
    } catch {
      if (live()) status.textContent = "未能生成一次性提示词，请核对登录状态。";
    } finally {
      connect.disabled = false;
    }
  };
  let adding;
  function toggle(visible) {
    form.hidden = !visible;
    add.setAttribute("aria-expanded", String(visible));
    add.innerHTML = visible ? "收起" : I("Plus") + "添加设备";
  }
  add.onclick = () => {
    if (busy || !live() || add.hidden) return;
    adding = form.hidden;
    toggle(adding);
    if (adding) form.elements.label.focus();
  };
  const unique = rows => Array.isArray(rows) && rows.every(r => typeof r?.id === "string" && /^[a-f0-9]{32}$/.test(r.id)) &&
    new Set(rows.map(r => r.id)).size === rows.length;
  const valid = devices => unique(devices) && devices.every(d => Array.isArray(d.clients)) &&
    unique(devices.flatMap(d => d.clients));
  let busy = false;
  async function run(body) {
    if (busy || !live()) return;
    busy = true;
    const reading = body.op === "list";
    root.querySelectorAll("button,input").forEach(b => b.disabled = true);
    status.textContent = reading ? "正在读取设备与连接…" : "正在更新设备…";
    const read = async () => {
      const data = await window.recallAutomation?.read(live);
      return data?.owner === user && data.project === project && unique(data.connections) ? data : null;
    };
    try {
      let devices, feedback = "";
      if (!reading) {
        try {
          const result = await api("studio/devices",body,"POST",live);
          if (!live()) return;
          if (!valid(result.devices)) throw Error();
          if (body.op === "revoke") {
            if (result.devices.some(d => d.id === body.id)) throw Error();
            feedback = "已撤销密钥及其关联连接。";
          } else {
            if (!result.devices.some(d => d.id === result.id) || (body.id && body.id !== result.id)) throw Error();
            deviceGrant(result,live);
            if (body.op === "create") { form.reset(); adding = false; }
          }
          devices = result.devices;
        } catch {
          if (!live()) return;
          // A lost acknowledgement never triggers a second write.
          feedback = "提交结果未确认，请核对设备清单后再操作。";
        }
      }
      const [inventory, sources] = await Promise.allSettled([
        devices ? {devices} : api("studio/devices",{op:"list"},"POST",live), read(),
      ]);
      if (!live()) return;
      devices = valid(inventory.value?.devices) ? inventory.value.devices : null;
      const overview = sources.value || null;
      connect.hidden = add.hidden = !devices;
      const unsupported = [404,405].includes(inventory.reason?.status);
      if (unsupported) legacy.open = true;
      const groups = window.recallDevices.render(list,devices,overview);
      const connected = groups.filter(g => !g.unknown && !g.operator);
      const count = connected.reduce((n,g) => n + g.apps.length,0);
      root.querySelector("h3").textContent = connected.length
        ? `${connected.length} 台设备 · ${count} 个 Harness` : "设备连接";
      toggle(!!devices && (adding ?? !connected.length));
      status.textContent = [feedback, !devices && (unsupported ? "当前服务不支持设备密钥，请使用高级接入。" :
        [401,403].includes(inventory.reason?.status) ? "无权查看设备密钥，请核对账号与空间。" : "无法读取设备密钥，请刷新重试。"),
        !overview && "无法核对历史配对和采集权限，请刷新重试。"].filter(Boolean).join(" ");
    } finally {
      busy = false;
      root.querySelectorAll("button,input").forEach(b => b.disabled = false);
    }
  }
  list.onclick = e => {
    const button = e.target.closest("[data-device]");
    if (!button || busy || !live()) return;
    const box = button.closest("details"), id = box.dataset.keyId, op = button.dataset.device;
    const warning = op === "rotate" ? "旧密钥及关联客户端凭证将立即失效。请保存新密钥并重新接入。" :
      "此密钥及其关联客户端凭证将立即失效。同一设备上的其他密钥不受影响。";
    if (confirm(`确认${button.textContent}「${box.dataset.keyName}」（密钥尾号 ${id.slice(-6)}）？\n${warning}`))
      run({op,id});
  };
  const refreshDevices = () => run({op:"list"});
  root.querySelector("[data-refresh-devices]").onclick = refreshDevices;
  form.onsubmit = e => {
    e.preventDefault();
    if (!form.hidden) run({op:"create",label:form.elements.label.value.trim()});
  };
  refreshDevices();
  return refreshDevices;
}
function clients() {
  workspace.mount("clients", "设备与密钥",
    `<section id="deviceManager">
      <div class="device-head"><h3>设备连接</h3><div class="device-tools">
        <button class="primary" data-pair-device hidden>一次性接入</button>
        <button class="action" data-refresh-devices>刷新设备</button>
        <button class="action" data-add-device hidden aria-controls="addDevice" aria-expanded="false">添加设备</button>
      </div></div>
      <form id="addDevice" hidden><input name="label" aria-label="设备备注（可选）" placeholder="设备备注（可选）" maxlength="60" autocomplete="off">
        <button type="submit" class="primary">生成设备密钥</button></form>
      <p class="description">每台设备使用独立密钥。新连接只继承你已开启且允许沿用的权限。通用 MCP 不自动采集。</p>
      <small role="status"></small><div class="device-list"></div>
    </section>
    <details id="legacyClients"><summary>高级接入与凭证明细</summary>
    <div class="description">每个凭证只对应「${esc(store.project)}」中的当前成员。</div>
 <div class="client-actions">${action("咨询授权","route access","ShieldCheck","action")}${action("后台计划","route plans","Clock3","action")}</div>
 <div class="client-list" aria-label="已授权凭证"></div>
 <form id="addClient"><label>新客户端名称<input name="client" required maxlength="64" placeholder="例如 Codex、Hermes 或自建助手" autocomplete="off"></label>
 ${webStudio ? `<input name="channel" type="hidden" value="network">` : store.network_url ? `<fieldset><legend>接入方式</legend>${choices("channel", { local: "本机连接", network: "HTTP API" }, "local")}</fieldset>` : ""}
 <fieldset><legend>访问权限</legend>${choices("scope", { read: "只读共享", private: "含个人只读", write: "个人读写" }, "read")}</fieldset>
 <label class="check"><input type="checkbox" name="auto" disabled>允许符合规则的团队经验自动共享</label>
 <p class="description" id="grantHint">仅读写凭证可开启自动共享。疑似私人内容留在个人空间，同名冲突转为草稿。</p>
 <div id="netHint" hidden><div class="api-address"><code>${esc(store.network_url)}/v1</code></div><p class="description">${store.network_url?.startsWith("https://") ? "使用 HTTPS 地址接入，凭证可单独撤销。" : "仅在可信内网使用 HTTP。反代后请改用 HTTPS。"}</p></div>
 <div class="actions"><button type="submit" class="primary">生成专用凭证</button></div></form></details>`,
  );
  const refreshDevices = deviceManager();
  function renderClients() {
    const list = document.createElement("div");
    list.className = "client-list";
    list.setAttribute("aria-label","已授权凭证");
    list.innerHTML = window.recallDevices.sectioned(store.clients, c => `<div class="split">
      ${ico(clientIcon(c.client))}
      <div><b>${window.recallDevices.title(c)}</b><small>${c.network ? "HTTP API" : "本机"} · ${c.access === "write" ? "读写" : "只读"} · ${c.private ? "含个人记忆" : "仅项目共享"}${c.auto ? " · 允许自动共享" : ""} · 尾号 ${esc(c.id.slice(-6))}</small>
      ${c.private ? `<div data-credential="${esc(c.id)}">正在核对授权和计划…</div>` : ""}</div>
      ${action("撤销", `revokeClient ${c.id}`, "", "danger")}</div>`) || '<p class="muted">还没有获准的客户端。</p>';
    $(".client-list").replaceWith(list);
    if (list.querySelector("[data-credential]")) workspace.clientDetails(list);
  }
  renderClients();
  $("#addClient").onchange = () => {
    const f = $("#addClient");
    f.auto.disabled = f.scope.value !== "write";
    if (f.auto.disabled) f.auto.checked = false;
    const network = f.elements.channel?.value === "network";
    $("#grantHint").hidden = network;
    $("#netHint").hidden = !network;
    f.querySelector("button[type=submit]").textContent = network
      ? "生成 API 密钥"
      : "生成专用凭证";
  };
  $("#addClient").onchange();
  task("#addClient", async (p,form) => {
    const payload = {
      client: p.client.trim(),
      network: p.channel === "network",
      access: p.scope === "write" ? "write" : "read",
      private: p.scope !== "read",
      auto: !!p.auto,
    };
    const live = clientView(form);
    const secret = await api("studio/clients",payload,"POST",live).catch(() => null);
    if (!live()) return;
    const issued = typeof secret?.token === "string" && !!secret.token;
    if (issued) {
      if (payload.network) networkCredential(payload,secret.token);
      else showConfig(payload,secret.token);
    }
    try {
      await refresh(false,false,live);
      if (!live()) return;
      renderClients();
      refreshDevices();
      if (!issued) notice("签发结果未确认，请核对凭证列表，撤销无法保存的凭证。");
    } catch {
      if (live()) notice((issued ? "凭证已签发" : "签发结果未确认") + "，请刷新页面核对凭证列表。");
    }
  });
}
function clientView(element) {
  const session = token, {user,project} = store;
  return () => element.isConnected && session === token && store?.user === user && store?.project === project;
}
function showConfig(p, key) {
  const config = { url: location.origin, token: key, capture: "off" };
  popup(
    "保存凭证文件",
    `<p class="description">${esc(p.client)} 的凭证只显示一次。文件包含访问密钥，保存在私人目录，勿放入项目仓库。连接器默认关闭自动采集。</p><div class="actions"><button class="primary" id="download">下载 recall.json</button></div><details><summary>通过 HTTP 直接接入</summary><p class="description">在客户端选择 Streamable HTTP。将下载文件中的 token 填入 Bearer 凭证栏。</p><pre>${esc(location.origin)}/mcp</pre><p class="description">REST API 的根地址为 ${esc(location.origin)}/v1。此凭证限本机或安全隧道，网络调用请另选 HTTP API。</p></details><details><summary>通过本地脚本接入</summary><p class="description">将文件权限设为仅本人可读写后，在 EternityX 源码目录执行。可双击配套接入工具，或在下方命令中选用 mcp、codex、hermes 或 bridge 生成独立配置。</p><pre>chmod 600 ~/Downloads/recall.json
.runtime/bin/python connect.py doctor --config ~/Downloads/recall.json
.runtime/bin/python connect.py mcp --config ~/Downloads/recall.json --out ~/Downloads/Cache/recall-mcp</pre></details>`,
  );
  $("#download").onclick = () => {
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(config, null, 2)], { type: "application/json" }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = "recall.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  };
}
async function revokeClient(id) {
  const form = $("#addClient"), client = store.clients.find(c => c.id === id);
  if (!form || !client || !confirm(`确认撤销「${client.client}」（凭证尾号 ${id.slice(-6)}）？\n该凭证和关联计划将立即失效。重新连接需要新凭证。`)) return;
  const live = clientView(form);
  try {
    await api("studio/clients/" + id,null,"DELETE",live).catch(() => null);
    if (!live()) return;
    await refresh(false,false,live);
    if (!live()) return;
    clients();
    $("#legacyClients").open = true;
    if (store.clients.some(c => c.id === id)) notice("凭证仍在列表中，请核对后再操作。");
  } catch {
    if (live()) notice("撤销结果未确认，请刷新页面核对凭证列表。");
  }
}
// Fixed actions instead of executable HTML attributes, including for imported text.
const commands = {
  menu: () => workspace.menu(),
  route: workspace.navigate,
  automation: () => window.recallAutomation.open(),
  captureStatus: id => window.recallAutomation.open(true, id),
  automationScope: () => window.recallAutomation.open(true),
  learning: (lane, id) => window.recallDesk("learning", { lane, id }),
  reviewEffect: (page, job) => {
    if (["life", "graph"].includes(page) && /^[a-f0-9]{32}$/.test(job)) window.recallDesk(page, { job });
  },
  projectChange: (id) => {
    const n = noteFor(id);
    if (n?.owner !== store.user || n.scope !== "private" || n.status !== "active" || !n.record)
      return notice("项目记录已变化，请刷新核对。");
    dossierDialog({ topic: n.record.topic, branch: n.record.branch });
  },
  viewAs: (v) => viewAs(Number(v)),
  setTheme,
  edit,
  dossierDialog,
  reviews,
  recordHistory,
  openRecord: async (id) => {
    const button = $("#milestones [data-cmd]");
    if (!button) return;
    try {
      await refresh();
      if (!button.isConnected) return;
      if (noteFor(id)?.record) jump(id);
      else notice("记录已变更，请重新打开项目档案。");
    } catch (e) {
      if (button.isConnected)
        $("#page .err").textContent = e.message;
    }
  },
  spacesDialog,
  toStatus,
  clients,
  preferences,
  images: () => window.recallImages(),
  desk: () => window.recallDesk(),
  agentDialog: () => openCurator(),
  libraryDialog: () => libraryDialog(),
  searchDialog,
  openRecent,
  newMilestone: () => edit("", ""),
  reloadData,
  dismiss,
  backProject,
  changeFilter,
  showCall,
  previewContext,
  historyFor,
  jump: (id) => jump(id),
  jumpGraph: (id) => jump(id, true),
  archiveNote,
  showSources,
  fit,
  logout,
  refine,
  revokeClient,
  restoreNote: (id, revision) => restoreNote(id, Number(revision)),
  returnCategory: () => selectCategory(category, branches.selected()?.key || category),
  openCategory: (kind) => {
    view = 0;
    until = categoryQuery = "";
    remember();
    selectCategory(kind);
  },
  scaleBy: (n) => scaleBy(Number(n)),
  clearQuery: () => {
    query = "";
    render();
  },
  close: () => modal.close(),
  latest: () => applyTime(events.length - 1),
};
document.addEventListener(
  "click",
  (e) => {
    const button = e.target.closest("[data-cmd]");
    if (!store || !button || button.disabled) return;
    const [name, ...args] = button.dataset.cmd.split(" ");
    if (name === "status") {
      button.form.dataset.status = args[0];
      return;
    }
    if (Object.hasOwn(commands, name)) commands[name](...args);
  },
  true,
);
document.addEventListener("input", (e) => {
  if (!store) return;
  if (e.target.dataset.fieldAction === "filter") {
    query = e.target.value;
    updateRows();
  } else if (e.target.dataset.fieldAction === "category") {
    categoryQuery = e.target.value;
    $("#categoryRows").innerHTML = categoryRows();
  } else if (e.target.dataset.fieldAction === "timeline") {
    e.target.closest(".timeline").querySelector("time").textContent = fmt(
      events[e.target.value],
    );
  }
});
document.addEventListener("change", (e) => {
  if (store && e.target.dataset.fieldAction === "timeline")
    applyTime(Number(e.target.value));
});

document.addEventListener("keydown", (e) => {
  if (
    (e.metaKey || e.ctrlKey) &&
    e.key.toLowerCase() === "k" &&
    !modal.open &&
    store
  ) {
    e.preventDefault();
    searchDialog();
  } else if (e.key === "Escape" && !modal.open && !e.defaultPrevented && store) workspace.escape();
});
for (const mq of [
  matchMedia("(max-width: 600px)"),
  matchMedia("(max-width:880px)"),
])
  mq.onchange = () => {
    opened = false;
    dx = dy = 0;
    zoom = 1;
    if (workspace.memory) render(true);
  };
darkQuery.onchange = () => {
  if (store) paint();
  else if (webStudio)
    document.body.className =
      "b " + (darkQuery.matches ? "dark" : "light") + " login-page";
};
modal.addEventListener("close", () => {
  if (!modal.open) {
    modal.replaceChildren();
    const next = editRoute;
    editRoute = "";
    if (next && store && token && location.hash === "#" + next) workspace.navigate(next);
    checkUpdates();
  }
});
function readInitialCode() {
  const fragment = location.hash.slice(1);
  if (workspace.initial(fragment)) return "";
  if (location.hash) history.replaceState(null, "", location.pathname);
  if (fragment.startsWith("images:")) {
    if (webStudio || location.protocol !== "http:" || !["localhost","127.0.0.1","[::1]"].includes(location.hostname)) return "";
    forgetSession();
    openingImages = true;
    workspace.initial("images");
    return fragment.slice(7);
  }
  if (!webStudio) return fragment;
  return /^setup=([0-9]{12})$/.exec(fragment)?.[1] || "";
}
window.addEventListener("hashchange", () => {
  const key = location.hash.slice(1) || "home";
  if (workspace.initial(key)) {
    // Back/forward must not discard the form behind a pending route change.
    if (modal.open && $("#edit")) editRoute = key;
    else if (store && token) workspace.navigate(key);
    return;
  }
  const code = readInitialCode();
  if (!token && code && !$("#signin[aria-busy]")) {
    if (webStudio) loadEntry("", code);
    else start(code).catch(() => login("登录码已失效，请重新打开。"));
  }
});
if (webStudio) window.addEventListener("pageshow", (e) => {
  if (e.persisted) location.reload();
});
start(readInitialCode()).catch((e) => login(openingImages ? "无法打开图片库，请重新登录。" : e.message));

async function spacesDialog() {
  try {
    const data = await api("studio/spaces");
    const owner =
      data.members.find((m) => m.user === store.user)?.role === "owner";
    popup(
      "项目与成员",
      `<div class="spaces"><h3>我的项目</h3>
 ${data.projects.map((p, i) => `<button class="item" data-project="${i}" ${p === store.project ? "disabled" : ""}>${I("Folder")}<span class="truncate">${esc(p)}</span><small>${p === store.project ? "当前项目" : "切换"}</small></button>`).join("")}
 <form id="newSpace"><div class="row"><input name="project" required maxlength="64" aria-label="项目名称" placeholder="新项目名称"><button type="submit" class="primary">新建项目</button></div></form>
 <h3>${esc(store.project)} 的成员</h3><p class="description">成员可访问本项目的共享记忆。私人记录只对原作者及其获准客户端开放。</p>
 ${data.members.map((m, i) => `<div class="split member"><span>${esc(m.user)}</span>${m.role === "owner" ? "<small>项目创建者</small>" : owner ? `<button class="danger" data-member="${i}">移除</button>` : "<small>成员</small>"}</div>`).join("")}
 ${owner ? '<form id="invite"><div class="row"><input name="user" required maxlength="64" placeholder="已登记的成员名" aria-label="成员名"><button class="primary" type="submit">添加成员</button></div></form>' : ""}</div>`,
    );
    const switcher = async (project, create) => {
      await lastPrefs;
      const s = await api("studio/switch", { project, create });
      token = "";
      resetMemoryView();
      // The previous project's route is not a deep link to the new one.
      history.replaceState(null, "", location.pathname + location.search);
      if (!webStudio) sessionStorage.setItem("recall-session", s.token);
      location.reload();
    };
    document
      .querySelectorAll("[data-project]")
      .forEach(
        (b) =>
          (b.onclick = () =>
            switcher(data.projects[b.dataset.project], false).catch(
              (e) => ($("#modal .err").textContent = e.message),
            )),
      );
    task("#newSpace", (p) => switcher(p.project.trim(), true));
    if (owner) {
      task("#invite", async (p) => {
        if (!confirm("允许 " + p.user.trim() + " 访问本项目的全部共享记忆？"))
          return;
        await api("studio/members", { user: p.user.trim() });
        await spacesDialog();
      });
      document.querySelectorAll("[data-member]").forEach(
        (b) =>
          (b.onclick = async () => {
            let user = data.members[b.dataset.member].user;
            if (
              !confirm(
                "移除 " +
                  user +
                  " 并撤销其在本项目的全部凭证？现有记录及归属保留。",
              )
            )
              return;
            try {
              await api("studio/members", { user, remove: true });
              await spacesDialog();
            } catch (e) {
              $("#modal .err").textContent = e.message;
            }
          }),
      );
    }
  } catch (e) {
    notice(e.message);
  }
}

async function refine() {
  const form = $("#edit");
  const text = form.elements.body.value.trim();
  if (!text || text.length > 2000) {
    $("#modal .err").textContent = "请在正文输入 1 至 2,000 字。";
    return;
  }
  const model = store.assistant;
  if (
    !confirm(
      "将下方正文发送到 " +
        model.host +
        "（" +
        model.model +
        "）生成建议？EternityX 会在本地检查标题和项目字段，仅向模型发送下方正文。请先核对是否包含私人信息。\n\n" +
        text,
    )
  )
    return;
  const button = $("#refine");
  const target = $("#suggestion");
  button.disabled = true;
  button.textContent = "正在提炼…";
  target.innerHTML = "";
  try {
    const proposal = await api("studio/refine", {
      text,
      source: form.dataset.source
        ? { id: form.dataset.source, revision: Number(form.dataset.revision) }
        : undefined,
      title: form.elements.title.value,
      ...($("#withRecord").checked
        ? {
            topic: form.elements.topic.value,
            branch: form.elements.branch.value,
            evidence: form.elements.evidence.value,
          }
        : {}),
      consent: true,
      model: model.model,
      host: model.host,
    });
    if (!form.isConnected || text !== form.elements.body.value.trim()) return;
    target.innerHTML = `<div class="version"><small>${esc(proposal.model)} · ${kinds[proposal.kind]}建议</small><h3>${esc(proposal.title)}</h3><p class="bodycopy">${esc(proposal.body)}</p><div class="actions"><button type="button" id="dismissAI">舍弃</button><button type="button" class="action" id="applyAI">填入编辑框</button></div></div>`;
    const initial = new FormData(form);
    $("#dismissAI").onclick = () => target.replaceChildren();
    $("#applyAI").onclick = () => {
      const before = ["title", "body", "kind"].map((name) => [
        name,
        initial.get(name),
      ]);
      if (
        form.elements.body.value !== initial.get("body") ||
        form.elements.title.value !== initial.get("title")
      ) {
        target.textContent = "原文已变更，请重新提炼。";
        return;
      }
      for (let name of ["title", "body", "kind"])
        form.elements[name].value = proposal[name];
      form.elements.body.dispatchEvent(new Event("input", { bubbles: true }));
      target.innerHTML =
        '<button type="button" id="undoAI" class="action">撤销填入</button>';
      $("#undoAI").onclick = () => {
        for (let [key, val] of before) form.elements[key].value = val;
        form.elements.body.dispatchEvent(new Event("input", { bubbles: true }));
        target.replaceChildren();
      };
    };
  } catch (e) {
    target.textContent = e.message;
  } finally {
    button.disabled = false;
    button.textContent = "提炼建议";
  }
}

// Private archival documents have separate, explicit search. They are never graph nodes.
const archiveLanes = {
  library: "资料",
  review: "待核",
  prior: "旧版",
  asset: "附件",
  pointer: "来源存根",
  memory: "生效记忆",
  duplicate: "重复来源",
};
function archiveTotal() {
  return Object.values(store.library || {}).reduce((sum, n) => sum + n, 0);
}
const safeRefText = (text) =>
  esc(
    text
      .replace(/\/〔已遮蔽 •{8} recall-key:\/\/([a-f0-9]{8})[a-f0-9]{24}〕/g, "/〔路径含已知凭据 #$1〕")
      .replace(/recall-key:\/\/([a-f0-9]{8})[a-f0-9]{24}/g, "加密引用 #$1"),
  );
const docStamp = (r) =>
  `<div class="docstamp"><span>${esc(r.source_date)}</span><span>${esc(r.category)}</span>${r.topic ? `<span class="libpath">${esc(r.topic)} / ${esc(r.subtopic)}</span>` : ""}${r.lane === "library" ? "" : `<span class="lane">${esc(archiveLanes[r.lane])}</span>`}${r.has_reference ? `<span class="has-key">${I("KeyRound")}密钥引用</span>` : ""}</div>`;
function sourceCard(r) {
  return `<div class="origin"><b>${I("FolderOpen")}${r.hosts.map(esc).join(" · ")}</b>
   <code>${esc(r.uri)}</code><small>${esc([r.source_date, ...r.flags].join(" · "))}</small></div>`;
}
async function showSources(noteId) {
  const auth = token;
  try {
    const data = await api("studio/provenance/" + noteId);
    if (auth !== token) return;
    popup(
      "原始来源",
      `<div class="library-doc"><p class="description">${esc(noteFor(noteId)?.title)} · 仅显示来源信息。正文与版本可在记忆详情中查阅。</p>${data.items.map(sourceCard).join("") || "<p>未关联历史资料。</p>"}</div>`,
    );
  } catch (e) {
    notice(e.message);
  }
}
function libraryDialog(initial = {}) {
  const empty = {
    query: "",
    category: "",
    topic: "",
    subtopic: "",
    lane: "",
    month: "",
    day: "",
    sealed: false,
    page: 0,
    limit: 8,
  };
  let state = { ...empty, ...initial };
  const number = (n) => n.toLocaleString("zh-CN");
  const sum = (dict) => Object.values(dict).reduce((a, b) => a + b, 0);
  const divider = (name) => `<div class="libdivider" role="separator" tabindex="0"
    aria-label="调整${name}栏宽度" aria-orientation="vertical" title="拖动调整栏宽，双击还原"></div>`;
  workspace.mount(
    "library",
    "资料库",
    `<section class="libroot">
      <form id="libsearch">
        <div class="libtoolbar">
          <div class="libintro"><h2>资料库</h2><small>${number(archiveTotal())} 条 · 只读</small></div>
          <div class="libquery">
            <button class="icon" type="submit" aria-label="检索" title="检索">${I("Search")}</button>
            <input type="search" name="query" aria-label="资料关键词" maxlength="2000" autocomplete="off" placeholder="搜索资料标题或正文" value="${esc(state.query)}">
          </div>
          <button type="button" class="libfilterbtn" aria-expanded="false" aria-controls="libfilters">${I("SlidersHorizontal")}筛选<span></span></button>
          ${window.recallImages ? action("图片检索", "images", "Photo", "action") : ""}
        </div>
        <div class="libline libmobile">
          <select name="topic" aria-label="主题"></select><select name="subtopic" aria-label="子类"></select>
        </div>
        <div class="libline" id="libfilters" hidden>
          <select name="category" aria-label="资料分类"></select>
          <select name="lane" aria-label="资料状态"></select>
          <select name="month" aria-label="来源月份"></select>
          <select name="day" aria-label="来源日期"></select>
          <button type="button" class="keyfilter" aria-pressed="${state.sealed}">${I("KeyRound")}密钥引用</button>
          <button type="button" class="libclear">${I("RotateCcw")}重置筛选</button>
        </div>
      </form>
      <p class="err" role="alert"></p>
      <div class="libbrowser">
        <div class="liblayout">
          <section class="libpane" id="libtopics">
            <div class="libcaption">主题<small></small></div>
            <nav class="libtopics liblist" aria-label="主题目录"></nav>
          </section>
          ${divider("主题")}
          <section class="libpane" id="libchildren">
            <div class="libcaption">子类<small></small></div>
            <nav class="libchildren liblist" aria-label="细分主题"></nav>
          </section>
          ${divider("子类")}
          <section class="libpane" id="libresults">
            <div class="libcaption pagectrl"><span>资料</span><small role="status"></small>
              <div class="row">
                <button class="icon" aria-label="上一页" disabled>${I("ChevronLeft")}</button>
                <small></small>
                <button class="icon" aria-label="下一页" disabled>${I("ChevronRight")}</button>
              </div>
            </div>
            <div class="libdocs liblist" role="group" aria-label="资料列表"></div>
          </section>
          ${divider("资料")}
          <section class="libpane" id="libpreview" aria-label="资料预览" hidden>
            <div class="libcaption">预览
              <button class="icon" aria-label="放大阅读" title="放大阅读">${I("Maximize2")}</button>
              <button class="icon" aria-label="关闭预览" title="关闭预览 (Esc)">${I("X")}</button>
            </div>
            <div class="libreader" tabindex="0"></div>
          </section>
        </div>
        <nav class="libtrail" aria-label="资料路径"></nav>
      </div>
    </section>`,
    true,
  );

  const root = $(".libroot"),
    layout = $(".liblayout"),
    form = $("#libsearch"),
    fields = form.elements;
  const topics = $(".libtopics"),
    children = $(".libchildren"),
    docs = $(".libdocs");
  const preview = $("#libpreview"),
    reader = $(".libreader"),
    trail = $(".libtrail");
  const [expand, close] = preview.querySelectorAll("button");
  const [prev, next] = $(".pagectrl").querySelectorAll("button");
  const filters = $("#libfilters"),
    filterBtn = $(".libfilterbtn"),
    toggle = $(".keyfilter");
  const auth = token,
    owner = store.user,
    project = store.project;
  const live = () =>
    root.isConnected && token === auth && store?.user === owner && store?.project === project;
  let tick = 0,
    reading = 0,
    items = [],
    selection = null,
    documentData = null;
  let firstClick = null,
    expandRequest = 0;
  const focusItem = (button) => {
    if (!button) return;
    button.focus({ preventScroll: true });
    button.scrollIntoView({ block: "nearest", inline: "nearest" });
  };
  function options(key, all, values, label = (k) => k) {
    const field = fields[key];
    field.replaceChildren(new Option(all, ""));
    const keys = Object.keys(values);
    if (key === "month" || key === "day") keys.sort((a, b) => b.localeCompare(a));
    if (state[key] && !keys.includes(state[key])) keys.unshift(state[key]);
    for (const k of keys) field.add(new Option(`${label(k)}（${values[k] || 0}）`, k));
    field.value = state[key];
  }
  function folder(name, count, selected, parent = "") {
    return `<button type="button" data-pick="${esc(name)}" data-parent="${esc(parent)}"
      aria-pressed="${selected}" tabindex="${selected ? 0 : -1}">
      ${I(!name ? "Layers" : selected ? "FolderOpen" : "Folder")}
      <span title="${esc(name)}">${esc(name || (parent ? "全部子类" : "全部主题"))}</span>
      <small>${number(count)}</small>${I("ChevronRight")}</button>`;
  }
  function facets({ tree = {}, lanes = {}, months = {}, days = {} } = {}) {
    const roots = Object.fromEntries(
      Object.entries(tree)
        .map(([k, v]) => [k, sum(v)])
        .sort((a, b) => b[1] - a[1]),
    );
    const sub = tree[state.topic] || {};
    const active = document.activeElement.closest(".libtopics, .libchildren");
    if (state.topic) roots[state.topic] ??= 0;
    if (state.subtopic) sub[state.subtopic] ??= 0;
    $("#libtopics small").textContent = Object.keys(roots).length;
    topics.innerHTML =
      folder("", sum(roots), !state.topic) +
      Object.entries(roots)
        .map(([k, n]) => folder(k, n, state.topic === k))
        .join("");
    // From the root, keep matching child names in separate parent groups.
    const parents = state.topic ? [state.topic] : Object.keys(roots);
    $("#libchildren small").textContent = parents.reduce(
      (n, p) => n + Object.keys(tree[p] || {}).length,
      0,
    );
    children.innerHTML =
      (state.topic ? folder("", sum(sub), !state.subtopic, state.topic) : "") +
      parents
        .map(
          (parent) =>
            (state.topic ? "" : `<div class="libgroup">${esc(parent)}</div>`) +
            Object.entries(tree[parent] || sub)
              .map(([k, n]) => folder(k, n, k === state.subtopic, parent))
              .join(""),
        )
        .join("");
    if (!state.topic && children.querySelector("button")) children.querySelector("button").tabIndex = 0;
    if (!children.childElementCount) children.innerHTML = '<p class="muted">暂无子类</p>';
    if (active) focusItem(active.querySelector('[tabindex="0"]'));
    options("topic", "全部主题", roots);
    options("subtopic", "全部子类", sub);
    fields.subtopic.disabled = !state.topic;
    options("lane", "全部状态", lanes, (k) => archiveLanes[k]);
    options("month", "全部月份", months, (k) =>
      k === "undated" ? "日期未知" : k.replace("-", " 年 ") + " 月",
    );
    options("day", "全部日期", days, (k) => k.slice(-2) + " 日");
    fields.day.disabled = !state.month || state.month === "undated";
  }
  function path() {
    const item = selection && items[selection.dataset.src];
    const parent = item?.topic || state.topic,
      child = item?.subtopic || state.subtopic;
    const crumb = (key, icon, text) => `<button data-level="${key}">${I(icon)}${esc(text)}</button>`;
    trail.innerHTML = [
      crumb("root", "Files", "资料库"),
      parent && crumb("topic", "Folder", parent),
      child && crumb("subtopic", "Folder", child),
      item && `<span>${I("FileText")}<b>${safeRefText(item.title)}</b></span>`,
    ]
      .filter(Boolean)
      .join(I("ChevronRight"));
    trail.onclick = (e) => {
      const button = e.target.closest("button");
      if (!button) return;
      const level = button.dataset.level;
      const topic = level === "root" ? "" : parent;
      const subtopic = level === "subtopic" ? child : "";
      if (topic === state.topic && subtopic === state.subtopic) return dismiss(true);
      state.topic = topic;
      choose("subtopic", subtopic);
    };
  }
  function choose(key, value) {
    if (key === "topic") state.subtopic = "";
    if (key === "month") state.day = "";
    state[key] = value;
    go();
  }
  function clear(sealed) {
    state = { ...empty, sealed };
    fields.query.value = "";
    toggle.setAttribute("aria-pressed", String(sealed));
    options("category", "全部原分类", store.library || {});
    go();
  }
  function dismiss(restoreFocus = false) {
    ++reading;
    const selected = selection;
    preview.hidden = true;
    reader.replaceChildren();
    documentData = selection = null;
    selected?.setAttribute("aria-pressed", "false");
    if (restoreFocus) {
      path();
      focusItem(selected);
    }
  }
  function openFull() {
    if (!live() || !documentData || modal.open) return;
    popup(
      "资料详情",
      `<button class="action libback">${I("ArrowLeft")}返回结果</button>
      <article class="library-doc"></article>`,
    );
    modal.querySelector(".libback").onclick = () => modal.close();
    renderLibraryDoc(modal.querySelector("article"), documentData, live);
    if (preview.hidden) modal.addEventListener("close", () => dismiss(), { once: true });
  }
  async function read(button, full = false) {
    const compact = matchMedia("(max-width:760px)").matches;
    if (button === selection && documentData && (compact || !preview.hidden)) {
      if (full || compact) openFull();
      return;
    }
    const seq = ++reading;
    const current = () => seq === reading && live();
    const item = items[button.dataset.src];
    documentData = null;
    selection?.setAttribute("aria-pressed", "false");
    selection = button;
    for (const b of docs.querySelectorAll("button")) b.tabIndex = b === button ? 0 : -1;
    button.setAttribute("aria-pressed", "true");
    path();
    preview.hidden = compact;
    if (compact) reader.replaceChildren();
    else {
      expand.disabled = true;
      reader.innerHTML = '<p role="status" class="muted">正在读取…</p>';
      button.scrollIntoView({ block: "nearest", inline: "nearest" });
      preview.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
    try {
      const doc = await api("studio/library/" + item.id, null, "GET", current);
      if (!current() || !doc) return;
      documentData = doc;
      if (compact) return openFull();
      expand.disabled = false;
      reader.innerHTML = '<article class="library-doc"></article>';
      renderLibraryDoc(reader.firstElementChild, doc, live);
      reader.scrollTop = 0;
      if (full || seq === expandRequest) openFull();
    } catch (e) {
      if (!current()) return;
      if (compact) notice(e.message);
      else reader.textContent = e.message;
    }
  }
  const go = async (page = 0, selectEdge = "") => {
    const seq = ++tick;
    const current = () => seq === tick && live();
    const changed = state.topic !== children.dataset.topic;
    state = { ...state, page, query: fields.query.value.trim() };
    dismiss();
    path();
    const count = [state.category, state.lane, state.month, state.day, state.sealed].filter(Boolean).length;
    filterBtn.querySelector("span").textContent = count || "";
    root.querySelector(".err").textContent = "";
    prev.disabled = next.disabled = true;
    $(".pagectrl .row small").textContent = "";
    $(".pagectrl > small").textContent = "查阅中…";
    docs.replaceChildren();
    docs.scrollTop = 0;
    try {
      const data = await api("studio/library", state, "POST", current);
      if (!current() || !data) return;
      if (changed) children.scrollTop = 0;
      children.dataset.topic = state.topic;
      facets(data.facets);
      items = data.items;
      const pages = Math.max(1, Math.ceil(data.total / data.limit));
      $(".pagectrl > small").textContent = number(data.total) + " 条结果";
      $(".pagectrl .row small").textContent = `${page + 1} / ${pages}`;
      prev.disabled = !page;
      next.disabled = page + 1 >= pages;
      docs.innerHTML =
        items
          .map(
            (r, i) => `<button class="docitem" type="button" data-src="${i}"
          aria-pressed="false" tabindex="${i ? -1 : 0}" title="${safeRefText(r.title)}">
          ${I("FileText")}<span class="libdocinfo">
            <strong>${safeRefText(r.title)}</strong>
            <span class="libmeta">${r.has_reference ? `<span class="has-key" title="密钥引用">${I("KeyRound")}</span>` : ""}
              <time>${esc(r.source_date)}</time><span class="libcategory">${esc(r.lane !== "library" ? archiveLanes[r.lane] : state.subtopic ? r.category : r.subtopic)}</span>
              <span class="docexcerpt">${safeRefText(r.excerpt) || "仅保留来源信息"}</span></span>
          </span>${I("ChevronRight")}</button>`,
          )
          .join("") ||
        `<div class="libempty">${I(state.sealed ? "LockKeyhole" : "Files")}<b>${state.sealed ? "没有匹配的密钥引用" : "没有匹配的资料"}</b>
          <p class="description">试试其他关键词或切换分类。</p><button class="action">清除全部条件</button></div>`;
      const reset = docs.querySelector(".libempty button");
      if (reset) reset.onclick = () => clear(false);
      if (selectEdge && items.length && document.activeElement === document.body) {
        const edge = selectEdge === "first" ? docs.firstElementChild : docs.lastElementChild;
        focusItem(edge);
        read(edge);
      }
    } catch (e) {
      if (!current()) return;
      $(".pagectrl > small").textContent = "查阅失败";
      root.querySelector(".err").textContent = e.message;
    }
  };
  // Opening the preview can put the second click over another pane.
  const repeated = (e) => e.detail === 2 && selection && firstClick === selection;
  layout.addEventListener(
    "mousedown",
    (e) => {
      if (e.detail === 1) firstClick = e.target.closest(".docitem");
      else if (repeated(e)) e.preventDefault();
    },
    true,
  );
  layout.addEventListener(
    "click",
    (e) => {
      if (!repeated(e)) return;
      e.stopPropagation();
      if (documentData) openFull();
      else expandRequest = reading;
    },
    true,
  );
  for (const list of [topics, children, docs]) {
    list.onclick = (e) => {
      const button = e.target.closest("[data-pick], .docitem");
      if (!button) return;
      if (list === docs) return read(button);
      const { pick, parent } = button.dataset;
      if (list === topics) return choose("topic", pick);
      state.topic = parent;
      choose("subtopic", pick);
    };
    list.onkeydown = (e) => {
      const button = e.target.closest("[data-pick], .docitem");
      if (!button || e.altKey || e.metaKey || e.ctrlKey) return;
      const rows = [...list.querySelectorAll("button")],
        i = rows.indexOf(button);
      if (["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) {
        e.preventDefault();
        const target = rows[{ ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: rows.length - 1 }[e.key]];
        if (target && target !== button) {
          focusItem(target);
          target.click();
        } else if (list === docs && !e.repeat) {
          if (e.key === "ArrowDown" && !next.disabled) go(state.page + 1, "first");
          if (e.key === "ArrowUp" && !prev.disabled) go(state.page - 1, "last");
        }
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        if (list === docs && !preview.hidden) return dismiss(true);
        const parent = list === docs ? children : topics;
        focusItem(parent.querySelector('[tabindex="0"]'));
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        if (list === docs) {
          if (selection !== button || preview.hidden) read(button);
          else focusItem(reader);
        } else if (list === children && !state.topic) {
          button.click();
        } else {
          const nextList = list === topics ? children : docs;
          focusItem(nextList.querySelector('[tabindex="0"]'));
        }
      } else if (list === docs && (e.key === "Enter" || e.key === " ")) {
        e.preventDefault();
        if (!e.repeat) read(button, true);
      }
    };
  }
  root.onkeydown = (e) => {
    if (e.key === "Escape" && !preview.hidden) {
      e.preventDefault();
      dismiss(true);
    } else if (e.key === "ArrowLeft" && e.target === reader) {
      e.preventDefault();
      focusItem(selection);
    }
  };
  close.onclick = () => dismiss(true);
  expand.onclick = openFull;
  prev.onclick = () => go(state.page - 1);
  next.onclick = () => go(state.page + 1);
  filterBtn.onclick = () => {
    filters.hidden = !filters.hidden;
    filterBtn.setAttribute("aria-expanded", String(!filters.hidden));
  };
  task("#libsearch", () => go());
  fields.query.addEventListener("search", () => {
    if (!fields.query.value && state.query) go();
  });
  options("category", "全部原分类", store.library || {});
  for (const field of form.querySelectorAll("select"))
    field.onchange = () => choose(field.name, field.value);
  toggle.onclick = () => {
    if (!state.sealed) return clear(true);
    state.sealed = false;
    toggle.setAttribute("aria-pressed", "false");
    go();
  };
  $(".libclear").onclick = () => clear(false);
  // A smaller window or opening the filter bar must not lose the selected path.
  const sizes = new ResizeObserver((entries) => {
    if (!live()) return sizes.disconnect();
    for (const { target: pane } of entries) {
      const handle = pane.nextElementSibling;
      if (!handle?.offsetWidth) continue;
      handle.setAttribute("aria-valuenow", pane.offsetWidth);
      const row = pane.querySelector('button[aria-pressed="true"]');
      if (!row) continue;
      const list = row.parentElement;
      const { top, bottom } = row.getBoundingClientRect();
      const box = list.getBoundingClientRect();
      if (top < box.top) list.scrollTop += top - box.top - 6;
      else if (bottom > box.bottom) list.scrollTop += bottom - box.bottom + 6;
    }
  });
  for (const handle of layout.querySelectorAll(".libdivider")) {
    libraryDivider(handle);
    sizes.observe(handle.previousElementSibling);
  }
  go(state.page);
}

function libraryDivider(handle) {
  const pane = handle.previousElementSibling;
  const isDocs = pane.id === "libresults";
  const min = isDocs ? 248 : 158,
    max = isDocs ? 620 : 360;
  let start;
  function resize(width) {
    if (width) pane.style.setProperty("--column", `${Math.max(min, Math.min(max, width))}px`);
    else pane.style.removeProperty("--column");
  }
  handle.setAttribute("aria-controls", pane.id);
  handle.setAttribute("aria-valuemin", min);
  handle.setAttribute("aria-valuemax", max);
  handle.onpointerdown = (e) => {
    if (e.button !== 0) return;
    start = { x: e.clientX, width: pane.offsetWidth };
    handle.setPointerCapture(e.pointerId);
  };
  handle.onpointermove = (e) => {
    if (handle.hasPointerCapture(e.pointerId)) resize(start.width + e.clientX - start.x);
  };
  handle.ondblclick = () => resize();
  handle.onkeydown = (e) => {
    if (!["ArrowLeft", "ArrowRight", "Enter"].includes(e.key)) return;
    e.preventDefault();
    if (e.key === "Enter") resize();
    else resize(pane.offsetWidth + (e.key === "ArrowLeft" ? -16 : 16));
  };
}

function refSection(ref, i) {
  return `<div class="refbox"><div class="line">${I("LockKeyhole")}<b>${ref.locked ? "已隔离 · 暂停调用" : "独立加密 · 仅本机调用"}</b></div>
 <code>#${esc(ref.ref.slice(-32, -24))} · ${esc(ref.file)}</code>
 ${ref.locked ? "<small>归属待核，不能绑定调用程序。</small>" : `<div class="refactions"><button class="action" data-keyindex="${i}" data-field="file">${I("Files")}复制文件路径</button><button data-keyindex="${i}" data-field="ref">复制引用</button></div>`}
 </div>`;
}
function renderLibraryDoc(article, doc, live) {
  const auth = token,
    refs = doc.references || [];
  article.innerHTML = `  ${docStamp(doc)}<h3>${safeRefText(doc.title)}</h3>
  ${
    refs.length
      ? `<section>${refs.map(refSection).join("")}<small class="copyack" role="status"></small>
  ${
    refs.some((r) => !r.locked)
      ? `<details class="refhelp"><summary>如何直接引用</summary>
  <p>路径指向 EternityX 服务器上的加密文件。首次使用时，在 EternityX 服务器终端将这份引用绑定到可信程序。以后可重复调用，程序从临时只读文件接收原值。</p>
  <code>~/Recall/bin/recall-key run 文件路径 -- /程序绝对路径 --key-file '{keyfile}'</code>
  <p>首次绑定时将 run 换成 allow。请按实际程序调整参数，保留独立的 {keyfile}。凭据有效性未经外部验证。</p></details>`
      : ""
  }</section>`
      : ""
  }
  <p class="bodycopy">${safeRefText(doc.body) || (doc.lane === "asset" ? "附件存放在本机，仅供核对。" : "此项仅保存来源和处理原因。")}</p>
  ${doc.lane === "asset" ? '<button class="action" class="libdownload">下载原始附件</button>' : ""}
  ${sourceCard(doc)}`;
  const ack = article.querySelector(".copyack");
  for (const button of article.querySelectorAll("[data-keyindex]")) {
    button.onclick = async () => {
      const ref = refs[Number(button.dataset.keyindex)];
      if (!live() || !ref || ref.locked) return;
      const file = button.dataset.field === "file";
      const value = file ? ref.file : ref.ref;
      try {
        await navigator.clipboard.writeText(value);
        ack.textContent = "已复制" + (file ? "文件路径" : "引用") + "，不含密钥原值。";
      } catch {
        ack.textContent = "可手动复制以下引用：" + value;
      }
    };
  }
  const download = article.querySelector(".libdownload");
  if (!download) return;
  download.onclick = async () => {
    if (!live()) return;
    download.disabled = true;
    try {
      const response = await fetch(studioPath("studio/library/" + doc.id + "/attachment"), {
        headers: sessionHeaders(auth),
        credentials: webStudio ? "same-origin" : "omit",
        redirect: "error",
        signal: AbortSignal.timeout(12000),
      });
      const type = response.headers.get("Content-Type");
      if (!response.ok || !["image/jpeg", "image/png"].includes(type)) throw Error("无权读取附件");
      const blob = await response.blob();
      if (!download.isConnected || !live()) return;
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "recall-" + doc.id + (type === "image/jpeg" ? ".jpg" : ".png");
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    } catch {
      if (download.isConnected && live()) notice("附件下载失败");
    } finally {
      download.disabled = false;
    }
  };
}
