// 三协议真实宿主工具循环：规则全文、人物分页/续读，以及最终业务审查。
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdtempSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
import { answerMemoryTools, memoryRequest } from './memory-tools-fixture.mjs'

const root = path.resolve(process.cwd(), '..')
const temp = mkdtempSync(path.join(root, '.nstest-memory-protocols-'))
const requests = []
const upstream = createServer(async (req, res) => {
  let raw = ''; for await (const chunk of req) raw += chunk
  const body = JSON.parse(raw)
  const { protocol, prompt } = memoryRequest(body)
  assert.equal(prompt, '协议夹具必须完成真实记忆核对。')
  requests.push(protocol)
  if (answerMemoryTools(body, res)) return
  res.writeHead(200, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify(protocol === 'anthropic' ? { content: [{ type: 'text', text: '核对完成' }], stop_reason: 'end_turn' }
    : protocol === 'gemini' ? { candidates: [{ content: { role: 'model', parts: [{ text: '核对完成' }] }, finishReason: 'STOP' }] }
      : { choices: [{ message: { role: 'assistant', content: '核对完成' }, finish_reason: 'stop' }] }))
})
try {
  upstream.listen(0, '127.0.0.1'); await once(upstream, 'listening')
  const child = spawn(process.env.PYTHON || 'C:/Users/lenovo/py312/python.exe', ['-X', 'utf8', '-c', `
import sys
from pathlib import Path
from novel_studio.service import Service
from novel_studio.v2 import agent_memory, agent_runtime
svc=Service(Path(sys.argv[1]))
try:
    pid=svc.create_project({'title':'三协议工具夹具','premise':'协议测试', 'characters':[
        {'id':str(i),'name':'人物'+str(i),'description':'长资料'*660 if i==0 else '知'*1800} for i in range(7)]})['id']
    rule=svc.v2.save_memory_rule(pid,{'title':'长规则','content':'规则全文'*2300})['entries'][0]
    for protocol in ('openai-chat','anthropic','gemini'):
        session=agent_memory.MemorySession(svc.db,pid,protocol,'voice')
        result=agent_runtime.complete(route={'protocol':protocol,'base_url':sys.argv[2], 'model':'fixture',
            'api_key':'local-only','temperature':0,'timeout':10},system_prompt='受控测试',
            prompt='协议夹具必须完成真实记忆核对。',memory=session)
        assert result['content']=='核对完成',result
        with svc.db.read() as conn: session.validate(conn,result['content'])
        audit=session.audit()
        assert audit['status']=='ready' and audit['read_rule_ids']==[rule['id']],audit
        assert audit['tool_events']==7,audit
        print(protocol,audit)
finally:
    svc.close()
`, temp, `http://127.0.0.1:${upstream.address().port}/v1`], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
  let output = ''; child.stdout.on('data', b => { output += b }); child.stderr.on('data', b => { output += b })
  const [code] = await once(child, 'exit')
  assert.equal(code, 0, output)
  for (const protocol of ['openai-chat', 'anthropic', 'gemini']) assert.equal(requests.filter(p => p === protocol).length, 4)
  console.log(output + 'PASS: three real protocol loops, full rule read, character pagination and continuation')
} finally {
  upstream.closeAllConnections(); await new Promise(resolve => upstream.close(resolve))
  assert(path.dirname(temp) === root && path.basename(temp).startsWith('.nstest-memory-protocols-'))
  rmSync(temp, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 })
}
