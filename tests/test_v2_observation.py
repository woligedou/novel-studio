"""受控本机 SSE：观察窗口只读取真实返回，未完成内容不作为稿件。"""
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.v2 import agent_memory, observation, store, streaming, upstream
from tests.helpers import DemoTestCase
from tests import test_v2_engine as engine_tests


def chat(delta=None, finish=None):
    return {"model": "fixture", "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}


class StreamHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        stub = self.server.stub
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        stub.requests.append((self.path, body))
        self.send_response(stub.status)
        self.send_header("Content-Type", "application/json" if stub.buffered is not None else "text/event-stream")
        self.end_headers()
        try:
            if stub.buffered is not None:
                self.wfile.write(json.dumps(stub.buffered, ensure_ascii=False).encode())
                return
            self.wfile.write(b": heartbeat\r\n\r\n")
            self.wfile.flush()
            for item in stub.events:
                if callable(item):
                    item()
                    continue
                text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
                raw = ("data: " + text + "\r\n\r\n").encode()
                # 故意跨中文 UTF-8 字节边界拆 TCP 写入，接收器仍须保留完整文字。
                middle = len(raw) // 2
                self.wfile.write(raw[:middle]); self.wfile.flush()
                self.wfile.write(raw[middle:]); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def log_message(self, *args):
        pass


class StreamServer:
    def __init__(self, events=(), *, buffered=None, status=200):
        self.events, self.buffered, self.status = events, buffered, status
        self.requests = []

    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StreamHandler)
        self.server.stub = self
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *args):
        self.server.shutdown(); self.server.server_close(); self.thread.join(5)


def complete(stub, protocol="openai-chat", **kwargs):
    return upstream.chat_completion(base_url=stub.url, api_key="fixture-private-key", model="fixture",
        protocol=protocol, system_prompt="受控测试", prompt="受控输入", timeout=2, temperature=0.1,
        on_progress=kwargs.pop("on_progress", lambda _: None), **kwargs)


class StreamingTests(unittest.TestCase):
    def test_three_streams_split_reasoning_and_prose_and_ignore_signatures(self):
        protocols = {
            "openai-chat": [chat({"reasoning_content": "先核对"}), chat({"reasoning_content": "因果。"}),
                chat({"content": "完整正文。"}), chat(finish="stop"), {"choices": [], "usage": {"total_tokens": 12}}, "[DONE]"],
            "anthropic": [{"type": "message_start", "message": {"model": "fixture", "usage": {"input_tokens": 5}}},
                {"type": "content_block_start", "content_block": {"type": "thinking", "thinking": "先核对"}},
                {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "因果。"}},
                {"type": "content_block_delta", "delta": {"type": "signature_delta", "signature": "HIDDEN_SIGNATURE"}},
                {"type": "content_block_start", "content_block": {"type": "redacted_thinking", "data": "HIDDEN_ENCRYPTED"}},
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "完整正文。"}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 7}}, {"type": "message_stop"}],
            "gemini": [{"candidates": [{"content": {"parts": [{"thought": True, "text": "先核对因果。", "thoughtSignature": "HIDDEN_SIGNATURE"}]}}]},
                {"candidates": [{"content": {"parts": [{"text": "完整正文。"}]}, "finishReason": "STOP"}], "usageMetadata": {"totalTokenCount": 12}}],
        }
        for protocol, events in protocols.items():
            with self.subTest(protocol=protocol), StreamServer(events) as stub:
                snapshots = []
                result = complete(stub, protocol, on_progress=lambda value: snapshots.append(dict(value)))
                self.assertEqual(result["reasoning"], "先核对因果。")
                self.assertEqual(result["content"], "完整正文。")
                self.assertEqual(result["transport"], "stream")
                self.assertNotIn("HIDDEN", json.dumps([result, snapshots]))
                self.assertTrue(any(item["reasoning"] and not item["content"] for item in snapshots))
                self.assertEqual(len(stub.requests), 1)
                if protocol != "gemini":
                    self.assertTrue(stub.requests[0][1]["stream"])
                else:
                    self.assertTrue(stub.requests[0][0].endswith(":streamGenerateContent?alt=sse"))

    def test_buffered_gateway_response_is_not_retried(self):
        payload = {"choices": [{"message": {"content": "结果", "reasoning_content": "摘要"}}]}
        with StreamServer(buffered=payload) as stub:
            result = complete(stub)
            self.assertEqual(result["transport"], "buffered")
            self.assertEqual(result["reasoning"], "摘要")
            self.assertEqual(len(stub.requests), 1)

    def test_sse_envelope_can_exceed_text_limit_without_losing_complete_small_text(self):
        events = [chat({"content": "字"}) for _ in range(20)] + [chat(finish="stop"), "[DONE]"]
        with patch.object(upstream, 'MAX_RESPONSE_BYTES', 80), StreamServer(events) as stub:
            result = complete(stub)
        self.assertEqual(result['content'], '字' * 20)
        self.assertEqual(result['text_bytes'], 60)
        self.assertGreater(result['wire_bytes'], 80)
        self.assertEqual(len(stub.requests), 1)

    def test_decoded_text_wire_and_event_limits_remain_independent(self):
        cases = [
            (patch.object(upstream, 'MAX_RESPONSE_BYTES', 6), [chat({"content": "前文"}), chat({"content": "超额"})], '解码文本'),
            (patch.object(streaming, 'MAX_STREAM_WIRE_BYTES', 220), [chat({"content": "前文"}), chat({"content": "不采用"})], '响应过大'),
            (patch.object(streaming, 'MAX_STREAM_EVENT_BYTES', 100), [chat({"content": "大" * 100})], '单事件'),
        ]
        for limit, events, message in cases:
            with self.subTest(message=message), limit, StreamServer(events) as stub:
                with self.assertRaises(ApiError) as caught:
                    complete(stub)
                self.assertIn(message, caught.exception.message)
                self.assertEqual(len(stub.requests), 1)
                self.assertIn('wire_bytes', caught.exception.details)

    def test_incomplete_filtered_bad_and_error_streams_keep_partial_output(self):
        tails = [[], [chat(finish="length"), "[DONE]"], [chat(finish="PROHIBITED_CONTENT"), "[DONE]"],
                 [chat(finish="tool_calls"), "[DONE]"], ["bad-json"],
                 [{"error": {"message": "DO_NOT_ECHO_PRIVATE_ERROR"}}], [{"choices": [{"delta": "bad"}]}]]
        for tail in tails:
            with self.subTest(tail=tail), StreamServer([chat({"reasoning_content": "推理片段"}), chat({"content": "正文片段"}), *tail]) as stub:
                with self.assertRaises(ApiError) as caught:
                    complete(stub)
                self.assertEqual(caught.exception.details["content"], "正文片段")
                self.assertEqual(caught.exception.details["reasoning"], "推理片段")
                self.assertNotIn("DO_NOT_ECHO", caught.exception.message)
                self.assertEqual(len(stub.requests), 1)

    def test_empty_final_content_is_not_replaced_with_reasoning(self):
        with StreamServer([chat({"reasoning_content": "只有推理"}), chat(finish="stop"), "[DONE]"]) as stub:
            with self.assertRaises(ApiError) as caught:
                complete(stub)
            self.assertEqual(caught.exception.details["reasoning"], "只有推理")
            self.assertEqual(caught.exception.details["content"], "")

    def test_cancellation_retains_received_material_without_waiting_for_complete(self):
        stop = threading.Event()
        with StreamServer([chat({"reasoning_content": "已接收"}), chat({"content": "不能保存"}), "[DONE]"]) as stub:
            with self.assertRaises(ApiError) as caught:
                complete(stub, on_progress=lambda value: stop.set(), cancelled=stop.is_set)
            self.assertEqual(caught.exception.code, "RUN_CANCELLED")
            self.assertEqual(caught.exception.details["reasoning"], "已接收")

    def test_unknown_fields_and_second_candidate_do_not_become_content(self):
        acc = streaming.StreamAccumulator("openai-chat")
        acc.feed({"choices": [{"index": 1, "delta": {"content": "其他候选"}}, {"index": 0, "delta": {"content": "正确候选", "reasoning": "摘要", "encrypted_content": "PRIVATE"}}]})
        self.assertEqual(acc.content, "正确候选")
        self.assertEqual(acc.reasoning, "摘要")
        self.assertNotIn("PRIVATE", json.dumps(acc.snapshot()))

    def test_split_secret_is_withheld_in_live_and_failure_snapshots(self):
        secret = "local-fixture-secret"
        for index in range(1, len(secret)):
            visible = observation.visible_text("前文 " + secret[:index], [secret])
            self.assertEqual(visible, "前文 ")
        self.assertEqual(observation.visible_text("前文 " + secret, [secret]), "前文 [REDACTED]")
        self.assertNotIn("sk-ab", observation.visible_text("前文 sk-ab", []))


class ObservationFlowTests(DemoTestCase):
    start = engine_tests.EngineTestCase.start
    wait_run = engine_tests.EngineTestCase.wait_run
    workflow = engine_tests.EngineTestCase.workflow

    def setUp(self):
        super().setUp()
        self.cid = self.chapter(1)["id"]
        # 此组只验证实时接收；协议工具往返由 agent runtime 专项覆盖。
        # 本地真实查询完成前置读取，不伪造审计覆盖标记。
        original = agent_memory.MemorySession
        def prepared_session(*args, **kwargs):
            memory = original(*args, **kwargs)
            memory.execute('memory.rules', {})
            with memory.db.read() as conn:
                rows = [r for r in memory.records(conn) if r['kind'] in {'chapter', 'knowledge', 'work', 'setting'}]
            memory.execute('memory.search', {'scope': 'history', 'query': rows[0]['title'] if rows else '无历史记录'})
            return memory
        patcher = patch.object(agent_memory, 'MemorySession', side_effect=prepared_session)
        patcher.start()
        self.addCleanup(patcher.stop)

    def route(self, stub):
        provider = self.service.v2.create_provider({"name": "流式测试", "base_url": stub.url, "mode": "remote", "protocol": "openai-chat", "api_key": "fixture-private-key", "timeout": 5})["provider"]
        self.service.v2.put_routes({"routes": {"skeleton": {"provider_id": provider["id"], "model": "fixture"}}})

    def test_running_log_survives_polling_and_finishes_in_place(self):
        release = threading.Event()
        with StreamServer([chat({"reasoning_content": "检查事件因果。fixture-priv"}), lambda: release.wait(4),
                           chat({"reasoning_content": "ate-key 完成。"}), chat({"content": "骨架正文。"}), chat(finish="stop"), "[DONE]"]) as stub:
            self.route(stub)
            run = self.start("skeleton", False)
            try:
                for _ in range(100):
                    logs = self.service.v2.logs(run_id=run["id"])["logs"]
                    if logs and logs[0]["reasoning"]:
                        break
                    time.sleep(0.02)
                self.assertEqual(len(logs), 1)
                self.assertEqual(logs[0]["status"], "running")
                self.assertEqual(logs[0]["reasoning"], "检查事件因果。")
                self.assertEqual(self.workflow()["artifacts"], [])
                self.assertEqual(self.service.v2.logs(chapter_id=self.chapter(2)["id"], run_id=run["id"])["logs"], [])
            finally:
                release.set()
            done = self.wait_run(run["id"])
        self.assertEqual(done["status"], "completed", done["error"])
        finished = self.service.v2.logs(run_id=run["id"])["logs"]
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["id"], logs[0]["id"])
        self.assertEqual(finished[0]["reasoning"], "检查事件因果。[REDACTED] 完成。")
        self.assertEqual(finished[0]["observation"]["call_id"], done["call_details"][0]["id"])
        self.assertEqual(self.workflow()["artifacts"][-1]["content"], "骨架正文。")

    def test_stream_cancel_preserves_log_without_saving_artifact(self):
        release = threading.Event()
        with StreamServer([chat({"reasoning_content": "保留中途推理"}), lambda: release.wait(4), chat({"content": "不应保存"}), "[DONE]"]) as stub:
            self.route(stub)
            run = self.start("skeleton", False)
            try:
                for _ in range(100):
                    logs = self.service.v2.logs(run_id=run["id"])["logs"]
                    if logs and logs[0]["reasoning"]:
                        break
                    time.sleep(0.02)
                self.service.v2.cancel_run(self.pid, self.cid, run["id"])
            finally:
                release.set()
            done = self.wait_run(run["id"])
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(self.workflow()["artifacts"], [])
        logs = self.service.v2.logs(run_id=run["id"])["logs"]
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["status"], "cancelled")
        self.assertEqual(logs[0]["reasoning"], "保留中途推理")

    def test_failure_and_restart_do_not_leave_running_observation(self):
        with StreamServer([chat({"reasoning_content": "保留失败片段"})]) as stub:
            self.route(stub)
            done = self.wait_run(self.start("skeleton", False)["id"])
        self.assertEqual(done["status"], "failed")
        logs = self.service.v2.logs(run_id=done["id"])["logs"]
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["reasoning"], "保留失败片段")
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v2_runs SET status='running' WHERE id=?", (done["id"],))
            store.update_log(conn, logs[0]["id"], status="running")
        self.service.v2.engine.recover_interrupted()
        recovered = self.service.v2.logs(run_id=done["id"])["logs"]
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["status"], "failed")
        self.assertEqual(recovered[0]["reasoning"], "保留失败片段")

    def test_legacy_logs_gain_empty_observation_without_rewriting_content(self):
        with self.service.db.tx() as conn:
            key = store.insert_log(conn, project_id=self.pid, chapter_id=self.cid, run_id="historical", node_id="scene", output="旧正文")
        log = self.service.v2.logs(run_id="historical")["logs"][0]
        self.assertEqual(log["id"], key)
        self.assertEqual(log["output"], "旧正文")
        self.assertEqual(log["reasoning"], "")
        self.assertEqual(log["observation"], {})


if __name__ == "__main__":
    unittest.main()
