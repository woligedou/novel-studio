"""C1 系列检查器（规格 §6.0/§6.1）。

判定入口严格按规格顺序：
1. speaker_id IS NULL AND channel='narration' → 全知叙述，跳过 C1 系列（双条件）。
2. speaker_id IS NULL 且不是 narration → C1e(info)，记 unattributed，不判知情。
3. 先判知情：任一 prop 未被获取路径覆盖 → author_explained ? author_override(info) : C1(error/warn)。
4. 仅当 C1 未触发才按 intent：lie→C1c(info)；guess|uncertain→C1d(info)；
   与 world_fact 冲突但等于该角色 belief→C1b(info)。
5. intent 永不豁免第 3 步。
另外：C1f 检查"曾知但想不起却准确复述"（R<0.5 冻结、本场景无 recall）。
"""

from __future__ import annotations

import json

from .. import decay
from .common import (
    belief_matches,
    chapter_time,
    compatible,
    coverage_props,
    has_recall_in_scene,
    make_issue,
    norm,
    truth_conflicts,
    truth_facts,
    truth_texts,
)

_NEGATIONS = ("不", "没", "未", "别", "无")


def _props_of(assertion) -> list[str]:
    try:
        value = json.loads(assertion["props"])
    except (TypeError, json.JSONDecodeError):
        return []
    return list(value or [])


def _speaker_names(vault, speaker_id: str) -> list[str]:
    row = vault.conn.execute(
        "SELECT names FROM character_profile WHERE char_id = ?", (speaker_id,)
    ).fetchone()
    if row is None:
        return []
    try:
        names = json.loads(row["names"] or "{}")
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(names, dict):
        return [str(name) for name in names if name]
    collected: list[str] = []
    primary = names.get("primary")
    if primary:
        collected.append(str(primary))
    for key in ("aliases", "address"):
        for name in names.get(key) or []:
            if name:
                collected.append(str(name))
    return collected


def _restates_truth(vault, assertion, chapter_no: int, props: list[str]) -> bool:
    """判断断言是否在"准确复述"已知细节。

    强匹配：命题与真值文本兼容（相等/包含）。
    弱匹配（规则版补充）：第一人称、无否定词，且真值对象正是说话人本人
    （例如"人是我放走的"复述"放走纵火者的人是柳娘"）。
    """
    texts: list[str] = []
    facts: list[dict] = []
    for prop in props:
        texts.extend(truth_texts(vault, prop, chapter_no))
        facts.extend(truth_facts(vault, prop, chapter_no))
    if not texts and not facts:
        return False

    proposition = assertion["proposition"] or ""
    if any(compatible(proposition, text) for text in texts):
        return True

    speaker = assertion["speaker_id"]
    names = _speaker_names(vault, speaker) if speaker else []
    if not names:
        return False
    if not any(pronoun in proposition for pronoun in ("我", "俺", "本人")):
        return False
    if any(negative in proposition for negative in _NEGATIONS):
        return False
    replaced = proposition
    for name in names:
        for pronoun in ("我", "俺", "本人"):
            replaced = replaced.replace(pronoun, name)
    normalized = norm(replaced)
    for fact in facts:
        obj = norm(fact["object"])
        if obj and obj in normalized and any(norm(name) in obj for name in names):
            return True
    return False


def _c1f_issues(vault, assertion, chapter_no: int, props: list[str]) -> list[dict]:
    """C1f：有 acquire、exempt=0、suppressed=0、R<0.5、本场景无 recall，却准确复述细节。"""
    speaker = assertion["speaker_id"]
    if not speaker or not props:
        return []
    if not _restates_truth(vault, assertion, chapter_no, props):
        return []

    when = assertion["story_time"]
    if when is None:
        when = chapter_time(vault, chapter_no)
    if when is None:
        return []  # 时间未知 → 不做冻结判定（对应 decay_unknown，而不是猜测）

    units = vault._replay_until(speaker, chapter_no, assertion["scene_seq"] + 1)
    issues: list[dict] = []
    for (ref_kind, ref_id), unit in units.items():
        if not set(unit["visible_props"]) & set(props):
            continue
        state = decay.state_at(
            story_time=when,
            last_recall_story_time=unit["last_recall_story_time"],
            stability=unit["S"],
            exempt=bool(unit["exempt"]),
            suppressed=bool(unit["suppressed"]),
        )
        if state["status"] != "frozen":
            continue
        if has_recall_in_scene(vault, speaker, chapter_no, assertion["scene_seq"], ref_id):
            continue
        issues.append(
            make_issue(
                "C1f",
                "warn",
                chapter_no,
                "角色曾获知该细节，但记忆已自然冻结（R<0.5）且本场景无 recall，却仍准确复述。",
                assertion_id=assertion["assertion_id"],
                speaker_id=speaker,
                ref_kind=ref_kind,
                ref_id=ref_id,
                R=state["R"],
                props=props,
            )
        )
    return issues


def run_c1(vault, chapter_no: int, chapter, assertions: list[dict], extraction_complete: bool) -> dict:
    issues: list[dict] = []
    props_evaluated = 0
    props_unattributed = 0
    attributed = 0
    narration = 0
    severity = "error" if extraction_complete else "warn"

    for assertion in assertions:
        props = _props_of(assertion)
        speaker = assertion["speaker_id"]

        # 1. 全知叙述豁免（必须双条件）
        if speaker is None and assertion["channel"] in {"narration", "quotation"}:
            narration += 1
            continue

        # 2. 无对白归属
        if speaker is None:
            props_unattributed += len(props)
            issues.append(
                make_issue(
                    "C1e",
                    "info",
                    chapter_no,
                    "尚未取得可用于知情检查的说话人归属；这不等于正文对白含混，计入 coverage.unattributed。",
                    assertion_id=assertion["assertion_id"],
                    channel=assertion["channel"],
                    props=props,
                    evidence=assertion["proposition"],
                )
            )
            continue

        attributed += 1
        covered = coverage_props(vault, speaker, chapter_no, assertion["scene_seq"])
        uncovered = [prop for prop in props if prop not in covered]
        if uncovered:
            props_evaluated += len(props)
            if assertion["author_explained"]:
                issues.append(
                    make_issue(
                        "author_override",
                        "info",
                        chapter_no,
                        "语句包含角色未被覆盖的细节，但作者显式说明来源（author_explained=1）。",
                        assertion_id=assertion["assertion_id"],
                        speaker_id=speaker,
                        props=uncovered,
                        author_note=assertion["author_note"],
                    )
                )
            else:
                issues.append(
                    make_issue(
                        "C1",
                        severity,
                        chapter_no,
                        "语句包含无获取路径的命题细节（intent 不豁免知情判定）。",
                        assertion_id=assertion["assertion_id"],
                        speaker_id=speaker,
                        props=uncovered,
                        covered_props=sorted(covered),
                    )
                )
            continue

        props_evaluated += len(props)
        intent = assertion["intent"]

        # 4. 仅当 C1 未触发才按 intent 分类
        if intent == "lie":
            issues.append(
                make_issue(
                    "C1c",
                    "info",
                    chapter_no,
                    "角色已知情，但这句话是故意说谎。",
                    assertion_id=assertion["assertion_id"],
                    speaker_id=speaker,
                )
            )
        elif intent in ("guess", "uncertain"):
            issues.append(
                make_issue(
                    "C1d",
                    "info",
                    chapter_no,
                    "角色已知情，但这句话是猜测/不确定表达。",
                    assertion_id=assertion["assertion_id"],
                    speaker_id=speaker,
                    intent=intent,
                )
            )
        elif truth_conflicts(vault, assertion["proposition"], props, chapter_no) and belief_matches(
            vault, speaker, chapter_no, assertion["scene_seq"], assertion["proposition"], props
        ):
            issues.append(
                make_issue(
                    "C1b",
                    "info",
                    chapter_no,
                    "语句与 world_fact 冲突，但与该角色当前的合法主观信念一致（真诚误信）。",
                    assertion_id=assertion["assertion_id"],
                    speaker_id=speaker,
                    props=props,
                )
            )

        issues.extend(_c1f_issues(vault, assertion, chapter_no, props))

    # 检查器三态
    if not assertions:
        status = "not_applicable" if extraction_complete else "insufficient"
    elif props_unattributed > 0 or not extraction_complete:
        status = "insufficient"
    elif attributed == 0:
        status = "not_applicable"  # 只有全知叙述且抽取完整：已确认不存在可归因语句
    else:
        status = "evaluated"

    return {
        "issues": issues,
        "props_evaluated": props_evaluated,
        "props_unattributed": props_unattributed,
        "status": status,
        "attributed": attributed,
        "narration": narration,
    }
