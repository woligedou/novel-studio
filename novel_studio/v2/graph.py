"""六阶画布：默认图、连线规则与设置校验。

合同规定的 8 个节点和两种 handle：

* 六稿节点输出 ``draft``，actor/judge 输出 ``report``；
* 非骨架六稿输入 ``draft``，actor 输入 ``draft``，judge 输入 ``report``，
  final 额外输入 ``report``（来自 judge）。
* 六稿正文路径必须按 skeleton→action→scene→rhetoric→voice 依次保留；
  actor/judge 是可选辅助节点，但删掉 actor 就不能保留 judge→final。
"""

from __future__ import annotations

import math
from typing import Any

from ..errors import validation
from ..util import MAX_INSTRUCTION, require_bool, require_int, require_text

NODE_IDS = [
    "skeleton",
    "action",
    "scene",
    "rhetoric",
    "voice",
    "actor",
    "judge",
    "final",
]
WRITING_NODES = ["skeleton", "action", "scene", "rhetoric", "voice"]
AUTHORITY_NODES = [*WRITING_NODES, "final"]
# 岗位路由独立于六阶图，不增加正文稿位或改变画布拓扑。
from .creation_contract import ROLES as CREATION_ROLES
ROLE_IDS = [*NODE_IDS, "steward", *CREATION_ROLES]
NODE_SET = set(NODE_IDS)
HANDLES = {"draft", "report"}

# (source, target) -> (sourceHandle, targetHandle)
ALLOWED_PAIRS: dict[tuple[str, str], tuple[str, str]] = {
    ("skeleton", "action"): ("draft", "draft"),
    ("action", "scene"): ("draft", "draft"),
    ("scene", "rhetoric"): ("draft", "draft"),
    ("rhetoric", "voice"): ("draft", "draft"),
    ("voice", "final"): ("draft", "draft"),
    ("voice", "actor"): ("draft", "draft"),
    ("actor", "judge"): ("report", "report"),
    ("judge", "final"): ("report", "report"),
}
REQUIRED_PAIRS = {
    ("skeleton", "action"),
    ("action", "scene"),
    ("scene", "rhetoric"),
    ("rhetoric", "voice"),
    ("voice", "final"),
}
OPTIONAL_PAIRS = {("voice", "actor"), ("actor", "judge"), ("judge", "final")}

# voice_samples / locked_facts 按合同是作者输入的“文本”，前端用 textarea 编辑；
# 为兼容早期数组形状，normalize_settings 也接受数组并归一成文本。
DEFAULT_SETTINGS = {
    "instruction": "",
    "style_sample": "",
    "voice_samples": "",
    "locked_facts": "",
    "pause_after_skeleton": True,
    "max_calls": 8,
    "context_window_tokens": 0,
    "max_output_tokens": 0,
}
SETTINGS_KEYS = set(DEFAULT_SETTINGS)

_POSITIONS = {
    # 三列布局：首行骨架/动作/场景，第二行修辞/声线/终稿，第三行演员/裁判。
    "skeleton": (40, 40),
    "action": (340, 40),
    "scene": (640, 40),
    "rhetoric": (40, 340),
    "voice": (340, 340),
    "final": (640, 340),
    "actor": (340, 640),
    "judge": (640, 640),
}


def default_graph() -> dict:
    nodes = [
        {"id": node_id, "position": {"x": float(x), "y": float(y)}}
        for node_id, (x, y) in ((n, _POSITIONS[n]) for n in NODE_IDS)
    ]
    edges = [
        {
            "id": f"edge-{source}-{target}",
            "source": source,
            "target": target,
            "sourceHandle": source_handle,
            "targetHandle": target_handle,
        }
        for (source, target), (source_handle, target_handle) in ALLOWED_PAIRS.items()
    ]
    # 三列布局默认视图；前端新画布仍会 fitView 兜底。
    return {"nodes": nodes, "edges": edges, "viewport": {"x": 0.0, "y": 0.0, "zoom": 0.65}}


def default_settings() -> dict:
    import copy

    return copy.deepcopy(DEFAULT_SETTINGS)


def _number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise validation(f"{field} 必须是数字。", details={"field": field})
    number = float(value)
    if not math.isfinite(number):
        raise validation(f"{field} 必须是有限数字。", details={"field": field})
    return number


def _text_setting(value: Any, field: str, *, max_length: int) -> str:
    """合同里这类样本/锁定项是字符串；兼容旧数组输入并归一成文本。"""

    if value is None:
        return ""
    if isinstance(value, str):
        if len(value) > max_length:
            raise validation(
                f"{field} 超过长度上限 {max_length}。",
                details={"field": field, "max_length": max_length},
            )
        return value
    if isinstance(value, list):
        if len(value) > 100:
            raise validation(f"{field} 最多 100 项。", details={"field": field})
        lines: list[str] = []
        for index, item in enumerate(value):
            if isinstance(item, str):
                lines.append(item)
                continue
            if isinstance(item, dict):
                character = item.get("character")
                sample = item.get("sample")
                if isinstance(character, str) and isinstance(sample, str):
                    lines.append(f"{character.strip()}：{sample}")
                    continue
            raise validation(
                f"{field}[{index}] 必须是字符串或 {{character, sample}}。",
                details={"field": field},
            )
        text = "\n".join(lines)
        if len(text) > max_length:
            raise validation(
                f"{field} 超过长度上限 {max_length}。",
                details={"field": field, "max_length": max_length},
            )
        return text
    raise validation(f"{field} 必须是文本字符串。", details={"field": field})


def normalize_settings(value: Any, base: dict | None = None) -> dict:
    """合并并校验 settings；未知键拒绝而不是静默接受。"""

    current = default_settings()
    if base:
        for key in SETTINGS_KEYS:
            if key in base:
                current[key] = base[key]
    if value is None:
        return current
    if not isinstance(value, dict):
        raise validation("settings 必须是对象。", details={"field": "settings"})
    unknown = sorted(set(value) - SETTINGS_KEYS)
    if unknown:
        raise validation(
            "settings 含未知字段。", details={"field": "settings", "unknown": unknown}
        )
    merged = dict(current)
    merged.update(value)
    instruction = require_text(
        merged.get("instruction"), "settings.instruction", max_length=MAX_INSTRUCTION
    )
    style_sample = require_text(
        merged.get("style_sample"), "settings.style_sample", max_length=20000
    )
    voice_samples = _text_setting(
        merged.get("voice_samples"), "settings.voice_samples", max_length=20000
    )
    locked_facts = _text_setting(
        merged.get("locked_facts"), "settings.locked_facts", max_length=10000
    )
    pause = require_bool(
        merged.get("pause_after_skeleton"),
        "settings.pause_after_skeleton",
        default=True,
    )
    max_calls = require_int(merged.get("max_calls"), "settings.max_calls", minimum=1, maximum=32)
    return {
        "instruction": instruction,
        "style_sample": style_sample,
        "voice_samples": voice_samples,
        "locked_facts": locked_facts,
        "pause_after_skeleton": pause,
        "max_calls": max_calls,
        "context_window_tokens": require_int(merged.get("context_window_tokens"), "settings.context_window_tokens", minimum=0, maximum=2000000),
        "max_output_tokens": require_int(merged.get("max_output_tokens"), "settings.max_output_tokens", minimum=0, maximum=128000),
    }


def _incoming_pairs(graph: dict) -> set[tuple[str, str]]:
    return {(edge["source"], edge["target"]) for edge in graph["edges"]}


def validate_graph(value: Any) -> dict:
    """严格校验图并返回归一化副本。非法图直接 422，不静默修正。"""

    if not isinstance(value, dict):
        raise validation("graph 必须是对象。", details={"field": "graph"})
    nodes_value = value.get("nodes")
    edges_value = value.get("edges")
    if not isinstance(nodes_value, list):
        raise validation("graph.nodes 必须是数组。", details={"field": "graph.nodes"})
    if not isinstance(edges_value, list):
        raise validation("graph.edges 必须是数组。", details={"field": "graph.edges"})

    seen_nodes: set[str] = set()
    nodes: list[dict] = []
    for index, item in enumerate(nodes_value):
        if not isinstance(item, dict):
            raise validation(
                f"graph.nodes[{index}] 必须是对象。", details={"field": "graph.nodes"}
            )
        node_id = item.get("id")
        if not isinstance(node_id, str) or not node_id:
            raise validation(
                f"graph.nodes[{index}].id 必须是非空字符串。",
                details={"field": "graph.nodes"},
            )
        if node_id not in NODE_SET:
            raise validation(
                f"未知节点：{node_id}", details={"field": "graph.nodes", "node_id": node_id}
            )
        if node_id in seen_nodes:
            raise validation(
                f"节点重复：{node_id}", details={"field": "graph.nodes", "node_id": node_id}
            )
        seen_nodes.add(node_id)
        position = item.get("position")
        if not isinstance(position, dict):
            raise validation(
                f"节点 {node_id} 缺少 position。", details={"field": "graph.nodes"}
            )
        nodes.append(
            {
                "id": node_id,
                "position": {
                    "x": _number(position.get("x"), f"graph.nodes[{index}].position.x"),
                    "y": _number(position.get("y"), f"graph.nodes[{index}].position.y"),
                },
            }
        )
    missing = sorted(NODE_SET - seen_nodes)
    if missing:
        raise validation(
            "画布缺少节点。", details={"field": "graph.nodes", "missing": missing}
        )
    nodes.sort(key=lambda item: NODE_IDS.index(item["id"]))

    seen_ids: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    edges: list[dict] = []
    for index, item in enumerate(edges_value):
        if not isinstance(item, dict):
            raise validation(
                f"graph.edges[{index}] 必须是对象。", details={"field": "graph.edges"}
            )
        edge_id = item.get("id")
        if not isinstance(edge_id, str) or not edge_id.strip():
            raise validation(
                f"graph.edges[{index}].id 必须是非空字符串。",
                details={"field": "graph.edges"},
            )
        edge_id = edge_id.strip()
        if edge_id in seen_ids:
            raise validation(
                f"连线 id 重复：{edge_id}", details={"field": "graph.edges", "edge_id": edge_id}
            )
        seen_ids.add(edge_id)
        source = item.get("source")
        target = item.get("target")
        if source not in NODE_SET or target not in NODE_SET:
            raise validation(
                "连线端点必须是画布节点。",
                details={"field": "graph.edges", "edge_id": edge_id},
            )
        if source == target:
            raise validation(
                f"不允许自环：{source}", details={"field": "graph.edges", "edge_id": edge_id}
            )
        pair = (source, target)
        if pair not in ALLOWED_PAIRS:
            raise validation(
                f"不允许的连接：{source} → {target}",
                details={"field": "graph.edges", "edge_id": edge_id},
            )
        if pair in seen_pairs:
            raise validation(
                f"连线重复：{source} → {target}",
                details={"field": "graph.edges", "edge_id": edge_id},
            )
        seen_pairs.add(pair)
        expected_source_handle, expected_target_handle = ALLOWED_PAIRS[pair]
        source_handle = item.get("sourceHandle")
        target_handle = item.get("targetHandle")
        if source_handle is None:
            source_handle = expected_source_handle
        if target_handle is None:
            target_handle = expected_target_handle
        if source_handle not in HANDLES or target_handle not in HANDLES:
            raise validation(
                "连线 handle 必须是 draft 或 report。",
                details={"field": "graph.edges", "edge_id": edge_id},
            )
        if (
            source_handle != expected_source_handle
            or target_handle != expected_target_handle
        ):
            raise validation(
                f"连线 {source} → {target} 的端口类型不匹配。",
                details={
                    "field": "graph.edges",
                    "edge_id": edge_id,
                    "expected": {
                        "sourceHandle": expected_source_handle,
                        "targetHandle": expected_target_handle,
                    },
                },
            )
        edges.append(
            {
                "id": edge_id,
                "source": source,
                "target": target,
                "sourceHandle": source_handle,
                "targetHandle": target_handle,
            }
        )

    missing_edges = sorted(REQUIRED_PAIRS - seen_pairs)
    if missing_edges:
        raise validation(
            "六稿正文路径不能断开。",
            details={
                "field": "graph.edges",
                "missing_edges": [f"{a}->{b}" for a, b in missing_edges],
            },
        )
    if ("judge", "final") in seen_pairs and ("actor", "judge") not in seen_pairs:
        raise validation(
            "judge → final 需要同时保留 actor → judge。",
            details={"field": "graph.edges"},
        )
    if ("actor", "judge") in seen_pairs and ("voice", "actor") not in seen_pairs:
        raise validation(
            "actor → judge 需要同时保留 voice → actor。",
            details={"field": "graph.edges"},
        )

    # 允许的连接表本身是 DAG；仍显式检测环，避免未来放宽时静默接受。
    adjacency: dict[str, list[str]] = {node: [] for node in NODE_IDS}
    for source, target in seen_pairs:
        adjacency[source].append(target)
    state: dict[str, int] = {node: 0 for node in NODE_IDS}

    def visit(node: str) -> None:
        state[node] = 1
        for nxt in adjacency[node]:
            if state[nxt] == 1:
                raise validation(
                    "画布存在环。", details={"field": "graph.edges", "node_id": nxt}
                )
            if state[nxt] == 0:
                visit(nxt)
        state[node] = 2

    for node in NODE_IDS:
        if state[node] == 0:
            visit(node)

    viewport_value = value.get("viewport")
    if viewport_value is None:
        viewport = {"x": 0.0, "y": 0.0, "zoom": 1.0}
    elif not isinstance(viewport_value, dict):
        raise validation("graph.viewport 必须是对象。", details={"field": "graph.viewport"})
    else:
        zoom = _number(viewport_value.get("zoom", 1), "graph.viewport.zoom")
        if zoom <= 0.05 or zoom > 4:
            raise validation(
                "graph.viewport.zoom 超出范围。",
                details={"field": "graph.viewport.zoom", "minimum": 0.05, "maximum": 4},
            )
        viewport = {
            "x": _number(viewport_value.get("x", 0), "graph.viewport.x"),
            "y": _number(viewport_value.get("y", 0), "graph.viewport.y"),
            "zoom": zoom,
        }

    return {"nodes": nodes, "edges": edges, "viewport": viewport}


def topology_signature(graph: dict) -> frozenset:
    return frozenset(
        (edge["source"], edge["target"], edge["sourceHandle"], edge["targetHandle"])
        for edge in graph["edges"]
    )


def incoming_sources(graph: dict, node_id: str) -> list[str]:
    return [edge["source"] for edge in graph["edges"] if edge["target"] == node_id]


def ancestor_nodes(graph: dict, node_id: str) -> list[str]:
    """返回 node 的全部前序节点（按依赖深度稳定排序）。

    引擎按整条 ancestor 链提供实际上游稿件：裁判能看到被审的声线原文，
    终稿能看到六稿、演员与裁判，而不是只看到直接入边。
    """

    predecessors: dict[str, list[str]] = {node: [] for node in NODE_IDS}
    for edge in graph["edges"]:
        predecessors.setdefault(edge["target"], []).append(edge["source"])
    ordered: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visited or node in visiting:
            return
        visiting.add(node)
        for source in predecessors.get(node, []):
            visit(source)
        visiting.discard(node)
        visited.add(node)
        if node != node_id:
            ordered.append(node)

    visit(node_id)
    return ordered


def downstream_nodes(graph: dict, node_id: str) -> list[str]:
    adjacency: dict[str, list[str]] = {node: [] for node in NODE_IDS}
    for edge in graph["edges"]:
        adjacency[edge["source"]].append(edge["target"])
    result: list[str] = []
    stack = list(adjacency.get(node_id, []))
    seen: set[str] = set()
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        result.append(node)
        stack.extend(adjacency.get(node, []))
    return result


def plan_nodes(graph: dict, requested: str, sequence: bool) -> list[str]:
    """一次运行实际会执行的节点顺序。"""

    if not sequence:
        return [requested]
    pairs = _incoming_pairs(graph)
    assistants: list[str] = []
    if ("voice", "actor") in pairs:
        assistants.append("actor")
    if ("actor", "judge") in pairs:
        assistants.append("judge")
    tail = assistants + ["final"]
    if requested in WRITING_NODES:
        return WRITING_NODES[WRITING_NODES.index(requested) :] + tail
    if requested == "actor":
        return ["actor"] + (["judge"] if ("actor", "judge") in pairs else []) + ["final"]
    if requested == "judge":
        return ["judge", "final"]
    return ["final"]
