// Launched by settings_live.py. No external hosts and no persisted login.
const {chromium} = require("playwright");
const fs = require("node:fs"), assert = require("node:assert/strict");
const path = require("node:path"), navigate = require("./navigation.cjs");
const [port, key, ids] = JSON.parse(fs.readFileSync(0, "utf8"));
assert(Number.isInteger(port) && port > 0 && port < 65536);
const origin = "http://127.0.0.1:" + port;
const output = process.env.AGENT_OUT;
if (output) fs.mkdirSync(output,{recursive:true});

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH ||
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",args:["--disable-background-networking"]});
  const p = await browser.newPage({viewport:{width:1366,height:886},reducedMotion:"reduce"});
  p.setDefaultTimeout(6000);
  const errors = [];
  p.on("pageerror", e => errors.push(e.message));
  p.on("dialog", d => d.accept());
  await p.route("**/*", r => {
    if (r.request().url().startsWith(origin+"/")) return r.continue();
    errors.push("unexpected request");
    return r.abort();
  });
  await p.addInitScript(token=>sessionStorage.setItem("recall-session",token),key);
  const loc = s=>p.locator(s);
  const btn = op=>loc('button[data-setting="'+op+'"]');
  const show = async id=>{
    const route={settingsRetrieval:"retrieval",settingsDaily:"daily"}[id];
    if(route) await navigate(p,route);
    await loc("section#"+id).waitFor();
  };
  const overview = async () => {
    const result = await p.request.post(origin+"/v1/studio/automation",
      {headers:{Authorization:"Bearer "+key},data:{op:"overview"}});
    assert.equal(result.status(),200);
    return result.json();
  };
  const snap = async name=>{
    assert.doesNotMatch(await loc("#page").innerText(),/其他成员的私人说明|隔离样本/);
    assert(!await p.evaluate(()=>[...document.querySelectorAll("#page,.ws-settings,#settingsNav,.device-list,.au-controls")]
      .some(n=>n.scrollWidth>n.clientWidth+2)),name+" overflows");
    if (output) await p.screenshot({path:path.join(output,name+".png")});
  };
  async function change(op, click = btn(op), api="automation") {
    const receipt = p.waitForResponse(r=>r.url()===origin+"/v1/studio/"+api &&
       r.request().method()==="POST" && r.request().postDataJSON().op===op);
    await click.click();
    assert.equal((await receipt).status(),200,op);
    if (api==="automation") await loc("#agentConsole:not([aria-busy]) .au-controls").waitFor();
    return overview();
  }
  try {
    await p.goto(origin+"/#settings");
    await btn("suspend").waitFor();
    assert.deepEqual(await loc("#settingsNav button").allTextContents(),["自动记忆","设备与密钥","隐私与例外","账户与外观"]);
    const first = await overview();
    assert.equal(await loc(".au-controls > details[open]").count(),0);
    assert(await loc(".settings-global button:visible").count()>=2);
    assert.equal(await loc(".settings-index button").count(),6);
    assert.match(await loc(".settings-index").innerText(),/全库整理.*03:00/);
    assert.equal(await loc(".au-controls form").count(),0);
    await snap("settings");
    assert.equal(first.deep_lookup.granted,0);
    assert.equal(first.deep_lookup.eligible.length,4);
    await show("settingsRetrieval");
    const consented = await change("deep_lookup");
    assert.deepEqual(consented.deep_lookup.active, first.deep_lookup.eligible);
    assert.equal(consented.optimization.enabled,false);
    assert.equal(consented.optimization.available,true);
    const optimizing = await change("optimization");
    assert(optimizing.optimization.active && optimizing.optimization.connections===4);
    assert.equal(optimizing.optimization.policy.id,"");

    for (const label of ["工作室 MacBook Pro", "工作室 Mac mini", "开发助手", "笔记助手"])
      assert((await loc("#au-deep-lookup").innerText()).includes(label));
    await snap("deep-lookup");
    const stopped = await change("deep_lookup");
    assert.equal(stopped.deep_lookup.granted,0);
    assert.equal(stopped.optimization.enabled,false);
    assert(first.daily.full_read && first.daily.active && first.daily.hour===3);
    assert.equal(first.connections.filter(c=>c.authorized && c.effective).length,4);

    await show("settingsDaily");
    let d = await change("daily_pause");
    assert(d.daily.paused && d.daily.full_read && !d.daily.active && !d.suspended);
    await navigate(p,"settings");
    d = await change("suspend");
    assert(d.suspended && d.daily.paused && d.daily.full_read && d.mode==="paused");
    assert(d.connections.every(c=>!c.effective && c.authorized===ids.includes(c.id)));
    await p.reload();
    await btn("suspend").filter({hasText:"恢复"}).waitFor();
    await snap("paused");
    d = await change("suspend");
    assert(!d.suspended && d.mode==="managed" && d.daily.paused && !d.daily.active);
    assert.equal(d.generation,first.generation);
    await show("settingsDaily");
    d = await change("daily_pause");
    assert(d.daily.active && d.daily.full_read && !d.daily.paused);
    await loc('form[data-setting=astra_daily] select').selectOption("6");
    d = await change("astra_daily",loc('form[data-setting=astra_daily] [type=submit]'));
    assert(d.daily.full_read && d.daily.hour===6 && d.daily.active);
    await navigate(p,"privacy");
    await loc("#settingsPrivacy").waitFor();
    await snap("privacy");
    await show("settingsGrants");
    assert.match(await loc(".au-privacy").innerText(),/普通托管已授权 4 个已配对来源和 0 条存量记忆[\s\S]*全库读取已单独授权/);
    await snap("grants");
    await navigate(p,"account");
    await loc("#settingsAccount").waitFor();
    const oldTheme = await loc('#settings [name=theme]:checked').inputValue();
    const nextTheme = oldTheme==="a"?"b":"a";
    await loc('#settings [name=theme][value='+nextTheme+'] + span').click();
    await loc('#settings [name=mode][value=light] + span').click();
    await loc("#settings .primary").click();
    await loc("#settings [role=status]").filter({hasText:"已保存"}).waitFor();
    await p.reload();
    await loc("body."+nextTheme+".light #settingsAccount").waitFor();
    await snap("account");
    await navigate(p,"settings");
    await btn("suspend").waitFor();
    await show("settingsDaily");
    assert.equal(await loc('form[data-setting=astra_daily] select').inputValue(),"6");
    await snap("other-layout");
    await p.goto(origin+"/#retrieval");
    await loc("#settingsRetrieval").waitFor();
    await change("deep_lookup");
    assert.equal((await change("optimization")).optimization.active,true);
    await loc("#au-optimization").scrollIntoViewIfNeeded();
    await snap("optimization-other");
    assert.equal((await change("optimization")).optimization.enabled,false);
    await change("deep_lookup");
    await navigate(p,"clients");
    const clients=loc(".device-host [data-connection]");
    await clients.first().waitFor();
    assert.equal(await clients.count(),10);
    const hosts=loc(".device-host");
    assert.equal(await hosts.count(),3);
    const declared=hosts.filter({hasText:"移动工作机"});
    assert.equal(await declared.locator('[data-harness="Codex"] .device-client:visible').count(),2);
    assert.equal(await declared.locator(".device-history").count(),1);
    assert.match(await declared.innerText(),/归组前检索 1 次/);
    assert.equal(await declared.locator(".device-client").filter({hasText:"MCP ·"}).count(),1);
    assert.equal(await declared.locator(".device-client").filter({hasText:"归组后暂无调用"}).count(),1);
    for (const h of await hosts.filter({hasNotText:"移动工作机"}).all()) {
      assert.deepEqual(await h.locator(".harness-group").evaluateAll(a=>a.map(n=>n.dataset.harness)),["Codex","Hermes"]);
    }
    assert.equal(await loc(".device-client:visible").count(),6);
    assert.equal(await loc(".device-unlinked .device-client").count(),1);
    assert.equal(await loc(".device-service").count(),1);
    await loc(".device-service summary").click();
    await loc(".device-service .device-client").scrollIntoViewIfNeeded();
    await snap("legacy");
    await loc(".device-service summary").click();
    await loc("#deviceManager h3").scrollIntoViewIfNeeded();
    assert(!await loc("#addDevice").isVisible());
    assert.equal(await loc(".device-card").count(),0);
    await snap("clients");
    const mini=hosts.filter({hasText:"工作室 Mac mini"});
    await mini.locator(".harness-more summary").click();
    assert.equal(await mini.locator('[data-harness="Hermes"] .device-client:visible').count(),5);
    await snap("profiles");
    await mini.locator(".host-title").click();
    await loc("[data-refresh-devices]").click();
    await loc("[data-refresh-devices]:enabled").waitFor();
    assert(!await mini.locator(".device-body").isVisible());
    await mini.locator(".host-title").click();
    assert.equal(await mini.locator(".harness-more .device-client:visible").count(),4);
    await loc("[data-add-device]").click();
    assert(await loc("#addDevice input").isVisible());
    await loc("[data-add-device]").click();
    const target = '[data-connection="'+ids[0]+'"]';
    await loc(target+' [data-cmd^="learning clients"]').click();
    const row = loc(".lm-client"+target);
    await row.waitFor();
    assert.equal(await loc(".lm-client").count(),1);
    assert(await row.evaluate(el=>document.activeElement===el));
    await row.getByRole("button",{name:"关闭",exact:true}).click();
    d = await change("client",loc('[data-learn=confirm]'),"learning");
    assert(!d.connections.find(c=>c.id===ids[0]).effective);
    assert.equal(d.connections.filter(c=>c.effective).length,3);
    assert(d.daily.full_read);
    await p.goto(origin+"/#writing");
    await loc("#settingsWriting").waitFor();
    assert.match(await loc(".settings-global").innerText(),/3 个连接可采集/);
    assert.equal((await overview()).connections.filter(c=>c.effective).length,3);
    await p.goto(origin+"/#access");
    const perKey=loc("#dkClientAccess");
    await perKey.waitFor();
    assert(!await perKey.evaluate(el=>el.open));
    await perKey.locator(":scope > summary").press("Enter");
    assert(await perKey.locator(".dk-entry").first().isVisible());
    await p.goto(origin+"/#curator");
    await loc('.ag-watch [data-cmd="route maintenance"]').click();
    await loc('#settingsMaintenance [data-ac="watch"]').waitFor();
    assert(await loc("#settingsAdvanced").isVisible());
    await navigate(p,"settings");
    // A global selection can only include the three remaining signed bindings.
    const editMode = loc('.settings-global [data-cmd="automation"]');
    const commit = async () => {
      await loc(".au-buttons .primary:enabled").click();
      await loc("#modal").waitFor({state:"hidden"});
      await editMode.waitFor();
      return overview();
    };
    await editMode.click();
    await loc("#au-source-list > summary").click();
    await loc('#modal input[name=source]').first().uncheck();
    d = await commit();
    assert.equal(d.connections.filter(c=>c.authorized).length,2);
    await editMode.click();
    const all=loc('#modal input[name=allSources]');
    await all.waitFor();
    assert(await all.evaluate(el=>el.indeterminate));
    await all.click();
    d = await commit();
    assert.deepEqual(d.connections.filter(c=>c.authorized).map(c=>c.id).sort(),ids.slice(1).sort());
    assert.equal(d.deep_lookup.granted,0);
    assert.equal(d.optimization.enabled,false);
    assert(d.daily.full_read && d.daily.hour===6);
    assert.deepEqual(errors,[]);
    console.log("Studio + SQLite OK · daily / suspend / resume / 4 → 3 sources / bulk 2 → 3 / no new deep lookup / both layouts");
  } catch (error) {
    if(output) await p.screenshot({path:path.join(output,"failure.png")});
    if(errors.length) console.error(errors);
    throw error;
  } finally {
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1});
