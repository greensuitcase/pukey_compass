"""知识库：卡牌图鉴（card_catalog.json）+ 规则问答（knowledge/rules.json）。

纯读文件、无副作用；给 ``__init__`` 的 ``card_info`` / ``rule_info`` 两个入口用，
也给 ``_board`` 以后的建议逻辑查卡面用。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

PLUGIN_DIR = Path(__file__).resolve().parent
CATALOG_FILE = PLUGIN_DIR / "card_catalog.json"
RULES_FILE = PLUGIN_DIR / "knowledge" / "rules.json"

_LEVEL_RE = re.compile(r"^(.*?)\s+(Lv\.\s*(?:\d+|MAX)|MAX)$", re.IGNORECASE)

_catalog_cache: Optional[Dict[str, Any]] = None
_catalog_mtime: float = 0.0
_rules_cache: Optional[Dict[str, Any]] = None
_rules_mtime: float = 0.0


def _read_json(path: Path) -> Dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


def catalog() -> Dict[str, Any]:
    """卡牌图鉴；文件改了会自动重读。"""
    global _catalog_cache, _catalog_mtime
    try:
        mtime = CATALOG_FILE.stat().st_mtime
    except OSError:
        return {}
    if _catalog_cache is None or mtime != _catalog_mtime:
        try:
            _catalog_cache = _read_json(CATALOG_FILE)
            _catalog_mtime = mtime
        except (OSError, ValueError):
            return _catalog_cache or {}
    return _catalog_cache or {}


def rules_doc() -> Dict[str, Any]:
    """规则库（knowledge/rules.json）。"""
    global _rules_cache, _rules_mtime
    try:
        mtime = RULES_FILE.stat().st_mtime
    except OSError:
        return {}
    if _rules_cache is None or mtime != _rules_mtime:
        try:
            _rules_cache = _read_json(RULES_FILE)
            _rules_mtime = mtime
        except (OSError, ValueError):
            return _rules_cache or {}
    return _rules_cache or {}


def base_name(name: str) -> str:
    """「恶魔的祝福 Lv.2」→「恶魔的祝福」。"""
    match = _LEVEL_RE.match(name.strip())
    return match.group(1).strip() if match else name.strip()


def level_of(entry: Dict[str, Any]) -> str:
    level = entry.get("level")
    if level is None:
        match = _LEVEL_RE.match(str(entry.get("name") or ""))
        level = match.group(2) if match else ""
    text = str(level).strip()
    if not text:
        return "?"
    if text.lower().startswith("lv"):
        return text
    return f"Lv.{text}"


def _sort_key(entry: Dict[str, Any]):
    level = level_of(entry).upper().replace("LV.", "").strip()
    if level == "MAX":
        rank = 999
    else:
        digits = re.sub(r"\D", "", level)
        rank = int(digits) if digits else 0
    return (base_name(entry.get("name") or ""), rank)


def find_cards(query: str = "") -> List[Dict[str, Any]]:
    """按名字/等级查卡牌。query 为空时返回全部。"""
    q = (query or "").strip().lower()
    items: List[Dict[str, Any]] = []
    for name, data in catalog().items():
        if not isinstance(data, dict):
            continue
        if q:
            haystack = name.lower()
            if q not in haystack:
                continue
        item = dict(data)
        item["name"] = name
        items.append(item)
    items.sort(key=_sort_key)
    return items


def card_text(entries: List[Dict[str, Any]]) -> str:
    """把查到的卡排成一段人话（同名多级合并成一行）。"""
    if not entries:
        return ""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        groups.setdefault(base_name(entry.get("name") or ""), []).append(entry)
    lines: List[str] = []
    for name, group in groups.items():
        parts: List[str] = []
        for entry in group:
            req = entry.get("require")
            desc = str(entry.get("desc") or "").strip()
            tag = f"醉意≥{req}" if req not in (None, "") else "无门槛"
            if entry.get("lockedHigher"):
                tag += "，未解锁"
            parts.append(f"{level_of(entry)}（{tag}）：{desc}")
        lines.append(f"{name}：" + "；".join(parts))
    return "\n".join(lines)


def search_rules(query: str = "") -> List[Dict[str, Any]]:
    """按关键词搜规则：多个词用空格分开，要求每个词都出现。"""
    rules = [r for r in (rules_doc().get("rules") or []) if isinstance(r, dict)]
    q = (query or "").strip()
    if not q:
        return rules
    terms = [t.lower() for t in q.split() if t.strip()]
    hits: List[Dict[str, Any]] = []
    for rule in rules:
        haystack = " ".join(
            [
                str(rule.get("title") or ""),
                " ".join(str(k) for k in (rule.get("keywords") or [])),
                str(rule.get("text") or ""),
            ]
        ).lower()
        if all(term in haystack for term in terms):
            hits.append(rule)
    return hits


GAME_TEXT_DIR = PLUGIN_DIR / "knowledge" / "game_text"
GUIDE_FILE = PLUGIN_DIR / "knowledge" / "card_guide.md"


def search_official(query: str, limit: int = 12) -> List[Dict[str, str]]:
    q = (query or "").strip()
    if not q or not GAME_TEXT_DIR.exists():
        return []
    terms = [t for t in q.split() if t]
    hits: List[Dict[str, str]] = []
    for p in sorted(GAME_TEXT_DIR.glob("*.txt")):
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            s = line.strip()
            if not s or len(s) > 160:
                continue
            if all(t in s for t in terms):
                hits.append({"table": p.stem.replace("DA_LocalizeTextData_", ""), "line": s})
                if len(hits) >= limit:
                    return hits
    return hits


def official_text(hits: List[Dict[str, str]]) -> str:
    if not hits:
        return ""
    grouped: Dict[str, List[str]] = {}
    for h in hits:
        grouped.setdefault(h["table"], []).append(h["line"])
    out = ["【官方文本】"]
    for table, lines in grouped.items():
        out.append(f"- {table}：" + "；".join(lines[:6]))
    return "\n".join(out)


def search_guide(query: str, limit: int = 4) -> List[str]:
    q = (query or "").strip()
    if not q or not GUIDE_FILE.exists():
        return []
    terms = [t for t in q.split() if t]
    try:
        text = GUIDE_FILE.read_text(encoding="utf-8")
    except OSError:
        return []
    blocks, cur = [], []
    for line in text.splitlines():
        if line.startswith("## ") and cur:
            blocks.append("\n".join(cur).strip())
            cur = []
        cur.append(line)
    if cur:
        blocks.append("\n".join(cur).strip())
    out: List[str] = []
    for b in blocks:
        if b.startswith("# "):
            continue
        if all(t in b for t in terms):
            out.append(b if len(b) <= 700 else b[:700] + "…")
            if len(out) >= limit:
                break
    return out


def guide_text(blocks: List[str]) -> str:
    if not blocks:
        return ""
    return "【卡牌用法/组合】\n" + "\n\n".join(blocks)


def rule_text(entries: List[Dict[str, Any]]) -> str:
    return "\n".join(
        f"【{entry.get('title') or entry.get('id') or '规则'}】{entry.get('text') or ''}"
        for entry in entries
    )


#: 塞给角色「记住」的核心设定（保持短，太长会挤占上下文）
COMPACT_IDS = (
    "meter",
    "overkill",
    "level-exp",
    "keys",
    "card-thresholds",
    "devil-bless",
    "chaos-clock",
    "limits",
    "demon-decree",
)


def compact_rules() -> str:
    """把最关键的几条规则压成一段，供 push_message(ai_behavior="read") 注入角色上下文。"""
    by_id = {
        rule.get("id"): rule
        for rule in (rules_doc().get("rules") or [])
        if isinstance(rule, dict)
    }
    parts: List[str] = []
    for rule_id in COMPACT_IDS:
        rule = by_id.get(rule_id)
        if not rule:
            continue
        parts.append(f"{rule.get('title')}：{rule.get('text')}")
    return "\n".join(parts)
