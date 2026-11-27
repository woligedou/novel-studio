"""带宿主记忆工具的协议续接循环；模型不能自行伪造工具执行回执。"""
from __future__ import annotations

import json

from ..errors import ApiError, ai_remote_error
from . import upstream
from .streaming import StreamAccumulator, request_stream

MAX_TOOL_ROUNDS = 4
MAX_TOOL_OPERATIONS = 16
TOOL_CONTRACT_VERSION = 'memory-navigation-2026-11-18'

TOOL_SCHEMAS = [
    {"name": "memory.search", "description": "按作品、任务岗位、章前时点检索。history的索引正文/确认记忆支持多词或短语相关检索；设置、确认规划、工作记录按空白分词任一词匹配。只有设置或无资料时history返回empty覆盖，仍返回匹配设置。lmem_用memory.read展开，chapter_record_id读整章。无命中不等于不存在；未索引正文降级原文子串。规则、人物及独立读者保留连续文本匹配。", "parameters": {"type": "object", "properties": {"scope": {"type": "string", "enum": ["history", "characters", "rules", "all"]}, "query": {"type": "string"}, "offset": {"type": "integer", "minimum": 0}}, "required": ["scope", "query"]}},
    {"name": "memory.rules", "description": "列出本任务适用的小说规则；随后须用 memory.read 读取全文。", "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "memory.character_state", "description": "读取人物设定以及按归属隔离的已知、未知和误信。人物必查先用空对象 {}，省略 holder 以分页读取全部可见人物；参数错误时按回执 next 纠正。", "parameters": {"type": "object", "properties": {"holder": {"type": "string", "description": "可省略。指定时必须原样使用返回条目的 holder，即本作品角色 ID；不是人物姓名，也不是带 character: 前缀的资料 ID。", "minLength": 1}, "offset": {"type": "integer", "minimum": 0}}, "additionalProperties": False}},
    {"name": "memory.read", "description": "按 ID 读取资料全文或指定分页。", "parameters": {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4}, "offset": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 100, "maximum": 8000}}, "required": ["ids"]}},
    {"name": "memory.write", "description": "保存当前任务、当前岗位的暂存工作记录；不会直接成为作品事实或人物记忆。", "parameters": {"type": "object", "properties": {"title": {"type": "string"}, "content": {"type": "string"}, "request_id": {"type": "string"}}, "required": ["title", "content", "request_id"]}},
    {"name": "memory.revise", "description": "按版本修订本任务、本岗位的暂存工作记录。", "parameters": {"type": "object", "properties": {"id": {"type": "string"}, "expected_revision": {"type": "integer"}, "title": {"type": "string"}, "content": {"type": "string"}, "request_id": {"type": "string"}}, "required": ["id", "expected_revision", "title", "content", "request_id"]}},
]
TOOL_SCHEMAS[0]['parameters']['properties']['scope']['enum'].append('structured')
TOOL_SCHEMAS[0]['description'] += ' structured 检索七类正式记忆，s3:编号用memory.read展开。'
for _name, _description, _fields, _required in (
    ('entity','按稳定ID或有效别名查实体、状态变化、相关事件和认知。story_at为故事排序上界，不改变叙述权限。',
     {'name_or_id':{'type':'string'},'story_at':{'type':'number'}},['name_or_id']),
    ('relationship','按两个实体稳定ID或当前有效名称查有证据的关系变化，不从共同在场推断关系。',
     {'a':{'type':'string'},'b':{'type':'string'}},['a','b']),
    ('threads','按查询时点的事项状态读取埋设和推进历史。',{'status':{'type':'string','enum':['open','advanced','resolved','abandoned']}},[]),
):
    TOOL_SCHEMAS.append({'name':'memory.'+_name,'description':_description+' at=[章,场景]，仅返回此位置之前的记录。',
        'parameters':{'type':'object','properties':{**_fields,'at':{'type':'array','items':{'type':'integer'}},'offset':{'type':'integer'}},
                      'required':_required,'additionalProperties':False}})
TOOL_SCHEMAS.append({'name':'memory.navigation','description':'只读章前已发布的分层导航，不是事实或必查回执。省略node列目录；以返回的id展开子层、确认依据或场景原文。',
    'parameters':{'type':'object','properties':{'node':{'type':'string'},'offset':{'type':'integer','minimum':0},
        'mode':{'type':'string','enum':['children','references','prose']}},'additionalProperties':False}})
WIRE_TO_MEMORY = {item['name'].replace('.', '_'): item['name'] for item in TOOL_SCHEMAS}


def terminal_schemas(terminal):
    if terminal is None:
        return []
    return [terminal] if isinstance(terminal, dict) else terminal


def _tool_map():
    return {item["name"]: item for item in TOOL_SCHEMAS}


def _usage_total(total, current):
    for key, value in (current or {}).items():
        if isinstance(value, int) and not isinstance(value, bool):
            total[key] = total.get(key, 0) + value


def _tools_payload(protocol, schemas=TOOL_SCHEMAS):
    if protocol == "openai-chat":
        return [{"type": "function", "function": {**tool, "name": tool['name'].replace('.', '_'), "strict": False}} for tool in schemas]
    if protocol == "anthropic":
        return [{"name": t["name"].replace('.', '_'), "description": t["description"], "input_schema": t["parameters"]} for t in schemas]
    # Gemini 的 parameters 是受限 Schema；完整 JSON Schema 走专用字段。
    return [{"name": t["name"].replace('.', '_'), "description": t["description"], "parametersJsonSchema": t["parameters"]} for t in schemas]


class ToolStreamAccumulator(StreamAccumulator):
    """工具参数独立聚合，完成前绝不执行；签名只用于协议续接、不展示。"""
    def __init__(self, protocol):
        super().__init__(protocol)
        self.tools = {}
        self.blocks = {}
        self.parts = []
        self.argument_chunks = 0

    def feed(self, payload):
        super().feed(payload)
        if self.protocol == 'openai-chat':
            first = next((c for c in payload.get('choices', []) if c.get('index', 0) == 0), {})
            for item in (first.get('delta') or {}).get('tool_calls', []):
                index = item.get('index', 0)
                tool = self.tools.setdefault(index, {'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''}})
                tool['id'] += item.get('id') or ''
                self.argument_chunks += bool((item.get('function') or {}).get('arguments'))
                for key in ('name', 'arguments'):
                    tool['function'][key] += (item.get('function') or {}).get(key) or ''
        elif self.protocol == 'anthropic':
            index = payload.get('index', 0)
            if payload.get('type') == 'content_block_start':
                self.blocks[index] = dict(payload.get('content_block') or {})
            elif payload.get('type') == 'content_block_delta':
                delta = payload.get('delta') or {}
                block = self.blocks.setdefault(index, {})
                field = {'text_delta': 'text', 'thinking_delta': 'thinking', 'signature_delta': 'signature', 'input_json_delta': '_json'}.get(delta.get('type'))
                if field:
                    block[field] = block.get(field, '') + (delta.get('partial_json') if field == '_json' else delta.get(field))
        else:
            candidates = payload.get('candidates') or []
            self.parts.extend((candidates[0].get('content') or {}).get('parts') or [] if candidates else [])
        # 线缆已有总量上限，额外限制工具参数/协议续接块，避免参数无限聚合。
        if len(json.dumps([self.tools, self.blocks, self.parts], ensure_ascii=False).encode()) > upstream.MAX_RESPONSE_BYTES:
            raise ai_remote_error('上游工具参数过大；未执行工具。')

    def payload(self):
        if self.protocol == 'openai-chat':
            message = {'role': 'assistant', 'content': self.content}
            if self.tools:
                message['tool_calls'] = [self.tools[k] for k in sorted(self.tools)]
                if self.reasoning and self.reasoning_source == 'reasoning_content':
                    message['reasoning_content'] = self.reasoning
            return {'model': self.model, 'choices': [{'message': message, 'finish_reason': self.finish_reason}], 'usage': self.usage}
        if self.protocol == 'anthropic':
            blocks = []
            for key in sorted(self.blocks):
                block = dict(self.blocks[key])
                if '_json' in block:
                    raw = block.pop('_json')
                    try:
                        block['input'] = json.loads(raw)
                    except ValueError:
                        # 流已完整结束；错误参数交回同一工具纠错回路，不中断整个Bot。
                        block['input'] = raw
                blocks.append(block)
            return {'model': self.model, 'content': blocks, 'stop_reason': self.finish_reason, 'usage': self.usage}
        return {'modelVersion': self.model, 'candidates': [{'content': {'role': 'model', 'parts': self.parts}, 'finishReason': self.finish_reason}], 'usageMetadata': self.usage}

    def snapshot(self):
        value = super().snapshot()
        if self.tools:
            value['argument_chunks'] = self.argument_chunks
        if self.protocol == 'openai-chat':
            fragments = [t['function'].get('arguments') for t in self.tools.values() if self.is_delivery(t['function'].get('name'))]
        elif self.protocol == 'anthropic':
            fragments = [b.get('_json', b.get('input')) for b in self.blocks.values() if self.is_delivery(b.get('name'))]
        else:
            fragments = [p['functionCall'].get('args') for p in self.parts if self.is_delivery((p.get('functionCall') or {}).get('name'))]
        if fragments:
            value['tool_input'] = fragments[0] if isinstance(fragments[0], str) else json.dumps(fragments, ensure_ascii=False)
        return value

    @staticmethod
    def is_delivery(name):
        return isinstance(name, str) and (name in ('request_story_direction', 'request_project_settings') or name.startswith('submit_'))


def _send(*, route, system_prompt, messages, protocol, tools, timeout, on_progress=None, cancelled=None, max_output_tokens=0):
    base = upstream._api_base(route["base_url"], protocol)
    headers = {"Content-Type": "application/json; charset=utf-8", **upstream._headers(route["api_key"], protocol)}
    if protocol == "openai-chat":
        endpoint = base + "/chat/completions"
        body = {"model": route["model"], "messages": [{"role": "system", "content": system_prompt}, *messages], "temperature": float(route["temperature"]), "tools": tools}
    elif protocol == "anthropic":
        endpoint = base + "/messages"
        body = {"model": route["model"], "system": system_prompt, "messages": messages, "max_tokens": 8192, "tools": tools}
    else:
        endpoint = base + "/models/" + __import__("urllib.parse", fromlist=["quote"]).quote(route["model"].removeprefix("models/"), safe="") + ":generateContent"
        body = {"systemInstruction": {"parts": [{"text": system_prompt}]}, "contents": messages, "generationConfig": {"temperature": float(route["temperature"])}, "tools": [{"functionDeclarations": tools}]}
    if not tools:
        body.pop('tools', None)
    if max_output_tokens:
        if protocol == 'gemini':
            body['generationConfig']['maxOutputTokens'] = max_output_tokens
        else:
            body['max_tokens'] = max_output_tokens
    if on_progress:
        headers['Accept'] = 'text/event-stream, application/json'
        if protocol == 'gemini':
            endpoint = endpoint.removesuffix(':generateContent') + ':streamGenerateContent?alt=sse'
        else:
            body['stream'] = True
    request = upstream.urllib.request.Request(endpoint, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST", headers=headers)
    if on_progress:
        result, _ = request_stream(request, timeout=timeout, protocol=protocol, on_progress=on_progress,
                                   cancelled=cancelled, accumulator=ToolStreamAccumulator(protocol), return_payload=True)
        payload = result.pop('raw_payload')
        payload['_observation'] = result
        return payload
    return upstream._request_json(request, timeout=timeout, label="Agent 记忆工具调用")[0]


def request_context(protocol, system_prompt, memory):
    """装配计量与三协议首轮发送共用同一个权限目录。"""
    upstream.validate_protocol(protocol)
    base_system = system_prompt
    tools = _tools_payload(protocol)
    if type(getattr(memory,'navigation_before',None)) is not int:
        tools = [t for t in tools if (t.get('function') or t).get('name') != 'memory_navigation']
    if getattr(memory,'public_records',None) is not None:
        # 独立读者的工具目录也不提供写入口；宿主仍二次检查，防伪造调用。
        tools = [t for t in tools if (t.get('function') or t).get('name') not in {'memory_write','memory_revise','memory_entity','memory_threads','memory_relationship','memory_navigation'}]
    if getattr(memory,'view_holder',None) is not None:
        tools = [t for t in tools if (t.get('function') or t).get('name') in {'memory_search','memory_read','memory_entity','memory_character_state'}]
    catalog = json.dumps(memory.catalog(), ensure_ascii=False)
    system_prompt = system_prompt + "\n\n【宿主记忆工具合同】\n逐项完成 required_scopes。宿主已交付有效角色总结时，该项已有总结回执，仅在需要具体原话、事件或依据时定向精查。使用 memory.rules 列出适用规则、用 memory.read 完整读取每条适用规则。工具执行回执由宿主记录；空数据集会明确回报 empty，有资料但关键词零命中不算完成。需要分页时按 next_offset 继续。可调用 memory.write 保存当前任务/岗位的临时工作记录，它不会成为正式事实。工具目录与必查项：" + catalog
    if getattr(memory,'public_records',None) is not None:
        system_prompt = base_system + chr(10) + '【宿主记忆工具合同】只查询公开正文的 history，不访问作者秘密和规则，不写入工作记忆。检索有分页时继续查询；空数据集不等于关键词零命中。目录与必查项：' + catalog
    elif getattr(memory,'view_holder',None) is not None:
        system_prompt = base_system + '\n【限知记忆】仅可查宿主绑定人物的正式认知；用memory.character_state({})逐页核对，不把信念当作者事实。'+catalog
    return system_prompt, tools


def complete(*, route, system_prompt, prompt, memory, timeout=None, on_request=None, on_response=None, on_failure=None,
             on_progress=None, cancelled=None, max_output_tokens=0, envelope=None, terminal=None):
    """运行有限工具循环。on_request(index) 在每次真实上游请求前执行预算/取消校验。"""
    protocol = route['protocol']
    timeout = float(timeout if timeout is not None else route['timeout'])
    system_prompt, tools = envelope or request_context(protocol, system_prompt, memory)
    if terminal:
        tools = tools + _tools_payload(protocol, terminal_schemas(terminal))
    messages = ([{"role": "user", "content": prompt}] if protocol != "gemini" else [{"role": "user", "parts": [{"text": prompt}]}])
    usage, events, reasoning, model = {}, [], "", route["model"]
    operations = 0
    for request_index in range(MAX_TOOL_ROUNDS + 1):
        if on_request:
            on_request(request_index)
        if getattr(memory,'requests_left',None)==1 and not memory.missing():
            tools=_tools_payload(protocol,terminal_schemas(terminal)) if terminal else []
        try:
            payload = _send(route=route, system_prompt=system_prompt, messages=messages, protocol=protocol, tools=tools, timeout=timeout,
                            on_progress=on_progress, cancelled=cancelled, max_output_tokens=max_output_tokens)
        except Exception as exc:
            if on_failure:
                on_failure(request_index, exc)
            raise
        if on_response:
            on_response(request_index, payload)
        decoded = upstream.decode_payload(payload, protocol)
        decoded.update(payload.get('_observation') or {})
        _usage_total(usage, decoded.get("usage"))
        reasoning += decoded.get("reasoning") or ""
        model = decoded.get("model") or model
        calls = []
        incomplete = str(decoded.get('finish_reason', '')).lower() in {
            'length', 'max_tokens', 'max_output_tokens', 'content_filter', 'safety', 'recitation', 'refusal', 'blocked',
            'language', 'other', 'blocklist', 'prohibited_content', 'spii', 'malformed_function_call', 'unexpected_tool_call',
            'too_many_tool_calls', 'missing_thought_signature', 'malformed_response', 'escalation', 'image_safety',
            'image_prohibited_content', 'image_other', 'no_image', 'image_recitation', 'pause_turn',
        }
        if protocol == "openai-chat":
            choices = payload.get("choices") or []
            message = choices[0].get("message", {}) if choices and isinstance(choices[0], dict) else {}
            raw_calls = message.get("tool_calls") or []
            messages.append({'role': 'assistant', **message})
            for call in raw_calls:
                fn = call.get("function") or {}
                calls.append((call.get("id", ""), fn.get("name", ""), fn.get("arguments", "{}")))
        elif protocol == "anthropic":
            blocks = payload.get("content") or []
            raw_calls = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
            # 错误参数原样留审计；续接仍须满足协议要求的对象形状，避免纠错请求被400拒绝。
            messages.append({"role": "assistant", "content": [
                {**b, 'input':{}} if isinstance(b,dict) and b.get('type')=='tool_use'
                    and not isinstance(b.get('input'),dict) else b for b in blocks]})
            for call in raw_calls:
                calls.append((call.get("id", ""), call.get("name", ""), call.get("input", {})))
        else:
            candidates = payload.get("candidates") or []
            content = candidates[0].get("content", {}) if candidates and isinstance(candidates[0], dict) else {}
            parts = content.get("parts") or []
            raw_calls = [part["functionCall"] for part in parts if isinstance(part, dict) and isinstance(part.get("functionCall"), dict)]
            messages.append({**content, 'parts':[
                {**part, 'functionCall':{**part['functionCall'],'args':{}}}
                    if isinstance(part,dict) and isinstance(part.get('functionCall'),dict)
                    and not isinstance(part['functionCall'].get('args'),dict) else part for part in parts]})
            for call in raw_calls:
                calls.append((str(len(events) + len(calls)), call.get("name", ""), call.get("args", {})))
        terminal_names = {schema['name'] for schema in terminal_schemas(terminal)}
        if calls and (not tools or (getattr(memory,'requests_left',None)==1 and not memory.missing() and any(c[1] not in terminal_names for c in calls))):
            raise ai_remote_error('交付轮不开放可选精查，未执行额外工具。',details={'memory_failure':True})
        selected = [call for call in calls if call[1] in terminal_names]
        if incomplete or (cancelled and cancelled()):
            details = {**decoded, 'tool_events': events}
            if selected:
                raw = selected[0][2]
                details['content'] = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
            if incomplete:
                raise ai_remote_error('Agent 工具会话未完整结束。', details=details)
            raise ApiError('RUN_CANCELLED', '作者取消；未执行后续工具。', status=409, details=details)
        if selected:
            # 同批工具不能替代已经完成的记忆审查。完整参数交给业务层校验和派工。
            expected = {'openai-chat': 'tool_calls', 'anthropic': 'tool_use', 'gemini': 'STOP'}[protocol]
            raw = selected[0][2]
            text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
            if len(calls) != 1 or not selected[0][0] or decoded.get('finish_reason') != expected:
                raise ai_remote_error('交付工具必须单独完整提交。', details={**decoded, 'content': text})
            try:
                args = json.loads(text)
            except ValueError:
                args = None
            if not isinstance(args, dict):
                raise ai_remote_error('工具参数需要完整的对象。', details={**decoded, 'content': text})
            tool_name = selected[0][1]
            if tool_name in ('request_story_direction', 'request_project_settings'):
                if set(args) != {'instruction'} or not isinstance(args['instruction'], str) or not 0 < len(args['instruction'].strip()) <= 2000:
                    raise ai_remote_error('派工工具需要一条有效的创作指令。', details={**decoded, 'content': text})
                direction = tool_name == 'request_story_direction'
                label = '故事方向' if direction else '作品设定'
                text = json.dumps({'action': 'direction' if direction else 'settings', 'arguments': args,
                                   'reply': f'已收到{label}要求。', 'expected_result': f'供作者审阅的{label}候选。'}, ensure_ascii=False)
            decoded.update(terminal_tool=tool_name, content=text)
        if not calls or selected:
            if decoded.get("finish_reason") in {"length", "max_tokens", "content_filter", "SAFETY", "RECITATION"}:
                raise ai_remote_error("Agent 工具会话未完整结束。", details={**decoded, "tool_events": events})
            return {**decoded, "model": model, "usage": usage or None, "reasoning": reasoning,
                    'last_usage': decoded.get('usage'), 'last_reasoning': decoded.get('reasoning', ''),
                    "tool_events": events, "tool_operations": operations, "transport": decoded.get('transport', 'agent-tools-buffered')}
        planner = getattr(memory, 'role', None) == 'character_planner'
        closing = planner and not memory.missing() and operations + len(calls) > MAX_TOOL_OPERATIONS
        if request_index >= MAX_TOOL_ROUNDS or (operations + len(calls) > MAX_TOOL_OPERATIONS and not closing):
            raise ai_remote_error("Agent 达到记忆工具轮次/操作上限，未把工具调用当作正文交付。", details={**decoded, "tool_events": events,'memory_failure':True})
        results = []
        for call_id, name, raw_args in calls:
            if cancelled and cancelled():
                raise ApiError('RUN_CANCELLED', '作者取消；未执行后续记忆工具。', status=409, details=decoded)
            name = WIRE_TO_MEMORY.get(name, name)
            if closing:
                results.append((call_id, name, {'next':'必查已完成，停止可选精查，请交付人物方案。'}))
                continue
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except (TypeError, ValueError):
                args = raw_args
                result = memory.tool_error(name,args,'记忆工具参数不是合法 JSON 对象。')
            else:
                result = memory.execute(name, args)
            operations += 1
            events.append({"tool": name, "arguments": args, "result": result})
            results.append((call_id, name, result))
        if planner:
            missing = memory.missing()
            remaining = MAX_TOOL_OPERATIONS - operations
            finish = not missing and (closing or remaining < 3 or request_index >= MAX_TOOL_ROUNDS - 2
                                      or any(result.get('error') for _, _, result in results))
            results = [(ident, name, dict(result, missing=missing, remaining_operations=remaining,
                        remaining_requests=min(MAX_TOOL_ROUNDS-request_index,max(0,getattr(memory,'requests_left',MAX_TOOL_ROUNDS+1)-1)),
                        next_action='交付人物候选' if finish else '按缺项核对，材料足够即可交付'))
                       for ident, name, result in results]
            if finish:
                tools = []
        if protocol == "openai-chat":
            messages.extend({"role": "tool", "tool_call_id": call_id, "content": json.dumps(result, ensure_ascii=False)} for call_id, _name, result in results)
        elif protocol == "anthropic":
            messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": call_id,
                "content": json.dumps(result, ensure_ascii=False),
                **({"is_error": True} if result.get("error") else {})} for call_id, _name, result in results]})
        else:
            messages.append({"role": "user", "parts": [{"functionResponse": {"name": wire_name, "response": result}} for (_call_id, wire_name, _args), (_id, name, result) in zip(calls, results)]})
    raise ai_remote_error("Agent 工具会话超过最大轮次。")
