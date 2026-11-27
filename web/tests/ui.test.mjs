#!/usr/bin/env node
/**
 * 浏览器端到端测试（Playwright + 本机 Chrome/Edge）。
 *
 * 默认：启动 scripts/serve.mjs --fixture，使用内存后端完整走一遍 UI。
 * --real：连接真实后端（127.0.0.1:8765），只做只读冒烟，不写入任何数据。
 *
 * 用法（在 web/ 下）：
 *   node tests/ui.test.mjs
 *   node tests/ui.test.mjs --real
 */
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright-core'

const REAL = process.argv.includes('--real')
const PORT = Number(process.env.NOVEL_STUDIO_TEST_PORT || (REAL ? 4198 : 4199))
const BASE = process.env.NOVEL_STUDIO_BASE || `http://127.0.0.1:${PORT}`

const CHROME_CANDIDATES = [
  process.env.CHROME_PATH,
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
].filter(Boolean)

function findBrowser() {
  for (const p of CHROME_CANDIDATES) if (existsSync(p)) return p
  throw new Error('未找到本机 Chrome/Edge。可通过 CHROME_PATH 环境变量指定。')
}

let failures = 0
let steps = 0

function assert(condition, message) {
  if (!condition) throw new Error(message)
}

async function step(name, fn) {
  steps += 1
  const started = Date.now()
  process.stdout.write(`\n▶ ${String(steps).padStart(2, '0')} ${name}\n`)
  try {
    await fn()
    process.stdout.write(`   ✓ ${Date.now() - started}ms\n`)
  } catch (error) {
    failures += 1
    process.stdout.write(`   ✗ ${error?.message || error}\n`)
    if (process.env.STACK) process.stdout.write(`${error?.stack || ''}\n`)
  }
}

async function waitHealth() {
  for (let i = 0; i < 80; i += 1) {
    try {
      const res = await fetch(`${BASE}/api/health`)
      if (res.ok) return
    } catch {
      /* not up yet */
    }
    await delay(250)
  }
  throw new Error(`后端未在 ${BASE} 就绪`)
}

async function main() {
  const executablePath = findBrowser()
  process.stdout.write(`浏览器: ${executablePath}\n引擎: ${chromium.name()}  模式: ${REAL ? 'REAL(只读)' : 'FIXTURE'}\n`)

  let server = null
  if (!REAL || !process.env.NOVEL_STUDIO_BASE) {
    const modeArgs = REAL ? ['--real'] : ['--fixture']
    server = spawn(process.execPath, ['scripts/serve.mjs', ...modeArgs, '--port', String(PORT)], {
      cwd: process.cwd(),
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    server.stderr.on('data', (chunk) => process.stderr.write(`[server] ${chunk}`))
    server.stdout.on('data', (chunk) => {
      if (process.env.VERBOSE) process.stdout.write(`[server] ${chunk}`)
    })
  }

  let browser
  try {
    await waitHealth()
    if (!REAL) {
      const reset = await fetch(`${BASE}/__fixture/reset`, { method: 'POST' })
      assert(reset.ok, 'fixture reset 失败')
    } else {
      const health = await (await fetch(`${BASE}/api/health`)).json()
      process.stdout.write(`真实后端 health: ${JSON.stringify(health)}\n`)
    }

    browser = await chromium.launch({ executablePath, headless: true })
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' })
    const page = await context.newPage()
    const consoleErrors = []
    const pageErrors = []
    page.on('console', (msg) => {
      if (msg.type() !== 'error') return
      const text = msg.text()
      if (/favicon\.ico/i.test(text)) return
      consoleErrors.push(`${text} @ ${msg.location().url || 'unknown'}`)
    })
    page.on('pageerror', (error) => pageErrors.push(String(error)))

    const editor = page.locator('textarea[aria-label="章节正文"]')
    const titleInput = page.locator('input[aria-label="章节标题"]')
    const toolbarSave = page.locator('.editor-toolbar').getByRole('button', { name: '保存草稿' })
    const panel = page.locator('aside[aria-label="章节辅助面板"]')
    const viewTab = (name) => page.locator('.header-main .view-tabs').getByRole('button', { name, exact: true })

    const waitEditor = async () => {
      await editor.waitFor({ state: 'visible', timeout: 15000 })
    }
    const expectEditorContains = async (text, timeout = 8000) => {
      await page.waitForFunction(
        (needle) => document.querySelector('textarea[aria-label="章节正文"]')?.value.includes(needle),
        text,
        { timeout },
      )
    }
    const saveDraft = async () => {
      await toolbarSave.click()
      await page.getByText('已保存', { exact: true }).first().waitFor({ timeout: 8000 })
    }
    const clickChapter = async (number) => {
      await page.locator(`button[aria-label^="第${number}章 "]`).first().click()
      await page.locator(`button[aria-label^="第${number}章 "][aria-current="page"]`).first().waitFor()
    }
    const panelTab = async (name) => {
      await panel.getByRole('tab', { name }).click()
    }

    await page.goto(BASE + '?view=write', { waitUntil: 'domcontentloaded' })

    if (REAL) {
      // 只读冒烟：真实后端可能没有样例数据，不写任何内容。
      await page.locator('.app-header').waitFor({ timeout: 20000 })
      await step('真实后端：启动与项目列表', async () => {
        const boot = await (await fetch(`${BASE}/api/bootstrap`)).json()
        assert(Array.isArray(boot.projects), 'bootstrap.projects 不是数组')
        const projectCount = await page.locator('select[aria-label="切换作品"] option').count()
        assert(projectCount === boot.projects.length, `项目下拉 ${projectCount} 项，bootstrap 为 ${boot.projects.length}`)
      })
      await step('真实后端：打开项目并读取章节', async () => {
        if ((await page.locator('select[aria-label="切换作品"] option').count()) === 0) {
          throw new Error('真实后端没有可用项目，无法读取章节（不做任何写入）')
        }
        const title = page.locator('input[aria-label="章节标题"]')
        if (await editor.isVisible().catch(() => false)) {
          assert((await editor.inputValue()).length > 0, '样例章节正文为空')
          assert((await title.inputValue()).length > 0, '样例章节标题为空')
        } else {
          const empty = await page.getByText('这部作品还没有章节').isVisible().catch(() => false)
          assert(empty, '既没有正文也没有空态')
        }
        const chapters = await page.locator('ul[aria-label="章节列表"] > li').count()
        assert(chapters >= 1, '真实后端项目没有章节')
      })

      await step('真实后端：规划视图读取项目设定与角色', async () => {
        const nav = page.locator('.header-main .view-tabs')
        await nav.getByRole('button', { name: '规划', exact: true }).click()
        await page.locator('#plan-title').waitFor({ timeout: 10000 })
        assert((await page.locator('#plan-title').inputValue()).length > 0, '规划书名为空')
        const characterInputs = await page.locator('.character-row input, .char-row input, [class*="character"] input').count()
        assert(characterInputs > 0, '规划中没有角色字段')
      })

      await step('真实后端：记忆视图作者视角可读', async () => {
        await page.locator('.header-main .view-tabs').getByRole('button', { name: '记忆', exact: true }).click()
        await page.locator('select#memory-holder').waitFor({ timeout: 10000 })
        await page.locator('.memory-stats, .memory-toolbar').first().waitFor()
        const body = await page.locator('main, .pane-center').first().innerText()
        assert(body.includes('记忆'), '记忆视图内容异常')
      })

      await step('真实后端：导出预览（只读 GET）', async () => {
        await page.locator('.header-main').getByRole('button', { name: /导出作品与检查报告/ }).click()
        const dialog = page.getByRole('dialog', { name: '导出' })
        await dialog.waitFor()
        const preview = dialog.locator('pre[aria-label="导出预览"]')
        await preview.waitFor({ timeout: 20000 })
        assert((await preview.innerText()).length > 20, '导出预览为空')
        await dialog.getByRole('button', { name: '关闭', exact: true }).click()
      })
      await step('真实后端：无 console error / pageerror', async () => {
        assert(pageErrors.length === 0, `pageerror: ${pageErrors.join(' | ')}`)
        assert(consoleErrors.length === 0, `console error: ${consoleErrors.join(' | ')}`)
      })
      await context.close()
      return
    }

    await step('启动：默认打开《雾灯镇》，第 1 章正文可读', async () => {
      await waitEditor()
      const project = await page.locator('select[aria-label="切换作品"]').inputValue()
      assert(project === 'proj-wudeng', `默认作品为 ${project}`)
      const value = await editor.inputValue()
      assert(value.includes('雾'), '第 1 章正文未显示')
      assert((await titleInput.inputValue()) === '雾里来客', '第 1 章标题不符')
      assert((await page.locator('ul[aria-label="章节列表"] > li').count()) === 3, '样例章节数不是 3')
      await page.getByText('演示 AI', { exact: true }).first().waitFor()
      assert((await page.locator('.badge', { hasText: '演示' }).count()) > 0, '演示 AI 未标记')
    })

    await step('章节切换：第 2 章草稿、章计划与已签收区分', async () => {
      await clickChapter(2)
      assert((await titleInput.inputValue()) === '灯下无人', '第 2 章标题不符')
      assert((await editor.inputValue()).includes('灯'), '第 2 章正文未载入')
      await panelTab('章计划')
      const plan = await panel.locator('textarea').first().inputValue()
      assert(plan.trim().length > 0, '第 2 章计划为空')
      const ch1 = page.locator('button[aria-label^="第1章 "]').first()
      assert((await ch1.getAttribute('aria-label')).includes('已签收'), '第 1 章未标记已签收')
    })

    await step('编辑保存：修改正文并写回后端，刷新后持久化', async () => {
      const marker = '\n\n测试补充：灯影在墙上晃了一下。'
      await editor.fill((await editor.inputValue()) + marker)
      await saveDraft()
      assert((await page.getByText('revision r3', { exact: false }).count()) > 0, '保存后 revision 未变为 r3')
      await page.reload({ waitUntil: 'domcontentloaded' })
      await waitEditor()
      await clickChapter(2)
      await expectEditorContains('测试补充：灯影在墙上晃了一下。')
    })

    await step('规划视图：修改题材并整体保存', async () => {
      await viewTab('规划').click()
      await page.locator('#plan-title').waitFor()
      await page.locator('#plan-genre').fill('悬疑 / 民俗 / 长篇 / 验收')
      await page.getByRole('button', { name: '保存规划' }).first().click()
      await page.getByText('作品规划与角色设定已保存。').first().waitFor({ timeout: 8000 })
      await page.reload({ waitUntil: 'domcontentloaded' })
      await viewTab('规划').click()
      await page.locator('#plan-title').waitFor()
      assert((await page.locator('#plan-genre').inputValue()).includes('验收'), '规划未持久化')
      await viewTab('写作').click()
      await waitEditor()
      await clickChapter(2)
    })

    await step('AI 设置：保存 API Key 且不写入 localStorage', async () => {
      await page.locator('.header-main').getByRole('button', { name: /AI 设置/ }).click()
      const dialog = page.getByRole('dialog', { name: /AI 设置/ })
      await dialog.waitFor()
      assert((await dialog.locator('#ai-mode').inputValue()) === 'demo', '样例 AI 模式不是 demo')
      await dialog.locator('#ai-api-key').fill('sk-acceptance-should-not-persist')
      await dialog.getByRole('button', { name: '保存设置' }).click()
      await page.getByText('AI 设置已保存。').first().waitFor({ timeout: 8000 })
      const storage = await page.evaluate(() => JSON.stringify(localStorage))
      assert(!storage.includes('sk-acceptance-should-not-persist'), 'API Key 被写进 localStorage')
      assert(!storage.includes('api_key'), 'localStorage 出现 api_key 字段')
    })

    await step('旧 AI 候选入口已移除，辅助面板只保留两项职责', async () => {
      const tabs = await panel.getByRole('tab').allTextContents()
      assert(tabs.length === 2, '辅助面板应只保留两个标签')
      assert(await panel.getByRole('tab', { name: 'AI 候选', exact: true }).count() === 0, '旧 AI 候选仍存在')
      assert(await panel.getByRole('button', { name: '生成草稿候选' }).count() === 0, '旧生成入口仍存在')
    })

    await step('切换章计划与检查面板不改变正文', async () => {
      const before = await editor.inputValue()
      await panelTab('检查与签收')
      await panelTab('章计划')
      assert((await editor.inputValue()) === before, '切换辅助面板后正文被改变')
    })

    await step('真实检查：运行检查得到 warn 与 issues/coverage', async () => {
      await panelTab('检查与签收')
      await panel.getByRole('button', { name: '运行检查' }).click()
      await panel.getByText('有警告', { exact: true }).first().waitFor({ timeout: 15000 })
      const issues = await panel.locator('.issue-item, [class*="issue"]').count()
      assert(issues > 0, '检查没有展示 issues')
      await panel.getByText('签收…', { exact: true }).waitFor()
    })

    await step('签收：过期/警告门禁，勾选承认 + 非空理由后成功', async () => {
      await panel.getByRole('button', { name: '签收…' }).click()
      const dialog = page.getByRole('dialog', { name: '签收本章' })
      await dialog.waitFor()
      const confirm = dialog.getByRole('button', { name: '确认签收' })
      assert(await confirm.isDisabled(), '未勾选承认时确认签收应禁用')
      await dialog.getByRole('checkbox').check()
      assert(await confirm.isDisabled(), '未填写理由时确认签收应禁用')
      await dialog.locator('#commit-reason').fill('已知悉视角短暂切换与计划覆盖警告，接受这些风险。')
      assert(!(await confirm.isDisabled()), '勾选并填写理由后确认签收仍禁用')
      await confirm.click()
      await page.getByText(/第 2 章已签收/).first().waitFor({ timeout: 15000 })
      const ch2 = page.locator('button[aria-label^="第2章 "]').first()
      assert((await ch2.getAttribute('aria-label')).includes('已签收'), '第 2 章签收后侧栏状态未更新')
    })

    await step('签收后续：第 3 章标记需复查', async () => {
      const ch3 = page.locator('button[aria-label^="第3章 "]').first()
      assert((await ch3.innerText()).includes('需复查'), '第 3 章未标记需复查')
      await clickChapter(3)
      await page.getByText('需复查').first().waitFor()
    })

    await step('过期冲突：保存新版本后检查失效，页面明确提示', async () => {
      await panelTab('检查与签收')
      await panel.getByRole('button', { name: '运行检查' }).click()
      await panel.locator('.check-summary').waitFor({ timeout: 15000 })
      await editor.fill((await editor.inputValue()) + '潮气从门缝里渗进来。')
      await saveDraft()
      await page.getByText(/当前检查结果基于 r/).first().waitFor({ timeout: 8000 })
    })

    await step('错误检查：error 级问题阻止签收，不给伪造入口', async () => {
      await editor.fill(`冲突设定：霜降七灯在同一个晚上全部熄灭。\n\n${await editor.inputValue()}`)
      await saveDraft()
      await panel.getByRole('button', { name: '运行检查' }).click()
      await panel.getByText('未通过', { exact: true }).first().waitFor({ timeout: 15000 })
      await panel.getByRole('button', { name: '签收…' }).click()
      const dialog = page.getByRole('dialog', { name: '签收本章' })
      await dialog.waitFor()
      await dialog.getByText('暂时不能签收').waitFor()
      assert(await dialog.getByRole('button', { name: '确认签收' }).isDisabled(), 'error 级问题下签收仍可提交')
      await dialog.getByRole('button', { name: '取消' }).click()
    })

    await step('记忆视图：作者全知与角色视角可切换，含事实/事件/单元', async () => {
      await viewTab('记忆').click()
      await page.locator('select#memory-holder').waitFor()
      await page.getByText('作者视角（全知）').waitFor({ timeout: 15000 })
      assert((await page.locator('select#memory-holder option').count()) >= 4, '记忆视角缺少角色选项')
      assert((await page.locator('h3.section-title, .card-title').count()) > 0, '记忆卡片未渲染')
      await page.getByText('沈砚 持有 半枚铜钥匙', { exact: true }).waitFor({ timeout: 15000 })
      await page.locator('select#memory-holder').selectOption('char-lin')
      await page.getByText(/角色视角：只显示/).first().waitFor({ timeout: 15000 })
      await page.locator('select#memory-chapter').selectOption('1')
      await page.locator('select#memory-chapter').waitFor()
    })

    await step('导出：只含已签收正文，报告可切换并预览', async () => {
      await viewTab('写作').click()
      await waitEditor()
      await page.locator('.header-main').getByRole('button', { name: /导出作品与检查报告/ }).click()
      const dialog = page.getByRole('dialog', { name: '导出' })
      await dialog.waitFor()
      const preview = dialog.locator('pre[aria-label="导出预览"]')
      await preview.waitFor({ timeout: 15000 })
      const content = await preview.innerText()
      assert(content.includes('第 1 章') || content.includes('第1章'), '正文导出没有第 1 章')
      assert(!content.includes('冲突设定'), '正文导出包含了未签收草稿内容')
      const downloadPromise = page.waitForEvent('download')
      await dialog.getByRole('button', { name: /下载 Markdown/ }).click()
      const download = await downloadPromise
      assert(download.suggestedFilename().endsWith('.md'), `下载文件名不是 .md：${download.suggestedFilename()}`)
      const saved = await download.path()
      const downloaded = await readFile(saved, 'utf8')
      assert(downloaded.startsWith('#'), '下载内容不是 Markdown 标题开头')
      assert(downloaded.includes('第 1 章') || downloaded.includes('第1章'), '下载正文缺少已签收章节')
      await dialog.getByRole('tab', { name: /检查报告/ }).click()
      await page.waitForFunction(
        () => (document.querySelector('pre[aria-label="导出预览"]')?.textContent || '').length > 50,
        null,
        { timeout: 15000 },
      )
      await dialog.getByRole('button', { name: '关闭', exact: true }).click()
    })

    await step('未保存守卫：取消、保存并继续、放弃并继续', async () => {
      await waitEditor()
      await expectEditorContains('冲突设定')
      await editor.fill((await editor.inputValue()) + '\n\n守卫测试。')
      await page.locator('button[aria-label^="第1章 "]').first().click()
      let guard = page.getByRole('dialog', { name: /未保存/ })
      await guard.waitFor()
      await guard.getByRole('button', { name: '取消' }).click()
      await waitEditor()
      assert((await editor.inputValue()).includes('守卫测试。'), '取消守卫后草稿丢失')
      assert((await titleInput.inputValue()) === '旧渡口', '取消守卫后不应切换章节')

      await page.locator('button[aria-label^="第1章 "]').first().click()
      guard = page.getByRole('dialog', { name: /未保存/ })
      await guard.waitFor()
      await guard.getByRole('button', { name: '保存并继续' }).click()
      await page.locator('input[aria-label="章节标题"]').waitFor({ timeout: 15000 })
      await page.waitForFunction(
        () => document.querySelector('input[aria-label="章节标题"]')?.value === '雾里来客',
        null,
        { timeout: 15000 },
      )
      await clickChapter(3)
      await expectEditorContains('守卫测试。')

      await editor.fill((await editor.inputValue()) + '\n\n守卫二。')
      await page.locator('button[aria-label^="第1章 "]').first().click()
      guard = page.getByRole('dialog', { name: /未保存/ })
      await guard.waitFor()
      await guard.getByRole('button', { name: '放弃修改并继续' }).click()
      await page.waitForFunction(
        () => document.querySelector('input[aria-label="章节标题"]')?.value === '雾里来客',
        null,
        { timeout: 15000 },
      )
      await clickChapter(3)
      await expectEditorContains('守卫测试。')
      assert(!(await editor.inputValue()).includes('守卫二。'), '放弃修改后正文未回退')
    })

    await step('新建作品/新建章节/切换作品', async () => {
      await page.locator('.header-main').getByRole('button', { name: '新建作品' }).click()
      let dialog = page.getByRole('dialog', { name: '新建作品' })
      await dialog.waitFor()
      await dialog.locator('#new-project-title').fill('验收测试作品')
      await dialog.locator('#new-project-genre').fill('测试')
      await dialog.getByRole('button', { name: '创建作品' }).click()
      await page.waitForFunction(
        () =>
          document
            .querySelector('select[aria-label="切换作品"]')
            ?.selectedOptions?.[0]?.textContent?.includes('验收测试作品') ?? false,
        null,
        { timeout: 10000 },
      )
      assert((await page.locator('select[aria-label="切换作品"] option:checked').innerText()).includes('验收测试作品'), '新作品未自动切换')

      await page.locator('.header-main').getByRole('button', { name: '新建章节' }).click()
      dialog = page.getByRole('dialog', { name: '新建章节' })
      await dialog.waitFor()
      await dialog.locator('#new-chapter-title').fill('第一章 试写')
      await dialog.getByRole('button', { name: '创建章节' }).click()
      await waitEditor()
      assert((await editor.inputValue()) === '', '新章节正文应为空')
      assert((await titleInput.inputValue()) === '第一章 试写', '新章节标题未载入')

      await page.locator('select[aria-label="切换作品"]').selectOption('proj-wudeng')
      await page.waitForFunction(
        () => document.querySelectorAll('ul[aria-label="章节列表"] > li').length === 3,
        null,
        { timeout: 15000 },
      )
      await page.locator('button[aria-label^="第1章 "]').first().waitFor({ timeout: 10000 })
      assert((await page.locator('ul[aria-label="章节列表"] > li').count()) === 3, '切回样例后章节数不对')
      await page.locator('select[aria-label="切换作品"]').selectOption({ label: '验收测试作品' })
      await page.waitForFunction(
        () => document.querySelector('input[aria-label="章节标题"]')?.value === '第一章 试写',
        null,
        { timeout: 15000 },
      )
    })

    await step('未保存守卫：新建章节先确认，取消不丢草稿、保存后切换', async () => {
      await waitEditor()
      await editor.fill((await editor.inputValue()) + '\n\n新建守卫草稿。')
      const createButton = () => page.getByRole('dialog', { name: '新建章节' }).getByRole('button', { name: '创建章节' })

      await page.locator('.header-main').getByRole('button', { name: '新建章节' }).click()
      let dialog = page.getByRole('dialog', { name: '新建章节' })
      await dialog.locator('#new-chapter-title').fill('守卫新章')
      await createButton().click()

      let guard = page.getByRole('dialog', { name: /未保存/ })
      await guard.waitFor()
      await guard.getByRole('button', { name: '取消' }).click()
      assert(await dialog.isVisible(), '守卫取消后新建章节对话框应保留')
      assert((await dialog.locator('#new-chapter-title').inputValue()) === '守卫新章', '守卫取消后表单内容丢失')
      assert((await page.locator('ul[aria-label="章节列表"] > li').count()) === 1, '守卫取消后不应新建章节')
      assert((await editor.inputValue()).includes('新建守卫草稿。'), '守卫取消后草稿丢失')

      await createButton().click()
      guard = page.getByRole('dialog', { name: /未保存/ })
      await guard.waitFor()
      await guard.getByRole('button', { name: '保存并继续' }).click()
      await page.waitForFunction(
        () => document.querySelector('input[aria-label="章节标题"]')?.value === '守卫新章',
        null,
        { timeout: 15000 },
      )
      assert((await page.locator('ul[aria-label="章节列表"] > li').count()) === 2, '守卫确认后章节未创建')
      await clickChapter(1)
      await expectEditorContains('新建守卫草稿。')
    })

    await step('桌面 1440x900：无横向溢出、关键按钮可达、console 干净', async () => {
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
      assert(overflow <= 1, `桌面横向溢出 ${overflow}px`)
      const box = await page.locator('.editor-toolbar').boundingBox()
      assert(box && box.y + box.height <= 900, '编辑器工具栏不可达')
      assert(consoleErrors.length === 0, `console error: ${consoleErrors.join(' | ')}`)
      assert(pageErrors.length === 0, `pageerror: ${pageErrors.join(' | ')}`)
    })

    await step('未保存守卫：新建作品先确认，取消保留当前项目、保存后切换', async () => {
      await waitEditor()
      await editor.fill((await editor.inputValue()) + '\n\n作品守卫草稿。')
      const openNewProject = () => page.locator('.header-main').getByRole('button', { name: '新建作品' }).click()
      const createButton = () =>
        page.getByRole('dialog', { name: '新建作品' }).getByRole('button', { name: '创建作品' })

      await openNewProject()
      let dialog = page.getByRole('dialog', { name: '新建作品' })
      await dialog.locator('#new-project-title').fill('守卫新作品')
      await createButton().click()
      let guard = page.getByRole('dialog', { name: /未保存/ })
      await guard.waitFor()
      await guard.getByRole('button', { name: '取消' }).click()
      assert(await dialog.isVisible(), '守卫取消后新建作品对话框应保留')
      assert(
        (await page.locator('select[aria-label="切换作品"] option:checked').innerText()).includes('验收测试作品'),
        '守卫取消后不应切换作品',
      )
      assert((await editor.inputValue()).includes('作品守卫草稿。'), '守卫取消后当前草稿丢失')

      await createButton().click()
      guard = page.getByRole('dialog', { name: /未保存/ })
      await guard.waitFor()
      await guard.getByRole('button', { name: '保存并继续' }).click()
      await page.waitForFunction(
        () =>
          document
            .querySelector('select[aria-label="切换作品"]')
            ?.selectedOptions?.[0]?.textContent?.includes('守卫新作品') ?? false,
        null,
        { timeout: 15000 },
      )
    })

    await step('移动端 390x844：抽屉可开合、无横向溢出、核心操作可达', async () => {
      const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: 'zh-CN', isMobile: true, hasTouch: true })
      const mp = await mobile.newPage()
      const mobileErrors = []
      mp.on('console', (msg) => {
        if (msg.type() === 'error' && !/favicon\.ico/i.test(msg.text())) mobileErrors.push(msg.text())
      })
      mp.on('pageerror', (error) => mobileErrors.push(String(error)))
      await fetch(`${BASE}/__fixture/reset`, { method: 'POST' })
      await mp.goto(BASE + '?view=write', { waitUntil: 'domcontentloaded' })
      await mp.locator('textarea[aria-label="章节正文"]').waitFor({ timeout: 15000 })
      assert((await mp.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)) <= 1, '移动端横向溢出')

      await mp.locator('button[aria-label="打开章节导航"]').click()
      const nav = mp.getByRole('dialog', { name: '作品与章节导航' })
      await nav.waitFor()
      await nav.locator('button[aria-label^="第2章 "]').click()
      await mp.locator('input[aria-label="章节标题"]').waitFor()
      assert((await mp.locator('input[aria-label="章节标题"]').inputValue()) === '灯下无人', '移动端章节切换失败')

      await mp.locator('button[aria-label="展开右侧面板"]').last().click()
      const right = mp.getByRole('dialog', { name: '章节辅助面板' })
      await right.waitFor()
      await right.getByRole('tab', { name: /检查与签收/ }).click()
      await right.getByRole('button', { name: '运行检查' }).waitFor()
      await right.getByRole('button', { name: '关闭' }).click()

      await mp.locator('button[aria-label="打开章节导航"]').click()
      await nav.waitFor()
      await nav.getByRole('button', { name: '关闭' }).click()
      assert((await mp.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)) <= 1, '抽屉开合后横向溢出')
      assert(mobileErrors.length === 0, `移动端 console/pageerror: ${mobileErrors.join(' | ')}`)
      await mobile.close()
    })

    await step('收尾：桌面会话无 console error / pageerror', async () => {
      assert(consoleErrors.length === 0, `console error: ${consoleErrors.join(' | ')}`)
      assert(pageErrors.length === 0, `pageerror: ${pageErrors.join(' | ')}`)
    })

    await context.close()
  } finally {
    if (browser) await browser.close().catch(() => {})
    if (server) {
      server.kill()
      await delay(300)
    }
  }
}

main()
  .then(() => {
    process.stdout.write(`\n${failures === 0 ? 'PASS' : 'FAIL'}: ${steps - failures}/${steps} 步通过${REAL ? '（REAL 只读）' : ''}\n`)
    process.exitCode = failures === 0 ? 0 : 1
  })
  .catch((error) => {
    console.error(`\n测试中止：${error?.stack || error}`)
    process.exitCode = 1
  })
