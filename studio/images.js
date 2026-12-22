"use strict";
(() => {
  const maxBytes = 650 * 1024;
  const editNotice =
    "保存会替换当前描述，清除旧的识别文字和推断标签，保留本地颜色标签，并关闭私人客户端检索。";
  const statuses = {
    local: "已建本地索引",
    pending: "识别中",
    ready: "已识别",
    partial: "部分识别",
    failed: "识别失败",
  };
  const origins = { manual: "手动描述", ov: "OV 旧摘要", cloud: "云端识别", local: "本地图片" };
  const origin = (x) => (Object.hasOwn(origins, x.origin) ? origins[x.origin] : origins.local);
  const labels = {
    ocr: "图中文字",
    title: "标题",
    caption: "描述",
    labels: "标签",
    visual: "画面",
    image: "图片",
    vlm: "视觉语义",
    text: "文字",
    similar: "相似图片",
  };
  const label = (k) => esc(Object.hasOwn(labels, k) ? labels[k] : k);
  const array = (x) => (Array.isArray(x) ? x : []);
  const validId = (x) => typeof x === "string" && /^[a-f0-9]{32}$/.test(x);
  function src(data, mime = "image/jpeg") {
    return ["image/jpeg", "image/png"].includes(mime) &&
      typeof data === "string" &&
      data.length &&
      /^[A-Za-z0-9+/]+={0,2}$/.test(data)
      ? "data:" + mime + ";base64," + data
      : "";
  }
  // Bound decoded dimensions before creating a bitmap, including small, highly compressed files.
  function dimensions(v, type) {
    if (
      type === "image/png" &&
      v.getUint32(0) === 0x89504e47 &&
      v.getUint32(4) === 0x0d0a1a0a &&
      v.getUint32(12) === 0x49484452
    )
      return [v.getUint32(16), v.getUint32(20)];
    if (type === "image/jpeg" && v.getUint16(0) === 0xffd8) {
      let i = 2;
      while (i + 4 < v.byteLength && v.getUint8(i++) === 255) {
        while (v.getUint8(i) === 255) i++;
        const m = v.getUint8(i++),
          size = v.getUint16(i);
        if (size < 2 || m === 0xda || m === 0xd9) break;
        if ([192, 193, 194].includes(m)) return [v.getUint16(i + 5), v.getUint16(i + 3)];
        i += size;
      }
    }
    throw new Error();
  }
  class PhotoError extends Error {}
  async function prepare(file, live) {
    if (!file || !["image/png", "image/jpeg"].includes(file.type))
      throw new PhotoError("请选择一张 PNG 或 JPEG 图片。");
    const large = "照片过大，请先缩小到 20 MiB、5000 万像素和单边 16000 像素以内。";
    if (file.size > 20 * 1024 * 1024) throw new PhotoError(large);
    const [w, h] = dimensions(new DataView(await file.slice(0, 1024 * 1024).arrayBuffer()), file.type);
    if (!w || !h || w * h > 50000000 || Math.max(w, h) > 16000) throw new PhotoError(large);
    if (!live()) return;
    const bitmap = await createImageBitmap(file);
    const canvas = document.createElement("canvas");
    try {
      if (!live()) return;
      const compressed = file.size > maxBytes || Math.max(w, h) > 4096;
      let scale = Math.min(1, 4096 / Math.max(bitmap.width, bitmap.height));
      const ctx = canvas.getContext("2d");
      for (let i = 0; i < 10; i++) {
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        const mime = file.type === "image/png" && i === 0 ? "image/png" : "image/jpeg";
        if (mime === "image/jpeg") {
          ctx.fillStyle = "#fff";
          ctx.fillRect(0, 0, canvas.width, canvas.height);
        }
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        const blob = await new Promise((resolve) => canvas.toBlob(resolve, mime, i < 2 ? 0.9 : 0.8));
        if (!live()) return;
        if (!blob) throw new Error();
        if (blob.size <= maxBytes) {
          const data = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = reject;
            reader.readAsDataURL(blob);
          });
          return {
            data,
            summary:
              (compressed || i ? "已压缩 · " : "") +
              canvas.width +
              " × " +
              canvas.height +
              " · " +
              Math.ceil(blob.size / 1024) +
              " KiB",
          };
        }
        if (mime === "image/jpeg") scale *= Math.min(0.85, Math.sqrt(maxBytes / blob.size) * 0.95);
      }
      throw new PhotoError("无法压缩到 650 KiB 以内，请改用更小的图片。");
    } finally {
      bitmap.close();
      canvas.width = canvas.height = 0;
    }
  }
  window.recallImages = function () {
    if (!store || !token) return;
    const identity = token,
      { project, user } = store;
    const button = (cmd, text, icon = "", style = "") =>
      `<button type="button" data-photo="${cmd}" class="${style}" aria-label="${text}" title="${text}">${icon ? I(icon) : ""}<span>${text}</span></button>`;
    workspace.mount("images",
      "图片检索",
      `<div id="images" role="region" aria-label="图片检索">
 <div class="ph-top"><h2>${I("Photo")}图片库</h2><strong id="phReview" hidden>归属待核</strong><small>${esc(project)} · ${esc(user)}</small>${button("upload", "上传图片", "Plus", "primary")}<button data-cmd="route home" aria-label="返回总览">${I("X")}</button></div>
 <form id="phSearch"><label>${I("Search")}<input type="search" aria-label="图片关键词" maxlength="200" autocomplete="off" placeholder="画面或图中文字"></label>${button("pick", "以图搜图", "Photo")}<button class="primary">搜索</button></form>
 <input hidden id="phFile" type="file" accept="image/jpeg,image/png">
 <div id="phStage"></div>
 <div class="ph-status"><span id="phStatus" role="status"></span>${button("cancel", "取消")}</div>
 <div id="phResults" tabindex="-1"></div>
 <div class="ph-drop">松开后预览图片</div></div>`, true,
    );
    const root = $("#images"),
      find = (s) => root.querySelector(s),
      out = find("#phResults"),
      stage = find("#phStage"),
      form = find("form"),
      query = find('[type="search"]'),
      file = find("#phFile"),
      status = find("#phStatus"),
      cancel = find('[data-photo="cancel"]');
    const upload = find('[data-photo="upload"]');
    upload.hidden = true;
    let review = null,
      engine = {},
      epoch = 0,
      controller,
      timer,
      dead = false,
      busy = "",
      selection,
      mode = "pick",
      detail,
      collection,
      request = { op: "list", offset: 0, limit: 24 },
      scroll = 0,
      focusId = "",
      polls = 0;
    const live = (n = epoch) =>
      !dead &&
      n === epoch &&
      root.isConnected &&
      identity === token &&
      project === store?.project &&
      user === store?.user;
    function stop() {
      ++epoch;
      clearTimeout(timer);
      controller?.abort();
      controller = null;
      busy = "";
      cancel.hidden = true;
    }
    function cleanup() {
      if (dead) return;
      dead = true;
      stop();
      observer.disconnect();
      window.removeEventListener("pagehide", cleanup);
      selection = collection = request = detail = null;
      file.value = query.value = "";
      root.replaceChildren();
    }
    const observer = new MutationObserver(() => {
      if (!live()) cleanup();
    });
    observer.observe($("#app"), {childList:true, subtree:true});
    window.addEventListener("pagehide", cleanup);
    function tell(text = "", error = false) {
      status.textContent = text;
      status.classList.toggle("ph-warn", error);
    }
    function failure(e) {
      if (e instanceof PhotoError) return e.message;
      if (e.status === 403) return "请检查当前空间的私人访问权限。";
      if (e.status === 404 || e.status === 405) return "当前服务不支持图片库，或图片已移除。";
      if (e.status === 413) return "图片过大，请缩小后再试。";
      if (e.status === 409) return "图片状态已变化，请刷新后核对。";
      if (e.status === 422 || e.status === 400) return "无法处理，请检查图片格式、标题或搜索内容。";
      if (e.status === 429) return "请求过于频繁，请稍后再试。";
      if (e.status === 504 || e.name === "AbortError")
        return "等待超时，请刷新核对。已提交的识别可能仍在进行，系统不会自动重发。";
      return "未能确认处理结果，请刷新核对。";
    }
    function pending() {
      clearTimeout(timer);
      if (busy || !live() || polls >= 40) return;
      if (
        detail?.status === "pending" ||
        (!detail && collection?.items.some((x) => x.status === "pending"))
      ) {
        timer = setTimeout(() => {
          if (!live() || busy) return;
          polls++;
          // Never replay a search containing a private reference picture.
          const target = detail || collection.items.find((x) => x.status === "pending");
          if (target) run({ op: "get", id: target.id }, true);
        }, 3000);
      }
    }
    const writes = new Set(["analyze", "edit", "upload", "access", "retry", "delete", "question"]);
    async function run(body, quiet = false) {
      if (!live() || writes.has(busy)) return;
      stop();
      if (!quiet) polls = 0;
      const n = epoch;
      busy = body.op;
      controller = new AbortController();
      const current = controller;
      const timeout = setTimeout(() => current.abort(), busy === "question" ? 80000 : 45000);
      cancel.hidden = quiet || (writes.has(busy) && !["upload", "question"].includes(busy));
      if (!quiet)
        tell(
          {
            search: "正在本地检索…",
            upload: "正在上传…",
            question: "正在用 Flash 查看这张图…",
            delete: "正在删除…",
            similar: "正在查找相似图片…",
          }[busy] || "正在读取…",
        );
      try {
        if (writes.has(body.op) && body.id === detail?.id && Number.isInteger(detail?.version))
          body = { ...body, version: detail.version };
        const result = await api("studio/images", body, "POST", () => live(n), controller.signal);
        if (!live(n)) return;
        if (["list", "similar", "search"].includes(body.op)) {
          if (!Array.isArray(result?.items) || !result.items.every((x) => validId(x.id)))
            throw new Error();
          if (typeof result.review === "boolean") {
            review = result.review === true;
            upload.hidden = review;
            find("#phReview").hidden = !review;
          }
          if (result.engine) engine = result.engine;
          collection = result;
          request = body;
          detail = null;
          if (!quiet) scroll = 0;
          grid(quiet);
        } else if (body.op === "question") {
          if (!detail || result.id !== detail.id) throw new Error();
          if (result.protected) {
            busy = "";
            await run({ op: "get", id: detail.id });
            if (live(n + 1)) tell("回答可能含有敏感信息，已停止展示并关闭客户端检索。", true);
            return;
          }
          const box = find("#phAnswer");
          if (!box || (!result.answer && !result.diagnostic)) throw new Error();
          box.hidden = false;
          box.querySelector("strong").textContent = body.question;
          box.querySelector("p").textContent = result.diagnostic || result.answer;
          box.querySelector("small").textContent =
            (result.model || "Flash") +
            " · " +
            (result.usage
              ? `输入 ${result.usage.input_tokens} · 输出 ${result.usage.output_tokens} · 共 ${result.usage.total_tokens} Token`
              : "用量待确认") +
            (result.answer ? " · 请核对原图" : "");
          box.scrollIntoView({ block: "nearest" });
        } else if (body.op === "delete") {
          if (result?.ok !== true) throw new Error();
          const legacy = review || detail.legacy;
          reset();
          busy = "";
          await run(request);
          if (live(n + 1) && collection) tell(legacy ? "已移除索引，历史原件仍保留。" : "已删除图片。");
          return;
        } else {
          const item = result?.item;
          if (!validId(item?.id) || (body.id && item.id !== body.id)) throw new Error();
          if (body.op !== "get") {
            if (body.op === "upload") {
              reset();
              focusId = item.id;
            }
            if (collection)
              collection.items = collection.items.map((x) => (x.id === item.id ? item : x));
            // Disable the previous revision while the server returns the new full detail.
            detail = null;
            out.innerHTML = button("reset", "返回图片库", "ArrowLeft");
            busy = "";
            await run({ op: "get", id: item.id });
            if (live(n + 1) && detail?.id === item.id)
              tell(
                {
                  upload: result.duplicate
                    ? "图片已存在，保留原有内容和权限。"
                    : "已保存到 EternityX 服务器，不会自动发送到云端。",
                  analyze: "已提交云端识别。",
                  edit: "已保存到本机，客户端检索已关闭。",
                  access: "检索权限已更新。",
                  retry: "已重新提交识别。",
                }[body.op],
              );
            return;
          }
          const url = result.mime && src(result.image, result.mime);

          if (collection) collection.items = collection.items.map((x) => (x.id === item.id ? item : x));
          if (quiet && !detail) grid(true);
          else showDetail(item, url, quiet);
        }
        if (!quiet) tell();
        else if (detail && detail.status !== "pending") tell("识别状态已更新，请核对结果。");
      } catch (e) {
        if (!live(n)) return;
        if (e.status === 403 || e.status === 409 || e.status === 404) {
          reset();
          upload.hidden = true;
          review = null;
          engine = {};
        }
        tell(
          body.op === "question" && e.status === 400
            ? "请修改问题，避免个人信息、密钥、链接或敏感内容。"
            : failure(e),
          true,
        );
        if (!collection && !detail) out.innerHTML = button("reset", "重新读取", "RotateCcw");
      } finally {
        clearTimeout(timeout);
        if (live(n)) {
          busy = "";
          cancel.hidden = true;
          pending();
        }
      }
    }
    function reset() {
      stage.hidden = false;
      selection = null;
      stage.replaceChildren();
      query.value = file.value = "";
      request = { op: "list", offset: 0, limit: 24 };
      detail = collection = null;
      scroll = 0;
      form.hidden = false;
      out.replaceChildren();
    }
    function grid(quiet = false) {
      const { items, total } = collection;
      const active = quiet ? document.activeElement?.closest("[data-img]")?.dataset.img : focusId;
      const top = quiet ? out.scrollTop : scroll;
      form.hidden = !!selection && mode === "upload";
      stage.hidden = false;
      const availability =
        engine.vlm && engine.model
          ? "云端识别需逐次确认 · " + esc(engine.provider) + " · " + esc(engine.model)
          : "云端识别未配置或不可用";
      const title =
        request.op === "similar" ? "相似图片" : request.op === "search" ? "搜索结果" : "全部图片";
      out.innerHTML = `<div class="ph-row"><h3>${title} <small>${items.length} / ${esc(total)}</small></h3>${request.op !== "list" ? button("reset", "全部图片", "ArrowLeft") : button("refresh", "刷新", "RotateCcw")}</div>
  <p class="ph-meta">${availability}<br>文字和参考图仅在 EternityX 服务器检索，可拖放或粘贴图片${engine.ready === false ? " · 图片处理工具不可用" : ""}</p>
  ${
    items.length
      ? `<div class="ph-grid">${items
          .map((x) => {
            const thumb = src(x.thumbnail);
            return `<button type="button" data-img="${x.id}"><div class="ph-thumb">${thumb ? `<img loading="lazy" alt="" src="${thumb}">` : I("Photo")}${!["ready", "local"].includes(x.status) ? `<span>${esc(statuses[x.status] || "待确认")}</span>` : ""}</div>
   <strong>${esc(x.title || "未命名图片")}</strong>
   <small>${esc(x.caption || x.ocr || array(x.labels).join(" · ") || "暂无描述")}</small>
   <div class="ph-tags">${x.legacy ? "历史附件 · " : ""}${origin(x)} · ${x.enabled ? "客户端可检索" : "仅自己"}${request.op !== "list" && Number.isFinite(x.score) ? " · 相关度 " + x.score.toFixed(2) : ""}${request.op !== "list" && array(x.matched).length ? " · " + x.matched.map(label).join("、") : ""}</div></button>`;
          })
          .join("")}</div>`
      : `<div class="ph-empty">${I("Photo")}<h3>${request.op === "list" ? "这里还没有图片" : "没有找到匹配的图片"}</h3><p>${request.op === "list" ? (review ? "当前没有归属待核的图片。" : "拖入或粘贴 PNG、JPEG 图片，预览后选择上传或搜索。") : "试试更短的关键词，或换一张参考图。"}</p>${button(request.op === "list" && review === false ? "upload" : "reset", request.op === "list" && review === false ? "选择图片" : "返回图片库")}</div>`
  }
  ${request.op === "list" ? `<div class="ph-row">${request.offset ? button("prev", "上一页", "ChevronLeft") : "<span></span>"}${request.offset + items.length < total && items.length ? button("next", "下一页", "ChevronRight") : ""}</div>` : ""}`;
      out.scrollTop = top;
      if (active) find('[data-img="' + active + '"]')?.focus({ preventScroll: true });
      focusId = "";
    }
    function showDetail(x, url, quiet) {
      const top = quiet ? out.scrollTop : 0;
      const zoom = quiet && find(".ph-original.zoom");
      const active = quiet && document.activeElement?.dataset.photo;
      detail = x;
      form.hidden = stage.hidden = true;
      const locked = x.protected !== false || x.status === "pending";
      const retry = ["partial", "failed"].includes(x.status) || x.origin === "cloud";
      const ready = engine.vlm === true && !!engine.model;
      const time = new Date(x.created);
      const diagnostic = {
        timeout: "识别超时，可稍后重试。",
        unavailable: "云端识别暂不可用。",
        auth: "云端授权未通过，请检查模型配置。",
        rate: "云端请求受限，请稍后再试。",
        mismatch: "返回的模型版本未通过核验。",
        model: "云端识别未能完成。",
        invalid: "识别结果无效。",
        ocr: "未完成文字识别。",
        vlm: "未完成画面识别。",
      };
      out.innerHTML = `<div class="ph-row">${button("back", "返回", "ArrowLeft")}${button("refresh", "刷新", "RotateCcw")}</div>
   <div class="ph-detail"><div class="ph-original${zoom ? " zoom" : ""}">${url ? `<button type="button" data-photo="zoom" aria-label="切换原图尺寸"><img alt="${esc(x.title || "原图")}" src="${url}"></button>` : "原图暂不可用，请刷新后重试。"}</div>
   <section><h3>${esc(x.title || "未命名图片")}</h3>
   <small>${x.legacy ? "历史附件 · " : ""}${esc(x.width)} × ${esc(x.height)} · ${Number.isFinite(+time) ? time.toLocaleDateString("zh-CN") : ""}</small>
   <div class="ph-row"><strong>${x.status === "ready" ? origin(x) : esc(statuses[x.status] || "状态未知")}</strong></div>
   ${x.status === "local" ? "<small>可按标题、颜色和构图检索。填写描述或确认云端识别后，也可按内容查找。</small>" : ""}
   ${!locked && ready ? button(retry ? "retry" : "analyze", retry ? "重新识别" : "云端识别", "Sparkles") : ""}
   <small>${x.protected !== false ? "图片受保护，不能发送至云端识别或开启客户端检索。" : ready ? "仅确认后向 " + esc(engine.provider) + " · " + esc(engine.model) + " 发送去元数据的缩小图，可能产生费用。" : "云端识别不可用，仍可在本机以图搜图。"}</small>
   ${x.diagnostic ? `<p class="ph-warn">${Object.hasOwn(diagnostic, x.diagnostic) ? diagnostic[x.diagnostic] : esc(String(x.diagnostic).slice(0, 120))}</p>` : ""}
   ${x.status === "pending" ? "<p>正在后台识别，可离开后再查看。</p>" : ""}
   ${button("similar", "查找相似图片", "ScanLine", "primary")}
   ${
     !locked && ready && Number.isInteger(x.version)
       ? `
   <form id="phQuestion" autocomplete="off">
     <label>问这张图<input name="question" placeholder="例如，图中哪家店的销量最高？" required maxlength="400" autocomplete="off"></label>
     <small>每次单独确认。仅发送缩小图和问题，问答不写入记忆。</small>
     <button type="submit">向 Flash 提问</button>
     <div id="phAnswer" role="status" hidden><strong></strong><p></p><small></small></div>
   </form>`
       : ""
   }
   ${x.origin === "cloud" ? `<small>云端生成的描述和文字需核对。</small>` : ""}
   ${x.model ? `<small>识别模型 · ${esc(x.model)}</small>` : ""}
   ${x.usage ? `<small>本次识别 · 输入 ${esc(x.usage.input_tokens)} · 输出 ${esc(x.usage.output_tokens)} · 合计 ${esc(x.usage.total_tokens)} Token</small>` : x.origin === "cloud" && x.status !== "pending" ? "<small>未返回用量，不代表零消耗。</small>" : ""}
   <h4>画面描述</h4><p>${esc(x.caption || "暂无描述")}</p>
   <div class="ph-labels">${array(x.labels)
     .map((t) => `<span>${esc(t)}</span>`)
     .join("")}</div>
   <h4>图中文字</h4><p>${esc(x.ocr || "暂无文字")}</p>
   ${
     review === false
       ? `
   ${x.status !== "pending" ? `<form id="phEdit"><label>本机描述<textarea rows="3" aria-label="本机描述" aria-describedby="phEditNotice" maxlength="500" required>${esc(x.caption)}</textarea></label><small id="phEditNotice">${editNotice}</small><button>保存描述</button></form>` : ""}
   <div class="ph-permission"><button type="button" data-photo="access" role="switch" aria-checked="${!!x.enabled}" ${locked && !x.enabled ? "disabled" : ""}>私人客户端检索<span></span></button>
   <small>${locked && !x.enabled ? "受保护或识别中的图片不可开启。" : "开启后，当前空间已授权的私人客户端可检索标题、描述和文字片段，不提供图片原件。"}</small></div>`
       : ""
   }
   ${review || x.legacy ? "<p>移除索引后，历史附件原件仍保留。</p>" : ""}
   ${button("delete", review || x.legacy ? "移除索引" : "删除图片", "", "ph-danger")}</section></div>`;
      out.scrollTop = top;
      if (!quiet) out.focus({ preventScroll: true });
      else if (active) find('[data-photo="' + active + '"]')?.focus({ preventScroll: true });
    }
    function preview() {
      stage.hidden = false;
      stage.innerHTML = `<div class="ph-preview"><img alt="图片预览" src="${selection.data}"><div><strong>${mode === "upload" ? "待上传 · 默认仅自己" : "参考图 · 搜索不会入库"}</strong><small>${selection.summary} · 已移除元数据</small></div>${button("clear", "取消选择", "X")}</div>
  ${mode === "upload" ? `<form id="phUpload"><input aria-label="图片标题" placeholder="可选标题" maxlength="100" autocomplete="off"><button class="primary">确认上传</button></form>` : ""}
  <div class="ph-row">${review === false ? button("switch", mode === "upload" ? "改为以图搜图" : "改为上传图片") : ""}${mode === "pick" ? button("search", "搜索此图", "Search", "primary") : ""}</div>`;
      form.hidden = mode === "upload";
    }
    async function choose(files, type) {
      if (!live() || writes.has(busy) || detail) return;
      stop();
      selection = null;
      stage.replaceChildren();
      form.hidden = false;
      if (files.length !== 1) return tell("请一次选择一张 PNG 或 JPEG 图片。", true);
      const n = epoch;
      mode = type;
      busy = "prepare";
      cancel.hidden = false;
      tell("正在本地处理图片…");
      try {
        const image = await prepare(files[0], () => live(n));
        if (!live(n)) return;
        selection = image;
        preview();
        tell();
        (mode === "upload" ? find("#phUpload input") : query).focus();
      } catch (e) {
        if (live(n))
          tell(e instanceof PhotoError ? e.message : "图片无法读取，请选择有效的 PNG 或 JPEG。", true);
      } finally {
        if (live(n)) {
          busy = "";
          cancel.hidden = true;
          pending();
        }
      }
    }
    function search() {
      if (busy === "prepare" || (mode === "upload" && selection)) return;
      const text = query.value.trim();
      if (!text && !selection) return run({ op: "list", offset: 0, limit: 24 });
      run({
        op: "search",
        limit: 24,
        ...(text ? { query: text } : {}),
        ...(selection ? { image: selection.data.split(",")[1] } : {}),
      });
    }
    root.addEventListener("submit", (e) => {
      e.preventDefault();
      if (!live() || writes.has(busy)) return;
      if (e.target === form) return search();
      if (e.target.id === "phQuestion" && detail && detail.protected === false && engine.vlm) {
        const question = find("#phQuestion input").value.trim();
        if (!question || question.length > 400) return tell("请输入 1 到 400 字的问题。", true);
        if (
          !confirm(
            "把这张图去除元数据后的缩小图和本次问题发送给 " +
              engine.provider +
              " · " +
              engine.model +
              "？请先检查画面和问题中的隐私或密钥。可能产生费用。回答不会写入记忆或替换图片描述。",
          )
        )
          return;
        find("#phAnswer").hidden = true;
        return run({ op: "question", id: detail.id, question, consent: true });
      }
      if (e.target.id === "phEdit" && detail && review === false) {
        const caption = find("#phEdit textarea").value.trim();
        if (!caption || caption.length > 500) return tell("请输入 1 到 500 字的描述。", true);
        if (!confirm(editNotice + "确认保存？")) return;
        return run({ op: "edit", id: detail.id, caption });
      }
      if (e.target.id === "phUpload" && review === false && selection && mode === "upload") {
        const title = find("#phUpload input").value.trim();
        run({ op: "upload", image: selection.data.split(",")[1], ...(title ? { title } : {}) });
      }
    });
    let picker;
    file.onchange = () => {
      const files = Array.from(file.files);
      file.value = "";
      if (files.length) choose(files, picker);
    };
    root.addEventListener("click", (e) => {
      const b = e.target.closest("[data-photo],[data-img]");
      if (!b || !live()) return;
      const cmd = b.dataset.photo;
      if (cmd === "cancel") {
        const sent = busy === "upload";
        const asked = busy === "question";
        stop();
        tell(
          asked
            ? "已取消等待，问题可能已送达云端。不会自动重发。"
            : sent
              ? "已取消等待，上传可能已保存，请刷新核对。"
              : "已取消。",
        );
        if (sent) {
          reset();
          out.innerHTML = button("reset", "刷新图片库", "RotateCcw");
        } else if (!collection && !detail) out.innerHTML = button("reset", "重新读取", "RotateCcw");
        pending();
        return;
      }
      if (writes.has(busy)) return;
      if (b.dataset.img) {
        scroll = out.scrollTop;
        focusId = b.dataset.img;
        run({ op: "get", id: focusId });
        return;
      }
      const id = detail?.id;
      switch (cmd) {
        case "upload":
        case "pick":
          if (cmd === "upload" && review !== false) return;
          if (detail) {
            stop();
            reset();
            run(request);
          }
          picker = cmd;
          file.click();
          return;
        case "switch":
          if (review !== false) return;
          stop();
          mode = mode === "upload" ? "pick" : "upload";
          preview();
          tell();
          return;
        case "clear":
          stop();
          selection = null;
          stage.replaceChildren();
          form.hidden = false;
          tell();
          query.focus();
          if (request.image || !collection) return run({ op: "list", offset: 0, limit: 24 });
          pending();
          return;
        case "search":
          return search();
        case "reset":
          stop();
          reset();
          return run(request);
        case "refresh":
          return run(id ? { op: "get", id } : request);
        case "prev":
        case "next":
          return run({ ...request, offset: Math.max(0, request.offset + (cmd === "next" ? 24 : -24)) });
        case "back":
          stop();
          detail = null;
          tell();
          form.hidden = false;
          stage.hidden = false;
          if (!collection) return run(request);
          grid();
          pending();
          return;
        case "zoom":
          find(".ph-original").classList.toggle("zoom");
          return;
        case "similar":
          selection = null;
          stage.replaceChildren();
          query.value = "";
          return run({ op: "similar", id, limit: 24 });
        case "analyze":
        case "retry":
          if (
            !id ||
            detail.protected !== false ||
            engine.vlm !== true ||
            !engine.model ||
            detail.status === "pending"
          )
            return;
          if (
            !confirm(
              "允许将「" +
                (detail.title || "未命名图片") +
                "」去除元数据后的缩小图发送给云端 " +
                (engine.provider || "") +
                " · " +
                engine.model +
                "？图中可能含有文字、密钥或个人隐私，请先检查。可能产生费用。识别会替换已有描述并关闭私人客户端检索，需重新授权。",
            )
          )
            return;
          return run({ op: cmd, id, consent: true });
        case "access":
          if (review !== false || !detail) return;
          if (
            !detail.enabled &&
            (detail.protected !== false ||
              !confirm("允许当前空间已授权的私人客户端检索这张图片的标题、描述和文字片段？"))
          )
            return;
          return run({ op: "access", id, enabled: !detail.enabled });
        case "delete": {
          if (!detail) return;
          const name = "「" + (detail.title || "未命名图片") + "」";
          if (
            !confirm(
              review || detail.legacy
                ? "移除" + name + "的图片索引？历史原件仍保留。"
                : "删除" + name + "和它的检索索引？",
            )
          )
            return;
          if (
            !confirm(
              review || detail.legacy
                ? "再次确认仅移除索引？历史原件不会被删除。"
                : "再次确认永久删除？此操作无法撤销。",
            )
          )
            return;
          return run({ op: "delete", id });
        }
      }
    });
    root.addEventListener("paste", (e) => {
      if (!detail && e.clipboardData?.files.length) {
        e.preventDefault();
        choose(e.clipboardData.files, "pick");
      }
    });
    for (const event of ["dragover", "drop", "dragleave"])
      root.addEventListener(event, (e) => {
        e.preventDefault();
        if (event === "dragleave" && root.contains(e.relatedTarget)) return;
        root.classList.toggle("drag", !detail && event === "dragover");
        if (event === "drop" && !detail) choose(e.dataTransfer.files, "pick");
      });
    query.focus();
    run(request);
  };
})();
