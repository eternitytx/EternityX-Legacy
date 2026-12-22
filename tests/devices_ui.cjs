// Offline device onboarding with synthetic keys and a page-local clipboard.
const {chromium}=require("playwright"), assert=require("node:assert/strict");
const path=require("node:path"), navigate=require("./navigation.cjs");
async function exercise(browser,theme){
  const page=await browser.newPage({viewport:{width:1360,height:900}});
  page.setDefaultTimeout(3000);
  await page.addInitScript(()=>Object.defineProperty(navigator,"clipboard",{value:{writeText:s=>window.copied=s}}));
  const state={version:"fixture",project:"样例",user:"演示人",notes:[],clients:[],calls:[],library:{},prefs:{theme,mode:theme==="a"?"light":"dark"}};
  let claimed=false,devices=[],old=false,approve=false;
  const id="f".repeat(32), key="rka_"+"B".repeat(44), errors=[];
  const child="a".repeat(32), other="c".repeat(32), collision="d".repeat(26)+"aaaaaa";
  const source={computer:"试验机",program:"Codex",channel:"codex",agent:"校对员",
    enabled:true,paired:true,effective:true,client:"专用凭证",updated:"2026-12-01T08:00:00Z"};
  const connections=[
    {...source,id:child,activity:{received:1797480000}},
    {...source,id:other,program:"Hermes",channel:"hermes",agent:"整理员",enabled:false,paired:false,effective:false},
    {...source,id:collision,program:"Codex",agent:"",effective:false,paired:false},
    {...source,id:"e".repeat(32),computer:"",program:"",agent:"排版 <img>",channel:"hermes"},
  ];
  let mode="managed", access="ok", loseWrite=false, writes=0, deferred;
  page.on("pageerror",e=>errors.push(e.message));
  let warning="",legacyWrites=0;
  page.on("dialog",d=>{warning=d.message();return approve?d.accept():d.dismiss();});
  await page.route("**/*",r=>{
    const q=r.request(),url=new URL(q.url()),k=url.pathname.replace(/^\/v1/,"");
    assert.equal(url.hostname,"studio.invalid");
    if(k==="/"||/^\/[a-z]+\.(js|css)$/.test(k))
      return r.fulfill({path:path.join(__dirname,"../studio",k==="/"?"index.html":k)});
    const json=data=>r.fulfill({json:data});
    if(k==="/login") return json({token:"fixture"});
    if(k==="/studio/session") return json({session:"fixture"});
    if(k==="/studio/version") return json({version:state.version});
    if(k==="/studio/state") return json(state);
    if(k==="/studio/clients") {
      legacyWrites++;
      assert.equal(q.postDataJSON().client,"独立助手");
      state.clients.push({...q.postDataJSON(),id:"9".repeat(32)});
      return r.abort();
    }
    if(k==="/studio/clients/"+"9".repeat(32)) {
      legacyWrites++;
      assert.equal(q.method(),"DELETE");
      state.clients=[];
      return r.abort();
    }
    if(k==="/studio/automation") {
      assert.deepEqual(q.postDataJSON(),{op:"overview"});
      if(access==="denied") return r.fulfill({status:403,json:{}});
      const data={project:state.project, owner:access==="other"?"其他人":state.user,mode,
        generation:2,exceptions:{capture:true},managed:{},events:{},usage:{},learning:{items:[]},providers:[],connections:[...connections]};
      if(deferred) return deferred(data,json);
      return json(data);
    }
    if(k!=="/studio/devices") return json({});
    if(old) return r.fulfill({status:old,json:{}});
    const body=q.postDataJSON(),op=body.op;
    if(op==="list") return json({devices});
    if(op==="pair_start") return json({user:state.user,project:state.project,prompt:"pair me",pair:"7".repeat(32),expires_in:600});
    if(op==="pair_status") return json({status:claimed?"claimed":"waiting",device:source});
    if(op==="pair_approve") {
      assert.equal(body.pin,"123456");
      return json({status:"approved"});
    }
    writes++;
    if(loseWrite) return r.abort();
    if(op==="create") assert.deepEqual(body,{op,label:""});
    else assert.deepEqual(body,{op,id});
    if(op==="revoke") {
      connections.splice(connections.findIndex(c=>c.id===child),1);
      return json({devices:devices=[]});
    }
    const token=op==="create"?key:key.replaceAll("B","C");
    devices=[{id,label:"演示备注",computer:"演示机 <img>",system:"测试系统",hardware:"样例",clients:[
      {id:child,program:"Codex",channel:"codex",agent:"开发助手",version:"3.1"},
      {id:"b".repeat(32),program:"演示工具",channel:"mcp",last_seen:"2026-12-04T01:00:00Z"}]}];
    return json({id,token,prompt:"请按 /connect.md 接入",config:JSON.stringify({token}),devices});
  });
  await page.goto((theme==="a"?"http":"https")+"://studio.invalid/#fixture");
  await navigate(page,"clients");
  const l=s=>page.locator(s);
  const byId=id=>l('[data-connection="'+id+'"]');
  const ready=()=>page.waitForFunction(()=>document.querySelector("[data-refresh-devices]")?.disabled===false);
  const reload=async()=>{await l("[data-refresh-devices]").click();await ready();};
  const snap=async name=>{
    const folder=process.env.DEVICE_UI_ARTIFACTS;
    if(folder) {
      const file=path.join(folder,name+"-"+theme);
      await page.screenshot({path:file+".png"});
      require("fs").writeFileSync(file+".txt",await l("#deviceManager,#legacyClients,#deviceGrant").allInnerTexts().then(a=>a.join("\n")));
    }
  };
  await ready();
  await l("[data-pair-device]").click();
  await l("[data-pair-copy]").click();
  assert.equal(await page.evaluate(()=>window.copied),"pair me");
  claimed=true;
  await l("#devicePair input").fill("123456",{timeout:5000});
  await l("#devicePair button[type=submit]").click();
  await l("#devicePair [data-pair-cancel]").filter({hasText:"关闭"}).click();
  await ready();
  assert.equal(await l("#change-member-password,#deviceManager [data-cmd=logout]").count(),0);
  assert.equal(await l(".device-card").count(),0);
  assert.equal(await l(".device-standalone").count(),4);
  assert.match(await byId(child).innerText(),/可采集/);
  assert.match(await byId(child).innerText(),/专用凭证/);
  assert.match(await byId(child).innerText(),/最近上报/);
  assert.match(await byId(other).innerText(),/此连接已关闭/);
  assert.match(await byId(other).innerText(),/暂无上报/);
  assert.match(await byId(collision).innerText(),/Agent 未知/);
  assert.match(await byId(collision).innerText(),/配对已失效/);
  assert.equal(await l(".device-host").count(),3); // The same display name proves nothing.
  assert.match(await l(".device-unlinked > summary").innerText(),/未关联设备 · 1/);
  await l(".device-unlinked > summary").click();
  assert.match(await l(".device-standalone").last().innerText(),/程序未知/);
  assert.equal(await byId(other).locator("button").getAttribute("data-cmd"),"learning clients "+other);
  assert.equal(await l("#deviceManager img").count(),0);
  await l("[data-add-device]").click();
  const boxes=await l("#addDevice input,#addDevice button").evaluateAll(nodes=>nodes.map(n=>{
    const r=n.getBoundingClientRect();
    return [r.y,r.height,getComputedStyle(n).borderRadius];
  }));
  assert.deepEqual(boxes[0],boxes[1]);
  assert.equal(boxes[0][1],40);
  await snap("historical");
  mode="paused";
  await reload();
  assert.match(await byId(child).innerText(),/空间已暂停/);
  mode="managed";
  await l("#addDevice button").click();
  await l("#deviceGrant").waitFor();
  await snap("grant");
  for(const [name,value] of [["prompt","请按 /connect.md 接入"],["config",JSON.stringify({token:key})],["token",key]]){
    await l('[data-copy="'+name+'"]').click();
    assert.equal(await page.evaluate(()=>window.copied),value);
  }
  const download=page.waitForEvent("download");
  await l("[data-download]").click();
  const file=await download;
  assert.equal(require("fs").readFileSync(await file.path(),"utf8"),"请按 /connect.md 接入");
  await file.delete();
  await page.keyboard.press("Escape");
  await l("#deviceGrant").waitFor({state:"detached"});
  await ready();
  assert.equal(await byId(child).count(),1);
  assert.equal(await l(".device-standalone").count(),3);
  const device = l(".device-host:has([data-key-id])");
  assert.equal(await device.locator(".device-client").count(),2);
  assert.match(await device.innerText(),/通用 MCP 不自动采集/);
  assert.match(await device.innerText(),/开发助手/);
  assert.match(await byId(collision).innerText(),/配对已失效/);
  await snap("mixed");
  await l(".device-card summary").focus();
  await page.keyboard.press("Enter");
  await snap("expanded");
  assert.equal(await l(".device-card img").count(),0);
  await l("[data-device=revoke]").click();
  assert.equal(devices.length,1);
  const before=writes;
  approve=loseWrite=true;
  await l("[data-device=rotate]").click();
  await ready();
  assert.equal(writes,before+1);
  assert.match(await l("#deviceManager [role=status]").textContent(),/提交结果未确认/);
  assert.equal(await l("#deviceGrant").count(),0);
  loseWrite=false;
  access="other";
  await reload();
  assert.equal(await l(".device-standalone").count(),0);
  assert.match(await byId(child).innerText(),/采集状态未知/);
  access="denied";
  await reload();
  assert.match(await l("#deviceManager [role=status]").textContent(),/无法核对/);
  assert.doesNotMatch(await l("#deviceManager").innerText(),/整理员/);
  access="ok";
  await reload();
  assert.equal(await l(".device-standalone").count(),3);
  connections[1].computer="超长演示设备名".repeat(10);
  connections[1].agent="A".repeat(60);
  await page.setViewportSize({width:390,height:844});
  await reload();
  await snap("compact");
  assert(await l("#page").evaluate(el=>el.scrollWidth<=el.clientWidth));
  await page.setViewportSize({width:1360,height:900});
  approve=true;
  await l("[data-device=rotate]").click();
  await l("[data-copy=token]").click();
  assert.equal(await page.evaluate(()=>window.copied),key.replaceAll("B","C"));
  await page.keyboard.press("Escape");
  await l("[data-device=revoke]").click();
  await l(".device-card").waitFor({state:"detached"});
  assert.equal(await byId(child).count(),0);
  assert.equal(await l(".device-standalone").count(),3);
  old=403;
  await reload();
  assert.match(await l("#deviceManager [role=status]").textContent(),/无权查看/);
  assert(!await l("#addDevice").isVisible());
  assert(!await l("#addClient").isVisible());
  old=404;
  await l("[data-refresh-devices]").click();
  await l("#addClient").waitFor();
  assert(!await l("#addDevice").isVisible());
  assert(!await l("#addDevice button").isVisible());
  assert.equal(await l(".device-standalone").count(),3);
  await snap("legacy");
  await l("#addClient").scrollIntoViewIfNeeded();
  await snap("advanced");
  await l("#addClient input[name=client]").fill("独立助手");
  await l("#addClient [type=submit]").click();
  const revoke=l(".client-list [data-cmd^=revokeClient]");
  await revoke.waitFor();
  assert.equal(legacyWrites,1);
  assert.match(await l("#notice").textContent(),/签发结果未确认/);
  approve=false;
  await revoke.click();
  assert.match(warning,/独立助手.*999999/);
  assert.equal(legacyWrites,1);
  approve=true;
  await revoke.click();
  await revoke.waitFor({state:"detached"});
  await ready();
  assert.equal(legacyWrites,2);
  assert.equal(await l(".device-standalone").count(),3);
  let release;
  const held=new Promise(resolve=>{
    deferred=(data,send)=>{
      deferred=null;
      release=()=>send(data);
      resolve();
    };
  });
  await l("[data-refresh-devices]").click();
  await held;
  old=false;
  state.user="另一账号";
  connections.length=0;
  await page.evaluate(async()=>{await refresh();clients();});
  await ready();
  await release();
  await page.waitForFunction(()=>document.querySelector("#deviceManager")?.innerText.includes("还没有设备"));
  assert.equal(await l(".device-standalone").count(),0);
  assert(!await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage,document.body.innerHTML]).includes("rka_")));
  assert.deepEqual(errors,[]);
  await page.close();
}
(async()=>{
  const browser=await chromium.launch({executablePath:"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",args:["--disable-background-networking"]});
  try{for(const theme of ["a","b"]) await exercise(browser,theme);}
  finally{await browser.close();}
  console.log("Device onboarding passed in both layouts");
})().catch(e=>{console.error(e);process.exitCode=1});
