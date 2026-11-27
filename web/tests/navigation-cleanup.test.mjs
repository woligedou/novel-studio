// Isolated backend only. Legacy archive fixtures use local demo generation, never an upstream model.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
assert(executablePath, 'A local Chromium browser is required')
const temp = mkdtempSync(path.join(root, '.nstest-navigation-'))
const evidence = path.join(root, 'web/artifacts/navigation')
mkdirSync(evidence, { recursive: true })
const diagnostics = []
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
  const api = async (suffix, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + suffix, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json()
    assert(response.ok, `${suffix}: ${JSON.stringify(data)}`)
    return data
  }
  const work = await api('/projects', 'POST', { title: '导航整理隔离验收', world: '雨夜借宿需要主人同意。', characters: [{ id: 'traveler', name: '旅人', description: '修屋换取借宿。' }] })
  const chapter = await api(`/projects/${work.id}/chapters`, 'POST', { title: '雨夜借宿', plan: '旅人修屋，主人允许借宿一夜。' })
  const secondChapter = await api(`/projects/${work.id}/chapters`, 'POST', { title: '天明离开', plan: '次日旅人守约离开。' })
  const other = await api('/projects', 'POST', { title: '导航隔离的另一部作品' })
  await api('/settings/ai', 'PUT', { mode: 'demo', model: '', base_url: '', api_key: '' })
  const legacy = await api(`/projects/${work.id}/chapters/${chapter.id}/generate`, 'POST', { expected_revision: chapter.revision, task: 'draft', instruction: '本地旧稿归档夹具。' })
  assert.equal(legacy.mode, 'demo')
  const legacyBefore = await api(`/projects/${work.id}/chapters/${chapter.id}/candidates`)

  browser = await chromium.launch({ executablePath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const errors = []
  const requests = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname.startsWith('/api/')) requests.push({ method: request.method(), path: url.pathname })
  })
  const mainNav = () => page.locator('nav[aria-label="工作台视图"]:visible')
  const nav = async (label) => mainNav().getByRole('button', { name: label, exact: true }).click()
  const assertNavigation = async () => {
    assert.deepEqual((await mainNav().getByRole('button').allTextContents()).map((text) => text.trim()), ['书架', 'Bot', '进度', '主编', '六阶画布', '正文'])
    for (const label of ['规划', '记忆', '模型', '日志', '写作']) assert.equal(await mainNav().getByRole('button', { name: label, exact: true }).count(), 0)
    assert.equal(await page.getByRole('button', { name: '模型设置', exact: true }).count(), 1)
    assert.equal(await page.getByRole('button', { name: '运行日志', exact: true }).count(), 1)
  }
  const rejectNavigation = async (run, expected) => {
    const pending = page.waitForEvent('dialog')
    const action = run()
    const dialog = await pending
    assert(dialog.message().includes(expected), dialog.message())
    await dialog.dismiss()
    await action
  }
  const clearToasts = async () => {
    while (await page.getByRole('button', { name: '关闭提示', exact: true }).count()) await page.getByRole('button', { name: '关闭提示', exact: true }).first().click()
  }
  const assertNoLegacyControls = async () => {
    assert.equal(await page.getByRole('button', { name: /旧版四层历史|正文分层|运行 G[1-4]|生成草稿候选|AI 设置/ }).count(), 0)
    assert.equal(await page.getByRole('dialog', { name: /AI 设置|正文分层/ }).count(), 0)
  }
  await page.goto(startup.url)
  await page.getByRole('main', { name: 'Bot', exact: true }).waitFor()
  await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
  await assertNavigation()
  await assertNoLegacyControls()
  await page.screenshot({ path: path.join(evidence, 'navigation-desktop.png'), animations: 'disabled' })

  const instruction = '尚未提交的作者要求必须保留。'
  await page.getByLabel('给 Bot 的要求', { exact: true }).fill(instruction)
  await rejectNavigation(() => nav('主编'), '尚未提交')
  assert.equal(await page.getByLabel('给 Bot 的要求', { exact: true }).inputValue(), instruction)
  await page.getByLabel('给 Bot 的要求', { exact: true }).fill('')
  await page.getByRole('button', { name: '记忆资料', exact: true }).click()
  await page.locator('#memory-holder').waitFor()
  await page.getByRole('button', { name: '返回 Bot', exact: true }).click()
  await page.getByRole('tab', { name: 'Bot 统筹', exact: true }).waitFor()
  assert.equal(await mainNav().getByRole('button', { name: 'Bot', exact: true }).getAttribute('aria-current'), 'page')

  await nav('主编')
  await page.locator('#creation-instruction').fill(instruction)
  await rejectNavigation(() => page.getByRole('button', { name: '作品资料', exact: true }).click(), '未提交')
  assert.equal(await page.locator('#creation-instruction').inputValue(), instruction)
  await page.locator('#creation-instruction').fill('')
  await page.getByRole('button', { name: '作品资料', exact: true }).click()
  await page.getByRole('heading', { name: '作品资料', exact: true }).waitFor()
  assert.equal(await mainNav().getByRole('button', { name: '主编', exact: true }).getAttribute('aria-current'), 'page')
  assert.equal(await page.getByRole('button', { name: 'AI 生成设定', exact: true }).count(), 0)
  const world = '雨夜借宿需要主人同意，钥匙由主人保管。'
  await page.locator('#plan-world').fill(world)
  await nav('Bot')
  await nav('主编')
  await page.getByRole('button', { name: '作品资料', exact: true }).click()
  assert.equal(await page.locator('#plan-world').inputValue(), world, 'Moving between workspaces keeps author settings drafts')
  await page.getByLabel('切换作品', { exact: true }).selectOption(other.id)
  const unsaved = page.getByRole('dialog', { name: '有未保存的修改', exact: true })
  await unsaved.getByRole('button', { name: '取消', exact: true }).click()
  assert.equal(await page.getByLabel('切换作品', { exact: true }).inputValue(), work.id)
  assert.equal(await page.locator('#plan-world').inputValue(), world)
  const savedSettings = page.waitForResponse((response) => new URL(response.url()).pathname === `/api/projects/${work.id}` && response.request().method() === 'PUT')
  await page.getByRole('button', { name: '保存资料', exact: true }).first().click()
  assert((await savedSettings).ok())
  await page.waitForFunction(() => [...document.querySelectorAll('button')].find((button) => button.textContent === '保存资料')?.disabled)
  assert.equal((await api(`/projects/${work.id}`)).project.world, world)

  await nav('六阶画布')
  await page.locator('#v2-output').fill(instruction)
  await rejectNavigation(() => page.getByRole('button', { name: '运行日志', exact: true }).click(), '未保存')
  assert.equal(await page.locator('#v2-output').inputValue(), instruction)
  await page.locator('#v2-output').fill('')
  await nav('正文')
  const editor = page.getByRole('textbox', { name: '章节正文', exact: true })
  const text = '旅人修好了屋檐。主人允许他借宿一夜，钥匙仍由主人保管。'
  await editor.fill(text)
  await nav('六阶画布')
  assert(await page.getByRole('button', { name: '全自动启动', exact: true }).isDisabled(), 'Unsaved prose must still block six-stage execution')
  await nav('正文')
  assert.equal(await editor.inputValue(), text)
  await page.getByLabel('切换作品', { exact: true }).selectOption(other.id)
  await unsaved.getByRole('button', { name: '取消', exact: true }).click()
  assert.equal(await editor.inputValue(), text)
  const savedChapter = page.waitForResponse((response) => new URL(response.url()).pathname === `/api/projects/${work.id}/chapters/${chapter.id}` && response.request().method() === 'PUT')
  await page.getByRole('button', { name: '保存草稿', exact: true }).click()
  assert((await savedChapter).ok())
  await page.waitForFunction(() => [...document.querySelectorAll('button')].find((button) => button.textContent === '保存草稿')?.disabled)
  assert.equal((await api(`/projects/${work.id}/chapters/${chapter.id}`)).chapter.content, text)
  const checked = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith(`/chapters/${chapter.id}/check`) && response.request().method() === 'POST')
  await page.getByRole('toolbar', { name: '章节操作', exact: true }).getByRole('button', { name: '运行检查', exact: true }).click()
  assert((await checked).ok())
  await page.getByText(/^检查完成：信息不足（基于 r\d+）$/).waitFor()
  await page.getByRole('toolbar', { name: '章节操作', exact: true }).getByRole('button', { name: '签收…', exact: true }).click()
  const commit = page.getByRole('dialog', { name: '签收本章', exact: true })
  await commit.waitFor()
  const confirm = commit.getByRole('button', { name: '确认签收', exact: true })
  assert(await confirm.isDisabled(), 'Rule checks with partial extraction require author acknowledgement')
  await commit.getByRole('checkbox').check()
  await commit.locator('#commit-reason').fill('隔离验收：作者已阅读信息不足提示并明确确认。')
  const committed = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith(`/chapters/${chapter.id}/commit`) && response.request().method() === 'POST')
  await confirm.click()
  assert((await committed).ok())
  await commit.waitFor({ state: 'hidden' })
  assert.equal((await api(`/projects/${work.id}/chapters/${chapter.id}`)).chapter.status, 'committed')
  await assertNoLegacyControls()
  await clearToasts()
  await page.screenshot({ path: path.join(evidence, 'editor-desktop.png'), animations: 'disabled' })

  await page.getByRole('button', { name: '模型设置', exact: true }).click()
  await page.getByRole('main', { name: '模型中心', exact: true }).waitFor()
  await page.getByRole('button', { name: '运行日志', exact: true }).click()
  await page.getByRole('main', { name: '运行日志', exact: true }).waitFor()
  await page.getByRole('button', { name: '查看旧稿归档', exact: true }).click()
  const archive = page.getByRole('dialog', { name: '旧稿归档', exact: true })
  await archive.waitFor()
  await archive.getByText(legacy.content, { exact: true }).waitFor()
  assert.equal(await archive.getByRole('button', { name: /生成|采用|运行 G/ }).count(), 0)
  for (const textbox of await archive.getByRole('textbox').all()) assert(await textbox.isDisabled() || await textbox.getAttribute('readonly') !== null)
  const downloadEvent = page.waitForEvent('download')
  await archive.getByRole('button', { name: '导出旧稿', exact: true }).click()
  const download = await downloadEvent
  const exported = path.join(temp, 'legacy-archive.md')
  await download.saveAs(exported)
  assert(readFileSync(exported, 'utf8').includes(legacy.content), 'Archive export preserves the complete legacy candidate')
  await archive.getByRole('button', { name: '关闭归档', exact: true }).click()
  const legacyAfter = await api(`/projects/${work.id}/chapters/${chapter.id}/candidates`)
  assert.deepEqual(legacyAfter.candidates.map(({ id, content, trace }) => ({ id, content, trace })), legacyBefore.candidates.map(({ id, content, trace }) => ({ id, content, trace })), 'Navigation and archive reading never rewrite candidate history')
  await nav('正文')
  await page.getByRole('button', { name: new RegExp(`^第2章 ${secondChapter.title}`) }).click()
  await page.waitForFunction((title) => document.querySelector('.chapter-title-input')?.value === title, secondChapter.title)
  const emptyArchive = page.waitForResponse((response) => new URL(response.url()).pathname === `/api/projects/${work.id}/chapters/${secondChapter.id}/candidates`)
  await page.getByRole('button', { name: '运行日志', exact: true }).click()
  await page.getByRole('main', { name: '运行日志', exact: true }).waitFor()
  assert.equal((await (await emptyArchive).json()).candidates.length, 0)
  assert.equal(await page.getByRole('button', { name: '查看旧稿归档', exact: true }).count(), 0, 'A chapter without legacy candidates has no archive entry')

  // Old URLs remain useful without returning their retired top-level tabs.
  const compatibleViews = {
    write: () => page.getByRole('textbox', { name: '章节正文', exact: true }),
    plan: () => page.getByRole('heading', { name: '作品资料', exact: true }),
    memory: () => page.locator('#memory-holder'),
    models: () => page.getByRole('main', { name: '模型中心', exact: true }),
    logs: () => page.getByRole('main', { name: '运行日志', exact: true }),
    steward: () => page.getByRole('main', { name: 'Bot', exact: true }),
    creation: () => page.getByRole('main', { name: '创作主编', exact: true }),
    canvas: () => page.getByRole('main', { name: '六阶成文画布', exact: true }),
    bookshelf: () => page.getByRole('main', { name: '小说书架', exact: true }),
  }
  for (const [view, target] of Object.entries(compatibleViews)) {
    await page.goto(startup.url + '?view=' + view)
    await page.getByLabel('切换作品', { exact: true }).selectOption(work.id)
    await target().waitFor()
    await assertNavigation()
    await assertNoLegacyControls()
  }
  await page.setViewportSize({ width: 390, height: 844 })
  await nav('Bot')
  await assertNavigation()
  await clearToasts()
  for (const width of [320, 390, 768]) {
    await page.setViewportSize({ width, height: 844 })
    for (const label of ['模型设置', '运行日志', '导出']) {
      const box = await page.getByRole('button', { name: label, exact: true }).boundingBox()
      assert(box && box.x >= 0 && box.x + box.width <= width + 1, `${label} must be fully visible at ${width}px`)
    }
    assert(await page.locator('.header-mobile-row').evaluate((element) => element.scrollWidth <= element.clientWidth + 1), 'Mobile header tools must not require horizontal scrolling')
  }
  await page.setViewportSize({ width: 390, height: 844 })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Mobile navigation must not create page overflow')
  await page.screenshot({ path: path.join(evidence, 'navigation-mobile.png'), animations: 'disabled' })
  await nav('主编')
  await page.getByRole('button', { name: '作品资料', exact: true }).click()
  await page.getByRole('heading', { name: '作品资料', exact: true }).waitFor()
  await page.screenshot({ path: path.join(evidence, 'author-settings-mobile.png'), animations: 'disabled' })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Mobile author settings must not overflow')
  await nav('正文')
  await page.getByRole('button', { name: '展开右侧面板', exact: true }).click()
  const helper = page.getByRole('dialog', { name: '章节辅助面板', exact: true })
  assert.deepEqual((await helper.getByRole('tab').allTextContents()).map((value) => value.trim()), ['章计划', '检查与签收'])
  await page.screenshot({ path: path.join(evidence, 'editor-helper-mobile.png'), animations: 'disabled' })
  await helper.getByRole('button', { name: '关闭', exact: true }).click()
  assert.equal(requests.filter((request) => /\/generate$|\/settings\/ai(?:\/|$)|\/candidates\/[^/]+\/(?:adopt|discard)$/.test(request.path)).length, 0, 'UI navigation, authoring and archive reads must not invoke retired generation or settings APIs')
  assert.deepEqual(errors, [])
  writeFileSync(path.join(evidence, 'verification.json'), JSON.stringify({ verified: new Date().toISOString(), isolated: true, checks: ['five primary tabs', 'default Bot workspace', 'secondary author and memory data', 'model and log tools', 'Bot/chief/canvas unsaved navigation guards', 'draft persistence', 'save check and author commit', 'read-only legacy archive and exact export', 'archive absent without records', 'old query compatibility', 'no legacy generation or settings requests', 'desktop/mobile navigation and helper panel', 'no browser exceptions'] }, null, 2))
  console.log('PASS navigation cleanup: primary tabs, secondary tools, guards, authoring, read-only archive, old URLs, desktop/mobile')
} finally {
  await browser?.close()
  child.kill()
  for (let i = 0; i < 30 && child.exitCode === null; i++) await delay(100)
  const resolvedTemp = path.resolve(temp)
  assert(resolvedTemp.startsWith(root + path.sep) && path.basename(resolvedTemp).startsWith('.nstest-navigation-'), 'Cleanup must stay within the isolated test directory')
  rmSync(resolvedTemp, { recursive: true, force: true })
}
