// 隔离后端+受控上游：宿主指引、三个作者选项、刷新持久化，不访问真实模型。
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
assert(executablePath)
const fixture = spawnSync(python, ['-X', 'utf8', '-c', 'import json; from novel_studio.v2.graph import ROLE_IDS; print(json.dumps(ROLE_IDS))'], { cwd: root, encoding: 'utf8', windowsHide: true })
assert.equal(fixture.status, 0, fixture.stderr)
const roles = JSON.parse(fixture.stdout)
const temp = mkdtempSync(path.join(root, '.nstest-bot-guidance-'))
const evidence = process.env.BOT_EVIDENCE || path.join(root, 'web/artifacts/bot-guidance')
mkdirSync(evidence, { recursive: true })
let wireCalls = 0
const upstream = createServer(async (req, res) => {
  for await (const _chunk of req) { /* drain controlled request */ }
  wireCalls++
  // 故意跳过读取，以实际宿主审查触发指引；只有作者授权后才允许交付。
  res.writeHead(200, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ choices: [{ message: { role: 'assistant', content: JSON.stringify({ action: 'reply', arguments: {}, reply: '按本次作者选择继续。', questions: [] }) }, finish_reason: 'stop' }], usage: { prompt_tokens: 3, completion_tokens: 2, total_tokens: 5 } }))
})
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
let browser
const diagnostics = []
child.stderr.on('data', b => diagnostics.push(b.toString()))
try {
  const startup = await new Promise((resolve, reject) => {
    let out = ''; const timer = setTimeout(() => reject(new Error('Backend startup timeout')), 20000)
    child.on('error', reject); child.on('exit', c => reject(new Error(`Backend exited ${c}\n${diagnostics.join('')}`)))
    child.stdout.on('data', b => { out += b; const line = out.split(/\r?\n/).find(l => l.startsWith('{') && l.endsWith('}')); if (line) { clearTimeout(timer); resolve(JSON.parse(line)) } })
  })
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const api = async (suffix, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + suffix, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json(); assert(response.ok, `${suffix}: ${JSON.stringify(data)}`); return data
  }
  const book = await api('/projects', 'POST', { title: '起点指引隔离', premise: '热岛效应底层主角设定故事' })
  const base = `/v2/projects/${book.id}/bot`
  const provider = (await api('/v2/providers', 'POST', { name: '受控指引验收', mode: 'remote', protocol: 'openai-chat', base_url: `http://127.0.0.1:${upstream.address().port}/v1`, api_key: 'guidance-private-fixture' })).provider
  await api('/v2/routes', 'PUT', { routes: Object.fromEntries(roles.map(role => [role, { provider_id: provider.id, model: role }])) })
  browser = await chromium.launch({ executablePath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 980 } })
  const errors = []; page.on('pageerror', e => errors.push(e.message))
  page.on('dialog', dialog => dialog.accept())
  await page.goto(startup.url)
  await page.getByLabel('切换作品', { exact: true }).selectOption(book.id)
  const questions = () => page.getByRole('region', { name: '回答 Bot 的问题', exact: true })
  const detail = () => page.getByRole('article', { name: 'Bot 任务详情', exact: true })
  let lastTaskId = ''
  const waitTask = async () => {
    for (let i = 0; i < 200; i++) {
      const task = (await api(base)).tasks[0]
      if (task && task.id !== lastTaskId && task.status !== 'running') {
        assert.notEqual(task.status, 'failed', JSON.stringify(task)); lastTaskId = task.id; return task
      }
      await delay(80)
    }
    throw new Error('Bot task timeout')
  }
  const start = async () => {
    await page.getByLabel('给 Bot 的要求', { exact: true }).fill('请继续本次创作并给出起点。')
    await page.getByRole('button', { name: '交给 Bot 执行', exact: true }).click()
    const task = await waitTask()
    assert.equal(task.status, 'awaiting_author')
    await questions().getByRole('radio', { name: /按推荐开始/ }).waitFor()
    return task
  }
  const first = await start()
  assert.equal(first.memory_guidance.start.kind, 'settings')
  assert((await detail().innerText()).includes('作品还没有人物资料'))
  await page.reload(); await questions().waitFor()
  assert.equal(wireCalls, 1, '刷新不能触发模型请求')
  assert((await detail().innerText()).includes('先补基础资料'))
  await detail().getByRole('region', { name: '从哪里开始', exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'guidance-desktop.png'), animations: 'disabled' })
  await questions().screenshot({ path: path.join(evidence, 'guidance-options.png'), animations: 'disabled' })
  await questions().getByRole('radio', { name: /按推荐开始/ }).check()
  await questions().getByRole('button', { name: '提交回答并继续', exact: true }).click()
  const navigation = await waitTask()
  assert.equal(navigation.memory_navigation.view, 'plan')
  const panel = page.getByRole('dialog', { name: 'Bot 工作面板 · 作品资料', exact: true })
  await panel.waitFor(); assert.equal(wireCalls, 1)
  await panel.getByRole('button', { name: '回到对话', exact: true }).click()

  const second = await start()
  await questions().getByRole('radio', { name: /仍然继续（作者授权）/ }).check()
  await questions().getByRole('button', { name: '提交回答并继续', exact: true }).click()
  const authorized = await waitTask()
  assert.equal(authorized.status, 'completed')
  assert.equal(authorized.memory_authorization.source_task_id, second.id)
  await detail().getByText('作者授权越过记忆审查', { exact: true }).waitFor()
  await page.reload(); await detail().getByText('作者授权越过记忆审查', { exact: true }).waitFor()
  assert.equal(wireCalls, 3, '刷新不能重发授权任务')
  const logs = await api(`/v2/logs?project_id=${book.id}&run_id=${authorized.id}`)
  assert(logs.logs.some(l => l.observation?.memory_audit?.status === 'author_override'))

  const third = await start()
  assert.equal(third.memory_authorization, null, '下一任务不能继承授权')
  await questions().getByRole('radio', { name: '自定义输入', exact: true }).check()
  await questions().getByRole('textbox').fill('先讨论人物的目标，不授权越过审查。')
  await questions().getByRole('button', { name: '提交回答并继续', exact: true }).click()
  const custom = await waitTask()
  assert.equal(custom.status, 'awaiting_author'); assert.equal(custom.memory_authorization, null)
  assert(custom.author_context === undefined || !custom.author_context.memory_authorization)
  await page.reload(); await questions().waitFor()
  assert((await api(base)).tasks.find(t => t.id === third.id).author_response)
  await page.setViewportSize({ width: 390, height: 844 })
  await questions().scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'guidance-mobile.png'), animations: 'disabled' })
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false)
  assert.deepEqual(errors, [])
  console.log('PASS Bot guidance: persistent host card, recommendation panel, explicit scoped override, custom input, refresh without calls')
} finally {
  await browser?.close()
  child.kill()
  upstream.closeAllConnections?.(); upstream.close()
  for (let i = 0; i < 30 && child.exitCode === null; i++) await delay(100)
  const resolved = path.resolve(temp)
  assert(resolved.startsWith(root + path.sep) && path.basename(resolved).startsWith('.nstest-bot-guidance-'))
  rmSync(resolved, { recursive: true, force: true })
}
