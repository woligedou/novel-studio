// Desktop acceptance against an isolated backend and controlled local upstream.
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'
import { answerMemoryTools, memoryRequest, initialDesign } from './memory-tools-fixture.mjs'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
assert(executablePath)
const fixtures = spawnSync(python, ['-X', 'utf8', '-c', 'import json; from novel_studio.v2.creation_contract import demo; from novel_studio.v2.graph import ROLE_IDS; print(json.dumps({"roles":ROLE_IDS,"outputs":{k:demo(k) for k in ("direction","book","arc","chapters","review")}},ensure_ascii=False))'], { cwd: root, encoding: 'utf8', windowsHide: true })
assert.equal(fixtures.status, 0, fixtures.stderr)
const { roles, outputs } = JSON.parse(fixtures.stdout)
const temp = mkdtempSync(path.join(root, '.nstest-bot-workbench-'))
const evidence = process.env.BOT_EVIDENCE || path.join(root, 'web/artifacts/bot-workbench')
mkdirSync(evidence, { recursive: true })
const calls = []
let wireCalls = 0
const prose = '旅人修好了屋顶。主人允许他借宿一夜，钥匙仍由主人保管。'
let hold = false, release = () => {}, held = Promise.resolve(), judgeMajor = false, malformedNextPlan = false
const upstream = createServer(async (req, res) => {
  let raw = ''; for await (const chunk of req) raw += chunk
  const body = JSON.parse(raw)
  wireCalls++
  if (answerMemoryTools(body, res)) return
  const role = body.model.replace('fixture-', '')
  const system = body.messages[0].content
  const { prompt } = memoryRequest(body)
  calls.push({ role, system, prompt })
  await delay(35)
  let content
  if (system.startsWith('【Bot 总调度')) {
    const data = JSON.parse(prompt)
    let action = 'reply', args = {}
    if (data.author_goal.includes('先问一个问题')) {
      content = JSON.stringify({ reply: '先决定这个故事的阅读体验。', action: 'ask', arguments: {}, reason: '影响故事方向。', expected_result: '作者明确选择。', questions: [{
        id: 'Q1', question: '你希望故事更偏向哪种体验？',
        options: [{ id: 'warm', label: '温暖的人情故事', description: '重视行动和信任的建立。' }, { id: 'mystery', label: '带秘密的悬疑故事', description: '强化不确定性和线索。' }],
        recommended_option_id: 'warm', recommendation_reason: '更符合你强调的人情与代价。',
      }] })
    } else {
      const approved = (kind) => data.state.plans.find((p) => p.kind === kind && p.status === 'approved' && p.valid)
      if (data.author_goal.includes('稳定身份验收')) action='settings'
      else if (data.author_goal.includes('章节记忆')) { action = 'chapter_memory'; args.chapter_id = data.state.selected_chapter_id || data.state.chapters[0].id }
      else if (!approved('direction')) action = 'direction'
      else if (!approved('book')) { action = 'book'; args.parent_id = approved('direction').id }
      else if (!approved('arc')) { action = 'arc'; args.parent_id = approved('book').id; args.target_key = 'G1' }
      else if (!approved('chapters')) { action = 'chapters'; args.parent_id = approved('arc').id; args.target_key = 'S1' }
      else if (!data.state.chapters.length) { action = 'materialize'; args.revision_id = approved('chapters').id }
      else { action = 'writing'; args.chapter_id = data.state.selected_chapter_id || data.state.chapters.find((c) => c.committed_revision === null)?.id || data.state.chapters[0].id }
      content = JSON.stringify({ reply: `本次安排 ${action}，取得实际交付后由你决定。`, action, arguments: args, reason: '依据当前已经确认的进度。', expected_result: '完整候选与确认入口。', questions: [] })
    }
  } else if (system.startsWith('【Bot 剧情建议')) {
    const data = JSON.parse(prompt)
    content = JSON.stringify({ reply: '建议补一句接受条件的回应，保持情节并明确人物选择。', recommendations: data.issues.map((issue, i) => ({ issue_index: i, option_id: issue.options[0].id, reason: '保留已经确定的借宿结果，只补足人物选择。' })) })
  } else if (system.startsWith('【Bot 交付汇总')) content = JSON.stringify({ reply: '专业岗位已交付。你可以在这条对话里阅读、选择或提出自己的修改。', questions: [] })
  else if (system.startsWith('【创作工作区')) {
    if (hold) await held
    const kind = { chief: 'direction', book_planner: 'book', section_planner: 'arc', chapter_planner: 'chapters', actor: 'review', reader: 'review', judge: 'review' }[role]
    content = system.includes('本次为初始人物设计') ? JSON.stringify(initialDesign) : kind ? JSON.stringify(outputs[kind]) : '保留作者意图，人物与世界的设计应相互支持。'
  } else if (prompt.includes('任务类型：planning')) content=JSON.stringify({summary:'身份变更验收',settings:{title:'归舟',genre:'悬疑',premise:'摆渡人寻找失物',world:'镇上只有一艘船',outline:'从丢船至找回失船',characters:[
    {op:'update',id:'old-ferryman',name:'林舟',description:'摆渡人寻找失物。'},{op:'create',key:'visitor',name:'闻客',description:'借宿的外乡人。'}]}})
  else if (system.startsWith('你是小说工作台的 Bot')) content = JSON.stringify({ summary: '从签收正文整理记忆。', entries: ['主人允许他借宿一夜','旅人修好了屋顶','钥匙仍由主人保管'].map(text=>({kind:'fact',holder:'author',state:'known',text,source:'content',evidence:text,semantics:{nature:'objective',established:'narrated_event',disclosed:'source_chapter'}})) })
  else if (role === 'scene') content = JSON.stringify({ content: prose, dialogue_notes: [] })
  else if (role === 'actor' || role === 'judge') content = JSON.stringify({ summary: judgeMajor ? '借宿边界需作者决定。' : '受控审阅，无重大问题。', issues: role === 'judge' && judgeMajor ? [{
    location: '借宿成立时', evidence: '主人允许他借宿一夜', problem: '是否需要旅人明确应下借宿条件？', severity: 'major',
    options: [{ id: 'accept', label: '补一句旅人应下', change: '让旅人明确接受边界。', impact: '保持当前情节。' }, { id: 'refuse', label: '重新交涉条件', change: '增加一轮交涉。', impact: '需要更长篇幅。' }],
  }] : [] })
  else if (role === 'final') {
    const serialized = prompt.split('【作者对裁判问题的决定】\n\n')[1]?.split('\n\n【本节点职责】')[0]
    const decisions = serialized?.startsWith('[') ? JSON.parse(serialized) : []
    content = JSON.stringify({ content: judgeMajor ? prose + '旅人应下，只住柴房一夜。' : prose, checks: ['continuity', 'events', 'constraints', 'knowledge', 'style'].map((item) => ({ item, status: 'checked', note: '受控核对', evidence: '钥匙仍由主人保管。' })), decision_coverage: decisions.map(({ decision }) => ({ decision_id: decision.id, evidence: '旅人应下，只住柴房一夜。' })) })
  }
  else content = role + '：' + prose
  if (system.startsWith('【Bot 总调度') && malformedNextPlan) {
    malformedNextPlan = false
    // 复现日志第 1175 列：arguments 少一个结束括号，保留原返回长度。
    const prefix = '{"reply":"'
    const tail = '","action":"direction","arguments":{"instruction":"工作稿","questions":[]}'
    content = prefix + '文'.repeat(1174 - prefix.length - tail.length) + tail
  }
  const submit = body.tools?.find(t => t.function?.name.startsWith('submit_'))?.function?.name
  if (submit) {
    const args = submit === 'submit_voice' && !content.startsWith('{') ? {content, dialogue_updates:[]} : JSON.parse(content)
    if (submit === 'submit_direction') {
      const first = args.options[0]
      args.options = [first, {...first,title:'渡船旧约',premise:'第三夜归还渡船'}, {...first,title:'失约换船'}, {...first,ending:''}]
      args.recommendation = '1'
    }
    res.writeHead(200, {'Content-Type':'application/json'})
    res.end(JSON.stringify({choices:[{finish_reason:'tool_calls',message:{tool_calls:[{id:'submit',type:'function',function:{name:submit,arguments:JSON.stringify(args)}}]}}],usage:{total_tokens:17}}))
    return
  }
  res.writeHead(200, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ choices: [{ message: { content, reasoning_content: '受控返回：核对权限与版本。' } }] }))
})
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
let browser
const diagnostics = []
child.stderr.on('data', (b) => diagnostics.push(b.toString()))
try {
  const startup = await new Promise((resolve, reject) => {
    let out = ''; const timer = setTimeout(() => reject(new Error('Backend startup timeout')), 20000)
    child.on('error', reject); child.on('exit', (c) => reject(new Error(`Backend exited ${c}\n${diagnostics.join('')}`)))
    child.stdout.on('data', (b) => { out += b; const line = out.split(/\r?\n/).find((l) => l.startsWith('{') && l.endsWith('}')); if (line) { clearTimeout(timer); resolve(JSON.parse(line)) } })
  })
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const api = async (suffix, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + suffix, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json(); assert(response.ok, `${suffix}: ${JSON.stringify(data)}`); return data
  }
  const book = await api('/projects', 'POST', { title: 'Bot 内完整创作', premise: '雨夜借宿，重人情和代价。', world: '普通村镇。' })
  const pid = book.id
  const actions = ['direction', 'book', 'arc', 'chapters', 'writing', 'review']
  const enable = spawnSync(python, ['-c', 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("v04_structured_delivery",sys.argv[2])); c.commit()', path.join(temp,'novel_studio.db'), JSON.stringify({[pid]: actions})], {encoding:'utf8'})
  assert.equal(enable.status, 0, enable.stderr)
  const base = `/v2/projects/${pid}/bot`
  const provider = (await api('/v2/providers', 'POST', { name: '受控桌面验收', mode: 'remote', protocol: 'openai-chat', base_url: `http://127.0.0.1:${upstream.address().port}/v1`, api_key: 'workbench-private-fixture' })).provider
  await api('/v2/routes', 'PUT', { routes: Object.fromEntries(roles.map((role) => [role, { provider_id: provider.id, model: 'fixture-' + role }])) })
  browser = await chromium.launch({ executablePath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1500, height: 1000 } })
  const errors = []; page.on('pageerror', (error) => errors.push(error.message))
  const bot = () => page.getByRole('main', { name: 'Bot', exact: true })
  let lastTaskId = ''
  const waitTask = async (allowFailure = false) => {
    for (let i = 0; i < 200; i++) {
      const task = (await api(base)).tasks[0]
      if (task && task.id !== lastTaskId && task.status !== 'running') { if (!allowFailure) assert.notEqual(task.status, 'failed', JSON.stringify(task)); lastTaskId = task.id; return task }
      await delay(100)
    }
    throw new Error('Bot task timeout')
  }
  const task = () => page.getByRole('article', { name: 'Bot 任务详情', exact: true })
  const button = (name) => task().getByRole('button', { name, exact: true })
  const approve = async (name) => { await button(name).click(); await button(name).waitFor({ state: 'hidden' }) }
  const continueNext = async () => { await button('确认已保存，继续下一步').click(); return waitTask() }
  await page.goto(startup.url)
  await page.getByLabel('切换作品', { exact: true }).selectOption(pid)
  await bot().waitFor()
  await page.getByLabel('给 Bot 的要求', { exact: true }).fill('先问一个问题，确定我的故事方向。')
  await page.getByRole('button', { name: '交给 Bot 执行', exact: true }).click()
  await waitTask()
  const questions = page.getByRole('region', { name: '回答 Bot 的问题', exact: true })
  await questions.getByText('更符合你强调的人情与代价。', { exact: false }).waitFor()
  assert.equal(await questions.getByRole('radio').count(), 3)
  await questions.getByRole('radio').last().check()
  await questions.getByRole('textbox').fill('我想前半温暖，结尾保留一点不安；不要失忆。')
  await page.screenshot({ path: path.join(evidence, 'question-options-desktop.png'), animations: 'disabled' })
  await page.getByLabel('总调用上限', { exact: true }).fill('3')
  malformedNextPlan = true
  await questions.getByRole('button', { name: '提交回答并继续', exact: true }).click()
  const failed = await waitTask(true)
  assert.equal(failed.status, 'failed')
  assert(failed.can_retry_plan)
  assert.equal(failed.max_calls, 3)
  assert(failed.error.includes('JSON 格式错误') && failed.error.includes('1175'))
  assert.equal((await api(`/v2/projects/${pid}/creation`)).jobs.length, 0, 'Invalid control JSON cannot dispatch a specialist')
  const beforeRetry = calls.length
  const wireBeforeRetry = wireCalls
  const retry = () => page.getByRole('region', { name: '重新分析未派工的任务', exact: true })
  await retry().waitFor()
  await page.reload()
  await retry().waitFor()
  const retained = page.getByRole('region', { name: '本轮保留的原文' })
  await retained.getByRole('button', { name: '复制原文' }).waitFor()
  const raw = await retained.locator('pre').textContent()
  assert.throws(() => JSON.parse(raw))
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])
  await retained.getByRole('button', { name: '复制原文' }).click()
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), raw)
  assert.equal(calls.length, beforeRetry, 'A page reload must never retry a paid call')
  assert.equal(wireCalls, wireBeforeRetry, 'A page reload must not retry even a memory-only request')
  assert((await retry().innerText()).includes('将产生新的模型调用'))
  await page.screenshot({ path: path.join(evidence, 'json-error-desktop.png'), animations: 'disabled' })
  await retry().getByRole('button', { name: '重新分析（新调用）', exact: true }).click()
  await waitTask()
  assert.equal((await api(base)).tasks.find((t) => t.id === failed.id).status, 'failed', 'The original failure remains in history')
  assert.equal(calls.filter((c) => c.system.startsWith('【Bot 总调度')).length, 3, 'Only an explicit author retry adds a planner call')
  const decision = page.getByRole('region', { name: 'Bot 内方案决策', exact: true })
  await decision.getByRole('radio').first().waitFor()
  assert((await decision.innerText()).includes('一夜借宿'))
  assert(calls.find((c) => c.role === 'chief').prompt.includes('不要失忆'))
  const firstDirectionId = (await api(`/v2/projects/${pid}/creation`)).revisions[0].id
  await decision.getByRole('radio').last().check()
  await decision.getByRole('textbox').fill('自定义补充：保留雨夜借宿，但不要安排突然出现的救兵。')
  await decision.getByRole('button', { name: '按我的方向重拟', exact: true }).click()
  await waitTask()
  await decision.getByRole('radio').first().waitFor()
  assert.equal((await api(`/v2/projects/${pid}/creation`)).revisions.find((r) => r.id === firstDirectionId).status, 'proposed', 'A custom request must not approve the old candidate')
  await decision.getByText('待补充方向', {exact:true}).waitFor()
  await decision.getByRole('radio').nth(1).check()
  const callsBeforeRead = wireCalls
  await decision.getByRole('button', {name:'刷新方案'}).click()
  assert.equal(wireCalls, callsBeforeRead)
  await approve('确认这个方向')
  await continueNext(); await approve('确认此版方案')
  const bookRequest = calls.find(c => c.role === 'book_planner').prompt
  assert(bookRequest.includes('第三夜归还渡船') && !bookRequest.includes('失约换船'))
  assert(calls.find((c) => c.role === 'book_planner').prompt.includes('不要安排突然出现的救兵'), 'Custom requirements must survive the next planning stage')
  await continueNext(); await approve('确认此版方案')
  await continueNext(); await approve('确认此版方案')
  // 工具续接也按真实请求计费；只调整隔离用例，不提高正式作品预算。
  await page.getByLabel('总调用上限', { exact: true }).fill('2')
  const materialized = await continueNext()
  assert(materialized.steps.some((s) => s.action === 'materialize' && s.status === 'completed'), JSON.stringify(materialized))
  const configureMemoryBudget = async (chapterId) => {
    const suffix = `/v2/projects/${pid}/chapters/${chapterId}/workflow`
    const workflow = await api(suffix)
    await api(suffix, 'PUT', { expected_revision: workflow.revision, settings: { max_calls: 16 } })
  }
  const chapters = (await api(`/projects/${pid}`)).chapters
  for (const chapter of chapters) await configureMemoryBudget(chapter.id)
  await page.getByLabel('总调用上限', { exact: true }).fill('30')
  await page.getByLabel('给 Bot 的要求', { exact: true }).fill('章纲已经交接，请继续六阶写作。')
  await page.getByRole('button', { name: '交给 Bot 执行', exact: true }).click()
  const written = await waitTask()
  assert.equal(written.steps.find((s) => s.action === 'writing').result.handoff.status, 'ready')
  assert.equal(await page.getByRole('main', { name: '创作主编', exact: true }).count(), 0, 'No page navigation is required for plan approvals')
  const cid = written.steps.find((s) => s.action === 'writing').chapter_id
  const manuscript = page.getByRole('region', { name: 'Bot 内正文验收', exact: true })
  await manuscript.getByText(prose, { exact: true }).waitFor()
  const budget = page.getByLabel('总调用上限', { exact: true })
  await budget.fill('')
  assert.equal(await manuscript.getByLabel('Bot 内章节正文').isEnabled(), true)
  await budget.fill('30')
  assert.equal((await api(`/projects/${pid}/chapters/${cid}`)).chapter.content, '')
  await manuscript.getByRole('button', { name: '采用这版正文并运行检查', exact: true }).click()
  await manuscript.getByRole('region', { name: '本章检查结果', exact: true }).waitFor()
  const editedSentence = '旅人在门框刻下三道短线。'
  const manuscriptInput = manuscript.getByLabel('Bot 内章节正文')
  await manuscriptInput.fill((await manuscriptInput.inputValue()) + editedSentence)
  await manuscript.getByRole('button',{name:'保存正文修改'}).click()
  await manuscript.getByRole('button',{name:'检查当前正文'}).click()
  await manuscript.getByRole('region',{name:'本章检查结果'}).waitFor()
  const risk = manuscript.getByRole('checkbox')
  if (await risk.count()) {
    await risk.check()
    await manuscript.getByLabel('本章签收理由', { exact: true }).fill('隔离验收中作者明确接受规则覆盖不足，正文事实已人工确认。')
  }
  await manuscript.getByRole('button', { name: '确认签收本章', exact: true }).click()
  await manuscript.getByText('当前正文已签收', { exact: true }).waitFor()
  assert((await api(`/projects/${pid}/chapters/${cid}`)).chapter.committed_revision !== null)
  await manuscript.getByRole('button', { name: '整理本章记忆，继续下一步', exact: true }).click()
  await waitTask()
  const memory = page.getByRole('region', { name: 'Bot 内设定与记忆确认', exact: true })
  await memory.getByRole('checkbox').nth(1).uncheck()
  await memory.getByRole('textbox').first().fill('旅人获准借宿一夜。')
  await memory.getByRole('button',{name:'按原始资料重新核对整批候选'}).waitFor()
  assert.equal(await memory.getByRole('button',{name:'确认所选记忆入库',exact:true}).count(),0)
  await memory.getByRole('textbox').first().fill('主人允许他借宿一夜')
  await memory.getByRole('button', { name: '确认所选记忆入库', exact: true }).click()
  await memory.getByText('你已确认保存', { exact: true }).waitFor()
  await page.reload()
  await memory.getByText('你已确认保存', { exact: true }).waitFor()
  const savedMemory = (await api(`/v2/steward?project_id=${pid}`)).memories[0].entries.map(e => e.text)
  assert.deepEqual(savedMemory, ['主人允许他借宿一夜', '钥匙仍由主人保管'])
  assert.deepEqual(await memory.getByRole('textbox').evaluateAll(nodes => nodes.map(n => n.value)), savedMemory)
  await page.getByRole('heading', { name: 'Bot', exact: true, level: 1 }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'bot-workbench-desktop.png'), animations: 'disabled' })
  // All professional controls open inside Bot, including settings, editing and exports.
  const tools = page.getByRole('toolbar', { name: 'Bot 创作工具', exact: true })
  await page.getByLabel('给 Bot 的要求', { exact: true }).fill('这条消息还没发送，打开工作面板后应保留。')
  for (const label of ['作品资料', '模型设置', '调用记录', '正文与签收', '作品管理']) {
    await tools.getByRole('button', { name: label === '模型设置' ? '模型与路由' : label, exact: true }).click()
    const panel = page.getByRole('dialog', { name: `Bot 工作面板 · ${label}`, exact: true })
    await panel.waitFor()
    if (label === '作品资料') { await panel.locator('#plan-title').waitFor(); await page.screenshot({ path: path.join(evidence, 'inline-author-data.png'), animations: 'disabled' }) }
    await panel.getByRole('button', { name: '回到对话', exact: true }).click()
    await bot().waitFor()
  }
  assert.equal(await page.getByLabel('给 Bot 的要求', { exact: true }).inputValue(), '这条消息还没发送，打开工作面板后应保留。')
  await page.getByRole('button', { name: '模型设置', exact: true }).click()
  await page.getByRole('dialog', { name: 'Bot 工作面板 · 模型设置', exact: true }).getByRole('button', { name: '回到对话', exact: true }).click()
  await page.getByRole('button', { name: '新建章节', exact: true }).click()
  const newChapter = page.getByRole('dialog', { name: '新建章节', exact: true })
  await newChapter.getByRole('button', { name: '取消', exact: true }).click()
  await page.getByRole('dialog', { name: 'Bot 工作面板 · 正文与签收', exact: true }).getByRole('button', { name: '回到对话', exact: true }).click()
  await page.getByRole('button', { name: '新建作品', exact: true }).click()
  const newProject = page.getByRole('dialog', { name: '新建作品', exact: true })
  await newProject.getByLabel('书名', { exact: false }).fill('应被取消的作品')
  const guard = page.waitForEvent('dialog')
  const creating = newProject.getByRole('button', { name: '创建作品', exact: true }).click()
  const prompt = await guard
  assert(prompt.message().includes('尚未提交'))
  await prompt.dismiss(); await creating
  await newProject.getByRole('button', { name: '取消', exact: true }).click()
  await page.getByRole('dialog', { name: 'Bot 工作面板 · 作品管理', exact: true }).getByRole('button', { name: '回到对话', exact: true }).click()
  assert.equal(await page.getByLabel('给 Bot 的要求', { exact: true }).inputValue(), '这条消息还没发送，打开工作面板后应保留。')
  await page.getByLabel('给 Bot 的要求', { exact: true }).fill('')
  // A blocked judge decision is handled here too, including a custom author solution.
  const second = await api(`/projects/${pid}/chapters`, 'POST', { title: '明确借宿条件' })
  await configureMemoryBudget(second.id)
  const longBase = '/v2/projects/'+pid+'/long-memory'
  await api(longBase+'/index','POST',{})
  const found = await api(longBase+'/search?chapter=2&query='+encodeURIComponent(editedSentence))
  assert(found.total>0)
  const evidenceDoc = (await api(longBase+'/documents/'+encodeURIComponent(found.items[0].id)+'?chapter=2')).document
  assert(evidenceDoc.text.includes(editedSentence)); assert.equal(evidenceDoc.chapter_number,1)
  await page.reload()
  await page.getByLabel('切换作品', { exact: true }).selectOption(pid)
  await bot().waitFor()
  await page.getByLabel('工作范围', { exact: true }).selectOption('chapter')
  await page.getByLabel('总调用上限', { exact: true }).fill('30')
  await page.getByLabel('本次章节', { exact: true }).selectOption(second.id)
  judgeMajor = true
  await page.getByLabel('给 Bot 的要求', { exact: true }).fill('请写这一章，把需要我决定的剧情问题直接给我选择。')
  await page.getByRole('button', { name: '交给 Bot 执行', exact: true }).click()
  const paused = await waitTask()
  assert.equal(paused.status, 'awaiting_author')
  const judge = page.getByRole('region', { name: 'Bot 内裁判问题决策', exact: true })
  await judge.getByText('Bot 推荐', { exact: true }).waitFor()
  assert((await judge.innerText()).includes('只补足人物选择'))
  await judge.getByRole('radio').last().check()
  await judge.getByLabel('第1个剧情问题的自定义方案', { exact: true }).fill('保留既有借宿条件，让旅人明确应下。')
  await judge.getByLabel('剧情决定的理由', { exact: true }).fill('不改变情节结果，只补足人物选择。')
  await page.screenshot({ path: path.join(evidence, 'judge-decisions-desktop.png'), animations: 'disabled' })
  await judge.getByRole('button', { name: '确认这些剧情决定', exact: true }).click()
  await judge.getByRole('button', { name: '决定已记录，继续成文', exact: true }).waitFor()
  const decided = await api(`/v2/projects/${pid}/chapters/${second.id}/workflow`)
  assert(decided.decisions.some((d) => d.choice === '保留既有借宿条件，让旅人明确应下。'))
  await judge.getByRole('button', { name: '决定已记录，继续成文', exact: true }).click()
  const resumed = await waitTask()
  assert.equal(resumed.steps.find((s) => s.action === 'writing').result.handoff.status, 'ready')
  const saved = (await api(base)).tasks
  assert(saved.some((t) => t.author_response?.answers.Q1?.custom?.includes('不要失忆')))
  await page.getByRole('complementary', { name: 'Bot 任务历史', exact: true }).getByRole('button').filter({ hasText: '先问一个问题，确定我的故事方向。' }).click()
  const oldAnswer = page.getByRole('region', { name: '回答 Bot 的问题', exact: true }).getByRole('textbox')
  await oldAnswer.waitFor()
  assert((await oldAnswer.inputValue()).includes('不要失忆'))
  assert(await oldAnswer.isDisabled(), 'An already submitted answer stays read-only')
  assert.equal(await page.getByRole('main', { name: '六阶成文画布', exact: true }).count(), 0)
  const identityBook=await api('/projects','POST',{title:'归舟',world:'小镇渡口',characters:[{id:'old-ferryman',name:'老林',description:'摆渡人。'}]})
  await page.reload()
  await page.getByLabel('切换作品',{exact:true}).selectOption(identityBook.id)
  await page.getByLabel('给 Bot 的要求',{exact:true}).fill('稳定身份验收，请补全作品设定。')
  await page.getByRole('button',{name:'交给 Bot 执行',exact:true}).click()
  const settingsDecision=page.getByRole('region',{name:'Bot 内设定与记忆确认',exact:true})
  await settingsDecision.getByRole('button',{name:'确认采用并保存作品设定'}).waitFor()
  page.once('dialog',dialog=>dialog.accept())
  await settingsDecision.getByRole('button',{name:'确认采用并保存作品设定'}).click()
  await settingsDecision.getByText('你已确认保存',{exact:true}).waitFor()
  const ids=(await api('/projects/'+identityBook.id)).project.characters.map(c=>c.id)
  assert.equal(ids.length,2); assert.equal(ids[0],'old-ferryman'); assert.notEqual(ids[1],ids[0])
  await page.reload()
  await settingsDecision.getByText('你已确认保存',{exact:true}).waitFor()
  assert.deepEqual((await api('/projects/'+identityBook.id)).project.characters.map(c=>c.id),ids)
  assert.deepEqual(errors, [])
  writeFileSync(path.join(evidence, 'verification.json'), JSON.stringify({ verified: new Date().toISOString(), isolated: true, desktop: true, wireCalls, signedRevision:(await api('/projects/'+pid+'/chapters/'+cid)).chapter.committed_revision, source:evidenceDoc.reference, checks: [
    'structured recommendation and custom answer', 'answer persisted and forwarded to professional',
    'malformed control JSON retained without dispatch', 'reload never repeats paid calls', 'explicit retry preserves the original goal and answers',
    'direction book arc and chapter approvals inside Bot', 'materialize then six-stage delivery',
    'exact final adoption and rule check', 'explicit author signature', 'memory adoption',
    'professional controls stay in Bot panel', 'custom judge decision and final continuation', 'history persists', 'no browser exceptions',
  ] }, null, 2))
  console.log('PASS Bot workbench: choices, custom answers, all planning approvals, writing, author signature, memory and inline tools')
} finally {
  release()
  await browser?.close()
  child.kill()
  upstream.closeAllConnections?.(); upstream.close()
  for (let i = 0; i < 30 && child.exitCode === null; i++) await delay(100)
  const resolved = path.resolve(temp)
  assert(resolved.startsWith(root + path.sep) && path.basename(resolved).startsWith('.nstest-bot-workbench-'))
  rmSync(resolved, { recursive: true, force: true })
}
