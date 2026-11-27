"""统一的 API 错误类型。

错误响应形状（见 docs/API_CONTRACT.md）::

    {"error": {"code": "...", "message": "...", "details": {...}|null}}

``ApiError`` 只在服务层抛出，HTTP 层负责序列化；内部错误（未捕获异常）
一律转成 500 INTERNAL，不把堆栈返回给客户端。
"""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """带 HTTP 状态码的可预期错误。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 400,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.status = int(status)
        self.details = details

    def to_payload(self) -> dict:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            }
        }

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return f"ApiError(code={self.code!r}, status={self.status}, message={self.message!r})"


# ----------------------------------------------------------------------
# 常用构造器：把错误码集中在这里，便于测试断言与文档检索。
# ----------------------------------------------------------------------
def validation(message: str, *, details: Any = None) -> ApiError:
    return ApiError("VALIDATION_ERROR", message, status=422, details=details)


def bad_request(message: str, *, details: Any = None) -> ApiError:
    return ApiError("BAD_REQUEST", message, status=400, details=details)


def not_found(code: str, message: str, *, details: Any = None) -> ApiError:
    return ApiError(code, message, status=404, details=details)


def stale_revision(expected: int, actual: int) -> ApiError:
    return ApiError(
        "STALE_REVISION",
        "草稿已被修改，请刷新后再操作。",
        status=409,
        details={"expected_revision": expected, "actual_revision": actual},
    )


def stale_check(reason: str, *, details: Any = None) -> ApiError:
    return ApiError(
        "STALE_CHECK",
        f"检查报告已过期：{reason}",
        status=409,
        details=details,
    )


def idempotency_conflict() -> ApiError:
    return ApiError(
        "IDEMPOTENCY_CONFLICT",
        "同一个幂等键已用于不同的签收请求。",
        status=409,
    )


def check_blocking(issues: list[dict]) -> ApiError:
    return ApiError(
        "CHECK_BLOCKING",
        "检查存在 error 级问题，不能签收。",
        status=422,
        details={"issues": issues},
    )


def acknowledgement_required(verdict: str, issues: list[dict]) -> ApiError:
    return ApiError(
        "ACKNOWLEDGEMENT_REQUIRED",
        "检查未达到 clean，需要勾选承认不足并填写理由后才能签收。",
        status=422,
        details={"verdict": verdict, "issues": issues},
    )


def memory_replay_failed(message: str, *, details: Any = None) -> ApiError:
    return ApiError(
        "MEMORY_REPLAY_FAILED",
        f"在隔离临时库重放已签收章节失败，未发布任何改动：{message}",
        status=422,
        details=details,
    )


def annotation_parse_error(message: str, *, details: Any = None) -> ApiError:
    return ApiError(
        "ANNOTATION_PARSE_ERROR",
        f"记忆标注解析失败：{message}",
        status=422,
        details=details,
    )


def ai_not_configured(message: str = "尚未配置 AI 服务。", *, details: Any = None) -> ApiError:
    return ApiError("AI_NOT_CONFIGURED", message, status=422, details=details)


def ai_remote_error(message: str, *, details: Any = None) -> ApiError:
    return ApiError("AI_REMOTE_ERROR", message, status=502, details=details)


def internal(message: str = "服务内部错误。") -> ApiError:
    return ApiError("INTERNAL_ERROR", message, status=500)
