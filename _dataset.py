"""数据集记录：每轮「状态 → 我的选择 → 结果」存成 JSONL，给以后 Yui 自己打做 few-shot。

一行 = 一轮。字段：
    ts / round / turn / phase
    before: 她/你的醉意与上限、三杯、手牌、规则
    after:  同结构（本轮结算后）
    you_delta / her_delta: 双方醉意变化（推断「我选了哪杯」的关键证据）
    choice: 推断的选杯（你选的杯子度数），推断不出为 null
    advice: 当时插件给的建议
    goal:   普通 / 超醉
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / "dataset.jsonl"


def _brief(board: Dict[str, Any]) -> Dict[str, Any]:
    b = board or {}
    return {
        "femme": b.get("femme_val"),
        "femme_cap": b.get("femme_cap"),
        "you": b.get("you_val"),
        "you_cap": b.get("you_cap"),
        "cups": (b.get("cups") or [])[:3],
        "hand": b.get("hand"),
        "rules": b.get("rules"),
    }


def append(
    data_dir: Path,
    before: Dict[str, Any],
    after: Dict[str, Any],
    *,
    goal: str = "",
    advice: str = "",
    choice: Optional[int] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """写一轮记录。返回写进去的 dict；数据不全则返回 None。"""
    b, a = _brief(before), _brief(after)
    if b.get("you") is None or a.get("you") is None:
        return None
    try:
        you_delta = int(a["you"]) - int(b["you"])
        her_delta = int(a["femme"]) - int(b["femme"]) if a.get("femme") is not None and b.get("femme") is not None else None
    except (TypeError, ValueError):
        return None
    rec = {
        "ts": int(time.time()),
        "round": (before or {}).get("round"),
        "turn": (before or {}).get("turn"),
        "phase": (before or {}).get("phase"),
        "before": b,
        "after": a,
        "you_delta": you_delta,
        "her_delta": her_delta,
        "choice": choice,
        "goal": goal,
        "advice": advice,
    }
    if extra:
        rec.update(extra)
    if rec.get("choice") is None:
        rec["choice"] = infer_choice(rec)
    if rec["choice"] is None and you_delta == 0:
        rec["note"] = "数值没变（可能用了恶魔之肝/减伤/冷静），choice 记 null"
    p = _path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def infer_choice(rec: Dict[str, Any]) -> Optional[int]:
    """用「你的醉意变化」反推你选的那杯度数（三杯里唯一匹配）。"""
    delta = rec.get("you_delta")
    if not isinstance(delta, int):
        return None
    want = -delta  # 我喝下的那杯：醉意变化 = -度数
    cups = [c for c in (rec.get("before", {}).get("cups") or []) if isinstance(c, int)]
    hits = [c for c in cups if c == want]
    return hits[0] if len(hits) == 1 else None


def summary(data_dir: Path) -> Dict[str, Any]:
    p = _path(data_dir)
    if not p.exists():
        return {"count": 0, "path": str(p)}
    n = 0
    with p.open("r", encoding="utf-8") as f:
        for _ in f:
            n += 1
    return {"count": n, "path": str(p), "bytes": p.stat().st_size}
