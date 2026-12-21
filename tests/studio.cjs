const navigate = require("./navigation.cjs");
const { chromium } = require("playwright"),
  assert = require("node:assert/strict"),
  cp = require("node:child_process"),
  fs = require("node:fs");
const tmp = process.env.RECALL_EVIDENCE;
if (!process.env.RECALL_HOME || !tmp)
  throw new Error("Set an isolated RECALL_HOME and RECALL_EVIDENCE");
const project = process.env.TEST_PROJECT || "studio-" + Date.now();
const host = "http://127.0.0.1:" + process.env.RECALL_PORT;
(async () => {
  const b = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH ||
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    const p = await b.newPage({
      viewport: { width: 1440, height: 900 },
      colorScheme: "light",
    });
    const errors = [];
    p.on("pageerror", (e) => {
      console.error(e.message);
      errors.push(e.message);
    });
    p.on("dialog", (d) => d.accept());
    p.setDefaultTimeout(4800);
    const login = async () => {
      const t = cp
        .execFileSync(
          ".runtime/bin/python",
          ["-B", "recall.py", "ticket", "--project", project],
          { encoding: "utf8" },
        )
        .trim();
      await p.goto(host + "/");
      await p.locator("#signin input").fill(t);
      await p.locator("#signin button").click();
      await p.waitForSelector(".new");
    };
    const snap = async (name) => {
      await p.waitForTimeout(250);
      await p.screenshot({ path: tmp + "/" + name + ".png" });
      const data = await p.evaluate(() => {
        let r = (s) => document.querySelector(s)?.getBoundingClientRect(),
          g = r("#graph"),
          a = r("header .ws-search") || r("header .crumb-project"),
          b = r("header .new"),
          nav = r("header"),
          e = r(".heading");
        let o = [
          ...document.querySelectorAll(
            "header>*,.heading>*,.timeline>*,.catalog .split>*",
          ),
        ]
          .filter(
            (el) =>
              el.getBoundingClientRect().width &&
              el.getBoundingClientRect().right >
                el.parentNode.getBoundingClientRect().right + 1,
          )
          .map((el) => el.className);
        return {
          wide: document.documentElement.scrollWidth,
          width: innerWidth,
          bad: o,
          headGap: [a.right, b.left, b.left - a.right].map(Math.round),
          bodyGap: g
            ? [e.bottom, g.top, g.top - e.bottom].map(Math.round)
            : null,
          focus: document.hasFocus(),
        };
      });
      console.log(name, JSON.stringify(data));
      assert.equal(data.wide, data.width);
      assert.deepEqual(data.bad, []);
    };
    const btn = (name) =>
      p
        .getByRole("button", { name, exact: true })
        .filter({ visible: true })
        .first();
    const close = () => p.keyboard.press("Escape");
    const save = async () => {
      await btn("保存并生效").click();
      await p.locator("#modal").waitFor({ state: "hidden" });
    };
    const add = async (title, body, kind = "fact") => {
      await btn("新增记忆").click();
      await p.fill("#edit [name=title]", title);
      await p.fill("#edit textarea", body);
      await p.locator("#edit [name=kind][value=" + kind + "] + span").click();
      await save();
    };
    await login();
    if (!process.env.SKIP_NEW) {
      await snap("empty");
      await add("项目试运行", "本条是自动化测试数据。", "decision");
      await btn("编辑").click();
      await btn("检查共享范围").click();
      await p
        .locator("#scopeHint")
        .getByText("建议仅自己可见", { exact: false })
        .or(p.locator("#scopeHint:visible"))
        .first()
        .waitFor();
      assert.match(
        await p.locator("#scopeHint").textContent(),
        /建议仅自己可见/,
      );
      await p.fill("#edit textarea", "临时改动用于验证恢复。");
      assert.equal(await p.locator("#scopeHint").isVisible(), false);
      await save();
      await btn("版本").click();
      await btn("恢复此版").click();
      await p.locator("#modal").waitFor({ state: "hidden" });
      await p.locator("aside").getByText("待确认", { exact: true }).waitFor();
      await btn("复核").click();
      await save();
      await btn("归档").click();
      await p.locator("aside").getByText("已归档", { exact: true }).waitFor();
      await btn("编辑").click();
      await save();
      await navigate(p, "clients");
      await p.locator("#legacyClients > summary").click();
      await p.fill("#addClient input[name=client]", "测试客户端");
      await p.locator("#addClient [value=write]+span").click();
      await btn("生成专用凭证").click();
      const saving = p.waitForEvent("download");
      await btn("下载 recall.json").click();
      const download = await saving;
      const dir = fs.mkdtempSync(process.env.RECALL_HOME + "/download-");
      let grant;
      try {
        const file = dir + "/recall.json";
        await download.saveAs(file);
        const config = JSON.parse(fs.readFileSync(file, "utf8"));
        assert.equal(config.capture, "off");
        assert.equal(config.url, host);
        grant = config.token;
        cp.execFileSync(".runtime/bin/python", [
          "-B",
          "-c",
          'import sys;from pathlib import Path;from onboard import configuration; from connect import provision; x=configuration(Path(sys.argv[1]),sys.argv[2]); assert x.capabilities()["access"]=="write"; provision(sys.argv[3],sys.argv[1],"mcp")',
          file,
          host,
          dir + "/isolated",
        ]);
        cp.execFileSync(".runtime/bin/python", [
          "-B",
          "connect.py",
          "doctor",
          "--config",
          dir + "/isolated/recall.json",
        ]);
        assert.equal(
          fs.readFileSync(dir + "/isolated/mcp.json", "utf8").includes(grant),
          false,
        );
      } finally {
        await download.delete();
        fs.rmSync(dir, { recursive: true, force: true });
      }
      await close();
      await navigate(p, "map");
      // Use an independent client credential. No refresh click or internal state mutation.
      await btn("新增记忆").click();
      await p.fill("#edit textarea", "保留输入内容");
      const external = await p.request.post(host + "/v1/memories", {
        headers: { Authorization: "Bearer " + grant },
        data: {
          title: "新客户端写入",
          body: "来自独立客户端的联调记录",
          kind: "experience",
          status: "draft",
        },
      });
      assert.equal(external.status(), 200);
      await p.waitForTimeout(5200);
      assert.equal(
        await p.locator("#edit textarea").inputValue(),
        "保留输入内容",
      );
      await close();
      await btn("1 条待确认").waitFor({ timeout: 7500 });
      await navigate(p, "clients");
      await p.locator("#legacyClients > summary").click();
      await btn("撤销").click();
      await p.locator(".client-list .muted").waitFor();
      assert.equal(
        (
          await p.request.get(host + "/v1/capabilities", {
            headers: { Authorization: "Bearer " + grant },
          })
        ).status(),
        403,
      );
      console.log(
        "Downloaded credential, setup, MCP doctor, external draft and live revocation passed",
      );
      await close();
      await navigate(p, "map");
      await add(
        "海星验收",
        "只有完成全部核对后才能更新项目状态。",
        "experience",
      );
      await btn("编辑").click();
      await p.locator("details summary").click();
      await p.locator("details input").first().check();
      await save();
      await add("窗口布局", "请保留完整项目名和版本信息。", "preference");
      await add("发布条件", "演示记录，未正式上线。", "decision");
      await add(
        "产品计划",
        '<img src="bad" onerror="alert(1)"> & 引号',
        "fact",
      );
      assert.equal(await p.locator("aside img").count(), 0);
      await btn("检索记忆 ⌘K").click();
      await p.fill("#lookup input", "海星验收");
      await btn("检索").click();
      await p.locator("#found .item").first().click();
      await p.locator("aside h2").getByText("海星验收").waitFor();
      await btn("查看召回依据").click();
      await p.locator("#recallTrace summary").click();
      const trace = await p.locator("#recallTrace").innerText();
      for (const label of ["服务端返回", "模型是否采用均未知", "合并去重", "排序后保留", "向量评分"])
        assert(trace.includes(label));
      assert(!/NaN|undefined|当时使用的记忆/.test(trace));
      await snap("audit");
      await navigate(p, "map");
    }
    await p.evaluate(() => setTheme("a"));
    await p.locator('[data-layout="tree"]').click();
    assert.equal(await p.locator('.node[data-level="1"]').count(), 4);
    assert.equal(await p.locator('.node[data-level="2"]').count(), 4);
    await p.locator('[data-node="decision"]').press("Enter");
    assert.equal(await p.locator("#categoryRows .item").count(), 2);
    await p.getByLabel("筛选分类记忆").fill("发布条件");
    await p.locator("#categoryRows .item").click();
    await btn("返回分类").click();
    assert.equal(await p.locator("#categoryRows .item").count(), 1);
    await btn("返回项目概览").click();
    await snap("desk-a");
    await p.evaluate(() => setTheme("b"));
    await snap("desk-b");
    await navigate(p, "account");
    await p.locator("[name=mode][value=light]+span").click();
    await btn("应用").click();
    await p.locator("#settings [role=status]").filter({hasText:"已保存"}).waitFor();
    await navigate(p, "map");
    await p.reload();
    await p.locator("body.b.light #map").waitFor();
    await snap("light-b");
    await p.evaluate(() => setTheme("a"));
    await snap("light-a");
    await navigate(p, "list");
    await snap("listing");
    await navigate(p, "home");
    await snap("home");
    await navigate(p, "chat");
    await p.locator("#desk textarea").waitFor();
    await p.goBack();
    await p.locator(".ws-home").waitFor();
    await p.goForward();
    await p.locator("#desk textarea").waitFor();
    await navigate(p, "list");
    await navigate(p, "map");
    for (const [w, h] of [
      [1280, 800],
      [1110, 760],
      [915, 720],
      [768, 1024],
      [390, 844],
      [320, 568],
    ]) {
      await p.setViewportSize({ width: w, height: h });
      await p.evaluate(() => setTheme("a"));
      await snap("a" + w);
      await p.evaluate(() => setTheme("b"));
      await snap("b" + w);
    }
    await p.setViewportSize({ width: 390, height: 844 });
    await navigate(p, "home");
    await snap("mobile-home");
    await p.locator("#wsChanges [data-cmd^=openRecent]").first().click();
    await p.locator("aside [data-cmd=dismiss]").click();
    await navigate(p, "map");
    // Dismissing details keeps the recent record selected. Return to the
    // project root before looking for a different category.
    await p.locator('.branch-trail [data-path="0"]').click();
    await close();
    await p.locator('[data-node="experience"]').click();
    await p.locator("#categoryRows .item").first().click();
    await snap("detail");
    await btn("编辑").click();
    await snap("edit");
    await close();
    await close();
    await navigate(p, "list");
    await snap("phone-list");
    await navigate(p, "clients");
    await snap("clients");
    await close();
    await navigate(p, "account");
    await btn("空间与成员").click();
    await snap("spaces");
    const nextProject = "第二空间-" + Date.now();
    await p.locator("#newSpace input").fill(nextProject);
    await btn("新建项目").click();
    await p.locator(".crumb-project").getByText(nextProject).waitFor();
    await navigate(p, "account");
    await btn("空间与成员").click();
    await p
      .locator(".spaces [data-project]")
      .filter({ hasText: project })
      .click();
    await p
      .locator(".crumb-project")
      .getByText(project, { exact: false })
      .first()
      .waitFor();
    await navigate(p, "account");
    await btn("退出登录").click();
    await p.locator("#signin").waitFor();
    assert.deepEqual(errors, []);
    console.log("Studio workflow passed");
  } finally {
    await b.close();
  }
})().catch((e) => {
  console.error(e.message);
  process.exitCode = 1;
});
