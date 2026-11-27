"""OpenAI Chat Completions / Anthropic Messages / Gemini generateContent。

边界：
* 只支持 http/https；演示模式不经过这里；
* 禁止重定向，避免把 Authorization 头转发给未校验的地址；
* 不打印/返回密钥；错误只描述 HTTP 状态或超时，不回显上游正文；
* 不重试（运行引擎也不自动重试），由作者显式再次运行。
"""

from __future__ import annotations

import http.client
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from ..errors import ai_remote_error, validation

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
USER_AGENT = "novel-studio/0.2"
PROTOCOLS = ("openai-chat", "anthropic", "gemini")


def validate_protocol(protocol: str) -> str:
    if protocol not in PROTOCOLS:
        raise validation("不支持的上游协议。", details={"field": "protocol", "supported": list(PROTOCOLS)})
    return protocol


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


class _SystemProxy(urllib.request.ProxyHandler):
    """保留用户系统/环境代理；仅 loopback 直连，避免测试服务被代理改写。"""

    def proxy_open(self, req, proxy, type):  # noqa: ANN001
        host = req.host or ""
        if host.startswith("["):
            hostname = host[1:].split("]", 1)[0]
        else:
            hostname = host.split(":", 1)[0]
        if hostname in {"127.0.0.1", "localhost", "::1"}:
            return None
        return super().proxy_open(req, proxy, type)


def _opener() -> urllib.request.OpenerDirector:
    # 不传空 ProxyHandler：显式保留系统/环境代理设置（勿全局直连）。
    return urllib.request.build_opener(_SystemProxy(), _NoRedirect())


def normalize_base_url(base_url: str, *, allow_empty: bool = True) -> str:
    value = (base_url or "").strip()
    if not value:
        if allow_empty:
            return ""
        raise validation("base_url 不能为空。", details={"field": "base_url"})
    if len(value) > 1000 or any(ch in value for ch in "\r\n\\"):
        raise validation("base_url 不合法。", details={"field": "base_url"})
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise validation(
            "base_url 只支持 http/https 且必须包含主机。", details={"field": "base_url"}
        )
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise validation(
            "base_url 不能包含用户信息、查询串或片段。", details={"field": "base_url"}
        )
    return value.rstrip("/")


def _api_base(base_url: str, protocol: str) -> str:
    base = normalize_base_url(base_url, allow_empty=False)
    for suffix in ("/chat/completions", "/messages", "/models"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
            break
    # A bare host is useful for official endpoints and common compatible gateways.
    # Explicit non-root prefixes are preserved exactly; never try another protocol.
    if not urllib.parse.urlsplit(base).path.rstrip("/"):
        base += "/v1beta" if protocol == "gemini" else "/v1"
    return base


def _headers(api_key: str, protocol: str) -> dict:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if protocol == "anthropic":
        headers.update({"x-api-key": api_key, "anthropic-version": "2023-06-01"})
    elif protocol == "gemini":
        headers["x-goog-api-key"] = api_key
    else:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _request_json(
    request: urllib.request.Request, *, timeout: float, label: str
) -> tuple[dict, float]:
    import time

    started = time.monotonic()
    try:
        with _opener().open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if 300 <= code < 400:
            raise ai_remote_error(
                f"{label}要求重定向；为保护密钥已停止请求。",
                details={"status": code},
            ) from None
        descriptions = {
            401: "上游鉴权失败，请检查 API Key。",
            403: "上游拒绝访问，请检查密钥权限。",
            404: "上游没有找到该接口，请检查 base_url。",
            429: "上游请求过于频繁或额度受限，请稍后重试。",
        }
        message = descriptions.get(code, f"{label}失败。")
        raise ai_remote_error(message + f"（HTTP {code}）", details={"status": code}) from None
    except (socket.timeout, TimeoutError):
        raise ai_remote_error(
            f"{label}超时（{timeout:g} 秒）；未自动重试。", details={"timeout": timeout}
        ) from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise ai_remote_error(
                f"{label}超时（{timeout:g} 秒）；未自动重试。", details={"timeout": timeout}
            ) from None
        raise ai_remote_error(f"无法连接{label}，请检查地址与网络。") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise ai_remote_error(f"无法读取{label}响应。") from None
    elapsed = round(time.monotonic() - started, 3)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ai_remote_error(f"{label}响应过大。")
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise ai_remote_error(f"{label}返回的不是合法 JSON。") from None
    if not isinstance(payload, dict):
        raise ai_remote_error(f"{label}返回格式不兼容。")
    return payload, elapsed


def _usage(payload: dict, protocol: str = "openai-chat") -> dict | None:
    usage = payload.get("usageMetadata" if protocol == "gemini" else "usage")
    if not isinstance(usage, dict):
        return None
    result: dict = {}
    keys = {
        "openai-chat": ("prompt_tokens", "completion_tokens", "total_tokens"),
        "anthropic": ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"),
        "gemini": ("promptTokenCount", "candidatesTokenCount", "totalTokenCount", "thoughtsTokenCount", "cachedContentTokenCount"),
    }[protocol]
    for key in keys:
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            result[key] = value
    # 缓存和推理是总量的明细，不另加进汇总；只保存数值，避免任意上游文本混入日志。
    if protocol == "openai-chat":
        for key in ("prompt_tokens_details", "completion_tokens_details"):
            details = usage.get(key)
            if isinstance(details, dict):
                clean = {name: value for name, value in details.items()
                         if isinstance(value, int) and not isinstance(value, bool) and value >= 0}
                if clean:
                    result[key] = clean
    return result or None


def chat_completion(
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    prompt: str,
    timeout: float,
    temperature: float,
    protocol: str = "openai-chat",
    on_progress=None,
    cancelled=None,
    max_output_tokens: int = 0,
) -> dict:
    validate_protocol(protocol)
    if not model.strip():
        raise validation("model 不能为空。", details={"field": "model"})
    if not api_key:
        raise ai_remote_error("该 provider 没有可用 API Key。")
    base = _api_base(base_url, protocol)
    endpoint = base + "/chat/completions"
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        "temperature": float(temperature),
        "stream": on_progress is not None,
    }
    if protocol == "anthropic":
        endpoint = base + "/messages"
        body = {
            "model": model, "system": system_prompt,
            "messages": [{"role": "user", "content": prompt}],
            # Omit optional sampling parameters: recent Claude models/API versions
            # reject them. 2023-06-01 remains the broad gateway-compatible wire version.
            "max_tokens": 8192, "stream": on_progress is not None,
        }
    elif protocol == "gemini":
        model_name = model.removeprefix("models/")
        endpoint = base + "/models/" + urllib.parse.quote(model_name, safe="") + ":generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": float(temperature)},
        }
        if on_progress is not None:
            endpoint = endpoint.removesuffix(":generateContent") + ":streamGenerateContent?alt=sse"
    if max_output_tokens:
        if protocol == "anthropic":
            body["max_tokens"] = max_output_tokens
        elif protocol == "gemini":
            body["generationConfig"]["maxOutputTokens"] = max_output_tokens
        else:
            body["max_tokens"] = max_output_tokens
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            **_headers(api_key, protocol),
            **({"Accept": "text/event-stream, application/json"} if on_progress is not None else {}),
        },
    )
    if on_progress is not None:
        from .streaming import request_stream

        result, elapsed = request_stream(request, timeout=timeout, protocol=protocol,
                                        on_progress=on_progress, cancelled=cancelled)
    else:
        payload, elapsed = _request_json(request, timeout=timeout, label="上游生成")
        result = decode_payload(payload, protocol)
        result["transport"] = "buffered"
    content, finish_reason = result["content"], result["finish_reason"]
    # 六阶是纯成文任务；过滤、工具调用或暂停都不是正文完成，不能因收到结束帧而放行。
    incomplete_reasons = {"length", "max_tokens", "max_output_tokens", "content_filter", "safety", "recitation", "refusal", "blocked",
        "language", "other", "blocklist", "prohibited_content", "spii", "malformed_function_call", "unexpected_tool_call",
        "too_many_tool_calls", "missing_thought_signature", "malformed_response", "escalation", "image_safety",
        "image_prohibited_content", "image_other", "no_image", "image_recitation", "tool_use", "tool_calls", "function_call", "pause_turn"}
    if str(finish_reason).lower() in incomplete_reasons:
        raise ai_remote_error(
            f"上游输出未完整结束（{finish_reason}）；已保留返回片段，未作为完整稿件继续流转。",
            details=result,
        )
    if not content.strip():
        raise ai_remote_error("上游返回了空内容。", details=result)
    return {**result, "elapsed_seconds": elapsed, "model": result.get("model") or model}


def decode_payload(payload: dict, protocol: str) -> dict:
    """正文和上游显式推理字段分离；不从标签、密文或缺失字段猜测内部过程。"""
    if not isinstance(payload, dict):
        raise ai_remote_error("上游返回格式不兼容。")
    finish_reason = ""
    reasoning, reasoning_source = "", ""
    if protocol == "anthropic":
        finish_reason = payload.get("stop_reason") or ""
        blocks = payload.get("content")
        content = "".join(block["text"] for block in (blocks if isinstance(blocks, list) else [])
                          if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str))
        reasoning = "".join(block["thinking"] for block in (blocks if isinstance(blocks, list) else [])
                            if isinstance(block, dict) and block.get("type") == "thinking" and isinstance(block.get("thinking"), str))
        reasoning_source = "thinking" if reasoning else ""
    elif protocol == "gemini":
        candidates = payload.get("candidates")
        first = candidates[0] if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict) else {}
        finish_reason = first.get("finishReason") or ""
        message = first.get("content") if isinstance(first.get("content"), dict) else {}
        blocks = message.get("parts")
        content = "".join(block["text"] for block in (blocks if isinstance(blocks, list) else [])
                          if isinstance(block, dict) and not block.get("thought") and isinstance(block.get("text"), str))
        reasoning = "".join(block["text"] for block in (blocks if isinstance(blocks, list) else [])
                            if isinstance(block, dict) and block.get("thought") and isinstance(block.get("text"), str))
        reasoning_source = "thought" if reasoning else ""
    else:
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ai_remote_error("上游没有返回 choices 内容。")
        first = choices[0] if isinstance(choices[0], dict) else {}
        finish_reason = first.get("finish_reason") or ""
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        content = message.get("content")
        for key in ("reasoning_content", "reasoning"):
            if isinstance(message.get(key), str) and message[key]:
                reasoning, reasoning_source = message[key], key
                break
    return {
        "content": content if isinstance(content, str) else "",
        "reasoning": reasoning, "reasoning_source": reasoning_source,
        "finish_reason": finish_reason,
        "usage": _usage(payload, protocol),
        "model": str(payload.get("model") or payload.get("modelVersion") or ""),
    }


def list_models(*, base_url: str, api_key: str, timeout: float, protocol: str = "openai-chat") -> dict:
    import time

    validate_protocol(protocol)
    if not api_key:
        raise ai_remote_error("该 provider 没有可用 API Key。")
    endpoint = _api_base(base_url, protocol) + "/models"
    started = time.monotonic()
    models: list[dict] = []
    seen: set[str] = set()
    pages: set[str] = set()
    cursor = ""
    for _ in range(100):
        if cursor in pages:
            raise ai_remote_error("上游模型分页重复，未保存不完整列表。")
        pages.add(cursor)
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            raise ai_remote_error("获取上游模型列表超时，未保存不完整列表。")
        query = {}
        if cursor:
            query["pageToken" if protocol == "gemini" else "after_id"] = cursor
        url = endpoint + ("?" + urllib.parse.urlencode(query) if query else "")
        payload, _elapsed = _request_json(urllib.request.Request(url, method="GET", headers=_headers(api_key, protocol)), timeout=remaining, label="上游模型列表")
        data = payload.get("models" if protocol == "gemini" else "data")
        if not isinstance(data, list):
            raise ai_remote_error("上游模型列表格式与所选协议不兼容。")
        for item in data:
            if not isinstance(item, dict):
                continue
            if protocol == "gemini":
                methods = item.get("supportedGenerationMethods")
                if isinstance(methods, list) and "generateContent" not in methods:
                    continue
            model_id = item.get("name" if protocol == "gemini" else "id")
            if not isinstance(model_id, str):
                continue
            model_id = model_id.strip()
            if protocol == "gemini":
                model_id = model_id.removeprefix("models/")
            if (not model_id or len(model_id) > 200 or any(ord(ch) < 32 for ch in model_id)
                    or api_key in model_id or model_id in seen):
                continue
            seen.add(model_id)
            models.append({"id": model_id})
        next_cursor = payload.get("nextPageToken") if protocol == "gemini" else payload.get("last_id") if protocol == "anthropic" and payload.get("has_more") else None
        if not next_cursor:
            if protocol == "anthropic" and payload.get("has_more"):
                raise ai_remote_error("上游模型分页缺少游标，未保存不完整列表。")
            return {"models": models, "elapsed_seconds": round(time.monotonic() - started, 3)}
        if not isinstance(next_cursor, str):
            raise ai_remote_error("上游模型分页格式不兼容。")
        cursor = next_cursor
    raise ai_remote_error("上游模型分页过多，未保存不完整列表。")
