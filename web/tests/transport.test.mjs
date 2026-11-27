import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const cache = new Map()
function load(file) {
  file = path.resolve(file)
  if (cache.has(file)) return cache.get(file).exports
  const module = { exports: {} }
  cache.set(file, module)
  const output = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  new Function('exports', 'require', 'module', output)(module.exports, (name) =>
    name.startsWith('.') ? load(path.resolve(path.dirname(file), name + '.ts')) : require(name), module)
  return module.exports
}
const { api, ApiError } = load(fileURLToPath(new URL('../src/api.ts', import.meta.url)))
const { request } = load(fileURLToPath(new URL('../src/v2/api.ts', import.meta.url)))
const { fetchJson } = load(fileURLToPath(new URL('../src/lib/transport.ts', import.meta.url)))
const original = globalThis.fetch
let assertions = 0
try {
  for (const invoke of [() => api.health(), () => request('/health')]) {
    for (const [reply, status, code] of [
      [() => { throw new TypeError('network') }, 0, 'NETWORK_ERROR'],
      [() => new Response('<html>proxy</html>', { status: 502 }), 502, 'HTTP_502'],
      [() => new Response(JSON.stringify({ error: { code:'BUSY', message:'忙', details:{ running:true } } }), { status:409 }), 409, 'BUSY'],
      [() => new Response('<html>proxy</html>', { status:200, headers:{ 'Content-Type':'text/html' } }), 200, 'INVALID_JSON'],
      [() => new Response('{broken', { headers:{ 'Content-Type':'application/json' } }), 200, 'INVALID_JSON'],
    ]) {
      globalThis.fetch = async () => reply()
      await assert.rejects(invoke, (error) => error instanceof ApiError && error.status === status && error.code === code)
      assertions++
    }
    globalThis.fetch = async () => new Response(null, { status:204 })
    assert.equal(await invoke(), undefined)
    assertions++
  }
  globalThis.fetch = async (url, init) => {
    assert.equal(url, '/api/v2/test')
    assert.equal(init.method, 'POST')
    assert.equal(init.body, '{"value":1}')
    assert.equal(init.headers.get('content-type'), 'application/json')
    assert.equal(init.headers.get('accept'), 'application/json')
    return new Response('{"ok":true}')
  }
  assert.deepEqual(await request('/test','POST',{ value:1 }), { ok:true })
  globalThis.fetch = async () => new Response('{"projects":[],"active_project_id":null,"ai":{}}')
  assert.deepEqual((await api.bootstrap()).projects, [])
  globalThis.fetch = async (url, init) => {
    assert.equal(init.headers.get('X-Custom'), 'kept')
    return new Response('{}')
  }
  await fetchJson('/custom', { headers:new Headers({ 'X-Custom':'kept' }) })
  console.log(`transport: ${assertions} error/204 cases and JSON, normalize, headers passed`)
} finally {
  globalThis.fetch = original
}
