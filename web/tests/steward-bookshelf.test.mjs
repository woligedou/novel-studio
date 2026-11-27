// Isolated real backend + controlled upstream. Never touches user works/credentials.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const temp = mkdtempSync(path.join(root, '.nstest-steward-'))
const evidence = path.join(root, 'web/artifacts/steward-bookshelf')
mkdirSync(evidence, { recursive: true })
const calls = []
let holdPlanning = false
let releasePlanning = () => {}
let planningGate = Promise.resolve()
let incompletePlanning = false
let invalidMemorySource = true
const entry = { kind: 'fact', holder: 'author', state: 'known', text: '小镇入夜后关城门。', source: 'world', evidence: '小镇日落后关闭城门。' }
const knowledge = { kind: 'knowledge', holder: 'chen', state: 'unknown', text: '陈照不知道暗号。', source: 'characters', evidence: '陈照不知道暗号。' }
entry.semantics = { nature:'objective', established:'opening_background', disclosed:'author_setting', subjects:[] }
knowledge.semantics = { nature:'cognition', established:'opening_background', disclosed:'author_setting', subjects:['chen'], acquired:'by_opening', channel:'开篇设定明示' }
const topics = ['修仙长生', '悬疑探案', '幻想经营'].map((genre, i) => ({ title: `方案${i + 1}：边城故事`, genre, premise: `第${i + 1}个独立故事方向`, appeal: '人物选择与代价', risks: '避免单纯的流水账' }))
const plannedSettings = {
  title: '余烬长生', genre: '修仙长生', premise: '凡人药师以记忆换寿命，逐步追查交易代价。',
  world: '修行者可用记忆抵押换取寿元；遗忘不可逆。',
  outline: '第一卷发现交易，第二卷追查契约来源，第三卷决定是否摧毁交易。',
  characters: [{ op: 'update', id: 'chen', name: '陈照', description: '谨慎的药师，害怕忘记亡母。' }, { op: 'create', key: 'new', name: '七娘', description: '守契人，隐瞒交易的最初代价。' }],
}
const plannedDraft = { summary: '初步设定', settings: plannedSettings, agent_calls: [{ agent: 'actor', task: '检查角色动机和关系是否支撑长期故事。' }] }
const upstream = createServer(async (req, res) => {
  let raw = ''; for await (const chunk of req) raw += chunk
  const body = raw ? JSON.parse(raw) : null
  calls.push({ url: req.url, body })
  let result
  if (req.method === 'GET') result = { data: [{ id: 'real-upstream-a' }] }
  else {
    // 外部记忆工具先执行，再交付文本；夹具不能绕开正式运行时的必查门槛。
    if (body.tools && !body.messages.some((item) => item.role === 'tool')) {
      res.writeHead(200, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ choices: [{ message: { role: 'assistant', tool_calls: [
        { id: 'rules', type: 'function', function: { name: 'memory_rules', arguments: '{}' } },
        { id: 'history', type: 'function', function: { name: 'memory_search', arguments: JSON.stringify({ scope: 'history', query: 'premise' }) } },
        { id: 'world', type: 'function', function: { name: 'memory_search', arguments: JSON.stringify({ scope: 'history', query: 'world' }) } },
        { id: 'characters', type: 'function', function: { name: 'memory_character_state', arguments: '{}' } },
      ] }, finish_reason: 'tool_calls' }] }))
      return
    }
    const prompt = body.tools ? body.messages.find((item) => item.role === 'user').content : body.messages.at(-1).content
    const text = prompt.includes('任务类型：topics') ? JSON.stringify({ summary: '三种不同方向', options: topics })
      : prompt.includes('任务类型：character_progress') ? JSON.stringify({modules:{角色核心定位:[{text:'陈照的暗号认知有明确开篇依据。',refs:['character:chen']}],当前剧情坐标:[],近期关键事件链:[],人物三层状态:[],诉求分层:[],能力与资源:[],关键关系网:[],未引爆伏笔与剧情债务:[],人物弧光进度:[]}})
      : body.messages[0].content.includes('Bot 明确委派') ? '主角害怕遗忘亡母，可以让长生目标与个人恐惧形成持续冲突。'
        : prompt.includes('【汇总任务】') ? JSON.stringify({ ...plannedDraft, summary: '演员建议已整合：主角目标与恐惧形成持续冲突。', agent_calls: [], ...(incompletePlanning ? { settings: { ...plannedSettings, world: '', outline: '', characters: [{ name: '陈照', description: '' }] } } : {}) })
          : prompt.includes('任务类型：planning') ? JSON.stringify(plannedDraft)
        : prompt.includes('任务类型：initial') ? JSON.stringify({ summary: '初始事实与认知边界', entries: [
          invalidMemorySource ? { ...entry, source: 'setting:world' } : entry, knowledge,
        ] })
        : '【骨架稿】陈照想赶在关门前入城，却不知守门暗号，只能向药铺掌柜求助。'
    result = { choices: [{ message: { content: text } }], usage: { total_tokens: 30 } }
    if (prompt.includes('任务类型：planning') && holdPlanning) await planningGate
  }
  res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(result))
})
const child = spawn(process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe', ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
let browser
try {
  const startup = await new Promise((resolve, reject) => {
    let out = ''; const timer = setTimeout(() => reject(new Error('Backend startup timeout')), 20000)
    child.on('error', reject)
    child.stdout.on('data', (buf) => { out += buf; const line = out.split(/\r?\n/).find((s) => s.startsWith('{') && s.endsWith('}')); if (line) { clearTimeout(timer); resolve(JSON.parse(line)) } })
  })
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const api = async (url, method = 'GET', body) => {
    const response = await fetch(startup.url + url, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json(); assert(response.ok, JSON.stringify(data)); return data
  }
  const provider = (await api('/api/v2/providers', 'POST', { name: '岗位专用接入', mode: 'remote', protocol: 'openai-chat', base_url: `http://127.0.0.1:${upstream.address().port}/v1`, api_key: 'private-browser-key' })).provider
  await api(`/api/v2/providers/${provider.id}/models`, 'POST', {})
  await api('/api/v2/routes', 'PUT', { routes: Object.fromEntries(['skeleton', 'action', 'scene', 'rhetoric', 'voice', 'final', 'actor', 'judge', 'steward'].map((id) => [id, { provider_id: provider.id, model: 'real-upstream-a' }])) })
  const work = await api('/api/projects', 'POST', { title: '初态链路测试', genre: '修仙长生', world: '小镇日落后关闭城门。', characters: [{ id: 'chen', name: '陈照', description: '陈照不知道暗号。' }] })
  const chapter = await api(`/api/projects/${work.id}/chapters`, 'POST', { title: '入城', plan: '主角黄昏入城。' })
  browser = await chromium.launch({ executablePath: ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync), headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const errors = []; page.on('pageerror', (e) => errors.push(e.message))
  const nav = async (label) => {
    const panel = page.getByRole('dialog', { name: /^Bot 工作面板/ })
    if (await panel.count()) await panel.getByRole('button', { name: '回到对话', exact: true }).click()
    if (label === '模型设置') return page.getByRole('button', { name: label, exact: true }).click()
    const owner = label === '作品资料' ? '主编' : label === '记忆资料' ? 'Bot' : label
    await page.locator('nav[aria-label="工作台视图"]:visible').getByRole('button', { name: owner, exact: true }).click()
    if (label === '作品资料' || label === '记忆资料') await page.getByRole('button', { name: label, exact: true }).click()
    if (label === 'Bot') await page.getByRole('tab', { name: '设定与记忆', exact: true }).click()
  }
  const startPlanning = async () => {
    await page.getByLabel('岗位任务', { exact: true }).selectOption('planning')
    const response = page.waitForResponse((value) => new URL(value.url()).pathname === '/api/v2/steward/jobs' && value.request().method() === 'POST')
    await page.getByRole('button', { name: '生成作品设定候选', exact: true }).click()
    const result = await response
    const body = await result.json()
    assert(result.ok(), JSON.stringify(body))
    return body.job.id
  }
  const waitPlanning = async (id, expected = 'completed') => {
    for (let i = 0; i < 150; i++) {
      const job = (await api('/api/v2/steward?project_id=' + work.id)).jobs.find((item) => item.id === id)
      if (job && job.status !== 'running') {
        assert.equal(job.status, expected, JSON.stringify(job))
        return job
      }
      await delay(100)
    }
    throw new Error('Planning job timeout')
  }
  const pausePlanning = () => {
    holdPlanning = true
    planningGate = new Promise((resolve) => { releasePlanning = resolve })
  }
  const resumePlanning = () => { holdPlanning = false; releasePlanning() }
  await page.goto(startup.url)
  await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
  await nav('模型设置')
  await page.getByLabel('Bot接入', { exact: true }).waitFor()
  assert.equal(await page.locator('#route-model-steward').inputValue(), 'real-upstream-a')
  await nav('Bot')
  await page.getByLabel('岗位任务', { exact: true }).selectOption('initial')
  await page.getByRole('button', { name: '生成初始记忆候选', exact: true }).click()
  await page.getByText(/第 1 条记忆的来源字段无效/).first().waitFor()
  const failedMemory = await api('/api/v2/steward?project_id=' + work.id)
  assert.equal(failedMemory.memories.length, 0)
  assert.equal(failedMemory.jobs.filter(job => job.kind === 'initial').length, 1)
  assert.equal(failedMemory.jobs.find(job => job.kind === 'initial').status, 'failed')
  assert.equal(await page.getByRole('button', { name: '确认所选记忆入库', exact: true }).count(), 0)
  await page.screenshot({ path: path.join(evidence, 'initial-memory-invalid-source.png'), fullPage: true, animations: 'disabled' })
  invalidMemorySource = false
  await page.getByRole('button', { name: '生成初始记忆候选', exact: true }).click()
  await page.getByRole('textbox', { name: '第1条记忆内容', exact: true }).waitFor()
  assert.equal((await api('/api/v2/steward?project_id=' + work.id)).memories.length, 0)
  await page.getByRole('button', { name: '确认所选记忆入库', exact: true }).click()
  await page.getByRole('dialog', { name: '确认记忆入库' }).getByRole('button', { name: '确认保存记忆', exact: true }).click()
  await page.getByRole('button', { name: '此候选已确认', exact: true }).waitFor()
  const state = await api('/api/v2/steward?project_id=' + work.id)
  assert.equal(state.memories.length, 1); assert.equal(state.memories[0].entries.length, 2)
  await page.getByLabel('岗位任务', {exact:true}).selectOption('character_progress')
  await page.getByLabel('总结人物',{exact:true}).selectOption('chen')
  await page.getByRole('button',{name:'生成角色进度总结',exact:true}).click()
  await page.getByText('陈照的暗号认知有明确开篇依据。',{exact:false}).first().waitFor()
  await nav('记忆资料')
  await page.getByLabel('章节时点', { exact: true }).selectOption('0')
  await page.getByRole('region', { name: '已确认的语义记忆' }).getByText(entry.text, { exact: true }).waitFor()
  await page.getByLabel('视角', { exact: true }).selectOption('chen')
  await page.getByRole('region', { name: '已确认的语义记忆' }).getByText(knowledge.text, { exact: true }).waitFor()
  assert.equal(await page.getByRole('region', { name: '已确认的语义记忆' }).getByText(entry.text, { exact: true }).count(), 0)
  await page.screenshot({ path: path.join(evidence, 'initial-memory-character.png'), fullPage: true, animations: 'disabled' })
  await nav('Bot')
  await page.screenshot({ path: path.join(evidence, 'steward-desktop.png'), fullPage: true, animations: 'disabled' })
  await nav('作品资料')
  const titleBeforePlanning = await page.locator('#plan-title').inputValue()
  const assertPlanFields = async () => {
    for (const key of ['title', 'genre', 'premise', 'world', 'outline']) assert.equal(await page.locator('#plan-' + key).inputValue(), plannedSettings[key])
    assert.equal(await page.locator('.character-item').count(), plannedSettings.characters.length)
    for (let i = 0; i < plannedSettings.characters.length; i++) {
      assert.equal(await page.locator('#character-name-' + i).inputValue(), plannedSettings.characters[i].name)
      assert.equal(await page.locator('#character-desc-' + i).inputValue(), plannedSettings.characters[i].description)
    }
  }
  assert.equal(await page.getByRole('button', { name: 'AI 生成设定', exact: true }).count(), 0, 'Author settings must not expose a second generation entry')
  await nav('Bot')
  const firstPlanning = await waitPlanning(await startPlanning())
  assert.equal(firstPlanning.result.delegations.length, 1)
  await page.getByRole('button', { name: '采用到作品资料', exact: true }).waitFor()
  const preview = page.getByRole('region', { name: 'AI 设定候选' })
  await preview.getByText(plannedSettings.world, { exact: true }).waitFor()
  await preview.getByText(plannedSettings.outline, { exact: true }).waitFor()
  await page.getByRole('button', { name: '采用到作品资料', exact: true }).click()
  await page.getByRole('heading', { name: '作品资料', exact: true }).waitFor()
  await assertPlanFields()
  assert.equal(await api('/api/projects/' + work.id).then((p) => p.project.title), work.title, 'Candidate adoption fills the form without saving the project')
  await page.screenshot({ path: path.join(evidence, 'planning-complete.png'), fullPage: true, animations: 'disabled' })
  // Completed candidates stay in their owner workspace and never repopulate a reset form.
  await page.getByRole('button', { name: '重置', exact: true }).click()
  await nav('Bot')
  await page.getByRole('button', { name: '采用到作品资料', exact: true }).waitFor()
  await nav('作品资料')
  assert.equal(await page.locator('#plan-title').inputValue(), titleBeforePlanning)
  const otherWork = await api('/api/projects', 'POST', { title: '另一部作品', world: '另一部作品的世界。' })
  await page.reload(); await nav('Bot')
  await page.getByLabel('切换作品', { exact: true }).selectOption(otherWork.id)
  await page.getByText('尚无任务。先在模型中心为“Bot”分配模型。', { exact: true }).waitFor()
  assert.equal(await page.getByRole('region', { name: 'AI 设定候选' }).count(), 0, 'Candidate must not leak across projects')
  await nav('作品资料')
  assert.equal(await page.locator('#plan-title').inputValue(), otherWork.title)
  await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
  await page.waitForFunction((title) => document.querySelector('#plan-title')?.value === title, titleBeforePlanning)
  await page.locator('#plan-outline').fill('作者保留的临时规划。')
  await nav('Bot')
  await page.getByRole('button', { name: '采用到作品资料', exact: true }).click()
  await page.getByText('当前资料与生成时的草稿不同，已保留当前编辑。').waitFor()
  await nav('作品资料')
  assert.equal(await page.locator('#plan-outline').inputValue(), '作者保留的临时规划。', 'Declining adoption preserves unsaved author settings')
  await page.getByRole('button', { name: '重置', exact: true }).click()
  // A job completing while its candidate workspace is unmounted remains recoverable.
  await nav('Bot')
  pausePlanning()
  const unmountedJob = await startPlanning()
  await nav('作品资料')
  resumePlanning()
  await waitPlanning(unmountedJob)
  assert.equal(await page.locator('#plan-title').inputValue(), titleBeforePlanning)
  await nav('Bot')
  await page.getByRole('button', { name: '采用到作品资料', exact: true }).waitFor()
  // Changes made during generation must survive completion.
  pausePlanning()
  const editedJob = await startPlanning()
  await nav('作品资料')
  await page.locator('#plan-world').fill('作者在生成期间补写的世界规则。')
  resumePlanning()
  await waitPlanning(editedJob)
  assert.equal(await page.locator('#plan-world').inputValue(), '作者在生成期间补写的世界规则。')
  await nav('Bot')
  await page.getByRole('button', { name: '采用到作品资料', exact: true }).waitFor()
  await page.getByRole('button', { name: '采用到作品资料', exact: true }).click()
  await page.getByText('当前资料与生成时的草稿不同，已保留当前编辑。').waitFor()
  await nav('作品资料')
  await page.getByRole('button', { name: '重置', exact: true }).click()
  await nav('Bot')
  await page.getByRole('button', { name: '采用到作品资料', exact: true }).click()
  await assertPlanFields()
  // Saving and reloading must persist all three formerly invisible sections.
  const saveResponse = page.waitForResponse((value) => new URL(value.url()).pathname === '/api/projects/' + work.id && value.request().method() === 'PUT')
  await page.getByRole('button', { name: '保存资料', exact: true }).first().click()
  assert((await saveResponse).ok())
  await page.waitForFunction(() => [...document.querySelectorAll('button')].find((button) => button.textContent === '保存资料')?.disabled)
  const savedPlan = (await api('/api/projects/' + work.id)).project
  for (const key of ['world', 'outline']) assert.equal(savedPlan[key], plannedSettings[key])
  assert.deepEqual(savedPlan.characters.map(({ name, description }) => ({ name, description })), plannedSettings.characters.map(({ name, description }) => ({ name, description })))
  await page.reload(); await nav('作品资料')
  await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
  await page.waitForFunction((title) => document.querySelector('#plan-title')?.value === title, plannedSettings.title)
  await assertPlanFields()
  await page.locator('#plan-world').scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'planning-filled-fields.png'), fullPage: true, animations: 'disabled' })
  // Incomplete model output is a failed candidate and never blanks the form.
  incompletePlanning = true
  await nav('Bot')
  const failedPlanning = await waitPlanning(await startPlanning(), 'failed')
  assert(failedPlanning.error.includes('更新来源已变化'), failedPlanning.error)
  await page.getByText(/先更新来源已变化/).first().waitFor()
  assert.equal(await page.getByRole('button', { name: '采用到作品资料', exact: true }).count(), 0, 'A failed candidate must not be adoptable')
  await nav('作品资料')
  await assertPlanFields()
  // Restore isolated fixtures for the memory assertions below.
  await api('/api/projects/' + work.id, 'PUT', { title: work.title, genre: work.genre, premise: work.premise, world: work.world, outline: work.outline, characters: work.characters })
  await page.reload(); await nav('Bot')
  await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
  await page.getByRole('button', { name: '初始记忆 · 已完成', exact: false }).waitFor()
  const malformed=await waitPlanning(await startPlanning(),'failed')
  assert(malformed.error.includes('world 不能为空'),malformed.error)
  incompletePlanning = false
  assert.deepEqual(errors, [])
  // Exercise actual writing call with the approved initial memory.
  const run = (await api(`/api/v2/projects/${work.id}/chapters/${chapter.id}/runs`, 'POST', { node_id: 'skeleton', sequence: false })).run
  for (let n = 0; n < 100; n++) { const current = (await api(`/api/v2/projects/${work.id}/chapters/${chapter.id}/runs/${run.id}`)).run; if (current.status !== 'running') { assert.equal(current.status, 'completed'); break }; await delay(50) }
  const logs = (await api('/api/v2/logs?run_id=' + run.id)).logs
  assert(logs[0].prompt.includes('小镇入夜后关城门。')); assert(logs[0].prompt.includes('陈照不知道暗号。')); assert(logs[0].prompt.includes('"holder":"chen"'))
  assert(!JSON.stringify(await api('/api/v2/logs')).includes('private-browser-key'))
  await page.getByLabel('岗位任务', { exact: true }).selectOption('topics')
  await page.getByRole('button', { name: '生成题材推荐候选', exact: true }).click()
  await page.getByRole('button', { name: '以此新建作品', exact: true }).nth(2).waitFor()
  await page.getByRole('button', { name: '以此新建作品', exact: true }).nth(1).click()
  await page.getByRole('heading', { name: '作品资料', exact: true }).waitFor()
  const books = (await api('/api/projects')).projects
  assert(books.some((p) => p.title === topics[1].title && p.genre === topics[1].genre))
  await nav('书架')
  const card = () => page.locator('article.v2-card').filter({ has: page.getByRole('heading', { name: work.title, exact: true }) })
  await card().getByRole('button', { name: '删除作品', exact: true }).click()
  await page.getByRole('dialog', { name: '删除作品', exact: true }).getByRole('button', { name: '取消', exact: true }).click()
  assert.equal((await api('/api/v2/bookshelf/trash')).projects.length, 0)
  await card().getByRole('button', { name: '删除作品', exact: true }).click()
  await page.getByRole('dialog', { name: '删除作品', exact: true }).getByRole('button', { name: '确认移入回收站', exact: true }).click()
  await page.getByRole('button', { name: '恢复作品', exact: true }).waitFor()
  assert(!(await api('/api/projects')).projects.some((p) => p.id === work.id))
  assert.equal((await fetch(startup.url + '/api/projects/' + work.id)).status, 404)
  await page.screenshot({ path: path.join(evidence, 'bookshelf-desktop.png'), fullPage: true, animations: 'disabled' })
  await page.getByRole('button', { name: '恢复作品', exact: true }).click()
  await card().waitFor()
  assert.deepEqual((await api('/api/v2/steward?project_id=' + work.id)).memories, state.memories)
  const restored = await api('/api/projects/' + work.id)
  assert.equal(restored.chapters[0].id, chapter.id)
  // Active-project deletion must not leave a selected ghost work.
  const current = books.find((p) => p.title === topics[1].title)
  const currentCard = page.locator('article.v2-card').filter({ has: page.getByRole('heading', { name: current.title, exact: true }) })
  await currentCard.getByRole('button', { name: '删除作品', exact: true }).click()
  await page.getByRole('dialog', { name: '删除作品', exact: true }).getByRole('button', { name: '确认移入回收站', exact: true }).click()
  await page.getByRole('dialog', { name: '删除作品', exact: true }).waitFor({ state: 'hidden' })
  assert.notEqual(await page.getByLabel('切换作品', { exact: true }).inputValue(), current.id)
  await page.setViewportSize({ width: 390, height: 844 })
  while (await page.getByRole('button', { name: '关闭提示', exact: true }).count()) await page.getByRole('button', { name: '关闭提示', exact: true }).first().click()
  await page.screenshot({ path: path.join(evidence, 'bookshelf-mobile.png'), fullPage: true, animations: 'disabled' })
  await nav('Bot')
  await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
  await page.getByRole('heading', { name: 'Bot', exact: true }).waitFor()
  await page.getByRole('button', { name: '初始记忆 · 已完成', exact: false }).click()
  await page.getByRole('heading', { name: '候选结果', exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'steward-mobile.png'), fullPage: true, animations: 'disabled' })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Mobile page must not overflow')
  assert.deepEqual(errors, [])
  console.log('PASS settings: Bot generation, explicit world/outline/characters adoption, recovery, project isolation, concurrent edits, save/reload, incomplete-output rejection; memory, topics, bookshelf, desktop/mobile')
} finally {
  holdPlanning = false; releasePlanning()
  if (browser) await browser.close()
  upstream.closeAllConnections?.(); await new Promise((resolve) => upstream.close(resolve))
  child.kill(); await delay(300)
  rmSync(temp, { recursive: true, force: true })
}
