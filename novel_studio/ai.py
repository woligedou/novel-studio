"""AI 生成：demo（本地确定性样例）与 remote（用户显式配置的 OpenAI 兼容服务）。

安全约定：

* 只有用户点击"生成"或"获取上游模型"才会联网；启动、检查、签收不会联网；
* remote 只使用设置里用户填写的 base_url，不做任何默认联网；
* api_key 只用于 Authorization 头，绝不出现在日志、错误消息或响应中；
* demo 模式产物必须带稳定可见的标记，且完全不访问网络。
"""

from __future__ import annotations

import http.client
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from .errors import ai_remote_error, validation

DEFAULT_GENERATION_TIMEOUT = 300.0
MODEL_LIST_TIMEOUT = 20.0

DEMO_HEADER = "【演示生成 · 非真实 AI 输出】"
DEMO_FOOTER = "【演示结束 · 本内容由本地确定性样例生成，未调用网络】"

_SYSTEM_PROMPT = (
    "你是一名中文网络小说写作助手。请只根据用户给出的作品设定、已签收前文与本章计划"
    "续写或改写章节正文；不要声称自己已经理解全文；人物资料与未来规划只是作者的计划，"
    "不是已经发生的事实；不要泄露作者私有设定之外的推断。直接输出正文，不要输出解释。"
)


def demo_generate(*, task: str, instruction: str, chapter_number: int, context_summary: str) -> str:
    """确定性的本地样例：同样的输入永远得到同样的文本，便于测试与演示。"""
    intent = (instruction or "").strip()
    if len(intent) > 200:
        intent = intent[:200] + "…"
    action = "改写当前章" if task == "revise" else "起草"
    lines = [
        DEMO_HEADER,
        "",
        f"（本地演示模式，{action}第{chapter_number}章；以下文字由确定性样例生成，"
        "仅用于走通接口链路，不代表真实 AI 写作质量，也未访问网络。）",
        "",
        f"雾灯镇的雨还在下。第{chapter_number}章的故事从一扇半掩的门开始。",
        "沈砚把伞收了，门槛上的水痕一直延伸到灶台边；柳娘没有抬头，只把灯芯挑亮了一寸。",
    ]
    if intent:
        lines.append(f"按照你的要求（{intent}），这一节先把线索压住，留到下一章再翻。")
    else:
        lines.append("这一节没有额外要求，先把线索压住，留到下一章再翻。")
    lines += [
        "阿七在门外咳了一声，说货郎的担子今天没有经过镇口。屋里安静下来，只有雨声。",
        "",
        f"（参考上下文：{context_summary or '暂无已签收前文'}）",
        "",
        DEMO_FOOTER,
    ]
    return "\n".join(lines)


def _endpoint(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/models"):
        base = base[:-len("/models")]
    return base + "/chat/completions"


def models_endpoint(base_url: str) -> str:
    """保留用户的上游前缀，不猜测或偷偷切换供应商。"""
    base = base_url.strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(base)
        port = parsed.port
    except ValueError:
        raise validation("上游地址格式不正确。") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(char.isspace() or ord(char) < 32 for char in base)
        or "\\" in base
    ):
        raise validation("请填写 http/https API 基础地址，不要在地址中包含密钥、查询参数或片段。")
    path = parsed.path.rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if path.endswith(suffix):
            path = path[:-len(suffix)]
            break
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != (443 if parsed.scheme == "https" else 80):
        host += f":{port}"
    return urllib.parse.urlunsplit((parsed.scheme, host, path + "/models", "", ""))


class _NoModelRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 不把 Authorization 带到上游返回的未知地址。
        return None


def remote_models(*, base_url: str, api_key: str, timeout: float) -> list[dict]:
    request = urllib.request.Request(
        models_endpoint(base_url),
        method="GET",
        headers={"Accept": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    limit = 4 * 1024 * 1024
    try:
        with urllib.request.build_opener(_NoModelRedirect()).open(request, timeout=timeout) as response:
            raw = response.read(limit + 1)
    except urllib.error.HTTPError as exc:
        descriptions = {
            401: "上游鉴权失败，请检查 API Key。",
            403: "上游拒绝访问模型列表，请检查密钥权限。",
            404: "上游没有找到模型列表接口，请检查 API 基础地址，或手动填写模型 ID。",
            405: "上游不支持获取模型列表，请手动填写模型 ID。",
            429: "上游请求过于频繁或额度受限，请稍后重试。",
        }
        message = descriptions.get(exc.code, "获取上游模型列表失败。")
        if 300 <= exc.code < 400:
            message = "上游要求重定向；为保护密钥已停止请求，请填写最终 API 地址。"
        # 不回传上游正文、Location、异常 URL，避免上游回显密钥。
        exc.close()
        raise ai_remote_error(f"{message}（HTTP {exc.code}）", details={"status": exc.code}) from None
    except (socket.timeout, TimeoutError):
        raise ai_remote_error("获取上游模型列表超时，请稍后重试。") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise ai_remote_error("获取上游模型列表超时，请稍后重试。") from None
        raise ai_remote_error("无法连接上游模型接口，请检查地址、网络与证书。") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise ai_remote_error("无法读取上游模型列表，请检查地址和密钥格式。") from None
    if len(raw) > limit:
        raise ai_remote_error("上游模型列表响应过大。")
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise ai_remote_error("上游返回的不是有效 JSON 模型列表，请检查 API 基础地址。") from None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise ai_remote_error("上游模型列表格式不兼容：需要 data 数组；可手动填写模型 ID。")
    models: list[dict] = []
    seen: set[str] = set()
    for item in data:
        model_id = item.get("id") if isinstance(item, dict) else None
        if not isinstance(model_id, str):
            continue
        model_id = model_id.strip()
        if (not model_id or len(model_id) > 200 or any(ord(c) < 32 for c in model_id)
                or (api_key and api_key in model_id) or model_id in seen):
            continue
        seen.add(model_id)
        models.append({"id": model_id})
    if data and not models:
        raise ai_remote_error("上游未返回可识别的模型 ID，可手动填写模型 ID。")
    return models


def remote_generate(
    *,
    base_url: str,
    model: str,
    api_key: str,
    prompt: str,
    timeout: float,
) -> str:
    url = _endpoint(base_url)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ai_remote_error("AI 服务地址无效，只支持 http/https。")
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.8,
        "stream": False,
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    timeout_message = (
        f"AI 服务等待响应超时（超时阈值 {timeout:g} 秒）。"
        "未自动重试，也未修改草稿；请检查上游服务状态，或稍后手动重试。"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            raw = response.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        if status in {408, 504}:
            raise ai_remote_error(
                f"上游 AI 服务返回超时（HTTP {status}）。"
                "这是上游返回的超时；未自动重试，也未修改草稿，请稍后手动重试。",
                details={"status": status, "source": "upstream"},
            ) from None
        raise ai_remote_error(
            f"AI 服务返回 HTTP {status}，请检查地址、模型名与密钥。",
            details={"status": status},
        ) from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason):
            raise ai_remote_error(timeout_message, details={"timeout": timeout, "source": "client"}) from None
        raise ai_remote_error(
            "无法连接 AI 服务，请检查 base_url 与本机网络。"
        ) from None
    except (socket.timeout, TimeoutError):
        raise ai_remote_error(timeout_message, details={"timeout": timeout, "source": "client"}) from None
    except OSError:
        raise ai_remote_error("AI 服务连接失败。") from None
    if status >= 400:
        raise ai_remote_error(f"AI 服务返回 HTTP {status}。", details={"status": status})
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ai_remote_error("AI 服务返回的不是合法 JSON。") from exc
    choices = payload.get("choices") if isinstance(payload, dict) else None
    content = ""
    if isinstance(choices, list) and choices:
        first = choices[0] if isinstance(choices[0], dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        content = message.get("content") or first.get("text") or ""
    if not isinstance(content, str) or not content.strip():
        raise ai_remote_error("AI 服务返回了空内容。")
    return content.strip()
