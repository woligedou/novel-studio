"""Windows current-user DPAPI storage. Never fall back to plaintext on failure.

Only credentials are encrypted, not novel text. Existing backups are outside this
migration; copying a protected DB to another Windows account requires new keys.
"""
from __future__ import annotations

import base64
import ctypes
import os
from ctypes import wintypes

from .errors import ApiError

PREFIX = "dpapi:user:v1:"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _crypt(data: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise ApiError("KEY_PROTECTION_UNAVAILABLE", "密钥保护需要 Windows 当前用户环境；不会退回明文保存。", status=500)
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    protect = crypt32.CryptProtectData
    protect.argtypes = [ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    protect.restype = wintypes.BOOL
    unprotect = crypt32.CryptUnprotectData
    unprotect.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    unprotect.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = _Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN; deliberately NOT CRYPTPROTECT_LOCAL_MACHINE.
        ok = unprotect(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)) if decrypt else protect(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
        if not ok:
            raise ApiError("KEY_PROTECTION_FAILED", "无法保护或解锁密钥。请使用原 Windows 用户，或重新配置密钥；未回退明文。", status=500)
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        ctypes.memset(buffer, 0, len(data))
        if target.pbData:
            ctypes.memset(target.pbData, 0, target.cbData)
            kernel32.LocalFree(target.pbData)


def protect_key(value: str) -> str:
    return PREFIX + base64.b64encode(_crypt(value.encode("utf-8"), decrypt=False)).decode("ascii") if value else ""


def reveal_key(value: str) -> str:
    if not value or not value.startswith(PREFIX):
        # Only legacy migration/compatibility reads may encounter plaintext.
        return value
    try:
        return _crypt(base64.b64decode(value[len(PREFIX):], validate=True), decrypt=True).decode("utf-8")
    except (ValueError, UnicodeError):
        raise ApiError("KEY_PROTECTION_FAILED", "已保存密钥无法解锁，请重新配置；未回退明文。", status=500) from None


def migrate_keys(db) -> int:
    """All-or-nothing migration of v2 AND legacy settings, idempotent on restart."""
    count = 0
    with db.tx() as conn:
        for table in ("ai_settings", "v2_providers"):
            for row in conn.execute(f"SELECT id, api_key FROM {table}").fetchall():
                value = row["api_key"] or ""
                if value.startswith(PREFIX):
                    reveal_key(value)  # Fail clearly for a foreign/corrupted credential.
                elif value:
                    protected = protect_key(value)
                    if reveal_key(protected) != value:
                        raise ApiError("KEY_PROTECTION_FAILED", "密钥保护校验失败，未更改原设置。", status=500)
                    conn.execute(f"UPDATE {table} SET api_key = ? WHERE id = ?", (protected, row["id"]))
                    count += 1
    if count:
        with db.read() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return count
