"""运行观察数据脱敏；流式半个密钥也不能先显示、等下一块到达才补救。"""
import re

from . import prompts


def visible_text(text, secrets, *, complete=False):
    value = str(text or "")
    if not complete:
        for secret in secrets:
            if len(secret) < 4:
                continue
            for size in range(min(len(secret) - 1, len(value)), 0, -1):
                if value.endswith(secret[:size]):
                    value = value[:-size]
                    break
        value = re.sub(r"(?i)(?:\bsk-[A-Za-z0-9._-]*|bearer\s+\S*|api[_-]?key[\"']?\s*[:=]\s*[\"']?[^\"'\s,}]*)$", "[REDACTED]", value)
    return prompts.redact_text(value, secrets)
