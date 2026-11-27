// Real browser -> temporary Python backend -> local fake upstream; never touches data/.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
const browserPath = [process.env.CHROME_PATH,
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
].find((item) => item && existsSync(item))
assert(browserPath, 'Set CHROME_PATH to a local Chrome/Edge executable')
const temp = mkdtempSync(path.join(root, '.models-ui-'))
const requests = []
let upstreamState = { status: 200, data: [{ id: 'actual-upstream-a' }, { id: 'actual-upstream-b' }], delay: 0 }
const upstream = createServer(async (req, res) => {
  requests.push({ url: req.url, authorization: req.headers.authorization, method: req.method })
  const snapshot = { ...upstreamState }
  if (snapshot.delay) await delay(snapshot.delay)
  res.writeHead(snapshot.status, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ data: snapshot.data }))
})
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--log-level', 'WARN'],
  { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
let browser
try {
  const startup = await new Promise((resolve, reject) => {
    let output = ''
    const timer = setTimeout(() => reject(new Error('Backend startup timed out')), 25000)
    child.on('error', (err) => { clearTimeout(timer); reject(err) })
    child.on('exit', (code) => { clearTimeout(timer); reject(new Error(`Backend exited: ${code}`)) })
    child.stdout.on('data', (buf) => {
      output += buf.toString()
      const line = output.split(/\r?\n/).find((item) => item.startsWith('{') && item.endsWith('}'))
      if (line) { clearTimeout(timer); resolve(JSON.parse(line)) }
    })
  })
  upstream.listen(0, '127.0.0.1')
  await once(upstream, 'listening')
  const base = `http://127.0.0.1:${upstream.address().port}/vendor/v1`
  browser = await chromium.launch({ executablePath: browserPath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const pageErrors = []
  page.on('pageerror', (err) => pageErrors.push(err.message))
  await page.goto(startup.url + '?view=write')
  const openSettings = async () => {
    await page.locator('.header-main').getByRole('button', { name: /AI 设置/ }).click()
    await page.getByRole('dialog', { name: 'AI 设置', exact: true }).waitFor()
  }
  const dialog = page.getByRole('dialog', { name: 'AI 设置', exact: true })
  const getModels = async () => {
    const response = page.waitForResponse((r) => r.url().endsWith('/api/settings/ai/models'))
    await dialog.getByRole('button', { name: /获取上游模型|刷新上游模型/ }).click()
    return await response
  }
  const settings = async () => (await fetch(`${startup.url}/api/settings/ai`)).json()
  const initial = await settings()
  await openSettings()
  assert.equal(requests.length, 0, 'Opening settings must not contact upstream')
  await dialog.locator('#ai-base-url').fill(base)
  await dialog.locator('#ai-api-key').fill('test-ui-secret')
  assert.equal(await dialog.locator('#ai-model').inputValue(), '')
  assert.equal((await getModels()).status(), 200)
  await dialog.locator('#ai-model-select').waitFor()
  assert.deepEqual(await dialog.locator('#ai-model-select option').allTextContents(),
    ['请选择上游模型', 'actual-upstream-a', 'actual-upstream-b'])
  assert.equal(requests[0].url, '/vendor/v1/models')
  assert.equal(requests[0].method, 'GET')
  assert.equal(requests[0].authorization, 'Bearer test-ui-secret')
  assert.deepEqual(await settings(), initial, 'Discovery must not save credentials/settings')
  console.log('PASS: real upstream list, unsaved credentials, no model prerequisite, no mutation')

  await dialog.locator('#ai-model-select').selectOption('actual-upstream-b')
  assert.equal(await dialog.locator('#ai-model').inputValue(), 'actual-upstream-b')
  upstreamState = { status: 200, data: [{ id: 'actual-upstream-a' }], delay: 0 }
  await getModels()
  await dialog.getByText('当前模型未在列表中', { exact: true }).waitFor()
  assert.equal(await dialog.locator('#ai-model').inputValue(), 'actual-upstream-b')
  upstreamState = { status: 200, data: [], delay: 0 }
  await getModels()
  await dialog.getByText('上游未返回模型', { exact: true }).waitFor()
  assert.equal(await dialog.locator('#ai-model-select').count(), 0)
  assert.equal(await dialog.locator('#ai-model').inputValue(), 'actual-upstream-b')
  console.log('PASS: empty list clears old options and preserves selected/manual model')

  upstreamState = { status: 401, data: [], delay: 0 }
  assert.equal((await getModels()).status(), 502)
  await dialog.getByText(/上游鉴权失败/).waitFor()
  assert.equal(await dialog.locator('#ai-model-select').count(), 0)
  console.log('PASS: upstream authentication failure is visible without stale options')

  upstreamState = { status: 200, data: [{ id: 'stale-result' }], delay: 700 }
  const response = page.waitForResponse((r) => r.url().endsWith('/api/settings/ai/models'))
  await dialog.getByRole('button', { name: '获取上游模型', exact: true }).click()
  await dialog.getByRole('button', { name: '正在获取模型…', exact: true }).waitFor()
  await dialog.locator('#ai-base-url').fill(`${base}/changed`)
  await response
  await delay(150)
  assert.equal(await dialog.locator('#ai-model-select').count(), 0)
  assert.equal(await dialog.getByText('stale-result', { exact: true }).count(), 0)
  console.log('PASS: changed upstream discards late responses')

  await dialog.locator('#ai-base-url').fill(base)
  upstreamState = { status: 200, data: [{ id: 'actual-upstream-b' }], delay: 0 }
  await getModels()
  await dialog.locator('#ai-model-select').waitFor()
  await dialog.locator('#ai-mode').selectOption('remote')
  await dialog.getByRole('button', { name: '保存设置', exact: true }).click()
  await dialog.waitFor({ state: 'detached' })
  const saved = await settings()
  assert.equal(saved.model, 'actual-upstream-b')
  assert.equal(saved.mode, 'remote')
  assert.equal(saved.has_api_key, true)
  assert(!JSON.stringify(saved).includes('test-ui-secret'))
  await openSettings()
  assert.equal(await dialog.locator('#ai-api-key').inputValue(), '')
  await getModels()
  await dialog.locator('#ai-model-select').waitFor()
  assert.equal(await dialog.locator('#ai-model-select').inputValue(), 'actual-upstream-b')
  console.log('PASS: chosen model saves, reopening safely reuses stored key')

  const count = requests.length
  await dialog.locator('#ai-base-url').fill(`${base}/different`)
  assert.equal((await getModels()).status(), 422)
  await dialog.getByText(/上游地址已改变/).waitFor()
  assert.equal(requests.length, count, 'Stored key must not be sent to changed upstream')
  console.log('PASS: changed upstream cannot silently reuse stored key')

  await dialog.locator('#ai-base-url').fill(base)
  await getModels()
  await dialog.locator('#ai-model-select').waitFor()
  mkdirSync(path.join(process.cwd(), 'artifacts'), { recursive: true })
  await page.screenshot({ path: 'artifacts/model-discovery-desktop.png' })
  await page.setViewportSize({ width: 390, height: 844 })
  await dialog.locator('#ai-model-select').scrollIntoViewIfNeeded()
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1))
  await page.screenshot({ path: 'artifacts/model-discovery-mobile.png' })
  assert.deepEqual(pageErrors, [])
  console.log('PASS: desktop/mobile layout and browser runtime checks')
} finally {
  if (browser) await browser.close()
  upstream.closeAllConnections()
  upstream.close()
  if (child.exitCode === null) {
    const stopped = once(child, 'exit')
    child.kill()
    await stopped
  }
  // Only the exact temporary directory created by this test can be removed.
  assert.equal(path.dirname(temp), root)
  assert(path.basename(temp).startsWith('.models-ui-'))
  rmSync(temp, { recursive: true, force: true, maxRetries: 8, retryDelay: 150 })
}
