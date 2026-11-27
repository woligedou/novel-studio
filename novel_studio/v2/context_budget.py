"""上下文装配计量；估算与上游账单分开，引用差异不丢弃上位独有文字。"""
from difflib import SequenceMatcher

from ..errors import ApiError


def reference_text(reference, base):
    if reference == base:
        return "（全文与当前底稿相同，已在底稿提供，省略重复副本。）"
    if len(reference) < 2500 or not base:
        return reference
    # 只省略底稿里逐字相同的区间；上位独有内容全部保留，不用摘要猜测硬约束。
    chunks, base_chunks = reference.splitlines(keepends=True), base.splitlines(keepends=True)
    matcher = SequenceMatcher(None, chunks, base_chunks, autojunk=False)
    offsets = [0]
    for chunk in chunks:
        offsets.append(offsets[-1] + len(chunk))
    ranges = []
    for tag, a, b, _, _ in matcher.get_opcodes():
        if tag != "equal" and a < b:
            start, end = offsets[max(0, a - 1)], offsets[min(len(chunks), b + 1)]
            if ranges and start <= ranges[-1][1]:
                ranges[-1] = (ranges[-1][0], max(end, ranges[-1][1]))
            else:
                ranges.append((start, end))
    if not ranges:
        return "（上位文字逐字包含于当前底稿，省略重复副本；原版本仍可供向上提问核对。）"
    compact = "\n".join(f"[上位原文字符 {a}:{b}]\n{reference[a:b]}" for a, b in ranges)
    if len(compact) >= len(reference) * 0.85:
        return reference
    return "（仅省略当前底稿已有的相同文字；以下为全部不同区间及相邻原文，不是完整原稿。）\n" + compact


def measure(system, prompt, settings=None):
    settings = settings or {}
    # 未知供应商不冒充精确 tokenizer；UTF-8 字节数是偏保守的预算估计，实际用量只认 usage。
    estimate = len((system + prompt).encode("utf-8")) + 128
    reserve = settings.get("max_output_tokens") or 8192
    limit = settings.get("context_window_tokens", 0)
    result = {"input_characters": len(system) + len(prompt), "input_token_estimate": estimate,
              "estimate_method": "utf8_bytes_plus_128_conservative",
              "output_reserved_tokens": reserve, "configured_context_tokens": limit,
              "model_context_verified": False}
    if limit and estimate + reserve > limit:
        raise ApiError("CONTEXT_TOKEN_BUDGET", "保守输入估算加输出预留超过本章配置的 token 窗口；"
                       "未截断正文、未发起调用。请扩大已核实的模型窗口预算或缩小为完整场景任务。",
                       status=422, details=result)
    return result


def usage_summary(calls):
    input_total = output_total = reported = 0
    for call in calls:
        usage = call.get("usage")
        if not isinstance(usage, dict):
            continue
        # 不把缺失用量当零，也不重复累计流式快照；每次实际调用只用最终账单。
        inp = usage.get("prompt_tokens", usage.get("input_tokens", usage.get("promptTokenCount")))
        out = usage.get("completion_tokens", usage.get("output_tokens", usage.get("candidatesTokenCount")))
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 for v in (inp, out)):
            continue
        input_total += inp
        output_total += out
        reported += 1
    return {"calls": len(calls), "reported_calls": reported, "unreported_calls": len(calls) - reported,
            "reported_input_tokens": input_total, "reported_output_tokens": output_total,
            "complete": reported == len(calls),
            "note": "含失败、提问与续写调用；缺失账单不估作实际消耗，缓存/推理明细保留在各次 usage。"}


def relevant_terms(query, characters=()):
    import re
    names = {c.get("name", "") for c in characters if c.get("name") and c["name"] in query}
    words = set(re.findall(r"[A-Za-z0-9_]{3,}|[\u4e00-\u9fff]{2,}", query))
    for word in tuple(words):
        if len(word) > 4:
            words.update(word[i:i + 3] for i in range(len(word) - 2))
    return names, sorted(words, key=lambda w: (-len(w), w))[:500]
