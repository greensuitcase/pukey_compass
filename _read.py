"""读屏：抓游戏窗口 -> 按区域 OCR -> 归一化成对局状态。

数字识别有两套：
1) Windows OCR：普通字体（硬币、HUD、挑战加成）能读；
2) 花体字（瓶头酒劲）：整行二值化后放大 2 倍再 OCR，阈值要多试几个取最像的；
硬币里的 8 会被 OCR 读成 6，用字形模板库校正。
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageGrab, ImageOps

try:  # 插件包里作为相对导入（入口 plugin.plugins.pukey_compass）
    from . import _rules
    from ._glyphs import GlyphLibrary, coin_mask, normalize_glyph, split_glyph_columns
    from ._regions import BASE_SIZE, REGIONS
except ImportError:  # 顶层模块/调试脚本
    import _rules
    from _glyphs import GlyphLibrary, coin_mask, normalize_glyph, split_glyph_columns
    from _regions import BASE_SIZE, REGIONS

# 左上角「梵诡」规则栏（3200x2000 坐标）：名称两块粉条
RULE_ZONE = (500, 470, 500, 320)

GAME_TITLE = "酒鬼女神"


# ---------- 窗口 ----------
def set_dpi_aware() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def find_game_window() -> tuple[int, str]:
    """返回 (hwnd, 标题)；找不到时 hwnd=0。"""
    user32 = ctypes.windll.user32
    hits: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _lparam):  # noqa: ANN001
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0 or not user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if GAME_TITLE in buf.value:
            hits.append((int(hwnd), buf.value.strip()))
        return True

    user32.EnumWindows(cb, 0)
    if not hits:
        return 0, ""
    return hits[0]


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    import ctypes.wintypes as wt

    rect = wt.RECT()
    ctypes.windll.user32.GetWindowRect(int(hwnd), ctypes.byref(rect))
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def capture_game() -> tuple[Image.Image, tuple[int, int, int, int], str]:
    """截游戏窗口，返回 (截图, 窗口矩形, 错误信息)。"""
    set_dpi_aware()
    hwnd, _title = find_game_window()
    if not hwnd:
        return Image.new("RGB", (10, 10)), (0, 0, 0, 0), "没找到游戏窗口（游戏没开？）"
    rect = window_rect(hwnd)
    if rect[2] - rect[0] < 100 or rect[3] - rect[1] < 100:
        return Image.new("RGB", (10, 10)), rect, f"游戏窗口大小不对：{rect}"
    try:
        shot = ImageGrab.grab(bbox=rect, all_screens=True)
    except Exception as exc:
        return Image.new("RGB", (10, 10)), rect, f"截屏失败：{exc}"
    return shot, rect, ""


def scale_regions(size: tuple[int, int]) -> dict[str, tuple[int, int, int, int]]:
    sx = size[0] / BASE_SIZE[0]
    sy = size[1] / BASE_SIZE[1]
    return {
        key: (round(x * sx), round(y * sy), round(w * sx), round(h * sy))
        for key, (x, y, w, h) in REGIONS.items()
    }


def crop_region(shot: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    x, y, w, h = box
    return shot.crop((x, y, x + w, y + h))


# ---------- OCR 预处理 ----------
def prep_glow_line(img: Image.Image, thresh: int = 170, scale: int = 2) -> Image.Image:
    """花体字（瓶头酒劲）：亮字阈值化后放大，整行送 OCR。"""
    gray = np.asarray(img.convert("L")).astype(np.int16)
    binary = (gray > thresh).astype(np.uint8) * 255
    out = Image.fromarray(binary)
    out = out.resize((out.width * scale, out.height * scale), Image.LANCZOS)
    return ImageOps.expand(out, border=40, fill=255)


def find_pink_box(shot: Image.Image, area: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """在给定区域里找粉色按钮的外框，返回绝对坐标 (x,y,w,h)。"""
    x, y, w, h = area
    crop = np.asarray(shot.crop((x, y, x + w, y + h)).convert("RGB")).astype(np.int16)
    r, g, b = crop[..., 0], crop[..., 1], crop[..., 2]
    pink = (r > 200) & (g < 80) & (b > 45) & (b < 160) & (r - b > 60)
    rows = np.nonzero(pink.sum(axis=1) > 50)[0]
    if len(rows) == 0:
        return None
    top, bottom = int(rows.min()), int(rows.max()) + 1
    middle = pink[(top + bottom) // 2]
    cols = np.nonzero(middle)[0]
    if len(cols) == 0:
        return None
    left, right = int(cols.min()), int(cols.max()) + 1
    return (x + left, y + top, right - left, bottom - top)


def prep_on_pink_line(img: Image.Image, scale: int = 3) -> Image.Image:
    """粉底黑字（「更改」按钮下的重掷费用）：抠出深色字，做成白底黑字。"""
    arr = np.asarray(img.convert("RGB")).astype(np.int16)
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    dark = (r < 110) & (g < 110) & (b < 110)
    out = np.where(dark, 0, 255).astype(np.uint8)
    img2 = Image.fromarray(out)
    img2 = img2.resize((img2.width * scale, img2.height * scale), Image.LANCZOS)
    return ImageOps.expand(img2, border=40, fill=255)


def prep_plain_line(img: Image.Image, scale: int = 2, invert: bool = False) -> Image.Image:
    gray = img.convert("L")
    if invert:
        gray = ImageOps.invert(gray)
    gray = gray.resize((gray.width * scale, gray.height * scale), Image.LANCZOS)
    return ImageOps.expand(gray, border=30, fill=0 if invert else 255)


def squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def digits_of(text: str) -> list[int]:
    return [int(d) for d in re.findall(r"\d", squash(text))]


def first_int(text: str) -> int | None:
    match = re.search(r"\d+", squash(text))
    return int(match.group()) if match else None


# ---------- 状态 ----------
logger = logging.getLogger(__name__)


@dataclass


class GameState:
    coin: int | None = None
    strengths: list[int] = field(default_factory=list)
    femme_score: int | None = None
    you_score: int | None = None
    femme_meter: int | None = None
    you_meter: int | None = None
    base_points: int | None = None
    same_bonus: float | None = None
    special: int | None = None
    reward: int | None = None
    reroll_cost: int | None = None
    level: int | None = None
    round: int | None = None
    turn: int | None = None
    dialogue: str = ""
    phase: str = "unknown"
    card: dict = field(default_factory=dict)
    cups: list = field(default_factory=list)
    rules: list = field(default_factory=list)
    reads: dict[str, str] = field(default_factory=dict)

    def summary(self) -> str:
        bits = []
        if self.level is not None and self.round is not None:
            bits.append(f"等级{self.level}·轮{self.round}")
        if self.turn is not None:
            bits.append(f"TURN {self.turn}")
        if self.coin is not None:
            bits.append(f"硬币{self.coin}/999")
        if self.strengths:
            bits.append("三瓶酒劲 " + "/".join(str(s) for s in self.strengths))
        if self.femme_score is not None and self.you_score is not None:
            bits.append(f"醉意 她{self.femme_score}/我{self.you_score}")
        if self.femme_meter is not None and self.you_meter is not None:
            bits.append(f"上限 她{self.femme_meter}/我{self.you_meter}")
        if self.reward is not None:
            bits.append(f"这杯+{self.reward}硬币")
        if self.reroll_cost is not None and self.reroll_cost > 0:
            bits.append(f"「更改」{self.reroll_cost}")
        if self.rules:
            bits.append("梵诡：" + "/".join(str(r) for r in self.rules))
        return " · ".join(bits) if bits else "还没读到对局数据"


async def ocr_text_of(engine, img: Image.Image) -> str:
    """把 PIL 图送 OCR 拿一行文本（支持 _ocr 后端与 winsdk 引擎）。"""
    if hasattr(engine, "read"):
        import asyncio as _asyncio

        words = await _asyncio.to_thread(engine.read, img)
        return " ".join(str(w.get("text") or "").strip() for w in words if str(w.get("text") or "").strip())
    from winsdk.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winsdk.windows.storage.streams import DataWriter

    rgba = img.convert("RGBA")
    w, h = rgba.size
    r, g, b, a = rgba.split()
    bgra = Image.merge("RGBA", (b, g, r, a))
    writer = DataWriter()
    writer.write_bytes(bgra.tobytes())
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, w, h, BitmapAlphaMode.PREMULTIPLIED
    )
    result = await engine.recognize_async(bitmap)
    return " ".join(line.text for line in result.lines)


async def ocr_lines_of(engine, img: Image.Image) -> list[str]:
    """把 PIL 图送 OCR，按行返回（卡片说明需要分行）。"""
    if hasattr(engine, "read"):
        import asyncio as _asyncio

        words = await _asyncio.to_thread(engine.read, img)
        if not words:
            return []
        # 后端只给词框：按 y 聚成行
        rows: list[list[dict]] = []
        for w in sorted(words, key=lambda d: (d.get("y", 0), d.get("x", 0))):
            if rows and abs(w.get("y", 0) - rows[-1][0].get("y", 0)) <= max(8, int(w.get("h", 10) * 0.6)):
                rows[-1].append(w)
            else:
                rows.append([w])
        return [" ".join(str(x.get("text") or "").strip() for x in sorted(r, key=lambda d: d.get("x", 0))) for r in rows]
    from winsdk.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winsdk.windows.storage.streams import DataWriter

    rgba = img.convert("RGBA")
    w, h = rgba.size
    r, g, b, a = rgba.split()
    bgra = Image.merge("RGBA", (b, g, r, a))
    writer = DataWriter()
    writer.write_bytes(bgra.tobytes())
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, w, h, BitmapAlphaMode.PREMULTIPLIED
    )
    result = await engine.recognize_async(bitmap)
    return [line.text for line in result.lines]



def read_same_bonus(ch_flat: str) -> float | None:
    """读「同类 ×2 / ×1.5」；OCR 常把乘号读成「“」，所以只管「同类后面最近的数字」。"""
    match = re.search(r"同类[^0-9]{0,4}(\d+)(?:[.．·](\d))?", ch_flat)
    if match:
        frac = match.group(2)
        return float(f"{match.group(1)}.{frac}") if frac else float(match.group(1))
    if "同类" in ch_flat:
        return 1.5
    return None


async def read_strengths(
    shot: Image.Image,
    engine,
    bottle_box: tuple[int, int, int, int],
    base_points: int | None,
    bottle_lib: GlyphLibrary | None,
    reads: dict[str, str],
) -> list[int]:
    """三瓶酒劲：优先整行 OCR；不行就用三格字形模板；还不行用基础点数反推。"""
    from _glyphs import bottle_cell_glyphs, normalize_glyph

    crop = crop_region(shot, bottle_box)
    ocr_values: list[int] = []
    ctx_text = _ctx_text(bottle_box)
    if ctx_text:
        reads["bottles@frame"] = ctx_text
        values = digits_of(ctx_text)
        if len(values) == 3:
            ocr_values = values
    for thresh in ((150, 160, 180, 190, 210) if not ocr_values and _SPEED != "fast" else ()):
        text = await ocr_text_of(engine, prep_glow_line(crop, thresh, 2))
        reads[f"bottles@{thresh}"] = text
        values = digits_of(text)
        if len(values) == 3:
            ocr_values = values
            break
        # 只收 1~2 位的候选（留给后面用基础点数补第 3 位）；
        # 读到 4 位以上说明框里混进了别的东西（HUD/正文数字），直接丢。
        if 0 < len(values) < 3 and len(values) > len(ocr_values):
            ocr_values = values

    cells = bottle_cell_glyphs(shot)
    glyph_values: list[int | None] = []
    for cell in cells:
        match = bottle_lib.classify(normalize_glyph(cell)) if bottle_lib else None
        glyph_values.append(int(match.label) if match and match.confident else None)

    sum_ok = base_points is None or sum(ocr_values) == base_points
    if len(ocr_values) == 3 and sum_ok:
        if bottle_lib and len(cells) == 3:
            for cell, value in zip(cells, ocr_values):
                bottle_lib.add(str(value), normalize_glyph(cell))
        return ocr_values

    # ② 字形全认出来、且和基础点数对得上：用字形
    if (
        len(glyph_values) == 3
        and all(v is not None for v in glyph_values)
        and (base_points is None or sum(glyph_values) == base_points)  # type: ignore[arg-type]
    ):
        return [int(v) for v in glyph_values]  # type: ignore[arg-type]

    # ③ 只有 2 位 / 字形缺 1 个、且知道基础点数：差值补齐并学字形
    if base_points is not None and len(glyph_values) == 3:
        known = [(i, v) for i, v in enumerate(glyph_values) if v is not None]
        if len(known) == 2:
            missing = ({0, 1, 2} - {i for i, _ in known}).pop()
            want = base_points - sum(int(v) for _, v in known)
            if 1 <= want <= 15:
                if bottle_lib:
                    bottle_lib.add(str(want), normalize_glyph(cells[missing]))
                glyph_values[missing] = want
                return [int(v) for v in glyph_values]  # type: ignore[arg-type]
        # OCR 只有 2 位、字形全缺：用 OCR 的和反推第三位（按顺序补在末尾）
        if len(known) == 0 and len(ocr_values) == 2:
            want = base_points - sum(ocr_values)
            if 1 <= want <= 15:
                return ocr_values + [want]

    # ④ 兜底：OCR 读到几个算几个
    return ocr_values


def refine_strengths(
    values: list[int],
    base_points: int | None,
    bottle_lib: GlyphLibrary | None,
    shot: Image.Image,
) -> list[int]:
    """拿到基础点数后回头检查三瓶数字：个数不对/和不对时尽量修。"""
    if values and len(values) != 3:
        # 三瓶只会是 3 个数；不是 3 个就是读到了别的东西
        return []
    if len(values) == 3 and base_points is not None and sum(values) != base_points:
        # 和不一致：说明有读错的，宁可标成空让调用方说「没读准」
        return []
    return values


def _words_in(frame_words, shot, rect) -> str:
    """从整帧 OCR 结果里取落在 rect（3200x2000 坐标系）里的词。"""
    sx = shot.width / 3200.0
    sy = shot.height / 2000.0
    x, y, w, h = rect
    x0, y0, x1, y1 = x * sx, y * sy, (x + w) * sx, (y + h) * sy
    picked = []
    for wd in frame_words:
        cx = wd.get("x", 0) + wd.get("w", 0) / 2.0
        cy = wd.get("y", 0) + wd.get("h", 0) / 2.0
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            picked.append(wd)
    picked.sort(key=lambda d: (d.get("y", 0), d.get("x", 0)))
    return " ".join(str(d.get("text") or "").strip() for d in picked)


# ── OCR 档位（plugin.toml 的 ocr_mode：balanced / fast / auto）────────────────
# fast：整帧 OCR 缩到 1600 宽（识别完把坐标按比例换算回来）、跳过牌面细读 / 重掷费 OCR / 三瓶多阈值循环。
_SPEED = "balanced"


def set_speed(mode) -> None:
    global _SPEED
    _SPEED = "fast" if str(mode or "").lower() == "fast" else "balanced"


def get_speed() -> str:
    return _SPEED


_FRAME_CTX: dict = {"shot": None, "words": None}


def set_frame_context(shot, words) -> None:
    _FRAME_CTX["shot"] = shot
    _FRAME_CTX["words"] = words


def _ctx_text(rect) -> str | None:
    """当前帧的整帧 OCR 文本切片；没有上下文时返回 None。"""
    if _FRAME_CTX["words"] is None or _FRAME_CTX["shot"] is None:
        return None
    try:
        return _words_in(_FRAME_CTX["words"], _FRAME_CTX["shot"], rect)
    except Exception:
        return None


async def read_state(
    shot: Image.Image,
    engine,
    glyphs: GlyphLibrary | None = None,
    bottle_lib: GlyphLibrary | None = None,
) -> GameState:
    """读一张游戏窗口截图，返回 GameState。"""
    st = GameState()
    boxes = scale_regions(shot.size)

    frame_words = None
    if hasattr(engine, "read"):
        try:
            _ocr_shot = shot
            _k = 1.0
            if _SPEED == "fast" and shot.width > 1600:
                _k = shot.width / 1600.0
                _ocr_shot = shot.resize((1600, max(1, int(shot.height / _k))))
            frame_words = await asyncio.to_thread(engine.read, _ocr_shot)
            if _k != 1.0 and frame_words:
                _scaled = []
                for _wd in frame_words:
                    _d = dict(_wd)
                    for _f in ("x", "y", "w", "h"):
                        try:
                            _d[_f] = int(round(float(_d.get(_f, 0)) * _k))
                        except Exception:
                            pass
                    _scaled.append(_d)
                frame_words = _scaled
            set_frame_context(shot, frame_words)
        except Exception as exc:
            logger.debug("整帧 OCR 失败：%s", exc)

    async def region_text(key, default_rect=None):
        rect = boxes.get(key, default_rect)
        if rect is None:
            return ""
        if frame_words is not None:
            return _words_in(frame_words, shot, rect)
        return await ocr_text_of(engine, prep_plain_line(crop_region(shot, rect), 2))

    # 1) 硬币：OCR + 字形校正
    coin_text = await region_text("coin")
    st.reads["coin"] = coin_text
    st.coin = read_coin(shot, coin_text, glyphs) if glyphs else first_int(coin_text)

    # 3) HUD 两行数字
    top_text = await region_text("hud_top")
    bottom_text = await region_text("hud_bottom")
    st.reads["hud_top"], st.reads["hud_bottom"] = top_text, bottom_text
    # 只有完整 HUD（右上带 FEMME/YOU 标签的那块）才读；盲盒屏只有 66/31，不能当醉意
    label_text = squash(await region_text("hud_labels", (2200, 770, 760, 90)))
    st.reads["hud_labels"] = label_text
    # 先试字形模板读四个数：RapidOCR 对 FEMME / YOU 这种艺术字标签经常认不出来，
    # 只靠标签词判断「是不是完整 HUD」会把整屏真正的四个数全丢掉。
    hud = read_hud(shot, glyphs)
    glyph_ok = hud.get("femme_val") is not None and hud.get("you_val") is not None
    full_hud = (
        ("FEMME" in label_text.upper())
        or ("YOU" in label_text.upper())
        or ("FEM" in label_text.upper())
        or glyph_ok
    )
    if full_hud:
        top_nums = [int(x) for x in re.findall(r"\d+", squash(top_text))]
        bottom_nums = [int(x) for x in re.findall(r"\d+", squash(bottom_text))]
        if len(top_nums) >= 2:
            st.femme_score, st.you_score = top_nums[0], top_nums[1]
        if len(bottom_nums) >= 2:
            st.femme_meter, st.you_meter = bottom_nums[0], bottom_nums[1]
        if hud.get("femme_val") is not None:
            st.femme_score = hud["femme_val"]
        if hud.get("you_val") is not None:
            st.you_score = hud["you_val"]
        if hud.get("femme_cap") is not None:
            st.femme_meter = hud["femme_cap"]
        if hud.get("you_cap") is not None:
            st.you_meter = hud["you_cap"]
        st.reads["hud_glyph"] = hud
        # 醉意不可能比上限大很多：读反了就把两行换回来
        if st.femme_score is not None and st.femme_meter is not None and st.femme_score > st.femme_meter + 20:
            st.femme_score, st.femme_meter = st.femme_meter, st.femme_score
        if st.you_score is not None and st.you_meter is not None and st.you_score > st.you_meter + 20:
            st.you_score, st.you_meter = st.you_meter, st.you_score

    # 4) 等级/轮/TURN
    level_text = await region_text("level")
    level_flat = squash(level_text)
    st.reads["level"] = level_text
    match = re.search(r"等级(\d+)轮(\d+)", level_flat)
    if match:
        st.level, st.round = int(match.group(1)), int(match.group(2))
    turn = re.search(r"TURN(\d)", level_flat, re.IGNORECASE)
    if turn:
        st.turn = int(turn.group(1))

    # 5) 挑战加成
    ch_text = await region_text("challenge_strip")
    ch_flat = squash(ch_text)
    st.reads["challenge"] = ch_text
    total_text = await region_text("challenge_total")
    st.reads["challenge_total"] = total_text
    m = re.search(r"基础点数[：:]*(\d+)", ch_flat)
    if m:
        st.base_points = int(m.group(1))
    m = re.search(r"特殊酒[：:]*(\d+)", ch_flat)
    if m:
        st.special = int(m.group(1))
    st.same_bonus = read_same_bonus(ch_flat)
    reward = first_int(total_text)
    # 结果数字（+N）OCR 经常读不稳，用公式反推：(基础点数 + 特殊酒) × 同类倍率
    if st.base_points is not None and st.same_bonus is not None:
        computed = round((st.base_points + (st.special or 0)) * st.same_bonus)
        if reward is None or abs(computed - reward) > 1:
            reward = computed
    st.reward = reward
    # 同类倍率直接从结果反推（(基础点数+特殊酒)×倍率）：OCR 对「×2」常读不准
    if st.reward is not None and st.base_points is not None:
        base_sum = st.base_points + (st.special or 0)
        if base_sum > 0:
            derived = st.reward / base_sum
            if 1.0 <= derived <= 5.0:
                st.same_bonus = round(derived, 2)
    # 5) 三瓶头上的数字
    st.strengths = await read_strengths(
        shot, engine, boxes["bottles"], st.base_points, bottle_lib, st.reads
    )
    st.strengths = refine_strengths(st.strengths, st.base_points, bottle_lib, shot)
    if st.strengths:
        st.reads["strength_colors"] = ",".join(read_strength_colors(shot))

    # 5.5) 「更改」按钮下的重掷费用（黑字粉底）
    if _SPEED == "fast":
        st.reroll_cost, cost_text = None, ""
    else:
        st.reroll_cost, cost_text = await read_reroll_cost(shot, boxes["reroll_area"], engine, glyphs)
    st.reads["reroll_cost"] = cost_text

    # 6) 台词
    dialogue = await region_text("dialogue")
    st.dialogue = squash(dialogue)
    st.reads["dialogue"] = dialogue

    # 7) 阶段判断：先看按钮（就是它了 = 选酒；查验/酒诡 = 技能界面），再按读到的东西兜底
    st.phase = await detect_phase(shot, engine, frame_words)
    if st.phase == "other":
        if st.strengths and st.turn is not None:
            st.phase = "choose"
        elif st.turn is not None:
            st.phase = "playing"
    st.reads["phase"] = st.phase
    if st.phase == "blind":
        try:
            st.cups = read_cup_values(shot, bottle_lib)
            st.reads["cups"] = json.dumps(st.cups, ensure_ascii=False)
        except Exception:
            st.cups = []
    if st.phase in ("challenge", "cards", "blind") and _SPEED != "fast":
        card = await read_card(shot, engine)
        st.reads["card"] = json.dumps(card, ensure_ascii=False)
        st.card = card
        remember_card(card)

    # 8) 梵诡规则（左上角，选杯屏那两条）。整帧 OCR 有就复用，没有就单独 OCR 这一块。
    try:
        if frame_words is not None:
            rules_text = _words_in(frame_words, shot, RULE_ZONE)
        else:
            rules_crop = crop_region(shot, _scaled_box(RULE_ZONE, shot.size))
            rules_text = await ocr_text_of(engine, prep_plain_line(rules_crop, 2))
        st.reads["rules_text"] = rules_text
        names = _rules.match_rules(rules_text)
        for nm in names:
            if nm not in st.rules:
                st.rules.append(nm)
        if st.rules:
            st.reads["rules"] = ",".join(st.rules)
    except Exception as exc:
        logger.debug("梵诡规则识别失败：%s", exc)
    return st


CARD_PANEL = (760, 1500, 2200, 420)


CARD_CATALOG = Path(__file__).resolve().parent / "card_catalog.json"


def remember_card(card: dict) -> None:
    """牌谱：名字+等级 -> {level, desc, require}。

    只补空、不覆盖：已经人工整理过的条目不会被 OCR 截断的说明冲掉；
    也只在读到等级时才按「名字 Lv.N」建条目，避免再把无等级的 OCR 脏条目写进来。
    """
    name = (card or {}).get("name")
    if not name:
        return
    level = (card or {}).get("level")
    key = f"{name} Lv.{level}" if level is not None else name
    try:
        data = json.loads(CARD_CATALOG.read_text(encoding="utf-8")) if CARD_CATALOG.exists() else {}
    except Exception:
        data = {}
    old = data.get(key) or {}
    merged = dict(old)
    desc = card.get("desc") or ""
    require = card.get("require")
    if desc and not old.get("desc"):
        merged["desc"] = desc
    if require is not None and old.get("require") is None:
        merged["require"] = require
    if merged.get("level") is None:
        merged["level"] = level
    if merged == old:
        return
    data[key] = merged
    try:
        CARD_CATALOG.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


async def read_card(shot: Image.Image, engine) -> dict:
    """酒诡卡片面板：酒诡 / 查验 Lv.1 / 说明 / 醉酒度要求。"""
    crop = crop_region(shot, _scaled_box(CARD_PANEL, shot.size))
    lines = await ocr_lines_of(engine, prep_plain_line(crop, 2))
    card: dict = {"name": "", "level": None, "desc": "", "require": None, "lines": lines}
    # 红字「醉酒度要求」小字：单独用反色再 OCR 一次
    bottom = crop_region(crop, (0, int(crop.height * 0.72), crop.width, int(crop.height * 0.28)))
    req_lines = await ocr_lines_of(engine, prep_plain_line(bottom, 3, invert=True))
    for line in req_lines:
        text = squash(line)
        if "醉酒度要求" in text or "要求" in text:
            digits = re.findall(r"\d+", text)
            card["require"] = int(digits[0]) if digits else None

    for line in lines:
        text = squash(line)
        if not text:
            continue
        if "Lv" in text or "LV" in text:
            card["name"] = squash(text.split("Lv")[0].split("LV")[0])
            digits = re.findall(r"\d+", text)
            if digits:
                card["level"] = int(digits[0])
        elif "醉酒度要求" in text:
            digits = re.findall(r"\d+", text)
            card["require"] = int(digits[0]) if digits else None
        elif "酒诡" in text and not card["name"]:
            continue
        elif len(text) > 4:
            # 优先留「带数字/效果词」的那一行（风味句常是纯文字，如「用冰锥来冷静一下。」）
            effect_like = any(ch in text for ch in "0123456789+-－＋") or any(
                w in text for w in ("减少", "降低", "上升", "增加", "翻倍", "概率", "抽", "转移", "清空")
            )
            cur = card["desc"]
            cur_effect = any(ch.isdigit() for ch in cur) or any(
                w in cur for w in ("减少", "降低", "上升", "增加", "翻倍", "概率", "抽", "转移", "清空")
            )
            text = re.sub(r"[·•・](?=\d)", "-", text)
            if (not cur) or (effect_like and not cur_effect) or (
                effect_like == cur_effect and len(text) > len(cur)
            ):
                card["desc"] = text
    card["name"] = squash(card["name"])
    card["desc"] = squash(card["desc"])
    return card


HUD_CELLS = {
    # 2026-12-14 23:52 用实时「查看状态」屏重新标定（原来的四个框整体偏右 ~150px）
    "femme_val": (2208, 856, 104, 112),   # 她当前醉意
    "you_val":   (2380, 856, 140, 112),   # 你当前醉意
    "femme_cap": (2222, 1008, 86, 72),    # 她上限
    "you_cap":   (2404, 1008, 96, 72),    # 你上限
}


def _scaled_box(box: tuple[int, int, int, int], size: tuple[int, int]) -> tuple[int, int, int, int]:
    """把 3200x2000 的框缩放到当前截图尺寸。"""
    sx = size[0] / 3200.0
    sy = size[1] / 2000.0
    x, y, w, h = box
    return (int(x * sx), int(y * sy), max(1, int(w * sx)), max(1, int(h * sy)))


def _ink_columns(mask: np.ndarray, max_gap: int = 4) -> list[np.ndarray]:
    """按列投影把一行数字切成单个字形（mask: True=字）。"""
    if mask.size == 0 or not mask.any():
        return []
    filled = mask.any(axis=0)
    groups: list[tuple[int, int]] = []
    start = None
    for x, on in enumerate(filled):
        if on and start is None:
            start = x
        elif not on and start is not None:
            groups.append((start, x))
            start = None
    if start is not None:
        groups.append((start, len(filled)))
    merged: list[tuple[int, int]] = []
    for a, b in groups:
        if merged and a - merged[-1][1] <= max_gap:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    out = []
    for a, b in merged:
        sub = mask[:, a:b]
        rows = np.nonzero(sub.any(axis=1))[0]
        if len(rows) == 0:
            continue
        piece = sub[rows.min() : rows.max() + 1, :]
        out.append(piece)
    # 两个数字贴在一起时（宽>>高）从中间劈开
    fixed: list[np.ndarray] = []
    for piece in out:
        h, w = piece.shape
        if len(out) == 1 and w > 1.35 * h:
            half = w // 2
            left, right = piece[:, :half], piece[:, half:]
            for part in (left, right):
                cols = np.nonzero(part.any(axis=0))[0]
                if len(cols):
                    fixed.append(part[:, cols.min() : cols.max() + 1])
            continue
        fixed.append(piece)
    return fixed


_HUD_LIB: GlyphLibrary | None = None


_BOTTLE_LIB_FOR_STATUS: GlyphLibrary | None = None


def _bottle_library_for_status() -> GlyphLibrary | None:
    global _BOTTLE_LIB_FOR_STATUS
    if _BOTTLE_LIB_FOR_STATUS is None:
        path = Path(__file__).resolve().parent / "glyphs" / "bottle.json"
        try:
            _BOTTLE_LIB_FOR_STATUS = GlyphLibrary.load(path) if path.exists() else False
        except Exception:
            _BOTTLE_LIB_FOR_STATUS = False
        if _BOTTLE_LIB_FOR_STATUS is False:
            return None
    return _BOTTLE_LIB_FOR_STATUS


def _hud_library() -> GlyphLibrary | None:
    """右上 HUD 专用字形库（和硬币/酒瓶分开，避免 0 被认成 8）。"""
    global _HUD_LIB
    if _HUD_LIB is None:
        path = Path(__file__).resolve().parent / "glyphs" / "hud.json"
        if path.exists():
            _HUD_LIB = GlyphLibrary.load(path)
    return _HUD_LIB


PHASE_BOXES = {
    "confirm": (2380, 1520, 760, 220),   # 右下「就是它了」
    "skill": (600, 1480, 1600, 400),    # 底部「酒诡 / 查验 Lv.1 / 点燃火焰…」
}


async def detect_phase(shot: Image.Image, engine, words=None) -> str:
    """选酒阶段才有「就是它了」；酒诡/查验界面底部有「查验」「返回」。

    给了 words（整帧 OCR 的词）就不再做逐块 OCR，直接按关键词判，省掉十几次调用。
    """
    if words is not None:
        whole = squash(" ".join(str(w.get("text") or "") for w in words))
        if "超出手牌上限" in whole or "弃牌" in whole:
            return "discard"
        if "对决" in whole:
            return "blind"
        if "查看状态" in whole or "查看手牌" in whole:
            return "blind"
        if "返回" in whole and ("FEMME" in whole.upper() or "YOU" in whole.upper()):
            return "status"
        if "挑战" in whole or "诡计税" in whole or "三倍" in whole or "限制" in whole:
            return "challenge"
        if "菜单" in whole or "设置" in whole:
            return "menu"
        if "Lv" in whole or "LV" in whole or "查验" in whole or "酒诡" in whole or "点燃火焰" in whole:
            return "cards"
        return "other"
    # 「超出手牌上限」横幅 + 右下「弃牌」按钮 → 弃牌阶段（2026-12-23 实测）
    banner = crop_region(shot, _scaled_box((1300, 1180, 900, 260), shot.size))
    for prep in (prep_plain_line(banner, 2), prep_glow_line(banner, 170, 2)):
        if "超出手牌上限" in squash(await ocr_text_of(engine, prep)):
            return "discard"
    confirm = crop_region(shot, _scaled_box(PHASE_BOXES["confirm"], shot.size))
    for prep in (prep_plain_line(confirm, 2), prep_glow_line(confirm, 170, 2), prep_plain_line(confirm, 2, invert=True)):
        text = squash(await ocr_text_of(engine, prep))
        if "对决" in text:
            return "blind"
    # 盲盒界面右侧还有「查看状态」按钮（选酒界面那里是「查看手牌」）
    status = crop_region(shot, _scaled_box((2760, 890, 420, 160), shot.size))
    for prep in (prep_plain_line(status, 2), prep_glow_line(status, 170, 2)):
        text = squash(await ocr_text_of(engine, prep))
        if "查看状态" in text or "状态" in text:
            return "blind"
    text = ""
    if "就是它了" in text or "就是" in text:
        return "choose"

    # 查看状态界面：底部右下有「返回」，同时右上 HUD 面板可见
    ret = crop_region(shot, _scaled_box((2380, 1600, 520, 180), shot.size))
    for prep in (prep_plain_line(ret, 2), prep_glow_line(ret, 170, 2)):
        if "返回" in squash(await ocr_text_of(engine, prep)):
            hud = read_hud(shot, None)
            if hud.get("you_cap") or hud.get("femme_cap"):
                return "status"

    # 左侧挑战条（诡计税/三倍/挑战）：进关卡后的界面
    left = crop_region(shot, _scaled_box((150, 360, 700, 300), shot.size))
    for prep in (prep_plain_line(left, 2), prep_glow_line(left, 170, 2)):
        t = squash(await ocr_text_of(engine, prep))
        if "挑战" in t or "诡计税" in t or "三倍" in t:
            return "challenge"

    # 菜单/设置/标题：顶部中间有「菜单」「设置」
    top = crop_region(shot, _scaled_box((900, 90, 800, 160), shot.size))
    for prep in (prep_plain_line(top, 2), prep_glow_line(top, 170, 2)):
        t = squash(await ocr_text_of(engine, prep))
        if "菜单" in t or "设置" in t:
            return "menu"

    # 底部卡片详情条（查看手牌/酒诡详情）：有「Lv」+ 酒诡/查验/破局之类
    skill = crop_region(shot, _scaled_box(PHASE_BOXES["skill"], shot.size))
    text2 = squash(await ocr_text_of(engine, prep_plain_line(skill, 2)))
    if "Lv" in text2 or "LV" in text2:
        return "cards"
    if "查验" in text2 or "酒诡" in text2 or "点燃火焰" in text2:
        return "cards"
    return "other"


def read_hud(shot: Image.Image, glyphs: GlyphLibrary | None) -> dict[str, int | None]:
    """右上四个数字：她的醉意 / 我的醉意 / 她的上限 / 我的上限。"""
    glyphs = _hud_library()
    if glyphs is None:
        return {}
    spare = _bottle_library_for_status()
    out: dict[str, int | None] = {}
    for name, box in HUD_CELLS.items():
        crop = crop_region(shot, _scaled_box(box, shot.size)).convert("L")
        mask = np.asarray(crop) > 150
        labels: list[str] = []
        for glyph in _ink_columns(mask):
            match = glyphs.classify(normalize_glyph(glyph.astype(np.uint8)))
            if (match is None or not match.confident) and spare is not None:
                alt = spare.classify(normalize_glyph(glyph.astype(np.uint8)))
                if alt is not None and alt.confident:
                    match = alt
            labels.append(match.label if match is not None and match.confident else "?")
        text = "".join(labels)
        out[name] = int(text) if text.isdigit() else None
    return out


CUP_ROW = (1150, 560, 950, 260)


def _cup_cells(shot_size: tuple[int, int]) -> list[tuple[int, int, int, int]]:
    x0, y0, w, h = CUP_ROW
    width, height = shot_size
    sx, sy = width / 3200.0, height / 2000.0
    x0, y0, w, h = int(x0 * sx), int(y0 * sy), int(w * sx), int(h * sy)
    step = w // 3
    return [(x0 + i * step, y0, step, h) for i in range(3)]


def read_cup_values(shot: Image.Image, glyphs: GlyphLibrary) -> list[int | None]:
    """盲盒界面：查验过的杯子会显示白色数字，没查验的是「?」，返回 [5,None,None] 这种。"""
    spare = _bottle_library_for_status()
    out: list[int | None] = []
    for box in _cup_cells(shot.size):
        crop = crop_region(shot, box)
        rgb = np.asarray(crop.convert("RGB")).astype(np.int16)
        # 白色字：三通道都亮且接近（排除粉色杯子和粉色底）
        white = (rgb.min(axis=2) > 165) & ((rgb.max(axis=2) - rgb.min(axis=2)) < 42)
        if white.sum() < 80:
            out.append(None)
            continue
        ys, xs = np.where(white)
        blue = np.zeros_like(white)
        blue[ys.min():ys.max() + 1, xs.min():xs.max() + 1] = True
        mask = white & blue
        labels: list[str] = []
        for glyph in _ink_columns(mask):
            match = glyphs.classify(normalize_glyph(glyph.astype(np.uint8)))
            if (match is None or not match.confident) and spare is not None:
                alt = spare.classify(normalize_glyph(glyph.astype(np.uint8)))
                if alt is not None and alt.confident:
                    match = alt
            if match is None or not match.confident:
                labels.append("?")
            else:
                labels.append(match.label)
        value = first_int("".join(labels))
        out.append(value)
    return out


def read_strength_colors(shot: Image.Image) -> list[str]:
    """三瓶酒劲数字的颜色：white（白） / pink（粉红）——颜色对应选项。"""
    import _glyphs

    crop = _glyphs._crop(shot, _glyphs.BOTTLE_BOX).convert("RGB")
    arr = np.asarray(crop).astype(np.int16)
    mask = _glyphs.bottle_mask(shot)
    h, w = mask.shape
    colors: list[str] = []
    for i in range(3):
        left, right = w * i // 3, w * (i + 1) // 3
        sub = mask[:, left:right]
        if not sub.any():
            colors.append("?")
            continue
        rgb = arr[:, left:right][sub]
        r, g = rgb[:, 0], rgb[:, 1]
        pink_ratio = float(((r - g) > 45).mean())
        colors.append("pink" if pink_ratio > 0.4 else "white")
    return colors


async def read_reroll_cost(
    shot: Image.Image,
    area_box: tuple[int, int, int, int],
    engine,
    glyphs: GlyphLibrary | None,
) -> tuple[int | None, str]:
    """「更改」按钮下的重掷费用。

    两种配色都出现过：黑字印在亮粉底上 / 粉字印在暗色条上，所以两套预处理都试。
    """
    crop = crop_region(shot, area_box)
    ctx_text = _ctx_text(area_box)
    if ctx_text:
        value = first_int(ctx_text)
        if value is not None:
            return value, ctx_text
    preps = [
        prep_glow_line(crop, 170, 2),
        prep_on_pink_line(crop, 2),
        prep_plain_line(crop, 2),
        prep_plain_line(crop, 2, invert=True),
    ]
    texts: list[str] = []
    for prep in preps:
        text = await ocr_text_of(engine, prep)
        texts.append(squash(text))
        value = first_int(text)
        if value is not None:
            return value, text
    return None, " | ".join(t for t in texts if t)


def read_coin(shot: Image.Image, coin_text: str, glyphs: GlyphLibrary) -> int | None:
    """OCR 读硬币；8 被读成 6 时用字形模板校正。"""
    plain = first_int(coin_text)
    labels: list[str] = []
    for glyph in split_glyph_columns(coin_mask(shot)):
        match = glyphs.classify(normalize_glyph(glyph))
        labels.append(match.label if match.confident else "?")
    text_digits = list(str(plain)) if plain is not None else []
    known = [ch for ch in labels if ch != "?"]
    if len(labels) >= 2 and len(known) == len(labels):
        value = first_int("".join(labels))
        if value is not None:
            return value
    if text_digits and len(text_digits) == len(labels) and any(ch != "?" for ch in labels):
        merged = "".join(ch if ch != "?" else text_digits[i] for i, ch in enumerate(labels))
        if merged.isdigit():
            return int(merged)
    # OCR 只读出 1 位、但字形库看到 2~4 位 → 以字形库为准
    if plain is not None and len(str(plain)) < len(labels) and len(known) >= 2 and not any("?" == ch for ch in labels):
        value = first_int("".join(labels))
        if value is not None:
            return value
    return plain


