"""memory_vault 的异常类型。

CLI 用 ``code`` 把异常映射成稳定错误码（README 有列出）。
"""

from __future__ import annotations


class VaultError(Exception):
    """所有业务异常基类。"""

    code = "VAULT_ERROR"

    def __init__(self, message: str, *, code: str | None = None, details: dict | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.details = details or {}

    def to_dict(self) -> dict:
        out = {"ok": False, "code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


class ValidationError(VaultError):
    """输入不合法（缺字段/未知枚举/引用不存在）。"""

    code = "VALIDATION_ERROR"


class NotFoundError(VaultError):
    """目标行不存在。"""

    code = "NOT_FOUND"


class IdempotencyConflict(VaultError):
    """同一 idem_key 携带了不同请求内容（规格 §7，HTTP 语义 409）。"""

    code = "IDEMPOTENCY_CONFLICT"


class StaleContentError(VaultError):
    """章节修订的预期哈希不匹配（防止覆盖他人已经改过的正文）。"""

    code = "CHAPTER_HASH_MISMATCH"


class ParseError(ValidationError):
    """章节注解/正文解析失败。"""

    code = "PARSE_ERROR"


class CooldownRejected(VaultError):
    """仅在调用方希望用异常表达冷却拒绝时使用；核心 recall 返回结果字典，不抛异常。"""

    code = "COOLDOWN"
