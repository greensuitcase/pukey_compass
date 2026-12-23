# -*- coding: utf-8 -*-
"""梵诡规则：从屏幕左上角 OCR 文本里认出规则名，并给出对推演的影响。

只做纯文本匹配 / 效果换算，不碰 OCR 和截图（由 ``_read`` / ``_board`` 调用）。
规则名以 ``knowledge/rules.json`` 里的 title 为准（已全部简体）。
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

_RULES_FILE = Path(__file__).resolve().parent / "knowledge" / "rules.json"

# 会在左上角「梵诡」栏出现的规则（官方 id / 别名）。没列进来的（硬币/等级/手牌…）不参与匹配。
_FRULE_IDS = {
    "frule-45", "frule-46", "frule-47", "frule-48", "frule-49", "frule-50", "frule-51",
    "frule-52", "frule-53", "frule-54", "frule-55", "frule-56", "frule-57",
    "triple", "restrict", "armageddon", "chaos-trick", "hangover", "last-call",
    "last-stand", "water-chaser", "blind-shuffle", "blessing", "prohibition",
    "trick-tax", "hell-spirits", "astaquila", "double",
}

# 一句话说明（给面板/播报用）。“未纳入推演”的只提示存在，不改数值。
NOTE = {
    "恶魔谕令": "★她喝的度数取负，已纳入推演",
    "双倍": "★硬币/消耗/度数×2，已纳入推演",
    "三倍": "★硬币/消耗/度数×3，已纳入推演",
    "末日决战": "酒瓶只剩水(-3)/地狱生命之水(9)",
    "哈米吉多顿": "酒瓶只剩水(-3)/地狱生命之水(9)",
    "限制": "本回合只能用 1 种随机的酒诡卡",
    "宿醉": "随机手牌变「烂醉」（会提高醉意上升量）",
    "终杯宣告": "★只能靠超醉打倒（否则超上限会回落到上限-6），已纳入推演",
    "障眼洗牌": "可用酒诡卡背面朝上随机排列",
    "盲洗牌": "可用酒诡卡背面朝上随机排列",
    "梵的祝福": "不喝度数比梵高的酒 → 你的上限 -10",
    "法姆的祝福": "不喝度数比梵高的酒 → 你的上限 -10",
    "禁止": "随机手牌本回合被禁用",
    "诡计税": "用酒诡卡要花硬币",
    "把戏税": "用酒诡卡要花硬币",
    "炼狱七宗罪": "特殊酒出现概率 ×2",
    "炼狱七杯": "特殊酒出现概率 ×2",
    "殊死一搏": "候补瓶只剩度数≥5 的酒",
    "殊死战": "候补瓶只剩度数≥5 的酒",
    "酒后水": "酒单加入「地狱生命之水」(9)",
    "醒酒水": "候补瓶混入「水」(-3)",
    "地狱生命之水": "候补瓶混入「地狱生命之水」(9)",
    "亚斯塔禄龙舌兰": "梵醉酒度减半，混入阿斯塔龙舌兰（度数=减半后梵的醉意）",
    "混沌诡计": "手牌全部变成随机酒诡卡",
    "混沌把戏": "手牌全部变成随机酒诡卡",
    "阿斯塔龙舌兰": "替换酒单的酒瓶",
}

_cache: dict = {"mtime": None, "names": []}


def known_names() -> list[str]:
    """规则名候选（按 rules.json 的 mtime 缓存）。"""
    try:
        mt = _RULES_FILE.stat().st_mtime
    except OSError:
        return []
    if _cache["mtime"] == mt and _cache["names"]:
        return _cache["names"]
    names: list[str] = []
    try:
        doc = json.loads(_RULES_FILE.read_text(encoding="utf-8"))
        for r in doc.get("rules") or []:
            if not isinstance(r, dict):
                continue
            if str(r.get("id", "")) not in _FRULE_IDS:
                continue
            t = str(r.get("title", "")).strip()
            if t and t not in names:
                names.append(t)
    except Exception:
        names = []
    _cache.update(mtime=mt, names=names)
    return names


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def match_rules(text: str) -> list[str]:
    """从 OCR 文本里认出规则名（按出现顺序）。先精确子串，再模糊兜底。"""
    flat = _flat(text)
    if not flat:
        return []
    names = known_names()
    hits: list[str] = []
    for nm in sorted(names, key=len, reverse=True):
        if nm and nm in flat and nm not in hits:
            hits.append(nm)
    if hits:
        # 去掉被更长名字包含的短名（如同时命中「三倍」误伤时）
        return hits
    best = (0.0, "")
    for nm in names:
        if len(nm) < 2:
            continue
        L = len(nm)
        for i in range(0, max(1, len(flat) - L + 1)):
            w = flat[i:i + L]
            r = difflib.SequenceMatcher(None, w, nm).ratio()
            if r > best[0]:
                best = (r, nm)
    if best[0] >= 0.72:
        return [best[1]]
    return []


def effects(rules) -> dict:
    """当前规则对数值推演的影响。"""
    names = [str(r) for r in (rules or [])]

    def any_of(*keys: str) -> bool:
        return any(k in n for n in names for k in keys)

    if any_of("三倍"):
        mult = 3
    elif any_of("双倍"):
        mult = 2
    else:
        mult = 1
    return {
        "names": names,
        "mult": mult,
        "negate_her": any_of("恶魔谕令"),
        "overkill_only": any_of("终杯宣告"),
        # 限制：本回合只许用 1 种随机的酒诡卡；脑雾：用牌所需醉酒度 +20；禁止：手牌被禁用。
        # 这三种情况下不能假设手牌可用，推演里的用牌分支一律关掉（2026-12-23 实测）。
        "cards_blocked": any_of("限制", "脑雾", "禁止"),
    }


def note_line(rules) -> str:
    """面板/播报用的一句话规则提示；没规则返回空串。"""
    names = [str(r) for r in (rules or [])]
    if not names:
        return ""
    parts = []
    for n in names:
        note = NOTE.get(n, "未纳入数值推演")
        parts.append(f"{n}（{note}）" if not note.startswith("★") else f"{n}：{note.lstrip('★')}")
    return "规则：" + " ｜ ".join(parts)
