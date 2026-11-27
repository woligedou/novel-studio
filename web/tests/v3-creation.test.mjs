// Isolated backend and controlled local upstream; no production data or paid calls.
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'
import { answerMemoryTools, initialDesign } from './memory-tools-fixture.mjs'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
assert(executablePath)
const fixtures = spawnSync(python, ['-X', 'utf8', '-c', 'import json; from novel_studio.v2.creation_contract import demo; print(json.dumps({k:demo(k) for k in ("direction","book","arc","chapters","diagnosis","review")},ensure_ascii=False))'], { cwd: root, encoding: 'utf8', windowsHide: true })
assert.equal(fixtures.status, 0, fixtures.stderr)
const outputs = JSON.parse(fixtures.stdout)
const temp = mkdtempSync(path.join(root, '.nstest-creation-'))
const evidence = process.env.CREATION_EVIDENCE || path.join(root, 'web/artifacts/creation')
mkdirSync(evidence, { recursive: true })
const roles = ['chief', 'character_planner', 'world_planner', 'book_planner', 'arc_planner', 'section_planner', 'chapter_planner', 'reader', 'skeleton', 'action', 'scene', 'rhetoric', 'voice', 'actor', 'judge', 'final']
const calls = []
const prose = '旅人修好了屋檐。主人允许他借宿一夜，钥匙仍由主人保管。'
let slow = false, invalidDirection = false, failBook = false
const upstream = createServer(async (req, res) => {
  let raw = ''; for await (const chunk of req) raw += chunk
  const body = JSON.parse(raw)
  if (answerMemoryTools(body, res, { historyQuery: 'world' })) return
  const role = body.model.replace('fixture-', '')
  const system = body.messages[0].content
  calls.push({ role, body })
  await delay(slow ? 1500 : 40)
  let content
  if (system.startsWith('【创作工作区')) {
    const kind = { chief: system.includes('hypotheses') ? 'diagnosis' : 'direction', book_planner: 'book', section_planner: 'arc', chapter_planner: 'chapters', reader: 'review', actor: 'review', judge: 'review' }[role]
    content = system.includes('本次为初始人物设计') ? JSON.stringify(initialDesign) : kind ? JSON.stringify(outputs[kind]) : '专项检查完成，沿用已确认方向。'
    if (kind === 'book' && failBook) {
      failBook = false
      content = '{"incomplete":true}'
    }
    if (kind === 'direction' && invalidDirection) {
      invalidDirection = false
      const options = Array.from({length: 4}, (_, i) => ({ ...outputs.direction.options[0], key: 'D' + (i + 1) }))
      const tail = JSON.stringify({reply: '', options}).replace(/}]}$/, ']}')
      content = tail.replace('"reply":""', '"reply":"' + '文'.repeat(2769 - tail.length) + '"')
    }
  } else if (role === 'scene') content = JSON.stringify({ content: prose, dialogue_notes: [] })
  else if (role === 'actor' || role === 'judge') content = JSON.stringify({ summary: '无重大问题', issues: [] })
  else if (role === 'final') content = JSON.stringify({ content: prose, checks: ['continuity', 'events', 'constraints', 'knowledge', 'style'].map((item) => ({ item, status: 'checked', note: '受控核对', evidence: '钥匙仍由主人保管。' })), decision_coverage: [] })
  else content = `${role}：${prose}`
  res.writeHead(200, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ choices: [{ message: { content, reasoning_content: '检查输入范围。\n---\n交付规定格式。' } }] }))
})
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
const diagnostics = []
child.stderr.on('data', (buffer) => diagnostics.push(buffer.toString()))
let browser
try {
  const startup = await new Promise((resolve, reject) => {
    let out = ''; const timer = setTimeout(() => reject(new Error('Backend startup timeout')), 20000)
    child.on('error', reject)
    child.on('exit', (code) => reject(new Error(`Backend exit ${code}\n${diagnostics.join('')}`)))
    child.stdout.on('data', (buffer) => { out += buffer; const line = out.split(/\r?\n/).find((s) => s.startsWith('{') && s.endsWith('}')); if (line) { clearTimeout(timer); resolve(JSON.parse(line)) } })
  })
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const api = async (suffix, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + suffix, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json(); assert(response.ok, `${suffix}: ${JSON.stringify(data)}`); return data
  }
  const project = await api('/projects', 'POST', { title: '主编完整交接测试', world: '隐藏真相：钥匙在井底。' })
  const pid = project.id || project.project?.id
  assert(pid, JSON.stringify(project))
  const base = `/v2/projects/${pid}/creation`
  const provider = (await api('/v2/providers', 'POST', { name: '主编受控夹具', mode: 'remote', protocol: 'openai-chat', base_url: `http://127.0.0.1:${upstream.address().port}/v1`, api_key: 'creation-local-secret' })).provider
  await api('/v2/routes', 'PUT', { routes: Object.fromEntries(roles.map((role) => [role, { provider_id: provider.id, model: 'fixture-' + role }])) })
  browser = await chromium.launch({ executablePath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } })
  const errors = []; page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(startup.url + '?view=creation')
  await page.getByLabel('切换作品', { exact: true }).selectOption(pid)
  await page.getByRole('main', { name: '创作主编', exact: true }).waitFor()
  const waitJob = async () => {
    for (let i = 0; i < 150; i++) {
      const state = await api(base)
      if (state.jobs[0] && state.jobs[0].status !== 'running') { assert.equal(state.jobs[0].status, 'completed', JSON.stringify(state.jobs[0])); return state }
      await delay(100)
    }
    throw new Error('Creation job timeout')
  }
  const generate = async (kind, label) => {
    await page.locator('#creation-kind').selectOption(kind)
    await page.getByRole('button', { name: `启动${label}`, exact: true }).click()
    const state = await waitJob()
    await page.getByRole('article', { name: '规划候选' }).getByRole('heading', { name: new RegExp(label) }).waitFor()
    return state.revisions[0]
  }
  const approve = async () => {
    await page.getByRole('button', { name: '确认此版本', exact: true }).click()
    await page.getByRole('button', { name: '确认此版本', exact: true }).waitFor({ state: 'hidden' })
  }
  await page.locator('#creation-instruction').fill('写一个修屋换借宿，次日守约离开的短篇。')
  invalidDirection = true
  await page.getByRole('button', { name: '启动故事方向', exact: true }).click()
  const retained = page.getByRole('region', {name: '本轮保留的原文'})
  await retained.getByRole('button', {name: '复制原文'}).waitFor()
  assert((await retained.locator('pre').textContent()).includes('D4'))
  assert.equal((await api(base)).revisions.length, 0)
  const direction = await generate('direction', '故事方向')
  await page.locator('#creation-choice').selectOption('D1')
  await approve()
  failBook = true
  await page.locator('#creation-kind').selectOption('book')
  await page.getByRole('button',{name:'启动全书规划',exact:true}).click()
  const resume=page.getByRole('button',{name:'核验并续接未完成岗位',exact:true})
  await resume.waitFor()
  const completedCalls=calls.length
  await page.getByLabel('根任务总预算').fill('20')
  const resumed=page.waitForResponse(response=>response.request().method()==='POST' && new URL(response.url()).pathname.endsWith('/creation/jobs'))
  await resume.click()
  assert((await resumed).ok())
  const book=(await waitJob()).revisions[0]
  assert.deepEqual(calls.slice(completedCalls).map(call=>call.role),['book_planner'])
  await page.getByRole('article',{name:'规划候选'}).getByRole('heading',{name:/全书规划/}).waitFor()
  assert.equal(book.parent_id, direction.id)
  await approve()
  const arc = await generate('arc', '纲与节')
  assert.equal(arc.parent_id, book.id)
  await approve()
  const plan = await generate('chapters', '本节章纲')
  await approve()
  await page.getByRole('button', { name: '交给六阶', exact: true }).click()
  await page.getByRole('button', { name: '打开 C1 六阶', exact: true }).waitFor()
  const state = await api(base)
  const cid = state.links.find((l) => l.revision_id === plan.id).chapter_id
  const before = await api(`/projects/${pid}/chapters/${cid}`)
  assert.equal(before.chapter.content, '')
  while (await page.getByRole('button', { name: '关闭提示', exact: true }).count()) await page.getByRole('button', { name: '关闭提示', exact: true }).first().click()
  await page.getByRole('heading', { name: '创作主编', exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'creation-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('heading', { name: '创作主编', exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'creation-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'mobile overflow')
  await page.setViewportSize({ width: 1600, height: 1000 })
  const chapterBase = `/v2/projects/${pid}/chapters/${cid}`
  const configured = await api(chapterBase + '/workflow')
  await api(chapterBase + '/workflow', 'PUT', { expected_revision: configured.revision, settings: { max_calls: 16 } })
  await page.getByRole('button', { name: '打开 C1 六阶', exact: true }).click()
  await page.getByRole('button', { name: '全自动启动', exact: true }).click()
  let workflow
  for (let i = 0; i < 200; i++) {
    workflow = await api(chapterBase + '/workflow')
    if (workflow.runs.at(-1)?.status !== 'running' && workflow.runs.length) break
    await delay(100)
  }
  assert.equal(workflow.runs.at(-1).status, 'completed', JSON.stringify(workflow.runs))
  const skeleton = calls.find((c) => c.role === 'skeleton')
  assert(skeleton.body.messages[1].content.includes('全书/纲/节定位'))
  assert(skeleton.body.messages[1].content.includes('次日旅人守约离开'))
  assert.equal(workflow.artifacts.filter((a) => a.node_id === 'final').length, 1)
  assert.equal((await api(`/projects/${pid}/chapters/${cid}`)).chapter.content, '')
  await page.goto(startup.url + '?view=creation')
  await page.getByLabel('切换作品', { exact: true }).selectOption(pid)
  await page.locator('#creation-kind').selectOption('review')
  await page.locator('#creation-review-chapter').selectOption(cid)
  await generate('review', '定稿复查')
  const reader = calls.find((c) => c.role === 'reader')
  assert(!reader.body.messages[1].content.includes('钥匙在井底'))
  assert(reader.body.messages[1].content.includes(prose))
  await page.reload()
  await page.getByRole('article', { name: '规划候选' }).getByRole('heading', { name: /定稿复查/ }).waitFor()
  assert.equal((await api(base)).revisions.length, 5)
  assert(!await page.locator('body').innerText().then((t) => t.includes('creation-local-secret')))
  // A changed approved parent keeps chapter text, but invalidates its linked plan.
  const next = await api(base + '/jobs', 'POST', { kind: 'book', parent_id: direction.id, instruction: '调整全书代价。', source_revision_id: book.id })
  assert(next.job.id)
  const revised = (await waitJob()).revisions[0]
  await api(base + `/revisions/${revised.id}/decision`, 'POST', { decision: 'approve', reason: '明确调整全书，后续规划需重审。' })
  assert.equal((await api(base)).revisions.find((r) => r.id === plan.id).valid, false)
  await page.reload()
  await page.locator('.creation-history-item').filter({ hasText: '本节章纲' }).click()
  await page.getByText('此版本已过期', { exact: true }).waitFor()
  await page.screenshot({ path: path.join(evidence, 'creation-stale.png') })
  // Cancellation does not create a revision.
  slow = true
  const count = (await api(base)).revisions.length
  const job = (await api(base + '/jobs', 'POST', { kind: 'direction', instruction: '取消测试' })).job
  await api(base + `/jobs/${job.id}/cancel`, 'POST', {})
  for (let i = 0; i < 80; i++) { if ((await api(base)).jobs[0].status !== 'running') break; await delay(100) }
  assert.equal((await api(base)).jobs[0].status, 'cancelled')
  assert.equal((await api(base)).revisions.length, count)
  assert.deepEqual(errors, [])
  writeFileSync(path.join(evidence, 'verification.json'), JSON.stringify({ verified: new Date().toISOString(), isolated: true, calls: calls.map((c) => c.role), checks: ['direction approval', 'book through ending', 'arc and sections', 'current section chapters', 'idempotent handoff', 'full six-stage chain', 'no automatic prose adoption', 'blind reader review', 'revision persistence', 'parent staleness', 'cancellation', 'desktop mobile no overflow'] }, null, 2))
  console.log('PASS v0.3 creation browser/API workflow')
} finally {
  await browser?.close()
  child.kill()
  upstream.closeAllConnections?.(); upstream.close()
  for (let i = 0; i < 30 && child.exitCode === null; i++) await delay(100)
  rmSync(temp, { recursive: true, force: true })
}
