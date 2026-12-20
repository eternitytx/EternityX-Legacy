const navigate = require("./navigation.cjs");
// Synthetic Studio state only. Every request is intercepted.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

async function exercise(browser, theme, width) {
  const page = await browser.newPage({ viewport: { width, height: 850 } });
  page.setDefaultTimeout(3500);
  const errors = [],
    writes = [],
    dialogs = [];
  let confirmAction = false,
    fail = 0,
    hold,
    old = false;
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("dialog", (d) => {
    dialogs.push(d.message());
    return confirmAction ? d.accept() : d.dismiss();
  });
  const note = (i, title, status = "draft") => ({
    id: String(i).repeat(32),
    title,
    status,
    owner: "tester",
    revision: i,
    body: title + "<img>内容",
    client: "来源" + i,
    kind: "event",
    related: [],
    scope: "private",
    updated: "2026-10-11T12:00:00Z",
    record: {
      topic: "青枫",
      branch: "feature/run",
      stage: "tested",
      certainty: "reported",
      evidence: "证据" + i,
    },
  });
  const original = note(1, "原条目", "active"),
    candidate = note(2, "新条目"),
    clear = note(3, "无匹配"),
    duplicate = note(4, "重复"),
    multi = note(5, "多匹配"),
    archived = note(6, "已归档证据", "archived"),
    normal = note(7, "普通草稿"),
    other = note(8, "其他原文", "active");
  delete normal.record;
  const match = (n, rule = "title_conflict") => ({
    note: n,
    rule,
    reason: "理由<svg>对照",
  });
  const conflict = { candidate, rule: "conflict", matches: [match(original)] };
  const invalid = {
    ...other,
    title: "禁止显示",
    record: { ...other.record, branch: "main" },
  };
  let items = [
    { candidate: clear, rule: "clear", matches: [] },
    conflict,
    {
      candidate: duplicate,
      rule: "duplicate",
      matches: [match(original, "duplicate")],
    },
    {
      candidate: multi,
      rule: "conflict",
      matches: [match(original), match(other, "property_conflict")],
    },
    {
      candidate: note(9, "不得操作"),
      rule: "conflict",
      matches: [match(original), match(invalid)],
    },
  ];
  let recent = [];
  const state = {
    user: "tester",
    project: "演示",
    prefs: { theme },
    clients: [],
    calls: [],
    library: {},
    notes: [
      original,
      candidate,
      clear,
      duplicate,
      multi,
      archived,
      normal,
      other,
    ],
  };
  const web = theme === "b";
  await page.route("**/*", async (route) => {
    const req = route.request(),
      uri = new URL(req.url()).pathname;
    if (["/", "/branches.js", "/settings.js", "/settings.css", "/workspace.js", "/workspace.css", "/app.js", "/app.css", "/base.css"].includes(uri))
      return route.fulfill({
        path: path.join(
          __dirname,
          "../studio",
          uri === "/" ? "index.html" : uri,
        ),
      });
    const key = web ? uri : uri.replace(/^\/v1/, "");
    const reply = (json, status = 200) => route.fulfill({ json, status });
    if (key === "/login") return reply({ token: "fixture" });
    if (key === "/studio/session") return reply({ session: "fixture" });
    if (key === "/studio/state") return reply(state);
    if (key === "/studio/dossier")
      return reply({ version: 1, items: [original] });
    if (
      key.startsWith("/studio/reviews") ||
      key.startsWith("/studio/record-history/")
    ) {
      if (hold) {
        const get = hold;
        hold = null;
        get(route);
        return;
      }
      if (old) return reply({ detail: "禁止显示" }, 404);
      if (key === "/studio/reviews")
        return reply({ version: 1, items, recent });
      if (key.startsWith("/studio/record-history/")) {
        const n = state.notes.find((x) => key.endsWith("/" + x.id));
        return reply({
          version: 1,
          items: [
            {
              ...n,
              idem: "禁止显示",
              origin: "禁止显示",
              related: ["禁止显示"],
            },
            { ...n, title: "早期证据", revision: 1 },
            { ...invalid, id: n.id },
            { ...n, title: "禁止显示", scope: "shared" },
            { ...n, title: "禁止显示", owner: "someone" },
            { ...n, title: "禁止显示", record: { ...n.record, topic: "其他" } },
          ],
        });
      }
      const body = req.postDataJSON();
      writes.push([key, body]);
      if (fail) return reply({ detail: "禁止显示" }, fail);
      if (key.endsWith("/undo")) {
        items.push(conflict);
        recent = [];
        return reply({ version: 1, undone: true });
      }
      const { candidate: n } = items.find((x) => x.candidate.id === body.id);
      items = items.filter((x) => x.candidate !== n);
      const receipt = "private-receipt-" + n.revision;
      recent.unshift({
        action: body.action,
        candidate: {
          ...n,
          status: body.action === "keep" ? "archived" : "active",
        },
        target:
          body.action === "replace"
            ? { ...original, status: "archived" }
            : null,
        receipt,
      });
      return reply({ version: 1, receipt });
    }
    if (req.method() === "POST" && key.includes("memories")) {
      if (fail) return reply({}, fail);
      const body = req.postDataJSON();
      writes.push([key, body]);
      Object.assign(candidate, {
        title: body.title,
        revision: candidate.revision + 1,
      });
      conflict.matches = [];
      conflict.rule = "clear";
      return reply(candidate);
    }
    return reply({});
  });
  const by = (s) => page.locator(s),
    modal = by("#modal");
  const button = (name) => page.getByRole("button", { name, exact: true });
  const open = () =>
    navigate(page, "projects");
  const close = () => modal.locator('[data-cmd="close"]').click();
  const choose = async (i) =>
    by("#reviewChoice").selectOption({
      label: i.title + " · 青枫 / feature/run",
    });
  const fits = async () =>
    assert(await modal.evaluate((el) => el.scrollWidth <= el.clientWidth));
  const waitText = (t) =>
    modal.getByText(t, { exact: false }).first().waitFor();
  await page.goto((web ? "https" : "http") + "://studio.invalid/#fixture");
  await open();
  await button("证据版本").click();
  await waitText("早期证据");
  assert.doesNotMatch(await modal.innerText(), /禁止显示/);
  await button("返回项目档案").click();
  old = true;
  await button("项目复核").click();
  await waitText("无法读取项目复核");
  old = false;
  await button("重新读取复核列表").click();
  await choose(multi);
  assert.equal(
    await by("[data-review=replace],[data-review=accept]").count(),
    0,
  );
  assert.equal(await by("#comparison article").count(), 3);
  await choose(duplicate);
  assert.equal(
    await by("[data-review=replace],[data-review=accept]").count(),
    0,
  );
  await choose(candidate);
  for (const text of [
    "理由<svg>对照",
    "来源1",
    "来源2",
    "证据1",
    "证据2",
    "原条目<img>内容",
    "新条目<img>内容",
    "feature/run",
  ])
    assert((await by("#comparison").innerText()).includes(text));
  assert.doesNotMatch(await modal.textContent(), /禁止显示|不得操作/);
  assert.equal(await by("#comparison img,#comparison svg").count(), 0);
  await fits();
  await button("采纳并替换").click();
  assert.match(dialogs.at(-1), /原条目.*v1/);
  assert.equal(writes.length, 0);
  confirmAction = true;
  fail = 409;
  await button("采纳并替换").press("Enter");
  await waitText("本次操作未执行");
  assert.equal(await by("[data-review]").count(), 0);
  fail = 0;
  await button("重新读取复核列表").click();
  await choose(candidate);
  await button("采纳并替换").dblclick();
  await waitText("复核已完成");
  assert.equal(writes.length, 2);
  assert.deepEqual(writes.at(-1), [
    "/studio/reviews/resolve",
    {
      id: candidate.id,
      revision: 2,
      action: "replace",
      target_id: original.id,
      target_revision: 1,
    },
  ]);
  assert.doesNotMatch(await modal.innerHTML(), /private-receipt/);
  await button("可撤销（1）").click();
  await by(".review-recent summary").press("Enter");
  await button("撤销复核").click();
  await waitText("已撤销复核");
  assert.deepEqual(writes.at(-1), [
    "/studio/reviews/undo",
    { receipt: "private-receipt-2" },
  ]);
  await choose(clear);
  await button("采纳草稿").click();
  await waitText("复核已完成");
  assert.deepEqual(writes.at(-1)[1], {
    action: "accept",
    id: clear.id,
    revision: 3,
  });
  await choose(duplicate);
  await button("保留原记录，归档草稿").click();
  await waitText("复核已完成");
  assert.deepEqual(writes.at(-1)[1], {
    action: "keep",
    id: duplicate.id,
    revision: 4,
  });
  fail = 409;
  await by(".review-recent summary").first().click();
  await button("撤销复核").click();
  await waitText("本次操作未执行");
  assert.equal(await by("[data-undo]").count(), 0);
  fail = 500;
  await button("重新读取复核列表").click();
  await choose(multi);
  await button("保留原记录，归档草稿").click();
  await waitText("未能确认操作结果");
  assert.doesNotMatch(await modal.innerText(), /禁止显示/);
  const pending = new Promise((resolve) => {
    hold = resolve;
  });
  await button("重新读取复核列表").click();
  const late = await pending;
  await close();
  await open();
  await by("#topics").waitFor();
  const done = page.waitForEvent(
    "requestfinished",
    (r) => r === late.request(),
  );
  await late.fulfill({ status: 401, json: {} });
  await done;
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert(await by("#topics").isVisible());
  await navigate(page, "map");
  const selectStatus = async (status, n) => {
    await by('main [data-cmd="toStatus draft"]').click();
    await by('[data-cmd="changeFilter ' + status + '"]').click();
    await by('.feed [data-cmd="jump ' + n.id + '"]').click();
  };
  await selectStatus("draft", candidate);
  await by('aside [data-cmd^="reviews "]').click();
  await waitText("标题冲突");
  await button("编辑草稿").click();
  assert.equal(await by("[name=title]").inputValue(), candidate.title);
  assert.equal(await by("[name=evidence]").inputValue(), "证据2");
  assert.equal(await button("保存并生效").count(), 0);
  fail = 409;
  await by("[name=title]").fill("保留输入");
  await button("保存草稿并重新复核").click();
  await waitText("请先复制");
  assert.equal(await by("[name=title]").inputValue(), "保留输入");
  assert.equal(await button("保存草稿并重新复核").count(), 0);
  fail = 0;
  await by("#recheckDraft").click();
  await button("编辑草稿").click();
  await by("[name=title]").fill("修订后草稿");
  await button("保存草稿并重新复核").click();
  await waitText("草稿已保存");
  assert.equal(writes.at(-1)[1].status, "draft");
  assert.equal(writes.at(-1)[1].scope, "private");
  assert.equal(writes.at(-1)[1].revision, 2);
  assert.equal(await button("采纳并替换").count(), 0);
  assert.equal(await button("采纳草稿").count(), 1);
  assert.match(await by("#comparison").innerText(), /修订后草稿/);
  await close();
  const dismiss = async () => {
    if (width === 390) await by("aside [data-cmd=dismiss]").click();
  };
  await dismiss();
  await by('.feed [data-cmd="jump ' + normal.id + '"]').click();
  assert.equal(await by('aside [data-cmd^="reviews "]').count(), 0);
  await page.getByRole("button", { name: "复核", exact: true }).click();
  assert.equal(await by("[name=title]").inputValue(), normal.title);
  await close();
  await dismiss();
  await by('[data-cmd="changeFilter archived"]').click();
  await by('.feed [data-cmd="jump ' + archived.id + '"]').click();
  await by("aside").getByRole("button", { name: "证据版本" }).click();
  await waitText("早期证据");
  assert.equal(await by("#recordHistory article").count(), 2);
  assert.doesNotMatch(await modal.innerText(), /禁止显示/);
  assert.equal(await by("#recordHistory button").count(), 0);
  await fits();
  await close();
  old = true;
  await by('aside [data-cmd^="recordHistory "]').click();
  await waitText("无法读取证据版本");
  assert.deepEqual(errors, []);
  await page.close();
}
(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH ||
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    for (const theme of ["a", "b"])
      for (const width of [1440, 390]) await exercise(browser, theme, width);
  } finally {
    await browser.close();
  }
  console.log("Review and evidence browser checks passed");
})();
