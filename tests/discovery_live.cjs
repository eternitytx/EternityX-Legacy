const {chromium}=require("playwright"), assert=require("node:assert/strict"), fs=require("node:fs");
const [port,token]=JSON.parse(fs.readFileSync(0,"utf8"));
(async()=>{
  const b=await chromium.launch({executablePath:process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"});
  try {
    const p=await b.newPage({viewport:{width:1440,height:960}}), errors=[];
    p.setDefaultTimeout(6500);
    p.on("pageerror",e=>errors.push(e.message));
    await p.addInitScript(t=>sessionStorage.setItem("recall-session",t),token);
    await p.goto("http://127.0.0.1:"+port+"/#projects");
    const root=p.locator("#discovery");
    await root.locator("[data-topic]").filter({hasText:"青枫"}).click();
    await root.locator("summary").first().click();
    assert.equal(await root.locator("article").count(),2);
    assert.match(await root.locator("details[open]").innerText(),/部署方案/);
    if(process.env.AGENT_OUT) await p.screenshot({path:process.env.AGENT_OUT+"/discovery.png"});
    await root.locator("[data-discover=reject]").first().click();
    await root.locator("[data-discover=reset]").click();
    await root.locator("[data-topic]").filter({hasText:"2 条关联"}).waitFor();
    await root.locator("[data-discover=disable]").click();
    await root.locator("[data-discover=enable]").waitFor();
    assert.equal(await root.locator("article").count(),0);
    assert.deepEqual(errors,[]);
  }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
