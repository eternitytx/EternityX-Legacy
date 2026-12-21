// Browser contract for the reusable controls. Static Studio assets and synthetic
// snapshots only. No real account, profile, database, model or network.
"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { chromium } = require("playwright");
const origin = "https://studio.invalid/";
const id = n => n.toString(16).padStart(32, "0");
const provider = key => ({key, model:key, configured:true, authorized:true});
const clients = [1,2].map(n=>({id:id(n), client:"测试端 "+n, channel:n===1?"codex":"hermes",
  program:n===1?"Codex":"Hermes",agent:"助手 "+n,device:"合成电脑", enabled:true, eligible:true,
  authorized:n===1,paired:true,effective:true,events:n}));
const state = {version:1,user:"测试成员",project:"示例空间",prefs:{theme:"b",mode:"light"},notes:[],calls:[],clients:[]};
const model = {version:1,enabled:true,policy:"balanced",threshold:.94,model:"rules",providers:[],clients,
  queue:{queued:0,running:0,failed:0},today:{added:2,updated:1,merged:0,ignored:3},total:0,items:[],offset:0,
  usage:{calls:0,input_tokens:0,output_tokens:0,total_tokens:0,unknown:0}};
const data = {owner:state.user,project:state.project,mode:"managed",suspended:false,resume_mode:"",generation:2,
  settings_version:"b".repeat(64),providers:["astra","flash"].map(provider),connections:clients,
  exceptions:{capture:true,briefs:[],private:0,plans:0},existing:{eligible:5,authorized:2},
  events:{},managed:{},usage:{},learning:{version:1,items:[],queue:model.queue},
  archive:{enabled:true,available:true,count:4,pending:false,error:""},
  cadence:{review_days:7,conflict_days:2},filing:{topics:["青枫"],targets:["校对"],rules:[],recent:[]},
  daily:{enabled:true,available:true,active:true,paused:false,full_read:true,hour:3,recent:[]}};
const errors=[], writes=[], previews=[], dialogs=[];
const options=[{slot:"flash",model:"fast/model",host:"small.invalid"},
  {slot:"astra",model:"reason-v1",host:"strong.invalid"}];
data.roles=Object.fromEntries(options.map(({slot})=>[slot,{slot,options,valid:true,available:true}]));
data.sota={...data.roles.astra,automatic:true,drafts:true,instant:true};
let accept=true, failure="", readbacks=0;

async function dispatch(route) {
  const req=route.request(), uri=new URL(req.url()).pathname;
  const json=(json,status=200)=>route.fulfill({json,status});
  if (!req.url().startsWith(origin)) { errors.push("external request"); return route.abort(); }
  if (/^\/(?:\w+\.(?:css|js))?$/.test(uri))
    return route.fulfill({path:path.join(__dirname,"../studio",uri==="/"?"index.html":uri)});
  if(uri==="/studio/state") return json(state);
  if(uri==="/studio/session") return json({session:"synthetic"});
  if(uri==="/studio/version") return json({version:1});
  if(!["/studio/learning","/studio/automation"].includes(uri)) return json({});
  const q=req.postDataJSON();
  assert(!Object.hasOwn(q,"user") && !Object.hasOwn(q,"project"));
  if(q.op==="overview") {
    readbacks++;
    return json(uri==="/studio/learning"?{...model,limit:q.limit}:data);
  }
  if(q.op==="preview") {
    previews.push(q);
    assert(["managed","local"].includes(q.mode));
    return json({mode:q.mode,current:data.mode,generation:data.generation,providers:data.providers.filter(p=>q.providers.includes(p.key)),
      connections:clients.map(c=>({...c,capture:!data.suspended,cloud:q.sources.includes(c.id)})),
      existing:{eligible:data.existing.eligible,selected:q.preserve_existing?data.existing.authorized:q.existing?data.existing.eligible:0},
      fingerprint:"d".repeat(64),active:5,exceptions:{private:0,processing:0,briefs:[]},note:"已核对范围。"});
  }
  writes.push(q);
  if(q.op==="settings") {
    assert.equal(q.version,model.version);
    Object.assign(model,{enabled:q.enabled,policy:q.policy,threshold:q.threshold,model:q.model});
    data.learning.version=++model.version; data.exceptions.capture=model.enabled;
    return json({ok:true,changed:1});
  }
  assert.equal(q.consent,true);
  if(q.op==="apply") {
    assert.equal(q.fingerprint,"d".repeat(64));
    assert.equal(q.mode,"managed");
    assert(data.suspended);
    for(const p of data.providers) p.authorized=q.providers.includes(p.key);
    if(!q.providers.includes("astra")) Object.assign(data.daily,{enabled:false,full_read:false});
    return json({mode:"paused",suspended:true,generation:data.generation});
  }
  assert.equal(q.settings_version,data.settings_version);
  assert.equal(q.generation,data.generation);
  const issue=failure; failure="";
  if(issue==="conflict") return json({},409);
  if(issue==="lost") return route.abort();
  if(issue==="mismatch") return json({status:"ok"});
  if(q.op==="model_role") {
    assert(options.some(o=>o.slot===q.slot));
    data.roles[q.role].slot=q.slot;
    if(q.role==="astra") data.sota.slot=q.slot;
  } else if(q.op==="suspend") {
    assert.equal(q.paused,!data.suspended);
    data.suspended=q.paused;
    if(q.paused) { data.resume_mode=data.mode; data.mode="paused"; }
    else { data.mode=data.resume_mode; data.resume_mode=""; }
    data.daily.available=!q.paused;
    clients.forEach(c=>c.effective=!q.paused);
  } else if(q.op==="daily_pause") data.daily.paused=q.paused;
  else if(q.op==="optimization") {
    const o=data.optimization;
    assert.equal(q.enabled,!o.enabled);
    Object.assign(o,{active:q.enabled,enabled:q.enabled,reason:q.enabled?"ready":"off"});
  } else if(q.op==="optimization_rollback") {
    const o=data.optimization;
    assert.equal(q.id,o.policy.id);
    Object.assign(o.history[0],{state:"rolled_back",reason:"manual"});
    o.policy={id:"",...o.history[0].before};
  }
  else if(q.op==="astra_daily") {
    assert(Number.isInteger(q.hour));
    data.daily.hour=q.hour; data.daily.enabled=q.enabled;
    if(!q.enabled) data.daily.full_read=false;
  } else if(q.op==="cadence") data.cadence={review_days:q.review_days,conflict_days:q.conflict_days};
  else assert.fail(q.op);
  data.daily.active=data.daily.enabled && !data.daily.paused && !data.suspended;
  data.settings_version=writes.length.toString(16).padStart(64,"0");
  return json({status:"ok"});
}

async function main(){
  const out=process.env.AGENT_OUT;
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args:["--disable-background-networking","--disable-sync"]});
  try {
    const p=await browser.newPage({viewport:{width:1366,height:900},serviceWorkers:"block",reducedMotion:"reduce"});
    p.on("pageerror",e=>errors.push(e.message));
    p.on("dialog",async d=>{ dialogs.push(d.message()); await (accept?d.accept():d.dismiss()); });
    p.setDefaultTimeout(3500);
    await p.route("**/*",dispatch);
    await p.goto(origin+"#learning");
    const loc=s=>p.locator(s);
    await loc("#learning .lm-totals").waitFor();
    assert.equal(await loc(".lm-advanced").count(),0);
    const shot=async name=>{
      if(!out) return;
      fs.mkdirSync(out,{recursive:true});
      await p.evaluate(()=>document.fonts.ready);
      const metrics=await p.evaluate(()=>{
        const rows=[...document.querySelectorAll(".au-settings button,.au-settings input,.au-settings select,.au-settings summary,.au-setting-row,.au-dialog label,.lm-client")].filter(n=>n.offsetWidth);
        return {focus:document.hasFocus(),text:document.body.innerText,rects:rows.map(n=>{
          const box=n.getBoundingClientRect();
          return [n.tagName,n.dataset.setting||n.name||n.innerText.slice(0,16),box.left,box.top,box.width,box.height,getComputedStyle(n).borderRadius];
        })};
      });
      fs.writeFileSync(path.join(out,name+".json"),JSON.stringify(metrics));
      await p.screenshot({path:path.join(out,name+".png")});
    };
    await shot("learning");
    await p.evaluate(key=>window.recallDesk("learning",{lane:"clients",id:key}),id(2));
    await loc("#learning dialog[open]").waitFor();
    assert.equal(await loc("[data-connection]:focus").getAttribute("data-connection"),id(2));
    await shot("connection");
    await p.keyboard.press("Escape");
    // Exercise the controls without depending on which page hosts them.
    await p.evaluate(async()=>{
      const page=document.querySelector("#page");
      page.innerHTML='<div class="ws-content"><div id="agentConsole"></div></div>';
      const host=document.querySelector("#agentConsole");
      window.mountControls=async(privacy=false)=>{
        const live=()=>host.isConnected;
        const d=await window.recallAutomation.read(live);
        d.learningSettings=await window.recallLearning.settings(live);
        window.controls=d;
        host.innerHTML=privacy?window.recallAutomation.privacyView(d):window.recallAutomation.settingsView(d);
      };
      window.changeControls=async selector=>{
        const el=host.querySelector(selector);
        const r=await window.recallAutomation.changeSetting(window.controls,el,()=>el.isConnected);
        if(r?.data) {
          window.controls=r.data;
          host.innerHTML=window.recallAutomation.settingsView(r.data);
        }
        return r?.message;
      };
      await window.mountControls();
    });
    const change=sel=>p.evaluate(s=>window.changeControls(s),sel);
    const save=async sel=>assert.match(await change(sel),/已保存/);
    const body=()=>loc(".au-settings").innerText();
    const fit=async()=>assert.deepEqual(await p.evaluate(()=>[...document.querySelectorAll(
      ".au-settings,.au-settings section,.au-settings button,.au-settings form,.au-models,.lm-policy-detail"
    )].filter(n=>n.clientWidth&&n.scrollWidth>n.clientWidth+1).map(n=>n.className||n.tagName)),[]);
    const suspend="[data-setting=suspend]", pause="[data-setting=daily_pause]", daily="form[data-setting=astra_daily]";
    assert.match(await body(),/全库整理.*03:00/);
    assert.equal(await loc(".au-settings details[open]").count(),0);
    await fit(); await shot("controls-light");
    const visible=async id=>loc("section#"+id).waitFor();
    await loc("#settingsSota:not(details) #model-flash").waitFor();
    await fit(); await shot("model-roles");
    await loc("#model-flash").selectOption("astra");
    accept=false;
    await change('[data-role="flash"]');
    assert(!writes.length); assert(dialogs.at(-1).includes("strong.invalid"));
    accept=true;
    await save('[data-role="flash"]');
    assert.equal(data.roles.flash.slot,"astra"); assert.equal(data.roles.astra.slot,"astra");
    await loc("#settingsSota:not(details) #model-flash").waitFor();
    await p.setViewportSize({width:390,height:844});
    await loc("#model-astra").selectOption("flash");
    await fit(); await shot("model-roles-mobile");
    await save('[data-role="astra"]');
    assert.equal(data.roles.astra.slot,"flash"); assert.equal(data.roles.flash.slot,"astra");
    assert(data.sota.automatic && data.sota.drafts);
    await p.setViewportSize({width:1366,height:900});
    await loc(".settings-global [data-cmd=automation]").click();
    await loc(".au-preview h3").waitFor();
    const all=loc('#modal [name=allSources]');
    assert(await all.evaluate(el=>el.indeterminate));
    assert.deepEqual(previews.at(-1).sources,[id(1)]);
    await all.click();
    await loc(".au-buttons .primary:enabled").waitFor();
    assert.deepEqual(previews.at(-1).sources.sort(),[id(1),id(2)]);
    assert(previews.at(-1).preserve_existing);
    await shot("all-sources");
    await loc("#au-source-list > summary").click();
    await loc('#modal [name=source]').last().uncheck();
    assert(await all.evaluate(el=>el.indeterminate));
    await p.keyboard.press("Escape");
    assert.equal(writes.length,2);
    accept=false; await change(suspend); assert.equal(writes.length,2); accept=true;
    await save(pause); assert(data.daily.paused && data.daily.full_read);
    await visible("settingsDaily");
    await loc("[name=hour]").focus(); await p.keyboard.press("0"); await p.keyboard.press("4");
    if (await loc("[name=hour]").inputValue() !== "4") await loc("[name=hour]").selectOption("4");
    await save(daily); assert.equal(data.daily.hour,4); assert(data.daily.paused&&data.daily.full_read);
    await save(pause); assert(data.daily.active);
    await visible("settingsWriting");
    await loc("#au-learning-advanced summary").click();
    await loc("#au-learning-advanced input").waitFor();
    await loc("[name=threshold]").fill("96");
    await shot("policy"); await save("[data-setting=learning_policy]");
    assert.equal(model.threshold,.96);
    await visible("settingsWriting");
    await loc('[name=policy][value=review]').check();
    await save("[data-setting=learning_policy]");
    assert.equal(model.policy,"review"); assert.equal(model.threshold,.96);
    await save("[data-setting=learning_capture]"); assert(!model.enabled);
    await save("[data-setting=learning_capture]"); assert(model.enabled);
    await visible("settingsAdvanced");
    await loc("[name=review_days]").fill("8");
    await save("[data-setting=cadence]");
    assert.equal(data.cadence.review_days,8);
    await visible("settingsAdvanced");
    for(const selector of ["#au-filing","#au-archive","#au-cadence"]) await loc(selector+" > h3").waitFor();
    await loc("#au-archive").scrollIntoViewIfNeeded();await fit();await shot("advanced");
    await p.evaluate(()=>{document.body.className="a dark";document.querySelector("#page").scrollTop=0});
    await p.setViewportSize({width:1180,height:790});
    await save(suspend); assert(data.suspended && data.archive.enabled && data.daily.full_read);
    await fit(); await shot("controls-dark");
    assert.match(await body(),/恢复智能托管/);
    assert.equal(await loc(pause).count(),0);
    await save(suspend);
    for(const [issue,pattern] of [["lost",/未确认|无法确认/],["conflict",/已变化/],["mismatch",/不一致/]]) {
      const before=writes.length, reads=readbacks;
      failure=issue;
      assert.match(await change(suspend),pattern);
      assert.equal(writes.length,before+1);
      assert(readbacks>reads);
    }
    failure="mismatch";
    assert(await p.evaluate(async selector=>{
      const initial=store.project, result=window.changeControls(selector);
      store.project="另一个空间";
      try { return await result===undefined; } finally { store.project=initial; }
    },suspend));
    const savedDaily={...data.daily};
    const auto="[data-setting=optimization]", undo="[data-setting=optimization_rollback]";
    const base={weight:1,flash:"standard"}, next={weight:1,flash:"anchor"}, version="a".repeat(32);
    data.deep_lookup={granted:1,active:[id(1)],eligible:[id(1)]};
    data.optimization={available:true,enabled:false,active:false,connections:1,reason:"off",
      policy:{id:"",...base},history:[],usage:{reads:0,preflight:0,saved:0,errors:0}};
    await p.evaluate(()=>window.mountControls());
    assert.match(await change(auto),/已开启 SOTA 检索优化/);
    assert.match(dialogs.at(-1),/本地独立验证/);
    assert.equal(await loc(undo).count(),0);
    Object.assign(data.optimization,{policy:{id:version,...next},usage:{reads:20,preflight:5,saved:3,errors:0},
      history:[{id:version,day:"2026-12-17",state:"active",choice:"anchor",before:base,after:next,
        train:12,holdout:10,report:{n:10,before:7,after:8,saved_before:5,saved_after:7,regressions:0,unsafe:0},
        called:true,tokens:null,updated:"2026-12-17T03:00:00+08:00"}]});
    await p.evaluate(()=>window.mountControls());
    await visible("settingsRetrieval");
    await loc(".au-optimization-history > summary").click();
    assert.match(await body(),/首条命中目标 7 → 8/);
    assert.match(await body(),/3 轮省去 Flash/);
    assert.match(await body(),/SOTA 用量未知/);
    await fit(); await shot("optimization");
    failure="mismatch";
    assert.match(await change(undo),/不一致/);
    assert.match(await change(undo),/已回退检索策略/);
    assert.equal(await loc(undo).count(),0);
    assert.match(await change(auto),/已关闭自动优化/);
    delete data.optimization; delete data.deep_lookup;
    await p.evaluate(()=>window.mountControls());
    await save("button[data-setting=astra_daily]");
    assert(!data.daily.enabled && !data.daily.full_read);
    assert.match(dialogs.at(-1),/撤销全库读取授权/);
    await save(daily);
    assert(data.daily.enabled && !data.daily.full_read);
    assert.match(await body(),/普通配对/);
    // A separate synthetic snapshot with an existing full-read grant.
    Object.assign(data.daily,savedDaily);
    await p.evaluate(()=>window.mountControls());
    await save(suspend);
    await p.evaluate(()=>window.mountControls(true));
    await visible("settingsGrants");
    assert.match(await body(),/普通托管已授权/);
    assert.match(await body(),/每日全库整理.*04:00.*已暂停.*全库读取已单独授权/);
    await shot("privacy");
    await loc(".au-settings [data-cmd=automation]").click();
    await loc(".au-preview h3").waitFor();
    assert.equal(await loc('#modal input[name=mode]').count(),0);
    assert.equal(await loc('#modal [name=allSources]').count(),0);
    assert(previews.at(-1).preserve_existing && !previews.at(-1).existing);
    assert(await loc('#modal [name=source]').last().isDisabled());
    await loc('#modal [name=provider][value=astra]').uncheck();
    await loc(".au-buttons .primary:enabled").waitFor();
    assert.match(await loc(".au-preview").innerText(),/撤销全库读取授权/);
    await shot("withdraw");
    await loc(".au-buttons .primary").click(); await loc("#modal").waitFor({state:"hidden"});
    assert.equal(data.mode,"paused"); assert(!data.daily.enabled && !data.daily.full_read);
    assert.equal(writes.at(-1).op,"apply");
    assert(writes.at(-1).preserve_existing);
    assert(!writes.some(q=>q.mode==="paused") && !previews.some(q=>q.mode==="paused"));
    assert(!errors.length,errors.join(", "));
    console.log("OK synthetic settings controls", {writes:writes.length,previews:previews.length,readbacks});
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1});
