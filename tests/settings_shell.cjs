// Synthetic Studio shell. Serve only assets from this checkout and mock all API traffic.
"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

const origin = "https://studio.invalid/";
const pair = data => ({ flash: structuredClone(data), astra: structuredClone(data) });
async function check(browser, theme) {
  const page = await browser.newPage({ viewport: {width: 1366, height: 880}, serviceWorkers: "block" });
  page.setDefaultTimeout(4500);
  const errors = [], writes = [], user = "合成用户", project = "演示空间", id = "a".repeat(32);
  page.on("pageerror", e => errors.push(e.message));
  const note = { owner:user, scope:"private", title:"装订要求", body:"合成内容", updated:"2026-12-11T08:00:00Z",
    client:"演示程序", kind:"fact", status:"active", id, revision:1, related:[] };
  const state = { project, user, prefs:{theme, mode:theme === "a" ? "dark" : "light"}, version:"1",
    clients:[], calls:[], notes:[note,{...note,id:"b".repeat(32),owner:"其他成员",title:"不可见的记录"}],
    personal_login:true, model:"演示向量模型", dimensions:384 };
  const overview = { owner:user, project, mode:"managed", generation:3, suspended:false,
    exceptions:{capture:true,private:0,plans:0,briefs:[],patrol:false}, connections:[],
    providers:[{key:"astra",configured:true,authorized:true,model:"Astra"}],
    learning:{version:1,queue:{},items:[]}, usage:{total_tokens:0}, events:{}, managed:{}, settings_version:"b".repeat(64),
    cadence:{review_days:7,conflict_days:1}, archive:{available:true,enabled:false,pending:false,count:0,error:""},
    daily:{hour:3,next:Math.round(Date.now()/1000)+3600,active:true,enabled:true,available:true,recent:[]} };
  const options=[{slot:"flash",model:"fast",host:"small.invalid"},{slot:"astra",model:"strong",host:"strong.invalid"}];
  overview.roles=Object.fromEntries(options.map(({slot})=>[slot,{slot,options,available:true,valid:true}]));
  overview.sota={...overview.roles.astra,automatic:true,drafts:true};
  overview.gateway={accounts:[],routes:[]};
  const agent = { providers:pair({host:"synthetic.invalid"}), plans:[], watch:false, local_only:[],
    usage:pair({ok:0,errors:0,inputs:0,outputs:0,calls:0,missing:0,by_day:{"2026-12-17":0},estimated_usd:null}),
    budgets:pair({tokens:0,token_limit:5000,calls:0,call_limit:20,reserved:0}),
    limits:{...pair({calls:20,tokens:5000,input_rate:null,output_rate:null}),task_tokens:3000,rounds:1,unlimited:true},
    previous:"d".repeat(64), worker:{running:true,pending:0} };
  let loseReceipt = false, hold;
  await page.route("**/*", async route => {
    const req = route.request(), uri = new URL(req.url()).pathname, json = data => route.fulfill({json:data});
    if (!req.url().startsWith(origin)) { errors.push("unexpected request"); return route.abort(); }
    if (/^\/(?:\w+\.(?:css|js))?$/.test(uri))
      return route.fulfill({path:path.join(__dirname,"../studio",uri === "/" ? "index.html" : uri)});
    if (uri === "/studio/session") return json({session:"synthetic-session"});
    if (uri === "/studio/state") return json(state);
    if (uri === "/studio/version") return json({version:state.version});
    if (uri === "/studio/preferences") {
      state.prefs = req.postDataJSON();
      writes.push("preferences");
      return json(state.prefs);
    }
    if (uri === "/studio/spaces") return json({projects:[project],members:[{user,role:"owner"}]});
    const body = req.postDataJSON() || {};
    if (uri === "/studio/model-gateway") {
      if(body.op==="list") return json({models:[{id:"demo",label:"demo"}]});
      if(body.op==="test") return json({receipt:"proof",model:"demo"});
      if(body.op==="save") {
        assert.equal(body.receipt,"proof");
        overview.gateway.routes.push({slot:"custom-1",model:"demo",host:"models.invalid",account:"",channel:"Chat",ref:"test"});
        return json({slot:"custom-1"});
      }
      throw Error("unexpected gateway operation");
    }
    if (uri === "/studio/automation" && body.op === "overview") {
      if (hold) { await hold; return route.fulfill({status:401,json:{}}); }
      return json(overview);
    }
    if (uri === "/studio/learning" && body.op === "overview")
      return json({version:1,enabled:true,policy:"balanced",threshold:.94,model:"rules",providers:[],clients:[],queue:{},usage:{}});
    if (uri === "/studio/agent") {
      if (body.op === "overview") return json(agent);
      if (body.op === "settings") {
        writes.push("budget");
        agent.limits = body.limits;
        if (loseReceipt) return route.abort();
        return json(agent);
      }
      if (body.op === "private") {
        writes.push("protection");
        agent.local_only = body.enabled ? [body.note] : [];
        return json(agent);
      }
    }
    if (uri === "/studio/devices" && body.op === "list") return json({devices:[]});
    if (uri === "/studio/dossier") return json({version:1, items:[]});
    if (uri === "/studio/discovery" && body.op === "overview")
      return json({enabled:true, groups:[], providers:[], version:"mock"});
    if (uri === "/studio/caretaker") return json({clients:[],automation:{},providers:{},share:[],eligible:[]});
    errors.push("unexpected endpoint " + uri);
    return route.fulfill({status:404,json:{}});
  });
  const loc = s => page.locator(s);
  const tab = key => loc(`#settingsNav [data-cmd="route ${key}"]`);
  const current = async key => {
    await loc(`#settingsNav [data-cmd="route ${key}"][aria-current=page]`).waitFor();
    assert.equal(await loc("#settingsNav button").count(), 4);
    assert.equal(await loc("#rail [aria-current=page].ws-user").count(), 1);
    const {x,width} = await loc("#settingsNav").boundingBox();
    assert.equal(await loc("#page").evaluate(n => n.scrollWidth - n.clientWidth), 0);
    return {x,width};
  };
  const shot = async name => {
    if (!process.env.AGENT_OUT) return;
    await page.evaluate(() => Promise.all(document.getAnimations().map(a => a.finished.catch(() => {}))));
    await page.screenshot({path:path.join(process.env.AGENT_OUT,`shell-${theme}-${name}.png`)});
  };
  try {
    await page.goto(origin + "#assistant");
    await loc("#ac-query").waitFor();
    assert.equal(await loc("#rail [data-cmd='route home'][aria-current]").count(), 1);
    assert.equal(await loc("#rail [data-cmd='route clients'], #rail [data-cmd='route plans']").count(), 0);
    await loc("#rail .ws-user").click();
    const initial = await current("settings");
    const links = loc(".settings-index button");
    await links.first().waitFor();
    assert.deepEqual(await links.evaluateAll(rows=>rows.map(n=>n.dataset.cmd)),
      ["writing","daily","sota","retrieval","limits","advanced"].map(k=>"route "+k));
    assert.match(await links.nth(0).innerText(),/按置信度入库/);
    assert.match(await links.nth(1).innerText(),/03:00/);
    assert.match(await links.nth(2).innerText(),/SOTA 规划.*Flash 执行/);
    await shot("index");
    await tab("settings").focus();
    await page.keyboard.press("ArrowDown");
    assert(await tab("clients").evaluate(n=>document.activeElement===n));
    await links.first().click();
    await loc("#settingsWriting").waitFor();
    assert(!await loc("[name=threshold]").isVisible());
    await loc("#agentConsole .ac-meta button").click();
    await links.nth(2).click();
    await current("settings");
    await loc("#settingsSota").waitFor();
    assert.equal(await loc("#settingsBody .settings-row").count(),0);
    assert.equal(await loc("#settingsBody .settings-fold[open]").count(), 0);
    await shot("settings");
    await loc("[data-gateway=api]").click();
    await loc("#mg-base").fill("https://models.invalid");
    await loc("#mg-key").fill("synthetic-demo-key");
    await page.keyboard.press("Tab");
    await page.waitForFunction(()=>document.querySelector("#mg-model").value==="demo");
    await loc("#mg-test").click();
    await loc("#mg-save:enabled").waitFor();
    await loc("#mg-wire").selectOption("astra");
    assert(await loc("#mg-save").isDisabled());
    await loc("#mg-test").click();
    await loc("#mg-save:enabled").waitFor();
    await shot("model-api");
    await loc("#mg-save").click();
    await loc("[data-gateway=remove]").waitFor();
    assert.equal(await loc("#mg-key").count(),0);
    await page.setViewportSize({width:390,height:844});
    await loc("[data-gateway=login]").click();
    await loc("#mg-start").waitFor();
    assert(await loc("#modal").evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await shot("chatgpt");
    await page.keyboard.press("Escape");
    await page.setViewportSize({width:1366,height:880});
    for (const [key, marker] of [["clients","#deviceManager"],["privacy","#settingsPrivacy"],["account","#settings"]]) {
      await tab(key).click();
      await loc(marker).waitFor();
      assert.deepEqual(await current(key), initial);
      await shot(key);
    }
    await loc("#change-member-password").click();
    await loc("#member-password").waitFor();
    await page.keyboard.press("Escape");
    await loc("#settingsAccount .local-models summary").click();
    await loc("#settingsAccount .local-models dl").waitFor();
    await loc("#settingsAccount [data-cmd=spacesDialog]").click();
    await loc("#modal .spaces").waitFor();
    await page.keyboard.press("Escape");
    assert.deepEqual(writes, []);
    const other = theme === "a" ? "b" : "a";
    await loc(`#settings [name=theme][value=${other}] + span`).click();
    await loc("#settings [name=mode][value=system] + span").click();
    await loc("#settings [type=submit]").click();
    await page.evaluate(() => lastPrefs);
    assert.deepEqual(state.prefs, {theme:other, mode:"system", view:0});
    await page.reload();
    await current("account");
    assert.equal(await loc("#settings [name=theme]:checked").inputValue(), other);
    assert.equal(await loc("#settings [name=mode]:checked").inputValue(), "system");
    await tab("privacy").click();
    await loc("#settingsPrivacy [data-cmd='route private']").click();
    await loc("#ac-filter").fill("装订");
    assert.doesNotMatch(await loc("#agentConsole").innerText(), /不可见的记录/);
    page.once("dialog", d => d.dismiss());
    await loc("[data-ac=protect]").click();
    assert.deepEqual(writes, ["preferences"]);
    page.once("dialog", d => d.accept());
    await loc("[data-ac=protect]").click();
    await loc("[data-ac=protect][aria-pressed=true]").waitFor();
    await page.goBack();
    await loc("#settingsPrivacy").waitFor();
    await page.goForward();
    await loc("[data-ac=protect][aria-pressed=true]").waitFor();
    await page.keyboard.press("Escape");
    await loc("#settingsPrivacy").waitFor();
    for (const key of ["access","share","projects"]) {
      await loc(`#settingsPrivacy [data-cmd="route ${key}"]`).click();
      await page.waitForURL(origin+"#"+key);
      await loc(key === "projects" ? "#addRecord" : "#dkPanel h3").first().waitFor();
      await page.goBack();
      await loc("#settingsPrivacy").waitFor();
    }
    await page.goto(origin+"#plans");
    await loc("#settingsPlans").waitFor();
    await current("settings");
    await page.goto(origin+"#limits");
    await loc("#settingsLimits").waitFor();
    assert(await loc("#ac-limits [name=unlimited]").isChecked());
    assert(await loc("[name=flashCalls]").isVisible());
    await shot("global-budget");
    await loc("#ac-limits [name=unlimited]").uncheck();
    assert(await loc("#settingsRates").isVisible());
    await loc("#ac-limits [name=unlimited]").check();
    await loc("[name=flashCalls]").fill("29");
    await loc("#ac-limits [type=submit]").click();
    await loc("#ac-limits [role=status]").getByText(/已保存/).waitFor();
    assert.equal(agent.limits.unlimited,true);
    loseReceipt = true;
    await loc("[name=flashCalls]").fill("32");
    await loc("#ac-limits [type=submit]").click();
    await loc(".ac-error").getByText(/已重新读取/).waitFor();
    assert.equal(await loc("[name=flashCalls]").inputValue(),"32");
    let release;
    hold = new Promise(resolve => { release = resolve; });
    const late = page.waitForResponse(r => r.url().endsWith("/studio/automation") && r.status() === 401);
    const start = page.waitForRequest(r => r.url().endsWith("/studio/automation"));
    await tab("settings").click();
    await start;
    await tab("account").click();
    release();
    await late;
    await current("account");
    assert.deepEqual(writes, ["preferences","protection","budget","budget"]);
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args:["--disable-background-networking","--disable-sync"],
  });
  try {
    for (const theme of ["a","b"]) await check(browser, theme);
    console.log("Studio settings shell OK (synthetic, both layouts)");
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
