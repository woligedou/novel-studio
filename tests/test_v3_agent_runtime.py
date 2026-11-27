"""记忆工具协议往返：真实 SSE 解码、宿主执行、取消与限额。"""
import io
import json
import unittest
from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.v2 import agent_runtime as runtime
from tests.helpers import DemoTestCase


class MemoryFixture:
    def __init__(self):
        self.executed = []

    def catalog(self):
        return {'required_scopes': ['rules']}

    def execute(self, name, args):
        self.executed.append((name, args))
        return {'coverage': 'empty', 'required_ids': []}


class Response(io.BytesIO):
    def __init__(self, events):
        wire = ''.join('data: ' + (e if isinstance(e, str) else json.dumps(e)) + '\n\n' for e in events)
        super().__init__(wire.encode())
        self.headers = {'Content-Type': 'text/event-stream'}


class ToolRuntimeTests(unittest.TestCase):
    def route(self, protocol):
        return dict(protocol=protocol, base_url='http://127.0.0.1:1', api_key='fixture-secret',
                    model='fixture', temperature=.1, timeout=2)

    def events(self, protocol, tool):
        if protocol == 'openai-chat':
            if tool:
                return [
                    {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'call-1', 'function': {'name': 'memory_', 'arguments': '{'}}]}}]},
                    {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'name': 'rules', 'arguments': '}'}}]}, 'finish_reason': 'tool_calls'}]}, '[DONE]',
                ]
            return [{'choices': [{'delta': {'content': '正文', 'reasoning_content': '上游说明'}, 'finish_reason': 'stop'}]}, '[DONE]']
        if protocol == 'anthropic':
            block = {'type': 'tool_use', 'id': 'call-1', 'name': 'memory_rules', 'input': {}} if tool else {'type': 'text', 'text': '正文'}
            events = [{'type': 'content_block_start', 'index': 0, 'content_block': block}]
            if tool:
                events.append({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{}'}})
            return events + [{'type': 'message_delta', 'delta': {'stop_reason': 'tool_use' if tool else 'end_turn'}}, {'type': 'message_stop'}]
        part = {'functionCall': {'name': 'memory_rules', 'args': {}}, 'thoughtSignature': 'opaque-signature'} if tool else {'text': '正文'}
        return [{'candidates': [{'content': {'role': 'model', 'parts': [part]}, 'finishReason': 'STOP'}]}]

    def test_three_protocols_streamed_tool_roundtrip_and_wire_names(self):
        for protocol in ('openai-chat', 'anthropic', 'gemini'):
            with self.subTest(protocol=protocol):
                memory, requests, callbacks, progress = MemoryFixture(), [], [], []
                responses = [self.events(protocol, True), self.events(protocol, False)]
                class Opener:
                    def open(inner, request, timeout):
                        requests.append((request.full_url, json.loads(request.data)))
                        return Response(responses.pop(0))
                with patch.object(runtime.upstream, '_opener', return_value=Opener()):
                    result = runtime.complete(route=self.route(protocol), system_prompt='规则', prompt='任务', memory=memory,
                        on_request=callbacks.append, on_progress=progress.append, max_output_tokens=1234)
                self.assertEqual(result['content'], '正文')
                if protocol == 'gemini':
                    for _, body in requests:
                        declarations = body['tools'][0]['functionDeclarations']
                        rules = next(t for t in declarations if t['name'] == 'memory_rules')
                        self.assertIs(rules['parametersJsonSchema']['additionalProperties'], False)
                        self.assertTrue(all('parameters' not in t for t in declarations))
                self.assertEqual(memory.executed, [('memory.rules', {})])
                self.assertEqual(callbacks, [0, 1])
                self.assertEqual(len(requests), 2)
                self.assertTrue(progress)
                body = requests[1][1]
                if protocol == 'gemini':
                    self.assertEqual(body['contents'][-1]['parts'][0]['functionResponse']['name'], 'memory_rules')
                    self.assertEqual(body['contents'][-2]['parts'][0]['thoughtSignature'], 'opaque-signature')
                    self.assertEqual(body['generationConfig']['maxOutputTokens'], 1234)
                elif protocol == 'anthropic':
                    self.assertEqual(body['messages'][-1]['content'][0]['tool_use_id'], 'call-1')
                    self.assertEqual(body['max_tokens'], 1234)
                else:
                    self.assertEqual(body['messages'][-1]['tool_call_id'], 'call-1')
                    self.assertEqual(body['messages'][-2]['role'], 'assistant')
                    self.assertEqual(body['max_tokens'], 1234)

    def test_cancelled_stream_never_executes_tool(self):
        memory = MemoryFixture()
        state = {'cancelled': False}
        class Opener:
            def open(inner, request, timeout):
                return Response(self.events('openai-chat', True))
        with patch.object(runtime.upstream, '_opener', return_value=Opener()), self.assertRaises(ApiError) as caught:
            runtime.complete(route=self.route('openai-chat'), system_prompt='', prompt='', memory=memory,
                on_progress=lambda _: state.update(cancelled=True), cancelled=lambda: state['cancelled'])
        self.assertEqual(caught.exception.code, 'RUN_CANCELLED')
        self.assertEqual(memory.executed, [])

    def test_recoverable_errors_count_against_round_and_operation_limits(self):
        from tests.test_v3_memory_coverage import payload
        for calls_per_round, expected_requests, expected_operations in ((1,5,4),(8,3,16)):
            with self.subTest(calls_per_round=calls_per_round):
                memory = MemoryFixture()
                error = {'error':{'code':'MEMORY_HOLDER_NOT_FOUND'},'coverage':'insufficient','items':[]}
                callbacks=[]
                calls=[('memory.character_state',{'holder':'wrong-name'})]*calls_per_round
                with patch.object(memory,'execute',return_value=error) as execute, \
                     patch.object(runtime,'_send',return_value=payload('openai-chat',calls=calls)) as send, \
                     self.assertRaises(ApiError) as caught:
                    runtime.complete(route=self.route('openai-chat'),system_prompt='',prompt='',memory=memory,
                                     on_request=callbacks.append)
                self.assertEqual(caught.exception.code,'AI_REMOTE_ERROR')
                self.assertIn('上限',caught.exception.message)
                self.assertEqual(send.call_count,expected_requests)
                self.assertEqual(execute.call_count,expected_operations)
                self.assertEqual(len(caught.exception.details['tool_events']),expected_operations)
                self.assertEqual(callbacks,list(range(expected_requests)))

    def test_cancel_after_holder_error_stops_remaining_tools_and_continuation(self):
        from tests.test_v3_memory_coverage import payload
        memory = MemoryFixture()
        state={'cancelled':False}
        def execute(name,args):
            memory.executed.append((name,args))
            state['cancelled']=True
            return {'error':{'code':'MEMORY_HOLDER_NOT_FOUND'},'items':[]}
        calls=[('memory.character_state',{'holder':'wrong-name'}),('memory.rules',{})]
        with patch.object(memory,'execute',side_effect=execute), \
             patch.object(runtime,'_send',return_value=payload('openai-chat',calls=calls)) as send, \
             self.assertRaises(ApiError) as caught:
            runtime.complete(route=self.route('openai-chat'),system_prompt='',prompt='',memory=memory,
                             cancelled=lambda:state['cancelled'])
        self.assertEqual(caught.exception.code,'RUN_CANCELLED')
        self.assertEqual(send.call_count,1)
        self.assertEqual(memory.executed,[calls[0]])


class EngineMemoryTests(DemoTestCase):
    seed_demo = False

    def setUp(self):
        super().setUp()
        self.pid = self.service.create_project({'title': '记忆工具隔离', 'premise': '旅人借宿。'})['id']
        self.cid = self.service.create_chapter(self.pid, {'title': '一夜'})['id']
        provider = self.service.v2.create_provider({'name': '受控记忆模型', 'mode': 'remote',
            'protocol': 'openai-chat', 'base_url': 'http://127.0.0.1:1', 'api_key': 'local-fixture-key'})['provider']
        self.service.v2.put_routes({'routes': {'skeleton': {'provider_id': provider['id'], 'model': 'fixture'}}})

    def test_real_engine_tool_audit_and_per_request_accounting(self):
        requests = []
        batches = [
            [{'choices': [{'delta': {'tool_calls': [
                {'index': 0, 'id': 'r', 'function': {'name': 'memory_rules', 'arguments': '{}'}},
                {'index': 1, 'id': 'h', 'function': {'name': 'memory_search', 'arguments': '{"scope":"history","query":"旅人"}'}},
                {'index': 2, 'id': 'w', 'function': {'name': 'memory_write', 'arguments': '{"title":"借宿边界","content":"只借宿一夜。","request_id":"note-one"}'}},
            ]}, 'finish_reason': 'tool_calls'}]}, {'choices': [], 'usage': {'total_tokens': 7}}, '[DONE]'],
            [{'choices': [{'delta': {'content': '旅人修好屋顶，换取一夜借宿。'}, 'finish_reason': 'stop'}]},
             {'choices': [], 'usage': {'total_tokens': 11}}, '[DONE]'],
        ]
        class Opener:
            def open(inner, request, timeout):
                requests.append(json.loads(request.data))
                return Response(batches.pop(0))
        with patch.object(runtime.upstream, '_opener', return_value=Opener()):
            run = self.service.v2.start_run(self.pid, self.cid, {'node_id': 'skeleton', 'sequence': False})['run']
            self.service.v2.engine.wait(run['id'], timeout=5)
        done = self.service.v2.get_run(self.pid, self.cid, run['id'])['run']
        self.assertEqual(done['status'], 'completed', done['error'])
        self.assertEqual(done['calls'], 2)
        self.assertEqual(len(requests), 2)
        logs = self.service.v2.logs(run_id=run['id'])['logs']
        self.assertEqual(len(logs), 2)
        self.assertEqual(sorted(log['usage']['total_tokens'] for log in logs), [7, 11])
        state = self.service.v2.agent_memory(self.pid)
        self.assertEqual({event['tool'] for event in state['events']}, {'memory.rules', 'memory.search', 'memory.write'})
        artifacts = self.service.v2.get_workflow(self.pid, self.cid)['artifacts']
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(state['entries'][0]['status'], 'published')
        self.assertEqual(state['entries'][0]['source_id'], artifacts[0]['id'])
        self.assertEqual(state['entries'][0]['kind'], 'work')
        self.assertTrue(state['entries'][0]['valid'])

    def test_unqueried_memory_fails_closed_without_artifact(self):
        class Opener:
            def open(inner, request, timeout):
                return Response([{'choices': [{'delta': {'content': '未查记忆的正文'}, 'finish_reason': 'stop'}]}, '[DONE]'])
        with patch.object(runtime.upstream, '_opener', return_value=Opener()):
            run = self.service.v2.start_run(self.pid, self.cid, {'node_id': 'skeleton', 'sequence': False})['run']
            self.service.v2.engine.wait(run['id'], timeout=5)
        done = self.service.v2.get_run(self.pid, self.cid, run['id'])['run']
        self.assertIn('MEMORY_REVIEW_INCOMPLETE', done['error'])
        self.assertEqual(self.service.v2.get_workflow(self.pid, self.cid)['artifacts'], [])

    def test_truncated_tool_parameters_never_execute(self):
        memory = MemoryFixture()
        payload = {'choices': [{'message': {'role': 'assistant', 'tool_calls': [
            {'id': 'c', 'function': {'name': 'memory_rules', 'arguments': '{}'}}]}, 'finish_reason': 'length'}]}
        with patch.object(runtime, '_send', return_value=payload), self.assertRaises(ApiError):
            runtime.complete(route=ToolRuntimeTests().route('openai-chat'), system_prompt='', prompt='', memory=memory)
        self.assertEqual(memory.executed, [])
