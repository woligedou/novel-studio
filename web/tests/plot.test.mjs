// 独立临时作品、真实浏览器和本机受控模型。禁止使用工作台的正式数据。
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { setTimeout as delay } from 'node:timers/promises'
import path from 'node:path'
import { chromium } from 'playwright-core'
const root=path.resolve('..'), python=process.env.PYTHON||(process.platform==='win32'?'python':'python3')
const executablePath=['C:/Program Files/Google/Chrome/Application/chrome.exe','C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
const fixture=spawnSync(python,['-B','-X','utf8','-c',`import json
from tests.test_plot_service import fixture
from novel_studio.v2.plot_flow import CRITERIA
print(json.dumps([CRITERIA,{k:fixture(dict(stage=k,cursor=0)) for k in ('routes','chain','scene','final')}]))`],{cwd:root,encoding:'utf8',windowsHide:true})
assert.equal(fixture.status,0,fixture.stderr)
const [criteria,values]=JSON.parse(fixture.stdout)
values.chain.scenes.pop()
const temp=mkdtempSync(path.join(root,'.nstest-plot-'))
const calls=[],errors=[]
const exerciseRecheck=process.env.PLOT_RECHECK==='1'
const interruptChief=process.env.PLOT_INTERRUPT_CHIEF==='1'
let chiefCalls=0
const speakerReview=process.env.PLOT_SPEAKER==='1'
if(speakerReview){
  for(const role of ['scene','final'])values[role].content+='船工说：“等等。”'
}
let checksSent=0
const upstream=createServer(async(req,res)=>{
  try{
    let raw='';for await(const part of req)raw+=part
    const data=JSON.parse(raw),role=data.model
    assert(!data.tools&&!raw.includes('旧书纲暗号')&&(role==='chief'||!raw.includes('私密作者想法')))
    if(role==='chief'){
      assert(!raw.includes('草案的秘密')&&!raw.includes('旧目标'))
      if(++chiefCalls===1&&interruptChief){res.destroy();return}
      const proposal={answers:Array(7).fill('私密作者想法'),start:'渡口',targets:[{arc:'第一纲',goal:'核验',constraints:'不开箱'}]}
      res.writeHead(200,{'Content-Type':'application/json'})
      res.end(JSON.stringify({choices:[{message:{content:JSON.stringify(proposal)},finish_reason:'stop'}]}));return
    }
    calls.push(role)
    let result=values[role]||values.scene.content
    if(role==='section_planner')result=calls.length===1?values.routes:values.chain
    if(role==='judge'){
      const prompt=data.messages.at(-1).content
      const packet=JSON.parse(prompt.split('\n')[1])
      const texts=JSON.parse(packet.facts.find(x=>x.field==='candidate_prose').text)
      const step=checksSent++-(exerciseRecheck?1:0)
      const kind=step<=0?'routes':step===1?'chain':'prose'
      result={checks:criteria[kind].map(item=>({item,position:1,quote:texts[0].slice(0,16),status:'支持',note:'已定位'})),effects:[]}
      if(step<0)result.checks[0].quote='不在任何路线的错误引文'
    }
    res.writeHead(200,{'Content-Type':'application/json'})
    res.end(JSON.stringify({choices:[{message:{content:typeof result==='string'?result:JSON.stringify(result)},finish_reason:'stop'}]}))
  }catch(e){errors.push(e.message);res.writeHead(500);res.end()}
})
const child=spawn(python,['-B','run_backend.py','--port','0','--data-dir',temp,'--web-dist',path.join(root,'web/dist'),'--log-level','WARN'],{cwd:root,windowsHide:true,env:{...process.env,PYTHONUTF8:'1'}})
let browser,page
try {
  const startup=await new Promise((resolve,reject)=>{
    let out='';const timer=setTimeout(()=>reject(Error('启动超时')),15000)
    child.on('error',reject); child.on('exit',code=>reject(Error(`启动失败 ${code}`)))
    child.stdout.on('data',buf=>{out+=buf;const line=out.split(/\r?\n/).find(t=>t.startsWith('{')&&t.endsWith('}'));if(line){clearTimeout(timer);resolve(JSON.parse(line))}})
  })
  upstream.listen(0,'127.0.0.1');await once(upstream,'listening')
  async function api(p,method='GET',body){
    const r=await fetch(startup.url+'/api'+p,{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    const data=await r.json();assert(r.ok,String(data.error?.message));return data
  }
  const project=await api('/projects','POST',{title:'渡口试书',outline:'旧书纲暗号',characters:speakerReview?[{id:'A',name:'船工',description:'合成人物'}]:[]})
  const pid=project.id||project.project.id
  const provider=(await api('/v2/providers','POST',{name:'本机受控',mode:'remote',protocol:'openai-chat',base_url:`http://127.0.0.1:${upstream.address().port}/v1`,api_key:'fixture'})).provider
  await api('/v2/routes','PUT',{routes:Object.fromEntries(['chief','section_planner','judge','skeleton','action','scene','rhetoric','voice','final'].map(model=>[model,{provider_id:provider.id,model}]))})
  browser=await chromium.launch({executablePath,headless:true});page=await browser.newPage({viewport:{width:1360,height:930}})
  page.setDefaultTimeout(9000);page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept())
  await page.goto(startup.url)
  const panel=page.locator('.plot')
  const click=async text=>panel.getByRole('button',{name:text,exact:true}).click()
  await panel.locator(':scope > summary').click()
  const areas=panel.locator('textarea:visible')
  await areas.first().fill('私密作者想法')
  if(interruptChief){
    await areas.nth(8).fill('旧目标')
    await panel.getByText('选填 · 人物、伏笔、支线与得失',{exact:true}).click()
    await panel.locator('textarea[rows="10"]').fill(JSON.stringify({cast:[],clues:[{truth:'草案的秘密',reader:'书外:后记',people:{}}],sections:[{}]}))
    await click('请主编拟稿')
    await panel.getByRole('alert').filter({hasText:'上次拟稿可能已经计费'}).waitFor()
    await page.reload()
    await panel.getByRole('alert').filter({hasText:'上次拟稿可能已经计费'}).waitFor()
    assert.equal(await areas.nth(8).inputValue(),'旧目标')
    assert.equal(JSON.parse(await panel.locator('textarea[rows="10"]').inputValue()).clues[0].truth,'草案的秘密')
    await click('保存规划草案')
    await panel.getByRole('button',{name:'请主编拟稿'}).waitFor()
    assert.equal(chiefCalls,1)
  }
  await click('请主编拟稿')
  await page.waitForFunction(()=>document.querySelectorAll('.plot .plot-plan textarea')[8]?.value==='核验')
  await panel.getByText('锁定前核对',{exact:true}).waitFor()
  assert.equal((await api(`/v2/projects/${pid}/bot/plot`)).enabled,false)
  assert.equal(await areas.nth(8).inputValue(),'核验')
  for(let i=0;i<10;i++)await areas.nth(i).fill(i<7?'私密作者想法':['抵达渡口','交割','不开箱'][i-7])
  if(exerciseRecheck||speakerReview){
    await panel.getByText('选填 · 人物、伏笔、支线与得失',{exact:true}).click()
    await panel.locator('textarea[rows="10"]').fill(JSON.stringify({cast:[{id:'A',name:'船工'}],clues:[],sections:[{}]}))
  }
  await click('保存规划草案')
  if(exerciseRecheck&&!speakerReview)await panel.getByText(/剧情人物与作品人物表未唯一匹配：船工/).waitFor()
  await click('8. 确认并锁定规划');await click('开始生成')
  if(exerciseRecheck){
    await click('重新校验已有核对单（不调用模型）')
    await panel.getByRole('alert').filter({hasText:'核对引文缺失或重复'}).first().waitFor()
    await page.waitForFunction(()=>document.querySelectorAll('.plot [role=alert]').length===2)
    assert.deepEqual(calls,['section_planner','judge'])
    await click('重试核对路线')
  }
  await panel.getByText('送签清单',{exact:true}).waitFor({timeout:18000})
  const words=values.scene.content.match(/[\u4e00-\u9fff]|[a-zA-Z0-9]+/g).length
  await panel.getByText(`本次送签共 ${words} 字。`,{exact:false}).waitFor()
  assert.equal((await api(`/projects/${pid}`)).chapters.length,0)
  if(speakerReview){
    const before=await api(`/v2/projects/${pid}/bot/plot`),n=calls.length
    await panel.getByText('第 1 章对白 · 1 处待核',{exact:true}).click()
    await panel.getByRole('combobox',{name:'说话人'}).selectOption('A')
    await click('确认说话人并重查')
    await panel.getByText('第 1 章对白 · 0 处待核',{exact:true}).waitFor()
    const after=await api(`/v2/projects/${pid}/bot/plot`)
    assert.notEqual(before.manifest.hash,after.manifest.hash)
    assert.equal(after.drafts[0].content,before.drafts[0].content)
    assert.equal(calls.length,n)
    await panel.getByText(/未核验到可判定人物知情的命题/).waitFor()
    assert.equal(after.manifest.ack,true)
    assert.equal((await api(`/projects/${pid}`)).chapters.length,0)
  }
  const ack=panel.getByLabel('我已复核检查疑点或覆盖不足')
  if(await ack.isVisible()){await ack.check();await panel.getByLabel('签收理由').fill('人工复核了受控测试稿')}
  await click('签收清单内正文');await panel.getByText('本书到达终点').waitFor()
  assert.equal((await api(`/projects/${pid}`)).chapters.length,1)
  await page.reload();await panel.getByText('本书到达终点').waitFor()
  await page.setViewportSize({width:390,height:810})
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+2))
  await click('切回原流程');await page.getByLabel('给 Bot 的要求',{exact:true}).waitFor()
  assert.equal(chiefCalls,interruptChief?2:1)
  assert.deepEqual(errors,[]);console.log('PASS 浏览器：主编请求',chiefCalls,'次、锁定、六阶、检查、签收、刷新、窄屏、切回旧 Bot。另有区间受控调用',calls.length)
} catch(e){console.error(errors,calls,await page?.locator('.plot [role=alert]').allTextContents());throw e}
finally{
  await browser?.close();child.kill();upstream.closeAllConnections?.();upstream.close()
  for(let i=0;i<30&&child.exitCode===null;i++)await delay(100)
  const dir=path.resolve(temp);assert(path.dirname(dir)===root&&path.basename(dir).startsWith('.nstest-plot-'))
  rmSync(dir,{recursive:true,force:true})
}
