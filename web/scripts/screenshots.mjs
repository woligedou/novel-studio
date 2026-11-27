#!/usr/bin/env node
/**
 * Screenshot + visual acceptance harness.
 *
 *   node scripts/screenshots.mjs            # real backend (proxy 127.0.0.1:8765)
 *   node scripts/screenshots.mjs --fixture  # isolated fixture data (tests only)
 *
 * Requires `npm run build` first. Screenshots land in web/artifacts.
 * Checks per viewport: no horizontal overflow, key actions reachable,
 * no console error / pageerror / failed same-origin request.
 */
import { spawn } from 'node:child_process'
import fs from 'node:fs/promises'
import path from 'node:path'
import { chromium } from 'playwright-core'

const REAL = !process.argv.includes('--fixture')
const PORT = REAL ? 4201 : 4202
const BASE = `http://127.0.0.1:${PORT}`
const ROOT = process.cwd()
const ARTIFACTS = path.join(ROOT, 'artifacts')
const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const EDGE = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'

const results = []
let failures = 0
let browser = null
let server = null

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function waitHealth() {
  for (let i = 0; i < 100; i += 1) {
    try {
      const response = await fetch(`${BASE}/api/health`)
      if (response.ok) return
    } catch {
      /* retry */
    }
    await delay(200)
  }
  throw new Error(`服务未在 ${BASE} 就绪`)
}

async function ensureServer() {
  server = spawn(process.execPath, ['scripts/serve.mjs', REAL ? '--real' : '--fixture', '--port', String(PORT)], {
    cwd: ROOT,
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  server.stdout.on('data', () => {})
  server.stderr.on('data', (chunk) => process.stderr.write(`[server] ${chunk}`))
  await waitHealth()
}

async function launchBrowser() {
  for (const executablePath of [CHROME, EDGE]) {
    try {
      return await chromium.launch({ executablePath, headless: true })
    } catch {
      /* try next */
    }
  }
  throw new Error('未找到可用的本机 Chrome/Edge')
}

function check(condition, message) {
  if (condition) {
    results.push(`  ✓ ${message}`)
  } else {
    failures += 1
    results.push(`  ✗ ${message}`)
  }
}

async function assertNoOverflow(page, label) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  )
  check(overflow <= 1, `${label} 无横向溢出（overflow=${overflow}px）`)
}

async function clickable(page, locator, label) {
  const visible = await locator.isVisible().catch(() => false)
  if (!visible) {
    check(false, `${label} 可见`)
    return
  }
  const box = await locator.boundingBox()
  const viewport = page.viewportSize()
  const inViewport =
    !!box &&
    box.x >= -1 &&
    box.y >= -1 &&
    box.x + box.width <= viewport.width + 1 &&
    box.y + box.height <= viewport.height + 1
  check(inViewport, `${label} 在视口内可点（box=${box ? `${Math.round(box.x)},${Math.round(box.y)},${Math.round(box.width)}x${Math.round(box.height)}` : 'null'}）`)
  if (!inViewport) return
  const hit = await page.evaluate(({ x, y }) => {
    const element = document.elementFromPoint(x, y)
    return !!element && !document.elementsFromPoint(x, y).some((item) => item.classList?.contains('drawer-backdrop'))
  }, { x: box.x + box.width / 2, y: box.y + box.height / 2 })
  check(hit, `${label} 未被遮挡`)
}

async function shot(page, name) {
  const file = path.join(ARTIFACTS, `${name}.png`)
  // 等待 Radix 对话框/抽屉入场动画结束，避免截到半透明中间帧。
  await page.waitForTimeout(280)
  await page.screenshot({ path: file, fullPage: false })
  results.push(`  · screenshot ${file}`)
}

function watch(page, label) {
  const errors = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      errors.push(`console: ${msg.text()} @ ${msg.location().url || 'unknown'}`)
    }
  })
  page.on('pageerror', (error) => errors.push(`pageerror: ${String(error)}`))
  page.on('requestfailed', (request) => {
    if (!request.url().startsWith(BASE)) return
    errors.push(`requestfailed: ${request.method()} ${request.url()} ${request.failure()?.errorText || ''}`)
  })
  page.on('response', (response) => {
    if (response.url().startsWith(BASE) && response.status() >= 400) {
      errors.push(`http ${response.status()}: ${response.url()}`)
    }
  })
  return { label, errors }
}

async function main() {
  await fs.mkdir(ARTIFACTS, { recursive: true })
  await ensureServer()
  browser = await launchBrowser()

  const desktop = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' })
  const page = await desktop.newPage()
  const errors = watch(page, 'desktop')
  await page.goto(BASE + '?view=write', { waitUntil: 'domcontentloaded' })
  await page.locator('.app-header').waitFor({ timeout: 15000 })
  const editor = page.locator('textarea[aria-label="章节正文"]')
  const hasChapter = await editor.isVisible().catch(() => false)
  if (!hasChapter) {
    await page.locator('.empty-state, .editor-empty').first().waitFor({ timeout: 10000 }).catch(() => {})
  }

  console.log(`\n▶ 桌面 1440x900（${REAL ? '真实后端' : 'fixture'}）`)
  await assertNoOverflow(page, '写作视图')
  await shot(page, 'desktop-1440-write')
  const header = page.locator('.header-main')
  await clickable(page, header.getByRole('button', { name: /AI 设置/ }), 'AI 设置')
  await clickable(page, header.getByRole('button', { name: /导出作品与检查报告/ }), '导出')
  await clickable(page, header.getByRole('button', { name: '新建作品' }), '新建作品')
  if (hasChapter) {
    await clickable(page, page.getByRole('button', { name: '保存草稿' }), '保存草稿')
    await clickable(page, page.getByRole('button', { name: '运行检查' }).first(), '运行检查')
  }

  await page.locator('.header-main .view-tabs').getByRole('button', { name: '规划', exact: true }).click()
  await page.locator('#plan-title').waitFor({ timeout: 10000 })
  await assertNoOverflow(page, '规划视图')
  await shot(page, 'desktop-1440-plan')
  await clickable(page, page.getByRole('button', { name: '保存规划' }).first(), '保存规划')

  await page.locator('.header-main .view-tabs').getByRole('button', { name: '记忆', exact: true }).click()
  await page.locator('select#memory-holder').waitFor({ timeout: 10000 })
  await assertNoOverflow(page, '记忆视图')
  await shot(page, 'desktop-1440-memory')

  await page.locator('.header-main').getByRole('button', { name: /AI 设置/ }).click()
  const ai = page.getByRole('dialog', { name: /AI/ })
  await ai.waitFor()
  await shot(page, 'desktop-1440-ai-settings')
  await clickable(page, ai.getByRole('button', { name: '保存设置' }), 'AI 设置保存')
  await ai.getByRole('button', { name: '取消', exact: true }).click()

  await page.locator('.header-main .view-tabs').getByRole('button', { name: '写作', exact: true }).click()
  await page.locator('.header-main').getByRole('button', { name: /导出作品与检查报告/ }).click()
  const exportDialog = page.getByRole('dialog', { name: '导出' })
  await exportDialog.waitFor()
  const preview = exportDialog.locator('pre[aria-label="导出预览"]')
  await preview.waitFor({ timeout: 20000 })
  check((await preview.innerText()).length > 20, '导出预览有内容')
  await shot(page, 'desktop-1440-export')
  await exportDialog.getByRole('button', { name: '关闭', exact: true }).click()

  if (hasChapter) {
    const checkTab = page.getByRole('tab', { name: /检查与签收/ })
    if (await checkTab.isVisible().catch(() => false)) {
      await checkTab.click()
      await page.waitForTimeout(300)
      await shot(page, 'desktop-1440-check')
    }
  }

  console.log(results.join('\n'))
  check(errors.errors.length === 0, `桌面 console/pageerror/HTTP 错误为 0：${errors.errors.slice(0, 5).join(' | ')}`)
  await desktop.close()

  const mobileCtx = await browser.newContext({
    viewport: { width: 390, height: 844 },
    locale: 'zh-CN',
    isMobile: true,
    hasTouch: true,
  })
  const mp = await mobileCtx.newPage()
  const mobileErrors = watch(mp, 'mobile')
  const mobileStart = results.length
  await mp.goto(BASE, { waitUntil: 'domcontentloaded' })
  await mp.locator('.app-header').waitFor({ timeout: 15000 })
  await assertNoOverflow(mp, '移动端写作视图')
  await shot(mp, 'mobile-390-write')
  await clickable(mp, mp.locator('button[aria-label="打开章节导航"]'), '打开章节导航')
  await clickable(mp, mp.locator('button[aria-label="展开右侧面板"]').last(), '展开右侧面板')

  await mp.locator('button[aria-label="打开章节导航"]').click()
  const nav = mp.getByRole('dialog', { name: '作品与章节导航' })
  await nav.waitFor()
  await shot(mp, 'mobile-390-nav')
  check(await nav.getByRole('button', { name: '关闭' }).isVisible(), '移动端导航抽屉有关闭按钮')
  await nav.getByRole('button', { name: '关闭' }).click()

  await mp.locator('button[aria-label="展开右侧面板"]').last().click()
  const right = mp.getByRole('dialog', { name: '章节辅助面板' })
  await right.waitFor()
  await shot(mp, 'mobile-390-panel')
  await right.getByRole('button', { name: '关闭' }).click()

  await assertNoOverflow(mp, '移动端抽屉开合后')
  check(mobileErrors.errors.length === 0, `移动端 console/pageerror/HTTP 错误为 0：${mobileErrors.errors.slice(0, 5).join(' | ')}`)
  console.log(results.slice(mobileStart).join('\n'))
  await mobileCtx.close()
}

main()
  .then(() => {
    console.log(`\n${failures === 0 ? 'PASS' : 'FAIL'}: ${results.filter((line) => line.trim().startsWith('✓')).length} 项通过，${failures} 项失败`)
    process.exitCode = failures === 0 ? 0 : 1
  })
  .catch((error) => {
    console.error(`\n截图/视觉验收中止：${error?.stack || error}`)
    process.exitCode = 1
  })
  .finally(async () => {
    if (browser) await browser.close().catch(() => {})
    if (server) {
      server.kill()
      await delay(300)
    }
  })
