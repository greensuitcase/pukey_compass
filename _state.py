"""对局数值解析（纯函数，不依赖 OCR / 截屏 / 插件 SDK，可单测）。

输入是 OCR 出来的文本，输出固定字段：

    coin, level, level_max, drunk, drunk_max, candles, hand, hand_max, round

输入可以是：
    * dict：``{"coin": "649", "level": "等 级 12 / 20", ...}``
      （``_ocr.read_regions()`` 的返回值，每个 key 对应一块区域的文本，可含换行）
    * list / tuple / str：OCR 行文本的集合（整图 OCR 的兜底用法）

解析容忍游戏里的括号噪声与中文数字空格，例如：
    ``31 (+5)``、``7（+2）``、``6/80``、``12/20``、``等级 2 轮 4``。

读不出来的字段一律返回 ``None``，绝不猜一个瞎值。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

STATE_KEYS = (
    "coin",
    "level",
    "level_max",
    "drunk",
    "drunk_max",
    "candles",
    "hand",
    "hand_max",
    "round",
)

#: 标定区域的字段名（与 _ocr.REGION_KEYS 保持一致）
REGION_KEYS = ("coin", "level", "drunk", "candles", "hand", "round")

# 全角 -> 半角：游戏 UI 的括号经常是全角
_FULLWIDTH = str.maketrans(
    {
        "０": "0",
        "１": "1",
        "２": "2",
        "３": "3",
        "４": "4",
        "５": "5",
        "６": "6",
        "７": "7",
        "８": "8",
        "９": "9",
        "／": "/",
        "（": "(",
        "）": ")",
        "＋": "+",
        "：": ":",
        "　": " ",
    }
)

_NUMBER_RE = re.compile(r"\d{1,7}")
_SLASH_RE = re.compile(r"(\d{1,4})/(\d{1,4})")
_PLUS_RE = re.compile(r"(\d{1,3})\(\+(\d{1,3})\)")
_LEVEL_RE = re.compile(r"等级(\d{1,3})/(\d{1,3})")
_ROUND_RE = re.compile(r"轮(\d{1,3})")

# detect_phase 用的关键词表
_PHASE_EXIT = ("是否退出游戏", "当前轮进度", "无法保存")
_PHASE_MENU = ("新游戏", "继续游戏", "制作人员", "删除存档", "直播相关", "问题反馈")
_PHASE_CREDITS = ("跳过", "lyrics", "musiq", "arrangement")
#: 暂停菜单标题就是「菜单」；只认这个字样，避免把游玩界面的「酒诡」按钮误判成暂停
_PHASE_PAUSE = ("菜单",)
_PHASE_PLAYING = ("硬币", "金币", "等级", "轮", "手牌", "蜡烛", "醉意", "生命", "酒诡")


# ──────────────────────────────────────────────────────────────
# 基础工具
# ──────────────────────────────────────────────────────────────
def empty_state() -> Dict[str, Optional[int]]:
    """所有字段都为 None 的状态。"""
    return {key: None for key in STATE_KEYS}


def _compact(value: Any) -> str:
    """去掉所有空白并做全角归一化。OCR 常输出「等 级 12 / 20」。"""
    text = "" if value is None else str(value)
    text = text.translate(_FULLWIDTH)
    return re.sub(r"\s+", "", text)


def _numbers(text: Any) -> List[int]:
    return [int(match.group(0)) for match in _NUMBER_RE.finditer(_compact(text))]


def _first_number(text: Any) -> Optional[int]:
    numbers = _numbers(text)
    return numbers[0] if numbers else None


def _last_number(lines: Sequence[Any]) -> Optional[int]:
    for line in reversed(list(lines)):
        numbers = _numbers(line)
        if numbers:
            return numbers[-1]
    return None


def _as_lines(value: Any) -> List[str]:
    """把任意 OCR 结果（str / list / dict item）拍平成非空文本行。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    if isinstance(value, Mapping):
        for key in ("text", "content", "line"):
            if key in value:
                return _as_lines(value[key])
        return []
    if isinstance(value, (list, tuple, set)):
        lines: List[str] = []
        for item in value:
            lines.extend(_as_lines(item))
        return lines
    return [str(value)]


def _split_input(texts: Any) -> "tuple[Dict[str, List[str]], List[str]]":
    """拆成 (区域 dict, 全部文本行)。"""
    regions: Dict[str, List[str]] = {}
    loose: List[str] = []
    if isinstance(texts, Mapping):
        for key, value in texts.items():
            lines = _as_lines(value)
            regions[str(key).strip().lower()] = lines
            loose.extend(lines)
    else:
        loose = _as_lines(texts)
    return regions, loose


def _all_slash_pairs(lines: Sequence[Any]) -> "List[tuple[int, int]]":
    """逐行找 ``a/b``，不跨行拼接（避免 "20" + "6/80" 粘成 "206/80"）。"""
    pairs: List[tuple[int, int]] = []
    for line in lines:
        pairs.extend(
            (int(first), int(second)) for first, second in _SLASH_RE.findall(_compact(line))
        )
    return pairs


def _number_after_labels(
    lines: Sequence[Any],
    labels: Sequence[str],
    lookahead: int = 4,
) -> Optional[int]:
    """在「标签行」后面找数值（同行的尾巴或随后几行里的第一个数字）。"""
    for index, line in enumerate(lines):
        compact = _compact(line)
        for label in labels:
            position = compact.find(label)
            if position < 0:
                continue
            numbers = _numbers(compact[position + len(label):])
            if numbers:
                return numbers[0]
            for follow in lines[index + 1:index + lookahead]:
                numbers = _numbers(follow)
                if numbers:
                    return numbers[0]
    return None


# ──────────────────────────────────────────────────────────────
# 各字段解析
# ──────────────────────────────────────────────────────────────
def _parse_level(lines: Sequence[Any], allow_bare_slash: bool = True) -> "tuple[Optional[int], Optional[int]]":
    for line in lines:
        compact = _compact(line)
        if not compact:
            continue
        match = _LEVEL_RE.search(compact)
        if match is None and allow_bare_slash:
            match = _SLASH_RE.search(compact)
        if match is not None:
            return int(match.group(1)), int(match.group(2))
    return None, None


def _parse_drunk(
    lines: Sequence[Any],
    level_pair: "tuple[Optional[int], Optional[int]]" = (None, None),
) -> "tuple[Optional[int], Optional[int]]":
    joined = "".join(_compact(line) for line in lines)
    if not joined:
        return None, None
    match = _SLASH_RE.search(joined)
    if match:
        return int(match.group(1)), int(match.group(2))
    single = _first_number(joined)
    if single is not None:
        return single, None
    return None, None


def _parse_coin(lines: Sequence[Any], loose: Sequence[Any]) -> Optional[int]:
    for line in lines:
        numbers = _numbers(line)
        if numbers:
            return numbers[0]
    # 整图 OCR 兜底：硬币通常独占一行，例如 "649"
    for line in loose:
        compact = _compact(line)
        if re.fullmatch(r"\d{2,7}", compact):
            return int(compact)
    return None


def _parse_candles(lines: Sequence[Any], loose: Sequence[Any]) -> Optional[int]:
    value = _number_after_labels(lines, ("蜡烛", "剩余生命"))
    if value is not None:
        return value
    # 区域里没有标签时，取第一条带数字的行的第一个数（"31 (+5)" 取 31）
    for line in lines:
        numbers = _numbers(line)
        if numbers:
            return numbers[0]
    # 整图 OCR 兜底：只认明确的「蜡烛」标签，避免把别处的数字当蜡烛
    return _number_after_labels(loose, ("蜡烛数",))


def _parse_hand(
    lines: Sequence[Any], loose: Sequence[Any]
) -> "tuple[Optional[int], Optional[int]]":
    hand: Optional[int] = None
    hand_max: Optional[int] = None
    has_max_label = False

    numeric: List[int] = []
    for line in lines:
        compact = _compact(line)
        if not compact:
            continue
        plus = _PLUS_RE.search(compact)
        if plus:
            hand_max = int(plus.group(1))
        if "手牌上限" in compact:
            has_max_label = True
        numbers = _numbers(compact)
        if numbers:
            numeric.append(numbers[0])

    if numeric:
        if hand_max is not None:
            rest = [value for value in numeric if value != hand_max]
            if rest:
                hand = rest[0]
            elif len(numeric) >= 2:
                hand = numeric[0]
        elif len(numeric) >= 2:
            hand, hand_max = numeric[0], numeric[-1]
        elif has_max_label:
            # 只读到一个数又看到了「手牌上限」标签 → 这个数是上限
            hand_max = numeric[0]
        else:
            hand = numeric[0]

    if hand_max is None and loose:
        # 整图 OCR 兜底：取最后一个 (N+M)（页面顺序上「手牌上限」在「醉酒度上限」之后）
        for line in loose:
            plus = _PLUS_RE.search(_compact(line))
            if plus:
                hand_max = int(plus.group(1))
    return hand, hand_max


def _parse_round(lines: Sequence[Any], loose: Sequence[Any]) -> Optional[int]:
    for source in (lines, loose):
        joined = "".join(_compact(line) for line in source)
        if not joined:
            continue
        match = _ROUND_RE.search(joined)
        if match:
            return int(match.group(1))
    return None


# ──────────────────────────────────────────────────────────────
# 对外 API
# ──────────────────────────────────────────────────────────────
def parse_state(texts: Any) -> Dict[str, Optional[int]]:
    """把 OCR 文本解析成对局数值。解析不出来的字段为 None。"""
    regions, loose = _split_input(texts)
    state = empty_state()

    level, level_max = _parse_level(regions.get("level") or [])
    if level is None and loose:
        level, level_max = _parse_level(loose, allow_bare_slash=False)
    state["level"] = level
    state["level_max"] = level_max

    drunk, drunk_max = _parse_drunk(regions.get("drunk") or [])
    if drunk is None and loose:
        for first, second in reversed(_all_slash_pairs(loose)):
            if (first, second) == (level, level_max):
                continue
            # 醉意上限通常明显大于等级上限（80 对 20），用它挑出醉意那一对
            if second >= 10 and (drunk_max is None or second > drunk_max):
                drunk, drunk_max = first, second
    state["drunk"] = drunk
    state["drunk_max"] = drunk_max

    state["coin"] = _parse_coin(regions.get("coin") or [], loose)
    state["candles"] = _parse_candles(regions.get("candles") or [], loose)
    state["hand"], state["hand_max"] = _parse_hand(regions.get("hand") or [], loose)
    state["round"] = _parse_round(regions.get("round") or [], loose)

    return _sanitize(state)


def _sanitize(state: Dict[str, Optional[int]]) -> Dict[str, Optional[int]]:
    """数值合理性兜底，明显不可能是对局数值的读法直接置 None。"""
    limits = {
        "coin": 10_000_000,
        "level": 999,
        "level_max": 999,
        "drunk": 9_999,
        "drunk_max": 9_999,
        "candles": 99,
        "hand": 99,
        "hand_max": 99,
        "round": 999,
    }
    for key, limit in limits.items():
        value = state.get(key)
        if value is None:
            continue
        if not isinstance(value, int) or value < 0 or value > limit:
            state[key] = None
    return state


def detect_phase(texts: Any) -> str:
    """根据 OCR 文本猜当前画面：``menu`` / ``playing`` / ``pause`` / ``unknown``。"""
    _, loose = _split_input(texts)
    joined = "".join(_compact(line) for line in loose)
    if not joined:
        return "unknown"
    lowered = joined.lower()

    if any(marker in joined for marker in _PHASE_EXIT):
        return "pause"
    if any(marker in joined for marker in _PHASE_MENU):
        return "menu"
    if any(marker in lowered for marker in _PHASE_CREDITS):
        return "unknown"
    if any(marker in joined for marker in _PHASE_PAUSE):
        return "pause"
    # 暂停菜单同时有「标题画面」和「返回」两个按钮；游玩界面不会同时出现
    if "标题画面" in joined and "返回" in joined:
        return "pause"
    if "fps" in lowered:
        return "playing"
    if any(marker in joined for marker in _PHASE_PLAYING):
        return "playing"
    return "unknown"


def summarize(state: Mapping[str, Any]) -> str:
    """把状态拼成一句中文，例如：当前：第4轮，等级12/20，醉意6/80，蜡烛3，手牌1/7，硬币649。"""
    parts: List[str] = []

    round_no = state.get("round")
    if round_no is not None:
        parts.append(f"第{round_no}轮")

    level = state.get("level")
    level_max = state.get("level_max")
    if level is not None:
        parts.append(f"等级{level}/{level_max}" if level_max is not None else f"等级{level}")

    drunk = state.get("drunk")
    drunk_max = state.get("drunk_max")
    if drunk is not None:
        parts.append(f"醉意{drunk}/{drunk_max}" if drunk_max is not None else f"醉意{drunk}")

    candles = state.get("candles")
    if candles is not None:
        parts.append(f"蜡烛{candles}")

    hand = state.get("hand")
    hand_max = state.get("hand_max")
    if hand is not None:
        parts.append(f"手牌{hand}/{hand_max}" if hand_max is not None else f"手牌{hand}")

    coin = state.get("coin")
    if coin is not None:
        parts.append(f"硬币{coin}")

    if not parts:
        return "还没读到对局数值。"
    return "当前：" + "，".join(parts) + "。"
