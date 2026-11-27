// Independent acceptance: real backend + browser + controlled local upstream.
// Fixtures test dataflow, not literary quality. Never reads production credentials/data.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync, readFileSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'
import { answerMemoryTools } from './memory-tools-fixture.mjs'

const root = path.resolve(process.cwd(), '..')
const python = process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe'
const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(existsSync)
assert(executablePath)
const temp = mkdtempSync(path.join(root, '.nstest-v02-ui-'))
const evidence = path.join(root, 'web/artifacts/v02')
mkdirSync(evidence, { recursive: true })
const names = ['skeleton', 'action', 'scene', 'rhetoric', 'voice', 'actor', 'judge', 'final']
const prose = [
  '【骨架】目的：陈照以修瓦换一夜借宿。\n阻力：七娘防备陌生人。\n行动：先补檐角漏处，再提出只住柴房。\n结果：七娘允他住一夜，不交钥匙。\n未定：翌日去留。',
  '场次：S1｜檐下至门口｜对应骨架：修瓦与一夜借宿\n开场状态：陈照在梯上，七娘守在门内，钥匙由七娘保管。\n本场任务：修瓦完成，借宿成立。\n必须继承：只住一夜，不交钥匙（来源：骨架“结果”）。\n表现建议：试探时可留停顿，具体手势可调整。\n\nA1｜对应骨架：修瓦\n承接：檐角漏雨。\n触发与目标：陈照以修瓦换借宿。\n动作：推瓦归槽，试水三回。\n反应：水沿槽流向檐外，灶台不再被淋。\n调整：陈照下梯，提出只住柴房。\n结果与衔接：修瓦完成，进入借宿交涉。\n知情变化：七娘确认漏处修好。\n关键调度：陈照从梯上回到檐下，隔门槛说话；七娘仍持钥匙。\n\nA2｜对应骨架：一夜借宿\n承接：陈照提出借宿。\n触发与目标：七娘需保留戒心。\n动作：七娘确认来意，限定只住柴房一夜。\n反应：陈照接受条件。\n调整：七娘保管钥匙。\n结果与衔接：七娘允他住一夜，不交钥匙，章末停在借宿成立。\n知情变化：陈照知道借宿边界。\n信息边界：读者可见收钥匙动作；七娘未透露的顾虑不能写成陈照已知。',
  '水沿瓦槽流向檐外，没有再溅上灶台。陈照伏着梯沿，把冻麻的手指拢进袖口。门槛里的妇人没让开，灯光只照着她脚边一双旧鞋。\n“住一宿？”她问。',
  '檐水顺槽落下，灶台终于干了。陈照收起梯子，把冻麻的指尖藏进袖口。七娘站在门里，灯光照着她鞋边的泥。\n“只住一夜。”他说。',
  '“柴房有耗子。”七娘没接他的谢字。\n陈照把梯子靠回墙根：“那就劳烦它们让半宿。”\n她看了看那道不漏的檐，往身后偏了偏头：“天亮走。门别碰。”',
]
const actor = { summary: '测试演员：指出一处可修订的试探', issues: [{ character: '七娘', location: '门槛处', evidence: '“天亮走。门别碰。”', problem: '可补充防备动作', suggestion: '把钥匙收回袖口，让防备落实为动作。' }] }
const judge = { summary: '测试裁判：需作者决定怎样保留戒心', issues: [{ location: '借宿同意处', evidence: '“天亮走。门别碰。”', problem: '允住前的防备仍可加强', severity: 'major', options: [{ id: 'key', label: '保留借宿并收起钥匙', change: '补一个收钥匙的动作', impact: '保持结局与角色戒心' }, { id: 'refuse', label: '先拒绝，再有条件允许', change: '增加一轮交涉', impact: '场景变长，需检查章内节奏' }] }] }
judge.issues.unshift({ location: '檐下', evidence: '那道不漏的檐', problem: '可选的措辞调整', severity: 'minor', options: [] })
judge.issues.push({ location: '梯子处', evidence: '陈照把梯子靠回墙根', problem: '需要明确梯子的归属与交还', severity: '严重', options: [{ id: 'return', label: '把借用的梯子交还原处', change: '补一句七娘确认梯子归位', impact: '不改变借宿结局' }, { id: 'explain', label: '说明已归还', change: '七娘确认梯子靠回原处', impact: '保持场景顺序' }] })
const finalText = '七娘把钥匙拢回袖中，朝柴房偏了偏头。\n“天亮走。门别碰。”\n陈照应了，先去收墙根那架梯子。灶台上已经没有新的水点。\n她看着他的背影，没有再说柴房里有耗子。'
const outputs = Object.fromEntries(names.map((n, i) => [n, i < 5 ? prose[i] : n === 'actor' ? JSON.stringify(actor) : n === 'judge' ? JSON.stringify(judge) : finalText]))
const dialogueNote = { id: 'D1', anchor: '“住一宿？”她问。', speaker: '七娘', addressee: '陈照', intent: '确认借宿期限，试探是否另有要求', subtext: '仍在防备陌生人', knowledge_boundary: '七娘只确认修瓦结果；读者此时不知道她未透露的顾虑', delivery: '可平静反问，不必加手势', source: 'A2：确认来意，限定一夜' }
outputs.scene = JSON.stringify({ content: prose[2], dialogue_notes: [dialogueNote] })
// 归属以增量交接，正文必须逐字保留；场景旧锚点不能让声线恢复旧台词。
outputs.voice = JSON.stringify({ content: prose[4], dialogue_updates: [
  { anchor: '“柴房有耗子。”', speaker: '七娘', channel: 'speech', status: 'attributed' },
  { anchor: '“那就劳烦它们让半宿。”', speaker: '陈照', channel: 'speech', status: 'attributed' },
  { anchor: '“天亮走。门别碰。”', speaker: '七娘', channel: 'speech', status: 'attributed' },
] })
let failNext = false, slow = false, malformedJudge = false, incompleteFinal = false, askScene = true
const requests = []
const upstream = createServer(async (req, res) => {
  if (req.method === 'GET' && req.url === '/v1/models') { res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ data: [{ id: 'controlled-local-model' }] })); return }
  let raw = ''; for await (const chunk of req) raw += chunk
  const body = JSON.parse(raw)
  if (answerMemoryTools(body, res)) return
  const sys = body.messages[0].content
  const node = sys.startsWith('【上位答疑】') ? 'answer' : sys.includes('样本助手') ? 'sample' : sys.includes('结构编辑') ? 'skeleton' : sys.includes('演进编辑') ? 'action' : sys.includes('场景作者') ? 'scene' : sys.includes('修辞编辑') ? 'rhetoric' : sys.includes('声线编辑') ? 'voice' : sys.includes('角色模拟演员') ? 'actor' : sys.includes('独立裁判') ? 'judge' : sys.includes('定稿编辑') ? 'final' : 'test'
  requests.push({ node, body })
  await delay(slow ? 1300 : 100)
  const failed = failNext; failNext = false
  let consultationOutput = ''
  if (node === 'scene' && askScene) {
    askScene = false
    const id = body.messages[1].content.match(/节点 skeleton · 版本 \d+ · artifact (\S+)/)[1]
    consultationOutput = '【向上提问】' + JSON.stringify({ kind: 'upstream_question', target: 'skeleton', artifact_id: id, question: '借宿是否可以交出钥匙？', reason: '确认借宿条件的权限边界。', evidence: '七娘允他住一夜，不交钥匙。' })
  }
  if (node === 'answer') consultationOutput = JSON.stringify({ status: 'answered', answer: '只允一夜；钥匙由七娘保管，不得改写为交给陈照。', evidence: '七娘允他住一夜，不交钥匙。' })
  let finalOutput = ''
  if (node === 'final') {
    const prompt = body.messages[1].content
    const decisions = JSON.parse(prompt.split('【作者对裁判问题的决定】\n\n')[1].split('\n\n【本节点职责】')[0])
    finalOutput = JSON.stringify({ content: finalText, checks: ['continuity', 'events', 'constraints', 'knowledge', 'style'].map((item) => ({ item, status: 'checked', note: '受控测试核对记录', evidence: '七娘把钥匙拢回袖中' })), decision_coverage: incompleteFinal ? [] : decisions.map(({ decision }) => ({ decision_id: decision.id, evidence: decision.choice === 'return' ? '先去收墙根那架梯子' : '七娘把钥匙拢回袖中' })), dialogue_updates: [{ anchor: '“天亮走。门别碰。”', speaker: '七娘', channel: 'speech', status: 'attributed' }] })
  }
  res.writeHead(failed ? 504 : 200, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify(failed ? { error: 'controlled timeout' } : { model: 'controlled-local-model', choices: [{ message: { content: consultationOutput || (node === 'sample' ? `候选样本 ${requests.length}：陈照靠稳梯子，七娘先看干燥的灶台，再朝柴房偏了偏头。` : node === 'final' ? finalOutput : node === 'judge' && malformedJudge ? '无效裁判结果' : outputs[node] || '连接测试正常') } }], usage: { prompt_tokens: 11, completion_tokens: 22, total_tokens: 33 } }))
})
const child = spawn(python, ['run_backend.py', '--port', '0', '--data-dir', temp, '--web-dist', process.env.WEB_DIST || path.join(root, 'web/dist'), '--log-level', 'WARN'], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
let browser, startup
const diagnostics = []
child.stderr.on('data', (buf) => diagnostics.push(buf.toString()))
try {
  startup = await new Promise((resolve, reject) => {
    let stdout = ''; const timer = setTimeout(() => reject(new Error('Backend startup timeout')), 20000)
    child.on('error', reject); child.on('exit', (code) => reject(new Error(`Backend exit ${code}\n${diagnostics.join('')}`)))
    child.stdout.on('data', (buf) => { stdout += buf; const line = stdout.split(/\r?\n/).find((v) => v.startsWith('{') && v.endsWith('}')); if (line) { clearTimeout(timer); resolve(JSON.parse(line)) } })
  })
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const request = async (suffix, method = 'GET', body) => {
    const response = await fetch(startup.url + '/api' + suffix, { method, headers: { 'Content-Type': 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json()
    if (!response.ok) throw new Error(`${response.status} ${suffix} ${JSON.stringify(data)}`)
    return data
  }
  const boot = await request('/bootstrap')
  const pid = boot.active_project_id
  const project = await request(`/projects/${pid}`)
  const cid = project.chapters[0].id
  const chapterBefore = (await request(`/projects/${pid}/chapters/${cid}`)).chapter
  const base = `/v2/projects/${pid}/chapters/${cid}`
  const wf = () => request(base + '/workflow')
  const waitRun = async (rid) => {
    for (let i = 0; i < 200; i++) { const data = await wf(); const run = data.runs.find((r) => r.id === rid); if (run && run.status !== 'running') return { data, run }; await delay(100) }
    throw new Error('Run did not finish')
  }
  browser = await chromium.launch({ executablePath, headless: true })
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } })
  const page = await context.newPage()
  const selectFixtureChapter = async () => {
    // 保存把第一章变为草稿；重新打开项目原本会优先选已签收章节，测试应明确回到目标章。
    await page.getByRole('list', { name: '章节列表', exact: true }).getByRole('button', { name: /^第1章 / }).click()
    await page.getByTestId('node-skeleton').locator('.v2-node-meta').filter({ hasText: /^r\d+ · / }).waitFor()
  }
  const errors = []; page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(startup.url + '?view=canvas')
  await page.getByRole('main', { name: '六阶成文画布' }).waitFor()
  await page.getByRole('combobox', { name: '切换作品' }).waitFor()
  const packageVersion = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version
  assert.equal((await request('/v2/health')).version, packageVersion)
  assert.equal((await request('/health')).version, '0.1.0', '旧接口继续兼容')
  await page.getByRole('button', { name: '模型设置', exact: true }).click()
  await page.getByLabel('名称', { exact: true }).fill('隔离验收上游')
  await page.getByLabel('Base URL', { exact: true }).fill(`http://127.0.0.1:${upstream.address().port}/v1`)
  await page.getByLabel('API Key', { exact: true }).fill('local-v02-acceptance-secret')
  await page.getByRole('button', { name: '保存接入', exact: true }).click()
  await page.getByRole('button', { name: '获取上游模型', exact: true }).click()
  await page.getByText('获取到 1 个模型。', { exact: false }).waitFor()
  await page.getByRole('button', { name: '真实调用测试', exact: true }).click()
  await page.getByText('调用成功', { exact: false }).waitFor()
  const provider = (await request('/v2/providers')).providers[0]
  assert(!JSON.stringify(provider).includes('local-v02-acceptance-secret'))
  for (const [i, name] of ['骨架稿', '演进稿', '场景稿', '修辞稿', '声线稿', '正文定稿', '演员', '裁判'].entries()) {
    await page.getByLabel(name + '接入', { exact: true }).selectOption(provider.id)
    await page.locator(`#route-model-${['skeleton', 'action', 'scene', 'rhetoric', 'voice', 'final', 'actor', 'judge'][i]}`).selectOption('controlled-local-model')
  }
  await page.locator('#route-model-judge').selectOption('')
  await page.getByRole('button', { name: '保存模型分配', exact: true }).click()
  await page.getByText('以下分配尚未填完整：裁判。', { exact: false }).waitFor()
  await page.locator('#route-model-judge').selectOption('controlled-local-model')
  await page.getByRole('button', { name: '保存模型分配', exact: true }).click()
  await page.getByText('稿位模型分配已保存。', { exact: true }).waitFor()
  await page.screenshot({ path: path.join(evidence, 'models-desktop.png') })
  await page.getByRole('navigation', { name: '工作台视图' }).first().getByRole('button', { name: '六阶画布', exact: true }).click()
  await page.getByRole('button', { name: '创作约束与样本', exact: true }).click()
  const settingsDialog = page.getByRole('dialog', { name: '创作约束与样本', exact: true })
  await settingsDialog.getByLabel('模型上下文窗口（token）', { exact: true }).fill('200000')
  await settingsDialog.getByLabel('单次输出上限（token）', { exact: true }).fill('4096')
  await settingsDialog.getByLabel('单次运行调用预算（含答疑）', { exact: true }).fill('16')
  await settingsDialog.getByRole('button', { name: '保存创作约束', exact: true }).click()
  await settingsDialog.waitFor({ state: 'hidden' })
  assert.equal((await wf()).settings.max_output_tokens, 4096)
  assert.equal((await wf()).settings.context_window_tokens, 200000)
  await page.getByRole('button', { name: '从此运行后续', exact: true }).click()
  await page.waitForFunction(() => document.querySelector('#v2-output')?.value.startsWith('【骨架】'))
  let data = await wf()
  const skeletonRun = data.runs.at(-1)
  await waitRun(skeletonRun.id)
  assert.equal((await wf()).artifacts.length, 1)
  assert.equal((await wf()).runs.at(-1).status, 'paused')
  await page.getByLabel('选择稿位', { exact: true }).selectOption('action')
  const pendingInputs = page.getByLabel('本次运行的输入稿', { exact: true })
  await pendingInputs.waitFor()
  assert.equal(await page.getByRole('tab', { name: '输入稿', exact: true }).getAttribute('aria-selected'), 'true')
  assert.equal(await pendingInputs.locator('[data-input-artifact] pre').innerText(), prose[0])
  data = await wf()
  assert.deepEqual(data.input_handoffs.action.artifact_ids, [data.artifacts[0].id])
  assert.equal(data.input_handoffs.action.ready, true)
  assert.equal(data.artifacts.some((a) => a.node_id === 'action'), false, 'input is available before action output exists')
  await page.screenshot({ path: path.join(evidence, 'skeleton-to-action-input-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await pendingInputs.scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'skeleton-to-action-input-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  await page.setViewportSize({ width: 1600, height: 1000 })
  await page.getByRole('button', { name: '从此运行后续', exact: true }).click()
  await page.waitForFunction(() => document.querySelectorAll('.v2-node-meta').length > 0)
  for (let i = 0; i < 100; i++) { data = await wf(); if (data.runs.at(-1)?.status !== 'running' && data.artifacts.some((a) => a.node_id === 'judge')) break; await delay(150) }
  assert(data.artifacts.some((a) => a.node_id === 'judge'))
  assert(!data.artifacts.some((a) => a.node_id === 'final'), 'major decision must stop final')
  assert.equal(data.runs.at(-1).calls, 16, 'Memory rounds, question, answer and continuation count toward the budget')
  assert.equal(data.runs.at(-1).status, 'paused', 'budget stops before final')
  assert.equal(data.artifacts.filter((a) => a.node_id === 'skeleton').length, 1, 'answer must not rewrite upper draft')
  const sceneArtifact = data.artifacts.find((a) => a.node_id === 'scene')
  assert.equal(sceneArtifact.review.consultations.length, 1)
  assert.equal(sceneArtifact.content, prose[2])
  assert.equal(sceneArtifact.review.dialogue_notes[0].intent, dialogueNote.intent)
  const rhetoricArtifact = data.artifacts.find((a) => a.node_id === 'rhetoric')
  assert.equal(rhetoricArtifact.review.dialogue_source.artifact_id, sceneArtifact.id)
  assert.equal(rhetoricArtifact.review.dialogue_notes[0].anchor_status, 'context_required')
  assert.equal(data.artifacts.find((a) => a.node_id === 'voice').review.attribution.coverage.reviewed, 3)
  assert.equal(data.artifacts.find((a) => a.node_id === 'voice').content, prose[4])
  for (const node of ['rhetoric', 'voice']) {
    const prompt = requests.find((r) => r.node === node).body.messages[1].content
    assert(prompt.includes(dialogueNote.intent) && prompt.includes(dialogueNote.knowledge_boundary))
  }
  assert(requests.find((r) => r.node === 'voice').body.messages[1].content.includes('"anchor_status": "context_required"'))
  assert.equal(data.artifacts.find((a) => a.node_id === 'action').content, prose[1])
  const actionRequest = requests.find((r) => r.node === 'action')
  assert.equal(actionRequest.body.max_tokens, 4096)
  assert(actionRequest.body.messages[0].content.includes('只输出动作链'))
  assert(actionRequest.body.messages[0].content.includes('导演工作台本'))
  assert(actionRequest.body.messages[0].content.includes('本层非必要手势、走位和停顿不得升级成必须继承'))
  const sceneRequests = requests.filter((r) => r.node === 'scene')
  assert(sceneRequests.every((r) => r.body.messages[1].content.includes(prose[1])))
  assert(sceneRequests.every((r) => r.body.messages[1].content.includes('动作链依据：action')))
  await page.getByTestId('node-judge').getByText(/^r1 · /).waitFor()
  await page.getByRole('button', { name: '模型思考', exact: true }).click()
  const observationWindow = page.getByRole('dialog', { name: '模型思考', exact: true })
  await observationWindow.getByLabel('运行实际用量', { exact: true }).filter({ hasText: '16/16' }).waitFor()
  await observationWindow.getByLabel('上下文预算估算', { exact: true }).filter({ hasText: '估算不是实际账单' }).waitFor()
  await observationWindow.getByRole('navigation', { name: '模型调用记录', exact: true }).getByText('答疑后续写 · 已完成', { exact: true }).waitFor()
  await observationWindow.getByRole('navigation', { name: '模型调用记录', exact: true }).getByText('向上提问 · 已完成', { exact: true }).waitFor()
  await observationWindow.getByRole('navigation', { name: '模型调用记录', exact: true }).getByText('上位答复 · 已完成', { exact: true }).waitFor()
  assert.equal(await observationWindow.getByRole('navigation', { name: '模型调用记录', exact: true }).getByRole('button').count(), 17, '16 actual requests plus follow-current control')
  await observationWindow.getByRole('button', { name: '关闭窗口', exact: true }).click()
  await page.getByLabel('选择稿位', { exact: true }).selectOption('scene')
  const notesPanel = page.getByLabel('对白批注', { exact: true })
  await notesPanel.locator('summary').click()
  await notesPanel.getByText(dialogueNote.intent, { exact: false }).waitFor()
  assert.equal(await page.locator('#v2-output').inputValue(), prose[2], 'metadata never enters the prose editor')
  await notesPanel.getByRole('button', { name: '定位原句', exact: true }).click()
  assert.equal(await page.locator('#v2-output').evaluate((element) => element.value.slice(element.selectionStart, element.selectionEnd)), dialogueNote.anchor)
  await notesPanel.scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'scene-dialogue-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await notesPanel.scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'scene-dialogue-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  await page.setViewportSize({ width: 1600, height: 1000 })
  await page.getByLabel('选择稿位', { exact: true }).selectOption('rhetoric')
  // The component can retain its disclosure state between nodes; open only if closed.
  if (!(await notesPanel.evaluate((element) => element.open))) await notesPanel.locator('summary').click()
  await notesPanel.getByText('原句已变化或不唯一，需按语境定位。', { exact: true }).waitFor()
  assert.equal(await notesPanel.getByRole('button', { name: '定位原句', exact: true }).count(), 0)
  await page.getByLabel('选择稿位', { exact: true }).selectOption('voice')
  await page.getByRole('tab', { name: '输入稿', exact: true }).click()
  const sceneInput = page.locator(`[data-input-artifact="${sceneArtifact.id}"]`)
  await sceneInput.getByLabel('对白批注', { exact: true }).locator('summary').click()
  await sceneInput.getByText(dialogueNote.knowledge_boundary, { exact: false }).waitFor()
  await page.getByLabel('选择稿位', { exact: true }).selectOption('scene')
  await page.getByLabel('稿件采用的上位答疑', { exact: true }).locator('summary').click()
  await page.getByLabel('稿件采用的上位答疑', { exact: true }).getByText('只允一夜；钥匙由七娘保管，不得改写为交给陈照。', { exact: true }).waitFor()
  await page.screenshot({ path: path.join(evidence, 'hierarchy-consultation-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByLabel('稿件采用的上位答疑', { exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'hierarchy-consultation-mobile.png') })
  await page.setViewportSize({ width: 1600, height: 1000 })
  await page.getByLabel('选择稿位', { exact: true }).selectOption('judge')
  await page.getByLabel('作者决定 / 自拟方案', { exact: true }).fill('未保存的作者裁决')
  page.once('dialog', (dialog) => dialog.dismiss())
  await page.getByLabel('选择稿位', { exact: true }).selectOption('final')
  assert.equal(await page.getByLabel('选择稿位', { exact: true }).inputValue(), 'judge')
  assert.equal(await page.getByLabel('作者决定 / 自拟方案', { exact: true }).inputValue(), '未保存的作者裁决')
  await page.getByText('保留借宿并收起钥匙', { exact: true }).click()
  await page.getByLabel('作者决定 / 自拟方案', { exact: true }).fill('保留修瓦换借宿的结果，按第一方案补收钥匙的动作。')
  await page.getByRole('button', { name: '记录作者决定', exact: true }).click()
  await page.getByText('作者决定已保存，后续定稿将参考这份决定。', { exact: true }).waitFor()
  // One decision does not clear the other major issue, even with a preceding minor.
  const partialFinal = await fetch(startup.url + '/api' + base + '/runs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ node_id: 'final', sequence: false }) })
  if (partialFinal.ok) {
    const blocked = await waitRun((await partialFinal.json()).run.id)
    assert.equal(blocked.run.status, 'failed', 'partial issue coverage must block final')
    assert.equal(blocked.run.calls, 0, 'blocked final must not call upstream')
    assert(!blocked.data.artifacts.some((a) => a.node_id === 'final'))
  }
  await page.getByText('把借用的梯子交还原处', { exact: true }).click()
  await page.getByLabel('作者决定 / 自拟方案', { exact: true }).fill('借宿结果不变，梯子确认归位。')
  await page.getByRole('button', { name: '记录作者决定', exact: true }).click()
  await page.getByText('已记录 · 重大问题 2', { exact: false }).waitFor()
  await page.getByLabel('选择稿位', { exact: true }).selectOption('final')
  await page.getByRole('button', { name: '运行正文定稿', exact: true }).click()
  await page.waitForFunction((value) => document.querySelector('#v2-output')?.value === value, finalText)
  data = await wf()
  assert.equal(data.artifacts.length, 8)
  assert.equal(data.artifacts.at(-1).review.kind, 'completion')
  assert.equal(data.artifacts.at(-1).review.checks.length, 5)
  assert.equal(data.artifacts.at(-1).review.decision_coverage.length, 2)
  assert.equal(data.artifacts.at(-1).review.attribution.coverage.reviewed, 1)
  const finalNotes = page.getByLabel('对白批注', { exact: true })
  if (!(await finalNotes.evaluate((element) => element.open))) await finalNotes.locator('summary').click()
  await finalNotes.getByLabel('对白归属记录', { exact: true }).filter({ hasText: '模型已复核 1 处' }).waitFor()
  await finalNotes.scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'final-attribution-desktop.png') })
  await page.getByText('定稿核对记录 · 模型自检，待作者复核', { exact: true }).click()
  await page.getByRole('heading', { name: '作者决定落实 2', exact: true }).waitFor()
  assert.equal(typeof data.runs.at(-1).calls, 'number')
  assert.equal((await request(`/projects/${pid}/chapters/${cid}`)).chapter.content, chapterBefore.content)
  const remote = requests.filter((r) => r.node !== 'test')
  for (let i = 1; i < 5; i++) assert(remote.find((r) => r.node === names[i]).body.messages[1].content.includes(prose[i - 1]), names[i] + ' uses exact parent prose')
  assert(remote.find((r) => r.node === 'final').body.messages[1].content.includes('补收钥匙'))
  assert(remote.find((r) => r.node === 'rhetoric').body.messages[1].content.includes('钥匙由七娘保管'))
  assert.equal(remote.filter((r) => r.node === 'answer').length, 1)
  await page.getByText('已完成 · 本次调用 2 次', { exact: true }).waitFor()
  while (await page.getByRole('button', { name: '关闭提示', exact: true }).count()) await page.getByRole('button', { name: '关闭提示', exact: true }).first().click()
  await page.screenshot({ path: path.join(evidence, 'canvas-desktop.png') })
  // A final response that omits an author's decision cannot replace the valid draft.
  incompleteFinal = true
  const rejectedFinal = await request(base + '/runs', 'POST', { node_id: 'final', sequence: false })
  const rejectedResult = await waitRun(rejectedFinal.run.id)
  assert.equal(rejectedResult.run.status, 'failed')
  assert(rejectedResult.run.error.includes('INCOMPLETE_FINAL'))
  assert.equal(rejectedResult.data.artifacts.length, 8)
  incompleteFinal = false
  // ReactFlow's keyboard move is persisted, not only mouse dragging.
  const initialX = data.graph.nodes.find((n) => n.id === 'skeleton').position.x
  await page.locator('.react-flow__node').filter({ has: page.getByTestId('node-skeleton') }).focus()
  await page.keyboard.press('Enter')
  assert.equal(await page.getByLabel('选择稿位', { exact: true }).inputValue(), 'skeleton')
  await page.keyboard.press('ArrowRight')
  for (let i = 0; i < 30; i++) { data = await wf(); if (data.graph.nodes.find((n) => n.id === 'skeleton').position.x > initialX) break; await delay(100) }
  assert(data.graph.nodes.find((n) => n.id === 'skeleton').position.x > initialX, 'keyboard move persists')
  // Explicit adoption only changes this tab's unsaved draft, not saved/committed text.
  const adoptionPage = await page.context().newPage()
  await adoptionPage.goto(startup.url + '?view=canvas')
  await adoptionPage.waitForFunction((value) => document.querySelector('#v2-output')?.value === value, prose[0])
  await adoptionPage.getByLabel('选择稿位', { exact: true }).selectOption('final')
  await adoptionPage.getByRole('button', { name: '放入编辑器草稿', exact: true }).click()
  await adoptionPage.getByRole('textbox', { name: '章节正文', exact: true }).waitFor()
  assert.equal(await adoptionPage.getByRole('textbox', { name: '章节正文', exact: true }).inputValue(), finalText)
  const unchangedChapter = (await request(`/projects/${pid}/chapters/${cid}`)).chapter
  assert.equal(unchangedChapter.content, chapterBefore.content)
  assert.equal(unchangedChapter.revision, chapterBefore.revision)
  assert.equal(unchangedChapter.committed_revision, chapterBefore.committed_revision)
  const auxiliary = adoptionPage.locator('aside[aria-label="章节辅助面板"]')
  assert.equal(await auxiliary.getByRole('tab').count(), 2)
  assert.equal(await adoptionPage.getByRole('tab', { name: 'AI 候选', exact: true }).count(), 0)
  await adoptionPage.screenshot({ path: path.join(evidence, 'writing-without-ai-candidates-desktop.png') })
  await adoptionPage.setViewportSize({ width: 390, height: 844 })
  await adoptionPage.getByRole('button', { name: '展开右侧面板', exact: true }).click()
  const mobileAuxiliary = adoptionPage.getByRole('dialog', { name: '章节辅助面板', exact: true })
  await mobileAuxiliary.waitFor()
  assert.equal(await mobileAuxiliary.getByRole('tab').count(), 2)
  assert.equal(await mobileAuxiliary.getByRole('tab', { name: 'AI 候选', exact: true }).count(), 0)
  assert.equal(await adoptionPage.getByRole('textbox', { name: '章节正文', exact: true }).inputValue(), finalText)
  await adoptionPage.screenshot({ path: path.join(evidence, 'writing-without-ai-candidates-mobile.png') })
  // 放入草稿时不写库，作者明确保存才绑定当前定稿的归属版本。
  await mobileAuxiliary.getByRole('button', { name: '关闭', exact: true }).click()
  await adoptionPage.setViewportSize({ width: 1600, height: 1000 })
  await adoptionPage.getByRole('button', { name: '保存草稿', exact: true }).click()
  for (let i = 0; i < 50; i++) {
    const current = (await request(`/projects/${pid}/chapters/${cid}`)).chapter
    if (current.revision > chapterBefore.revision) break
    await delay(100)
  }
  const savedAdoption = (await request(`/projects/${pid}/chapters/${cid}`)).chapter
  assert.equal(savedAdoption.content, finalText)
  assert.equal(savedAdoption.revision, chapterBefore.revision + 1)
  const adoptedCheck = await request(`/projects/${pid}/chapters/${cid}/check`, 'POST', {
    expected_revision: savedAdoption.revision,
  })
  assert.equal(adoptedCheck.coverage.dialogue_attribution.reviewed, 1)
  await adoptionPage.close()
  // Save/read layout, no false staleness on a geometry-only mutation.
  const graph = structuredClone(data.graph); graph.nodes[0].position.x += 32
  await request(base + '/workflow', 'PUT', { expected_revision: data.revision, graph })
  data = await wf(); assert(data.artifacts.every((a) => !a.stale))
  await page.reload(); await page.getByRole('main', { name: '六阶成文画布' }).waitFor()
  await selectFixtureChapter()
  assert.equal((await wf()).graph.nodes[0].position.x, graph.nodes[0].position.x)
  // Invalid AI reviews remain visible as failed, never treated as a clean pass.
  malformedJudge = true
  let invalid = (await request(base + '/runs', 'POST', { node_id: 'judge', sequence: false })).run
  let invalidDone = await waitRun(invalid.id)
  assert.equal(invalidDone.run.status, 'failed')
  assert.equal(invalidDone.data.artifacts.at(-1).review.valid, false)
  let invalidLogs = (await request('/v2/logs?run_id=' + invalid.id)).logs
  assert(invalidLogs.some((l) => l.status === 'failed' && l.output.includes('无效裁判结果') && l.prompt))
  const blockedFinal = await fetch(startup.url + '/api' + base + '/runs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ node_id: 'final', sequence: false }) })
  if (blockedFinal.ok) { const blocked = await waitRun((await blockedFinal.json()).run.id); assert.equal(blocked.run.status, 'failed', 'invalid review must block final'); assert.equal(blocked.run.calls, 0) }
  malformedJudge = false
  invalid = (await request(base + '/runs', 'POST', { node_id: 'judge', sequence: false })).run
  invalidDone = await waitRun(invalid.id)
  const restoredJudge = invalidDone.data.artifacts.at(-1)
  await request(base + '/decisions', 'POST', { artifact_id: restoredJudge.id, reason: '作者逐项确认修订，保持借宿结果。', issue_choices: [{ issue_index: 0, choice: 'key', reason: '保留借宿，收回钥匙。' }, { issue_index: 1, choice: 'return', reason: '归还梯子。' }] })
  // Failure must retain drafts and readable provider/prompt/error in logs.
  failNext = true
  let run = (await request(base + '/runs', 'POST', { node_id: 'final', sequence: false })).run
  let finished = await waitRun(run.id)
  assert.equal(finished.run.status, 'failed')
  const countBeforeFailure = finished.data.artifacts.length
  assert.equal(countBeforeFailure, 10)
  let logs = (await request('/v2/logs?run_id=' + run.id)).logs
  assert(logs.some((l) => l.status === 'failed' && l.prompt && l.model && l.elapsed_seconds >= 0))
  // Cooperatively cancel a request in flight, keep prior versions.
  slow = true
  run = (await request(base + '/runs', 'POST', { node_id: 'final', sequence: false })).run
  await delay(250); await request(base + '/runs/' + run.id + '/cancel', 'POST', {})
  finished = await waitRun(run.id); slow = false
  assert.equal(finished.run.status, 'cancelled'); assert.equal(finished.data.artifacts.length, countBeforeFailure)
  // Editing a parent creates an immutable version and invalidates descendants.
  data = await wf(); const skeleton = data.artifacts.find((a) => a.node_id === 'skeleton')
  data = await request(base + '/artifacts', 'POST', { node_id: 'skeleton', content: skeleton.content + '\n作者补充：不交钥匙。', expected_revision: data.revision })
  assert.equal(data.artifacts.length, countBeforeFailure + 1); assert(data.artifacts.filter((a) => a.node_id !== 'skeleton').every((a) => a.stale))
  const revisedSkeleton = data.artifacts.at(-1)
  assert.equal(data.input_handoffs.action.ready, true, '最新骨架必须仍可交接')
  await page.reload(); await page.getByRole('main', { name: '六阶成文画布' }).waitFor()
  await selectFixtureChapter()
  await page.getByLabel('选择稿位', { exact: true }).selectOption('action')
  await page.getByRole('tab', { name: '输入稿', exact: true }).click()
  try {
    assert.equal(await pendingInputs.locator('[data-input-artifact] pre').innerText({ timeout: 5000 }), revisedSkeleton.content)
  } catch (error) {
    await page.screenshot({ path: path.join(evidence, 'handoff-failure-desktop.png') })
    console.error(JSON.stringify({ picker: await page.getByLabel('选择稿位', { exact: true }).inputValue(),
      handoff: (await wf()).input_handoffs.action, text: await pendingInputs.innerText() }))
    throw error
  }
  const historicalInputs = page.getByLabel('所选版本的历史输入', { exact: true })
  await historicalInputs.locator('summary').click()
  assert.equal(await historicalInputs.locator('pre').innerText(), skeleton.content)
  await page.getByLabel('选择稿位', { exact: true }).selectOption('skeleton')
  await page.getByLabel('稿位版本', { exact: true }).selectOption(skeleton.id)
  assert(await page.getByRole('button', { name: '交给演进稿', exact: true }).isDisabled(), 'old skeleton cannot be mistaken for the current handoff')
  await page.getByLabel('稿位版本', { exact: true }).selectOption(revisedSkeleton.id)
  await page.locator('#v2-output').fill(revisedSkeleton.content + '\n未保存内容')
  assert(await page.getByRole('button', { name: '交给演进稿', exact: true }).isDisabled(), 'unsaved output cannot silently be skipped')
  await page.locator('#v2-output').fill(revisedSkeleton.content)
  const requestCount = requests.length
  await page.getByRole('button', { name: '交给演进稿', exact: true }).click()
  await page.waitForFunction((value) => document.querySelector('#v2-node-picker')?.value === 'action' && document.querySelector('#v2-output')?.value === value, prose[1])
  data = await wf()
  await waitRun(data.runs.at(-1).id)
  data = await wf()
  assert.equal(data.artifacts.filter((a) => a.node_id === 'skeleton').length, 2, 'handoff never regenerates skeleton')
  assert.deepEqual(data.artifacts.at(-1).parent_ids, [revisedSkeleton.id])
  assert.equal(data.runs.at(-1).calls, 2)
  assert.deepEqual(requests.slice(requestCount).map((r) => r.node), ['action'])
  assert(requests.at(-1).body.messages[1].content.includes(revisedSkeleton.content))
  await page.waitForFunction(() => [...document.querySelectorAll('button')].some((button) => button.textContent.trim() === '交给场景稿' && !button.disabled))
  await page.getByLabel('动作链（可人工编辑）', { exact: true }).waitFor()
  assert((await page.locator('#v2-output').getAttribute('placeholder')).includes('必须继承（注明来源）'))
  await page.screenshot({ path: path.join(evidence, 'director-action-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByLabel('动作链（可人工编辑）', { exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: path.join(evidence, 'director-action-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  await page.setViewportSize({ width: 1600, height: 1000 })
  const beforeSceneRequests = requests.length
  const actionId = data.artifacts.at(-1).id
  await page.getByRole('button', { name: '交给场景稿', exact: true }).click()
  await page.waitForFunction((value) => document.querySelector('#v2-node-picker')?.value === 'scene' && document.querySelector('#v2-output')?.value === value, prose[2])
  data = await wf()
  await waitRun(data.runs.at(-1).id)
  data = await wf()
  assert.equal(data.runs.at(-1).calls, 2)
  assert.equal(data.artifacts.at(-1).content, prose[2])
  assert(data.artifacts.at(-1).parent_ids.includes(actionId))
  assert.deepEqual(requests.slice(beforeSceneRequests).map((r) => r.node), ['scene'])
  assert(requests.at(-1).body.messages[1].content.includes(prose[1]))
  assert(requests.at(-1).body.messages[0].content.includes('不要求一个 A 步骤对应一个自然段'))
  assert(requests.at(-1).body.messages[0].content.includes('不能直接变成全知解释'))
  const beforeManualScene = data.artifacts.at(-1)
  await page.locator('#v2-output').fill(prose[2] + '\n作者补写：她仍挡着门。')
  await page.getByRole('button', { name: '保存新版本', exact: true }).click()
  await page.getByText('新稿位版本已保存，依赖旧稿的下游将需要重做。', { exact: true }).waitFor()
  data = await wf()
  assert.equal(data.artifacts.at(-1).review.dialogue_status, 'needs_review')
  assert.equal(data.artifacts.at(-1).review.dialogue_origin.artifact_id, beforeManualScene.id)
  assert.equal(data.artifacts.at(-1).review.dialogue_notes[0].intent, dialogueNote.intent)
  await page.getByLabel('对白批注', { exact: true }).locator('summary').filter({
    hasText: '对白批注 · 1 处 · 归属 1 处 · 改稿后待复核',
  }).waitFor()
  // Exercise the actual sample dialog, including import, generation and selection.
  await page.reload(); await page.getByRole('main', { name: '六阶成文画布' }).waitFor()
  await selectFixtureChapter()
  await page.getByRole('button', { name: '文风与声线样本', exact: true }).click()
  await page.getByRole('button', { name: '导入自己的样本', exact: true }).click()
  await page.getByLabel('样本名称', { exact: true }).fill('作者克制样本')
  await page.getByLabel('参考文字', { exact: true }).fill('雨水沿着檐角落下。七娘收起钥匙，没让他进屋。')
  await page.getByRole('button', { name: '保存导入样本', exact: true }).click()
  await page.getByRole('button', { name: '采用这个样本', exact: true }).click()
  await page.getByRole('button', { name: '当前已采用', exact: true }).waitFor()
  assert((await wf()).settings.style_sample.includes('七娘收起钥匙'))
  await page.getByLabel('同场景试写要求', { exact: true }).fill('同写雨夜修瓦换借宿，七娘不给钥匙，结局不变。')
  await page.getByRole('button', { name: '生成三个同场景候选', exact: true }).click()
  await page.getByRole('button', { name: '文风候选 3', exact: false }).waitFor()
  const sampleState = await request(base + '/samples')
  assert.equal(sampleState.samples.length, 4)
  assert.equal(new Set(sampleState.samples.filter((s) => s.source === 'generated').map((s) => s.content)).size, 3)
  assert.equal(requests.filter((r) => r.node === 'sample').length, 3)
  await page.screenshot({ path: path.join(evidence, 'samples-desktop.png') })
  await page.getByRole('button', { name: '返回画布', exact: true }).click()
  // Voice choices are per character, not a single global winner.
  for (const character of ['陈照', '七娘']) {
    const created = await request(base + '/samples', 'POST', { kind: 'voice', character, content: `${character}：说短句，先做事。` })
    data = await wf()
    await request(base + '/samples/' + created.sample.id + '/select', 'POST', { selected: true, expected_revision: data.revision })
  }
  const voices = await request(base + '/samples')
  assert.equal(voices.samples.filter((s) => s.kind === 'voice' && s.selected).length, 2)
  assert(voices.selection.voice_samples.includes('陈照') && voices.selection.voice_samples.includes('七娘'))
  await page.getByRole('button', { name: '运行日志', exact: true }).click()
  await page.locator('.v2-log-item').first().waitFor()
  assert((await page.locator('body').innerText()).includes('当前筛选最近最多 500 条'))
  const logDownload = page.waitForEvent('download')
  await page.getByRole('button', { name:'导出筛选结果', exact:true }).click()
  const logExport = readFileSync(await (await logDownload).path(), 'utf8')
  assert(logExport.includes('当前筛选最近最多 500 条'))
  assert(logExport.includes('不是全部历史日志。'))
  assert(logExport.includes('记录时间：'))
  assert(!(await page.locator('body').innerText()).includes('local-v02-acceptance-secret'))
  while (await page.getByRole('button', { name: '关闭提示', exact: true }).count()) await page.getByRole('button', { name: '关闭提示', exact: true }).first().click()
  await page.screenshot({ path: path.join(evidence, 'logs-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: path.join(evidence, 'logs-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'mobile has no document overflow')
  await page.getByRole('navigation', { name: '工作台视图' }).last().getByRole('button', { name: '六阶画布', exact: true }).click()
  await page.locator('#v2-output').waitFor()
  await page.screenshot({ path: path.join(evidence, 'canvas-mobile.png') })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  for (const width of [768, 1366]) {
    await page.setViewportSize({ width, height: 900 })
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `canvas ${width}px has no page overflow`)
  }
  assert.deepEqual(errors, [])
  writeFileSync(path.join(evidence, 'verification.json'), JSON.stringify({ verified: new Date().toISOString(), upstream: 'controlled local fixture, not literary validation', artifacts: (await wf()).artifacts.length, checks: ['model discovery and real call distinction', 'per-node route UI and incomplete selection validation', 'six drafts plus actor and judge', 'pause skeleton', 'judge major blocks final', 'unsaved author decision navigation guard', 'author issue decision enters final prompt', 'invalid review blocks final and retains output', 'parent exact output', 'explicit adoption changes unsaved draft only', 'draft untouched', 'layout persistence', 'keyboard selection and movement persistence', 'failure log context', 'cancel retains versions', 'manual version stales downstream', 'sample import generation and selection UI', 'per-character voice selection', 'logs and credential redaction', 'mobile and desktop render', 'no browser exceptions'] }, null, 2))
  console.log('PASS v0.2 independent browser/API acceptance; evidence: web/artifacts/v02')
} finally {
  await browser?.close()
  child.kill()
  upstream.closeAllConnections?.(); upstream.close()
  for (let i = 0; i < 20 && child.exitCode === null; i++) await delay(100)
  rmSync(temp, { recursive: true, force: true })
}
