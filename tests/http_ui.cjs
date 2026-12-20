const navigate = require("./navigation.cjs");
// Run through http_live.py. The clipboard is always synthetic.
const { chromium } = require("playwright"),
  assert = require("node:assert/strict"),
  cp = require("node:child_process");
const {
  RECALL_DEMO_ORIGIN: origin,
  RECALL_DEMO_URL: base,
  RECALL_EVIDENCE: dest,
  RECALL_DEMO_HOME: home,
} = process.env;
assert(
  dest &&
    home &&
    [origin, base].every((url) => /^http:\/\/127\.0\.0\.1:\d+$/.test(url)),
);
(async () => {
  const browser = await chromium.launch({
    executablePath:
      process.env.CHROME_PATH ||
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--disable-background-networking"],
  });
  try {
    const p = await browser.newPage({
      viewport: { width: 1440, height: 900 },
      colorScheme: "light",
    });
    const errors = [];
    p.on("pageerror", (e) => errors.push(e.name));
    p.on("dialog", (d) => d.accept());
    p.setDefaultTimeout(6000);
    await p.addInitScript(() =>
      Object.defineProperty(navigator, "clipboard", {
        value: {
          writeText: async (s) => {
            window.testCopy = s;
          },
        },
      }),
    );
    const login = cp
      .execFileSync(
        ".runtime/bin/python",
        [
          "-B",
          "-c",
          'import os; from memory import Store; print(Store(os.environ["RECALL_DEMO_HOME"],None).issue("demo","project","Studio","ticket",True,False,60))',
        ],
        { encoding: "utf8" },
      )
      .trim();
    await p.goto(origin + "/#" + login);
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
      await p.waitForTimeout(160);
      const metrics = await p.evaluate(() => {
        const box = document.querySelector("#modal[open]") || document.querySelector("#page");
        const elements = [
          ...box.querySelectorAll(
            ".options,.api-address,fieldset,.client-list,.split,.actions",
          ),
        ].filter((e) => e.offsetWidth);
        const positions = elements.map((e) => e.getBoundingClientRect());
        const controls = [
          ...box.querySelectorAll("fieldset,.check,#netHint,.actions"),
        ]
          .filter((e) => e.offsetWidth)
          .map((e) => e.getBoundingClientRect());
        return {
          width: innerWidth,
          wide: document.documentElement.scrollWidth,
          dialog: Math.round(box.getBoundingClientRect().width),
          overflow: Math.max(
            0,
            ...[box, ...elements].map((e) => e.scrollWidth - e.clientWidth),
          ),
          gap: controls
            .slice(1)
            .map((e, i) => Math.round(e.top - controls[i].bottom)),
          outside: positions.some(
            (r) => r.left < 0 || r.right > innerWidth + 1,
          ),
          exposed: /rka_[a-zA-Z0-9_-]{44}/.test(
            document.body.innerHTML +
              JSON.stringify(localStorage) +
              JSON.stringify(sessionStorage),
          ),
        };
      });
      await p.screenshot({ path: dest + "/" + name + ".png" });
      console.log(name, JSON.stringify(metrics));
      assert(
        metrics.wide <= metrics.width &&
          !metrics.outside &&
          metrics.overflow <= 1 &&
          !metrics.exposed &&
          metrics.gap.every((v) => v >= 0),
      );
    };
    await p.locator(".new").waitFor();
    for (const [w, h, theme] of [
      [1440, 900, "工作台"],
      [390, 844, "星图"],
      [320, 568, "工作台"],
    ]) {
      await p.setViewportSize({ width: w, height: h });
      await btn(theme).click();
      await navigate(p, "clients");
      const form = p.locator("#addClient");
      const label = "接口验证 " + w;
      await form.locator("input[name=client]").fill(label);
      await form.locator("[value=network]+span").click();
      await form.locator("[value=write]+span").click();
      await form.locator("button[type=submit]").scrollIntoViewIfNeeded();
      await snap("clients" + w);
      await btn("生成 API 密钥").click();
      await btn("复制地址").click();
      assert((await p.evaluate(() => window.testCopy)) === base + "/v1");
      await btn("复制密钥").click();
      const key = await p.evaluate(() => window.testCopy);
      assert(/^rka_[a-zA-Z0-9_-]{44}$/.test(key));
      const status = async () =>
        (
          await p.request.get(base + "/v1/capabilities", {
            headers: { "X-API-Key": key },
          })
        ).status();
      assert.equal(await status(), 200);
      await p.locator(".network-grant summary").click();
      await snap("key" + w);
      await close();
      await navigate(p, "clients");
      const row = p.locator(".client-list .split").filter({ hasText: label });
      await row.getByText(/HTTP API · 读写/).waitFor();
      await row.getByRole("button", { name: "撤销" }).click();
      await row.waitFor({ state: "detached" });
      assert.equal(await status(), 401);
      await close();
    }
    assert.deepEqual(errors, []);
    console.log(
      "Both layouts, synthetic clipboard, masked key and per-client revocation OK",
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
