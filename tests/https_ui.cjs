const navigate = require("./navigation.cjs");
// HTTPS loopback fixture only. The browser never receives real memories or credentials.
const { chromium } = require("playwright"),
  assert = require("node:assert/strict"),
  fs = require("node:fs");
const [origin, dir] = process.argv.slice(2);
assert(/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) && dir);
const codes = [];
const [signed, api, web] = JSON.parse(fs.readFileSync(0, "utf8"));
let phase = "launch";
(async () => {
  const b = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH ||
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    const ctx = await b.newContext({
      ignoreHTTPSErrors: true,
      viewport: { width: 1440, height: 900 },
      colorScheme: "light",
    });
    await ctx.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", {
        value: {
          writeText: async (t) => {
            window.copied = t;
          },
        },
      });
      window.cspErrors = 0;
      document.addEventListener(
        "securitypolicyviolation",
        () => window.cspErrors++,
      );
    });
    const p = await ctx.newPage(),
      errors = [];
    p.on("dialog", (d) => d.accept());
    p.on("pageerror", (e) => errors.push(e.name));
    p.on("request", (r) => {
      if (
        !r.url().startsWith(origin + "/") ||
        r.url().includes(encodeURIComponent(web)) ||
        codes.some((c) => r.url().includes(c)) ||
        r.url().includes(api)
      )
        errors.push("external request or URL credential");
    });
    p.setDefaultTimeout(5200);
    const btn = (name) =>
      p
        .getByRole("button", { name, exact: true })
        .filter({ visible: true })
        .first();
    const close = async () => {
      await p.keyboard.press("Escape");
      await p.locator("#modal").waitFor({ state: "hidden" });
    };
    const snap = async (name) => {
      await p.waitForTimeout(130);
      const item = await p.evaluate(() => {
        const q = (s) => document.querySelector(s)?.getBoundingClientRect(),
          form = q(".signin-panel"),
          tx = q(".login-field:last-of-type"),
          action = q("#signin button[type=submit]"),
          h = q(".signin-panel h1"),
          br = q(".signin-panel .brand");
        return {
          width: innerWidth,
          wide: document.documentElement.scrollWidth,
          inside: !form || (form.left > 0 && form.right < innerWidth),
          distances: tx
            ? [
                Math.round(h.top - br.bottom),
                Math.round(action.top - tx.bottom),
              ]
            : [],
          masked:
            !document.cookie &&
            !sessionStorage.getItem("recall-session") &&
            !/(rka_|rks_)[a-zA-Z0-9_-]{44}/.test(
              document.body.innerHTML + JSON.stringify(localStorage),
            ),
          csp: window.cspErrors,
        };
      });
      await p.screenshot({ path: dir + "/" + name + ".png" });
      console.log(name, JSON.stringify(item));
      assert(
        item.width === item.wide &&
          item.inside &&
          item.masked &&
          !item.csp &&
          item.distances.every((n) => n >= 12),
      );
    };
    phase = "signin";
    const initial = await p.goto(origin + "/");
    assert(
      (await initial.headerValue("content-security-policy")).includes(
        "script-src 'self';",
      ),
    );
    const setupCode = async (index) => {
      const r = await ctx.request.post(origin + "/studio/setup-code", {
        data: signed[index],
        headers: { Origin: origin, "X-Recall-Studio": "1" },
      });
      assert.equal(r.status(), 200);
      const v = (await r.json()).code;
      assert(/^[0-9]{12}$/.test(v));
      codes.push(v);
      return v;
    };
    phase = "manual code";
    await p.locator("#setup-code").waitFor();
    await snap("verify1440");
    await p.locator("#setup-code").fill("123");
    await p.keyboard.press("Enter");
    await p.getByText("请输入 12 位数字。").waitFor();
    await p.locator("#setup-code").fill("964708411881");
    await btn("验证并继续").click();
    await p.getByText(/无效或已过期/).waitFor();
    assert.equal((await ctx.cookies()).length, 0);
    await p.setViewportSize({ width: 390, height: 844 });
    await p.emulateMedia({ colorScheme: "dark" });
    await p.reload();
    await p.locator("#setup-code").waitFor();
    await snap("verify390");
    await p.locator(".signin-panel summary").click();
    await p.setViewportSize({ width: 320, height: 568 });
    await snap("help320");
    const typed = await setupCode(0);
    await p.locator("#setup-code").fill(typed.match(/.{4}/g).join(" "));
    await p.keyboard.press("Enter");
    await p.locator("#confirmation").waitFor();
    const proof = (await ctx.cookies()).find(
      (c) => c.name === "__Host-recall_setup",
    );
    assert(
      proof &&
        proof.httpOnly &&
        proof.secure &&
        proof.sameSite === "Strict" &&
        proof.path === "/",
    );
    assert.equal(
      (
        await ctx.request.get(origin + "/studio/state", {
          headers: { "X-Recall-Studio": "1" },
        })
      ).status(),
      401,
    );
    await p.reload();
    await p.locator("#confirmation").waitFor();
    await snap("setup320");
    await btn("取消本次设置").click();
    await p.locator("#setup-code").waitFor();
    assert.equal((await ctx.cookies()).length, 0);
    await p.locator("#setup-code").fill(typed);
    await p.keyboard.press("Enter");
    await p.getByText(/无效或已过期/).waitFor();
    phase = "launch from paired Mac";
    const linked = await setupCode(1);
    await p.setViewportSize({ width: 1440, height: 900 });
    await p.emulateMedia({ colorScheme: "light" });
    await p.goto(origin + "/#setup=" + linked);
    await p.locator("#confirmation").waitFor();
    assert.equal(p.url(), origin + "/");
    await snap("setup1440");
    await p.setViewportSize({ width: 390, height: 844 });
    await p.emulateMedia({ colorScheme: "dark" });
    await snap("setup390");
    const pass = p.locator("#password"),
      repeat = p.locator("#confirmation");
    assert.equal(await pass.getAttribute("autocomplete"), "new-password");
    for (const field of [pass, repeat]) {
      assert.equal(await field.getAttribute("maxlength"), null);
      assert.equal(await field.getAttribute("minlength"), null);
      const long = "长口令".repeat(160);
      await field.fill(long);
      assert.equal(await field.getAttribute("maxlength"), null);
      assert.equal(await field.evaluate((e) => e.value.length), long.length);
      await field.fill("   ");
    }
    await btn("设置并登录").click();
    await p.getByText(/管理口令不能为空或全是空格/).waitFor();
    await btn("显示新管理口令").click();
    assert.equal(await pass.getAttribute("type"), "text");
    await btn("隐藏新管理口令").click();
    assert.equal(await pass.getAttribute("type"), "password");
    await pass.fill(web);
    await repeat.fill("no");
    await btn("设置并登录").click();
    await p.getByText(/两次输入的口令不一致/).waitFor();
    await snap("mismatch390");
    await repeat.fill(web);
    await p.keyboard.press("Enter");
    await p.locator(".new").waitFor();
    assert(
      !(await ctx.cookies()).some((c) => c.name === "__Host-recall_setup"),
    );
    assert.equal(
      (
        await ctx.request.post(origin + "/studio/setup-code", {
          data: signed[2],
          headers: { Origin: origin, "X-Recall-Studio": "1" },
        })
      ).status(),
      409,
    );
    await p.setViewportSize({ width: 1440, height: 900 });
    await navigate(p, "account");
    await btn("退出登录").click();
    phase = "password sign-in";
    await p.locator("#password").waitFor();
    await p.emulateMedia({ colorScheme: "light" });
    assert.equal(await p.locator("#confirmation").count(), 0);
    assert.equal(await p.locator("#setup-code").count(), 0);
    assert.equal(await pass.getAttribute("autocomplete"), "current-password");
    assert.equal(await pass.getAttribute("maxlength"), null);
    assert.equal(await pass.getAttribute("minlength"), null);
    await snap("signin1440");
    await p.locator("#member-name").fill("demo");
    await pass.fill(api);
    await p.keyboard.press("Enter");
    await p
      .locator("#signin .err")
      .getByText(/账号或口令不正确/)
      .waitFor();
    assert.equal((await ctx.cookies()).length, 0);
    await p.setViewportSize({ width: 390, height: 844 });
    await p.emulateMedia({ colorScheme: "dark" });
    await snap("bad390");
    await p.goto(origin + "/#setup=" + linked);
    await p.locator("#password").waitFor();
    assert.equal(p.url(), origin + "/");
    assert.equal(await p.locator("#confirmation").count(), 0);
    await snap("signin390");
    await p.locator("#member-name").fill("demo");
    await p.locator("#password").fill(web);
    await btn("登录").click();
    await p.locator(".new").waitFor();

    const ck = (await ctx.cookies()).find(
      (c) => c.name === "__Host-recall_studio",
    );
    assert(
      ck &&
        ck.httpOnly &&
        ck.secure &&
        ck.sameSite === "Strict" &&
        ck.path === "/" &&
        ck.value !== web,
    );
    assert.equal(
      (await ctx.request.get(origin + "/v1/capabilities")).status(),
      401,
    );
    assert.equal((await ctx.request.get(origin + "/mcp")).status(), 401);
    assert.equal(
      (
        await ctx.request.get(origin + "/v1/capabilities", {
          headers: { "X-API-Key": api },
        })
      ).status(),
      200,
    );
    await p.reload();
    await p.locator(".new").waitFor();
    await snap("active390");
    phase = "private create";
    await btn("新增记忆").click();
    await p.fill("#edit [name=title]", "移动管理验收");
    await p.fill("#edit textarea", "这是隔离测试内容。");
    await btn("保存并生效").click();
    await p.locator("#modal").waitFor({ state: "hidden" });
    await btn("关闭详情").click();
    await btn("工作台").click();
    await navigate(p, "list");
    await p.locator(".entry").filter({ hasText: "移动管理验收" }).waitFor();
    await snap("notes390");
    phase = "assistant deep link and local evidence";
    await p.goto(origin + "/#assistant");
    await p.locator("#ac-query").waitFor();
    await p.locator(".ac-meta .ac-ok").waitFor();
    await p.locator("#ac-query textarea").fill("移动管理验收");
    await p.locator("#ac-query [type=submit]").click();
    await p.locator(".ac-response").waitFor();
    await p.locator(".ac-sources b").filter({ hasText: "移动管理验收" }).first().waitFor();
    await snap("assistant390");
    await p.locator('[data-section="limits"]').click();
    await p.locator('[data-ac="refresh"]').click();
    await p.locator('[data-section="limits"][aria-pressed="true"]').waitFor();
    await close();
    phase = "caretaker deep link on the authenticated Web origin";
    await p.goto(origin + "/#desk");
    await p.locator("#desk [data-form=goal] input").fill("检查网页会话隔离");
    await p.locator("#desk [data-form=goal] input").press("Enter");
    await p.getByText("检查网页会话隔离", { exact: true }).waitFor();
    await snap("desk390");
    await p.keyboard.press("Escape");
    await p.locator("#desk").waitFor({ state: "hidden" });
    phase = "client";
    await navigate(p, "clients");
    await p.locator("#legacyClients > summary").click();
    assert.equal(await p.locator("#addClient [value=local]").count(), 0);
    await p.locator("#addClient input[name=client]").fill("手机助手");
    await btn("生成 API 密钥").click();
    await btn("复制地址").click();
    assert.equal(await p.evaluate(() => window.copied), origin + "/v1");
    await btn("复制密钥").click();
    const extra = await p.evaluate(() => window.copied);
    assert(/^rka_/.test(extra));
    await snap("client390");
    await close();
    await navigate(p, "clients");
    await p.locator("#legacyClients > summary").click();
    await p
      .locator(".client-list .split")
      .filter({ hasText: "手机助手" })
      .getByRole("button", { name: "撤销" })
      .click();
    await p
      .locator(".client-list .split")
      .filter({ hasText: "手机助手" })
      .waitFor({ state: "detached" });
    assert.equal(
      (
        await ctx.request.get(origin + "/v1/capabilities", {
          headers: { "X-API-Key": extra },
        })
      ).status(),
      401,
    );
    await close();
    phase = "workspace";
    await p.setViewportSize({ width: 1366, height: 850 });
    await navigate(p, "account");
    await btn("空间与成员").click();
    await p.locator("#newSpace input").fill("工作空间二");
    await btn("新建项目").click();
    await p.locator(".crumb-project").getByText("工作空间二").waitFor();
    await snap("newSpace");
    phase = "logout";
    await navigate(p, "account");
    await btn("退出登录").click();
    await p.locator("#password").waitFor();
    assert.equal((await ctx.cookies()).length, 0);
    await p.reload();
    await p.locator("#password").waitFor();
    assert.deepEqual(errors, []);
    const storage = await p.evaluate(() =>
      JSON.stringify([
        localStorage,
        sessionStorage,
        document.documentElement.outerHTML,
      ]),
    );
    assert(!storage.includes(web) && codes.every((v) => !storage.includes(v)));
    console.log(
      "HTTPS sign-in, one-time setup from paired device and manual code, cookie isolation, note creation, grant lifecycle, switching and logout verified",
    );
  } finally {
    await b.close();
  }
})().catch((e) => {
  console.error(
    phase,
    e.name,
    e.stack
      .split("\n")
      .filter((l) => l.includes("https_ui.cjs"))
      .slice(-3),
  );
  process.exitCode = 1;
});
