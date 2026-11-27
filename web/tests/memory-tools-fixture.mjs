// 受控上游仍须让宿主执行真实工具；最终文稿由各业务脚本提供。
import assert from 'node:assert/strict'

export function memoryRequest(body) {
  const protocol = body.contents ? 'gemini' : typeof body.system === 'string' ? 'anthropic' : 'openai-chat'
  const messages = body.contents || body.messages || []
  const system = protocol === 'gemini' ? body.systemInstruction.parts.map(p => p.text || '').join('') : body.system || messages[0]?.content || ''
  const first = messages.find(m => m.role === 'user')
  const prompt = protocol === 'gemini' ? first.parts.map(p => p.text || '').join('') : first?.content
  const declarations = protocol === 'gemini' ? body.tools?.[0]?.functionDeclarations : body.tools
  const available = new Set((declarations || []).map(t => (t.function || t).name))
  const results = []
  const calls = new Map()
  const geminiCalls = new Map()
  for (const message of messages) {
    for (const call of message.tool_calls || []) calls.set(call.id, { name: call.function.name, args: JSON.parse(call.function.arguments) })
    if (message.role === 'tool') results.push({ ...calls.get(message.tool_call_id), value: JSON.parse(message.content) })
    for (const block of Array.isArray(message.content) ? message.content : []) {
      if (block.type === 'tool_use') calls.set(block.id, { name: block.name, args: block.input })
      if (block.type === 'tool_result') results.push({ ...calls.get(block.tool_use_id), value: JSON.parse(block.content) })
    }
    for (const part of message.parts || []) {
      if (part.functionCall) {
        const { name, args } = part.functionCall
        if (!geminiCalls.has(name)) geminiCalls.set(name, [])
        geminiCalls.get(name).push({ name, args })
      }
      if (part.functionResponse) results.push({ ...geminiCalls.get(part.functionResponse.name)?.shift(), value: part.functionResponse.response })
    }
  }
  return { protocol, system, prompt, available, results }
}

export function toolEnvelope(protocol, calls) {
  if (protocol === 'anthropic') return { type: 'message', role: 'assistant', content: calls.map(({ id, name, args }) => ({ type: 'tool_use', id, name, input: args })), stop_reason: 'tool_use', usage: { input_tokens: 11, output_tokens: 22 } }
  if (protocol === 'gemini') return { candidates: [{ content: { role: 'model', parts: calls.map(({ name, args }) => ({ functionCall: { name, args } })) }, finishReason: 'STOP' }], usageMetadata: { promptTokenCount: 11, candidatesTokenCount: 22, totalTokenCount: 33 } }
  return { choices: [{ message: { role: 'assistant', tool_calls: calls.map(({ id, name, args }) => ({ id, type: 'function', function: { name, arguments: JSON.stringify(args) } })) }, finish_reason: 'tool_calls' }], usage: { prompt_tokens: 11, completion_tokens: 22, total_tokens: 33 } }
}

export function answerMemoryTools(body, res, { historyQuery = 'premise' } = {}) {
  const { protocol, available, results } = memoryRequest(body)
  if (!available.size) return false // 样本和连接测试原本不走 Agent 工具协议。
  const pending = []
  const add = (name, args) => pending.push({ id: `fixture-${results.length}-${pending.length}`, name, args })
  const latest = name => results.filter(r => r.name === name).at(-1)
  if (!results.length) {
    if (available.has('memory_rules')) add('memory_rules', {})
    add('memory_search', { scope: 'history', query: available.has('memory_rules') ? historyQuery : 'target_prose' })
    if (available.has('memory_character_state')) add('memory_character_state', {})
  } else {
    for (const result of results) assert(result.name && result.value, '工具回执须对应此前真实调用')
    const rules = latest('memory_rules')?.value.required_ids || []
    const reads = results.filter(r => r.name === 'memory_read')
    const read = (id, offset = 0) => add('memory_read', { ids: [id], offset, limit: 8000 })
    for (const id of rules) if (!reads.some(r => r.args.ids.includes(id))) read(id)
    const characters = latest('memory_character_state')
    if (characters?.value.next_offset != null) add('memory_character_state', { offset: characters.value.next_offset })
    const items = new Map()
    for (const result of results.filter(r => ['memory_read', 'memory_character_state'].includes(r.name))) {
      for (const item of result.value.items) items.set(item.id, item)
    }
    for (const item of items.values()) if (item.truncated) read(item.id, item.next_offset)
    const history = latest('memory_search')
    if (history?.value.coverage === 'insufficient') {
      // 有数据但零命中不能算完成；覆盖已知夹具资料入口，不伪造 empty/审查回执。
      const tried = new Set(results.filter(r => r.name === 'memory_search').map(r => r.args.query))
      const query = ['world', 'premise', '第', 'target_prose', 'disclosed_prose', '已确认规划'].find(q => !tried.has(q))
      assert(query, '夹具无法检索历史资料，应补充明确查询词')
      add('memory_search', { scope: 'history', query })
    }
  }
  if (!pending.length) return false
  res.writeHead(200, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify(toolEnvelope(protocol, pending)))
  return true
}
export const initialDesign = {characters:[{profile_id:null,name:'旅人',modules:{核心内核:'守诺',身份定位:'修理匠',外在具象:'语速慢',能力与边界:'没有钥匙',关系网络:'欠主人一诺',成长弧线:'计划直面代价',专属记忆锚点:'设计信物：旧工具'}}],constraints:'保留借宿边界',conflicts:'无',world_handoff:'核对物资',book_handoff:'整合抉择'}
