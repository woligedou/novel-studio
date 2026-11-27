// 真实隔离后端；浏览器拦截仅模拟延迟/失败，不访问正式作品。
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const temp = mkdtempSync(path.join(root, '.nstest-memory-ui-'))
const evidence = process.env.MEMORY_EVIDENCE || path.join(root, 'web/artifacts/memory-lifecycle')
mkdirSync(evidence, { recursive: true })
const child = spawn(process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe',
  ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'],
  { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
let browser
const diagnostics = []
child.stderr.on('data', (data) => diagnostics.push(data.toString()))
try {
  const startup = await new Promise((resolve, reject) => {
    let text = ''
    const timer = setTimeout(() => reject(new Error('Backend startup timeout')), 20000)
    child.on('error', reject)
    child.on('exit', (code) => reject(new Error(`Backend exited ${code}: ${diagnostics.join('')}`)))
    child.stdout.on('data', (data) => {
      text += data
      const line = text.split(/\r?\n/).find((item) => item.startsWith('{') && item.endsWith('}'))
      if (line) { clearTimeout(timer); resolve(JSON.parse(line)) }
    })
  })
  const api = async (suffix, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + suffix, { method, headers: { 'Content-Type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json()
    assert(response.ok, JSON.stringify(data))
    return data
  }
  const first = await api('/projects', 'POST', { title: '记忆甲作品', world: '甲城入夜关门。',
    characters: [{ id: 'configured-only', name: '林生', description: '谨慎的旅人。' }] })
  const second = await api('/projects', 'POST', { title: '记忆乙作品', world: '乙城常年下雨。' })
  const chapter = await api(`/projects/${first.id}/chapters`, 'POST', {})
  const signed = await api(`/projects/${first.id}/chapters/${chapter.id}`, 'PUT', { expected_revision: 0, content: '林生站在雨中。' })
  const check = await api(`/projects/${first.id}/chapters/${chapter.id}/check`, 'POST', { expected_revision: signed.revision })
  await api(`/projects/${first.id}/chapters/${chapter.id}/commit`, 'POST', {
    expected_revision: signed.revision, check_id: check.id, idempotency_key: check.id,
    acknowledge_insufficient: true, acknowledgement_reason: '隔离浏览器回归允许无角色规则标注。' })
  const endpoint = (work) => `/v2/projects/${work.id}/agent-memory`
  await api(endpoint(first) + '/rules', 'POST', { title: '甲规则', content: '甲角色不能穿墙。' })
  await api(endpoint(second) + '/rules', 'POST', { title: '乙规则', content: '乙角色不能飞行。' })
  browser = await chromium.launch({ executablePath: ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync), headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  page.setDefaultTimeout(12000)
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(startup.url)
  await page.getByLabel('切换作品', { exact: true }).selectOption(first.id)
  await page.locator('nav[aria-label="工作台视图"]:visible').getByRole('button', { name: 'Bot', exact: true }).click()
  await page.getByRole('button', { name: '记忆资料', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Agent 记忆库', exact: true })
  await panel.getByText('甲角色不能穿墙。', { exact: true }).waitFor()

  // 配置人物存在但签收正文没有结构化角色记录，应显示空态，不能报404或泄露全知。
  await page.getByLabel('视角', { exact: true }).selectOption('configured-only')
  const noLegacy = page.getByText('该角色尚无旧规则库记录', { exact: true })
  await noLegacy.waitFor()
  assert.equal(await page.getByText('记忆读取失败', { exact: true }).count(), 0)
  await noLegacy.scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'configured-character-empty.png'), fullPage: true, animations: 'disabled' })
  await page.getByLabel('章节时点', { exact: true }).selectOption('1')
  await noLegacy.waitFor()
  await page.getByLabel('视角', { exact: true }).selectOption('god')

  // 刷新须同时更新独立 Agent 规则，而不仅仅请求旧规则库。
  await api(endpoint(first) + '/rules', 'POST', { title: '新增甲规则', content: '甲城没有电力。' })
  await page.getByRole('button', { name: '刷新记忆', exact: true }).click()
  await panel.getByText('甲城没有电力。', { exact: true }).waitFor()

  // 保存已在服务端完成但响应延迟：切换作品后不得显示甲规则或清空乙输入。
  let releaseSave
  const saveGate = new Promise((resolve) => { releaseSave = resolve })
  let saveSeen
  const saveStarted = new Promise((resolve) => { saveSeen = resolve })
  const saveUrl = '**/api' + endpoint(first) + '/rules'
  await page.route(saveUrl, async (route) => {
    const response = await route.fetch()
    saveSeen()
    await saveGate
    await route.fulfill({ response })
  })
  await panel.getByLabel('规则名称', { exact: true }).fill('延迟保存的甲规则')
  await panel.getByLabel('小说规则正文', { exact: true }).fill('这条只属于甲作品。')
  await panel.getByRole('button', { name: '添加规则', exact: true }).click()
  await saveStarted
  await page.getByLabel('切换作品', { exact: true }).selectOption(second.id)
  await panel.getByText('乙角色不能飞行。', { exact: true }).waitFor()
  await panel.getByLabel('规则名称', { exact: true }).fill('乙作品尚未保存的输入')
  releaseSave()
  await delay(200)
  assert.equal(await panel.getByText('这条只属于甲作品。', { exact: true }).count(), 0)
  assert.equal(await panel.getByLabel('规则名称', { exact: true }).inputValue(), '乙作品尚未保存的输入')
  await page.unroute(saveUrl)

  // 读取失败时不能沿用上一份成功的列表，刷新后可恢复。
  const readUrl = '**/api' + endpoint(second)
  await page.route(readUrl, (route) => route.fulfill({ status: 503, contentType: 'application/json',
    body: JSON.stringify({ error: { code: 'CONTROLLED_FAILURE', message: '受控记忆读取失败' } }) }))
  await page.getByRole('button', { name: '刷新记忆', exact: true }).click()
  await panel.getByText('Agent 记忆读取或保存失败', { exact: true }).waitFor()
  assert.equal(await panel.getByText('乙角色不能飞行。', { exact: true }).count(), 0)
  await page.unroute(readUrl)
  await page.getByRole('button', { name: '刷新记忆', exact: true }).click()
  await panel.getByText('乙角色不能飞行。', { exact: true }).waitFor()
  // 旧规则库的请求也必须隔离作品，不能只保护上面的 Agent 面板。
  let releaseLegacy, legacySeen
  const legacyGate = new Promise((resolve) => { releaseLegacy = resolve })
  const legacyStarted = new Promise((resolve) => { legacySeen = resolve })
  const legacyUrl = `**/api/projects/${second.id}/memory?*`
  await page.route(legacyUrl, async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    legacySeen()
    await legacyGate
    await route.fulfill({ response, json: { ...data, world_revision: 999999 } })
  })
  await page.getByRole('button', { name: '刷新记忆', exact: true }).click()
  await legacyStarted
  await page.getByLabel('切换作品', { exact: true }).selectOption(first.id)
  await panel.getByText('这条只属于甲作品。', { exact: true }).waitFor()
  releaseLegacy()
  await delay(200)
  assert.equal(await page.getByText('世界 r999999', { exact: true }).count(), 0)
  await page.unroute(legacyUrl)
  await page.reload()
  await page.getByLabel('切换作品', { exact: true }).selectOption(first.id)
  await page.getByRole('button', { name: '记忆资料', exact: true }).click()
  await panel.getByText('这条只属于甲作品。', { exact: true }).waitFor()
  await panel.getByText('这条只属于甲作品。', { exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'memory-refreshed.png'), fullPage: true, animations: 'disabled' })
  assert.deepEqual(errors, [])
  console.log('PASS memory refresh, delayed save/read project isolation, read failure clearing, recovery and reload; isolated real backend')
} finally {
  if (browser) await browser.close()
  child.kill()
  await delay(300)
  rmSync(temp, { recursive: true, force: true })
}
