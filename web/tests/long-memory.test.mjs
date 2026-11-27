// 真浏览器、隔离数据库和受控工具上游；不使用正式作品或付费模型。
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const root = path.resolve(process.cwd(), '..')
const temp = mkdtempSync(path.join(root, '.nstest-long-memory-'))
const evidence = process.env.MEMORY_EVIDENCE || path.join(root, 'web/artifacts/long-memory')
mkdirSync(evidence, { recursive: true })
let modelCalls = 0
const upstream = createServer(async (req, res) => {
  let raw = ''; for await (const chunk of req) raw += chunk
  const body = JSON.parse(raw)
  modelCalls++
  res.writeHead(200, { 'Content-Type': 'application/json' })
  if (!body.messages.some((item) => item.role === 'tool')) {
    res.end(JSON.stringify({ choices: [{ message: { role: 'assistant', tool_calls: [
      ['rules', 'memory_rules', {}], ['history', 'memory_search', { scope: 'history', query: 'world' }],
      ['characters', 'memory_character_state', {}],
    ].map(([id, name, args]) => ({ id, type: 'function', function: { name, arguments: JSON.stringify(args) } })) }, finish_reason: 'tool_calls' }] }))
    return
  }
  res.end(JSON.stringify({ choices: [{ message: { role: 'assistant', content: JSON.stringify({ summary: '仅为隔离测试候选', entries: [
    { kind: 'knowledge', holder: 'lin', state: 'known', text: '林生知道铜钥匙在桌上。', source: 'content', evidence: '林生看见桌上的铜钥匙' },
    { kind: 'fact', holder: 'author', state: 'known', text: '井底有暗门。', source: 'content', evidence: '井底有暗门' },
    { kind: 'summary', holder: 'author', state: 'known', text: '林生的寒暄。', source: 'content', evidence: '林生说：“早安。”' },
  ] }) }, finish_reason: 'stop' }], usage: { prompt_tokens: 100, completion_tokens: 60, total_tokens: 160 } }))
})
const child = spawn(process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe',
  ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'],
  { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
const diagnostics = []
child.stderr.on('data', (data) => diagnostics.push(data.toString()))
let browser
let debugPage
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
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const api = async (url, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + url, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json(); assert(response.ok, JSON.stringify(data)); return data
  }
  const first = await api('/projects', 'POST', { title: '长篇记忆测试甲', world: '城门入夜关闭。',
    characters: [{ id: 'lin', name: '林生', description: '谨慎的旅人。' }] })
  const second = await api('/projects', 'POST', { title: '长篇记忆测试乙' })
  const chapter = await api(`/projects/${first.id}/chapters`, 'POST', { title: '铜钥匙' })
  const signed = await api(`/projects/${first.id}/chapters/${chapter.id}`, 'PUT', { expected_revision: 0,
    content: '林生看见桌上的铜钥匙。\n井底有暗门，但林生不知道。\n林生说：“早安。”' })
  const sign = async (c) => {
    const base = `/projects/${first.id}/chapters/${chapter.id}`
    const check = await api(base + '/check', 'POST', { expected_revision: c.revision })
    await api(base + '/commit', 'POST', { expected_revision: c.revision, check_id: check.id,
      idempotency_key: check.id, acknowledge_insufficient: true, acknowledgement_reason: '隔离浏览器回归允许无结构化标注。' })
  }
  await sign(signed)
  const provider = (await api('/v2/providers', 'POST', { name: '受控记忆上游', mode: 'remote', protocol: 'openai-chat',
    base_url: `http://127.0.0.1:${upstream.address().port}/v1`, api_key: 'isolated-key' })).provider
  await api('/v2/routes', 'PUT', { routes: { steward: { provider_id: provider.id, model: 'controlled' } } })
  browser = await chromium.launch({ executablePath: ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync), headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  debugPage = page
  page.setDefaultTimeout(15000)
  const errors = []; page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(startup.url)
  await page.getByLabel('切换作品', { exact: true }).selectOption(first.id)
  await page.locator('nav[aria-label="工作台视图"]:visible').getByRole('button', { name: 'Bot', exact: true }).click()
  await page.getByRole('button', { name: '记忆资料', exact: true }).click()
  const panel = page.getByRole('region', { name: '长篇记忆检索', exact: true })
  const search = async (word) => {
    await panel.getByLabel('历史关键词').fill(word)
    const done = page.waitForResponse((r) => new URL(r.url()).pathname.endsWith('/long-memory/search') && new URL(r.url()).searchParams.get('query') === word)
    await panel.getByRole('button', { name: '检索历史', exact: true }).click()
    await done
    await panel.getByText(/命中 \d+ 条/).waitFor()
  }
  await panel.getByText(/有效来源已索引 1\/1/).waitFor()
  await panel.getByRole('button', { name: '更新长篇索引', exact: true }).click()
  await panel.getByText('正文证据（非确认事实）', { exact: true }).waitFor()
  assert.equal(modelCalls, 0)
  await search('铜钥匙')
  await panel.getByRole('button', { name: '展开证据', exact: true }).first().click()
  await panel.getByRole('region', { name: '历史证据原文', exact: true }).getByText(/林生看见桌上的铜钥匙/).waitFor()
  await panel.locator('summary').filter({ hasText: '记忆整理与确认' }).click()
  await panel.getByLabel('待整理来源', { exact: true }).selectOption(chapter.id)
  await panel.getByRole('button', { name: '生成记忆候选（模型调用）', exact: true }).click()
  await panel.getByLabel('长篇第1条记忆', { exact: true }).waitFor()
  assert.equal(modelCalls, 2)
  assert.equal((await api(`/v2/projects/${first.id}/long-memory/search?holder=lin`)).total, 0)
  await panel.getByLabel('长篇第1条记忆', { exact: true }).fill('林生知道桌上放着铜钥匙。')
  await panel.locator('.bot-memory-choice').nth(2).getByRole('checkbox').uncheck()
  await panel.getByRole('button', { name: '确认候选入库', exact: true }).click()
  await panel.getByText('已确认保存；索引自动同步，失败时可手动更新。', { exact: true }).waitFor()
  await panel.getByText(/有效来源已索引 2\/2/).waitFor()
  await panel.getByRole('button', { name: '更新长篇索引', exact: true }).click()
  await panel.getByText(/有效来源已索引 2\/2/).waitFor()
  await page.getByLabel('视角', { exact: true }).selectOption('lin')
  await panel.getByText('林生知道桌上放着铜钥匙。', { exact: true }).waitFor()
  assert.equal(await panel.getByText('井底有暗门。', { exact: true }).count(), 0)
  assert.equal(await panel.getByText('正文证据（非确认事实）', { exact: true }).count(), 0)
  await page.getByLabel('章节时点', { exact: true }).selectOption('0')
  await panel.getByText('命中 0 条 · 仅对应角色的已确认认知', { exact: true }).waitFor()
  await page.getByLabel('章节时点', { exact: true }).selectOption('1')
  await panel.getByText('林生知道桌上放着铜钥匙。', { exact: true }).waitFor()
  await page.screenshot({ path: path.join(evidence, 'character-scope.png'), fullPage: true, animations: 'disabled' })
  await page.getByLabel('视角', { exact: true }).selectOption('god')
  await panel.getByText(/有效来源已索引 2\/2/).waitFor()
  // 旧响应延迟返回后不能进入另一个作品。
  let release, observed
  const gate = new Promise((resolve) => { release = resolve })
  const started = new Promise((resolve) => { observed = resolve })
  const url = `**/api/v2/projects/${first.id}/long-memory/search?*`
  await page.route(url, async (route) => { const response = await route.fetch(); observed(); await gate; await route.fulfill({ response }) })
  await page.getByRole('button', { name: '刷新记忆', exact: true }).click()
  await started
  await page.getByLabel('切换作品', { exact: true }).selectOption(second.id)
  await panel.getByText('还没有可索引的有效签收正文或确认记忆。', { exact: true }).waitFor()
  release(); await delay(200)
  assert.equal(await panel.getByText(/铜钥匙/).count(), 0)
  await page.unroute(url)
  await page.getByLabel('切换作品', { exact: true }).selectOption(first.id)
  await panel.getByText(/有效来源已索引 2\/2/).waitFor()
  const changed = await api(`/projects/${first.id}/chapters/${chapter.id}`, 'PUT', { expected_revision: signed.revision, content: '林生看见桌上的银钥匙。' })
  await sign(changed)
  await page.getByRole('button', { name: '刷新记忆', exact: true }).click()
  await panel.getByText(/有效来源已索引 1\/1/).waitFor()
  await panel.getByRole('button', { name: '更新长篇索引', exact: true }).click()
  await panel.getByText(/有效来源已索引 1\/1/).waitFor()
  await search('铜钥匙')
  // 二元词召回可以给相关候选；此处检查旧原句不能继续出现。
  assert.equal(await panel.getByText(/桌上的铜钥匙|桌上放着铜钥匙/).count(), 0)
  await search('银钥匙')
  await panel.getByRole('button', { name: '展开证据', exact: true }).first().click()
  await panel.getByRole('region', { name: '历史证据原文', exact: true }).getByText('林生看见桌上的银钥匙。', { exact: true }).waitFor()
  await page.screenshot({ path: path.join(evidence, 'desktop-evidence.png'), fullPage: true, animations: 'disabled' })
  await page.setViewportSize({ width: 390, height: 844 })
  await panel.scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'mobile-evidence.png'), fullPage: true, animations: 'disabled' })
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false)
  await page.reload()
  await page.getByLabel('切换作品', { exact: true }).selectOption(first.id)
  await page.getByRole('button', { name: '记忆资料', exact: true }).click()
  await panel.getByText(/有效来源已索引 1\/1/).waitFor()
  assert.equal(modelCalls, 2)
  assert.deepEqual(errors, [])
  writeFileSync(path.join(evidence, 'result.json'), JSON.stringify({ passed: true, model_calls: modelCalls, errors, tested: ['index', 'evidence', 'candidate-edit-select-confirm', 'holder', 'time', 'project-race', 'rewrite', 'mobile', 'reload'] }, null, 2))
  console.log('PASS long memory: index, evidence, confirmation, role/time, delayed cross-project response, rewrite, mobile, reload')
} catch (error) {
  if (debugPage) {
    writeFileSync(path.join(evidence, 'failure.txt'), await debugPage.locator('body').innerText())
    await debugPage.screenshot({ path: path.join(evidence, 'failure.png'), fullPage: true })
  }
  throw error
} finally {
  if (browser) await browser.close()
  child.kill()
  upstream.closeAllConnections(); upstream.close()
  await delay(300)
  rmSync(temp, { recursive: true, force: true })
}
