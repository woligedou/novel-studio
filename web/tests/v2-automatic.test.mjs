// Isolated backend and local upstream. No production files, routes or paid calls.
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'
import { answerMemoryTools } from './memory-tools-fixture.mjs'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
assert(executablePath)
const temp = mkdtempSync(path.join(root, '.nstest-automatic-'))
const evidence = path.join(root, 'web/artifacts/automatic')
mkdirSync(evidence, { recursive: true })
const nodes = ['skeleton', 'action', 'scene', 'rhetoric', 'voice', 'actor', 'judge', 'final']
const text = '七娘只允借宿一夜，不交钥匙。'
const issue = { location: '借宿条件', evidence: '不交钥匙', problem: '需作者确定借宿条件', severity: 'major', options: [
  { id: 'keep', label: '保留条件', change: '保留钥匙', impact: '结果不变' },
  { id: 'explain', label: '补充交涉', change: '增加解释', impact: '篇幅增加' },
] }
const calls = []
let wireCalls = 0
let failNext = false, majorReview = false, slow = false, blockFinal = false
const upstream = createServer(async (req, res) => {
  let raw = ''; for await (const chunk of req) raw += chunk
  const body = JSON.parse(raw)
  wireCalls++
  if (answerMemoryTools(body, res)) return
  const node = body.model.replace('fixture-', '')
  calls.push({ node, body })
  await delay(slow ? 1800 : 90)
  if (failNext) { failNext = false; res.writeHead(503, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ error: 'controlled failure' })); return }
  let content = node + '：' + text
  if (node === 'scene') content = JSON.stringify({ content, dialogue_notes: [] })
  if (node === 'actor' || node === 'judge') content = JSON.stringify({ summary: majorReview ? '待作者裁决' : '无重大问题', issues: node === 'judge' && majorReview ? [issue] : [] })
  if (node === 'final') {
    const prompt = body.messages[1].content
    const serialized = prompt.split('【作者对裁判问题的决定】\n\n')[1]?.split('\n\n【本节点职责】')[0]
    const decisions = serialized?.startsWith('[') ? JSON.parse(serialized) : []
    content = JSON.stringify({ content: text, checks: ['continuity', 'events', 'constraints', 'knowledge', 'style'].map((item) => ({ item, status: 'checked', note: '受控核对', evidence: '七娘只允借宿一夜/不交钥匙。' })), decision_coverage: decisions.map(({ decision }) => ({ decision_id: decision.id, evidence: '不交钥匙' })) })
    if (blockFinal) { blockFinal = false; content = '【协作阻塞】候选路线待确认，请明确只借一夜，不交钥匙。' }
  }
  res.writeHead(200, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ choices: [{ message: { content } }], usage: { total_tokens: 12 } }))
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
  const boot = await api('/bootstrap')
  const pid = boot.active_project_id
  const project = await api(`/projects/${pid}`)
  const cid = project.chapters[0].id
  const base = `/v2/projects/${pid}/chapters/${cid}`
  const wf = () => api(base + '/workflow')
  const add = async (node, content) => { const data = await wf(); return api(base + '/artifacts', 'POST', { node_id: node, content, expected_revision: data.revision }) }
  const provider = (await api('/v2/providers', 'POST', { name: '自动运行隔离夹具', mode: 'remote', protocol: 'openai-chat', base_url: `http://127.0.0.1:${upstream.address().port}/v1`, api_key: 'local-auto-fixture' })).provider
  await api('/v2/routes', 'PUT', { routes: Object.fromEntries(nodes.map((node) => [node, { provider_id: provider.id, model: 'fixture-' + node }])) })
  for (const node of nodes.slice(0, 3)) await add(node, node + '：' + text)
  await add('scene', '最新场景第二版：' + text)
  let data = await wf()
  await api(base + '/workflow', 'PUT', { expected_revision: data.revision, settings: { max_calls: 6 } })
  const originals = (await wf()).artifacts
  const beforeChapter = (await api(`/projects/${pid}/chapters/${cid}`)).chapter
  browser = await chromium.launch({ executablePath, headless: true })
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } })
  const page = await context.newPage()
  const errors = []; page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(startup.url + '?view=canvas')
  const button = page.getByRole('button', { name: '全自动启动', exact: true })
  const status = page.getByLabel('全自动接续状态', { exact: true })
  await status.getByText('接续场景稿 r2 · 下一步：修辞稿', { exact: true }).waitFor()
  assert.equal(await page.getByLabel('选择稿位', { exact: true }).inputValue(), 'skeleton')
  await page.locator('#v2-output').fill('未保存的修改')
  assert(await button.isDisabled())
  await page.locator('#v2-output').fill(originals[0].content)
  await page.screenshot({ path: path.join(evidence, 'auto-start-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: path.join(evidence, 'auto-start-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  await page.setViewportSize({ width: 1600, height: 1000 })
  await button.click()
  const waitDone = async (basePath = base) => {
    for (let i = 0; i < 250; i++) {
      const result = await api(basePath + '/workflow')
      const run = result.runs.at(-1)
      if (run && run.status !== 'running') return { data: result, run }
      await delay(100)
    }
    throw new Error('Automatic run timeout')
  }
  let done = await waitDone()
  assert.equal(done.run.node_id, 'rhetoric')
  assert.equal(done.run.status, 'paused')
  assert.equal(done.run.current_node, 'judge')
  assert.equal(done.run.calls, 6)
  assert.equal(wireCalls, 6)
  assert.deepEqual(calls.map((call) => call.node), ['rhetoric', 'voice', 'actor'])
  assert(calls[0].body.messages[1].content.includes('最新场景第二版'))
  assert.deepEqual(done.data.artifacts.slice(0, originals.length), originals)
  await status.getByText('接续声线稿 r1 · 下一步：裁判', { exact: true }).waitFor()
  await page.reload()
  await status.getByText('接续声线稿 r1 · 下一步：裁判', { exact: true }).waitFor()
  await button.click()
  done = await waitDone()
  assert.equal(done.run.status, 'completed')
  assert.equal(done.run.calls, 4)
  assert.deepEqual(calls.map((call) => call.node), ['rhetoric', 'voice', 'actor', 'judge', 'final'])
  await status.getByText('最新有效定稿已完成', { exact: true }).waitFor()
  assert(await button.isDisabled())
  assert.deepEqual((await api(`/projects/${pid}/chapters/${cid}`)).chapter, beforeChapter)

  // Upstream edits invalidate the tail; a failed first attempt resumes the same stage.
  await add('action', '作者修订演进：' + text)
  data = await wf()
  await api(base + '/workflow', 'PUT', { expected_revision: data.revision, settings: { max_calls: 16 } })
  await page.reload()
  await status.getByText('接续演进稿 r2 · 下一步：场景稿', { exact: true }).waitFor()
  failNext = true
  await button.click()
  done = await waitDone()
  assert.equal(done.run.status, 'failed')
  const previousCalls = calls.length
  majorReview = true
  await page.reload()
  await status.getByText('接续演进稿 r2 · 下一步：场景稿', { exact: true }).waitFor()
  await button.click()
  done = await waitDone()
  assert.equal(done.run.status, 'paused')
  assert.equal(done.run.current_node, 'final')
  assert.deepEqual(calls.slice(previousCalls).map((call) => call.node), ['scene', 'rhetoric', 'voice', 'actor', 'judge'])
  await status.getByText('待作者处理裁判问题', { exact: true }).waitFor()
  assert(await button.isDisabled())
  await page.getByRole('button', { name: '处理裁判问题', exact: true }).click()
  assert.equal(await page.getByLabel('选择稿位', { exact: true }).inputValue(), 'judge')
  const judge = done.data.artifacts.filter((item) => item.node_id === 'judge').at(-1)
  await api(base + '/decisions', 'POST', { artifact_id: judge.id, reason: '保持条件', issue_choices: [{ issue_index: 0, choice: 'keep', reason: '保持条件' }] })
  majorReview = false
  await page.reload()
  await status.getByText('接续声线稿 r2 · 下一步：正文定稿', { exact: true }).waitFor()
  const beforeFinal = calls.length
  await button.click()
  done = await waitDone()
  assert.equal(done.run.status, 'completed')
  assert.deepEqual(calls.slice(beforeFinal).map((call) => call.node), ['final'])

  // A collaboration block exposes its explanation and retries only the failed node.
  await add('voice', '新版声线：' + text)
  await page.reload()
  await status.getByText('接续声线稿 r3 · 下一步：演员', { exact: true }).waitFor()
  blockFinal = true
  await button.click()
  done = await waitDone()
  assert.equal(done.run.status, 'paused')
  assert(done.run.error.startsWith('DRAFT_BLOCKED:'))
  await status.getByText('接续声线稿 r3 · 下一步：正文定稿', { exact: true }).waitFor()
  await page.reload()
  const recovery = page.getByLabel('运行问题与重试', { exact: true })
  await recovery.getByText('【协作阻塞】候选路线待确认，请明确只借一夜，不交钥匙。', { exact: true }).waitFor()
  const retry = page.getByRole('button', { name: '重试正文定稿', exact: true })
  assert(await retry.isEnabled())
  assert.equal(await page.getByLabel('选择稿位', { exact: true }).inputValue(), 'skeleton')
  await page.locator('#v2-output').fill('未保存的骨架改动')
  assert(await retry.isDisabled())
  await page.locator('#v2-output').fill(done.data.artifacts.filter((item) => item.node_id === 'skeleton').at(-1).content)
  const retryText = '本次按现有路线写，只借一夜，不交钥匙。'
  await page.getByLabel('本次补充决定（可选）', { exact: true }).fill(retryText)
  assert(await button.isDisabled(), 'supplement must not be silently lost to automatic start')
  await page.screenshot({ path: path.join(evidence, 'final-recovery-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await recovery.scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'final-recovery-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  await page.setViewportSize({ width: 1600, height: 1000 })
  const beforeRetry = calls.length, savedArtifacts = done.data.artifacts, savedSettings = done.data.settings
  await retry.click()
  done = await waitDone()
  assert.equal(done.run.status, 'completed')
  assert.equal(done.run.node_id, 'final')
  assert.equal(done.run.sequence, false)
  assert.equal(done.run.instruction, retryText)
  assert.deepEqual(calls.slice(beforeRetry).map((call) => call.node), ['final'])
  assert(calls.at(-1).body.messages[1].content.includes(retryText))
  assert.deepEqual(done.data.settings, savedSettings)
  assert.deepEqual(done.data.artifacts.slice(0, savedArtifacts.length), savedArtifacts)
  await status.getByText('最新有效定稿已完成', { exact: true }).waitFor()
  assert.equal(await page.getByLabel('运行问题与重试', { exact: true }).count(), 0)

  // Cancellation does not publish the in-flight node or start another request.
  await add('skeleton', '作者新骨架：' + text)
  await page.reload()
  await status.getByText('接续骨架稿 r2 · 下一步：演进稿', { exact: true }).waitFor()
  slow = true
  const beforeCancel = calls.length, wireBeforeCancel = wireCalls
  await button.click()
  for (let i = 0; i < 40 && calls.length === beforeCancel; i++) await delay(50)
  assert.equal(calls.length, beforeCancel + 1)
  assert.equal(wireCalls, wireBeforeCancel + 2, 'Cancellation stops before another memory or draft request')
  assert(await button.isDisabled())
  await page.getByRole('button', { name: '停止运行', exact: true }).click()
  done = await waitDone(); slow = false
  assert.equal(done.run.status, 'cancelled')
  assert.equal(calls.length, beforeCancel + 1)
  assert.equal(wireCalls, wireBeforeCancel + 2, 'Cancelled draft cannot trigger any subsequent request')

  // A different chapter with no outputs starts at skeleton and ignores skeleton pause.
  await page.getByRole('button', { name: /^第2章 / }).click()
  await status.getByText('尚无有效稿件 · 从骨架稿开始', { exact: true }).waitFor()
  const secondBase = `/v2/projects/${pid}/chapters/${project.chapters[1].id}`
  const secondWorkflow = await api(secondBase + '/workflow')
  // 字符分页后短人物同页返回；明确加入适用规则，保留真实全文续读与24次计费断言。
  const requiredRule = (await api(`/v2/projects/${pid}/agent-memory/rules`, 'POST', {
    title: '自动接续全文核对', content: '只允借宿一夜，不交钥匙；每个岗位均须实际阅读本规则。',
  })).entries[0]
  await api(secondBase + '/workflow', 'PUT', { expected_revision: secondWorkflow.revision, settings: { max_calls: 24 } })
  const beforeEmpty = calls.length
  await button.click()
  await page.reload()
  await page.getByRole('button', { name: /^第2章 / }).click()
  done = await waitDone(secondBase)
  assert.equal(done.run.status, 'completed', JSON.stringify(done.run))
  assert.equal(done.run.calls, 24)
  const memoryLogs = (await api(`/v2/logs?project_id=${pid}&chapter_id=${project.chapters[1].id}&run_id=${done.run.id}&observation_only=1`)).logs
  const audits = memoryLogs.map(log => log.observation?.memory_audit).filter(Boolean)
  assert.equal(audits.length, nodes.length)
  for (const audit of audits) {
    assert.equal(audit.status, 'ready')
    assert.deepEqual(audit.read_rule_ids, [requiredRule.id])
    assert.deepEqual(audit.missing, [])
    assert.deepEqual(audit.unread_characters, [])
  }
  assert.equal(done.data.settings.pause_after_skeleton, true)
  assert.deepEqual(calls.slice(beforeEmpty).map((call) => call.node), nodes)
  await status.getByText('最新有效定稿已完成', { exact: true }).waitFor()
  // Recreate an old validator rejection in the isolated database, retaining its exact response.
  const oldRun = done.run.id
  const oldFinal = done.data.artifacts.find((item) => item.node_id === 'final')
  assert(oldFinal.review.checks.every((item) => item.evidence_quotes.length === 2))
  const legacy = spawnSync(python, ['-X', 'utf8', '-c', `
import json,sqlite3,sys
from pathlib import Path
directory=Path(sys.argv[1]).resolve()
assert directory.name.startswith('.nstest-automatic-')
with sqlite3.connect(directory/'novel_studio.db') as db:
    rid=sys.argv[2]
    row=db.execute('SELECT calls FROM v2_runs WHERE id=?',(rid,)).fetchone()
    calls=json.loads(row[0]); call=calls[-1]
    assert call['node_id']=='final'
    error='INCOMPLETE_FINAL: legacy contiguous-evidence validator'
    db.execute('DELETE FROM v2_artifacts WHERE id=? AND run_id=?',(call['artifact_id'],rid))
    db.execute("UPDATE v2_logs SET status='failed',error=?,artifact_id=NULL WHERE id=?",(error,call['log_id']))
    call.update(status='failed',artifact_id=None)
    db.execute("UPDATE v2_runs SET status='failed',error=?,calls=? WHERE id=?",(error,json.dumps(calls),rid))
`, temp, oldRun], { cwd: root, windowsHide: true, encoding: 'utf8' })
  assert.equal(legacy.status, 0, legacy.stderr)
  await page.reload()
  await page.getByRole('button', { name: /^第2章 / }).click()
  const restore = page.getByRole('button', { name: '校验并恢复已生成正文', exact: true })
  await restore.waitFor()
  await page.getByLabel('本次补充决定（可选）', { exact: true }).fill('新决定须重试，不可套入旧输出')
  assert(await restore.isDisabled())
  await page.getByLabel('本次补充决定（可选）', { exact: true }).fill('')
  const callCount = calls.length
  await restore.click()
  await status.getByText('最新有效定稿已完成', { exact: true }).waitFor()
  const recovered = await api(secondBase + '/workflow')
  assert.equal(calls.length, callCount, 'recovery must not invoke any model')
  assert.equal(recovered.runs.at(-1).calls, 0)
  assert.equal(recovered.runs.find((item) => item.id === oldRun).status, 'failed')
  const restoredFinal = recovered.artifacts.find((item) => item.node_id === 'final')
  assert.equal(restoredFinal.content, text)
  assert.equal(restoredFinal.review.recovery.source_run_id, oldRun)
  assert.equal(await page.locator('#v2-output').inputValue(), text)
  await page.getByLabel('定稿核对记录', { exact: true }).locator('summary').click()
  assert.equal(await page.getByLabel('定稿核对记录', { exact: true }).locator('blockquote').count(), 10)
  await page.screenshot({ path: path.join(evidence, 'final-evidence-restored-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByLabel('定稿核对记录', { exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'final-evidence-restored-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  assert.deepEqual(errors, [])
  console.log('PASS automatic UI: latest scene, unchanged predecessors, budget resume, completion guard, failures, author gate, final block and scoped retry, cancel, empty chapter, local final recovery, exact multi-excerpts, desktop/mobile')
} finally {
  await browser?.close()
  child.kill()
  upstream.closeAllConnections?.(); upstream.close()
  for (let i = 0; i < 20 && child.exitCode === null; i++) await delay(100)
  rmSync(temp, { recursive: true, force: true })
}
