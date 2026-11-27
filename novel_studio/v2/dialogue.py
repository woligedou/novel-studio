"""对白批注独立于正文保存；原句定位只作证据，不把旧句恢复到新底稿。"""

from __future__ import annotations

from copy import deepcopy
import json
import re


NOTE_FIELDS = ("id", "anchor", "speaker", "addressee", "intent", "subtext", "knowledge_boundary")


def require_clean_prose(content: str) -> None:
    # 只拦截本协议的工作标记，不猜测普通中文是否像批注，更不自动删改文学正文。
    if re.search(r'"dialogue_notes"\s*:|【对白批注(?:】|[：:])', content):
        raise ValueError("正文夹带对白批注工作标记；批注必须放在独立元数据中")


def anchor_status(content: str, anchor: str) -> str:
    start = content.find(anchor) if anchor else -1
    return "exact" if start >= 0 and content.find(anchor, start + 1) < 0 else "context_required"


def knowledge_changes(changes, content, *, profiles=None):
    if not isinstance(changes,list) or len(changes)>100:
        raise ValueError("知情变化须为不超过100项的数组")
    result=[]
    for change in changes:
        fields=("holder","channel","attitude","proposition","acquisition","dependent_action")
        if not isinstance(change,dict) or any(not isinstance(change.get(k),str) or not change[k].strip() for k in fields):
            raise ValueError("知情变化缺少人物、渠道、态度、命题、获取或依赖行为引文")
        if profiles is not None and change["holder"] not in profiles:
            raise ValueError("知情者不属于本作品")
        if change['attitude'] not in {'heard','belief','suspect','known','disbelief','forgot'}:
            raise ValueError("知情变化态度无效")
        acquisition, action = change['acquisition'], change['dependent_action']
        if any(anchor_status(content,text)!='exact' for text in (acquisition,action)):
            raise ValueError("获取信息或依赖行为的引文已变化，需复核")
        basis = change.get('story_order_basis','')
        if not isinstance(basis,str) or (basis and anchor_status(content,basis)!='exact'):
            raise ValueError("故事先后依据须在本稿唯一逐字定位")
        if content.index(acquisition)>content.index(action) and not basis:
            raise ValueError("依赖行为先于获取信息，插叙需提供故事先后依据")
        result.append({k:change[k] for k in fields} | {'story_order_basis':change.get('story_order_basis','')})
    return result


def action_knowledge(raw, profiles):
    """新格式携带可逐项交接的知情安排，旧文本稿仍按原合同使用。"""
    if not raw.lstrip().startswith('{'):
        return raw, None
    payload = json.loads(raw)
    plan = payload.get('knowledge_plan')
    if not isinstance(plan,list) or len(plan)>100 or not isinstance(payload.get('content'),str) or not payload['content'].strip():
        raise ValueError("演进结构稿须含动作链正文和知情安排数组")
    clean=[]
    for row in plan:
        if not isinstance(row,dict) or row.get('holder') not in profiles or any(
                not isinstance(row.get(field),str) or not row[field].strip() for field in ('channel','attitude','proposition')):
            raise ValueError("演进知情安排缺少本书人物、渠道、态度或命题")
        if row['attitude'] not in {'heard','belief','suspect','known','disbelief','forgot'}:
            raise ValueError("演进知情态度无效")
        clean.append({key:row[key] for key in ('holder','channel','attitude','proposition')})
    return payload['content'],{'kind':'collaboration','valid':True,'knowledge_plan':clean}


def require_planned_changes(plan, changes):
    for item in plan:
        if not any(all(change.get(k)==v for k,v in item.items()) for change in changes):
            raise ValueError("场景遗漏演进已登记的知情变化或更改了归属、态度、命题或渠道")


def parse_scene(raw: str, prompt_version: str) -> tuple[str, dict]:
    text = raw.strip()
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)[:-3].strip()
    try:
        payload = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise ValueError("场景稿需交付 content 正文与 dialogue_notes 批注数组") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("content"), str) or not payload["content"].strip():
        raise ValueError("场景稿 content 必须为非空完整正文")
    content = payload["content"]
    require_clean_prose(content)
    notes = payload.get("dialogue_notes")
    if not isinstance(notes, list) or len(notes) > 200:
        raise ValueError("dialogue_notes 必须为数组，最多 200 项；无必要对白时为空数组")
    normalized, ids = [], set()
    for note in notes:
        if not isinstance(note, dict):
            raise ValueError("每条对白批注必须为对象")
        for field in NOTE_FIELDS:
            if not isinstance(note.get(field), str) or not note[field].strip():
                raise ValueError(f"对白批注缺少非空 {field}")
        if note["id"] in ids:
            raise ValueError("对白批注 id 不得重复")
        ids.add(note["id"])
        if anchor_status(content, note["anchor"]) != "exact":
            raise ValueError(f"对白批注 {note['id']} 的 anchor 必须在本次正文中唯一逐字定位；重复对白须带相邻上下文")
        clean = {field: note[field] for field in NOTE_FIELDS}
        for field in ("delivery", "source"):
            if field in note:
                if not isinstance(note[field], str):
                    raise ValueError(f"对白批注 {field} 必须为字符串")
                clean[field] = note[field]
        # 不接受模型自行填的 valid/定位状态/来源版本，避免伪造已核对结果。
        normalized.append({**clean, "anchor_status": "exact"})
    return content, {"kind": "dialogue", "valid": True, "prompt_version": prompt_version,
                     "knowledge_changes":knowledge_changes(payload.get("knowledge_changes",[]),content),
                     "dialogue_status": "annotated", "dialogue_notes": normalized}


def handoff(scene: dict | None, content: str) -> dict | None:
    if not scene or scene.get("stale"):
        return None
    review = scene.get("review") or {}
    if review.get("kind") != "dialogue":
        return None
    # 祖先场景稿始终可用；修辞改写无需模型复制批注，也不会把失配原句谎称为当前定位。
    result = {"kind": "dialogue", "valid": True,
              "dialogue_source": {"artifact_id": scene["id"], "revision": scene["revision"]},
              "dialogue_status": review.get("dialogue_status", "annotated"),
              "dialogue_notes": deepcopy(review.get("dialogue_notes", []))}
    for key in ("dialogue_origin", "prompt_version", "knowledge_changes"):
        if key in review:
            result[key] = deepcopy(review[key])
    for note in result["dialogue_notes"]:
        note["anchor_status"] = anchor_status(content, note["anchor"])
    return result


def manual_review(source: dict | None, content: str) -> dict | None:
    if not source or source.get("stale") or (source.get("review") or {}).get("kind") != "dialogue":
        return None
    old = source["review"]
    review = {key: deepcopy(value) for key, value in old.items()
              if key in {"kind", "valid", "dialogue_notes", "dialogue_source", "dialogue_origin", "dialogue_status","knowledge_changes"}}
    review.setdefault("dialogue_origin", old.get("dialogue_source") or
                      {"artifact_id": source["id"], "revision": source["revision"]})
    if content != source["content"]:
        # 即使引文未变，改稿也可能改变动机/说话对象；保留作参考，但不冒称语义仍有效。
        review["dialogue_status"] = "needs_review"
    for note in review.get("dialogue_notes", []):
        note["anchor_status"] = anchor_status(content, note["anchor"])
    return review
