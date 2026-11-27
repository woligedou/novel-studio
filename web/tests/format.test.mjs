import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import ts from 'typescript'

// 轻量单测：把真实的 src/lib/format.ts 转成 CommonJS 后直接执行，
// 不启动浏览器，专门锁定真实后端的 verdict 词表（clean/issues_found/insufficient）。
const source = fs.readFileSync(new URL('../src/lib/format.ts', import.meta.url), 'utf8')
const output = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText
const module = { exports: {} }
const require = createRequire(import.meta.url)
new Function('exports', 'require', 'module', output)(module.exports, require, module)
const { verdictMeta, commitGate, composeFactSummary } = module.exports

const check = (verdict, issues = []) => ({
  id: 'check-test',
  chapter_id: 'chapter-test',
  revision: 1,
  content_hash: 'hash',
  world_revision: 1,
  verdict,
  coverage: {},
  issues,
  created_at: '2026-11-11T00:00:00Z',
})

assert.equal(verdictMeta('clean').label, '通过')
assert.equal(verdictMeta('clean').tone, 'ok')
assert.equal(verdictMeta('issues_found').label, '有问题')
assert.equal(verdictMeta('issues_found').tone, 'warn')
assert.equal(verdictMeta('warn').label, '有警告')
assert.equal(verdictMeta('insufficient').tone, 'warn')

assert.equal(commitGate(check('clean')), 'ok')
assert.equal(commitGate(check('issues_found')), 'ack')
assert.equal(commitGate(check('insufficient')), 'ack')
assert.equal(commitGate(check('fail')), 'blocked')
assert.equal(commitGate(check('issues_found', [{ severity: 'error' }])), 'blocked')
assert.equal(commitGate(check('issues_found', [{ severity: 'info' }])), 'ack')
assert.equal(commitGate(null), 'blocked')

// 记忆事实回退：content 为空但存在 subject/predicate/object 时必须组合成可读文本。
assert.equal(
  composeFactSummary({ content: '', subject: '沈砚', predicate: '持有', object: '半枚铜钥匙' }),
  '沈砚 持有 半枚铜钥匙',
)
assert.equal(
  composeFactSummary({ content: '既有正文优先', subject: '沈砚', predicate: '持有', object: '钥匙' }),
  '',
)
assert.equal(
  composeFactSummary({ subject: { name: '林晚' }, relation: '属于', object: { name: '守灯人' } }),
  '林晚 属于 守灯人',
)
assert.equal(composeFactSummary({ content: '', entity: '雾灯镇', attribute: '灯数', value: '七' }), '雾灯镇 灯数 七')
assert.equal(composeFactSummary({ content: '' }), '')

console.log('PASS: format 单测 18 项断言（verdict 词表 + 记忆事实回退）')
