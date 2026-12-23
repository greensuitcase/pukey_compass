"""酒鬼女神军师（Pukey Compass）—— N.E.K.O. 插件入口。

军师插件：截取《酒鬼女神》（Pukey Goddess Shot Trick）窗口 → OCR 读出对局数值
→ 给人类玩家中文建议。**只读，不自动点键鼠。**

对外入口（plugin_entry）：
    snapshot      截一次图，返回解析结果 + 中文总结 + 建议
    advice        只要文字建议（内部重新截一次）
    start_watch   后台每 N 秒采一次（默认 5 秒），缓存到 data/last_state.json
    stop_watch    停止后台采样
    ui_state      给面板/聊天读缓存状态（last_state.json）
    set_regions   标定区域（基于 3200x2000 的 [x, y, w, h]）
    get_regions   查看当前区域（含默认值）
    set_goal      设置这局目标：普通 / 超醉（她醉意 ≥ 上限+10）
    get_goal      查看当前目标
    card_info     查卡牌图鉴（名字/等级 → 效果、门槛、是否解锁）
    rule_info     查游戏规则知识库（knowledge/rules.json）
    teach_rules   把核心设定作为「读」消息注入当前角色（每进程一次）
    export_logs   导出诊断包（环境+数据+日志+最近截图）成一个 zip，方便反馈问题

盯盘时还会把一句话建议推给宿主当前角色（``_ctx.lanlan_name``，任何角色名都行，不写死）：``ai_behavior="respond"``，
她会在对局里主动播报，而不是等人来问。只报「进选杯」和「值变了」两个时机，去重 + 节流。
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess

# 让兄弟模块（_read/_board/... 里的 `import _glyphs` 这类绝对导入）在包模式下也能找到
import sys as _sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from plugin.sdk.plugin import (
    Err,
    NekoPluginBase,
    Ok,
    SdkError,
    lifecycle,
    neko_plugin,
    plugin_entry,
    ui,
)

_here_dir = str(Path(__file__).resolve().parent)
if _here_dir not in _sys.path:
    _sys.path.insert(0, _here_dir)

try:  # 作为包导入（plugin.plugins.pukey_compass）
    from . import _advice, _board, _dataset, _diag, _input, _knowledge, _ocr, _read, _rules, _screen, _state, _stream
except ImportError:  # 作为顶层模块导入（entry 里直接写 __init__:Class 时）
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _advice  # type: ignore
    import _board  # type: ignore
    import _dataset  # type: ignore
    import _diag  # type: ignore
    import _input  # type: ignore
    import _knowledge  # type: ignore
    import _ocr  # type: ignore
    import _read  # type: ignore
    import _rules  # type: ignore
    import _screen  # type: ignore
    import _state  # type: ignore
    import _stream  # type: ignore

try:  # 手牌识别是可选能力：宿主缺 numpy/PIL 时降级，不影响盯盘主功能
    try:
        from . import _cards  # type: ignore
    except ImportError:
        import _cards  # type: ignore
except Exception:  # noqa: BLE001
    _cards = None  # type: ignore

def _plugin_cfg() -> Dict[str, Any]:
    """读 plugin.toml 的 [pukey_compass] 节（面板「配置」页展示/修改的就是这些）。"""
    try:
        import tomllib

        with open(Path(__file__).resolve().parent / "plugin.toml", "rb") as f:
            doc = tomllib.load(f)
        cfg = doc.get("pukey_compass") or {}
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


_CFG = _plugin_cfg()
DEFAULT_WATCH_INTERVAL = float(_CFG.get("watch_interval_seconds") or 5.0)
MIN_WATCH_INTERVAL = 1.0
MAX_WATCH_INTERVAL = 300.0
STREAM_GAP = 0.05  # 连续看屏：两帧之间的间隔（秒）
HISTORY_LIMIT = 20
LAST_STATE_FILE = "last_state.json"
REGIONS_FILE = "regions.json"
REPORT_COOLDOWN = float(_CFG.get("report_cooldown_seconds") or 8.0)


def _cfg_float(key: str, default: float) -> float:
    v = _CFG.get(key)
    try:
        if v is None or v == "":
            return default
        return float(v)
    except Exception:
        return default


# OCR 档位：balanced（默认）/ fast / auto（按实测帧耗时自动升降档）
# 面板上有三个按钮（防呆）；按钮会写 ocr_mode.txt（优先于 plugin.toml 的 ocr_mode）。
OCR_MODE_FILE = Path(__file__).resolve().parent / "ocr_mode.txt"
OCR_MODE = str(_CFG.get("ocr_mode") or "balanced").strip().lower()
if OCR_MODE not in ("balanced", "fast", "auto"):
    OCR_MODE = "balanced"
try:
    if OCR_MODE_FILE.exists():
        _saved_mode = OCR_MODE_FILE.read_text(encoding="utf-8").strip().lower()
        if _saved_mode in ("balanced", "fast", "auto"):
            OCR_MODE = _saved_mode
except Exception:
    pass
# 建议/播报的最短间隔（秒）：0 = 局面一变就说；默认 8 秒
ADVICE_INTERVAL = max(0.0, _cfg_float("advice_interval_seconds", REPORT_COOLDOWN))
try:
    _read.set_speed("fast" if OCR_MODE == "fast" else "balanced")
except Exception:
    pass
# ① 自动查看状态（半自动，默认关）：选杯屏读不到当前醉意时，自己点一下「查看状态」读完四数再点「返回」。
AUTO_PEEK = bool(_CFG.get("auto_peek") or False)
AUTO_PEEK_FILE = Path(__file__).resolve().parent / "auto_peek.txt"
try:
    if AUTO_PEEK_FILE.exists():
        AUTO_PEEK = AUTO_PEEK_FILE.read_text(encoding="utf-8").strip().lower() in ("1", "true", "on", "yes")
except Exception:
    pass
PEEK_BTN = (0.84, 0.49)         # 「查看状态」按钮（1600×1000 标定换算成客户区比例）
PEEK_BACK_BTN = (0.844, 0.782)  # 状态屏右下「返回」


def _lanlan_from_kwargs(kwargs: Mapping[str, Any]) -> Optional[str]:
    """入口 ``**_`` 里的 ``_ctx.lanlan_name``：宿主当前角色名（各人不同，不写死）。"""
    ctx = kwargs.get("_ctx") if isinstance(kwargs, Mapping) else None
    if isinstance(ctx, Mapping):
        name = ctx.get("lanlan_name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def _arg(payload: Any, key: str) -> Any:
    """入口 ``**_`` 里的同名参数（有些宿主把参数塞进 **_ 而不是签名）。"""
    return payload.get(key) if isinstance(payload, Mapping) else None


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _catalog_require(cn: str, lv) -> int:
    """查 catalog 里某张牌某级的门槛；查不到返回 -1。"""
    try:
        cat = _knowledge.catalog()
    except Exception:
        return -1
    want = "MAX" if str(lv).upper() == "MAX" else str(lv)
    for key, info in cat.items():
        if not isinstance(info, dict):
            continue
        if not (key == cn or key.startswith(cn + " ")):
            continue
        raw = str(info.get("level") or "").strip()
        tier = "MAX" if raw.upper() == "MAX" else raw
        try:
            req = int(info.get("require"))
        except (TypeError, ValueError):
            continue
        if tier == want:
            return req
    return -1


def _level_by_drunk(cn: str, drunk, offset: int = 0) -> int:
    """按「当前醉意 vs 卡牌各等级门槛」推出手牌等级。

    规则（用户确认）：卡牌等级 = 当前醉意能达到的最高档；
    门槛来自 card_catalog.json 的 require；够不到最低档时算 Lv.1。
    """
    if drunk is None or not cn:
        return 0
    try:
        cat = _knowledge.catalog()
    except Exception:
        return 0
    best = 0
    for key, info in cat.items():
        if not isinstance(info, dict):
            continue
        if not (key == cn or key.startswith(cn + " ")):
            continue
        req = info.get("require")
        try:
            req = int(req)
        except (TypeError, ValueError):
            continue
        raw = str(info.get("level") or "").strip()
        lv = 4 if raw.upper() == "MAX" else (int(raw) if raw.isdigit() else 0)
        if lv and (req + offset) <= drunk:
            best = max(best, lv)
    return best or 1


@neko_plugin
class PukeyCompassPlugin(NekoPluginBase):
    """酒鬼女神军师：只读数值 + 中文建议。"""

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        try:
            self.logger = self.enable_file_logging(log_level="INFO")
        except Exception:
            self.logger = getattr(ctx, "logger", None) or logging.getLogger("pukey_compass")

        self._lock = threading.Lock()
        self._watch_stop = threading.Event()
        self._watch_thread: Optional[threading.Thread] = None
        self._watch_interval = DEFAULT_WATCH_INTERVAL
        self._hand: List[Dict[str, Any]] = []
        self._hand_key: Optional[tuple] = None
        self._last_result: Optional[Dict[str, Any]] = None
        self._last_at: float = 0.0
        self._bg_snapshot_running: bool = False
        self._bg_snapshot_error: str = ""
        self._history: List[Dict[str, Any]] = []
        self._history_limit = HISTORY_LIMIT
        self._lanlan: Optional[str] = None  # 宿主当前角色名（_ctx.lanlan_name），push_message 时用作 target_lanlan
        self._last_say_key = ""
        self._last_say_at = 0.0
        self._req_offset = 0
        self._goal_armed = True
        self._goal_asked_at = 0.0
        self._taught_rules = False  # 核心设定是否已注入过角色上下文（每进程一次）
        self._prev_board: Optional[Dict[str, Any]] = None  # 上一帧看板，用于记录一轮的数据集
        self._last_rec_key: Optional[tuple] = None  # (round, turn) 去重，防同一轮记两次

    # ── 生命周期 ──────────────────────────────────────────────
    @lifecycle(id="startup")
    async def startup(self, **_):
        self.logger.info("酒鬼女神军师启动")
        try:
            self._data_dir().mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self.logger.warning("创建数据目录失败：%s", exc)
        try:
            await asyncio.to_thread(_ocr.get_backend)
        except Exception as exc:
            self.logger.warning("OCR 后端预加载失败：%s", exc)
        if _CFG.get("auto_start_watch", True):
            try:
                await asyncio.to_thread(self._start_watch, DEFAULT_WATCH_INTERVAL)
                self.logger.info("盯盘已自动开始（每 %s 秒）", DEFAULT_WATCH_INTERVAL)
            except Exception as exc:
                self.logger.warning("自动盯盘失败：%s", exc)
        return Ok({"status": "ready"})

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        await asyncio.to_thread(self._stop_watch)
        self.logger.info("酒鬼女神军师关闭")
        return Ok({"status": "stopped"})

    # ── 路径/缓存工具 ─────────────────────────────────────────
    def _data_dir(self) -> Path:
        """插件数据目录：优先 ctx 给的 data_dir，其次 data_path()，最后插件目录。"""
        for attr in ("data_dir", "data_path"):
            value = getattr(self, attr, None)
            if value is None:
                continue
            try:
                directory = value() if callable(value) else value
            except Exception:
                continue
            if directory:
                return Path(str(directory))
        return Path(__file__).resolve().parent / "data"

    def _regions_path(self) -> Path:
        return self._data_dir() / REGIONS_FILE

    def _last_state_path(self) -> Path:
        return self._data_dir() / LAST_STATE_FILE

    def _load_regions(self) -> Dict[str, List[int]]:
        try:
            return _ocr.load_regions(self._regions_path())
        except Exception as exc:
            self.logger.warning("读取区域标定失败，使用默认值：%s", exc)
            return {key: list(value) for key, value in _ocr.DEFAULT_REGIONS.items()}

    def _write_json(self, path: Path, payload: Dict[str, Any]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self.logger.warning("写文件失败 %s：%s", path, exc)

    def _read_last_state(self) -> Dict[str, Any]:
        try:
            raw = self._last_state_path().read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _remember(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """缓存最近一次结果和最近 20 条历史，写 last_state.json。"""
        entry = {
            "at": result.get("captured_at") or _now_iso(),
            "phase": result.get("phase"),
            "summary": result.get("summary"),
            "advice": result.get("advice", []),
            "state": result.get("state", {}),
        }
        with self._lock:
            self._last_result = result
            self._last_at = time.monotonic()
            self._history.append(entry)
            if len(self._history) > self._history_limit:
                del self._history[: len(self._history) - self._history_limit]
            payload = {
                "updated_at": _now_iso(),
                # 心跳：插件还在盯盘时每次刷新都会更新；面板/入口看它判断「插件是否在运行」。
                "heartbeat_at": _now_iso(),
                "last": result,
                "history": list(self._history),
            }
        self._write_json(self._last_state_path(), payload)
        return payload

    # ── 核心：截屏 + OCR + 解析（同步，跑在线程里）────────────
    def _snapshot_sync(self) -> Dict[str, Any]:
        # 同一时刻只允许一个 OCR 在跑：盯盘线程和面板按钮的后台线程会同时调到这里，
        # 两个 RapidOCR 并发既慢又不稳（点了没反应就是这个）。
        lock = getattr(self, "_ocr_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._ocr_lock = lock
        with lock:
            return self._snapshot_sync_locked()

    def _snapshot_sync_locked(self) -> Dict[str, Any]:
        board: Dict[str, Any] | None = None
        board_error = ""
        try:
            board = _board.read_board_sync()
        except Exception as exc:  # 看板失败不影响暂停菜单那条路
            board_error = str(exc)
            self.logger.info("实时看板没读到：%s", board_error)

        hwnd = _screen.find_game_window()
        if hwnd is None:
            raise SdkError(
                "没找到游戏窗口：请先启动《酒鬼女神》，并确认窗口没有最小化、没有被完全遮挡。"
            )
        image = _screen.capture_window(hwnd)
        ocr_status = _ocr.backend_status()

        # ── 提速：看板已经为这一帧给出了结论，就不要再跑第二套整帧 + 逐区 OCR ──
        # （之前这张图先被 read_board_sync 整帧 OCR 一次，这里又 ocr_image 整帧 + read_regions
        #   几十个放大区域各一次，一帧 55 秒，掀开一杯酒根本来不及。）
        if board and (board.get("strengths") or board.get("summary") not in ("", None, "还没读到对局数值。")):
            phase = board.get("phase") or "other"
            quick_state: Dict[str, Any] = {"phase": phase}
            for key in ("coin", "level", "round", "turn"):
                if board.get(key) is not None:
                    quick_state[key] = board[key]
            width, height = image.size
            return {
                "ok": True,
                "state": quick_state,
                "summary": board.get("summary") or "",
                "advice": board.get("advice") or [],
                "phase": phase,
                "ocr": ocr_status,
                "window": {
                    "hwnd": int(hwnd),
                    "title": _screen.get_window_title(hwnd),
                    "width": int(width),
                    "height": int(height),
                },
                "captured_at": _now_iso(),
                "board": board,
                "strengths": board.get("strengths") or [],
                "reward": board.get("reward"),
                "reroll_cost": board.get("reroll_cost"),
                "dialogue": board.get("dialogue") or "",
                "goal": _board.get_goal(),
            }

        page_items = _ocr.ocr_image(image)
        page_texts = [
            str(item.get("text", "")).strip()
            for item in page_items
            if str(item.get("text", "")).strip()
        ]

        regions = self._load_regions()
        region_texts: Dict[str, str] = {}
        if ocr_status != "unavailable":
            region_texts = _ocr.read_regions(image, regions)

        state: Dict[str, Any] = _state.parse_state(region_texts) if region_texts else _state.empty_state()
        if page_texts:
            fallback = _state.parse_state(page_texts)
            for key in _state.STATE_KEYS:
                if state.get(key) is None and fallback.get(key) is not None:
                    state[key] = fallback[key]

        phase_texts: List[str] = list(page_texts) + [
            text for text in region_texts.values() if text
        ]
        phase = _state.detect_phase(phase_texts) if phase_texts else "unknown"
        state["phase"] = phase

        summary = _state.summarize(state)
        if ocr_status == "unavailable":
            summary = "OCR 不可用（RapidOCR 与 Windows OCR 都没起来），只能截到画面。"
        advice = _advice.make_advice(state)

        width, height = image.size
        result: Dict[str, Any] = {
            "ok": True,
            "state": state,
            "summary": summary,
            "advice": advice,
            "phase": phase,
            "ocr": ocr_status,
            "window": {
                "hwnd": int(hwnd),
                "title": _screen.get_window_title(hwnd),
                "width": int(width),
                "height": int(height),
            },
            "captured_at": _now_iso(),
        }
        if board is not None:
            result["board"] = board
            for key in ("coin", "level", "round"):
                if board.get(key) is not None:
                    result["state"][key] = board[key]
            if board.get("turn") is not None:
                result["state"]["turn"] = board["turn"]
            result["strengths"] = board.get("strengths") or []
            result["reward"] = board.get("reward")
            result["reroll_cost"] = board.get("reroll_cost")
            result["dialogue"] = board.get("dialogue") or ""
            has_round = bool(board.get("strengths"))
            # 只有真读到一轮（有度数）才让看板接管总结/阶段；否则保留 OCR 自己的判断，
            # 免得菜单/暂停屏被看板的 "other" 覆盖掉。
            if board.get("summary") and has_round:
                result["summary"] = board["summary"]
            if board.get("advice"):
                result["advice"] = board["advice"]
            if board.get("phase") and (has_round or board.get("phase") != "other"):
                result["phase"] = board["phase"]
        elif board_error:
            result["board_error"] = board_error
        result["goal"] = _board.get_goal()
        return result


    def _pending_payload(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "pending": True,
            "phase": "unknown",
            "summary": "正在识别当前局面…（约 2~4 秒，结果会自动出现在面板上）",
            "advice": ["稍等一下，识别好后我会念出来。"],
            "state": {},
            "board": {},
            "goal": "",
            "ocr": "",
            "window": {},
            "board_error": self._bg_snapshot_error,
        }

    def _start_bg_snapshot(self) -> None:
        if self._bg_snapshot_running:
            return
        self._bg_snapshot_running = True
        self._bg_snapshot_error = ""

        def run() -> None:
            try:
                res = self._snapshot_sync()
                self._remember(res)
                self._last_at = time.monotonic()
            except Exception as exc:  # noqa: BLE001
                self._bg_snapshot_error = str(exc)
                self.logger.warning("后台识别失败：%s", exc)
            finally:
                self._bg_snapshot_running = False

        threading.Thread(target=run, daemon=True, name="pukey-snapshot").start()

    async def _snapshot_nonblocking(self) -> Dict[str, Any]:
        """面板按钮用：有 15 秒内的缓存就直接给；没有就做「快速预检」(找窗口+截图，<0.3 秒)，
        真的有问题立刻报错；没问题就开后台 OCR，立刻返回「识别中」。OCR 永远不在请求线程里跑。"""
        if self._last_result and (time.monotonic() - self._last_at) < 15.0:
            return self._last_result
        if self._bg_snapshot_running:
            return self._last_result or self._pending_payload()
        hwnd = _screen.find_game_window()
        if hwnd is None:
            raise SdkError("没找到游戏窗口：请先启动《酒鬼女神》，并确认窗口没有最小化、没有被完全遮挡。")
        try:
            _screen.capture_window(hwnd)
        except Exception as exc:  # noqa: BLE001
            raise SdkError(str(exc))
        self._start_bg_snapshot()
        return self._pending_payload()

    async def _snapshot(self) -> Dict[str, Any]:
        # 2.5 秒内重复请求直接复用上一次结果：面板按钮不再触发第二次 OCR
        if self._last_result and (time.monotonic() - self._last_at) < 2.5:
            return self._last_result
        result = await asyncio.to_thread(self._snapshot_sync)
        self._remember(result)
        return result

    # ── 后台盯盘 ──────────────────────────────────────────────
    def _start_watch(self, interval: Any) -> float:
        try:
            value = float(interval)
        except (TypeError, ValueError):
            value = DEFAULT_WATCH_INTERVAL
        value = max(MIN_WATCH_INTERVAL, min(MAX_WATCH_INTERVAL, value))

        if self._watch_thread is not None and self._watch_thread.is_alive():
            self._watch_stop.set()
            self._watch_thread.join(timeout=3.0)

        self._watch_interval = value
        self._watch_stop = threading.Event()
        self._watch_thread = threading.Thread(
            target=self._watch_loop,
            args=(value,),
            name="pukey-compass-watch",
            daemon=True,
        )
        self._watch_thread.start()
        return value

    def _stop_watch(self) -> None:
        thread = self._watch_thread
        self._watch_stop.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        self._watch_thread = None
        self._last_say_key = ""

    def _auto_peek_needed(self, result: Dict[str, Any]) -> bool:
        b = result.get("board") or {}
        if b.get("phase") not in ("choose", "blind"):
            return False
        return b.get("femme_val") is None or b.get("you_val") is None

    def _auto_peek(self, hwnd):
        """点一下「查看状态」→ 重新采样（读到四个数）→ 点「返回」。失败/太频繁则返回 None。"""
        now = time.monotonic()
        if now - getattr(self, "_last_peek_at", 0.0) < 25.0:
            return None
        self._last_peek_at = now
        try:
            _input.set_foreground(hwnd)
            _input.click(hwnd, PEEK_BTN[0], PEEK_BTN[1])
            time.sleep(0.9)
            res = self._snapshot_sync()
            _input.click(hwnd, PEEK_BACK_BTN[0], PEEK_BACK_BTN[1])
            time.sleep(0.3)
            b = res.get("board") or {}
            self.logger.info(
                "自动查看状态：她 %s/%s 你 %s/%s",
                b.get("femme_val"), b.get("femme_cap"), b.get("you_val"), b.get("you_cap"),
            )
            return res
        except Exception as exc:
            self.logger.info("自动查看状态失败：%s", exc)
            return None

    def _watch_loop(self, interval: float) -> None:
        self.logger.info("盯盘开始（连续看屏：画面变化才识别，只读不操作）")
        try:
            _h0 = _screen.find_game_window()
            if _h0 is not None:
                _input.set_foreground(_h0)  # ③ 开局把游戏窗口置前
        except Exception:
            pass
        _last_sig = None
        _last_ocr_at = 0.0
        _FULL_REFRESH = 5.0  # 保险：就算画面没变，每 5 秒也强制整帧重读一次
        while not self._watch_stop.is_set():
            _elapsed = 0.0
            try:
                _hwnd = _screen.find_game_window()
                if _hwnd is None:
                    raise SdkError(
                        "没找到游戏窗口：请先启动《酒鬼女神》，并确认窗口没有最小化、没有被完全遮挡。"
                    )
                _sig = _stream.signature(_screen.capture_window(_hwnd))
                if (
                    _last_sig is not None
                    and not _stream.changed(_last_sig, _sig)
                    and (time.monotonic() - _last_ocr_at) < _FULL_REFRESH
                ):
                    if self._watch_stop.wait(STREAM_GAP):
                        break
                    continue
                _last_sig = _sig
                _last_ocr_at = time.monotonic()
                _t0 = time.monotonic()
                result = self._snapshot_sync()
                if AUTO_PEEK and self._auto_peek_needed(result):
                    _peeked = self._auto_peek(_hwnd)
                    if _peeked is not None:
                        result = _peeked
                _elapsed = time.monotonic() - _t0
                self._remember(result)
                self._maybe_scan_hand(result)
                self._note_card(result)
                self._maybe_ask_goal(result)
                self.logger.info("盯盘刷新(%.1fs)：%s", _elapsed, result.get("summary", ""))
                if OCR_MODE == "auto":
                    # 自适应：连续 3 帧 > 6 秒就降档到 fast；连续 3 帧 < 1.5 秒再升回 balanced
                    if _elapsed > 6.0:
                        self._slow_streak = getattr(self, "_slow_streak", 0) + 1
                        self._fast_streak = 0
                    elif _elapsed < 1.5:
                        self._fast_streak = getattr(self, "_fast_streak", 0) + 1
                        self._slow_streak = 0
                    else:
                        self._slow_streak = 0
                        self._fast_streak = 0
                    try:
                        if self._slow_streak >= 3 and _read.get_speed() != "fast":
                            _read.set_speed("fast")
                            self._slow_streak = 0
                            self.logger.info("OCR 自动降档 → fast（最近一帧 %.1f 秒）", _elapsed)
                        elif self._fast_streak >= 3 and _read.get_speed() == "fast":
                            _read.set_speed("balanced")
                            self._fast_streak = 0
                            self.logger.info("OCR 自动升档 → balanced（最近一帧 %.1f 秒）", _elapsed)
                    except Exception:
                        pass
                self._maybe_say(result)
                self._maybe_record(result)
                self._last_watch_err = ""
            except Exception as exc:
                now = time.monotonic()
                text = str(exc)
                # 游戏没开 / 窗口不在时每 5 秒一条会把日志刷爆：同一条错误只记一次，之后每 60 秒再记
                if text != getattr(self, "_last_watch_err", "") or now - getattr(self, "_last_watch_err_at", 0.0) > 60.0:
                    self.logger.warning("盯盘采样失败：%s", text)
                    self._last_watch_err = text
                    self._last_watch_err_at = now
            if self._watch_stop.wait(STREAM_GAP):
                break
        self.logger.info("盯盘停止")

    def _maybe_scan_hand(self, result: Dict[str, Any]) -> None:
        """识别手牌。

        稳健性（2026-12-15）：不只按「轮/TURN/阶段」判断，还把 你的醉意、规则、
        选中牌 一起算进签名——重置一饮/混沌诡计/出牌 这些会让手牌在同一个 TURN 里
        变掉，签名一变就重扫。扫不到（被面板挡住/动画中）不覆盖上一份。
        """
        if _cards is None or not _cards.available():  # 宿主缺依赖/缺卡面素材时关闭
            return
        board = result.get("board") or {}
        phase = board.get("phase")
        if phase not in ("choose", "playing", "blind"):
            return
        card = board.get("card") or {}
        key = (
            board.get("round"), board.get("turn"), phase,
            board.get("you_val"), tuple(board.get("rules") or []),
            str(card.get("name") or ""),
        )
        if key == self._hand_key:
            return
        # 失败了别每帧都扫（一次 ~4 秒，会把盯盘拖慢）：隔 12 秒再试
        now = time.monotonic()
        if now - getattr(self, "_hand_try_at", 0.0) < 12.0:
            return
        self._hand_try_at = now
        try:
            hand = _cards.detect_hand_screen() or []
        except Exception as exc:
            self.logger.warning("手牌识别失败：%s", exc)
            return
        if not hand:
            # 扫不到（被详情面板挡住/过场中）：保留上一份，下一帧再试
            return
        # 只把「可用」的牌交给推演（暗卡=用不了，不写进 _board._HAND）
        names = [h.get("cn") for h in hand if not h.get("dim")]
        changed = names != [h.get("cn") for h in (self._hand or []) if not h.get("dim")]
        self._hand = hand
        self._hand_key = key
        try:
            drunk = board.get("you_val")
            levels = {n: _level_by_drunk(n, drunk, self._req_offset) for n in names}
            _board.set_hand(names, levels)
        except Exception:
            pass
        if changed:
            self.logger.info("手牌识别：%s", names)

    def _note_card(self, result: Dict[str, Any]) -> None:
        """从「卡牌详情面板」学门槛偏移。

        面板显示 0 而 catalog 是 1~3 时，多半是被 -3 之类打折后截断到 0，
        这时按 -3 记（受祝福之魂的固定值）；其它情况按实测差记。
        """
        card = (result.get("board") or {}).get("card") or {}
        name, lv, req = card.get("name"), card.get("level"), card.get("require")
        if not name or lv is None or req is None:
            return
        base = _catalog_require(name, lv)
        if base < 0:
            return
        if int(req) == 0 and base <= 3:
            self._req_offset = -3
            return
        offset = int(req) - base
        if -10 <= offset <= 0:
            self._req_offset = offset

    def _maybe_ask_goal(self, result: Dict[str, Any]) -> None:
        """开新局时弹一次目标选择窗（普通/超醉），不经过聊天。"""
        board = result.get("board") or {}
        turn = board.get("turn")
        if turn is None:
            return
        try:
            turn_i = int(turn)
        except (TypeError, ValueError):
            return
        # 局中（turn 变大）后重新武装，下一局开局再问
        if turn_i > 3:
            self._goal_armed = True
            return
        if not self._goal_armed:
            return
        now = time.time()
        if now - self._goal_asked_at < 300:
            return
        self._goal_armed = False
        self._goal_asked_at = now
        self._spawn_goal_asker()

    def _spawn_goal_asker(self) -> None:
        # 新的一局：门槛打折（-3 之类）重新学
        self._req_offset = 0
        script = Path(__file__).resolve().parent / "ask_goal.ps1"
        if not script.exists():
            return
        try:
            subprocess.Popen(
                [
                    "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-WindowStyle", "Hidden", "-File", str(script),
                ],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.logger.info("开局目标选择窗已弹出（普通/超醉，10 秒默认普通）")
        except Exception as exc:
            self.logger.warning("开局目标选择窗启动失败：%s", exc)

    # ── 播报 / 设定注入：push_message 给宿主当前角色 ─────────
    def _push_text(
        self,
        text: str,
        *,
        behavior: str = "respond",
        prefix: str = "【酒鬼女神军师·实况】",
        hint: str = "请用一句话向主人播报（别展开、别提插件、别自己加戏）。",
        event_type: str = "pukey_compass.report",
    ) -> bool:
        """往当前角色上下文里推一段文字：respond=让她开口，read=只让她知道。"""
        if not text:
            return False
        try:
            result = self.push_message(
                parts=[{"type": "text", "text": f"{prefix}{text}{hint}"}],
                visibility=[],
                ai_behavior=behavior,
                source="pukey_compass",
                priority=5,
                target_lanlan=self._lanlan,
                metadata={"event_type": event_type},
            )
        except Exception as exc:
            self.logger.warning("推送失败：%s", exc)
            return False
        if isinstance(result, Mapping):
            # 宿主新版回执是 {"submitted": True}，旧版是 {"ok": True}——两种都算成功
            ok = bool(result.get("ok")) or bool(result.get("submitted"))
            if not ok:
                self.logger.info("推送未投递：%s", result.get("reason") or result)
            return ok
        ok = bool(getattr(result, "ok", False))
        if not ok:
            self.logger.info("推送未投递：%s", getattr(result, "reason", "") or result)
        return ok

    def _push_say(self, text: str) -> bool:
        """把一条实况塞给当前角色，让她主动开口（不是等她来问）。"""
        return self._push_text(text)

    def _teach_rules(self) -> bool:
        """把核心设定作为「读」消息注进角色上下文（每进程只注一次，不打扰聊天）。"""
        if self._taught_rules:
            return False
        text = _knowledge.compact_rules()
        if not text:
            return False
        ok = self._push_text(
            "\n" + text,
            behavior="read",
            prefix="【酒鬼女神 设定卡·记住就行，不用播报】",
            hint="",
            event_type="pukey_compass.knowledge",
        )
        if ok:
            self._taught_rules = True
        return ok

    def _brief(self, board: Dict[str, Any]) -> str:
        """给角色看的「当前局面 + 怎么应对」：现状一句 + 数值 + 前几条建议。"""
        lines: List[str] = []
        say = str(board.get("say") or "").strip()
        if say:
            lines.append(say)
        femme = board.get("femme") or {}
        you = board.get("you") or {}
        if femme.get("score") is not None:
            lines.append(
                f"当前数值：她 {femme.get('score')}/{femme.get('meter')}，"
                f"你 {you.get('score')}/{you.get('meter')}"
            )
        if self._hand:
            names = []
            drunk = you.get("score")
            for item in self._hand[:7]:
                name = item.get("cn") or item.get("name")
                lv = _level_by_drunk(name, drunk, self._req_offset)  # 玫瑰数不稳定，直接按醉意反推
                tag = "（不可用）" if item.get("dim") else ""
                names.append((f"{name}Lv{lv}" if lv else str(name)) + tag)
            lines.append("手牌：" + "、".join(names))
        advice = [str(item).strip() for item in (board.get("advice") or []) if str(item).strip()]
        if advice:
            lines.append("怎么应对：" + "；".join(advice[:3]))
        return "\n".join(lines)

    def _maybe_record(self, result: Dict[str, Any]) -> None:
        """一轮结束（我的醉意变了）就记一条数据集：状态→选择→结果。"""
        try:
            board = (result or {}).get("board") or {}
            prev = self._prev_board or {}
            if board.get("you_val") is not None:
                self._prev_board = board
            if not board or board.get("you_val") is None:
                return
            if not board.get("strengths"):
                return
            # 两个触发：① 我的醉意变了；② 从选杯阶段进到结算阶段（恶魔之肝这类「数值没变」也能记）
            changed = prev.get("you_val") is not None and prev.get("you_val") != board.get("you_val")
            left_choose = str(prev.get("phase") or "") in ("choose", "blind", "cards") and str(board.get("phase") or "") in (
                "playing", "result", "other", "status"
            )
            if not (changed or left_choose):
                return
            key = (board.get("round"), board.get("turn"))
            if key == self._last_rec_key and key != (None, None):
                return
            self._last_rec_key = key
            rec = _dataset.append(
                Path(self._data_dir()),
                prev,
                board,
                goal=str((result or {}).get("goal") or ""),
                advice=str((result or {}).get("say") or board.get("say") or ""),
            )
            if rec is not None:
                pass
        except Exception:
            if self.logger:
                self.logger.debug("dataset record failed", exc_info=True)

    def _maybe_say(self, result: Dict[str, Any]) -> None:
        """状态一变就播一句（现状+应对）；同一状态不重复，两次至少隔 REPORT_COOLDOWN 秒。"""
        board = result.get("board") or {}
        text = self._brief(board)
        phase = str(board.get("phase") or result.get("phase") or "")
        if not text or phase not in ("choose", "blind", "status", "playing", "other"):
            return
        key = f"{phase}|{text}"
        now = time.monotonic()
        if key == self._last_say_key or (now - self._last_say_at) < ADVICE_INTERVAL:
            return
        self._last_say_key = key
        self._last_say_at = now
        self._push_text(text)

    # ── Hosted UI ────────────────────────────────────────────
    def _ui_payload(self) -> Dict[str, Any]:
        """给面板的数据（只读缓存，不现截图）。"""
        board: Dict[str, Any] = {}
        heartbeat_at = ""
        try:
            last = self._last_result or {}
            board = last.get("board") or {}
            cached = Path(self._data_dir()) / "last_state.json"
            if cached.exists():
                data = json.loads(cached.read_text(encoding="utf-8"))
                heartbeat_at = str(data.get("heartbeat_at") or data.get("updated_at") or "")
                if not board:
                    board = data.get("board") or data or {}
        except Exception:
            board = {}
        # 心跳：last_state.json 的 heartbeat_at 离现在多久。超过 180 秒没刷新 → 插件很可能没在跑。
        heartbeat_age: Optional[int] = None
        stale = False
        if heartbeat_at:
            try:
                hb_dt = datetime.fromisoformat(heartbeat_at)
                if hb_dt.tzinfo is None:
                    hb_dt = hb_dt.replace(tzinfo=timezone.utc)
                heartbeat_age = int(max(0.0, (datetime.now(timezone.utc) - hb_dt).total_seconds()))
                stale = heartbeat_age > 180
            except Exception:
                heartbeat_age = None
                stale = False

        femme = board.get("femme_val")
        femme_cap = board.get("femme_cap")
        overkill = None
        gap = None
        try:
            if femme is not None and femme_cap is not None:
                overkill = int(femme_cap) + 10
                gap = max(0, overkill - int(femme))
        except (TypeError, ValueError):
            pass
        hand: List[Dict[str, Any]] = []
        for item in board.get("hand") or []:
            if isinstance(item, dict):
                hand.append(
                    {
                        "name": item.get("name") or "",
                        "level": item.get("level") or "",
                        "req": item.get("require"),
                        "dim": bool(item.get("dim")),
                    }
                )
        ds: Dict[str, Any] = {}
        try:
            ds = _dataset.summary(Path(self._data_dir()))
        except Exception:
            ds = {"count": 0}
        running = bool(self._watch_thread and self._watch_thread.is_alive())
        rule_names = list(board.get("rules") or [])
        rule_text = ""
        if rule_names:
            try:
                rule_text = _rules.note_line(rule_names)
            except Exception:
                rule_text = "规则：" + "、".join(str(x) for x in rule_names)
        return {
            "ok": True,
            "running": running,
            "goal": _board.get_goal(),
            "phase": board.get("phase") or "",
            "femme": femme,
            "femme_cap": femme_cap,
            "you": board.get("you_val"),
            "you_cap": board.get("you_cap"),
            "overkill": overkill,
            "gap": gap,
            "cups": (board.get("cups") or [])[:3],
            "hand": hand,
            "rules": rule_text or None,
            "advice": ((self._last_result or {}).get("advice") or [])[:4],
            "summary": (self._last_result or {}).get("summary") or "",
            "dataset": ds,
            "hud_source": board.get("hud_source") or "",
            "hud_cache_at": board.get("hud_cache_at") or "",
            "hud_needs_check": bool(board.get("hud_needs_check")),
            "ocr_mode": _read.get_speed() if OCR_MODE == "auto" else OCR_MODE,
            "ocr_mode_set": OCR_MODE,
            "auto_peek": bool(AUTO_PEEK),
            "advice_interval": ADVICE_INTERVAL,
            "updated": int(time.time()),
            "heartbeat_at": heartbeat_at or None,
            "heartbeat_age": heartbeat_age,
            "stale": stale,
        }

    @ui.context(id="dashboard", title="酒鬼女神军师")
    async def dashboard_context(self):
        return self._ui_payload()

    # ── 入口：snapshot ───────────────────────────────────────
    @ui.action(id="snapshot", label="看当前局面", tone="primary", group="runtime", order=10, refresh_context=True)
    @plugin_entry(
        id="snapshot",
        name="看当前局面",
        description="截取游戏画面并读出当前数值，返回中文总结",
        timeout=60.0,
    )
    async def snapshot(self, **_):
        try:
            return Ok(await self._snapshot_nonblocking())
        except Exception as exc:
            self.logger.warning("snapshot 失败：%s", exc)
            return Err(SdkError(f"看局面失败：{exc}"))
        except Exception as exc:  # 找不到窗口 / 截图失败 / OCR 炸了
            self.logger.warning("snapshot 失败：%s", exc)
            return Err(SdkError(f"看局面失败：{exc}"))

    # ── 入口：advice ─────────────────────────────────────────
    @ui.action(id="advice", label="给点建议", tone="info", group="runtime", order=11, refresh_context=True)
    @plugin_entry(
        id="advice",
        name="给点建议",
        description="只返回文字建议（内部重新截一次画面）",
        timeout=60.0,
    )
    async def advice(self, **_):
        try:
            result = await self._snapshot_nonblocking()
            return Ok(
                {
                    "ok": True,
                    "advice": result.get("advice", []),
                    "summary": result.get("summary", ""),
                    "phase": result.get("phase", "unknown"),
                }
            )
        except Exception as exc:
            self.logger.warning("advice 失败：%s", exc)
            return Err(SdkError(f"给建议失败：{exc}"))

    # ── 入口：start_watch / stop_watch ───────────────────────
    @ui.action(id="start_watch", label="开始盯盘", tone="success", group="runtime", order=20, refresh_context=True)
    @plugin_entry(
        id="start_watch",
        name="开始盯盘",
        description="每 N 秒自动截屏读一次（默认 5 秒），只读不操作",
        timeout=15.0,
        input_schema={"type": "object", "properties": {"interval": {"type": "number", "default": 5, "minimum": 1, "maximum": 60}}},
    )
    async def start_watch(self, interval: float = DEFAULT_WATCH_INTERVAL, **_):
        try:
            self._lanlan = _lanlan_from_kwargs(_) or self._lanlan
            if self._teach_rules():
                self.logger.info("核心设定已注入角色上下文")
            actual = await asyncio.to_thread(self._start_watch, interval)
            return Ok({"ok": True, "watching": True, "interval": actual})
        except Exception as exc:
            self.logger.warning("start_watch 失败：%s", exc)
            return Err(SdkError(f"开始盯盘失败：{exc}"))

    @ui.action(id="stop_watch", label="停止盯盘", tone="warning", group="runtime", order=21, refresh_context=True)
    @plugin_entry(
        id="stop_watch",
        name="停止盯盘",
        description="停止后台自动采样",
        timeout=15.0,
    )
    async def stop_watch(self, **_):
        try:
            await asyncio.to_thread(self._stop_watch)
            return Ok({"ok": True, "watching": False})
        except Exception as exc:
            self.logger.warning("stop_watch 失败：%s", exc)
            return Err(SdkError(f"停止盯盘失败：{exc}"))

    # ── 入口：set_goal / get_goal ────────────────────────────
    @ui.action(id="set_goal", label="切换目标", tone="primary", group="runtime", order=30, refresh_context=True)
    @plugin_entry(
        id="set_goal",
        name="设置目标",
        description="这局要「普通」赢还是「超醉」（她醉意 ≥ 上限+10）：提前告诉军师",
        timeout=15.0,
        input_schema={"type": "object", "properties": {"mode": {"type": "string", "enum": ["普通", "超醉"], "default": "普通"}}},
    )
    async def set_goal(self, mode: str = "", **_):
        try:
            value = await asyncio.to_thread(_board.set_goal, mode)
            self.logger.info("目标切换为：%s", value)
            return Ok({"ok": True, "goal": value})
        except Exception as exc:
            self.logger.warning("set_goal 失败：%s", exc)
            return Err(SdkError(f"设置目标失败：{exc}"))

    @plugin_entry(
        id="get_goal",
        name="查看目标",
        description="返回当前目标（普通/超醉）",
        timeout=15.0,
    )
    async def get_goal(self, **_):
        return Ok({"ok": True, "goal": _board.get_goal()})

    @plugin_entry(
        id="set_ocr_mode",
        name="设置 OCR 档位",
        description="切换 OCR 速度档位：balanced（均衡，默认）/ fast（极速）/ auto（自动升降档）",
        timeout=15.0,
        input_schema={"type": "object", "properties": {"mode": {"type": "string", "enum": ["balanced", "fast", "auto"], "default": "balanced"}}},
    )
    async def set_ocr_mode(self, mode: str = "", **_):
        global OCR_MODE
        value = str(mode or "").strip().lower()
        if value not in ("balanced", "fast", "auto"):
            return Err(SdkError("OCR 档位只能是 balanced / fast / auto"))
        OCR_MODE = value
        try:
            _read.set_speed("fast" if value == "fast" else "balanced")
        except Exception:
            pass
        try:
            OCR_MODE_FILE.write_text(value, encoding="utf-8")
        except Exception as exc:
            self.logger.warning("保存 ocr_mode 失败：%s", exc)
        self.logger.info("OCR 档位切换为：%s", value)
        return Ok({"ok": True, "mode": value})

    @plugin_entry(
        id="apply_pick",
        name="一键按建议选杯",
        description="按当前建议的那杯，往游戏窗口发 ←/→ 高亮 + Enter 确认（半自动：你要先到「选吧」那一屏）",
        timeout=30.0,
    )
    async def apply_pick(self, **_):
        try:
            hwnd = _screen.find_game_window()
            if hwnd is None:
                return Err(SdkError("没找到游戏窗口"))
            res = await asyncio.to_thread(self._snapshot_sync)
            board = res.get("board") or {}
            if board.get("phase") != "blind":
                return Err(SdkError("现在不是选杯（选吧）界面——先点「对决」进到「选吧」那一屏再点我。"))
            try:
                from types import SimpleNamespace
            except Exception:
                SimpleNamespace = None
            st = SimpleNamespace(
                strengths=board.get("strengths") or [],
                you_score=board.get("you_val"), you_meter=board.get("you_cap"),
                femme_score=board.get("femme_val"), femme_meter=board.get("femme_cap"),
                phase=board.get("phase"), rules=board.get("rules") or [],
            )
            idx = _board.recommended_pick(st)
            if idx is None:
                return Err(SdkError("这张推不出建议（四数/三杯没读全），先回面板看「看当前局面」。"))
            keys = []
            if idx == 0:
                keys = ["LEFT"]
            elif idx == 1:
                keys = ["RIGHT"]
            else:
                keys = ["RIGHT", "RIGHT", "LEFT"]
            _input.set_foreground(hwnd)
            for k in keys:
                _input.key(hwnd, k)
                time.sleep(0.18)
            time.sleep(0.2)
            _input.key(hwnd, "ENTER")
            pos = ("左", "中", "右")[idx]
            self.logger.info("一键按建议选杯：%s（keys=%s）", pos, keys + ["ENTER"])
            return Ok({"ok": True, "pick": pos, "index": idx, "keys": keys + ["ENTER"]})
        except Exception as exc:
            self.logger.warning("apply_pick 失败：%s", exc)
            return Err(SdkError(f"一键选杯失败：{exc}"))

    @plugin_entry(
        id="set_auto_peek",
        name="自动查看状态 开/关",
        description="开启后：选杯屏读不到当前醉意时，自动点一下「查看状态」读完四数再点「返回」",
        timeout=15.0,
        input_schema={"type": "object", "properties": {"on": {"type": "boolean", "default": True}}},
    )
    async def set_auto_peek(self, on: bool = True, **_):
        global AUTO_PEEK
        AUTO_PEEK = bool(on)
        try:
            AUTO_PEEK_FILE.write_text("on" if AUTO_PEEK else "off", encoding="utf-8")
        except Exception as exc:
            self.logger.warning("保存 auto_peek 失败：%s", exc)
        self.logger.info("自动查看状态：%s", "开" if AUTO_PEEK else "关")
        return Ok({"ok": True, "auto_peek": AUTO_PEEK})

    @plugin_entry(
        id="teach_rules",
        name="让角色记住规则",
        description="把《酒鬼女神》核心设定作为「读」消息注入当前角色上下文（每个进程只注一次）",
        timeout=15.0,
    )
    async def teach_rules(self, **_):
        try:
            already = self._taught_rules
            ok = self._teach_rules()
            return Ok({"ok": True, "taught": ok, "already": already and not ok})
        except Exception as exc:
            self.logger.warning("teach_rules 失败：%s", exc)
            return Err(SdkError(f"注入设定失败：{exc}"))

    # ── 入口：card_info / rule_info ──────────────────────────
    @plugin_entry(
        id="card_info",
        name="查卡牌",
        description="按名字/等级查卡牌图鉴（不填名字 = 全部）：效果、醉酒度门槛、是否解锁",
        timeout=15.0,
        input_schema={"type": "object", "properties": {"q": {"type": "string", "default": ""}}},
    )
    async def card_info(self, name: str = "", **_):
        try:
            query = str(name or _arg(_, "name") or "").strip()
            entries = await asyncio.to_thread(_knowledge.find_cards, query)
            if not entries:
                return Ok(
                    {
                        "ok": True,
                        "query": query,
                        "count": 0,
                        "cards": [],
                        "text": f"没查到「{query}」这张卡；不填名字可以看全部卡。",
                    }
                )
            cards = [
                {
                    "name": entry.get("name"),
                    "level": _knowledge.level_of(entry),
                    "require": entry.get("require"),
                    "desc": entry.get("desc"),
                    "note": entry.get("note"),
                    "locked": bool(entry.get("lockedHigher")),
                }
                for entry in entries
            ]
            return Ok(
                {
                    "ok": True,
                    "query": query,
                    "count": len(cards),
                    "cards": cards,
                    "text": _knowledge.card_text(entries),
                }
            )
        except Exception as exc:
            self.logger.warning("card_info 失败：%s", exc)
            return Err(SdkError(f"查卡牌失败：{exc}"))

    @ui.action(id="dataset", label="数据集", tone="info", group="diagnostics", order=40, refresh_context=False)
    @plugin_entry(
        id="dataset",
        name="数据集",
        description="看数据集概况（每轮 状态→选择→结果，data/dataset.jsonl）",
        timeout=15.0,
    )
    async def dataset_info(self, **_):
        try:
            info = await asyncio.to_thread(_dataset.summary, Path(self._data_dir()))
            return Ok({"ok": True, **info})
        except Exception as exc:
            return Err(SdkError(f"读取数据集失败：{exc}"))

    @plugin_entry(
        id="rule_info",
        name="查规则",
        description="问一条游戏规则（如「超醉」「钥匙」「卡牌阈值」），返回知识库里的答案",
        timeout=15.0,
        input_schema={"type": "object", "properties": {"q": {"type": "string", "default": ""}}},
    )
    async def rule_info(self, q: str = "", **_):
        try:
            query = str(q or _arg(_, "q") or "").strip()
            hits = await asyncio.to_thread(_knowledge.search_rules, query)
            if not hits:
                try:
                    blocks = await asyncio.to_thread(_knowledge.search_guide, query)
                    if blocks:
                        return Ok({"ok": True, "found": True, "source": "guide", "text": _knowledge.guide_text(blocks)})
                except Exception:
                    pass
                try:
                    off = await asyncio.to_thread(_knowledge.search_official, query)
                    if off:
                        return Ok({"ok": True, "found": True, "source": "official", "text": _knowledge.official_text(off)})
                except Exception:
                    pass
                titles = "、".join(
                    str(rule.get("title") or "") for rule in _knowledge.search_rules("")
                )
                return Ok(
                    {
                        "ok": True,
                        "query": query,
                        "count": 0,
                        "rules": [],
                        "text": f"没搜到「{query}」。能查的规则有：{titles}",
                    }
                )
            return Ok(
                {
                    "ok": True,
                    "query": query,
                    "count": len(hits),
                    "rules": [
                        {"title": rule.get("title"), "text": rule.get("text")}
                        for rule in hits
                    ],
                    "text": _knowledge.rule_text(hits),
                }
            )
        except Exception as exc:
            self.logger.warning("rule_info 失败：%s", exc)
            return Err(SdkError(f"查规则失败：{exc}"))

    # ── 入口：export_logs ────────────────────────────────────
    @ui.action(id="export_logs", label="导出日志", tone="info", group="diagnostics", order=41, refresh_context=False)
    @plugin_entry(
        id="export_logs",
        name="导出日志",
        description="把运行环境、插件数据、宿主日志、最近对局截图打成一个 zip，出问题时发给我分析",
        timeout=120.0,
    )
    async def export_logs(self, **_):
        try:
            info = await asyncio.to_thread(
                _diag.export_zip,
                self._data_dir(),
                Path(__file__).resolve().parent,
                self.logger,
            )
            return Ok({"ok": True, **info})
        except Exception as exc:
            self.logger.warning("导出日志失败：%s", exc)
            return Err(SdkError(f"导出日志失败：{exc}"))

    # ── 入口：ui_state ───────────────────────────────────────
    @plugin_entry(
        id="ui_state",
        name="当前状态",
        description="给面板/聊天读缓存的状态（data/last_state.json）",
        timeout=15.0,
    )
    async def ui_state(self, **_):
        data = self._read_last_state()
        watching = bool(self._watch_thread is not None and self._watch_thread.is_alive())
        return Ok(
            {
                "ok": True,
                "watching": watching,
                "interval": self._watch_interval,
                "updated_at": data.get("updated_at"),
                "last_state": data.get("last"),
                "history": data.get("history", []),
                "regions": self._load_regions(),
            }
        )

    # ── 入口：set_regions / get_regions ──────────────────────
    @plugin_entry(
        id="set_regions",
        name="标定区域",
        description="设置数值区域（基于 3200x2000），可整体传 regions 或按字段传 coin/level/...",
        timeout=15.0,
    )
    async def set_regions(self, regions=None, **_):
        updates: Dict[str, Any] = {}
        if isinstance(regions, dict):
            updates.update(regions)
        payload_regions = _.get("regions") if isinstance(_, dict) else None
        if isinstance(payload_regions, dict):
            updates.update(payload_regions)
        if isinstance(_, dict):
            for key in _ocr.REGION_KEYS:
                if key in _:
                    updates[key] = _[key]

        if not updates:
            return Err(
                SdkError(
                    "没有收到区域。请传 regions={\"coin\":[x,y,w,h],...}，"
                    "或按字段传 coin=[x,y,w,h] 等。"
                )
            )

        cleaned: Dict[str, List[int]] = {}
        for key, value in updates.items():
            if key not in _ocr.REGION_KEYS:
                return Err(
                    SdkError(
                        f"未知区域字段 {key!r}；可用字段：{', '.join(_ocr.REGION_KEYS)}"
                    )
                )
            rect = _ocr.normalize_rect(value)
            if rect is None:
                return Err(
                    SdkError(f"区域 {key} 格式不对，应为 [x, y, w, h] 四个整数且宽高大于 0")
                )
            cleaned[str(key)] = rect

        merged = self._load_regions()
        merged.update(cleaned)
        try:
            _ocr.save_regions(self._regions_path(), merged)
        except OSError as exc:
            return Err(SdkError(f"写区域配置失败：{exc}"))
        return Ok({"ok": True, "regions": merged, "updated": sorted(cleaned.keys())})

    @plugin_entry(
        id="get_regions",
        name="查看区域",
        description="返回当前标定区域（含默认值，基于 3200x2000）",
        timeout=15.0,
    )
    async def get_regions(self, **_):
        return Ok(
            {
                "ok": True,
                "base": [_ocr.BASE_WIDTH, _ocr.BASE_HEIGHT],
                "regions": self._load_regions(),
                "default": {key: list(value) for key, value in _ocr.DEFAULT_REGIONS.items()},
            }
        )
