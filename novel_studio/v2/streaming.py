"""三协议 SSE 接收；只展示上游明确提供的文本，签名/加密块不作推理内容。"""
from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.error

from ..errors import ApiError, ai_remote_error

# SSE 每个 token 都会重复携带 JSON/事件头；不能把线缆封装量等同于实际文本量。
# 分别限制总传输、单事件和解码文本，仍拒绝无限心跳、超大单包和超长输出。
MAX_STREAM_WIRE_BYTES = 64 * 1024 * 1024
MAX_STREAM_EVENT_BYTES = 8 * 1024 * 1024


class StreamAccumulator:
    def __init__(self, protocol: str):
        from .upstream import MAX_RESPONSE_BYTES
        self.protocol = protocol
        self.max_text_bytes = MAX_RESPONSE_BYTES
        self.text_bytes = 0
        self.wire_bytes = 0
        self.content = ""
        self.reasoning = ""
        self.reasoning_source = ""
        self.model = ""
        self.usage = {}
        self.finish_reason = ""
        self.ended = False

    def snapshot(self):
        return {"content": self.content, "reasoning": self.reasoning,
                "reasoning_source": self.reasoning_source, "model": self.model,
                "usage": self.usage or None, "finish_reason": self.finish_reason, "transport": "stream",
                "wire_bytes": self.wire_bytes, "text_bytes": self.text_bytes}

    def append(self, content=None, reasoning=None, source=""):
        added = sum(len(value.encode("utf-8")) for value in (content, reasoning) if isinstance(value, str))
        if self.text_bytes + added > self.max_text_bytes:
            raise ai_remote_error("上游流式解码文本过大；接收片段已保留。")
        self.text_bytes += added
        if isinstance(content, str):
            self.content += content
        if isinstance(reasoning, str):
            self.reasoning += reasoning
            if reasoning:
                self.reasoning_source = source

    def feed(self, payload):
        from .upstream import _usage

        if not isinstance(payload, dict) or payload.get("error") or payload.get("type") == "error":
            raise ai_remote_error("上游流式响应报错；已保留接收片段，未自动重试。")
        self.model = str(payload.get("model") or payload.get("modelVersion") or self.model)
        self.usage.update(_usage(payload, self.protocol) or {})
        if self.protocol == "anthropic":
            kind = payload.get("type")
            if kind == "message_start":
                message = payload.get("message") or {}
                self.model = str(message.get("model") or self.model)
                self.usage.update(_usage(message, self.protocol) or {})
            elif kind == "content_block_start":
                block = payload.get("content_block") or {}
                if block.get("type") == "text":
                    self.append(content=block.get("text"))
                elif block.get("type") == "thinking":
                    self.append(reasoning=block.get("thinking"), source="thinking")
            elif kind == "content_block_delta":
                delta = payload.get("delta") or {}
                if delta.get("type") == "text_delta":
                    self.append(content=delta.get("text"))
                elif delta.get("type") == "thinking_delta":
                    self.append(reasoning=delta.get("thinking"), source="thinking")
            elif kind == "message_delta":
                self.finish_reason = (payload.get("delta") or {}).get("stop_reason") or self.finish_reason
            elif kind == "message_stop":
                self.ended = True
        elif self.protocol == "gemini":
            candidates = payload.get("candidates") or []
            first = candidates[0] if candidates and isinstance(candidates[0], dict) else {}
            for block in (first.get("content") or {}).get("parts") or []:
                if isinstance(block, dict):
                    self.append(reasoning=block.get("text"), source="thought") if block.get("thought") else self.append(content=block.get("text"))
            self.finish_reason = first.get("finishReason") or self.finish_reason
            self.ended = bool(self.finish_reason)
        else:
            choices = payload.get("choices") or []
            # 只消费第一个候选，不能把多个选择的正文/推理拼成一份稿。
            first = next((item for item in choices if isinstance(item, dict) and item.get("index", 0) == 0), {})
            delta = first.get("delta") or {}
            reasoning = delta.get("reasoning_content")
            source = "reasoning_content"
            if reasoning is None:
                reasoning, source = delta.get("reasoning"), "reasoning"
            self.append(content=delta.get("content"), reasoning=reasoning, source=source)
            self.finish_reason = first.get("finish_reason") or self.finish_reason


def request_stream(request, *, timeout, protocol, on_progress, cancelled, accumulator=None, return_payload=False):
    from .upstream import MAX_RESPONSE_BYTES, _opener, decode_payload

    state = accumulator if accumulator is not None else StreamAccumulator(protocol)
    started = time.monotonic()
    total = 0

    def check():
        if cancelled and cancelled():
            raise ApiError("RUN_CANCELLED", "作者取消；接收片段保留日志，未写入稿件。", status=409)
        if time.monotonic() - started > timeout:
            raise ai_remote_error(f"上游生成超时（{timeout:g} 秒）；未自动重试。")

    def accept(data):
        if data.strip() == "[DONE]":
            state.ended = True
            return
        try:
            payload = json.loads(data)
        except ValueError:
            raise ai_remote_error("上游流式事件不是合法 JSON；接收片段已保留。") from None
        state.feed(payload)
        on_progress(state.snapshot())

    try:
        with _opener().open(request, timeout=timeout) as response:
            # 有些兼容网关忽略 stream 并返回普通 JSON；不补发第二次请求。
            if "text/event-stream" not in response.headers.get("Content-Type", "").lower():
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                check()
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ai_remote_error("上游响应过大。")
                try:
                    payload = json.loads(raw.decode("utf-8-sig"))
                    result = decode_payload(payload, protocol)
                except (ValueError, TypeError, UnicodeDecodeError):
                    raise ai_remote_error("上游返回的不是合法 JSON。") from None
                result["transport"] = "buffered"
                on_progress(result)
                if return_payload:
                    result['raw_payload'] = payload
                return result, round(time.monotonic() - started, 3)
            data, event_bytes = [], 0
            while True:
                check()
                line = response.readline(min(MAX_STREAM_EVENT_BYTES - event_bytes, MAX_STREAM_WIRE_BYTES - total) + 1)
                if not line:
                    break
                total += len(line)
                state.wire_bytes = total
                event_bytes += len(line)
                if total > MAX_STREAM_WIRE_BYTES:
                    raise ai_remote_error("上游流式响应过大；接收片段已保留。")
                if event_bytes > MAX_STREAM_EVENT_BYTES:
                    raise ai_remote_error("上游流式单事件过大；接收片段已保留。")
                check()
                try:
                    text = line.decode("utf-8-sig").rstrip("\r\n")
                except UnicodeDecodeError:
                    raise ai_remote_error("上游流式响应编码无效。") from None
                if not text:
                    if data:
                        accept("\n".join(data))
                        data = []
                    event_bytes = 0
                    if state.ended:
                        break
                elif text.startswith("data:"):
                    data.append(text[5:].lstrip(" "))
            if data:
                accept("\n".join(data))
            if not state.ended:
                raise ai_remote_error("上游流式连接提前结束；未收到结束标记，片段未作为完整稿件保存。")
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        message = "上游要求重定向，已停止请求" if 300 <= code < 400 else "上游流式请求失败，请检查接入支持与配置"
        raise ai_remote_error(f"{message}（HTTP {code}）；未自动重试。", details={"status": code}) from None
    except (socket.timeout, TimeoutError):
        raise ai_remote_error(f"上游生成超时（{timeout:g} 秒）；未自动重试。", details=state.snapshot()) from None
    except (OSError, http.client.HTTPException):
        raise ai_remote_error("上游流式连接中断；已保留接收片段，未自动重试。", details=state.snapshot()) from None
    except (ValueError, TypeError, AttributeError):
        raise ai_remote_error("上游流式事件结构不兼容；已保留接收片段。", details=state.snapshot()) from None
    except ApiError as exc:
        # 取消、坏事件与结束标记缺失也要留下已接收的推理与正文，绝不当作成功稿。
        exc.details = {**state.snapshot(), **(exc.details or {})}
        raise
    result = state.snapshot()
    if return_payload:
        result['raw_payload'] = state.payload()
    return result, round(time.monotonic() - started, 3)
