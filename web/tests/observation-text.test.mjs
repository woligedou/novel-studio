import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

// 直接执行显示层解析器，锁定流片边界与误分段；不请求模型、不修改日志原文。
const source = readFileSync(new URL('../src/v2/observationText.ts', import.meta.url), 'utf8')
const output = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText
const module = { exports: {} }
new Function('exports', 'module', output)(module.exports, module)
const { splitObservationText: split } = module.exports

assert.deepEqual(split('', true), [])
assert.deepEqual(split('第一段\r\n仍在第一段\r\n\r\n第二段', false).map(b => b.text), ['第一段\r\n仍在第一段', '第二段'])
assert.deepEqual(split('# 标题\n\n正文\n---\n【场景任务】\n**角色状态**\n1. 借宿\n- 不交钥匙\n一、条件\n> 原话\n', false).map(b => b.kind), ['heading', 'paragraph', 'separator', 'heading', 'heading', 'item', 'item', 'item', 'quote'])
for (const marker of ['---', '***', '___', '===', '───', '━━━', '- - -', '* * *', '_ _ _']) {
  assert.equal(split(marker + '\n', true)[0].kind, 'separator', marker)
}
const partial = '已收到。\n\n--'
assert.equal(split(partial, true).at(-1).text, '--')
assert.equal(split(partial + '-', true).at(-1).kind, 'paragraph', '未结束的分隔线还可能续成正文')
assert.equal(split(partial + '-\n', true).at(-1).kind, 'separator')
assert.equal(split(partial + '-', false).at(-1).kind, 'separator', '结束时识别无尾换行的分隔线')
assert.equal(split('--还没说完', false)[0].text, '--还没说完')
const literal = '1.5 秒，a---b，key:value。\n<img src=x onerror=alert(1)>\n字面量\\n不作换行。'
assert.equal(split(literal, false).length, 1)
assert.equal(split(literal, false)[0].text, literal)
const fenced = '```text\n# 字面标题\n---\n- 原样列表\n```\n\n后续正文'
assert.deepEqual(split(fenced, false).map(b => b.kind), ['code', 'paragraph'])
assert.equal(split(fenced, false)[0].text, fenced.split('\n\n')[0])
assert.equal(split('````\n```\n---\n````\n', false).length, 1, '较短围栏不关闭代码块')
assert.equal(split('```\n---\n```', true)[0].kind, 'code', '关闭围栏可以跨流片')
const prefix = '# 固定标题\n\n正文\n\n---\n'
const completedBlocks = split(prefix, true)
for (let i = 0; i <= 10; i++) {
  assert.deepEqual(split(prefix + '尾部内容持续增长中。'.slice(0, i), true).slice(0, completedBlocks.length), completedBlocks, '已完成区段不因尾部追加而重建')
}
assert.deepEqual(split('{"content":"第一段\\n\\n第二段","notes":[]}', false).map(b => b.kind), ['paragraph'], '不擅自解码结构化稿件或转义字符')
console.log('PASS observation text: delimiters, headings, lists, raw characters, fenced text, partial lines, stable completed blocks')
