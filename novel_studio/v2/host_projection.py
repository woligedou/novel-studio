"""新剧情流程的宿主授权投影原型。

本模块只接收由宿主解析出的授权事实，不读取项目自由文本、不接受模型给出的
权限参数，也不改变旧六阶提示词入口。缺少字段、版本或授权时一律不投影。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from typing import Iterable


POLICY_VERSION = "plot-host-projection-v1"


class ProjectionDenied(ValueError):
    """宿主授权缺失、不完整或与请求范围不匹配。"""


@dataclass(frozen=True)
class Scope:
    project_id: str
    source_revision: str
    interval_id: str
    route_id: str
    candidate_id: str
    chapter_id: str
    scene_id: str
    audience: str
    story_time: int
    presentation_order: int


@dataclass(frozen=True)
class HostGrant:
    """由宿主从作者批准的许可解析而来；不得由 API 请求或模型构造。"""

    grant_id: str
    authorization_id: str
    role: str
    scope: Scope
    allowed_fact_ids: frozenset[str]
    approved: bool


@dataclass(frozen=True)
class Fact:
    """有来源和范围的单条事实；自由文本整体不属于可投影事实。"""

    fact_id: str
    field: str
    text: str
    classification: str
    source_revision: str
    scope: Scope
    roles: frozenset[str]
    audiences: frozenset[str]
    status: str


@dataclass(frozen=True)
class ProjectedFact:
    fact_id: str
    field: str
    text: str


@dataclass(frozen=True)
class Projection:
    policy_version: str
    grant_id: str
    authorization_id: str
    role: str
    scope: Scope
    facts: tuple[ProjectedFact, ...]
    receipt: str


# 角色允许的语义字段与分类双重白名单。新字段必须经审查后显式加入。
ROLE_ALLOWLIST = {
    "planner": {
        "fields": frozenset({
            "goal", "hard_constraint", "established_state", "author_truth",
            "disclosure_schedule", "known_unknown", "route_requirement",
        }),
        "classifications": frozenset({"approved_planning", "author_permit"}),
        "statuses": frozenset({"approved"}),
    },
    "writer": {
        "fields": frozenset({
            "chapter_goal", "scene_context", "allowed_disclosure",
            "blocked_disclosure", "character_knowledge", "evidence_constraint",
            "same_candidate_prior_prose",
        }),
        "classifications": frozenset({"approved_task", "approved_disclosure", "verified_knowledge"}),
        "statuses": frozenset({"approved", "candidate"}),
    },
    "checker": {
        "fields": frozenset({
            "review_task", "review_criteria", "candidate_prose",
            "evidence_constraint", "authorized_reference",
        }),
        "classifications": frozenset({"approved_review", "candidate_output", "approved_disclosure"}),
        "statuses": frozenset({"approved", "candidate"}),
    },
    "candidate_reader": {
        "fields": frozenset({"candidate_prose", "public_prose"}),
        "classifications": frozenset({"candidate_output", "signed_public"}),
        "statuses": frozenset({"candidate", "signed_public"}),
    },
    "public_reader": {
        "fields": frozenset({"public_prose"}),
        "classifications": frozenset({"signed_public"}),
        "statuses": frozenset({"signed_public"}),
    },
    "bot_summary": {
        "fields": frozenset({"current_goal", "author_decision", "approved_status", "action_needed"}),
        "classifications": frozenset({"approved_task", "author_decision", "approved_status"}),
        "statuses": frozenset({"approved"}),
    },
}


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def project_facts(
    facts: Iterable[Fact],
    grant: HostGrant | None,
    *,
    role: str,
    scope: Scope,
) -> Projection:
    """按宿主授权产生一个最小投影；不合格事实默认丢弃，错误授权直接拒绝。"""
    if role not in ROLE_ALLOWLIST:
        raise ProjectionDenied("unknown role")
    if grant is None or not grant.approved or not grant.grant_id or not grant.authorization_id:
        raise ProjectionDenied("missing approved host grant")
    if grant.role != role or grant.scope != scope:
        raise ProjectionDenied("grant scope mismatch")
    if not grant.allowed_fact_ids:
        raise ProjectionDenied("grant contains no authorized facts")

    allowed = ROLE_ALLOWLIST[role]
    projected: list[ProjectedFact] = []
    seen: set[str] = set()
    for fact in facts:
        if fact.fact_id in seen or fact.fact_id not in grant.allowed_fact_ids:
            continue
        if not all((
            bool(fact.fact_id),
            bool(fact.source_revision),
            fact.source_revision == scope.source_revision,
            fact.scope == scope,
            role in fact.roles,
            scope.audience in fact.audiences,
            fact.field in allowed["fields"],
            fact.classification in allowed["classifications"],
            fact.status in allowed["statuses"],
            bool(fact.text.strip()),
        )):
            continue
        seen.add(fact.fact_id)
        projected.append(ProjectedFact(fact.fact_id, fact.field, fact.text))

    if not projected:
        raise ProjectionDenied("no facts satisfy the approved projection")

    payload = {
        "policy_version": POLICY_VERSION,
        "grant_id": grant.grant_id,
        "authorization_id": grant.authorization_id,
        "role": role,
        "scope": asdict(scope),
        "facts": [asdict(item) for item in projected],
    }
    receipt = sha256(_canonical(payload).encode("utf-8")).hexdigest()
    return Projection(
        policy_version=POLICY_VERSION,
        grant_id=grant.grant_id,
        authorization_id=grant.authorization_id,
        role=role,
        scope=scope,
        facts=tuple(projected),
        receipt=receipt,
    )


def _verify_projection(projection: Projection) -> None:
    """拒绝缺少本模块回执或创建后被改写的投影对象。

    回执用于发现不经授权投影函数生成的普通对象和意外改写；它不是
    跨进程签名。运行时仍必须保证只有可信宿主能创建 HostGrant。
    """
    if not isinstance(projection, Projection) or projection.policy_version != POLICY_VERSION:
        raise ProjectionDenied("invalid projection")
    payload = {
        "policy_version": projection.policy_version,
        "grant_id": projection.grant_id,
        "authorization_id": projection.authorization_id,
        "role": projection.role,
        "scope": asdict(projection.scope),
        "facts": [asdict(item) for item in projection.facts],
    }
    expected = sha256(_canonical(payload).encode("utf-8")).hexdigest()
    if not projection.grant_id or not projection.authorization_id or projection.receipt != expected:
        raise ProjectionDenied("invalid projection receipt")


def prompt_from_projection(projection: Projection) -> tuple[str, str]:
    """新流程专用提示词入口；不接受 project、outline、history 或自由文本参数。"""
    _verify_projection(projection)
    body = {
        "role": projection.role,
        "scope": asdict(projection.scope),
        "facts": [asdict(item) for item in projection.facts],
        "receipt": projection.receipt,
    }
    system = (
        "只依据下列宿主授权材料完成当前任务。材料没有说明的内容保持未知；"
        "不得从记忆、历史、其他候选或常识补出作者未授权的剧情事实。"
    )
    return system, "【本次宿主授权投影】\n" + _canonical(body)


def tool_read(projection: Projection, fact_id: str) -> str:
    """工具按 ID 读取仅限本次已投影事实，不回查原始资料。"""
    _verify_projection(projection)
    for fact in projection.facts:
        if fact.fact_id == fact_id:
            return fact.text
    raise ProjectionDenied("fact is outside this projection")


def history_references(projection: Projection, entries: Iterable[dict]) -> list[dict]:
    """历史和工作笔记只保留投影内的引用，不把原始消息或笔记正文带入下游。"""
    _verify_projection(projection)
    allowed = {fact.fact_id for fact in projection.facts}
    safe = []
    for item in entries:
        fact_id = item.get("fact_id")
        if fact_id in allowed and item.get("scope") == asdict(projection.scope):
            safe.append({"entry_id": item.get("entry_id"), "fact_id": fact_id})
    return safe


def bot_summary_context(projection: Projection) -> dict:
    """Bot 下游只拿当前投影回执和事实引用，不沿用自由对话摘要。"""
    _verify_projection(projection)
    return {
        "projection_receipt": projection.receipt,
        "authorization_id": projection.authorization_id,
        "fact_ids": [fact.fact_id for fact in projection.facts],
        "scope": asdict(projection.scope),
    }
