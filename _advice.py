"""军师建议：把读到的对局状态翻译成 1-3 句中文建议（纯规则，不操作键鼠）。

第一版规则偏保守，等真机标定后可以继续调。所有函数都是纯函数，可单测。
"""

from __future__ import annotations

from typing import Any, List, Mapping, Optional

#: 最多给几条建议（任务要求）
MAX_ADVICE = 3

#: 醉意占上限达到这个比例就算「危险」
DRUNK_DANGER_RATIO = 0.75

#: 醉意低于这个比例算「还低」，可以考虑赌酒诡
DRUNK_LOW_RATIO = 0.4

#: 硬币达到这个数就提醒去买牌/升级
COIN_SPEND_THRESHOLD = 600

#: 轮次到了这个数算后期
LATE_ROUND = 5


def _as_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def make_advice(state: Optional[Mapping[str, Any]]) -> List[str]:
    """根据状态给出中文建议列表，最多 ``MAX_ADVICE`` 条、每条一句话。"""
    state = state or {}
    coin = _as_int(state.get("coin"))
    drunk = _as_int(state.get("drunk"))
    drunk_max = _as_int(state.get("drunk_max"))
    candles = _as_int(state.get("candles"))
    hand = _as_int(state.get("hand"))
    hand_max = _as_int(state.get("hand_max"))
    round_no = _as_int(state.get("round"))

    ratio: Optional[float] = None
    if drunk is not None and drunk_max and drunk_max > 0:
        ratio = drunk / float(drunk_max)

    advice: List[str] = []

    # ① 保命：醉意快满 + 只剩最后蜡烛
    if candles is not None and candles <= 1 and ratio is not None and ratio >= DRUNK_DANGER_RATIO:
        advice.append("先保命：这轮少喝，保住最后蜡烛。")
    elif candles is not None and candles <= 1:
        advice.append("只剩最后蜡烛了，这轮优先保守出牌，别赌。")
    elif ratio is not None and ratio >= DRUNK_DANGER_RATIO:
        advice.append("醉意快到上限了，本轮少喝点，先看看对手的牌面。")

    # ② 醉意还低、蜡烛也够 → 可以赌酒诡
    if (
        ratio is not None
        and ratio < DRUNK_LOW_RATIO
        and (candles is None or candles >= 2)
    ):
        advice.append("醉意还低、蜡烛也够，可以赌一轮酒诡（红按钮）试探。")

    # ③ 硬币多了别只攒着
    if coin is not None and coin >= COIN_SPEND_THRESHOLD:
        advice.append("硬币多了，考虑买牌/升级，别只攒着。")

    # ④ 手牌接近上限
    if hand is not None and hand_max is not None and hand_max > 0:
        if hand >= hand_max - 1:
            advice.append("手牌快满了，先出牌腾位置，别浪费抽牌。")
        elif hand >= max(hand_max - 2, 1):
            advice.append("手牌有点多，能出就先出，别卡住手牌上限。")

    # ⑤ 轮次靠后
    if round_no is not None and round_no >= LATE_ROUND:
        advice.append("轮次靠后了，稳一点：能削对手生命就别犹豫。")

    if not advice:
        advice.append("局面平稳，先观察对手再决定这轮喝多少。")

    return advice[:MAX_ADVICE]
