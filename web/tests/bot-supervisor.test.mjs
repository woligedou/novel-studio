// Isolated backend and controlled local upstream; never uses production data or paid models.
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'
import { answerMemoryTools, memoryRequest } from './memory-tools-fixture.mjs'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
assert(executablePath, 'A local Chromium browser is required')
const fixture = spawnSync(python, ['-X', 'utf8', '-c', 'import json; from novel_studio.v2.creation_contract import demo; print(json.dumps(demo("direction"),ensure_ascii=False))'], { cwd: root, encoding: 'utf8', windowsHide: true })
assert.equal(fixture.status, 0, fixture.stderr)
const directionOutput = JSON.parse(fixture.stdout)
const temp = mkdtempSync(path.join(root, '.nstest-bot-'))
const evidence = path.join(root, 'web/artifacts/bot')
mkdirSync(evidence, { recursive: true })
const calls = []
const wireCalls = []
const diagnostics = []
const botReasoning = 'Bot 统筹推理夹具：先检查实际状态和作者确认边界。'
const chiefReasoning = '创作主编推理夹具：提出故事方向候选，保留作者选择。'
const reportReply = '创作主编已交付一夜借宿的故事方向候选，请先审阅并确认 D1。'
let holdChief = false
let releaseChief = () => {}
let chiefGate = Promise.resolve()
const upstream = createServer(async (req, res) => {
  try {
    let raw = ''; for await (const chunk of req) raw += chunk
    const body = JSON.parse(raw)
    wireCalls.push(body)
    if (answerMemoryTools(body, res)) return
    const role = body.model.replace('fixture-', '')
    const system = body.messages[0].content
    const { prompt } = memoryRequest(body)
    const kind = system.startsWith('【Bot 总调度') ? 'plan' : system.startsWith('【Bot 交付汇总') ? 'report' : 'chief'
    calls.push({ role, kind, body })
    await delay(40)
    let content
    if (kind === 'plan') {
      const input = JSON.parse(prompt)
      content = JSON.stringify({
        reply: input.mode === 'discuss' ? '建议先让创作主编提出故事方向，等你决定是否执行。' : '我会把故事方向交给创作主编，拿到候选后等你确认。',
        action: 'direction',
        arguments: { instruction: '围绕修屋换借宿提出一个故事方向。' },
        reason: '当前作品尚需明确故事方向，创作主编负责文学方向候选。',
        expected_result: '一个可审阅的故事方向候选，未经作者确认不继续规划。',
        questions: [],
      })
    } else if (kind === 'report') {
      content = JSON.stringify({ reply: reportReply, questions: ['你是否选择 D1 作为故事方向？'] })
    } else {
      assert.equal(role, 'chief', 'Only the configured chief may receive the delegated fixture')
      assert(system.startsWith('【创作工作区'), 'Chief must receive its own professional contract')
      if (holdChief) await chiefGate
      content = JSON.stringify(directionOutput)
    }
    res.writeHead(200, { 'Content-Type': 'application/json' })
    res.end(JSON.stringify({ choices: [{ message: { content, reasoning_content: role === 'chief' ? chiefReasoning : botReasoning } }], usage: { total_tokens: 50 } }))
  } catch (error) {
    diagnostics.push(`Controlled upstream: ${error.stack || error}`)
    if (!res.headersSent) res.writeHead(500, { 'Content-Type': 'application/json' })
    res.end(JSON.stringify({ error: { message: 'Controlled fixture failed' } }))
  }
})
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
child.stderr.on('data', (buffer) => diagnostics.push(buffer.toString()))
let browser
try {
  const startup = await new Promise((resolve, reject) => {
    let out = ''
    const timer = setTimeout(() => reject(new Error('Backend startup timeout')), 20000)
    child.on('error', (error) => { clearTimeout(timer); reject(error) })
    child.on('exit', (code) => { clearTimeout(timer); reject(new Error(`Backend exit ${code}\n${diagnostics.join('')}`)) })
    child.stdout.on('data', (buffer) => {
      out += buffer
      const line = out.split(/\r?\n/).find((text) => text.startsWith('{') && text.endsWith('}'))
      if (line) { clearTimeout(timer); resolve(JSON.parse(line)) }
    })
  })
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const api = async (suffix, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + suffix, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json()
    assert(response.ok, `${suffix}: ${JSON.stringify(data)}`)
    return data
  }
  const waitUntil = async (check, label) => {
    for (let i = 0; i < 180; i++) { const result = await check(); if (result) return result; await delay(100) }
    throw new Error(`${label} timeout\n${diagnostics.join('')}`)
  }
  const project = await api('/projects', 'POST', { title: 'Bot 统筹隔离验收', genre: '短篇', premise: '旅人修屋换取一夜借宿。', world: '普通村镇，修缮需要劳动与材料。' })
  const pid = project.id || project.project?.id
  assert(pid, JSON.stringify(project))
  const other = await api('/projects', 'POST', { title: '另一部隔离作品' })
  const otherId = other.id || other.project?.id
  const chapter = await api(`/projects/${pid}/chapters`, 'POST', { title: '檐下约定', plan: '主角修屋换取借宿。' })
  const cid = chapter.id || chapter.chapter?.id
  assert(otherId && cid)
  const base = `/v2/projects/${pid}/bot`
  const creationBase = `/v2/projects/${pid}/creation`
  const provider = (await api('/v2/providers', 'POST', { name: 'Bot 本机受控夹具', mode: 'remote', protocol: 'openai-chat', base_url: `http://127.0.0.1:${upstream.address().port}/v1`, api_key: 'bot-local-fixture-secret' })).provider
  await api('/v2/routes', 'PUT', { routes: Object.fromEntries(['steward', 'chief'].map((role) => [role, { provider_id: provider.id, model: 'fixture-' + role }])) })
  browser = await chromium.launch({ executablePath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1600, height: 1100 } })
  const errors = []
  const logQueries = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname === '/api/v2/logs') logQueries.push(Object.fromEntries(url.searchParams))
  })
  const nav = async (label) => { await page.locator('nav[aria-label="工作台视图"]:visible').getByRole('button', { name: label, exact: true }).click() }
  const taskDetails = () => page.getByRole('article', { name: 'Bot 任务详情', exact: true })
  const history = () => page.getByRole('complementary', { name: 'Bot 任务历史', exact: true })
  const modelCalls = () => page.getByRole('region', { name: '真实模型调用', exact: true })
  const waitTask = async (id, status) => {
    const task = await waitUntil(async () => {
      const entry = (await api(base)).tasks.find((item) => item.id === id)
      return entry && entry.status !== 'running' ? entry : null
    }, `Bot task ${id}`)
    assert.equal(task.status, status, JSON.stringify(task))
    return task
  }
  const startTask = async (mode, instruction) => {
    await page.getByLabel('给 Bot 的要求', { exact: true }).fill(instruction)
    const response = page.waitForResponse((value) => new URL(value.url()).pathname === '/api' + base + '/tasks' && value.request().method() === 'POST')
    await page.getByRole('button', { name: mode === 'discuss' ? '与 Bot 讨论' : '交给 Bot 执行', exact: true }).click()
    const result = await response
    const data = await result.json()
    assert(result.ok(), JSON.stringify(data))
    return data.task
  }
  const openCall = async (index = 1) => {
    const call = modelCalls().locator('details.bot-call').nth(index)
    await call.waitFor()
    if (!await call.evaluate((element) => element.open)) await call.locator(':scope > summary').click()
    const reasoning = call.locator('.bot-call-pane').first()
    if (!await reasoning.evaluate((element) => element.open)) await reasoning.locator(':scope > summary').click()
    return call
  }
  const clearToasts = async () => {
    while (await page.getByRole('button', { name: '关闭提示', exact: true }).count()) await page.getByRole('button', { name: '关闭提示', exact: true }).first().click()
  }
  const noOverflow = async (label) => {
    const result = await page.evaluate(() => ({
      page: document.documentElement.scrollWidth <= innerWidth + 1,
      outside: [...document.querySelectorAll('.bot-page, .bot-page *')].filter((element) => {
        const rect = element.getBoundingClientRect()
        return rect.width > 0 && rect.height > 0 && (rect.left < -1 || rect.right > innerWidth + 1)
      }).map((element) => `${element.tagName}.${element.className}`).slice(0, 8),
    }))
    assert(result.page && !result.outside.length, `${label} overflow: ${JSON.stringify(result)}`)
  }

  await page.goto(startup.url)
  await page.getByLabel('切换作品', { exact: true }).selectOption(pid)
  await page.getByRole('main', { name: 'Bot', exact: true }).waitFor()
  assert.equal(await page.getByRole('tab', { name: 'Bot 统筹', exact: true }).getAttribute('aria-selected'), 'true')
  assert.equal(await page.getByLabel('岗位任务', { exact: true }).count(), 0, 'Legacy task controls must not replace the default supervisor')
  assert.equal(await page.getByLabel('总调用上限', { exact: true }).inputValue(), '12')
  await page.getByLabel('工作范围', { exact: true }).selectOption('chapter')
  await page.getByLabel('本次章节', { exact: true }).selectOption(cid)
  const discussionGoal = '先讨论修屋换借宿的故事方向，不安排实际创作。'
  const discussion = await startTask('discuss', discussionGoal)
  const discussed = await waitTask(discussion.id, 'completed')
  assert.equal(discussed.chapter_id, cid)
  assert.equal(discussed.used_calls, 2)
  assert.equal(discussed.steps[0].action, 'direction')
  assert.equal(discussed.steps[0].status, 'proposed')
  assert(!discussed.steps[0].child_id, 'A discussed plan must not dispatch a child')
  assert.equal((await api(creationBase)).jobs.length, 0)
  assert.deepEqual(calls.map((item) => item.role), ['steward'])
  await taskDetails().getByText('本轮仅讨论，未调用专业岗位。', { exact: true }).waitFor()
  await page.getByRole('region', { name: 'Bot 建议计划', exact: true }).getByText('计划，尚未委派', { exact: true }).waitFor()

  await page.getByLabel('工作范围', { exact: true }).selectOption('project')
  const executionGoal = '请让创作主编提出修屋换借宿的故事方向，交给我确认。'
  const execution = await startTask('execute', executionGoal)
  const executed = await waitTask(execution.id, 'awaiting_author')
  assert.equal(executed.chapter_id, '')
  assert.equal(executed.used_calls, 6, 'Parent planning, chief generation, report and their memory rounds share the total budget')
  assert.equal(executed.steps.length, 1)
  assert.equal(executed.steps[0].child_type, 'creation')
  assert.equal(executed.steps[0].status, 'completed')
  const childId = executed.steps[0].child_id
  const revisionId = executed.steps[0].result.revision_id
  assert(childId && revisionId)
  const creation = await api(creationBase)
  assert.equal(creation.jobs.find((item) => item.id === childId).status, 'completed')
  assert.equal(creation.revisions.find((item) => item.id === revisionId).status, 'proposed', 'Bot cannot approve its own candidate')
  assert(memoryRequest(calls.find((item) => item.role === 'chief').body).prompt.includes(executionGoal), 'The actual child receives the original author goal')
  await taskDetails().getByText('等你确认', { exact: true }).waitFor()
  await page.getByRole('region', { name: 'Bot 回复', exact: true }).getByText(reportReply, { exact: false }).waitFor()
  await taskDetails().locator('.bot-step-details > summary').click()
  await taskDetails().locator('.bot-step-details dd').filter({ hasText: childId }).waitFor()
  await page.waitForFunction(() => document.querySelectorAll('.bot-calls > .bot-call').length === 4)
  const parentCall = await openCall()
  await parentCall.locator('.bot-call-pane').first().getByText(botReasoning, { exact: true }).waitFor()
  assert((await parentCall.locator('.bot-call-pane').nth(1).innerText()).includes('"action":"direction"'), 'Parent raw output is separate from returned reasoning')
  await page.getByLabel('调用记录范围', { exact: true }).selectOption(childId)
  await page.waitForFunction(() => document.querySelectorAll('.bot-calls > .bot-call').length === 2)
  assert.equal(await modelCalls().locator('details.bot-call > summary').filter({ hasText: '创作主编' }).count(), 2)
  const chiefCall = await openCall()
  await chiefCall.locator('.bot-call-pane').first().getByText(chiefReasoning, { exact: true }).waitFor()
  assert((await chiefCall.locator('.bot-call-pane').nth(1).innerText()).includes('一夜借宿'))
  assert(logQueries.some((query) => query.project_id === pid && query.run_id === executed.id && query.observation_only === '1'))
  assert(logQueries.some((query) => query.project_id === pid && query.run_id === childId && query.observation_only === '1'))
  const parentLogs = (await api('/v2/logs?' + new URLSearchParams({ project_id: pid, run_id: executed.id, observation_only: '1' }))).logs
  const childLogs = (await api('/v2/logs?' + new URLSearchParams({ project_id: pid, run_id: childId, observation_only: '1' }))).logs
  assert.equal(parentLogs.length, 4)
  assert.equal(childLogs.length, 2)
  assert(parentLogs.every((log) => log.node_id === 'steward'))
  assert.equal(childLogs[0].node_id, 'chief')
  assert(parentLogs.every((log) => !log.prompt && !log.system_prompt), 'Observation requests do not transfer full prompts')
  assert(!JSON.stringify([...parentLogs, ...childLogs]).includes('bot-local-fixture-secret'))
  assert(!await page.locator('body').innerText().then((text) => text.includes('bot-local-fixture-secret')))
  await chiefCall.locator(':scope > summary').click()
  await taskDetails().locator('.bot-step-details > summary').click()
  await clearToasts()
  await page.getByRole('heading', { level: 1, name: 'Bot', exact: true }).scrollIntoViewIfNeeded()
  await noOverflow('desktop')
  await page.screenshot({ path: path.join(evidence, 'bot-supervisor-desktop.png'), animations: 'disabled' })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('heading', { level: 1, name: 'Bot', exact: true }).scrollIntoViewIfNeeded()
  await noOverflow('mobile')
  await page.screenshot({ path: path.join(evidence, 'bot-supervisor-mobile.png'), animations: 'disabled' })
  await taskDetails().getByRole('heading', { name: '委派过程', exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'bot-dispatch-mobile.png'), animations: 'disabled' })
  await page.setViewportSize({ width: 1600, height: 1100 })

  await taskDetails().getByRole('button', { name: '前往主编审阅', exact: true }).click()
  await page.getByRole('main', { name: '创作主编', exact: true }).waitFor()
  await page.getByRole('article', { name: '规划候选', exact: true }).getByRole('heading', { name: /故事方向/ }).waitFor()
  await page.locator('#creation-choice').selectOption('D1')
  await page.getByRole('button', { name: '确认此版本', exact: true }).click()
  await page.getByRole('button', { name: '确认此版本', exact: true }).waitFor({ state: 'hidden' })
  assert.equal((await api(creationBase)).revisions.find((item) => item.id === revisionId).status, 'approved')
  await page.getByRole('dialog', { name: 'Bot 工作面板 · 规划与方案', exact: true }).getByRole('button', { name: '回到对话', exact: true }).click()
  await nav('Bot')
  await history().getByRole('button').filter({ hasText: executionGoal }).waitFor()
  await page.getByRole('button', { name: '刷新任务', exact: true }).click()
  await history().getByRole('button').filter({ hasText: discussionGoal }).waitFor()
  await page.reload()
  await page.getByRole('tab', { name: 'Bot 统筹', exact: true }).waitFor()
  // Existing workspace bootstrap restores its saved active project; task history is scoped to the selected book.
  await page.getByLabel('切换作品', { exact: true }).selectOption(pid)
  await history().getByRole('button').filter({ hasText: executionGoal }).waitFor()
  assert.equal(await history().getByRole('button').count(), 2)
  assert.deepEqual((await api(base)).tasks.map((task) => task.id).sort(), [discussion.id, execution.id].sort())

  // A cancelled navigation preserves the unsent author instruction.
  const unsent = '这段要求尚未提交，应在取消离开后保留。'
  await page.getByLabel('给 Bot 的要求', { exact: true }).fill(unsent)
  const guardDialog = page.waitForEvent('dialog')
  const rejectedNavigation = nav('主编')
  const dialog = await guardDialog
  assert(dialog.message().includes('尚未提交'))
  await dialog.dismiss()
  await rejectedNavigation
  assert.equal(await page.getByLabel('给 Bot 的要求', { exact: true }).inputValue(), unsent)
  await page.getByLabel('给 Bot 的要求', { exact: true }).fill('')
  await page.getByLabel('切换作品', { exact: true }).selectOption(otherId)
  await history().getByText('当前作品暂无 Bot 任务。', { exact: true }).waitFor()
  assert.equal(await history().getByRole('button').count(), 0)
  assert.equal(await page.getByRole('article', { name: 'Bot 任务详情', exact: true }).count(), 0)
  await page.getByLabel('切换作品', { exact: true }).selectOption(pid)
  await history().getByRole('button').filter({ hasText: executionGoal }).waitFor()
  await page.getByRole('tab', { name: '设定与记忆', exact: true }).click()
  await page.getByLabel('岗位任务', { exact: true }).waitFor()
  await page.getByRole('tab', { name: 'Bot 统筹', exact: true }).click()
  await page.getByLabel('给 Bot 的要求', { exact: true }).waitFor()

  // Hold the real child response so cancellation is exercised during delegation.
  holdChief = true
  chiefGate = new Promise((resolve) => { releaseChief = resolve })
  const callCount = calls.length
  const wireBeforeCancellation = wireCalls.length
  const revisionCount = (await api(creationBase)).revisions.length
  const cancellation = await startTask('execute', '取消验收：先安排主编提出另一条方向，稍后停止。')
  await waitUntil(() => calls.slice(callCount).some((item) => item.role === 'chief'), 'Controlled chief call')
  const cancelResponse = page.waitForResponse((value) => new URL(value.url()).pathname === '/api' + base + `/tasks/${cancellation.id}/cancel` && value.request().method() === 'POST')
  await page.getByRole('button', { name: '取消任务', exact: true }).click()
  const cancelResult = await cancelResponse
  assert(cancelResult.ok())
  assert.equal((await cancelResult.json()).task.cancel_requested, true)
  holdChief = false; releaseChief()
  const cancelled = await waitTask(cancellation.id, 'cancelled')
  assert(cancelled.steps[0].child_id, 'Cancellation must cover an actual delegated child')
  assert.equal(cancelled.steps[0].status, 'cancelled')
  assert.equal((await api(creationBase)).jobs.find((item) => item.id === cancelled.steps[0].child_id).status, 'cancelled')
  assert.equal((await api(creationBase)).revisions.length, revisionCount, 'Cancellation must not create a new candidate')
  assert(!calls.slice(callCount).some((item) => item.kind === 'report'), 'Cancellation must not trigger an extra summary call')
  assert.equal(wireCalls.length, wireBeforeCancellation + 4, 'Only planner and actual child tool/draft requests; cancellation cannot start a summary tool round')
  await taskDetails().getByText('已取消', { exact: true }).first().waitFor()
  await page.reload()
  await page.getByLabel('切换作品', { exact: true }).selectOption(pid)
  await history().getByRole('button').filter({ hasText: '取消验收：' }).waitFor()
  assert.equal(await history().getByRole('button').count(), 3)
  assert.deepEqual(errors, [])
  writeFileSync(path.join(evidence, 'verification.json'), JSON.stringify({
    verified: new Date().toISOString(), isolated: true,
    tasks: [discussion.id, execution.id, cancellation.id],
    calls: calls.map(({ role, kind }) => ({ role, kind })),
    checks: ['supervisor default', 'discussion does not dispatch', 'chapter scope', 'real chief delegation', 'shared call budget', 'author approval boundary', 'parent and child observations', 'reasoning and output separation', 'chief review navigation', 'persistent history', 'draft navigation guard', 'project isolation', 'legacy tab', 'delegated cancellation', 'desktop and mobile no overflow'],
  }, null, 2))
  console.log('PASS Bot supervisor: discuss, real chief dispatch, author approval, parent/child observations, history, guards, cancellation, desktop/mobile')
} finally {
  holdChief = false; releaseChief()
  await browser?.close()
  child.kill()
  upstream.closeAllConnections?.(); upstream.close()
  for (let i = 0; i < 30 && child.exitCode === null; i++) await delay(100)
  const resolvedTemp = path.resolve(temp)
  assert(resolvedTemp.startsWith(root + path.sep) && path.basename(resolvedTemp).startsWith('.nstest-bot-'), 'Cleanup must stay within the isolated test directory')
  rmSync(resolvedTemp, { recursive: true, force: true })
}
