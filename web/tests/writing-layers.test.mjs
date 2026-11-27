// Real UI and backend with local fake model; user's data and credentials are never read.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const executablePath = [process.env.CHROME_PATH, 'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find((item) => item && existsSync(item))
assert(executablePath)
const temp = mkdtempSync(path.join(root, '.nstest-layers-ui-'))
const requests = []
let failed = false
const outputs = ['雨停了。\n沈砚推开木门。\n灯还亮着。',
  '雨停了。\n沈砚推开木门，掌心贴着湿冷的木纹。\n灯还亮着。',
  '雨停了。\n沈砚推开木门，掌心贴着湿冷的木纹。他没有问那封信。\n灯还亮着。',
  '雨歇。\n沈砚推门，湿冷的木纹贴住掌心。他没有问那封信。\n灯还亮着。']
const upstream = createServer(async (req, res) => {
  let raw = ''
  for await (const chunk of req) raw += chunk
  requests.push(JSON.parse(raw))
  await delay(250)
  res.writeHead(failed ? 504 : 200, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ choices: [{ message: { content: outputs[Math.min(requests.length - 1, 3)] } }] }))
})
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--log-level', 'WARN'], {
  cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' },
})
let browser
try {
  const startup = await new Promise((resolve, reject) => {
    let output = ''
    const timer = setTimeout(() => reject(new Error('Startup timed out')), 25000)
    child.on('error', (error) => { clearTimeout(timer); reject(error) })
    child.on('exit', (code) => { clearTimeout(timer); reject(new Error(`Exited: ${code}`)) })
    child.stdout.on('data', (buf) => {
      output += buf.toString()
      const line = output.split(/\r?\n/).find((item) => item.startsWith('{') && item.endsWith('}'))
      if (line) { clearTimeout(timer); resolve(JSON.parse(line)) }
    })
  })
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const settings = await fetch(`${startup.url}/api/settings/ai`, { method: 'PUT',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
      mode: 'remote', model: '本地测试模型', api_key: 'local-only-key', base_url: `http://127.0.0.1:${upstream.address().port}/v1`,
    }) })
  assert.equal(settings.status, 200)
  browser = await chromium.launch({ executablePath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(startup.url + '?view=write')
  const editor = page.locator('textarea[aria-label="章节正文"]')
  await editor.waitFor()
  const original = await editor.inputValue()
  const open = () => page.getByRole('button', { name: '旧版四层历史', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '正文分层 · 逐层试写', exact: true })
  const output = dialog.locator('.layer-text')
  const history = dialog.getByRole('navigation', { name: '分层稿件历史' })
  await open()
  assert.equal(await dialog.getByRole('button', { name: '运行 G2 扩写', exact: true }).isDisabled(), true)
  const stages = ['G1 初稿', 'G2 扩写', 'G3 情绪与潜台词', 'G4 精修']
  for (const [index, stage] of stages.entries()) {
    const done = page.waitForResponse((response) => response.url().endsWith('/generate'))
    await dialog.getByRole('button', { name: `运行 ${stage}`, exact: true }).click()
    assert.equal((await done).status(), 200)
    await page.waitForFunction((expected) => document.querySelector('.layer-text')?.textContent === expected, outputs[index])
    assert.equal(await history.getByRole('button').count(), index + 1)
    assert.equal(await editor.inputValue(), original)
  }
  assert(requests[2].messages[1].content.includes(outputs[0]))
  assert(requests[2].messages[1].content.includes(outputs[1]))
  console.log('PASS: four real requests chain exact parent outputs; draft untouched')
  await dialog.getByRole('tab', { name: '输入稿', exact: true }).click()
  assert.equal(await output.textContent(), outputs[2])
  await dialog.getByRole('tab', { name: '请求内容', exact: true }).click()
  assert((await output.textContent()).includes(requests[3].messages[1].content))
  assert(!(await output.textContent()).includes('local-only-key'))
  await dialog.getByRole('tab', { name: '修改对比', exact: true }).click()
  await dialog.getByLabel('修改前范围').waitFor()
  await dialog.getByLabel('修改后范围').waitFor()
  if (process.env.LAYER_SCREENSHOT) await page.screenshot({ path: process.env.LAYER_SCREENSHOT, fullPage: true, animations: 'disabled' })
  const download = page.waitForEvent('download')
  await dialog.getByRole('button', { name: '导出全部层稿', exact: true }).click()
  assert((await download).suggestedFilename().endsWith('-分层稿件.md'))
  await dialog.getByRole('button', { name: '关闭', exact: true }).click()
  await page.reload(); await editor.waitFor(); await open()
  await history.getByRole('button').first().waitFor()
  assert.equal(await history.getByRole('button').count(), 4)
  assert.equal(await output.textContent(), outputs[3])
  console.log('PASS: input, request, comparison, export, and history after page reload')
  await history.getByRole('button').filter({ hasText: 'G1 初稿' }).click()
  failed = true
  const failure = page.waitForResponse((response) => response.url().endsWith('/generate'))
  await dialog.getByRole('button', { name: '运行 G2 扩写', exact: true }).click()
  assert.equal((await failure).status(), 502)
  await dialog.getByText(/上游 AI 服务返回超时/).waitFor()
  assert.equal(await history.getByRole('button').count(), 4)
  assert.equal(await output.textContent(), outputs[0])
  assert.equal(requests.length, 5)
  console.log('PASS: failed layer preserves all prior layers, no automatic retry')
  await dialog.getByRole('button', { name: '关闭', exact: true }).click()
  await page.setViewportSize({ width: 390, height: 844 })
  await open(); await history.getByRole('button').first().waitFor()
  const bounds = await dialog.boundingBox()
  assert(bounds.x >= 0 && bounds.x + bounds.width <= 390)
  assert(await dialog.evaluate((node) => node.scrollWidth <= node.clientWidth + 1))
  await dialog.locator('.layer-text').scrollIntoViewIfNeeded()
  if (process.env.LAYER_MOBILE_SCREENSHOT) await page.screenshot({ path: process.env.LAYER_MOBILE_SCREENSHOT, fullPage: true, animations: 'disabled' })
  await dialog.getByRole('button', { name: '采用所选层到草稿', exact: true }).click()
  assert.equal(await editor.inputValue(), outputs[3])
  await open()
  await dialog.getByText('请先保存当前草稿', { exact: true }).waitFor()
  assert.equal(await dialog.getByRole('button', { name: '运行 G1 初稿', exact: true }).isDisabled(), true)
  assert.equal(await dialog.getByRole('button', { name: '采用所选层到草稿', exact: true }).isDisabled(), true)
  assert.deepEqual(errors, [])
  console.log('PASS: mobile fit, explicit adoption, dirty draft blocks destructive replacement')
} finally {
  if (browser) await browser.close()
  if (child.exitCode === null) { const exited = once(child, 'exit'); child.kill(); await exited }
  upstream.closeAllConnections()
  await new Promise((resolve) => upstream.close(resolve))
  assert(path.dirname(temp) === root && path.basename(temp).startsWith('.nstest-layers-ui-'))
  rmSync(temp, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 })
}
