#!/usr/bin/env node
/**
 * 真实后端写路径集成测试（临时数据目录，绝不触碰 data/ 与 8765 默认实例）。
 *
 * 启动本机 Python 后端：
 *   python run_backend.py --port <空闲端口> --data-dir <系统临时目录> --log-level WARN
 * 浏览器访问该后端直接提供的 web/dist，并用界面按钮完成：
 *   新建作品/章节 → 规划保存 → 正文保存刷新 → 旧候选入口移除 → 手动编辑
 *   → 覆盖不足检查 → 承认+理由签收 → 正式记忆查询 → 导出排除未签收草稿
 *   → 双页面制造 revision 冲突，服务端 409 拒绝过期签收。
 *
 * 只写 web/；不修改后端源码或默认用户数据库。
 * 用法：在 web/ 下 npm run test:integration
 * 可选环境变量：PYTHON（解释器路径）、NOVEL_STUDIO_INTEGRATION_PORT（默认 8767）。
 */
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const REPO_ROOT = path.resolve(process.cwd(), '..')
const CHROME_CANDIDATES = [
  process.env.CHROME_PATH,
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
].filter(Boolean)
const PYTHON_CANDIDATES = [
  process.env.PYTHON,
  'C:/Users/lenovo/py312/python.exe',
  'python',
  'python3',
  'py',
].filter(Boolean)

function findBrowser() {
  for (const candidate of CHROME_CANDIDATES) if (existsSync(candidate)) return candidate
  throw new Error('未找到本机 Chrome/Edge，可通过 CHROME_PATH 指定。')
}

function findPython() {
  for (const candidate of PYTHON_CANDIDATES) {
    if (candidate.includes('/') || candidate.includes('\\')) {
      if (existsSync(candidate)) return candidate
    } else {
      return candidate
    }
  }
  return 'python'
}

async function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const address = server.address()
      const port = typeof address === 'object' && address ? address.port : 0
      server.close(() => resolve(port))
    })
  })
}

async function portIsFree(port) {
  return new Promise((resolve) => {
    const server = net.createServer()
    server.once('error', () => resolve(false))
    server.listen(port, '127.0.0.1', () => server.close(() => resolve(true)))
  })
}

let failures = 0
let stepNo = 0
function assert(condition, message) {
  if (!condition) throw new Error(message)
}
async function step(name, fn) {
  stepNo += 1
  const started = Date.now()
  process.stdout.write(`\n▶ ${String(stepNo).padStart(2, '0')} ${name}\n`)
  try {
    await fn()
    process.stdout.write(`   ✓ ${Date.now() - started}ms\n`)
  } catch (error) {
    failures += 1
    process.stdout.write(`   ✗ ${error?.message || error}\n`)
    if (process.env.STACK) process.stdout.write(`${error?.stack || ''}\n`)
  }
}

async function waitHealth(base) {
  for (let i = 0; i < 100; i += 1) {
    try {
      const response = await fetch(`${base}/api/health`)
      if (response.ok) return
    } catch {
      /* 后端仍在启动 */
    }
    await delay(250)
  }
  throw new Error(`真实后端未在 ${base}/api/health 就绪`)
}

function startBackend(python, dataDir, preferredPort) {
  const env = { ...process.env, PYTHONUTF8: '1' }
  const child = spawn(
    python,
    ['run_backend.py', '--port', String(preferredPort), '--data-dir', dataDir, '--log-level', 'WARN'],
    { cwd: REPO_ROOT, env, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true },
  )
  let stdout = ''
  let stderr = ''
  child.stdout.on('data', (chunk) => {
    stdout += String(chunk)
  })
  child.stderr.on('data', (chunk) => {
    stderr += String(chunk)
  })
  const ready = new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error(`真实后端启动超时。stdout=${stdout.slice(-800)} stderr=${stderr.slice(-800)}`))
    }, 25000)
    const check = () => {
      const line = stdout.split(/\r?\n/).find((item) => item.trim().startsWith('{'))
      if (!line) return
      try {
        const info = JSON.parse(line)
        if (info.ok && info.url) {
          clearTimeout(timer)
          resolve({ ...info, stderr })
        }
      } catch {
        /* 继续等完整 JSON 行 */
      }
    }
    child.stdout.on('data', check)
    child.once('exit', (code) => {
      clearTimeout(timer)
      reject(new Error(`真实后端提前退出（code=${code}）。stdout=${stdout.slice(-800)} stderr=${stderr.slice(-800)}`))
    })
  })
  return { child, ready, getStderr: () => stderr }
}

async function killBackend(child) {
  if (!child || child.killed) return
  try {
    child.kill('SIGTERM')
  } catch {
    /* ignore */
  }
  for (let i = 0; i < 20; i += 1) {
    if (child.exitCode !== null) return
    await delay(100)
  }
  try {
    child.kill('SIGKILL')
  } catch {
    /* ignore */
  }
}

// 清理临时目录：Windows 上 SQLite/WAL 可能短暂占用文件，重试几次。
async function removeTempData(dir) {
  for (let i = 0; i < 10; i += 1) {
    try {
      rmSync(dir, { recursive: true, force: true, maxRetries: 2, retryDelay: 200 })
      return
    } catch {
      await delay(300)
    }
  }
}

async function main() {
  const python = findPython()
  const executablePath = findBrowser()
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'novel-studio-integration-'))
  const preferredPort = Number(process.env.NOVEL_STUDIO_INTEGRATION_PORT || 8767)
  const port = (await portIsFree(preferredPort)) ? preferredPort : await freePort()
  process.stdout.write(`临时数据目录: ${dataDir}\nPython: ${python}\n浏览器: ${executablePath}\n`)

  const backend = startBackend(python, dataDir, port)
  let base = `http://127.0.0.1:${port}`
  let browser
  let context
  try {
    const info = await backend.ready
    base = info.url
    process.stdout.write(`真实后端: ${base}（data_dir=${info.data_dir}）\n`)
    await waitHealth(base)

    browser = await chromium.launch({ executablePath, headless: true })
    context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' })
    const page = await context.newPage()
    const consoleErrors = []
    const pageErrors = []
    const requests = []
    const responses = []
    page.on('console', (msg) => {
      if (msg.type() !== 'error') return
      const text = msg.text()
      if (/favicon\.ico/i.test(text)) return
      consoleErrors.push(`${text} @ ${msg.location().url || 'unknown'}`)
    })
    page.on('pageerror', (error) => pageErrors.push(String(error)))
    page.on('request', (request) => {
      if (request.url().startsWith(`${base}/api/`)) {
        requests.push({ method: request.method(), url: request.url(), body: request.postData() || '' })
      }
    })
    page.on('response', (response) => {
      if (response.url().startsWith(`${base}/api/`)) {
        responses.push({ method: response.request().method(), url: response.url(), status: response.status() })
      }
    })

    const select = page.locator('select[aria-label="切换作品"]')
    const editor = page.locator('textarea[aria-label="章节正文"]')
    const titleInput = page.locator('input[aria-label="章节标题"]')
    const viewTab = (name) => page.locator('.header-main .view-tabs').getByRole('button', { name, exact: true })
    const panel = page.locator('aside[aria-label="章节辅助面板"]')
    const panelTab = async (name) => panel.getByRole('tab', { name }).click()
    const waitEditor = async () => editor.waitFor({ state: 'visible', timeout: 20000 })
    const saveDraft = async () => {
      await page.locator('.editor-toolbar').getByRole('button', { name: '保存草稿' }).click()
      await page.getByText('已保存', { exact: true }).first().waitFor({ timeout: 15000 })
    }
    const activeProjectId = async () => select.inputValue()
    const selectProject = async (pid) => {
      if ((await select.inputValue()) !== pid) await select.selectOption(pid)
      await page.waitForFunction(
        ({ selector, value }) => document.querySelector(selector)?.value === value,
        { selector: 'select[aria-label="切换作品"]', value: pid },
        { timeout: 15000 },
      )
    }
    const clickChapter = async (number) => {
      await page.locator(`button[aria-label^="第${number}章 "]`).first().click()
      await page.locator(`button[aria-label^="第${number}章 "][aria-current="page"]`).first().waitFor()
    }
    const hasRequest = (method, pattern) =>
      requests.some((item) => item.method === method && pattern.test(item.url))

    await page.goto(base + '?view=write', { waitUntil: 'domcontentloaded' })
    await page.locator('.app-header').waitFor({ timeout: 25000 })

    let pid = ''
    let chapter1Title = '集成测试第一章'
    const planMarker = '规划集成标记-仅此作品'
    const contentMarker = '正文集成标记：雾从旧渡口漫上来。'
    const draftMarker = '未签收草稿标记：这段文字绝不能出现在正式导出中。'

    await step('新建作品：通过界面创建并载入真实后端作品', async () => {
      await page.locator('.header-main').getByRole('button', { name: '新建作品' }).click()
      const dialog = page.getByRole('dialog', { name: '新建作品' })
      await dialog.waitFor()
      await dialog.locator('#new-project-title').fill('集成测试作品')
      await dialog.locator('#new-project-genre').fill('悬疑 / 集成')
      await dialog.locator('#new-project-premise').fill('验证真实后端写路径。')
      await dialog.getByRole('button', { name: '创建作品' }).click()
      await dialog.waitFor({ state: 'detached', timeout: 15000 })
      pid = await activeProjectId()
      assert(pid && pid !== 'proj_demo_wudeng', `新建后未切到新作品：${pid}`)
      await selectProject(pid)
      assert(hasRequest('POST', /\/api\/projects$/), '界面没有发出 POST /api/projects')
      const boot = await (await fetch(`${base}/api/bootstrap`)).json()
      assert(
        boot.projects.some((item) => item.id === pid && item.title === '集成测试作品'),
        '后端 bootstrap 中没有新建作品',
      )
      process.stdout.write(`   作品 ID: ${pid}\n`)
    })

    await step('新建章节：通过界面创建第 1 章', async () => {
      await page.locator('.header-main').getByRole('button', { name: '新建章节' }).click()
      const dialog = page.getByRole('dialog', { name: '新建章节' })
      await dialog.waitFor()
      await dialog.locator('#new-chapter-title').fill(chapter1Title)
      await dialog.locator('#new-chapter-plan').fill('主角在渡口发现线索。')
      await dialog.getByRole('button', { name: '创建章节' }).click()
      await dialog.waitFor({ state: 'detached', timeout: 15000 })
      await waitEditor()
      await page.waitForFunction(
        (value) => document.querySelector('input[aria-label="章节标题"]')?.value === value,
        chapter1Title,
        { timeout: 15000 },
      )
      assert(hasRequest('POST', new RegExp(`/api/projects/${pid}/chapters$`)), '界面没有发出新建章节请求')
    })

    await step('规划保存：界面写入并刷新后持久化', async () => {
      await viewTab('规划').click()
      await page.locator('#plan-premise').waitFor({ timeout: 15000 })
      await page.locator('#plan-premise').fill(`验证真实后端写路径。${planMarker}`)
      await page.locator('#plan-world').fill('雾灯镇沿岸，入夜多雾。')
      await page.getByRole('button', { name: '保存规划' }).first().click()
      await page.getByText('作品规划与角色设定已保存。').first().waitFor({ timeout: 15000 })
      assert(hasRequest('PUT', new RegExp(`/api/projects/${pid}$`)), '界面没有发出保存规划请求')
      const project = await (await fetch(`${base}/api/projects/${pid}`)).json()
      assert(project.project.premise.includes(planMarker), '后端作品规划未保存')
      await page.reload({ waitUntil: 'domcontentloaded' })
      await page.locator('.app-header').waitFor({ timeout: 20000 })
      await selectProject(pid)
      await viewTab('规划').click()
      await page.locator('#plan-premise').waitFor({ timeout: 15000 })
      assert((await page.locator('#plan-premise').inputValue()).includes(planMarker), '刷新后规划丢失')
      await viewTab('写作').click()
      await waitEditor()
    })

    await step('正文保存刷新：界面保存并刷新后仍可读', async () => {
      await clickChapter(1)
      await titleInput.fill(chapter1Title)
      await editor.fill(contentMarker)
      await saveDraft()
      assert(hasRequest('PUT', new RegExp(`/api/projects/${pid}/chapters/`)), '界面没有发出保存正文请求')
      const detail = await (await fetch(`${base}/api/projects/${pid}`)).json()
      const chapter = detail.chapters.find((item) => item.number === 1)
      assert(chapter && chapter.content.includes(contentMarker), '后端正文未保存')
      await page.reload({ waitUntil: 'domcontentloaded' })
      await page.locator('.app-header').waitFor({ timeout: 20000 })
      await selectProject(pid)
      await waitEditor()
      await clickChapter(1)
      await page.waitForFunction(
        (needle) => document.querySelector('textarea[aria-label="章节正文"]')?.value.includes(needle),
        contentMarker,
        { timeout: 15000 },
      )
    })

    await step('AI 设置：明确启用 demo 模式（不联网、不需要 key）', async () => {
      await page.locator('.header-main').getByRole('button', { name: /AI 设置/ }).click()
      const dialog = page.getByRole('dialog', { name: /AI 设置/ })
      await dialog.waitFor()
      await dialog.locator('#ai-mode').selectOption('demo')
      await dialog.locator('#ai-model').fill('demo-integration')
      await dialog.getByRole('button', { name: '保存设置' }).click()
      await dialog.waitFor({ state: 'detached', timeout: 15000 })
      await page.getByText(/演示 AI/).first().waitFor({ timeout: 15000 })
      assert(hasRequest('PUT', /\/api\/settings\/ai$/), '界面没有发出保存 AI 设置请求')
      const settings = await (await fetch(`${base}/api/settings/ai`)).json()
      assert(settings.mode === 'demo', `后端 AI 模式不是 demo：${settings.mode}`)
      assert(!JSON.stringify(settings).includes('demo-integration-key'), '设置响应泄漏密钥')
    })

    await step('旧 AI 候选已移除，只保留章计划和检查签收', async () => {
      const tabs = await panel.getByRole('tab').allTextContents()
      assert(tabs.length === 2 && tabs.some((t) => t.trim() === '章计划') && tabs.some((t) => t.trim() === '检查与签收'), '辅助面板职责未收拢')
      assert(await panel.getByRole('tab', { name: 'AI 候选', exact: true }).count() === 0, '旧候选入口仍存在')
      assert(await panel.getByRole('button', { name: '生成草稿候选' }).count() === 0, '旧生成按钮仍存在')
      assert(!hasRequest('POST', /\/generate$/), '普通编辑意外触发旧候选生成')
    })

    await step('手动编辑仍需保存，草稿不被自动覆盖', async () => {
      const before = await editor.inputValue()
      const next = before + '\n\n他停在檐下，先听了听院里的动静。'
      await editor.fill(next)
      let detail = await (await fetch(`${base}/api/projects/${pid}`)).json()
      assert(detail.chapters.find((c) => c.number === 1).content === before, '未保存编辑自动落库')
      await saveDraft()
      detail = await (await fetch(`${base}/api/projects/${pid}`)).json()
      assert(detail.chapters.find((c) => c.number === 1).content === next, '手动编辑无法正常保存')
    })

    await step('覆盖不足检查：真实后端返回 insufficient，界面如实显示', async () => {
      await panelTab('检查与签收')
      await panel.getByRole('button', { name: '运行检查' }).click()
      await panel.getByText('信息不足', { exact: true }).first().waitFor({ timeout: 25000 })
      assert(hasRequest('POST', /\/check$/), '界面没有发出检查请求')
      await panel.getByText('签收…', { exact: true }).waitFor({ timeout: 15000 })
    })

    await step('签收：承认 insufficient + 非空理由，服务端真实提交', async () => {
      await panel.getByRole('button', { name: '签收…' }).click()
      const dialog = page.getByRole('dialog', { name: '签收本章' })
      await dialog.waitFor()
      const confirm = dialog.getByRole('button', { name: '确认签收' })
      assert(await confirm.isDisabled(), '未承认覆盖不足时确认签收应禁用')
      await dialog.getByRole('checkbox').check()
      assert(await confirm.isDisabled(), '未填写理由时确认签收应禁用')
      await dialog.locator('#commit-reason').fill('检查为覆盖不足（标注抽取不完整），作者确认在已知风险下签收。')
      assert(!(await confirm.isDisabled()), '承认并填写理由后确认签收仍禁用')
      await confirm.click()
      await page.getByText(/第 1 章已签收/).first().waitFor({ timeout: 25000 })
      assert(hasRequest('POST', /\/commit$/), '界面没有发出签收请求')
      const detail = await (await fetch(`${base}/api/projects/${pid}`)).json()
      const chapter = detail.chapters.find((item) => item.number === 1)
      assert(chapter.status === 'committed', `后端章节状态不是 committed：${chapter.status}`)
      const sidebar = page.locator('button[aria-label^="第1章 "]').first()
      assert((await sidebar.getAttribute('aria-label')).includes('已签收'), '侧栏未显示已签收')
    })

    await step('正式记忆查询：签收后读取真实 /memory', async () => {
      await viewTab('记忆').click()
      await page.locator('select#memory-holder').waitFor({ timeout: 15000 })
      await page.locator('.memory-stats').waitFor({ timeout: 25000 })
      assert(hasRequest('GET', /\/memory\?/), '界面没有发出记忆查询请求')
      assert(!(await page.getByText('记忆读取失败').isVisible().catch(() => false)), '记忆视图显示错误')
      const memory = await (await fetch(`${base}/api/projects/${pid}/memory?holder=god`)).json()
      assert(Array.isArray(memory.facts) && Array.isArray(memory.events), '记忆响应结构不完整')
      assert(memory.readiness === 'ready', `记忆 readiness 不是 ready：${memory.readiness}`)
      process.stdout.write(`   记忆 facts=${memory.facts.length} events=${memory.events.length}\n`)
      await viewTab('写作').click()
      await waitEditor()
    })

    await step('导出：只含已签收正文，不含第 2 章未签收草稿', async () => {
      await page.locator('.header-main').getByRole('button', { name: '新建章节' }).click()
      const chapterDialog = page.getByRole('dialog', { name: '新建章节' })
      await chapterDialog.waitFor()
      await chapterDialog.locator('#new-chapter-title').fill('未签收草稿章')
      await chapterDialog.getByRole('button', { name: '创建章节' }).click()
      await chapterDialog.waitFor({ state: 'detached', timeout: 15000 })
      await waitEditor()
      await clickChapter(2)
      await editor.fill(draftMarker)
      await saveDraft()

      await page.locator('.header-main').getByRole('button', { name: /导出作品与检查报告/ }).click()
      const dialog = page.getByRole('dialog', { name: '导出' })
      await dialog.waitFor()
      const preview = dialog.locator('pre[aria-label="导出预览"]')
      await preview.waitFor({ timeout: 25000 })
      const text = await preview.innerText()
      assert(hasRequest('GET', /\/export$/), '界面没有发出导出请求')
      assert(text.includes(chapter1Title) || text.includes('第 1 章'), '导出预览缺少已签收第 1 章')
      assert(!text.includes(draftMarker), '正式导出包含了未签收草稿内容')
      await dialog.getByRole('button', { name: '关闭', exact: true }).click()
    })

    await step('revision 冲突：双页编辑后旧页面签收被真实 409 拒绝', async () => {
      await clickChapter(2)
      await panelTab('检查与签收')
      await panel.getByRole('button', { name: '运行检查' }).click()
      await panel.getByText('信息不足', { exact: true }).first().waitFor({ timeout: 25000 })

      // 先在第一页打开签收对话框并完成承认；保持该页面的 revision 快照不变。
      await panel.getByRole('button', { name: '签收…' }).click()
      const dialog = page.getByRole('dialog', { name: '签收本章' })
      await dialog.waitFor()
      await dialog.getByRole('checkbox').check()
      await dialog.locator('#commit-reason').fill('先在旧 revision 上打开签收，随后另一窗口更新正文；预期服务端拒绝。')
      const confirm = dialog.getByRole('button', { name: '确认签收' })
      assert(!(await confirm.isDisabled()), '承认并填写理由后确认签收仍禁用')

      // 第二个页面继续编辑并保存同一章，使第一页签名所用的 revision 过期。
      const page2 = await context.newPage()
      await page2.goto(base + '?view=write', { waitUntil: 'domcontentloaded' })
      await page2.locator('.app-header').waitFor({ timeout: 20000 })
      await page2.locator('select[aria-label="切换作品"]').selectOption(pid)
      await page2.locator('textarea[aria-label="章节正文"]').waitFor({ timeout: 20000 })
      await page2.locator('button[aria-label^="第2章 "]').first().click()
      // Chapter selection is async: do not type into the old chapter before the response arrives.
      await page2.locator('button[aria-label^="第2章 "][aria-current="page"]').first().waitFor()
      await page2.locator('textarea[aria-label="章节正文"]').fill(`${draftMarker}另一窗口继续修改。`)
      await page2.locator('.editor-toolbar').getByRole('button', { name: '保存草稿' }).click()
      await page2.getByText('已保存', { exact: true }).first().waitFor({ timeout: 15000 })
      await page2.close()

      await confirm.click()
      await dialog.getByText('签收失败').waitFor({ timeout: 20000 })
      const message = await dialog.innerText()
      assert(/过期|revision|冲突|刷新/.test(message), `过期签收错误文案不明确：${message.slice(0, 400)}`)
      const rejection = responses.find((item) => item.url.endsWith('/commit') && item.status === 409)
      assert(rejection, `服务端未返回 409 拒绝过期签收（responses=${JSON.stringify(responses.slice(-5))}）`)
      await dialog.getByRole('button', { name: '取消' }).click()
      await dialog.waitFor({ state: 'detached', timeout: 10000 })
    })

    await step('真实 UI 请求清单与浏览器错误检查', async () => {
      const required = [
        ['POST', /\/api\/projects$/],
        ['POST', new RegExp(`/api/projects/${pid}/chapters$`)],
        ['PUT', new RegExp(`/api/projects/${pid}$`)],
        ['PUT', new RegExp(`/api/projects/${pid}/chapters/`)],
        ['PUT', /\/api\/settings\/ai$/],
        ['POST', /\/check$/],
        ['POST', /\/commit$/],
        ['GET', /\/memory\?/],
        ['GET', /\/export$/],
      ]
      for (const [method, pattern] of required) {
        assert(hasRequest(method, pattern), `缺少界面发出的 ${method} ${pattern}`)
      }
      assert(!hasRequest('POST', /\/generate$/), '编辑与签收链路不应触发旧候选生成')
      const unexpected = consoleErrors.filter(
        (item) => !/\/api\/projects\/.*\/commit.*409/i.test(item) && !/status of 409/i.test(item),
      )
      assert(pageErrors.length === 0, `pageerror：${pageErrors.join(' | ')}`)
      assert(unexpected.length === 0, `console error：${unexpected.join(' | ')}`)
      process.stdout.write(`   API 请求 ${requests.length} 次；409 拒绝 ${responses.filter((item) => item.status === 409).length} 次\n`)
    })

    process.stdout.write(
      `\n${failures === 0 ? 'PASS' : 'FAIL'}: integration ${stepNo - failures}/${stepNo} 步通过\n`,
    )
    if (failures > 0) process.exitCode = 1
  } finally {
    if (context) await context.close().catch(() => {})
    if (browser) await browser.close().catch(() => {})
    await killBackend(backend.child)
    await delay(300)
    await removeTempData(dataDir)
    if (backend.getStderr().trim()) process.stderr.write(`[backend stderr]\n${backend.getStderr().slice(-2000)}\n`)
  }
}

main().catch((error) => {
  process.stderr.write(`\n集成测试运行器失败：${error?.stack || error}\n`)
  process.exitCode = 1
})
