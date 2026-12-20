// Two isolated browser sessions, synthetic private kits only.
const {chromium} = require("playwright"), assert = require("node:assert/strict");
const origin = process.argv[2];
assert(/^https:\/\/127\.0\.0\.1:\d+$/.test(origin));
const kits = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH ||
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args:["--disable-background-networking"]});
  const errors=[];
  try {
    const pages = [];
    for (const [user,key,code,password] of kits) {
      const p = await browser.newPage({ignoreHTTPSErrors:true, viewport:{width:1330,height:910}});
      pages.push(p);
      p.setDefaultTimeout(6300);
      p.on("pageerror", e => errors.push(e.name));
      p.on("request", r => {
        if (!r.url().startsWith(origin + "/") ||
            [key,code].some(s => (r.url() + (r.postData()||"")).includes(s))) errors.push("private file sent");
      });
      p.on("dialog",d=>d.accept());
      await p.goto(origin+"/#clients");
      await p.click("#member-open");
      const file = (name,body) => ({name,mimeType:"text/plain",buffer:Buffer.from(body)});
      await p.setInputFiles("#kit-files",[file("Recall.key",key),file("activation.code",code)]);
      await p.fill("#password",password);
      await p.fill("#confirmation",password);
      await p.click("#signin [type=submit]");
      await p.waitForSelector("#member-ready");
      assert.equal(await p.textContent(".signin-panel strong"),user);
      await p.click("#member-ready");
      await p.waitForSelector("#addDevice button");
      assert.equal(await p.locator(".device-card").count(),0);
      await p.fill("#addDevice input",user+" machine");
      await p.click("#addDevice button");
      await p.waitForSelector("#deviceGrant");
      await p.keyboard.press("Escape");
      await p.waitForSelector(".device-card");
      assert.equal(await p.locator(".device-card").count(),1);
      assert((await p.textContent(".device-card")).includes(user+" machine"));
    }
    const p=pages[0], [user,,,password]=kits[0];
    await p.click(".device-card summary");
    await p.click("[data-device=rotate]");
    await p.waitForSelector("#deviceGrant");
    await p.keyboard.press("Escape");
    await p.click('#settingsNav [data-cmd="route account"]');
    await p.click("#change-member-password");
    for(const k of ["current","password","confirm"])
      await p.fill('#member-password input[name="'+k+'"]',k==="current"?password:password+"z");
    await p.click("#member-password [type=submit]");
    await p.click("#show-recovery");
    const recovery=await p.textContent(".member-receipt code");
    await p.click("#member-ready");
    await require("./navigation.cjs")(p,"account");
    await p.click("#settingsAccount [data-cmd=logout]");
    await p.click("#member-reset");
    await p.fill("#member-name",user);
    await p.fill("#member-code",recovery);
    for(const id of ["#password","#confirmation"]) await p.fill(id,password+"x");
    await p.click("#signin [type=submit]");
    await p.click("#member-ready");
    await require("./navigation.cjs")(p,"account");
    await p.click("#settingsAccount [data-cmd=logout]");
    await p.fill("#member-name",user);
    await p.fill("#password",password+"x");
    await p.click("#signin [type=submit]");
    await p.waitForSelector("#shell");
    await p.goto(origin+"/#clients");
    await p.click(".device-card summary");
    await p.click("[data-device=revoke]");
    await p.waitForSelector(".device-card",{state:"detached"});
    await pages[1].reload();
    await pages[1].waitForSelector(".device-card");
    assert.equal(await pages[1].locator(".device-card").count(),1);
    assert.deepEqual(errors,[]);
    console.log("HTTPS member onboarding, device isolation, password change, recovery and login OK");
  } finally { await browser.close(); }
})().catch(e=>{console.error(e.name,e.message.split("\n").slice(0,4).join(" "));process.exitCode=1});
