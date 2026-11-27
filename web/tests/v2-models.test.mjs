// Real browser and temporary backend, three controlled protocol servers in one.
// No production credentials, works or paid upstream calls.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const temp = mkdtempSync(path.join(root, '.nstest-v2-models-'))
const evidence = path.join(root, 'web/artifacts/v02-models')
mkdirSync(evidence, { recursive: true })
const requests = []
let failList = false, emptyList = false
const upstream = createServer(async (req, res) => {
  let raw = ''; for await (const chunk of req) raw += chunk
  requests.push({ path: req.url, headers: req.headers, body: raw ? JSON.parse(raw) : null })
  const protocol = req.url.startsWith('/anthropic/') ? 'anthropic' : req.url.startsWith('/gemini/') ? 'gemini' : 'openai-chat'
  let payload
  if (req.method === 'GET') {
    if (failList) { res.writeHead(401, { 'Content-Type': 'application/json' }); res.end('{}'); return }
    payload = protocol === 'gemini' ? { models: emptyList ? [] : [{ name: 'models/gemini-upstream-a', supportedGenerationMethods: ['generateContent'] }, { name: 'models/embedding-only', supportedGenerationMethods: ['embedContent'] }] }
      : { data: emptyList ? [] : [{ id: `${protocol}-upstream-a` }, { id: `${protocol}-upstream-b` }] }
  } else {
    payload = protocol === 'anthropic' ? { content: [{ type: 'text', text: 'OK anthropic' }], usage: { input_tokens: 1, output_tokens: 2 } }
      : protocol === 'gemini' ? { candidates: [{ content: { parts: [{ text: 'OK gemini' }] } }], usageMetadata: { totalTokenCount: 3 } }
      : { choices: [{ message: { content: 'OK openai-chat' } }], usage: { total_tokens: 3 } }
  }
  res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(payload))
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
  browser = await chromium.launch({ executablePath: ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync), headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const errors = []; page.on('pageerror', (error) => errors.push(error.message))
  const saveRoutes = async () => {
    const response = page.waitForResponse((r) => r.url().endsWith('/api/v2/routes') && r.request().method() === 'PUT')
    await page.getByRole('button', { name: '保存模型分配', exact: true }).click()
    assert.equal((await response).status(), 200)
    await page.waitForFunction(() => ![...document.querySelectorAll('button')].find((b) => b.textContent === '保存模型分配')?.disabled)
  }
  const open = async () => {
    await page.goto(startup.url)
    await page.getByRole('button', { name: '模型设置', exact: true }).click()
    await page.getByRole('button', { name: '添加接入', exact: true }).waitFor({ state: 'visible' })
    await page.waitForFunction(() => !document.querySelector('fieldset.v2-fields').disabled)
  }
  await open()
  assert.equal(requests.length, 0, 'Opening must not automatically call upstream')
  const providers = {}
  for (const protocol of ['openai-chat', 'anthropic', 'gemini']) {
    if (protocol !== 'openai-chat') await page.getByRole('button', { name: '添加接入', exact: true }).click()
    await page.getByLabel('名称', { exact: true }).fill(protocol)
    await page.getByLabel('协议', { exact: true }).selectOption(protocol)
    const prefix = protocol === 'openai-chat' ? 'openai' : protocol
    await page.getByLabel('Base URL', { exact: true }).fill(`http://127.0.0.1:${upstream.address().port}/${prefix}/${protocol === 'gemini' ? 'v1beta' : 'v1'}`)
    await page.getByLabel('API Key', { exact: true }).fill(`private-key-${protocol}`)
    assert.equal(await page.getByLabel('API Key', { exact: true }).getAttribute('type'), 'password')
    assert(await page.getByRole('button', { name: '获取上游模型', exact: true }).isDisabled(), 'Unsaved credentials may not query saved endpoint')
    await page.getByRole('button', { name: '保存接入', exact: true }).click()
    await page.getByRole('button', { name: '获取上游模型', exact: true }).click()
    await page.getByText(`获取到 ${protocol === 'gemini' ? 1 : 2} 个模型。`, { exact: false }).waitFor()
    assert.equal(await page.getByLabel('测试模型 ID', { exact: true }).evaluate((el) => el.tagName), 'SELECT')
    await page.getByLabel('测试模型 ID', { exact: true }).selectOption(`${protocol}-upstream-a`)
    await page.getByRole('button', { name: '真实调用测试', exact: true }).click()
    await page.getByText(`OK ${protocol}`, { exact: false }).waitFor()
    const listing = await (await fetch(startup.url + '/api/v2/providers')).json()
    assert(!JSON.stringify(listing).includes('private-key'))
    providers[protocol] = listing.providers.find((p) => p.name === protocol).id
    assert.equal(await page.getByLabel('API Key', { exact: true }).inputValue(), '', 'Saved keys are never repopulated in DOM')
    assert(!(await page.locator('body').innerText()).includes(`private-key-${protocol}`))
    await page.getByLabel('骨架稿接入', { exact: true }).selectOption(providers[protocol])
    const choices = await page.locator('#route-model-skeleton option').evaluateAll((opts) => opts.map((o) => o.value).filter(Boolean))
    assert(choices.every((id) => id.startsWith(protocol)), 'Each provider has an isolated upstream list')
    await page.locator('#route-model-skeleton').selectOption(`${protocol}-upstream-a`)
  }
  await saveRoutes()
  const callCount = requests.length
  await open()
  assert.equal(requests.length, callCount, 'Reload uses persisted catalogs without network')
  assert.equal(await page.locator('#route-model-skeleton').inputValue(), 'gemini-upstream-a')
  await page.getByRole('button', { name: 'gemini', exact: false }).filter({ has: page.locator('strong') }).click()
  assert.equal(await page.getByLabel('测试模型 ID', { exact: true }).inputValue(), 'gemini-upstream-a')
  failList = true
  await page.getByRole('button', { name: '获取上游模型', exact: true }).click()
  await page.getByText('上游鉴权失败', { exact: false }).waitFor()
  assert.equal(await page.getByLabel('测试模型 ID', { exact: true }).inputValue(), 'gemini-upstream-a', 'Failure retains last successful list')
  failList = false
  await page.getByLabel('API Key', { exact: true }).fill('replacement-private-key')
  await page.getByRole('button', { name: '保存接入', exact: true }).click()
  await page.waitForFunction(() => document.querySelector('[aria-label="测试模型 ID"]').disabled)
  assert.equal(await page.getByLabel('测试模型 ID', { exact: true }).inputValue(), '')
  await page.getByRole('button', { name: '获取上游模型', exact: true }).click()
  await page.getByText('获取到 1 个模型。', { exact: false }).waitFor()
  await page.screenshot({ path: path.join(evidence, 'models-three-protocols.png'), fullPage: true })
  for (const width of [390, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `No overflow at ${width}`)
  }
  emptyList = true
  await page.getByRole('button', { name: '获取上游模型', exact: true }).click()
  await page.getByText('获取到 0 个模型。', { exact: false }).waitFor()
  assert(await page.getByRole('button', { name: '真实调用测试', exact: true }).isDisabled())
  await page.getByLabel('骨架稿接入', { exact: true }).selectOption('')
  await saveRoutes()
  const cleared = await (await fetch(startup.url + '/api/v2/providers')).json()
  assert(!cleared.routes.skeleton, 'Clearing a route must remove the saved assignment')
  // Deletion is explicit, cancellable and does not destroy unrelated assignments.
  await page.getByLabel('骨架稿接入', { exact: true }).selectOption(providers['openai-chat'])
  await page.locator('#route-model-skeleton').selectOption('openai-chat-upstream-a')
  await saveRoutes()
  emptyList = false
  await page.getByRole('button', { name: '获取上游模型', exact: true }).click()
  await page.getByText('获取到 1 个模型。', { exact: false }).waitFor()
  await page.getByLabel('声线稿接入', { exact: true }).selectOption(providers.gemini)
  await page.locator('#route-model-voice').selectOption('gemini-upstream-a')
  await saveRoutes()
  await page.getByLabel('演员接入', { exact: true }).selectOption(providers.anthropic)
  await page.locator('#route-model-actor').selectOption('anthropic-upstream-a')
  while (await page.getByRole('button', { name: '关闭提示', exact: true }).count()) await page.getByRole('button', { name: '关闭提示', exact: true }).first().click()
  await page.getByRole('button', { name: '删除接入', exact: true }).click()
  const deleteDialog = page.getByRole('dialog', { name: '删除上游接入', exact: true })
  await deleteDialog.waitFor()
  await page.screenshot({ path: path.join(evidence, 'delete-confirmation.png'), fullPage: true, animations: 'disabled' })
  await page.setViewportSize({ width: 390, height: 844 })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Delete dialog has no mobile page overflow')
  await page.screenshot({ path: path.join(evidence, 'delete-confirmation-mobile.png'), animations: 'disabled' })
  await page.setViewportSize({ width: 1440, height: 1000 })
  await deleteDialog.getByRole('button', { name: '取消', exact: true }).click()
  assert((await (await fetch(startup.url + '/api/v2/providers')).json()).providers.some((p) => p.id === providers.gemini))
  await page.getByRole('button', { name: '删除接入', exact: true }).click()
  await deleteDialog.getByRole('button', { name: '确认删除接入', exact: true }).click()
  await deleteDialog.waitFor({ state: 'hidden' })
  const deleted = await (await fetch(startup.url + '/api/v2/providers')).json()
  assert(!deleted.providers.some((p) => p.id === providers.gemini))
  assert(!deleted.model_catalogs[providers.gemini])
  assert(!deleted.routes.voice)
  assert.equal(deleted.routes.skeleton.provider_id, providers['openai-chat'])
  assert.equal(await page.getByLabel('演员接入', { exact: true }).inputValue(), providers.anthropic, 'Unrelated unsaved assignment retained')
  await saveRoutes()
  await open()
  assert(!await page.locator('.v2-provider').filter({ hasText: 'gemini' }).count())
  assert.equal(await page.getByLabel('声线稿接入', { exact: true }).inputValue(), '')
  for (const protocol of ['anthropic', 'gemini']) {
    const req = requests.find((r) => r.body && r.path.startsWith(`/${protocol}/`))
    assert(req)
    assert.equal(req.headers[protocol === 'gemini' ? 'x-goog-api-key' : 'x-api-key'], `private-key-${protocol}`)
    assert(req.path.endsWith(protocol === 'gemini' ? ':generateContent' : '/messages'))
  }
  assert.deepEqual(errors, [])
  writeFileSync(path.join(evidence, 'verification.json'), JSON.stringify({ verified: new Date().toISOString(), upstream: 'controlled local HTTP, not paid providers', protocols: Object.keys(providers), checks: ['native SELECT model IDs from upstream', 'protocol-specific real HTTP request and response', 'catalogs survive page reload', 'provider-isolated choices', 'unsaved credential guard', 'credential update invalidates list', 'failed refresh retains prior list', 'empty list no fabricated choices', 'saved keys never repopulate DOM', 'delete confirmation and cancellation', 'delete clears only own routes and catalog', 'unrelated unsaved routes preserved', 'deleted provider stays deleted after refresh', 'no page overflow 390/768/1440', 'no browser errors'] }, null, 2))
  console.log('PASS v0.2 three-protocol model center browser acceptance')
} finally {
  await browser?.close(); child.kill(); upstream.closeAllConnections?.(); upstream.close()
  for (let i = 0; i < 30 && child.exitCode === null; i++) await delay(100)
  rmSync(temp, { recursive: true, force: true })
}
