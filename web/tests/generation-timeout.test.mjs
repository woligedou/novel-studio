// Browser -> temporary real backend -> local fake AI. Never uses the user's data or API.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'
import { answerMemoryTools } from './memory-tools-fixture.mjs'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const browserPath = [process.env.CHROME_PATH,
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
].find((item) => item && existsSync(item))
assert(browserPath, 'Set CHROME_PATH to an installed Chrome/Edge browser')
const temp = mkdtempSync(path.join(root, '.nstest-generation-ui-'))
let requestCount = 0
let upstreamStatus = 200
const generatedText = '本地慢响应测试正文，不来自真实模型。'
const upstream = createServer(async (req, res) => {
  requestCount += 1
  assert.equal(req.url, '/v1/chat/completions')
  let raw = ''; for await (const chunk of req) raw += chunk
  const body = JSON.parse(raw)
  const status = upstreamStatus
  await delay(2500)
  if (status === 200 && answerMemoryTools(body, res)) return
  res.writeHead(status, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ choices: [{ message: { content: generatedText } }] }))
})
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'], {
  cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'],
  env: { ...process.env, PYTHONUTF8: '1' },
})
let browser
try {
  const startup = await new Promise((resolve, reject) => {
    let output = ''
    const timer = setTimeout(() => reject(new Error('Backend startup timed out')), 25000)
    child.on('error', (error) => { clearTimeout(timer); reject(error) })
    child.on('exit', (code) => { clearTimeout(timer); reject(new Error(`Backend exited: ${code}`)) })
    child.stdout.on('data', (buf) => {
      output += buf.toString()
      const line = output.split(/\r?\n/).find((item) => item.startsWith('{') && item.endsWith('}'))
      if (line) { clearTimeout(timer); resolve(JSON.parse(line)) }
    })
  })
  upstream.listen(0, '127.0.0.1')
  await once(upstream, 'listening')
  const request = async (suffix, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + suffix, {
      method, headers: { 'Content-Type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    })
    const data = await response.json()
    assert(response.ok, JSON.stringify(data))
    return data
  }
  const { provider } = await request('/v2/providers', 'POST', {
    name: '本地慢响应测试', protocol: 'openai-chat',
    base_url: `http://127.0.0.1:${upstream.address().port}/v1`, api_key: 'local-test-only',
  })
  await request('/v2/routes', 'PUT', {
    routes: { skeleton: { provider_id: provider.id, model: 'local-slow-test' } },
  })
  const pid = (await request('/bootstrap')).active_project_id
  const cid = (await request(`/projects/${pid}`)).chapters[0].id
  const chapterUrl = `/projects/${pid}/chapters/${cid}`
  const before = (await request(chapterUrl)).chapter
  const workflowUrl = `/v2/projects/${pid}/chapters/${cid}/workflow`
  browser = await chromium.launch({ executablePath: browserPath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const pageErrors = []
  page.on('pageerror', (error) => pageErrors.push(error.message))
  await page.goto(startup.url + '?view=canvas')
  const button = page.getByRole('button', { name: '运行骨架稿', exact: true })
  await page.waitForFunction(() => !document.querySelector('#v2-node-picker')?.disabled)
  let completed = page.waitForResponse((response) => response.url().endsWith('/runs') && response.request().method() === 'POST')
  await button.click()
  assert.equal((await completed).status(), 200)
  await page.locator('.v2-run-status').filter({ hasText: '骨架稿运行中' }).waitFor()
  assert.equal(await button.isDisabled(), true)
  await page.waitForFunction((value) => document.querySelector('#v2-output')?.value === value, generatedText)
  await page.locator('.v2-run-status').filter({ hasText: '已完成' }).waitFor()
  assert.equal(requestCount, 2, 'Memory tools and final generation are two actual requests')
  assert.deepEqual((await request(chapterUrl)).chapter, before)
  const artifactCount = (await request(workflowUrl)).artifacts.length
  console.log('PASS: canvas running status, disabled duplicate click, output without overwriting saved chapter')

  upstreamStatus = 504
  completed = page.waitForResponse((response) => response.url().endsWith('/runs') && response.request().method() === 'POST')
  await button.click()
  assert.equal((await completed).status(), 200)
  await page.locator('.v2-run-status').filter({ hasText: /失败.*504/ }).waitFor()
  assert.equal(await button.isDisabled(), false)
  assert.deepEqual((await request(chapterUrl)).chapter, before)
  assert.equal(await page.locator('#v2-output').inputValue(), generatedText)
  assert.equal((await request(workflowUrl)).artifacts.length, artifactCount)
  assert.equal(requestCount, 3, 'A failed call must not trigger an automatic retry')
  assert.deepEqual(pageErrors, [])
  console.log('PASS: upstream timeout is visible, retry stays manual, prior canvas version and chapter retained')
} finally {
  if (browser) await browser.close()
  if (child.exitCode === null) {
    const exited = once(child, 'exit')
    child.kill()
    await exited
  }
  upstream.closeAllConnections()
  await new Promise((resolve) => upstream.close(resolve))
  assert(path.dirname(temp) === root && path.basename(temp).startsWith('.nstest-generation-ui-'))
  rmSync(temp, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 })
}
