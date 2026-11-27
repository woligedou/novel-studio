"""角色记忆体（Character Memory Vault）0.1.0 —— 执行规格 v2.0 MVP。

本地单人单作品、仅 Python 标准库 + sqlite3。核心是两层记忆：

* **真值层**：章节、世界事实、事件、参与关系、承诺等作者侧数据；
* **角色记忆层**：``belief_event`` 事件流 + 可整表重放的 ``memory_unit`` 派生缓存。

主要入口是 :class:`memory_vault.store.Vault`，CLI 见 ``python -m memory_vault``。

快速开始::

    from memory_vault import Vault

    with Vault("book.db") as vault:
        vault.import_book("samples/book")
        print(vault.check(1)["verdict"])
        print(vault.view_character("shen", 1)["summary"])
"""

from __future__ import annotations

__version__ = "0.1.0"
PROGRAM_VERSION = __version__
SPEC_VERSION = "2.0"

from .errors import (  # noqa: E402
    CooldownRejected,
    IdempotencyConflict,
    NotFoundError,
    ParseError,
    StaleContentError,
    ValidationError,
    VaultError,
)
from .store import DEFAULT_ACTOR, POLICY_VERSION, TABLES, Vault  # noqa: E402

__all__ = [
    "Vault",
    "VaultError",
    "ValidationError",
    "NotFoundError",
    "IdempotencyConflict",
    "StaleContentError",
    "ParseError",
    "CooldownRejected",
    "PROGRAM_VERSION",
    "SPEC_VERSION",
    "POLICY_VERSION",
    "DEFAULT_ACTOR",
    "TABLES",
    "__version__",
]
