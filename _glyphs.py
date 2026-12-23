"""字形识别：花体数字 OCR 读不出来时，用「模板比对 + 算术自学」认数字。

思路：
- 从截图里按列投影切出每个数字字形，归一化成 48x48 黑白小图；
- `GlyphLibrary` 保存「标签 -> 若干字形模板」；
- `classify()` 用归一化相关度找最像的模板，返回 (标签, 分数)；
- `learn_from_sum()`：已知三瓶里的两个 + OCR 读到的「基础点数」（三瓶之和）时，反推出第三个数字的标签，自动长知识；
- 模板存 JSON（base64 PNG），插件跑久了会越来越准。
"""
from __future__ import annotations

import base64
import io
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

GLYPH_SIZE = 40


def normalize_glyph(bitmap: np.ndarray, size: int = GLYPH_SIZE) -> np.ndarray:
    """把二值字形裁到内容边界、居中、缩放到 size×size（0~1 浮点）。"""
    ys, xs = np.nonzero(bitmap)
    if len(xs) == 0:
        return np.zeros((size, size), dtype=np.float32)
    cut = bitmap[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    img = Image.fromarray((cut * 255).astype(np.uint8))
    pad = max(2, int(max(img.size) * 0.10))
    canvas = Image.new("L", (img.width + pad * 2, img.height + pad * 2), 0)
    canvas.paste(img, (pad, pad))
    scale = size / max(canvas.size)
    canvas = canvas.resize((max(1, round(canvas.width * scale)), max(1, round(canvas.height * scale))), Image.LANCZOS)
    out = Image.new("L", (size, size), 0)
    out.paste(canvas, ((size - canvas.width) // 2, (size - canvas.height) // 2))
    arr = np.asarray(out).astype(np.float32) / 255.0
    return arr


def correlation(a: np.ndarray, b: np.ndarray) -> float:
    a0 = a - a.mean()
    b0 = b - b.mean()
    denom = float(np.sqrt((a0 * a0).sum() * (b0 * b0).sum()))
    if denom <= 1e-6:
        return 0.0
    return float((a0 * b0).sum() / denom)


@dataclass
class Match:
    label: str | None
    score: float
    runner_up: float = 0.0

    @property
    def confident(self) -> bool:
        return self.label is not None and self.score >= 0.72 and (self.score - self.runner_up) >= 0.06


@dataclass
class GlyphLibrary:
    templates: dict[str, list[np.ndarray]] = field(default_factory=dict)
    max_per_label: int = 6

    def labels(self) -> list[str]:
        return sorted(self.templates)

    def add(self, label: str, glyph: np.ndarray) -> None:
        bucket = self.templates.setdefault(str(label), [])
        for old in bucket:
            if correlation(old, glyph) > 0.985:
                return
        bucket.append(glyph.astype(np.float32))
        if len(bucket) > self.max_per_label:
            bucket.pop(0)

    def classify(self, glyph: np.ndarray) -> Match:
        # 每个标签取最高分；「第二名」只在别的标签里找，避免同一数字的多个模板互相压分
        best_by_label: dict[str, float] = {}
        for label, bucket in self.templates.items():
            for tpl in bucket:
                score = correlation(glyph, tpl)
                if score > best_by_label.get(label, -1.0):
                    best_by_label[label] = score
        if not best_by_label:
            return Match(None, 0.0)
        ranked = sorted(best_by_label.items(), key=lambda kv: kv[1], reverse=True)
        best_label, best_score = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        return Match(best_label, best_score, max(0.0, second))

    def learn_from_sum(self, glyphs: list[np.ndarray], values: list[int | None], total: int | None) -> list[Match]:
        """三瓶数字里若有两个已识别、且知道总和，就把第三个学下来。"""
        matches = [self.classify(g) for g in glyphs]
        if total is None or len(glyphs) != 3:
            return matches
        known = [(i, values[i]) for i in range(3) if values[i] is not None]
        if len(known) == 2:
            missing_index = ({0, 1, 2} - {i for i, _ in known}).pop()
            want = total - sum(v for _, v in known)
            if 1 <= want <= 9:
                self.add(str(want), glyphs[missing_index])
                matches[missing_index] = Match(str(want), 1.0)
        return matches

    # ---------- 存取 ----------
    def to_json(self) -> dict:
        data: dict[str, list[str]] = {}
        for label, bucket in self.templates.items():
            encoded = []
            for tpl in bucket:
                img = Image.fromarray((np.clip(tpl, 0, 1) * 255).astype(np.uint8))
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                encoded.append(base64.b64encode(buf.getvalue()).decode("ascii"))
            data[label] = encoded
        return {"version": 1, "size": GLYPH_SIZE, "templates": data}

    @classmethod
    def from_json(cls, raw: dict) -> "GlyphLibrary":
        lib = cls()
        for label, encoded in (raw.get("templates") or {}).items():
            for item in encoded:
                img = Image.open(io.BytesIO(base64.b64decode(item))).convert("L")
                lib.templates.setdefault(str(label), []).append(
                    np.asarray(img, dtype=np.float32) / 255.0
                )
        return lib

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_json(), ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "GlyphLibrary":
        if not path.exists():
            return cls()
        try:
            return cls.from_json(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            return cls()


# ---------- 从截图里抠字形（3200x2000 坐标，比例如变了先按比例缩放）----------
COIN_BOX = (235, 770, 200, 130)
BOTTLE_BOX = (1340, 490, 520, 230)
BASE_SIZE = (3200, 2000)


def _scaled_box(box: tuple[int, int, int, int], size: tuple[int, int]) -> tuple[int, int, int, int]:
    s = size[0] / BASE_SIZE[0]
    return (round(box[0] * s), round(box[1] * s), round(box[2] * s), round(box[3] * s))


def _crop(img: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    x, y, w, h = _scaled_box(box, img.size)
    return img.crop((x, y, x + w, y + h))


def coin_mask(img: Image.Image) -> np.ndarray:
    crop = _crop(img, COIN_BOX).convert("L")
    return np.asarray(crop).astype(np.int16) > 175


def bottle_mask(img: Image.Image) -> np.ndarray:
    crop = _crop(img, BOTTLE_BOX).convert("RGB")
    arr = np.asarray(crop).astype(np.int16)
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    cream = (r > 190) & (g > 185) & (b > 165)
    red = (r > 150) & (g < 70) & (b < 90)
    return cream | red


def coin_glyphs(img: Image.Image) -> list[np.ndarray]:
    return split_glyph_columns(coin_mask(img))


def bottle_glyphs(img: Image.Image) -> list[np.ndarray]:
    return split_glyph_columns(bottle_mask(img), min_height=40, max_height=220)


def bottle_cell_glyphs(img: Image.Image) -> list[np.ndarray]:
    """三瓶头上的数字：把瓶头区域横着三等分，每格里取最大的字形。

    这样不会把旁边的红字/装饰当成数字，也不会漏掉某一瓶。
    """
    mask = bottle_mask(img)
    _h, width = mask.shape
    cells: list[np.ndarray] = []
    for i in range(3):
        left = width * i // 3
        right = width * (i + 1) // 3
        sub = mask[:, left:right]
        pieces = split_glyph_columns(sub, min_height=40, max_height=220)
        if not pieces:
            continue
        cells.append(max(pieces, key=lambda p: p.shape[0] * p.shape[1]))
    return cells


def split_glyph_columns(mask: np.ndarray, min_width: int = 8, min_height: int = 40, max_height: int = 240) -> list[np.ndarray]:
    """按列投影把一行数字切成单个字形（返回原始二值块列表）。"""
    cols = mask.sum(axis=0)
    runs: list[tuple[int, int]] = []
    start = None
    for i, v in enumerate(cols):
        if v > 1 and start is None:
            start = i
        elif v <= 1 and start is not None:
            if i - start >= min_width:
                runs.append((start, i))
            start = None
    if start is not None and len(cols) - start >= min_width:
        runs.append((start, len(cols)))
    out = []
    for a, b in runs:
        rows = np.nonzero(mask[:, a:b].sum(axis=1) > 1)[0]
        if len(rows) == 0:
            continue
        top, bottom = int(rows.min()), int(rows.max()) + 1
        height = bottom - top
        if height < min_height or height > max_height:
            continue
        out.append(mask[top:bottom, a:b])
    return out
