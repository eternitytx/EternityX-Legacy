const navigate = require("./navigation.cjs");
// Synthetic, intercepted pages only. No running Recall, stored credentials or model needed.
const { chromium } = require("playwright"),
  assert = require("node:assert/strict"),
  fs = require("node:fs"),
  path = require("node:path");
const out = process.env.IMAGES_OUT;
if (out) fs.mkdirSync(out, { recursive: true });
async function test(browser, theme, mode, width) {
  const tag = [theme, mode, width].join("-"),
    web = theme === "b",
    base = web ? "https://studio.invalid" : "http://127.0.0.1:19748";
  const page = await browser.newPage({
    viewport: { width, height: width < 720 ? 844 : 940 },
    hasTouch: width < 720,
    reducedMotion: "reduce",
    serviceWorkers: "block",
  });
  page.setDefaultTimeout(4200);
  const errors = [],
    calls = [],
    prompts = [];
  let review = false,
    expire = false,
    accept = true,
    pending = 0,
    held,
    logins = 0;
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("dialog", (d) => {
    prompts.push(d.message());
    return accept ? d.accept() : d.dismiss();
  });
  const pictures = await page.evaluate(() => {
    const canvas = document.createElement("canvas"),
      ctx = canvas.getContext("2d");
    const photos = [];
    canvas.width = 480;
    canvas.height = 360;
    for (let i = 0; i < 8; i++) {
      const h = i * 41 + 170;
      const gradient = ctx.createLinearGradient(0, 0, 0, 360);
      gradient.addColorStop(0, "hsl(" + h + " 60% 55%)");
      gradient.addColorStop(1, "hsl(" + (h + 60) + " 70% 85%)");
      ctx.fillStyle = gradient;
      ctx.fillRect(0, 0, 480, 360);
      ctx.fillStyle = "#fff3c1";
      ctx.beginPath();
      ctx.arc(100 + i * 31, 120, 48, 0, Math.PI * 2);
      ctx.fill();
      for (let j = 0; j < 2; j++) {
        ctx.fillStyle = "hsl(" + h + " 40% " + (36 - j * 12) + "%)";
        ctx.beginPath();
        ctx.moveTo(-50, 360);
        ctx.lineTo(j ? 350 : 135, 130 + i * 9);
        ctx.lineTo(580, 360);
        ctx.fill();
      }
      photos.push(canvas.toDataURL("image/jpeg").split(",")[1]);
    }
    canvas.width = 4500;
    canvas.height = 500;
    ctx.fillStyle = "#bfe";
    ctx.fillRect(0, 0, 4500, 500);
    return { photos, wide: canvas.toDataURL("image/png").split(",")[1] };
  });
  const [jpeg] = pictures.photos;
  const state = {
    notes: [],
    project: "青栎",
    user: "林川",
    clients: [],
    calls: [],
    prefs: { theme, mode },
    library: { document: 1 },
  };
  const engine = {
    model: "deepseek/deepseek-flash",
    provider: "Flash",
    vlm: true,
    local: false,
    ocr: false,
    ready: true,
  };
  const cards = pictures.photos.map((thumbnail, i) => ({
    thumbnail,
    id: (i + 1).toString().repeat(32),
    title: ["湖畔日落", "峡谷", "山间晨光", "山景", "远山", "旅行", "山路", "晚霞"][i],
    status: i === 1 ? "failed" : i === 2 ? "partial" : "local",
    width: 480,
    height: 360,
    legacy: i === 2,
    origin: i === 2 ? "ov" : "local",
    enabled: false,
    protected: i === 2 || i === 3,
    version: 1,
    caption: "山峦与落日 <script>",
    ocr: "旅途文字",
    labels: ["自然", "山"],
    created: "2026-12-17T10:00:00Z",
    matched: ["title"],
  }));
  const [first, failed, old, guarded] = cards;
  Object.assign(guarded, {
    title: "未命名图片",
    origin: "cloud",
    status: "ready",
    labels: ["蓝色", "山"],
  });
  await page.addInitScript(() => sessionStorage.setItem("recall-session", "synthetic"));
  await page.route("**/*", async (route) => {
    const req = route.request(),
      uri = new URL(req.url()).pathname;
    const reply = (json, status = 200) => route.fulfill({ json, status });
    if (/^\/(?:index\.html|(?:app|branches|workspace|settings|base|desk|control|agent|images)\.(?:css|js))?$/.test(uri)) {
      const file = path.join(__dirname, "../studio", uri === "/" ? "index.html" : uri);
      return route.fulfill({
        path: file,
        headers:
          uri === "/"
            ? {
                "Content-Security-Policy":
                  "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'",
              }
            : {},
      });
    }
    const key = uri.replace(/^\/v1/, "");
    if (key === "/login") {
      logins++;
      review = true;
      return reply({ token: "review-session" });
    }
    if (key === "/studio/session") return reply({ session: "fixture" });
    if (key === "/studio/state") return reply({ ...state, project: review ? "旧图" : state.project });
    if (key === "/studio/library") return reply({ items: [], limit: 8, total: 0 });
    if (key !== "/studio/images") return reply({});
    if (uri !== (web ? "/studio/images" : "/v1/studio/images") || req.method() !== "POST")
      errors.push("path");
    const x = req.postDataJSON();
    calls.push(x);
    if (expire) return reply({}, 401);
    if (held && x.op === "search") {
      const resolve = held;
      held = null;
      resolve(route);
      return;
    }
    let item = cards.find((c) => c.id === x.id);
    if (["delete", "access", "edit", "analyze", "retry"].includes(x.op)) {
      if (x.version !== item.version) errors.push("stale version");
      item.version++;
    }
    if (
      review &&
      !["get", "list", "similar", "search", "analyze", "retry", "question", "delete"].includes(x.op)
    )
      errors.push("review write");
    switch (x.op) {
      case "question":
        if (!x.consent || x.version !== item.version || x.question !== "太阳在哪里？")
          errors.push("question consent or scope");
        return reply({
          id: item.id,
          answer: "太阳在左边。<script>unsafe</script>",
          model: "flash-version",
          usage: { input_tokens: 20, output_tokens: 11, total_tokens: 31 },
        });
      case "search":
      case "similar":
      case "list": {
        const items = review
          ? [old]
          : x.query === "未找到"
            ? []
            : x.op === "list"
              ? cards
              : cards.slice(0, 2);
        if (x.op === "list" && !review) {
          const all = [
            ...items,
            ...Array.from({ length: 20 }, (_, i) => ({
              ...first,
              id: (i + 10).toString(16).padStart(32, "0"),
            })),
          ];
          return reply({
            review,
            items: all.slice(x.offset, x.offset + x.limit),
            engine,
            total: all.length,
          });
        }
        return reply({ review, items, engine, total: items.length });
      }
      case "get":
        if (item.status === "pending" && ++pending >= 2)
          Object.assign(item, {
            status: "ready",
            origin: "cloud",
            model: "flash-version",
            usage: { input_tokens: 14, output_tokens: 20, total_tokens: 34 },
          });
        return reply({ item, image: jpeg, mime: "image/jpeg" });
      case "upload":
        if (!x.title) {
          const fresh = {
            ...old,
            id: "a".repeat(32),
            origin: "local",
            legacy: false,
            protected: false,
            status: "local",
            title: "新图",
          };
          cards.unshift(fresh);
          return reply({ item: fresh, duplicate: false });
        }
        return reply({ item: first, duplicate: true });
      case "access":
        item.enabled = x.enabled;
        break;
      case "edit":
        Object.assign(item, {
          enabled: false,
          origin: "manual",
          caption: x.caption,
          ocr: "",
          labels: ["蓝色"],
        });
        break;
      case "retry":
      case "analyze":
        if (x.consent !== true) errors.push("consent");
        Object.assign(item, { enabled: false, status: "pending" });
        pending = 0;
        break;
      case "delete":
        cards.splice(cards.indexOf(item), 1);
        return reply({ ok: true });
      default:
        errors.push(x.op);
    }
    return reply({ item });
  });
  const loc = (s) => page.locator(s),
    cmd = (k) => loc('#images [data-photo="' + k + '"]').first(),
    card = (c) => loc('[data-img="' + c.id + '"]'),
    q = loc("#phSearch input"),
    last = (op) => calls.filter((x) => x.op === op).at(-1);
  const wait = async () => {
    await page.waitForFunction(() => document.querySelector("#phStatus")?.textContent === "");
  };
  async function shot(name) {
    await page.evaluate(
      () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
    );
    if (out) await page.screenshot({ path: path.join(out, tag + "-" + name + ".png") });
    const overflow = await page.evaluate(() =>
      [
        ...document.querySelectorAll(
          "header,#images,.ph-top,#phSearch,#phResults,.ph-grid,.ph-detail,.ph-preview,#phUpload",
        ),
      ]
        .filter((x) => x.clientWidth && x.scrollWidth > x.clientWidth + 2)
        .map((x) => x.className || x.id || x.tagName),
    );
    assert.deepEqual(overflow, [], name + " overflow " + overflow);
  }
  async function file(cmdName, buffer, name = "wide.png", mimeType = "image/png") {
    const chosen = page.waitForEvent("filechooser");
    await cmd(cmdName).click();
    await (await chosen).setFiles({ name, mimeType, buffer });
  }
  try {
    await page.goto(base + "/#images");
    await card(first).waitFor();
    assert.equal(logins, 0);
    assert.equal(new URL(page.url()).hash, "#images");
    await shot("home");
    await cmd("next").click();
    await cmd("prev").waitFor();
    assert.equal(last("list").offset, 24);
    await cmd("prev").click();
    await card(first).waitFor();
    await page.setViewportSize({ width: width === 390 ? 320 : 1024, height: 840 });
    await shot("compact");
    await page.setViewportSize({ width, height: width === 390 ? 844 : 940 });
    await card(first).click();
    await cmd("analyze").waitFor();
    await shot("detail");
    await cmd("zoom").click();
    await cmd("zoom").click();
    accept = false;
    await cmd("analyze").click();
    assert(!last("analyze"));
    assert(prompts.at(-1).includes(engine.model));
    await loc("#phQuestion input").fill("太阳在哪里？");
    await loc("#phQuestion button").click();
    assert(!last("question"));
    accept = true;
    await loc("#phQuestion button").click();
    await loc("#phAnswer").waitFor();
    assert.equal(last("question").consent, true);
    assert((await loc("#phAnswer").innerText()).includes("太阳在左边。<script>"));
    assert.equal(await loc("#phAnswer script").count(), 0);
    await shot("question");
    await cmd("access").click();
    await loc("[role=switch][aria-checked=true]").waitFor();
    await loc("#phEdit textarea").fill("仅本机描述");
    await loc("#phEdit button").click();
    await loc("[role=switch][aria-checked=false]").waitFor();
    assert.equal(last("edit").caption, "仅本机描述");
    await cmd("analyze").click();
    await page.getByText(/正在后台识别/).waitFor();
    await page.getByText(/合计 34 Token/).waitFor({ timeout: 6500 });
    assert.equal(last("analyze").consent, true);
    await shot("analysis");
    await cmd("similar").click();
    await page.getByRole("heading", { name: /相似图片/ }).waitFor();
    await cmd("reset").click();
    await card(old).waitFor();
    await card(old).click();
    await cmd("delete").waitFor();
    assert(await cmd("access").isDisabled());
    assert.equal(await loc("[data-photo=retry],[data-photo=analyze]").count(), 0);
    await cmd("back").click();
    await card(guarded).click();
    await loc("#phEditNotice").waitFor();
    assert(await cmd("access").isDisabled());
    assert.equal(await loc("[data-photo=retry],[data-photo=analyze]").count(), 0);
    await page.getByRole("heading", { name: "未命名图片" }).waitFor();
    const hint = await loc("#phEditNotice").innerText();
    for (const text of ["识别文字", "推断标签", "保留本地颜色标签", "关闭私人客户端检索"])
      assert(hint.includes(text));
    await loc("#phEdit textarea").fill("人工核对后的山景");
    await shot("guarded");
    accept = false;
    await loc("#phEdit button").click();
    assert(prompts.at(-1).includes(hint));
    assert.notEqual(last("edit").id, guarded.id);
    accept = true;
    await loc("#phEdit button").click();
    await page.getByText("暂无文字", { exact: true }).waitFor();
    assert.equal(last("edit").id, guarded.id);
    assert.deepEqual(await loc(".ph-labels span").allTextContents(), ["蓝色"]);
    assert.equal(await loc("[data-photo=retry],[data-photo=analyze]").count(), 0);
    await cmd("back").click();
    await card(failed).click();
    await cmd("retry").click();
    await page.getByText(/正在后台识别/).waitFor();
    assert(last("retry").consent);
    await cmd("back").click();
    await q.fill("未找到");
    await q.press("Enter");
    await page.getByText("没有找到匹配的图片").waitFor();
    await shot("empty");
    await cmd("reset").click();
    await card(first).waitFor();
    await file("pick", Buffer.from("not image"));
    await page.getByText(/图片无法读取/).waitFor();
    await file("pick", Buffer.from(pictures.wide, "base64"));
    await page.getByText(/已压缩/).waitFor();
    await q.fill("山");
    await cmd("search").click();
    await page.getByRole("heading", { name: /搜索结果/ }).waitFor();
    assert.equal(last("search").query, "山");
    assert(Buffer.from(last("search").image, "base64").length <= 650 * 1024);
    assert(!last("upload"));
    await shot("reference");
    await cmd("clear").click();
    for (const type of ["paste", "drop"]) {
      await page.evaluate(
        ({ type, jpeg }) => {
          const data = new DataTransfer();
          data.items.add(
            new File([Uint8Array.from(atob(jpeg), (c) => c.charCodeAt(0))], "fixture.jpg", {
              type: "image/jpeg",
            }),
          );
          document
            .querySelector("#images")
            .dispatchEvent(
              type === "paste"
                ? new ClipboardEvent("paste", { clipboardData: data, bubbles: true })
                : new DragEvent("drop", { dataTransfer: data, bubbles: true }),
            );
        },
        { type, jpeg },
      );
      await cmd("switch").waitFor();
      if (type === "paste") await cmd("clear").click();
    }
    await cmd("switch").click();
    await loc("#phUpload input").fill("山景");
    await shot("upload");
    await loc("#phUpload button").click();
    await page.getByText(/图片已存在/).waitFor();
    assert.equal(last("upload").title, "山景");
    assert.equal(calls.filter((x) => x.op === "analyze").length, 1);
    await cmd("back").click();
    await card(first).waitFor();
    await file("upload", Buffer.from(pictures.wide, "base64"));
    await loc("#phUpload button").click();
    await page.getByText(/已保存到 EternityX 服务器/).waitFor();
    assert.equal(await loc("[role=switch]").getAttribute("aria-checked"), "false");
    assert.equal(last("upload").consent, undefined);
    assert.equal(calls.filter((x) => x.op === "analyze").length, 1);
    await cmd("back").click();
    await card(first).waitFor();
    const paused = new Promise((r) => (held = r));
    await q.fill("慢查询");
    await q.press("Enter");
    const delayed = await paused;
    await cmd("cancel").click();
    await delayed.fulfill({ status: 401, json: {} }).catch(() => {});
    await card(first).waitFor();
    await page.keyboard.press("Escape");
    await loc("#images").waitFor({ state: "detached" });
    await shot("studio");
    await navigate(page, "images");
    await card(first).waitFor();
    assert.equal(await q.inputValue(), "");
    engine.vlm = false;
    await cmd("refresh").click();
    await page.getByText(/云端识别未配置/).waitFor();
    await card(first).click();
    await loc("#phEdit").waitFor();
    assert.equal(await loc("[data-photo=retry],[data-photo=analyze]").count(), 0);
    accept = false;
    await cmd("delete").click();
    assert(!last("delete"));
    accept = true;
    await cmd("delete").click();
    await page.getByText("已删除图片。").waitFor();
    assert.equal(last("delete").id, first.id);
    engine.vlm = true;
    await page.keyboard.press("Escape");
    await navigate(page, "library");
    await loc(".libroot [data-cmd=images]").click();
    await card(old).waitFor();
    await page.keyboard.press("Escape");
    await loc("#images").waitFor({ state: "detached" });
    for (const w of width === 390 ? [320, 368, 412] : [900, 1024, 1220]) {
      await page.setViewportSize({ width: w, height: 840 });
      await shot("studio-" + w);
    }
    await page.setViewportSize({ width, height: width === 390 ? 844 : 940 });
    await navigate(page, "images");
    await card(old).waitFor();
    if (!web) {
      await page.evaluate(() => (location.hash = "images:one-use-fixture"));
      await loc("#phReview").waitFor();
      assert.equal(logins, 1);
      assert.equal(new URL(page.url()).hash, "#images");
      assert(await cmd("upload").isHidden());
      assert.equal(await loc("[data-img]").count(), 1);
      await card(old).click();
      await cmd("delete").waitFor();
      assert.equal(await loc("#phEdit,[role=switch]").count(), 0);
      assert.equal(await loc("[data-photo=retry],[data-photo=analyze]").count(), 0);
      await shot("review");
      await page.goto(base + "/#images:second-use-fixture");
      await loc("#phReview").waitFor();
      assert.equal(logins, 2);
      assert.equal(new URL(page.url()).hash, "#images");
      await card(old).click();
      await cmd("delete").waitFor();
      const prev = prompts.length;
      await cmd("delete").click();
      await page.getByText(/已移除索引/).waitFor();
      assert.equal(prompts.length - prev, 2);
    } else {
      await page.goto(base + "/#images:one-use-fixture");
      await page.waitForFunction(() => !location.hash);
      assert.equal(logins, 0);
    }
    expire = true;
    await cmd("refresh").click();
    await loc("#images").waitFor({ state: "detached" });
    assert.equal(await loc("#app img, #modal img").count(), 0);
    if (!web) assert.equal(await page.evaluate(() => sessionStorage.getItem("recall-session")), null);
    assert.deepEqual(errors, []);
    console.log(tag, "passed");
  } catch (e) {
    if (out) await page.screenshot({ path: path.join(out, tag + "-fail.png") });
    console.error(tag, errors, calls.map((x) => x.op).slice(-6));
    throw e;
  } finally {
    await page.close();
  }
}
(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    for (const theme of ["a", "b"])
      for (const mode of ["dark", "light"])
        await Promise.all([1440, 390].map((w) => test(browser, theme, mode, w)));
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
