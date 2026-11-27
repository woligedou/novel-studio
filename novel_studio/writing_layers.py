"""Manual, inspectable writing passes; not the full automatic review pipeline."""
from __future__ import annotations

from . import ai
from .errors import validation

TASKS = {
    "draft": ("G1 初稿", "依据章计划一次写出完整章节。初稿本身应有基本人物动机、情绪、对白和叙述风格。"),
    "revise": ("人工指令修订", "依据作者明确要求修订当前稿，保留有效段落。没有提供检查报告时不得声称已按报告修正。"),
    "expand": ("G2 扩写", "只在确有必要处补充动作、场景与感官细节。不要改变事件顺序、人物关系、结局或硬设定；不要为增加字数而灌水。"),
    "deepen": ("G3 情绪与潜台词", "只在确有必要处增强人物动机、情绪递进、对白声线和潜台词。不要新增既成事实、改动事件顺序或人物关系，不要把潜台词直接解释出来。"),
    "polish": ("G4 精修", "只调整句子、用词、节奏、标点和段落接缝，统一声线；不改变事实、事件、人物意图和信息披露顺序。以克制修订为主。"),
}
RANK = {"draft": 1, "revise": 1, "expand": 2, "deepen": 3, "polish": 4}
LAYER_TASKS = {"expand", "deepen", "polish"}


def check_parent(task: str, parent_task: str) -> None:
    if RANK.get(parent_task, 99) >= RANK[task]:
        raise validation("请选择本层之前的稿件作为输入；重跑某层时请选择它的上一层。")


def prompt_for(task: str, instruction: str, context: str, current: str, original: str) -> str:
    label, purpose = TASKS[task]
    parts = [f"任务：{label}。{purpose}", f"作者补充要求：{instruction or '按章计划和本层职责执行。'}", context]
    if task != "draft":
        parts.extend([
            "【G1 原始稿／修订基准】\n" + (original or "（无）"),
            "【本次待修订的完整稿】\n" + (current or "（无）"),
            "保留未修改的内容，只做本层需要的局部修订。允许不修改；若无需改动，原样返回当前稿。不要另起一章或整章另写。",
        ])
    parts.append("仅返回本层处理后的完整章节正文，不要附带过程解释、评分、标题标签或审核通过声明。")
    return "\n\n".join(parts)


def demo_layer(task: str, current: str) -> str:
    additions = {
        "expand": "【G2 本地演示改动】门缝里透出一线灯光，雨水沿着伞骨滴在石阶上。",
        "deepen": "【G3 本地演示改动】他本想追问，话到嘴边却换成了一句：‘灯还亮着。’",
        "polish": "【G4 本地演示改动】雨声渐缓，屋里仍无人开口。",
    }
    return current.replace(ai.DEMO_FOOTER, "").rstrip() + "\n\n" + additions[task] + "\n\n" + ai.DEMO_FOOTER
