// 隔离数据库与本机脚本上游，覆盖真实 HTTP、前端状态和作者决定；不请求付费模型。
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const temp = mkdtempSync(path.join(root, '.nstest-chapter-memory-'))
const evidence = process.env.MEMORY_EVIDENCE || path.join(root, 'web/artifacts/chapter-memory')
mkdirSync(evidence, { recursive: true })
const empty = () => Object.fromEntries(['entity', 'event', 'state_change', 'cognition', 'utterance', 'thread', 'world_rule'].map((k) => [k, '无']))
const item = (key, quote, payload) => ({ key, evidence: quote, scene: 1, story_time: null, story_order: null, payload })
const text = '甲来到渡口。乙回答：“门已开。”甲终于知道门开了。甲收起铜匙。岸上传来夜钟，今夜潮门不落。'
const seven = () => ({
  entity: [item('a', '甲来到渡口。', { entity_type: 'person', formal_name: '甲', aliases: [] }), item('b', '乙回答：', { entity_type: 'person', formal_name: '乙', aliases: [] }), item('p', '渡口', { entity_type: 'place', formal_name: '渡口', aliases: [] })],
  event: [item('ev', '甲来到渡口。', { description: '甲到达', participants: ['a'], location: 'p', cause_event_id: null, result_event_id: null })],
  utterance: [item('say', '乙回答：“门已开。”', { speaker: 'b', listeners: ['a'], original_text: '门已开。', mode: 'spoken' })],
  cognition: [item('know', '甲终于知道门开了。', { holder: 'a', proposition: '门开了', attitude: 'known', channel: '乙告知', source_event_id: null, source_utterance_id: 'say' })],
  state_change: [item('state', '甲收起铜匙。', { entity_id: 'a', attribute: '持有物', new_value: '铜匙' })],
  thread: [item('th', '岸上传来夜钟', { thread_id: 'th', thread_kind: 'suspense', first_pos: [1, 1], action: 'plant', status: 'open' })],
  world_rule: [item('rule', '今夜潮门不落。', { rule: '今夜潮门不落', origin: 'prose' })],
})
let modelCalls = 0
const responses = []
const upstream = createServer(async (req, res) => {
  for await (const _ of req) { /* 消费请求体，不打印测试正文或认证头。 */ }
  modelCalls++
  const next = responses.shift()
  if (!next) { res.writeHead(500); res.end('Unexpected model request'); return }
  next.onStart?.()
  if (next.wait) await next.wait
  res.writeHead(200, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ choices: [{ message: { role: 'assistant', content: typeof next.value === 'string' ? next.value : JSON.stringify(next.value) }, finish_reason: 'stop' }], usage: { prompt_tokens: 100, completion_tokens: 80, total_tokens: 180 } }))
})
const child = spawn(process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe',
  ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'],
  { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' } })
const diagnostics = []
child.stderr.on('data', (d) => diagnostics.push(d.toString()))
let browser, page, releaseCancel
try {
  const startup = await new Promise((resolve, reject) => {
    let out = ''
    const timer = setTimeout(() => reject(new Error('Backend startup timeout')), 20000)
    child.on('error', (e) => { clearTimeout(timer); reject(e) })
    child.on('exit', (code) => { clearTimeout(timer); reject(new Error(`Backend exited ${code}: ${diagnostics.join('')}`)) })
    child.stdout.on('data', (d) => {
      out += d
      const line = out.split(/\r?\n/).find((s) => s.startsWith('{') && s.endsWith('}'))
      if (line) { clearTimeout(timer); resolve(JSON.parse(line)) }
    })
  })
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const api = async (url, method = 'GET', body) => {
    const res = await fetch(startup.url + '/api' + url, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await res.json(); assert(res.ok, JSON.stringify(data)); return data
  }
  const first = await api('/projects', 'POST', { title: '章节提炼隔离甲', characters: [{ id: 'jia', name: '甲', description: '旅人' }] })
  const second = await api('/projects', 'POST', { title: '章节提炼隔离乙' })
  const makeChapter = async (content, title) => {
    const c = await api(`/projects/${first.id}/chapters`, 'POST', { title })
    return api(`/projects/${first.id}/chapters/${c.id}`, 'PUT', { expected_revision: 0, content })
  }
  const sign = async (c) => {
    const base = `/projects/${first.id}/chapters/${c.id}`
    const check = await api(base + '/check', 'POST', { expected_revision: c.revision })
    await api(base + '/commit', 'POST', { expected_revision: c.revision, check_id: check.id, idempotency_key: check.id, acknowledge_insufficient: true, acknowledgement_reason: '隔离受控测试。' })
  }
  const chapter = await makeChapter(text, '铜匙'); await sign(chapter)
  const long = await makeChapter('雨落到河面。'.repeat(1500), '长章'); await sign(long)
  const draft = await makeChapter('尚未签收的正文。', '草稿')
  const base = `/v2/projects/${first.id}/chapters/${chapter.id}/memory-v2`
  const provider = (await api('/v2/providers', 'POST', { name: '受控提炼', mode: 'remote', protocol: 'openai-chat', base_url: `http://127.0.0.1:${upstream.address().port}/v1`, api_key: 'isolated-key' })).provider
  await api('/v2/routes', 'PUT', { routes: { steward: { provider_id: provider.id, model: 'controlled' } } })
  browser = await chromium.launch({ executablePath: ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync), headless: true })
  page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  page.setDefaultTimeout(15000)
  const errors = []; page.on('pageerror', (e) => errors.push(e.message))
  const external = []
  page.on('request', (req) => { if (!req.url().startsWith(startup.url) && !req.url().startsWith('data:')) external.push(req.url()) })
  await page.goto(startup.url)
  await page.getByLabel('切换作品', { exact: true }).selectOption(first.id)
  await page.locator('nav[aria-label="工作台视图"]:visible').getByRole('button', { name: 'Bot', exact: true }).click()
  await page.getByRole('button', { name: '记忆资料', exact: true }).click()
  const panel = page.getByRole('region', { name: '长篇记忆检索', exact: true })
  const open = () => panel.locator('summary').filter({ hasText: /^章节提炼与确认清单$/ }).click()
  await open()
  const pick = (id) => panel.getByLabel('提炼章节', { exact: true }).selectOption(id)
  const list = page.getByRole('region', { name: '章节记忆确认', exact: true })
  await pick(draft.id)
  assert(await list.getByRole('button', { name: '提炼本章（模型调用）', exact: true }).isDisabled())
  await pick(chapter.id)
  await list.getByText('本章尚无提炼条目。', { exact: true }).waitFor()
  assert.equal(modelCalls, 0)
  const payload = seven()
  payload.world_rule.push(item('bad-quote', '不存在的引文', { rule: '不可凭空入库', origin: 'prose' }))
  responses.push({ value: payload })
  await list.getByLabel('提炼累计调用上限', { exact: true }).fill('1')
  await list.getByRole('button', { name: '提炼本章（模型调用）', exact: true }).click()
  await list.getByText('提炼完成 · 完成 1/1 段 · 已调用 1/1 次', { exact: true }).waitFor()
  assert.equal(modelCalls, 1)
  await list.getByText('丢弃条目 · 1', { exact: true }).click()
  await list.getByText(/quote_not_found/).waitFor()
  // 人物认知依赖尚未确认时应保留，并显示后端拒绝原因。
  const cognition = list.getByRole('listitem', { name: '人物认知候选 know', exact: true })
  await cognition.getByRole('button', { name: '确认此项', exact: true }).click()
  await list.getByText('章节记忆操作失败', { exact: true }).waitFor()
  assert.equal((await api(base + '/records')).records.length, 0)
  for (const key of ['a', 'b', 'p']) await list.getByLabel(`选择候选 ${key}`, { exact: true }).check()
  await list.getByRole('button', { name: '确认所选（3）', exact: true }).click()
  await list.getByText('已保存 3 项作者决定。', { exact: true }).waitFor()
  const records = (await api(base + '/records')).records
  assert.equal(records.filter((r) => r.kind === 'entity').length, 3)
  assert.equal(records.filter((r) => ['event', 'utterance'].includes(r.kind) && r.confirmation_status === 'unconfirmed').length, 2)
  const state = list.getByRole('listitem', { name: '状态变化候选 state', exact: true })
  await state.getByRole('button', { name: '修改此项', exact: true }).click()
  await list.getByLabel('修改新值', { exact: true }).fill('铜匙（随身持有）')
  let confirmDialogs = 0
  const dismiss = async (dialog) => { confirmDialogs++; await dialog.dismiss() }
  page.on('dialog', dismiss)
  await pick(long.id)
  assert.equal(await panel.getByLabel('提炼章节', { exact: true }).inputValue(), chapter.id)
  assert.equal(confirmDialogs, 1)
  await page.getByLabel('视角', { exact: true }).selectOption('jia')
  assert.equal(await page.getByLabel('视角', { exact: true }).inputValue(), 'god')
  assert.equal(confirmDialogs, 2)
  page.off('dialog', dismiss)
  await list.getByLabel('修改原文依据', { exact: true }).fill('错误引文')
  await list.getByRole('button', { name: '保存修改并确认', exact: true }).click()
  await list.getByText(/修改的引文必须在当前签收正文中唯一定位/).waitFor()
  await list.getByLabel('修改原文依据', { exact: true }).fill('甲收起铜匙。')
  await list.getByRole('button', { name: '保存修改并确认', exact: true }).click()
  await list.getByRole('form', { name: '修改记忆候选', exact: true }).waitFor({ state: 'detached' })
  assert.equal((await api(base + '/records')).records.find((r) => r.kind === 'state_change').payload.new_value, '铜匙（随身持有）')
  await cognition.getByRole('button', { name: '确认此项', exact: true }).click()
  await cognition.waitFor({ state: 'detached' })
  const thread = list.getByRole('listitem', { name: '伏笔与承诺候选 th', exact: true })
  await thread.getByRole('button', { name: '驳回此项', exact: true }).click()
  await thread.waitFor({ state: 'detached' })
  await list.getByLabel('候选状态筛选', { exact: true }).selectOption('history')
  await list.getByRole('listitem', { name: '伏笔与承诺候选 th', exact: true }).getByText('已驳回', { exact: true }).waitFor()
  const confirmedCognition = list.getByRole('listitem', { name: '人物认知候选 know', exact: true })
  await confirmedCognition.getByRole('button', { name: '撤销确认', exact: true }).click()
  await confirmedCognition.getByText('已撤销', { exact: true }).waitFor()
  await list.getByLabel('候选状态筛选', { exact: true }).selectOption('automatic')
  await list.getByText('已保存·未确认', { exact: true }).first().waitFor()
  await list.evaluate((element) => element.scrollIntoView({ block: 'start' }))
  await page.screenshot({ path: path.join(evidence, 'desktop-confirmation.png'), fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  await list.evaluate((element) => element.scrollIntoView({ block: 'start' }))
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false)
  await page.screenshot({ path: path.join(evidence, 'mobile-confirmation.png'), fullPage: true })
  await page.setViewportSize({ width: 1440, height: 1000 })
  assert.equal(modelCalls, 1, '作者决定不能调用模型')

  // S5 只在作者全书视角展开导航；重建、穿透四层与读取原文均不增加模型请求。
  const navToggle = panel.locator('summary').filter({ hasText: /^分层导航摘要$/ })
  await navToggle.click()
  const nav = page.getByRole('region', { name: '作者分层导航' })
  await nav.getByRole('button', { name: '重建导航' }).click()
  await nav.getByRole('button', { name: '未分节章节' }).click()
  await nav.getByRole('button', { name: '第 1 章 · 铜匙' }).click()
  await nav.getByLabel('导航展开方式').selectOption('references')
  await nav.getByText('持有物：铜匙（随身持有）', { exact:true }).waitFor()
  await nav.getByLabel('导航展开方式').selectOption('children')
  await nav.getByRole('button', { name: '第 1 章 · 第 1 段场景' }).click()
  await nav.getByRole('button', { name: '展开签收原文' }).click()
  await nav.getByText(text, { exact:true }).waitFor()
  await nav.screenshot({ path:path.join(evidence,'navigation-source.png') })
  await navToggle.click()
  assert.equal(modelCalls,1)
  await page.getByLabel('视角', { exact:true }).selectOption('jia')
  assert.equal(await navToggle.count(),0)
  await page.getByLabel('视角', { exact:true }).selectOption('god')
  await open(); await pick(chapter.id)

  // 长章第2段失败：刷新不重试，显式恢复只调用失败段，保留已完成段。
  await pick(long.id)
  await list.getByText('本章尚无提炼条目。', { exact: true }).waitFor()
  responses.push({ value: empty() }, { value: '{"entity":' })
  await list.getByLabel('提炼累计调用上限', { exact: true }).fill('2')
  await list.getByRole('button', { name: '提炼本章（模型调用）', exact: true }).click()
  await list.getByText('失败 · 完成 1/2 段 · 已调用 2/2 次', { exact: true }).waitFor()
  const beforeResume = modelCalls
  await list.getByRole('button', { name: '刷新清单', exact: true }).click()
  await delay(1500)
  assert.equal(modelCalls, beforeResume)
  responses.push({ value: empty() })
  await list.getByLabel('提炼累计调用上限', { exact: true }).fill('3')
  await list.getByRole('button', { name: '恢复未完成段（模型调用）', exact: true }).click()
  await list.getByText('提炼完成 · 完成 2/2 段 · 已调用 3/3 次', { exact: true }).waitFor()
  assert.equal(modelCalls, beforeResume + 1)

  // 取消有独立任务版本，不能误用旧 Steward 无版本取消接口。
  let cancelStarted
  const cancelRequest = new Promise((resolve) => { cancelStarted = resolve })
  responses.push({ value: empty(), onStart: cancelStarted, wait: new Promise((resolve) => { releaseCancel = resolve }) })
  await list.getByLabel('提炼累计调用上限', { exact: true }).fill('2')
  await list.getByRole('button', { name: '提炼本章（模型调用）', exact: true }).click()
  await list.getByText(/提炼中 · 完成 0\/2 段 · 已调用 1\/2 次/).waitFor()
  await cancelRequest
  const callsAtCancel = modelCalls
  await list.getByRole('button', { name: '取消本次提炼', exact: true }).click()
  await list.getByText('取消已提交，等待当前请求停止。', { exact: true }).waitFor()
  releaseCancel()
  await list.getByText(/已取消 · 完成 0\/2 段/).waitFor()
  assert.equal(modelCalls, callsAtCancel)

  // 在途旧作品响应不能回填到新作品。
  await pick(chapter.id)
  await list.getByRole('listitem', { name: '状态变化候选 state', exact: true }).waitFor({ state: 'detached' })
  let release, observed
  const gate = new Promise((resolve) => { release = resolve })
  const started = new Promise((resolve) => { observed = resolve })
  const pattern = `**/api/v2/projects/${first.id}/chapters/${chapter.id}/memory-v2/items`
  await page.route(pattern, async (route) => { const res = await route.fetch(); observed(); await gate; await route.fulfill({ response: res }) })
  await list.getByRole('button', { name: '刷新清单', exact: true }).click()
  await started
  await page.getByLabel('切换作品', { exact: true }).selectOption(second.id)
  release(); await delay(300)
  assert.equal(await panel.getByText('铜匙（随身持有）', { exact: true }).count(), 0)
  await page.unroute(pattern)
  await page.getByLabel('切换作品', { exact: true }).selectOption(first.id)
  await open(); await pick(chapter.id)
  await list.getByLabel('候选状态筛选', { exact: true }).selectOption('all')
  await list.getByText('铜匙（随身持有）', { exact: true }).waitFor()
  const rewrite = await api(`/projects/${first.id}/chapters/${chapter.id}`, 'PUT', { expected_revision: chapter.revision, content: text.replace('铜匙', '银匙') })
  await sign(rewrite)
  await page.getByRole('button', { name: '刷新记忆', exact: true }).click()
  await list.getByRole('listitem', { name: '状态变化候选 state', exact: true }).getByText('已过期', { exact: true }).waitFor()
  const staleRule = list.getByRole('listitem', { name: '正文规则候选 rule', exact: true })
  assert.equal(await staleRule.getByRole('button', { name: '确认此项', exact: true }).count(), 0)
  assert(await staleRule.getByRole('button', { name: '修改此项', exact: true }).isDisabled())
  await page.screenshot({ path: path.join(evidence, 'rewrite-stale.png'), fullPage: true })
  const finalCalls = modelCalls
  await page.reload()
  await page.getByLabel('切换作品', { exact: true }).selectOption(first.id)
  await page.getByRole('button', { name: '记忆资料', exact: true }).click()
  await open(); await pick(chapter.id)
  await list.getByLabel('候选状态筛选', { exact: true }).selectOption('history')
  await staleRule.getByText('已过期', { exact: true }).waitFor()
  assert.equal(modelCalls, finalCalls)
  assert.deepEqual(errors, [])
  assert.deepEqual(external, [])
  assert.equal(responses.length, 0)
  writeFileSync(path.join(evidence, 'result.json'), JSON.stringify({ passed: true, model_calls: modelCalls, paid_calls: 0, errors, external, tested: ['signed-only', 'seven-types', 'discarded-quotes', 'dependency-block', 'batch-entities', 'auto-unconfirmed', 'edit-evidence-validation', 'edit-navigation-guard', 'reject-retire', 'partial-resume', 'no-auto-retry', 'versioned-cancel', 'project-race', 'rewrite-stale', 'reload', 'mobile'] }, null, 2))
  console.log('PASS chapter memory: extraction, decisions, evidence, dependencies, cancellation, partial resume, stale/race protection, reload and layout')
} catch (error) {
  if (page) { writeFileSync(path.join(evidence, 'failure.txt'), await page.locator('body').innerText()); await page.screenshot({ path: path.join(evidence, 'failure.png'), fullPage: true }) }
  throw error
} finally {
  releaseCancel?.()
  if (browser) await browser.close()
  child.kill()
  await Promise.race([once(child, 'exit'), delay(3000)])
  upstream.closeAllConnections(); upstream.close()
  rmSync(temp, { recursive: true, force: true })
}
