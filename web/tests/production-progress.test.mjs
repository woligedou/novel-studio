// Isolated backend and authored response fixtures; never production data or model calls.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const webDist = process.env.WEB_DIST && path.resolve(process.env.WEB_DIST)
assert(webDist && existsSync(path.join(webDist, 'index.html')), 'WEB_DIST must point to an existing staged build')
assert.notEqual(webDist.toLowerCase(), path.join(root, 'web', 'dist').toLowerCase(), 'Do not use the production build')
const evidenceRoot = path.resolve(process.env.PROGRESS_EVIDENCE || 'E:/codex/production-progress-20261120/browser')
assert(!evidenceRoot.toLowerCase().startsWith(root.toLowerCase() + path.sep), 'Evidence and data must stay outside the source tree')
mkdirSync(evidenceRoot, { recursive: true })
const temp = mkdtempSync(path.join(evidenceRoot, 'data-'))
const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
assert(executablePath, 'A local Chromium browser is required')
const diagnostics = []
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', webDist, '--log-level', 'WARN'], {
  cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' },
})
child.stderr.on('data', (buffer) => diagnostics.push(buffer.toString()))
let browser, page, releaseHeld, releaseChapter
const checks = []

try {
  const startup = await new Promise((resolve, reject) => {
    let out = ''
    const timer = setTimeout(() => reject(new Error('Backend startup timeout')), 20000)
    child.once('error', (error) => { clearTimeout(timer); reject(error) })
    child.once('exit', (code) => { clearTimeout(timer); reject(new Error(`Backend exit ${code}\n${diagnostics.join('')}`)) })
    child.stdout.on('data', (buffer) => {
      out += buffer
      const line = out.split(/\r?\n/).find((text) => text.startsWith('{') && text.endsWith('}'))
      if (line) { clearTimeout(timer); resolve(JSON.parse(line)) }
    })
  })
  const api = async (suffix, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + suffix, {
      method, headers: { 'Content-Type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    })
    const data = await response.json()
    assert(response.ok, `${suffix}: ${JSON.stringify(data)}`)
    return data
  }
  const work = await api('/projects', 'POST', { title: '制作进度隔离验收' })
  const first = await api(`/projects/${work.id}/chapters`, 'POST', { title: '起程', plan: '人物离开故乡。' })
  const second = await api(`/projects/${work.id}/chapters`, 'POST', { title: '渡口', plan: '人物抵达渡口。' })
  const other = await api('/projects', 'POST', { title: '切换后的另一部作品' })
  const untouched = await api(`/projects/${work.id}`)
  const liveEmpty = await api(`/v2/projects/${other.id}/progress`)
  assert.equal(liveEmpty.project_id, other.id)
  assert(liveEmpty.groups.length > 0, 'An empty work must still show the preparation checklist')
  assert.equal(liveEmpty.summary.complete, 0, 'A new work cannot count absent production materials complete')
  assert(liveEmpty.next_step?.target, 'An empty work needs a concrete next step')
  assert.deepEqual(await api(`/projects/${work.id}`), untouched, 'Reading another progress page must preserve this work')
  checks.push('real empty-project endpoint and concrete next step')

  const step = (id, label, status, target, detail) => ({ id, label, status, target, detail })
  const rows = [
    step('direction', '故事方向', 'complete', { view: 'creation', kind: 'direction', revision_id: 'direction-fixture' }, '已确认方向 D1。'),
    step('book', '全书规划', 'generated', { view: 'creation', kind: 'book', revision_id: 'book-fixture', parent_id: 'direction-fixture' }, '全书规划已生成，等待作者确认。'),
    step('world', '世界设定', 'stale', { view: 'plan', material: 'world' }, '上游资料已改变，等待更新。'),
    step('skeleton', '骨架稿', 'complete', { view: 'canvas', chapter_id: first.id, node_id: 'skeleton' }, '已生成有效骨架稿 r1。'),
    step('scene', '场景稿', 'stale', { view: 'canvas', chapter_id: second.id, node_id: 'scene' }, '演进稿已改变，场景稿需要重做。'),
    step('commit', '正文签收', 'missing', { view: 'write', chapter_id: second.id }, '尚未签收当前正文。'),
    step('memory', '记忆确认', 'generated', { view: 'memory', chapter_id: first.id }, '已有提炼结果，等待作者确认。'),
    { ...step('initial-memory', '初始记忆', 'generated', { view: 'steward', kind: 'initial', material: 'initial_memory', revision_id: 'initial-job-fixture' }, '初始记忆已有候选，等待作者确认。'), optional: true },
  ]
  const normal = {
    project_id: work.id,
    groups: [
      { id: 'book-group', title: '全书准备', scope: 'book', steps: [...rows.slice(0, 3), rows[7]] },
      { id: 'first-group', title: '第 1 章 · 起程', scope: 'chapter', chapter_id: first.id, steps: [rows[3], rows[6]] },
      { id: 'second-group', title: '第 2 章 · 渡口', scope: 'chapter', chapter_id: second.id, steps: rows.slice(4, 6) },
    ],
    summary: { complete: 2, total: 8, generated: 3, stale: 2 },
    next_step: { step_id: 'book', label: '确认全书规划', reason: rows[1].detail, target: rows[1].target },
  }
  const otherState = {
    project_id: other.id,
    groups: [{ id: 'other-book', title: '另一部作品的准备', scope: 'book', steps: [
      step('other-direction', '另一部作品的故事方向', 'missing', { view: 'creation', kind: 'direction' }, '此作品尚未生成方向。'),
    ] }],
    summary: { complete: 0, total: 1, generated: 0, stale: 0 },
    next_step: { step_id: 'other-direction', label: '准备另一部作品的故事方向', reason: '尚无方向。', target: { view: 'creation', kind: 'direction' } },
  }
  const creation = {
    jobs: [], links: [],
    revisions: [
      { id: 'unrelated-fixture', job_id: 'unrelated-job', kind: 'diagnosis', scope_key: 'diagnosis', parent_id: null, target_key: '', revision: 2, content: { summary: '不应自动选中的诊断' }, status: 'proposed', reason: '', mode: 'manual', model: '', created_at: '2026-11-20T01:02:00Z', valid: true, invalid_reason: '', decision_data: {} },
      { id: 'book-fixture', job_id: 'book-job', kind: 'book', scope_key: 'book', parent_id: 'direction-fixture', target_key: '', revision: 1, content: { summary: '进度页指定的全书规划', arcs: [] }, status: 'proposed', reason: '', mode: 'manual', model: '', created_at: '2026-11-20T01:01:00Z', valid: true, invalid_reason: '', decision_data: {} },
      { id: 'direction-fixture', job_id: 'direction-job', kind: 'direction', scope_key: 'direction', parent_id: null, target_key: '', revision: 1, content: { options: [{ key: 'D1', title: '离乡与归来' }] }, status: 'approved', reason: '', mode: 'manual', model: '', created_at: '2026-11-20T01:00:00Z', valid: true, invalid_reason: '', decision_data: { option_key: 'D1' } },
    ],
  }
  const steward = {
    memories: [],
    jobs: [
      { id: 'newer-job-fixture', project_id: work.id, chapter_id: second.id, kind: 'chapter', status: 'completed', error: '', mode: 'manual', model: '', created_at: '2026-11-20T01:02:00Z', cancel_requested: false, result: { summary: '不应自动选中的章节记忆', entries: [] } },
      { id: 'initial-job-fixture', project_id: work.id, chapter_id: null, kind: 'initial', status: 'completed', error: '', mode: 'manual', model: '', created_at: '2026-11-20T01:00:00Z', cancel_requested: false, result: { summary: '进度页指定的初始记忆候选', entries: [] } },
    ],
  }

  browser = await chromium.launch({ executablePath, headless: true })
  page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  page.setDefaultTimeout(10000)
  const errors = [], requests = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname.startsWith('/api/')) requests.push({ method: request.method(), path: url.pathname })
  })
  let mode = 'normal', heldStarted, heldSettled
  await page.route('**/api/v2/projects/*/progress', async (route) => {
    const pid = new URL(route.request().url()).pathname.split('/')[4]
    if (pid === other.id) return route.fulfill({ json: otherState })
    if (mode === 'error') return route.fulfill({ status: 503, json: { error: { code: 'PROGRESS_UNAVAILABLE', message: '进度读取暂时失败。' } } })
    if (mode === 'hold') {
      mode = 'normal'
      const released = new Promise((resolve) => { releaseHeld = resolve })
      heldStarted?.()
      await released
      // 组件也可以主动中止旧请求；两种情况下旧作品都不能回填。
      try { await route.fulfill({ json: normal }) } finally { heldSettled?.() }
      return
    }
    return route.fulfill({ json: normal })
  })
  await page.route(`**/api/v2/projects/${work.id}/creation`, (route) => route.fulfill({ json: creation }))
  await page.route('**/api/v2/steward?*', (route) => new URL(route.request().url()).searchParams.get('project_id') === work.id
    ? route.fulfill({ json: steward }) : route.continue())
  let holdChapter = false, chapterStarted, chapterSettled
  await page.route(`**/api/projects/${work.id}/chapters/${second.id}`, async (route) => {
    if (!holdChapter) return route.continue()
    holdChapter = false
    const response = await route.fetch()
    const released = new Promise((resolve) => { releaseChapter = resolve })
    chapterStarted?.()
    await released
    try { await route.fulfill({ response }) } finally { chapterSettled?.() }
  })
  const mainNav = () => page.locator('nav[aria-label="工作台视图"]:visible')
  const nav = (label) => mainNav().getByRole('button', { name: label, exact: true }).click()
  const progress = () => page.getByRole('main', { name: '制作进度', exact: true })
  const row = (id) => progress().locator(`[data-progress-step="${id}"]`)
  const openGroup = async (id) => {
    const group = progress().locator(`[data-progress-group="${id}"]`)
    if (await group.getAttribute('open') === null) await group.locator('summary').first().click()
  }
  const waitNormal = async () => { await progress().waitFor(); await row('book').waitFor() }
  const openRow = async (id, group) => {
    await openGroup(group)
    await row(id).getByRole('button').click()
  }
  const assertStatus = async (id, status, label) => {
    assert.equal(await row(id).getAttribute('data-status'), status)
    assert((await row(id).textContent()).includes(label))
  }

  await page.goto(startup.url + '?view=progress')
  await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
  await waitNormal()
  assert.equal(await mainNav().getByRole('button', { name: '进度', exact: true }).getAttribute('aria-current'), 'page')
  await assertStatus('direction', 'complete', '已完成')
  await assertStatus('book', 'generated', '已生成')
  await assertStatus('world', 'stale', '待更新')
  assert.deepEqual(await progress().locator('[data-progress-group]').evaluateAll((items) => items.map((item) => item.getAttribute('data-progress-group'))), ['book-group', 'first-group', 'second-group'])
  assert.deepEqual(await progress().locator('[data-progress-step]').evaluateAll((items) => items.map((item) => item.getAttribute('data-progress-step'))), ['direction', 'book', 'world', 'initial-memory', 'skeleton', 'memory', 'scene', 'commit'])
  assert.equal(requests.filter((request) => request.method !== 'GET').length, 0, 'Opening progress must not write or generate')
  checks.push('primary navigation, ordered checklist, generated/complete/stale distinction, read-only loading')
  await openGroup('first-group')
  await openGroup('second-group')
  await page.screenshot({ path: path.join(evidenceRoot, 'progress-desktop.png'), fullPage: true, animations: 'disabled' })

  await progress().getByRole('region', { name: '下一步', exact: true }).getByRole('button', { name: '前往处理', exact: true }).click()
  await page.getByRole('main', { name: '创作主编', exact: true }).waitFor()
  await page.waitForFunction(() => document.querySelector('#creation-kind')?.value === 'book')
  await page.getByText('进度页指定的全书规划', { exact: true }).waitFor()
  assert.equal(await page.locator('#creation-parent').inputValue(), 'direction-fixture')
  assert.equal(requests.filter((request) => request.method !== 'GET').length, 0, 'Next step navigation must not approve or run the plan')
  checks.push('next step selects the requested planning kind, parent and existing revision')

  const unsavedInstruction = '尚未提交的作者要求'
  await page.locator('#creation-instruction').fill(unsavedInstruction)
  const dialogPending = page.waitForEvent('dialog')
  const guardedClick = nav('进度')
  const guard = await dialogPending
  assert(guard.message().includes('未提交'))
  await guard.dismiss()
  await guardedClick
  assert.equal(await page.locator('#creation-instruction').inputValue(), unsavedInstruction)
  await page.locator('#creation-instruction').fill('')
  await nav('进度')
  await waitNormal()
  await openRow('scene', 'second-group')
  await page.getByRole('main', { name: '六阶成文画布', exact: true }).waitFor()
  await page.waitForFunction(() => document.querySelector('#v2-node-picker')?.value === 'scene')
  assert((await page.locator('.v2-studio-head').textContent()).includes(second.title), 'Canvas must open the intended chapter')
  checks.push('existing unsaved chief guard and exact chapter/node canvas destination')

  await nav('进度')
  await waitNormal()
  await openRow('memory', 'first-group')
  await page.getByLabel('提炼章节', { exact: true }).waitFor()
  await page.waitForFunction((id) => document.querySelector('select[aria-label="提炼章节"]')?.value === id, first.id)
  assert.equal(await page.locator('#memory-holder').inputValue(), 'god')
  checks.push('memory destination selects the intended chapter and author perspective')

  await nav('进度')
  await waitNormal()
  await openRow('initial-memory', 'book-group')
  await page.getByRole('tab', { name: '设定与记忆', exact: true }).waitFor()
  assert.equal(await page.getByRole('tab', { name: '设定与记忆', exact: true }).getAttribute('aria-selected'), 'true')
  await page.waitForFunction(() => document.querySelector('#steward-kind')?.value === 'initial')
  await page.getByText('进度页指定的初始记忆候选', { exact: true }).waitFor()
  assert.equal(await page.getByText('不应自动选中的章节记忆', { exact: true }).count(), 0)
  checks.push('legacy initial-memory destination selects its tab, task and exact existing candidate')

  await nav('进度')
  await waitNormal()
  mode = 'error'
  await progress().getByRole('button', { name: '刷新制作进度', exact: true }).click()
  await progress().getByText('读取进度失败', { exact: true }).waitFor()
  assert.equal(await progress().locator('[data-progress-step]').count(), 0, 'A failed read must clear stale rows')
  assert.equal(await progress().getByRole('button', { name: '前往处理', exact: true }).count(), 0)
  mode = 'normal'
  await progress().getByRole('button', { name: '重试', exact: true }).click()
  await waitNormal()
  checks.push('failed reads clear obsolete rows and next action; retry restores current state')

  mode = 'hold'
  const started = new Promise((resolve) => { heldStarted = resolve })
  const settled = new Promise((resolve) => { heldSettled = resolve })
  await progress().getByRole('button', { name: '刷新制作进度', exact: true }).click()
  await started
  await page.getByLabel('切换作品', { exact: true }).selectOption(other.id)
  await row('other-direction').waitFor()
  releaseHeld()
  await settled
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  assert.equal(await row('book').count(), 0, 'A late response from the previous work cannot replace the new work')
  assert.equal(await row('other-direction').count(), 1)
  checks.push('late old-project responses are ignored after switching works')

  await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
  await waitNormal()
  holdChapter = true
  const supersededStarted = new Promise((resolve) => { chapterStarted = resolve })
  const supersededSettled = new Promise((resolve) => { chapterSettled = resolve })
  await openRow('scene', 'second-group')
  await supersededStarted
  await nav('主编')
  await page.getByRole('main', { name: '创作主编', exact: true }).waitFor()
  releaseChapter()
  await supersededSettled
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  await page.getByRole('main', { name: '创作主编', exact: true }).waitFor()
  await nav('六阶画布')
  await page.getByRole('main', { name: '六阶成文画布', exact: true }).waitFor()
  assert((await page.locator('.v2-studio-head').textContent()).includes(first.title), 'A superseded chapter request must not change the active chapter')
  checks.push('newer same-project header navigation supersedes a pending chapter destination')
  await nav('进度')
  await waitNormal()
  holdChapter = true
  const olderTargetStarted = new Promise((resolve) => { chapterStarted = resolve })
  const olderTargetSettled = new Promise((resolve) => { chapterSettled = resolve })
  await openRow('scene', 'second-group')
  await olderTargetStarted
  await openRow('skeleton', 'first-group')
  await page.waitForFunction(() => document.querySelector('#v2-node-picker')?.value === 'skeleton')
  releaseChapter()
  await olderTargetSettled
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  assert.equal(await page.locator('#v2-node-picker').inputValue(), 'skeleton')
  assert((await page.locator('.v2-studio-head').textContent()).includes(first.title))
  checks.push('the latest of two progress destinations wins without changing its chapter or node')
  await nav('进度')
  await waitNormal()
  holdChapter = true
  const chapterRequestStarted = new Promise((resolve) => { chapterStarted = resolve })
  const chapterRequestSettled = new Promise((resolve) => { chapterSettled = resolve })
  await openRow('scene', 'second-group')
  await chapterRequestStarted
  await page.getByLabel('切换作品', { exact: true }).selectOption(other.id)
  await row('other-direction').waitFor()
  releaseChapter()
  await chapterRequestSettled
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  await progress().waitFor()
  assert.equal(await page.getByLabel('切换作品', { exact: true }).inputValue(), other.id)
  assert.equal(await row('other-direction').count(), 1)
  await nav('六阶画布')
  await page.getByRole('heading', { name: '从一章开始六阶成文', exact: true }).waitFor()
  assert.equal(await page.getByRole('main', { name: '六阶成文画布', exact: true }).count(), 0, 'The old chapter must not enter the new work after its request returns')
  checks.push('deferred chapter destination cannot restore old chapter or navigate after a work switch')
  await nav('进度')
  await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
  await waitNormal()
  await openRow('skeleton', 'first-group')
  await page.waitForFunction(() => document.querySelector('#v2-node-picker')?.value === 'skeleton')
  await nav('正文')
  const editor = page.getByRole('textbox', { name: '章节正文', exact: true })
  await editor.fill('尚未保存的第一章正文。')
  await nav('进度')
  await waitNormal()
  await openRow('scene', 'second-group')
  const chapterGuard = page.getByRole('dialog', { name: '有未保存的修改', exact: true })
  await chapterGuard.getByRole('button', { name: '取消', exact: true }).click()
  await progress().waitFor()
  await nav('正文')
  assert.equal(await editor.inputValue(), '尚未保存的第一章正文。')
  await nav('进度')
  await waitNormal()
  checks.push('cross-chapter progress navigation respects cancellation and preserves the draft')
  await openRow('skeleton', 'first-group')
  await chapterGuard.getByRole('button', { name: '放弃修改并继续', exact: true }).click()
  await page.waitForFunction(() => document.querySelector('#v2-node-picker')?.value === 'skeleton')
  await nav('正文')
  assert.equal(await editor.inputValue(), '', 'Discarding during same-chapter navigation must restore the saved text')
  assert(await page.getByRole('button', { name: '保存草稿', exact: true }).isDisabled(), 'The restored draft must be clean')
  await nav('进度')
  await waitNormal()
  checks.push('same-chapter discard restores the saved draft instead of retaining discarded text as clean')

  for (const width of [390, 768, 1100]) {
    await page.setViewportSize({ width, height: 844 })
    await openGroup('book-group')
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `Progress page overflows at ${width}px`)
    const nextBox = await progress().getByRole('button', { name: '前往处理', exact: true }).boundingBox()
    assert(nextBox && nextBox.x >= 0 && nextBox.x + nextBox.width <= width + 1, 'Next step button must fit the viewport')
    if (width === 1100) {
      const navigation = await mainNav().boundingBox()
      const tools = await page.locator('.header-actions').boundingBox()
      assert(navigation && tools && navigation.x + navigation.width <= tools.x + 1, 'Desktop navigation and tools must not overlap')
      await page.screenshot({ path: path.join(evidenceRoot, 'progress-1100.png'), fullPage: true, animations: 'disabled' })
    }
  }
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: path.join(evidenceRoot, 'progress-mobile.png'), fullPage: true, animations: 'disabled' })
  assert.deepEqual(errors, [])
  assert.equal(requests.filter((request) => request.method !== 'GET').length, 0, 'Progress navigation and checks must not approve, mutate or generate data')
  assert.deepEqual(await api(`/projects/${work.id}`), untouched, 'All browser navigation must preserve project and saved chapter content')
  checks.push('desktop/mobile layout, no browser exceptions, no mutation requests, unchanged saved content')
  writeFileSync(path.join(evidenceRoot, 'verification.json'), JSON.stringify({ verified: new Date().toISOString(), isolated: true, checks }, null, 2))
  console.log(`PASS production progress: ${checks.length} checks; evidence ${evidenceRoot}`)
} catch (error) {
  if (page) await page.screenshot({ path: path.join(evidenceRoot, 'failure.png'), fullPage: true }).catch(() => {})
  writeFileSync(path.join(evidenceRoot, 'failure.json'), JSON.stringify({ error: String(error?.stack || error), completed: checks, diagnostics }, null, 2))
  throw error
} finally {
  releaseHeld?.()
  releaseChapter?.()
  await browser?.close()
  child.kill()
  for (let i = 0; i < 50 && child.exitCode === null; i++) await delay(100)
  assert(child.exitCode !== null || child.signalCode !== null, 'The isolated backend must exit')
  const resolved = path.resolve(temp)
  assert(path.dirname(resolved) === evidenceRoot && path.basename(resolved).startsWith('data-'), 'Cleanup must stay in the exact isolated data directory')
  rmSync(resolved, { recursive: true, force: true })
}
