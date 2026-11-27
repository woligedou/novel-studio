// 真后端 + 受控本机 SSE；验证实时数据，不读取生产模型配置或调用外部模型。
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync, readFileSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'
import { answerMemoryTools } from './memory-tools-fixture.mjs'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
assert(executablePath)
const temp = mkdtempSync(path.join(root, '.nstest-observation-'))
const evidence = path.join(root, 'web/artifacts/observation')
mkdirSync(evidence, { recursive: true })
const requests = []
let wireRequests = 0
const secret = 'local-observation-secret'
const reasoningStart = '# 本章核对\n\n先核对本章事件与角色所知。\n已明确借宿条件，保持钥匙归属不变。\n\n---\n\n【行动与边界】\n1. 修瓦后借宿。\n2. 钥匙仍由主人保管。\n\n**对白任务**\n- 明确只允一夜。\n- 回应人物眼前所见。\n\n> 不提前揭露来客身份。\n\n```text\n---\n# 保留代码块原文\n```\n\n<img src=x onerror=alert(1)>\n\n'
const outputText = '# 事件骨架\n\nE1：修瓦换借宿。\n\n---\n\n【章末状态】\n章末：只允一夜，不交钥匙。'
let waitingRelease = null, layoutRelease = null, omitReasoning = false, breakStream = false
const waitHeld = async () => {
  for (let i = 0; i < 250; i++) { if (waitingRelease) return; await delay(20) }
  throw new Error('Upstream never reached held stream')
}
const upstream = createServer(async (req, res) => {
  let raw = ''; for await (const chunk of req) raw += chunk
  const body = JSON.parse(raw)
  wireRequests++
  if (answerMemoryTools(body, res)) return
  requests.push(body)
  assert.equal(body.stream, true)
  res.writeHead(200, { 'Content-Type': 'text/event-stream' })
  const send = (delta, finish = null) => res.write('data: ' + JSON.stringify({ model: 'observation-fixture', choices: [{ index: 0, delta, finish_reason: finish }] }) + '\n\n')
  if (!omitReasoning) {
    send({ reasoning_content: reasoningStart })
    // 第一次请求由浏览器放行；让分隔符恰好跨两次可见快照，而不是依赖计时运气。
    if (requests.length === 1) {
      await delay(450) // 跨过后端累计日志的 350ms 节流，才能观察到半条分隔线。
      send({ reasoning_content: '--' })
      await new Promise((resolve) => { layoutRelease = resolve })
      layoutRelease = null
      send({ reasoning_content: '-\n\n【接收续段】\n' })
    }
    await delay(450)
    send({ reasoning_content: secret.slice(0, 12) })
  } else send({ role: 'assistant', content: '' })
  await new Promise((resolve) => { waitingRelease = resolve })
  waitingRelease = null
  if (!omitReasoning) send({ reasoning_content: secret.slice(12) + '\n只记录有依据的判断。' })
  send({ content: outputText })
  if (!breakStream) {
    send({}, 'stop')
    res.write('data: ' + JSON.stringify({ choices: [], usage: { prompt_tokens: 12, completion_tokens: 16, total_tokens: 28 } }) + '\n\n')
    res.write('data: [DONE]\n\n')
  }
  res.end()
})
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
let browser
const diagnostics = []
child.stderr.on('data', (buffer) => diagnostics.push(buffer.toString()))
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
  const pid = (await api('/bootstrap')).active_project_id
  const project = await api(`/projects/${pid}`)
  const cid = project.chapters[0].id
  const base = `/v2/projects/${pid}/chapters/${cid}`
  const wf = () => api(base + '/workflow')
  const waitRun = async (id) => {
    for (let i = 0; i < 100; i++) { const value = await wf(); const run = value.runs.find((r) => r.id === id); if (run.status !== 'running') return { value, run }; await delay(100) }
    throw new Error('Run did not complete')
  }
  const provider = (await api('/v2/providers', 'POST', { name: '观察窗口隔离夹具', mode: 'remote', protocol: 'openai-chat', base_url: `http://127.0.0.1:${upstream.address().port}`, api_key: secret, timeout: 60 })).provider
  await api('/v2/routes', 'PUT', { routes: { skeleton: { provider_id: provider.id, model: 'observation-fixture' } } })
  browser = await chromium.launch({ executablePath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } })
  const errors = []; page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(startup.url + '?view=canvas')
  await page.getByRole('button', { name: '模型思考', exact: true }).click()
  const window = page.getByRole('dialog', { name: '模型思考', exact: true })
  await window.getByText('当前章节还没有运行记录。', { exact: true }).waitFor()
  await window.getByRole('button', { name: '关闭窗口', exact: true }).click()
  await page.getByRole('button', { name: '运行骨架稿', exact: true }).click()
  await page.getByRole('button', { name: '模型思考', exact: true }).click()
  await window.getByLabel('上游推理内容', { exact: true }).getByText('先核对本章事件与角色所知。', { exact: false }).waitFor()
  const reader = window.getByLabel('上游推理内容', { exact: true })
  await reader.getByText('--', { exact: true }).waitFor()
  assert.equal(await reader.getByRole('heading', { name: '本章核对', exact: true }).count(), 1)
  assert.equal(await reader.getByRole('separator').count(), 1, '半个分隔符和代码块内分隔符不能被误切')
  assert.equal(await reader.locator('.v2-observation-item').count(), 4)
  assert((await reader.locator('.v2-observation-code').textContent()).includes('---\n# 保留代码块原文'))
  assert.equal(await reader.locator('img').count(), 0, '模型返回的标签只能作为文字')
  await window.getByRole('button', { name: '原始文本', exact: true }).click()
  assert.equal(await reader.textContent(), reasoningStart + '--', '原始视图保留换行、分隔符与字面 HTML')
  await window.getByRole('button', { name: '分块阅读', exact: true }).click()
  assert(await reader.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight < 3), '开启跟随时滚动到末尾')
  assert.equal((await wf()).runs.at(-1).status, 'running')
  assert.equal((await wf()).artifacts.length, 0)
  assert(!(await window.innerText()).includes(secret.slice(0, 12)))
  await window.getByLabel('跟随文本末尾', { exact: true }).uncheck()
  assert.equal(await window.getByLabel('跟随文本末尾', { exact: true }).isChecked(), false)
  await reader.evaluate(el => { el.scrollTop = 0; window.observationFirstBlock = el.firstElementChild })
  assert(layoutRelease, '分隔符边界夹具尚未就绪')
  layoutRelease()
  await reader.getByRole('heading', { name: '【接收续段】', exact: true }).waitFor()
  assert.equal(await reader.getByRole('separator').count(), 2, '完整分隔线在下一次快照生效')
  assert.equal(await reader.evaluate(el => el.scrollTop), 0, '关闭跟随后新分片不拉走阅读位置')
  assert(await reader.evaluate(el => el.firstElementChild === window.observationFirstBlock), '已完成段落保留原 DOM')
  await page.screenshot({ path: path.join(evidence, 'thinking-live-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: path.join(evidence, 'thinking-live-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  const dialogBounds = await window.boundingBox()
  assert(dialogBounds.width <= 390 && dialogBounds.height <= 844)
  assert(await reader.evaluate(el => el.scrollWidth <= el.clientWidth), '手机分块内容不横向溢出')
  await page.setViewportSize({ width: 1600, height: 1000 })
  await window.getByRole('button', { name: '关闭窗口', exact: true }).click()
  assert.equal((await wf()).runs.at(-1).status, 'running', 'closing observer never cancels generation')
  const firstRun = (await wf()).runs.at(-1)
  await waitHeld()
  waitingRelease()
  const firstDone = await waitRun(firstRun.id)
  assert.equal(firstDone.run.status, 'completed')
  assert.equal(firstDone.value.artifacts.length, 1)
  assert(!firstDone.value.artifacts[0].content.includes('先核对'))
  assert.equal(requests.length, 1)
  assert.equal(wireRequests, 2, 'One memory-tools request plus one streaming draft, no retry')
  await page.reload()
  await page.getByRole('button', { name: '模型思考', exact: true }).click()
  await window.getByLabel('上游推理内容', { exact: true }).getByText('[REDACTED]', { exact: false }).waitFor()
  await window.getByRole('tab', { name: '生成输出', exact: true }).click()
  await window.getByLabel('实时生成输出', { exact: true }).getByText('E1：修瓦换借宿。', { exact: false }).waitFor()
  assert.equal(await window.getByLabel('实时生成输出', { exact: true }).getByRole('separator').count(), 1)
  await window.getByRole('button', { name: '原始文本', exact: true }).click()
  assert.equal(await window.getByLabel('实时生成输出', { exact: true }).textContent(), outputText)
  await window.getByRole('button', { name: '分块阅读', exact: true }).click()
  const downloadEvent = page.waitForEvent('download')
  await window.getByRole('button', { name: '导出记录', exact: true }).click()
  const download = await downloadEvent
  const exportPath = path.join(temp, 'export.md'); await download.saveAs(exportPath)
  const exported = readFileSync(exportPath, 'utf8')
  assert(exported.includes('先核对本章事件') && exported.includes('章末：只允一夜'))
  assert(exported.includes(reasoningStart + '---\n\n【接收续段】\n[REDACTED]'), '导出仍包含原始分隔符和字段内容')
  assert(exported.includes(outputText))
  assert(!exported.includes(secret))
  await window.getByRole('button', { name: '关闭窗口', exact: true }).click()
  // No reasoning is an honest empty state; cancellation retains prior draft and partial log.
  omitReasoning = true
  await page.getByRole('button', { name: '运行骨架稿', exact: true }).click()
  await page.getByRole('button', { name: '模型思考', exact: true }).click()
  await window.getByRole('tab', { name: '推理内容 / 摘要', exact: true }).click()
  await window.getByText('等待接口返回可展示的推理内容；有些模型只返回结果。', { exact: true }).waitFor()
  await waitHeld()
  await window.getByRole('button', { name: '停止本次运行', exact: true }).click()
  waitingRelease()
  const secondRun = (await wf()).runs.at(-1)
  assert.equal((await waitRun(secondRun.id)).run.status, 'cancelled')
  assert.equal((await wf()).artifacts.length, 1)
  assert.equal(wireRequests, 4, 'Cancellation cannot launch another request after the held stream')
  await window.getByText('此调用没有返回可展示的推理内容，旧日志也不会补造思考过程。', { exact: true }).waitFor()
  await window.getByLabel('思考窗口运行记录', { exact: true }).selectOption(firstRun.id)
  await window.getByLabel('上游推理内容', { exact: true }).getByText('先核对本章事件与角色所知。', { exact: false }).waitFor()
  await window.getByRole('button', { name: '关闭窗口', exact: true }).click()
  // Abrupt EOF must remain a failed observation, never overwrite the old artifact.
  omitReasoning = false; breakStream = true
  await page.getByRole('button', { name: '运行骨架稿', exact: true }).click()
  await page.getByRole('button', { name: '模型思考', exact: true }).click()
  await window.getByLabel('思考窗口运行记录', { exact: true }).selectOption('')
  await window.getByText('正在接收推理', { exact: true }).waitFor()
  await waitHeld()
  waitingRelease()
  const thirdRun = (await wf()).runs.at(-1)
  assert.equal((await waitRun(thirdRun.id)).run.status, 'failed')
  assert.equal((await wf()).artifacts.length, 1)
  assert.equal(wireRequests, 6, 'Incomplete stream is not automatically retried')
  await window.getByText('未收到结束标记', { exact: false }).waitFor()
  await window.getByRole('button', { name: '关闭窗口', exact: true }).click()
  await page.getByRole('button', { name: '运行日志', exact: true }).click()
  await page.locator('.v2-log-detail').getByText('上游推理内容 / 摘要', { exact: true }).click()
  await page.locator('.v2-log-detail').getByText('先核对本章事件与角色所知。', { exact: false }).waitFor()
  await page.getByRole('navigation', { name: '工作台视图' }).first().getByRole('button', { name: '六阶画布', exact: true }).click()
  // Pick a different chapter with no runs; no previous chapter text can survive in the window.
  const chapterTwo = project.chapters[1]
  await page.getByRole('button').filter({ hasText: chapterTwo.title }).first().click()
  await page.getByRole('button', { name: '模型思考', exact: true }).click()
  await window.getByText('当前章节还没有运行记录。', { exact: true }).waitFor()
  assert(!(await window.innerText()).includes('先核对本章事件'))
  assert.deepEqual(errors, [])
  writeFileSync(path.join(evidence, 'verification.json'), JSON.stringify({ verified: new Date().toISOString(), checks: ['live before completion', 'delimiter across snapshots', 'headings and lists', 'literal fenced text', 'safe literal HTML', 'raw view and export fidelity', 'stable completed DOM', 'follow tail and reading position', 'reasoning separated from prose', 'partial credential redaction', 'close keeps running', 'history after refresh', 'cancel preserves artifact', 'incomplete stream rejected', 'no reasoning state', 'chapter isolation', 'desktop mobile layout'], calls: requests.length }, null, 2))
  console.log('PASS observation: delimiter streaming, blocks/raw, scroll, safe text, history, export, cancel, failures, split secrets, chapter isolation, desktop/mobile')
} finally {
  layoutRelease?.()
  waitingRelease?.()
  await browser?.close()
  child.kill()
  upstream.closeAllConnections?.(); upstream.close()
  for (let i = 0; i < 20 && child.exitCode === null; i++) await delay(100)
  rmSync(temp, { recursive: true, force: true })
}
