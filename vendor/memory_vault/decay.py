"""衰减公式（规格 v2.0 §5 的逐项复刻，未认证与官方实现的一致性）。

约定
----
* ``story_time`` 单位是天，``dt`` 为两次记忆提取之间的天数。
* 公式常数与规格文本一致；不引入任何额外可调参数。
* 本模块只做纯计算，不读写数据库、不看挂钟，因此可被重放安全使用。
"""

from __future__ import annotations

import math

# 规格 §5 给定常数
F = 19.0 / 81.0
W6 = 1.4604
W7 = 0.0046
W8 = 1.54575
W9 = 0.1192
W10 = 1.01925
W15 = 0.2315
D0_EASY = 3.2245

S_MIN, S_MAX = 0.5, 3650.0
D_MIN, D_MAX = 1.0, 10.0
DEFAULT_D0 = 5.5

# 冻结阈值：exempt=0 且 R < 0.5 时自然冻结（规格 §5 末行）。
FREEZE_THRESHOLD = 0.5


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def retrievability(dt: float, stability: float) -> float:
    """R = (1 + F*dt/S) ** -0.5。dt 必须已钳到 >= 0。"""
    dt = max(0.0, float(dt))
    s = max(S_MIN, float(stability))
    return (1.0 + F * dt / s) ** -0.5


def initial_stability(ref_kind: str, source: str, *, exempt: bool = False) -> float:
    """初始 S 约定：约定/经历 14 天、事实 7 天、备注 3 天；exempt ×1.5。

    映射到现有字段（README「实现选择」有完整说明）：
    * ref_kind == "promise"（约定）或 source ∈ {lived, witnessed}（经历） → 14
    * ref_kind == "note"（备注） → 3
    * 其余（told / inferred / read 等事实型获知） → 7
    """
    if ref_kind == "promise":
        base = 14.0
    elif ref_kind == "note":
        base = 3.0
    elif source in ("lived", "witnessed"):
        base = 14.0
    else:
        base = 7.0
    if exempt:
        base *= 1.5
    return clamp(base, S_MIN, S_MAX)


def initial_difficulty(intimacy: float | None = None) -> float:
    """D0 = clamp(8 - intimacy/15, 2, 8)；没有 intimacy 数据时取 5.5。"""
    if intimacy is None:
        return DEFAULT_D0
    return clamp(8.0 - float(intimacy) / 15.0, 2.0, 8.0)


def review_stability(stability: float, difficulty: float, dt: float, *, hard: bool) -> tuple[float, float]:
    """一次成功提取后的 S'，返回 (S', R)。"""
    dt = max(0.0, float(dt))
    r = retrievability(dt, stability)
    gain = (
        math.exp(W8)
        * (11.0 - difficulty)
        * (stability ** (-W9))
        * (math.exp(W10 * (1.0 - r)) - 1.0)
        * (W15 if hard else 1.0)
    )
    return clamp(stability * (1.0 + gain), S_MIN, S_MAX), r


def review_difficulty(difficulty: float, *, hard: bool) -> float:
    """一次成功提取后的 D'。G = hard ? 2 : 3。"""
    g = 2.0 if hard else 3.0
    d1 = difficulty - W6 * (g - 3.0) * (10.0 - difficulty) / 9.0
    d2 = W7 * D0_EASY + (1.0 - W7) * d1
    return clamp(d2, D_MIN, D_MAX)


def review(stability: float, difficulty: float, dt: float, rating: str) -> tuple[float, float, float]:
    """重放 recall 事件时使用的纯函数：返回 (S', D', R)。

    不做冷却判断、不读挂钟——冷却只在写入入口判断，重放不重判。
    """
    hard = rating == "hard"
    s2, r = review_stability(stability, difficulty, dt, hard=hard)
    d2 = review_difficulty(difficulty, hard=hard)
    return s2, d2, r


def state_at(
    *,
    story_time: int | None,
    last_recall_story_time: int | None,
    stability: float,
    exempt: bool,
    suppressed: bool,
) -> dict:
    """查询时点上的记忆状态（读取时计算，不写库）。

    返回 ``R / status / dt / raw_dt / frozen / retrievable``。

    状态优先级（规格 §4）：suppressed > exempt > 自然衰减。
    * suppressed：可计算 R 作展示，但永远不可提取。
    * exempt：永不冻结。
    * 时间未知（story_time 或 last_recall 为 NULL）：R=None，status=decay_unknown，
      不冻结、不可判提取性（本实现标为可候选，但 coverage 会标 story_time_known=false）。
    * 负时间差：钳 0 后计算 R，status=decay_insufficient（不允许负指数）。
    * 否则 R<0.5 → frozen，不可提取。
    """
    r_value: float | None = None
    raw_dt: int | None = None
    dt: int | None = None

    if story_time is not None and last_recall_story_time is not None:
        raw_dt = int(story_time) - int(last_recall_story_time)
        dt = max(0, raw_dt)
        r_value = retrievability(dt, stability)

    if suppressed:
        return {
            "R": r_value,
            "status": "suppressed",
            "dt": dt,
            "raw_dt": raw_dt,
            "frozen": False,
            "retrievable": False,
        }

    if exempt:
        return {
            "R": r_value,
            "status": "exempt",
            "dt": dt,
            "raw_dt": raw_dt,
            "frozen": False,
            "retrievable": True,
        }

    if r_value is None or raw_dt is None:
        return {
            "R": None,
            "status": "decay_unknown",
            "dt": None,
            "raw_dt": None,
            "frozen": False,
            "retrievable": True,  # 时间未知不冻结（但 coverage 会标不完整）
        }

    if raw_dt < 0:
        return {
            "R": r_value,
            "status": "decay_insufficient",
            "dt": dt,
            "raw_dt": raw_dt,
            "frozen": False,
            "retrievable": True,
        }

    frozen = r_value < FREEZE_THRESHOLD
    return {
        "R": r_value,
        "status": "frozen" if frozen else "ok",
        "dt": dt,
        "raw_dt": raw_dt,
        "frozen": frozen,
        "retrievable": not frozen,
    }
