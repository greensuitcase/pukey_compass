"""对局中的「实时看板」：抓游戏窗口 → 读三瓶酒劲/硬币/挑战加成 → 中文建议。

只读，不点键鼠。给 ``__init__._snapshot_sync`` 调用：``read_board_sync()``。
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

try:  # 插件包里作为相对导入
    from . import _rules
    from ._read import capture_game, read_state
except ImportError:  # 顶层模块/调试脚本
    import _rules
    from _read import capture_game, read_state

try:  # 插件包里作为相对导入
    from ._glyphs import GlyphLibrary
except ImportError:  # 顶层模块/调试脚本
    from _glyphs import GlyphLibrary

PLUGIN_DIR = Path(__file__).resolve().parent
GLYPH_FILE = PLUGIN_DIR / "glyphs" / "coin.json"
BOTTLE_GLYPH_FILE = PLUGIN_DIR / "glyphs" / "bottle.json"

# ── 目标：普通赢 / 超醉（她的醉意 ≥ 上限 + 10）────────────────
GOAL_FILE = PLUGIN_DIR / "goal.json"
GOAL_NORMAL = "普通"
GOAL_OVERKILL = "超醉"


def get_goal() -> str:
    """当前目标。读文件而不是缓存，这样插件和 watch.py 两个进程看到的是一致的。"""
    try:
        raw = json.loads(GOAL_FILE.read_text(encoding="utf-8"))
        mode = str(raw.get("mode") or "")
    except (OSError, ValueError):
        return GOAL_NORMAL
    return mode if mode in (GOAL_NORMAL, GOAL_OVERKILL) else GOAL_NORMAL


def set_goal(mode: str) -> str:
    """设置目标：含「超」或 overkill/over 按超醉，其余一律普通。"""
    text = str(mode).strip().lower()
    value = GOAL_OVERKILL if ("超" in text or "over" in text) else GOAL_NORMAL
    GOAL_FILE.write_text(json.dumps({"mode": value}, ensure_ascii=False), encoding="utf-8")
    return value


# ── 当前醉意缓存 ────────────────────────────────────────────────
# 选杯屏上只显示「上限」（78 | 44 那种小条），四个数（她/你 当前+上限）只在
# 「查看状态」或结算那一帧出现。把最近一次读到的数写进文件；选杯屏没有数时
# 拿它来用（仅当「回合/轮」没变，喝过酒就作废）。
HUD_CACHE_FILE = PLUGIN_DIR / "hud_cache.json"
HUD_CACHE_TTL = 300.0          # 秒
_LAST_CTX: Dict[str, Any] = {"round": None, "turn": None}


def _hud_cache_read() -> Optional[dict]:
    try:
        d = json.loads(HUD_CACHE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _hud_cache_write(state) -> None:
    try:
        d = _hud_cache_read() or {}
        d.update({
            "femme": state.femme_score, "you": state.you_score,
            "femme_cap": state.femme_meter, "you_cap": state.you_meter,
            "round": state.round if state.round is not None else (d.get("round") if d.get("round") is not None else _LAST_CTX.get("round")),
            "turn": state.turn if state.turn is not None else (d.get("turn") if d.get("turn") is not None else _LAST_CTX.get("turn")),
            "ts": time.time(), "at": time.strftime("%H:%M:%S"),
        })
        HUD_CACHE_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _hud_cache_apply(state) -> str:
    """把当前状态补全。返回 'live'（这一帧读到了）/ 'cache'（用缓存）/ ''（没有）。"""
    if state.round is not None:
        _LAST_CTX["round"] = state.round
    if state.turn is not None:
        _LAST_CTX["turn"] = state.turn
    if state.femme_score is not None and state.you_score is not None:
        _hud_cache_write(state)
        return "live"
    if state.femme_score is not None or state.you_score is not None:
        return ""            # 只读到一半：不补，免得拼错
    phase = getattr(state, "phase", "") or ""
    if not phase and not state.strengths:
        return ""
    if phase not in ("choose", "blind", "cards", "challenge", "playing", "status", "other"):
        return ""
    if not state.strengths and state.turn is None and phase in ("choose", "blind"):
        return ""
    c = _hud_cache_read()
    if not c or c.get("femme") is None or c.get("you") is None:
        return ""
    try:
        age = time.time() - float(c.get("ts") or 0)
    except Exception:
        age = 1e9
    if age > HUD_CACHE_TTL:
        return ""
    cur_turn = state.turn if state.turn is not None else _LAST_CTX.get("turn")
    c_turn = c.get("turn")
    if cur_turn is not None and c_turn is not None and int(cur_turn) != int(c_turn):
        return ""            # 回合变了（喝过酒）→ 旧值作废
    cur_round = state.round if state.round is not None else _LAST_CTX.get("round")
    c_round = c.get("round")
    if cur_round is not None and c_round is not None and int(cur_round) != int(c_round):
        return ""
    state.femme_score = c.get("femme")
    state.you_score = c.get("you")
    if state.femme_meter is None:
        state.femme_meter = c.get("femme_cap")
    if state.you_meter is None:
        state.you_meter = c.get("you_cap")
    try:
        state.reads["hud_cache_at"] = c.get("at") or ""
    except Exception:
        pass
    return "cache"


_engine = None
_glyphs: Optional[GlyphLibrary] = None
_bottle_glyphs: Optional[GlyphLibrary] = None


def _get_engine():
    global _engine
    if _engine is None:
        try:
            import _ocr  # 宿主 winsdk / RapidOCR / PowerShell 系统 OCR 三级兜底
        except Exception:
            from . import _ocr  # type: ignore
        _engine = _ocr.get_backend()
    return _engine


def _get_glyphs() -> Optional[GlyphLibrary]:
    global _glyphs
    if _glyphs is None:
        _glyphs = GlyphLibrary.load(GLYPH_FILE) if GLYPH_FILE.exists() else GlyphLibrary()
    return _glyphs


def _get_bottle_glyphs() -> Optional[GlyphLibrary]:
    global _bottle_glyphs
    if _bottle_glyphs is None:
        _bottle_glyphs = (
            GlyphLibrary.load(BOTTLE_GLYPH_FILE) if BOTTLE_GLYPH_FILE.exists() else GlyphLibrary()
        )
    return _bottle_glyphs


async def read_board_async() -> Dict[str, Any]:
    """读一次当前看板，返回 dict（失败抛异常）。"""
    engine = _get_engine()
    if engine is None:
        raise RuntimeError("系统没有可用的中文 OCR 引擎")
    shot, rect, error = capture_game()
    if error:
        raise RuntimeError(error)
    glyphs = _get_glyphs()
    bottle_glyphs = _get_bottle_glyphs()
    state = await read_state(shot, engine, glyphs, bottle_glyphs)
    try:
        _hud_source = _hud_cache_apply(state)
    except Exception:
        _hud_source = ""
    _hud_cache_at = ""
    try:
        _hud_cache_at = str(state.reads.get("hud_cache_at") or "")
    except Exception:
        pass
    _hud_needs_check = bool(state.femme_score is None or state.you_score is None) and bool(
        state.strengths or getattr(state, "phase", "") in ("choose", "blind")
    )
    # 把这次学到的字形存下来，越跑越准
    try:
        if glyphs is not None and glyphs.labels():
            glyphs.save(GLYPH_FILE)
        if bottle_glyphs is not None and bottle_glyphs.labels():
            bottle_glyphs.save(BOTTLE_GLYPH_FILE)
    except Exception:
        pass
    # 把这次学到的字形存下来，越跑越准
    try:
        if glyphs is not None and glyphs.labels():
            glyphs.save(GLYPH_FILE)
        if bottle_glyphs is not None and bottle_glyphs.labels():
            bottle_glyphs.save(BOTTLE_GLYPH_FILE)
    except Exception:
        pass
    return {
        "coin": state.coin,
        "strengths": state.strengths,
        "level": state.level,
        "round": state.round,
        "turn": state.turn,
        "base_points": state.base_points,
        "same_bonus": state.same_bonus,
        "special": state.special,
        "reward": reward_of(state),
        "reroll_cost": state.reroll_cost,
        "dialogue": state.dialogue,
        "phase": state.phase,
        "card": dict(state.card or {}),
        "summary": state.summary(),
        "advice": board_advice(state),
        "say": speech_line(state),
        "femme": {"score": state.femme_score, "meter": state.femme_meter},
        "you": {"score": state.you_score, "meter": state.you_meter},
        "window": {"x": rect[0], "y": rect[1], "width": rect[2] - rect[0], "height": rect[3] - rect[1]},
        "strength_colors": (state.reads.get("strength_colors") or "").split(","),
        "reads": state.reads,
        # 面板/播报要用的一层扁平字段（_ui_payload 读的是 femme_val / you_val / *_cap / cups）
        "femme_val": state.femme_score,
        "femme_cap": state.femme_meter,
        "you_val": state.you_score,
        "you_cap": state.you_meter,
        "cups": list(getattr(state, "cups", None) or []),
        "rules": list(getattr(state, "rules", None) or []),
        "hud_source": _hud_source,
        "hud_cache_at": _hud_cache_at,
        "hud_needs_check": _hud_needs_check,
    }


def read_board_sync() -> Dict[str, Any]:
    """同步版（在线程里用）。"""
    return asyncio.run(read_board_async())


def reward_of(state) -> Optional[int]:
    """当前组合能拿的硬币 = (基础点数 + 特殊酒) × 同类倍率。"""
    if state.reward is not None:
        return int(state.reward)
    if state.base_points is None:
        return None
    special = state.special or 0
    bonus = state.same_bonus if state.same_bonus and state.same_bonus > 0 else 1.5
    return round((state.base_points + special) * bonus)


def goal_gap_text(gap: int) -> str:
    """超醉还差几点的中文说法。"""
    return "已过线" if gap <= 0 else f"还差 {gap} 点"


def speech_line(state) -> str:
    """给 N.E.K.O. 里的 Yui 播报的一句话（一句话，结论先行）。

    只在读到完整看板（有她的醉意/上限）时返回非空；其余返回空串，让调用方静默。
    """
    if getattr(state, "phase", "") == "discard":
        return "手牌超出上限了：点要弃的牌打勾，再点右下角「弃牌」确认（Enter 只是点光标下的牌）。"
    her, cap = state.femme_score, state.femme_meter
    me, mycap = state.you_score, state.you_meter
    if her is None or not cap:
        if getattr(state, "phase", "") in ("choose", "blind") and (
            getattr(state, "strengths", None) or getattr(state, "cups", None)
        ):
            return "这轮醉意还没读到：在游戏里点一下「查看状态」让我看一眼，我就能算这一手。"
        return ""
    over = cap + 10
    goal = get_goal()
    strengths = [v for v in (state.strengths or []) if v]
    if state.phase == "choose" and strengths:
        # 播报和面板建议必须同一套结论：都用 _choose_plan
        try:
            plan = _choose_plan(state)
        except Exception:
            plan = []
        if plan:
            for line in plan:
                if line.startswith(("这手", "全是", "读不到")):
                    return line
            return plan[0]
        top = max(strengths)
        return f"她 {her}/{cap}，这轮最大杯 {top}，先按保命选。"
    if state.phase in ("blind", "cards", "status", "playing", "other"):
        extra = f"，你 {me}/{mycap}" if me is not None and mycap else ""
        if goal == GOAL_OVERKILL and over - her > 0:
            return f"她 {her}/{cap}{extra}，超醉还差 {over - her} 点。"
        return f"她 {her}/{cap}{extra}。"
    return ""



_HAND: list[str] = []
_HAND_LEVELS: dict[str, int] = {}


def set_hand(names, levels=None) -> None:
    """插件识别到手牌后同步过来，建议里只用你真正有的牌。"""
    global _HAND, _HAND_LEVELS
    _HAND = [str(x) for x in (names or []) if x]
    _HAND_LEVELS = dict(levels or {}) if isinstance(levels, dict) else {}


def _has(keyword: str) -> bool:
    return any(keyword in name for name in _HAND)


def _hand_level(keyword: str) -> int:
    """手牌等级（1~4，4=MAX）；没有/读不到给 0。"""
    for name, lv in (_HAND_LEVELS or {}).items():
        if keyword in str(name):
            try:
                return int(lv)
            except Exception:
                return 0
    return 0


def hand_names() -> list[str]:
    return list(_HAND)


POS = ("左", "中", "右")


def _pos(i: int) -> str:
    return POS[i] if 0 <= i < 3 else f"{i + 1} 号"


def _choose_plan(state) -> list[str]:
    """选杯阶段的核心推演。

    模型（2026-12-15 用户确认）：
      * 你是先手：三杯里选 1 杯自己喝；
      * 剩下的 2 杯里，她**随机喝 1 杯**（不是剩下两杯全归她）；
      * 她喝了会超过自己上限就输（普通）；她 >= 上限+10 才是超醉；
      * 「错乱之钟（铃铛）」会让她有可能多喝一杯（概率看等级），这里只提醒。
    """
    vals = list(state.strengths or [])
    if not vals:
        return []
    me, my_cap = state.you_score, state.you_meter
    her, her_cap = state.femme_score, state.femme_meter
    goal = get_goal()
    unknown = sum(1 for v in vals if v is None)
    lines: list[str] = []
    shown = "/".join("?" if v is None else str(v) for v in vals)
    lines.append(
        f"三杯：{shown}（{unknown} 个未知）· 你 {me if me is not None else '?'}/{my_cap or '?'}"
        f" · 她 {her if her is not None else '?'}/{her_cap or '?'}"
    )
    if me is None or not my_cap or her is None or not her_cap:
        known = [(i, v) for i, v in enumerate(vals) if v is not None]
        if known:
            i, v = min(known, key=lambda p: p[1])
            lines.append(f"读不到你的醉意/上限：先按最坏估，喝【{_pos(i)}】（{v}，已知最小）最稳。")
        lines.append("（在游戏里点一下「查看状态」把四个数露出来，我就能精确推演；点一次我会记住这轮。）")
        return lines
    over = her_cap + 10
    fx = _rules.effects(getattr(state, "rules", None) or [])
    rmult = fx["mult"]
    negate = fx["negate_her"]
    overkill_only = fx["overkill_only"]
    cards_blocked = bool(fx.get("cards_blocked"))
    if fx["names"]:
        lines.append(_rules.note_line(fx["names"]))
    if cards_blocked:
        lines.append("规则限制/脑雾：手牌本回合可能用不了（限制：只许 1 种随机的牌；脑雾：门槛 +20），下面不按手牌推演。")
    plans = []
    for i, v in enumerate(vals):
        if v is None:
            continue
        others = [9 if x is None else x for j, x in enumerate(vals) if j != i]
        outs = []
        for o in others:
            g = o * rmult
            if negate:
                g = -g
            outs.append(her + g)
        my_after = me + v * rmult
        plans.append({
            "i": i, "v": v, "my": my_after, "hers": outs,
            "my_ok": my_after < my_cap,
            "over": any(h >= over for h in outs),
            "over_all": all(h >= over for h in outs),
            "win": any(h >= (over if overkill_only else her_cap) for h in outs),
            "win_all": all(h >= (over if overkill_only else her_cap) for h in outs),
        })

    def _outs(p):
        return " 或 ".join(str(h) for h in p["hers"])

    if not plans:
        if cards_blocked:
            lines.append(f"全是 ?：规则限制/脑雾下手牌可能用不了 → 直接赌一杯（按最坏 9 估）（超醉线 {over}）。")
        elif _has("查验"):
            lines.append(f"全是 ?：先用「查验」翻一杯再决定（超醉线 {over}）。")
        else:
            lines.append(f"全是 ?：赌一杯（按最坏 9 估），或者先用手牌改局面（超醉线 {over}）。")
        return lines

    if goal == GOAL_OVERKILL:
        sure = [p for p in plans if p["my_ok"] and p["over_all"]]
        chance = [p for p in plans if p["my_ok"] and p["over"]]
        if sure:
            best = max(sure, key=lambda p: min(p["hers"]))
            lines.append(f"这手必超醉：喝【{_pos(best['i'])}】（{best['v']}）→ 她随机喝剩下任一杯都行：她 {_outs(best)}（上限 {her_cap}）（线 {over}），你 {best['my']}/{my_cap}。")
        elif chance:
            best = max(chance, key=lambda p: max(p["hers"]))
            lines.append(f"这手有机会超醉（她随机喝 2 杯之一）：喝【{_pos(best['i'])}】（{best['v']}）→ 她 {_outs(best)}（上限 {her_cap}）（线 {over}），看脸；你 {best['my']}/{my_cap}。")
        else:
            safe = [p for p in plans if p["my_ok"]]
            if safe:
                best = max(safe, key=lambda p: max(p["hers"]))
                lines.append(f"这手到不了超醉（线 {over}）：喝【{_pos(best['i'])}】（{best['v']}）→ 她 {_outs(best)}（上限 {her_cap}）；你 {best['my']}/{my_cap}。")
            else:
                lines.append(f"三杯都会让你超过上限（{my_cap}）：只能用牌（碎杯/跳过）或赌她先爆。")
    else:
        winline = over if overkill_only else her_cap
        sure = [p for p in plans if p["my_ok"] and p["win_all"]]
        chance = [p for p in plans if p["my_ok"] and p["win"]]
        if sure:
            best = max(sure, key=lambda p: p["my"])
            text = f"这手稳赢：喝【{_pos(best['i'])}】（{best['v']}）→ 她随机喝哪杯都爆：她 {_outs(best)}（上限 {her_cap}），你 {best['my']}/{my_cap}。"
            if min(best["hers"]) >= over:
                text += f" 顺带超醉（都 ≥ {over}）。"
            lines.append(text)
        elif chance:
            best = max(chance, key=lambda p: p["my"])
            text = f"这手有机会赢（她随机喝 2 杯之一）：喝【{_pos(best['i'])}】（{best['v']}）→ 她 {_outs(best)}（上限 {her_cap}），看脸；你 {best['my']}/{my_cap}。"
            if any(h >= over for h in best["hers"]):
                text += f"（其中超醉线 {over}）"
            lines.append(text)
        else:
            safe = [p for p in plans if p["my_ok"]]
            if safe:
                best = max(safe, key=lambda p: max(p["hers"]))
                need = max(0, winline - max(best["hers"]))
                lines.append(f"这手她还爆不了（最近 喝【{_pos(best['i'])}】（{best['v']}）→ 她 {_outs(best)}（上限 {her_cap}），还差 {need} 点）：你 {best['my']}/{my_cap}。")
            else:
                lines.append(f"三杯都会让你超过上限（{my_cap}）：只能用牌（碎杯/跳过）或赌她先爆。")

    risky = [p for p in plans if not p["my_ok"]]
    if risky:
        detail = "、".join(f"【{_pos(p['i'])}】（{p['v']}）会到 {p['my']}/{my_cap}" for p in risky)
        lines.append(f"⚠ 别喝：{detail}——超过你自己的上限（{my_cap}），直接输。她那边可能拿大杯，你要避开能让自己爆的那杯。")
    need_whatif = (not cards_blocked) and (
        (goal == GOAL_OVERKILL and not any(p["my_ok"] and p["over"] for p in plans))
        or (goal != GOAL_OVERKILL and not any(p["my_ok"] and p["win_all"] for p in plans))
    )
    if need_whatif:
        # ④ 超醉推演：手上有「恶魔的祝福」→ 把她可能喝到的最大一杯 ×K 算一遍
        if _has("恶魔的祝福"):
            blv = _hand_level("恶魔的祝福") or 1
            k = min(blv + 1, 5)
            best_b = None
            for i, v in enumerate(vals):
                if v is None:
                    continue
                others = [9 if x is None else x for j, x in enumerate(vals) if j != i]
                if not others:
                    continue
                mx = max(others)
                bhers = []
                for o in others:
                    oo = mx * k if o == mx else o
                    g = oo * rmult
                    if negate:
                        g = -g
                    bhers.append(her + g)
                my_after = me + v * rmult
                key = max(bhers) if my_after < my_cap else -1
                if best_b is None or key > best_b[0]:
                    best_b = (key, i, mx, my_after, bhers)
            if best_b is not None:
                _, ib, mx, myb, bhers = best_b
                if max(bhers) >= over and myb < my_cap:
                    lines.append(f"用「恶魔的祝福 Lv.{blv}」（×{k}）把她的 {mx} 变 {mx * k}：她若喝到它 → 她 {' 或 '.join(str(h) for h in bhers)}（上限 {her_cap}）（线 {over}）；你喝【{_pos(ib)}】→ {myb}/{my_cap}。")
                else:
                    lines.append(f"手牌有「恶魔的祝福 Lv.{blv}」（×{k}）：把她的 {mx} 变 {mx * k} 后她 {' 或 '.join(str(h) for h in bhers)}（上限 {her_cap}）（线 {over}，还差 {max(0, over - max(bhers))}）。")
        if _has("错乱之钟"):
            # ④ 错乱之钟：成功 → 她把剩下两杯都喝；失败 → 还是随机喝一杯。
            # 成功率（用户 2026-12-15 确认）：Lv1 50% / Lv2 70% / Lv3 90% / MAX 100%。
            blv2 = _hand_level("错乱之钟") or 1
            succ = {1: 50, 2: 70, 3: 90, 4: 100}.get(blv2, 100)
            best_c = None
            for i, v in enumerate(vals):
                if v is None:
                    continue
                others = [9 if x is None else x for j, x in enumerate(vals) if j != i]
                g = sum(others) * rmult
                if negate:
                    g = -g
                hb = her + g
                my_after = me + v * rmult
                if my_after < my_cap and (best_c is None or hb > best_c[1]):
                    best_c = (i, hb, my_after, others)
            if best_c is not None:
                ib, hb, myb, others = best_c
                tail = ""
                if hb >= over:
                    tail = f" 成功就超醉（线 {over}）。"
                elif hb >= her_cap:
                    tail = f" 成功就爆她（上限 {her_cap}）。"
                else:
                    tail = f" 成功也到不了线（差 {max(0, her_cap - hb)} 爆 / {max(0, over - hb)} 超醉）。"
                lines.append(f"用「错乱之钟 Lv.{blv2}」（{succ}% 让她喝两杯）：喝【{_pos(ib)}】（{vals[ib]}）→ 成功她 {hb}/{her_cap}；失败她只喝一杯。你 {myb}/{my_cap}。{tail}")
        if _has("天堂地狱"):
            # ④ 天堂地狱：指定 1 杯，抛硬币（等级越高转得越慢、越容易停）→ 红 +9 / 白 -3。
            # 按「你能控制停到想要的颜色」算：把任一杯改成 9 或 -3，再按新三杯推。
            hlv = _hand_level("天堂地狱") or 1
            best_h = None
            for i, v in enumerate(vals):
                if v is None:
                    continue
                for nv in (9, -3):
                    if nv == v:
                        continue
                    nvals = list(vals)
                    nvals[i] = nv
                    for j, pv in enumerate(nvals):
                        if pv is None:
                            continue
                        others = [9 if x is None else x for k, x in enumerate(nvals) if k != j]
                        outs = [her + (o * rmult) * (-1 if negate else 1) for o in others]
                        my_after = me + pv * rmult
                        if my_after >= my_cap:
                            continue
                        score = max(outs)
                        if best_h is None or score > best_h[0]:
                            best_h = (score, i, v, nv, j, pv, my_after, outs, nvals)
            if best_h is not None:
                score, i, v, nv, j, pv, my_after, outs, nvals = best_h
                tail = ""
                if score >= over:
                    tail = f" → 能超醉（线 {over}）。"
                elif score >= her_cap:
                    tail = f" → 能爆她（上限 {her_cap}）。"
                else:
                    tail = f" 还差 {max(0, her_cap - score)} 爆 / {max(0, over - score)} 超醉。"
                alt = -3 if nv == 9 else 9
                nvals2 = list(vals)
                nvals2[i] = alt
                # 失手后的补救：按实际变成的三杯，重新挑一个最优的喝法
                best2 = None
                for j2, pv2 in enumerate(nvals2):
                    if pv2 is None:
                        continue
                    others2 = [9 if x is None else x for k, x in enumerate(nvals2) if k != j2]
                    outs2 = [her + (o * rmult) * (-1 if negate else 1) for o in others2]
                    my2 = me + pv2 * rmult
                    if my2 >= my_cap:
                        continue
                    sc2 = max(outs2)
                    if best2 is None or sc2 > best2[0]:
                        best2 = (sc2, j2, pv2, my2, outs2)
                if best2 is not None:
                    sc2, j2, pv2, my2, outs2 = best2
                    tail2 = ""
                    if sc2 >= over:
                        tail2 = f" 能超醉（线 {over}）。"
                    elif sc2 >= her_cap:
                        tail2 = f" 能爆她（上限 {her_cap}）。"
                    else:
                        tail2 = f" 还差 {max(0, her_cap - sc2)} 爆 / {max(0, over - sc2)} 超醉。"
                    alt_txt = f"失手变 {alt} 后（三杯 {'/'.join(str(x) for x in nvals2)}）：改喝【{_pos(j2)}】（{pv2}）→ 她 {' 或 '.join(str(h) for h in outs2)}（上限 {her_cap}）；你 {my2}/{my_cap}。{tail2}"
                else:
                    alt_txt = f"失手变 {alt} 后（三杯 {'/'.join(str(x) for x in nvals2)}）怎么喝都会超过你的上限（{my_cap}）。"
                lines.append(f"用「天堂地狱 Lv.{hlv}」把【{_pos(i)}】（{v}）点成 {nv}（三杯 {'/'.join(str(x) for x in nvals)}）：再喝【{_pos(j)}】（{pv}）→ 她 {' 或 '.join(str(h) for h in outs)}（上限 {her_cap}）；你 {my_after}/{my_cap}。{tail} 若失手：{alt_txt}")
        if _has("双杯双饮"):
            # ④ 双杯双饮：你先手三选二（自己喝 2 杯），剩下 1 杯归她。
            tlv = _hand_level("双杯双饮") or 1
            best_t = None
            for i, v in enumerate(vals):
                others = [x for j, x in enumerate(vals) if j != i]
                if any(x is None for x in others) or v is None:
                    continue
                my_after = me + (sum(others)) * rmult
                g = v * rmult
                if negate:
                    g = -g
                h_after = her + g
                if my_after < my_cap and (best_t is None or h_after > best_t[1]):
                    best_t = (i, h_after, my_after, others)
            if best_t is not None:
                it, h_after, my_after, taken = best_t
                tail = ""
                if h_after >= over:
                    tail = f" 这手超醉（线 {over}）。"
                elif h_after >= her_cap:
                    tail = f" 这手能爆她（上限 {her_cap}）。"
                else:
                    tail = f" 还差 {max(0, her_cap - h_after)} 爆 / {max(0, over - h_after)} 超醉。"
                lines.append(f"用「双杯双饮 Lv.{tlv}」：你先手喝 2 杯 {taken[0]}+{taken[1]} → 你 {my_after}/{my_cap}；剩下 {vals[it]} 归她 → 她 {h_after}/{her_cap}。{tail}")


        # ④ 组合推演：两张牌一起用
        def _blessed_total(her_base, gain_cups, factor):
            """她喝到的杯子里最大的一杯 ×factor，其余照喝。"""
            if not gain_cups:
                return her_base
            mx = max(gain_cups)
            g = (sum(gain_cups) + (factor - 1) * mx) * rmult
            if negate:
                g = -g
            return her_base + g

        if _has("恶魔的祝福"):
            bk = min((_hand_level("恶魔的祝福") or 1) + 1, 5)
            if _has("错乱之钟"):
                blv3 = _hand_level("错乱之钟") or 1
                succ3 = {1: 50, 2: 70, 3: 90, 4: 100}.get(blv3, 100)
                best3 = None
                for i, v in enumerate(vals):
                    if v is None:
                        continue
                    others = [9 if x is None else x for j, x in enumerate(vals) if j != i]
                    my_after = me + v * rmult
                    if my_after >= my_cap:
                        continue
                    hb3 = _blessed_total(her, others, bk)
                    if best3 is None or hb3 > best3[0]:
                        best3 = (hb3, i, v, my_after)
                if best3 is not None:
                    hb3, i3, v3, my3 = best3
                    if hb3 >= over:
                        tg3 = f"成功就超醉（线 {over}）"
                    elif hb3 >= her_cap:
                        tg3 = f"成功就爆她（上限 {her_cap}）"
                    else:
                        tg3 = f"成功也还差 {max(0, her_cap - hb3)} 爆 / {max(0, over - hb3)} 超醉"
                    lines.append(f"组合「恶魔的祝福 Lv.{bk - 1}」（×{bk}）+「错乱之钟 Lv.{blv3}」（{succ3}% 让她喝两杯）：你喝【{_pos(i3)}】（{v3}）→ 她两杯里最大的一杯 ×{bk}，成功她 {hb3}/{her_cap}，{tg3}。")
            if _has("双杯双饮"):
                best4 = None
                for i, v in enumerate(vals):
                    others = [x for j, x in enumerate(vals) if j != i]
                    if v is None or any(x is None for x in others):
                        continue
                    my_after = me + sum(others) * rmult
                    if my_after >= my_cap:
                        continue
                    hv = v * bk * rmult
                    if negate:
                        hv = -hv
                    h_after4 = her + hv
                    if best4 is None or h_after4 > best4[0]:
                        best4 = (h_after4, i, v, my_after, others)
                if best4 is not None:
                    h4, i4, v4, my4, taken4 = best4
                    if h4 >= over:
                        tg4 = f"这手超醉（线 {over}）"
                    elif h4 >= her_cap:
                        tg4 = f"这手能爆她（上限 {her_cap}）"
                    else:
                        tg4 = f"还差 {max(0, her_cap - h4)} 爆 / {max(0, over - h4)} 超醉"
                    lines.append(f"组合「双杯双饮」+「恶魔的祝福 Lv.{bk - 1}」：你先手喝 2 杯 {taken4[0]}+{taken4[1]} → 你 {my4}/{my_cap}；剩下 {v4} 归她并 ×{bk} → 她 {h4}/{her_cap}。{tg4}。")
            if _has("天堂地狱"):
                hlv2 = _hand_level("天堂地狱") or 1
                best5 = None
                for i, v in enumerate(vals):
                    if v is None:
                        continue
                    for nv in (9, -3):
                        if nv == v:
                            continue
                        nvals = list(vals)
                        nvals[i] = nv
                        for j, pv in enumerate(nvals):
                            if pv is None:
                                continue
                            others = [9 if x is None else x for k, x in enumerate(nvals) if k != j]
                            outs = []
                            for o in others:
                                oo = o * bk if o == max(others) else o
                                g = oo * rmult
                                if negate:
                                    g = -g
                                outs.append(her + g)
                            my_after = me + pv * rmult
                            if my_after >= my_cap:
                                continue
                            sc = max(outs)
                            if best5 is None or sc > best5[0]:
                                best5 = (sc, i, v, nv, j, pv, my_after, outs, nvals)
                if best5 is not None:
                    sc5, i5, v5, nv5, j5, pv5, my5, outs5, nvals5 = best5
                    if sc5 >= over:
                        tg5 = f"能超醉（线 {over}）"
                    elif sc5 >= her_cap:
                        tg5 = f"能爆她（上限 {her_cap}）"
                    else:
                        tg5 = f"还差 {max(0, her_cap - sc5)} 爆 / {max(0, over - sc5)} 超醉"
                    lines.append(f"组合「天堂地狱 Lv.{hlv2}」+「恶魔的祝福 Lv.{bk - 1}」：把【{_pos(i5)}】（{v5}）点成 {nv5}（三杯 {'/'.join(str(x) for x in nvals5)}），她两杯里最大的一杯 ×{bk}；你喝【{_pos(j5)}】（{pv5}）→ 她 {' 或 '.join(str(h) for h in outs5)}（上限 {her_cap}）；你 {my5}/{my_cap}——{tg5}。")
        if _has("天堂地狱") and _has("错乱之钟"):
            hlv3 = _hand_level("天堂地狱") or 1
            blv4 = _hand_level("错乱之钟") or 1
            succ4 = {1: 50, 2: 70, 3: 90, 4: 100}.get(blv4, 100)
            best6 = None
            for i, v in enumerate(vals):
                if v is None:
                    continue
                for nv in (9, -3):
                    if nv == v:
                        continue
                    nvals = list(vals)
                    nvals[i] = nv
                    for j, pv in enumerate(nvals):
                        if pv is None:
                            continue
                        others = [9 if x is None else x for k, x in enumerate(nvals) if k != j]
                        g = sum(others) * rmult
                        if negate:
                            g = -g
                        hb6 = her + g
                        my_after = me + pv * rmult
                        if my_after >= my_cap:
                            continue
                        if best6 is None or hb6 > best6[0]:
                            best6 = (hb6, i, v, nv, j, pv, my_after)
            if best6 is not None:
                hb6, i6, v6, nv6, j6, pv6, my6 = best6
                if hb6 >= over:
                    tg6 = f"成功就超醉（线 {over}）"
                elif hb6 >= her_cap:
                    tg6 = f"成功就爆她（上限 {her_cap}）"
                else:
                    tg6 = f"成功也还差 {max(0, her_cap - hb6)} 爆 / {max(0, over - hb6)} 超醉"
                lines.append(f"组合「天堂地狱 Lv.{hlv3}」+「错乱之钟 Lv.{blv4}」（{succ4}% 让她喝两杯）：把【{_pos(i6)}】（{v6}）点成 {nv6}，你喝【{_pos(j6)}】（{pv6}）→ 成功她 {hb6}/{her_cap}；你 {my6}/{my_cap}，{tg6}。")

        # ④ 三张及以上：只列实际能同时生效的三种「三连」（双杯双饮 + 铃铛不共存，略）
        if _has("恶魔的祝福") and _has("错乱之钟") and _has("天堂地狱"):
            bk7 = min((_hand_level("恶魔的祝福") or 1) + 1, 5)
            blv7 = _hand_level("错乱之钟") or 1
            succ7 = {1: 50, 2: 70, 3: 90, 4: 100}.get(blv7, 100)
            hlv7 = _hand_level("天堂地狱") or 1
            best7 = None
            for i, v in enumerate(vals):
                if v is None:
                    continue
                for nv in (9, -3):
                    if nv == v:
                        continue
                    nvals = list(vals)
                    nvals[i] = nv
                    for j, pv in enumerate(nvals):
                        if pv is None:
                            continue
                        my_after = me + pv * rmult
                        if my_after >= my_cap:
                            continue
                        cups7 = [9 if x is None else x for k, x in enumerate(nvals) if k != j]
                        mx7 = max(cups7)
                        g7 = (sum(cups7) + (bk7 - 1) * mx7) * rmult
                        if negate:
                            g7 = -g7
                        hb7 = her + g7
                        if best7 is None or hb7 > best7[0]:
                            best7 = (hb7, i, v, nv, j, pv, my_after)
            if best7 is not None:
                hb7, i7, v7, nv7, j7, pv7, my7 = best7
                if hb7 >= over:
                    tg7 = f"成功就超醉（线 {over}）"
                elif hb7 >= her_cap:
                    tg7 = f"成功就爆她（上限 {her_cap}）"
                else:
                    tg7 = f"成功也还差 {max(0, her_cap - hb7)} 爆 / {max(0, over - hb7)} 超醉"
                lines.append(f"三连「天堂地狱 Lv.{hlv7}」+「恶魔的祝福 Lv.{bk7 - 1}」（×{bk7}）+「错乱之钟 Lv.{blv7}」（{succ7}% 让她喝两杯）：把【{_pos(i7)}】（{v7}）点成 {nv7}，你喝【{_pos(j7)}】（{pv7}）→ 成功时她两杯里最大的一杯 ×{bk7}，她 {hb7}/{her_cap}（线 {over}），{tg7}。你 {my7}/{my_cap}。")
        if _has("双杯双饮") and _has("恶魔的祝福") and _has("天堂地狱"):
            bk8 = min((_hand_level("恶魔的祝福") or 1) + 1, 5)
            hlv8 = _hand_level("天堂地狱") or 1
            best8 = None
            for i, v in enumerate(vals):
                if v is None:
                    continue
                for nv in (9, -3):
                    if nv == v:
                        continue
                    nvals = list(vals)
                    nvals[i] = nv
                    for r, rv in enumerate(nvals):
                        if rv is None:
                            continue
                        taken8 = [x for k, x in enumerate(nvals) if k != r]
                        if any(x is None for x in taken8):
                            continue
                        my_after = me + sum(taken8) * rmult
                        if my_after >= my_cap:
                            continue
                        g8 = rv * bk8 * rmult
                        if negate:
                            g8 = -g8
                        h8 = her + g8
                        if best8 is None or h8 > best8[0]:
                            best8 = (h8, i, v, nv, r, rv, my_after, taken8)
            if best8 is not None:
                h8, i8, v8, nv8, r8, rv8, my8, taken8 = best8
                if h8 >= over:
                    tg8 = f"这手超醉（线 {over}）"
                elif h8 >= her_cap:
                    tg8 = f"这手能爆她（上限 {her_cap}）"
                else:
                    tg8 = f"还差 {max(0, her_cap - h8)} 爆 / {max(0, over - h8)} 超醉"
                lines.append(f"三连「天堂地狱 Lv.{hlv8}」+「双杯双饮」+「恶魔的祝福 Lv.{bk8 - 1}」（×{bk8}）：把【{_pos(i8)}】（{v8}）点成 {nv8}；你先手喝 2 杯 {taken8[0]}+{taken8[1]} → 你 {my8}/{my_cap}；剩下 {rv8} 归她并 ×{bk8} → 她 {h8}/{her_cap}，{tg8}。")

        # ④ 呕吐之吻：本回合你自己升的醉酒度全转给她（所以先把酒喝大）
        if _has("呕吐之吻"):
            klv = _hand_level("呕吐之吻") or 1
            copies = [h for h in _HAND if "恶魔的祝福" in h]
            lvs = [v for n, v in (_HAND_LEVELS or {}).items() if "恶魔的祝福" in str(n)]
            ks = [min(int(lv or 1) + 1, 5) for lv in lvs]
            while ks and len(ks) < len(copies):
                ks.append(ks[-1])
            if not ks and copies:
                ks = [2] * len(copies)
            best9 = None
            for i, v in enumerate(vals):
                vv = 9 if v is None else v
                val = vv
                for k in ks:
                    val = min(99, val * k)
                rise = val * rmult
                if negate:
                    rise = -rise
                ha = her + rise
                if best9 is None or ha > best9[0]:
                    best9 = (ha, i, v, val, rise)
            if best9 is not None:
                ha9, i9, v9, val9, rise9 = best9
                ktxt = ""
                if ks:
                    ktxt = f"先用 {len(ks)} 张「恶魔的祝福」({'×'.join(str(x) for x in ks)})把【{_pos(i9)}】{v9} 翻到 {val9}；"
                if ha9 >= over:
                    tg9 = f"成功就超醉（线 {over}）"
                elif ha9 >= her_cap:
                    tg9 = f"能爆她（上限 {her_cap}）"
                else:
                    tg9 = f"还差 {max(0, her_cap - ha9)} 爆 / {max(0, over - ha9)} 超醉"
                lines.append(f"「呕吐之吻 Lv.{klv}」：{ktxt}你喝【{_pos(i9)}】→ 本回合升的 {rise9} 全转给她 → 她 {ha9}/{her_cap}，{tg9}。")
    if unknown:
        tip = "有 ? 的杯：想稳就避开它（按最坏 9 估）"
        tip += "，想赌就等它翻开或用查验。" if (_has("查验") and not cards_blocked) else "，想赌就等它翻开。"
        lines.append(tip)
    return lines


_DISCARD_KEEP = {"查验": 2, "双杯双饮": 1, "碎杯破局": 1}
_DISCARD_KEYS = ("重置一饮", "查验", "双杯双饮", "碎杯破局", "呕吐之吻", "恶魔的祝福", "错乱之钟", "兴奋剂", "恶魔之肝", "天堂地狱", "冷静")


def discard_advice() -> List[str]:
    """「超出手牌上限 / 弃牌 0/N」界面的提示（2026-12-23 实测）。"""
    lines = [
        "手牌超出上限：先点要弃的牌打勾（再点一次取消），选够 N 张后点右下角「弃牌」确认；"
        "Enter 只等于点光标下的那张牌，不是确认。"
    ]
    counts: dict[str, int] = {}
    for nm in _HAND:
        for key in _DISCARD_KEYS:
            if key in str(nm):
                counts[key] = counts.get(key, 0) + 1
                break
    pick: List[str] = []
    if counts.get("重置一饮", 0) >= 2:
        pick.append("重置一饮（重复的）")
    for key, keep in _DISCARD_KEEP.items():
        extra = counts.get(key, 0) - keep
        if extra > 0:
            pick.append(f"{key}（多的 {extra} 张）")
    if pick:
        lines.append("建议弃：" + "、".join(pick) + "；千万别误点「冷静」（会永久扣自己的上限）。")
    else:
        lines.append("手牌没读全：别点「冷静」；优先弃重复的低阶牌（多出来的重置一饮 / 查验 / 双杯双饮）。")
    return lines


def board_advice(state) -> List[str]:
    """按用户 2026-12-10 确认的规则给建议。

    规则：
    * 每轮 3 杯，我先选 1 杯自己喝；剩下 2 杯她选 1 杯喝。
    * 谁超过自己的醉意上限谁就输（她 66 / 我 31）。
    * 自己这局喝到的度数 = 经验点数，越高经验越多（所以不是一味求低）。
    * 查验：知道 1~2 杯真实数值，不算喝；碎杯破局：砸碎 3 杯中的 1 杯，然后我跳过不喝。
    """
    out: List[str] = []
    if state.phase == "discard":
        return discard_advice()
    if state.phase == "status":
        tips = []
        if state.femme_score is not None and state.you_score is not None:
            tips.append(f"查看状态：她醉意 {state.femme_score}/{state.femme_meter or '?'}，你 {state.you_score}/{state.you_meter or '?'}。")
        if state.femme_score is not None and state.femme_meter:
            over = state.femme_meter + 10
            tips.append(f"超醉线 {over}：她现在 {state.femme_score}，{goal_gap_text(over - state.femme_score)}。")
        cups = [v for v in (getattr(state, "cups", []) or []) if v]
        if cups:
            tips.append(f"已翻开的杯子：{cups}；可以回去出牌/对决了。")
        tips.append("已记住这一轮的数值（回到选杯/盲盒界面我接着算）。看完点「返回」。")
        return tips
    if state.phase == "blind":
        card = state.card or {}
        tips: List[str] = []
        cups = list(getattr(state, "cups", []) or [])
        known = [(i, v) for i, v in enumerate(cups) if v]
        unknown = [i + 1 for i, v in enumerate(cups) if not v]
        cap = state.you_meter or 0
        drunk = state.you_score or 0
        if state.femme_score is not None and state.femme_meter:
            over = state.femme_meter + 10
            tips.append(
                f"她 {state.femme_score}/{state.femme_meter}：超醉线 {over}，"
                f"{goal_gap_text(over - state.femme_score)}。"
            )
        if known and card.get("name") == "碎杯破局":
            cheap = min(known, key=lambda kv: kv[1])
            tips.append(
                f"已经翻出 {', '.join(f'{i + 1}号={v}' for i, v in known)}；"
                f"砸掉未知的 {('、'.join(str(i) for i in unknown) or '那一杯')}，留下的里挑 {cheap[1]} 那杯喝。"
            )
        elif known and not cap:
            tips.append(f"已翻出 {', '.join(f'{_pos(i)}={v}' for i, v in known)}；你当前醉意读不到，按上限 31 估算：喝完别超过 31。")
        elif known and cap:
            safe = [v for _, v in known if drunk + v <= cap]
            if safe:
                best = max(safe)
                tips.append(f"已翻出 {', '.join(f'{_pos(i)}={v}' for i, v in known)}；喝完不爆的里挑 {best} 这杯（经验多）。")
            else:
                tips.append(f"已翻出 {', '.join(f'{_pos(i)}={v}' for i, v in known)}；都会超过上限（你 {drunk}/{cap}），这轮考虑用碎杯破局或少喝。")
        if not known and _has("查验"):
            tips.append("开「查验」翻 1~2 杯真实数值，再点「对决」开始选（对决后就不能出牌了）。")
        if card.get("name") == "碎杯破局":
            if _has("查验"):
                tips.append("碎杯破局会直接进选杯：先开查验看清哪杯最低，再砸那杯，逼她喝高的。")
            else:
                tips.append("碎杯破局会直接进选杯：没有查验，就砸你现在最不想要的那杯。")
        elif card.get("name") == "查验":
            tips.append("先点「查验」翻 1~2 杯真实数值，再点「对决」开始选（对决后就不能出牌了）。")
        else:
            tips.append("能出的牌现在出，点「对决」之后就只能盲着挑一杯了。")
        if state.card.get("name"):
            tips.append(f"当前选中：{card['name']} Lv.{card.get('level') or '?'} — {card.get('desc') or ''}")
        return tips
    if state.phase == "choose" and state.strengths:
        plan = _choose_plan(state)
        if plan:
            return plan
        # 关键提示：她/我喝下这杯之后离上限还有多少（尤其是最后一两轮，判断她会不会爆）
        values = sorted(set(v for v in state.strengths if v))
        her, her_cap = state.femme_score, state.femme_meter
        me, my_cap = state.you_score, state.you_meter
        if her is not None and her_cap:
            over = her_cap + 10
            gap = over - her
            goal = get_goal()
            if goal == GOAL_OVERKILL:
                parts = []
                for v in values:
                    after = her + v
                    if after >= over:
                        tag = "超醉"
                    elif after > her_cap:
                        tag = f"普通赢，超醉差 {over - after}"
                    else:
                        tag = f"离超醉差 {over - after}"
                    parts.append(f"{v}→{after}（{tag}）")
                head = f"她 {her}/{her_cap}：超醉线 {over}（{goal_gap_text(gap)}）｜她喝 "
                out.append(head + "、".join(parts) + "。")
            else:
                hits = [v for v in values if her + v > her_cap]
                if hits and len(hits) == len(values):
                    out.append(
                        f"她 {her}/{her_cap}：她喝哪杯都会爆（最少的 {min(hits)} 也到 {her + min(hits)}），"
                        f"这手怎么打都赢；超醉线 {over}，{goal_gap_text(gap)}。"
                    )
                else:
                    parts = []
                    for v in values:
                        after = her + v
                        parts.append(f"{v}→{after}" + ("爆" if after > her_cap else f"差{her_cap - after}"))
                    out.append(
                        f"她 {her}/{her_cap}：她喝 " + "、".join(parts)
                        + f"；超醉线 {over}，{goal_gap_text(gap)}。"
                    )
        if me is not None and my_cap:
            parts = []
            for v in values:
                after = me + v
                parts.append(f"{v}→{after}" + ("爆" if after > my_cap else f"余{my_cap - after}"))
            out.append(f"你 {me}/{my_cap}：你喝 " + "、".join(parts) + "。")
    if state.phase in ("cards", "challenge"):
        card = state.card or {}
        if card.get("name"):
            req = card.get("require")
            tip = f"你在看牌：{card['name']} Lv.{card.get('level') or '?'} — {card.get('desc') or ''}"
            mine = state.you_score
            if req:
                ok = "能用" if mine is not None and mine >= req else "还不能用"
                tip += f"（醉意下限 {req}，没有上限；你 {mine if mine is not None else '?'}：{ok}）"
            return [tip, "看完牌点返回，回到选酒界面我就能算这手值不值。"]
        return ["现在是看牌/酒诡界面，不是选酒阶段；返回选酒界面我再算。"]
    if state.phase == "menu":
        return ["现在在菜单/设置里，回到选酒我再算。"]
    if not state.strengths:
        return ["三瓶的酒劲还没露出来（或全是 ?）：等它翻开，或者先用手牌改局面再选。"]

    mine = state.you_score
    my_cap = state.you_meter
    her = state.femme_score
    her_cap = state.femme_meter
    strengths = state.strengths

    if mine is not None and my_cap:
        safe = [(i, v) for i, v in enumerate(strengths) if mine + v < my_cap]
        if not safe:
            out.append(f"你现在醉意 {mine}/{my_cap}，喝哪杯都会超过上限——只能用牌（碎杯/跳过）保命。")
        else:
            # 安全范围里挑度数最高的：经验多，同时也把低的留给她
            index, value = max(safe, key=lambda pair: pair[1])
            after = mine + value
            pos = ("左", "中", "右")[index] if index < 3 else f"{index + 1} 号"
            out.append(f"按界面度数，喝【{pos}】那杯（{value}）最划算：喝完你 {after}/{my_cap}，经验也多。")
            if my_cap and after <= my_cap - 6:
                out.append(f"经验=你喝到的度数：你还有 {my_cap - after} 点余量，别太保守，喝到 {my_cap - 6}/{my_cap} 左右更赚。")
            if _has("查验"):
                out.append("不过这是盲盒：真实对应的度数可能打乱，先用「查验」确认再出手最稳。")
            else:
                out.append("不过这是盲盒：度数对应的杯可能打乱，出手前留好退路。")
            if after >= my_cap - 5:
                out.append(f"不过喝完只剩 {my_cap - after} 点余量，下轮要小心。")
            # 提醒她那边：她上限更高，得靠牌逼她
            if her is not None and her_cap:
                out.append(f"她 {her}/{her_cap}，离满还远；想让她醉得靠「碎杯破局」砸掉低度那杯，逼她喝高的。")

    reward = reward_of(state)
    coin = state.coin
    cost = state.reroll_cost
    # 重掷：每轮第一次免费，之后 30、60……（用户 2026-12-10 实测）
    if cost is not None and reward is not None:
        if cost == 0:
            out.append("「更改」现在是免费的，觉得不好就换。")
        elif reward >= 24:
            out.append(f"这手 +{reward} 已经不小了，花 {cost} 换掉不划算。")
        elif cost >= 60:
            out.append(f"再换要 {cost}，除非三瓶 1/1/1 这种特别差，不然忍这一轮。")
        else:
            out.append(f"这手只 +{reward}，花 {cost} 换一手可能更值。")
    if reward is not None and coin is not None and coin >= 800:
        out.append(f"硬币 {coin}/999 快满了，该花就花，别溢出来。")
    return out[:4]



def recommended_pick(state):
    """从 _choose_plan 的结论里解析出「建议你喝的那杯」下标（0=左,1=中,2=右）；没有返回 None。"""
    try:
        lines = _choose_plan(state) or []
    except Exception:
        return None
    for line in lines:
        if "喝【" not in line:
            continue
        for name, i in (("左", 0), ("中", 1), ("右", 2)):
            if f"喝【{name}】" in line:
                return i
    return None
