# -*- coding: utf-8 -*-
"""手牌识别：不依赖固定位置，只靠卡面样式找牌 + 读等级。

流程：
1. 截图缩到半分辨率，取底部手牌区域；
2. 用 12 张官方卡面（画集 Item_Card_*.png）的内画区域做 NCC 全区域搜索，
   每个卡面在 ±16° 内旋转搜索（手牌是扇形，角度不同）；
3. 对候选峰做非极大值抑制（位置去重），保留分数够高的；
4. 每个峰再在局部做一次"卡面 + 角度"精匹配，确定牌名与角度；
5. 转正后数顶部玫瑰 = 等级。

不写死任何卡牌位置或数量：位置由搜索给出。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import numpy as np
from PIL import Image

PLUGIN_DIR = Path(__file__).resolve().parent
GAME_ART = Path("DigitalArtbook") / "Illust" / "Item"
_ART_DIR: Path | None = None
_ART_RESOLVED = False


def _steam_libraries() -> list[Path]:
    """尽量找 Steam 库根目录（Windows）。"""
    roots = []
    for env in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
        base = os.environ.get(env)
        if base:
            roots.append(Path(base) / "Steam")
    roots += [Path("C:/Program Files (x86)/Steam"), Path("C:/Program Files/Steam")]
    libs: list[Path] = []
    for r in roots:
        vdf = r / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            try:
                txt = vdf.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                libs.append(Path(m.group(1).replace("\\\\", "\\")))
    libs += roots
    return libs


def art_dir() -> Path | None:
    """卡面素材目录：环境变量 -> 本地 cards/artbook -> 游戏画集目录。

    仓库里不放官方画集图，装了这个游戏的人直接从游戏目录读。
    """
    global _ART_DIR, _ART_RESOLVED
    if _ART_RESOLVED:
        return _ART_DIR
    _ART_RESOLVED = True
    cands: list[Path] = []
    env = os.environ.get("PUKEY_COMPASS_ART")
    if env:
        cands.append(Path(env))
    cands.append(PLUGIN_DIR / "cards" / "artbook")
    for lib in _steam_libraries():
        cands.append(lib / "steamapps" / "common" / "PUKEY_GODDESS_SHOT_TRICK" / GAME_ART)
    for c in cands:
        try:
            if (c / "Item_Card_Check.png").exists():
                _ART_DIR = c
                return c
        except OSError:
            continue
    return None


def available() -> bool:
    return art_dir() is not None

CARD_NAMES = {
    "Baddrunk": "烂醉",
    "Breakthrough": "碎杯破局",
    "Check": "查验",
    "Cooldown": "冷静",
    "Demonblessing": "恶魔的祝福",
    "Demonliver": "恶魔之肝",
    "Doping": "兴奋剂",
    "Heavenhell": "天堂地狱",
    "Madnessbell": "错乱之钟",
    "Pukeykiss": "呕吐之吻",
    "Resetshot": "重置一饮",
    "Twohand": "双杯双饮",
}

INNER = (0.14, 0.22, 0.86, 0.82)   # 卡面内画区域（去掉边框/玫瑰）
TPL_H = 210                        # 模板高度（半分辨率像素）
ANGLES = (-16, -8, 0, 8, 16)
PATCH_ANGLES = (-20, -16, -12, -8, -4, 0, 4, 8, 12, 16, 20)
REGION = (0, 540, 1600, 1000)      # 半分辨率下搜手牌的区域 (x0, y0, x1, y1)
THRESHOLD = 0.55
NMS_DX, NMS_DY = 100, 80


def _gray(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("L"), dtype=np.float32)


def _corr2d(img: np.ndarray, tpl: np.ndarray) -> np.ndarray:
    H, W = img.shape
    h, w = tpl.shape
    FA = np.fft.rfft2(img)
    FT = np.fft.rfft2(tpl, s=img.shape)
    c = np.fft.irfft2(FA * np.conj(FT), s=img.shape)
    return c[: H - h + 1, : W - w + 1]


def _ncc(img: np.ndarray, tpl: np.ndarray) -> np.ndarray:
    h, w = tpl.shape
    T0 = tpl - tpl.mean()
    st2 = float((T0 * T0).sum())
    P1 = np.pad(img, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    P2 = np.pad(img * img, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    H, W = img.shape
    S1 = P1[h:, w:] - P1[:-h, w:] - P1[h:, :-w] + P1[:-h, :-w]
    S2 = P2[h:, w:] - P2[:-h, w:] - P2[h:, :-w] + P2[:-h, :-w]
    var = S2 - S1 * S1 / (h * w)
    var[var < 1e-3] = 1e-3
    return _corr2d(img, T0) / np.sqrt(var * st2)


def _inner(img: Image.Image) -> Image.Image:
    w, h = img.size
    mx, my, mx2, my2 = INNER
    return img.crop((int(w * mx), int(h * my), int(w * mx2), int(h * my2)))


_TPL_CACHE: dict = {}


def _template(name: str, ang: int) -> np.ndarray | None:
    key = (name, ang)
    if key in _TPL_CACHE:
        return _TPL_CACHE[key]
    d = art_dir()
    if d is None:
        return None
    p = d / f"Item_Card_{name}.png"
    if not p.exists():
        _TPL_CACHE[key] = None
        return None
    im = Image.open(p).convert("RGB")
    r = _inner(im).rotate(ang, expand=True, fillcolor=(0, 0, 0))
    rw, rh = r.size
    nh = TPL_H
    nw = max(20, int(rw * nh / rh))
    T = _gray(r.resize((nw, nh), Image.BILINEAR))
    _TPL_CACHE[key] = T
    return T


def _find_peaks(region: np.ndarray, topk: int = 2):
    """返回 [(score, name, ang, y, x, nw, nh)]。"""
    out = []
    for name in CARD_NAMES:
        for ang in ANGLES:
            T = _template(name, ang)
            if T is None:
                continue
            if T.shape[0] >= region.shape[0] or T.shape[1] >= region.shape[1]:
                continue
            m = _ncc(region, T)
            mm = m.copy()
            for _ in range(topk):
                k = np.unravel_index(np.argmax(mm), mm.shape)
                out.append((float(mm[k]), name, ang, int(k[0]), int(k[1]),
                            T.shape[1], T.shape[0]))
                mm[max(0, k[0] - 40):k[0] + 40, max(0, k[1] - 60):k[1] + 60] = -9
    out.sort(reverse=True)
    return out


def _nms(peaks):
    kept = []
    for score, name, ang, y, x, nw, nh in peaks:
        if score < THRESHOLD:
            break
        if any(abs(x - p[4]) < NMS_DX and abs(y - p[3]) < NMS_DY for p in kept):
            continue
        kept.append((score, name, ang, y, x, nw, nh))
        if len(kept) >= 9:
            break
    return kept


def _extract_card(half: Image.Image, peak, margin: float = 0.0):
    """按峰位置+角度把牌转正裁出来。margin 为额外边距（占牌宽比例，用于数玫瑰）。"""
    _, name, ang, y, x, nw, nh = peak
    # 内画区域 -> 整张牌
    card_h = nh / (INNER[3] - INNER[1])
    card_w = card_h * (450.0 / 800.0)
    top = y - (INNER[1]) * card_h
    left = x - INNER[0] * card_w
    cxp, cyp = left + card_w / 2, top + card_h / 2
    m = 0.12 * card_h
    mx = card_w * margin
    box = (int(cxp - card_w / 2 - m - mx), int(cyp - card_h / 2 - m),
           int(cxp + card_w / 2 + m + mx), int(cyp + card_h / 2 + m))
    w, h = half.size
    box = (max(0, box[0]), max(0, box[1]), min(w, box[2]), min(h, box[3]))
    patch = half.crop(box).rotate(-ang, expand=True, fillcolor=(0, 0, 0), resample=Image.BICUBIC)
    pw, ph = patch.size
    cw, ch = int(card_w + 2 * mx), int(card_h)
    x0 = (pw - cw) // 2
    y0 = (ph - ch) // 2
    return patch.crop((x0, y0, x0 + cw, y0 + ch))


def _count_roses(card_img):
    """返回 0 = 等级未知。

    手牌卡面只有 ~200px 宽，还带旋转和压缩；「亮玫瑰/暗玫瑰」的亮度差在这个尺寸下
    和暗玫瑰的描边几乎重合（实测 5 种算法误差都 ≥1 级）。与其报错，不如报未知：
    等级以选中卡牌后的详情面板 「Lv.N」为准（`_read.py` 能读准）。
    """
    return 0


def _red_frac(card_img):
    """卡面顶部藤蔓带的红色占比：真牌有玫瑰藤蔓（约 0.3），背景/边框接近 0。"""
    w, h = card_img.size
    a = np.asarray(card_img.crop((0, 0, w, int(h * 0.22))).convert("RGB"), dtype=np.int16)
    R, G, B = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    red = (R > 55) & (R > G + 18) & (R > B + 18)
    return float(red.mean())


def _refine(half: Image.Image, peak) -> tuple[str, float, int]:
    """局部精匹配：把牌裁出来，和 12 张卡面比，返回 (名字, 分数, 玫瑰数)。"""
    card = _extract_card(half, peak)
    card_wide = _extract_card(half, peak, margin=0.10)
    best = ("", -9.0)
    for name in CARD_NAMES:
        for ang in PATCH_ANGLES:
            T = _template(name, ang)
            if T is None:
                continue
            probe = card.rotate(0, expand=False)
            im = _inner(probe).resize((T.shape[1], T.shape[0]), Image.BILINEAR)
            a = _gray(im).ravel()
            a = a - a.mean()
            a /= (a.std() or 1.0)
            b = T.ravel()
            b = b - b.mean()
            b /= (b.std() or 1.0)
            s = float(np.dot(a, b) / len(a))
            if s > best[1]:
                best = (name, s)
    return best[0], round(best[1], 3), _count_roses(card_wide)


def _half(shot: Image.Image) -> Image.Image:
    """统一到 1600x1000 的「半分辨率」坐标系。

    大图（3200x2000）缩一半；本来就 ≤1600 宽的图直接当半分辨率用，
    不能再缩一半（否则等于放大到 1600，字形/花纹变糊，识别结果会变）。
    """
    w, h = shot.size
    if w >= 1600 * 1.5 or h >= 1000 * 1.5:      # 3200 级的大图 → 缩一半
        return shot.resize((1600, 1000), Image.BILINEAR)
    if (w, h) == (1600, 1000):
        return shot
    return shot.resize((1600, 1000), Image.BILINEAR)


def detect_hand(shot: Image.Image, debug: bool = False) -> list[dict]:
    half = _half(shot)
    x0, y0, x1, y1 = REGION
    region = _gray(half.crop((x0, y0, x1, y1)))
    peaks = _nms(_find_peaks(region))
    out = []
    for p in peaks:
        p = (p[0], p[1], p[2], p[3] + y0, p[4], p[5], p[6])
        name, score, roses = _refine(half, p)
        if score < 0.25:
            continue
        if _red_frac(_extract_card(half, p, margin=0.10)) < 0.12 and score < 0.5:  # 背景/边框不是牌（暗卡红度低，靠分数兜）
            continue
        card_img = _extract_card(half, p)
        # 暗色 = 用不了（醉意不够 / 被「限制」ban）。
        # 判据：藤蔓带红玫瑰的平均 R —— 亮卡 ~90-110，暗卡 ~60。
        try:
            arr = np.asarray(card_img.convert("RGB"), dtype=np.float32)
            hh = arr.shape[0]
            strip = arr[int(hh * 0.03):int(hh * 0.20), :, :]
            R, G, B = strip[:, :, 0], strip[:, :, 1], strip[:, :, 2]
            mask = (R > 40) & (R > G * 1.15) & (R > B * 1.15)
            red = float(R[mask].mean()) if mask.any() else 0.0
            ratio = red / 100.0
        except Exception:
            red = 100.0
            ratio = 1.0
        out_dim = red < 78
        out.append({
            "name": name,
            "cn": CARD_NAMES.get(name, name),
            "score": score,
            "roses": roses,
            "lum_ratio": round(ratio, 3),
            "dim": out_dim,
            "x": p[4],
            "y": p[3],
        })
    out.sort(key=lambda d: d["x"])
    return out


if __name__ == "__main__":
    import sys

    p = sys.argv[1] if len(sys.argv) > 1 else "_dev/out/watch/f202251.png"
    for c in detect_hand(Image.open(p).convert("RGB")):
        print(c)


def detect_hand_screen(shot=None):
    """截游戏窗口 -> 识别手牌。shot 可传入已截好的图（1600x1000）。"""
    if not available():
        raise RuntimeError(
            "没找到卡面素材（游戏画集 Item_Card_*.png）。"
            "装过《酒鬼女神》的可以设环境变量 PUKEY_COMPASS_ART 指向 DigitalArtbook/Illust/Item"
        )
    if shot is None:
        try:  # 包导入时用相对导入
            from ._read import capture_game  # type: ignore
        except ImportError:
            from _read import capture_game  # type: ignore

        shot, _rect, err = capture_game()
        if err:
            raise RuntimeError(err)
    return detect_hand(shot)
