# -*- coding: utf-8 -*-
"""连续看屏（事件驱动）：每 ~0.05s 抓一帧，只看关键区域的「亮字掩码」变没变。
没变 → 不 OCR；变了 → 交给已有的识别管线处理最新那一帧。
"""
from __future__ import annotations

import numpy as np
from PIL import Image

# 关键区域（以 3200x2000 为基准，按截图实际大小缩放）
REGIONS = {
    "hud":    (2140, 760, 700, 400),    # 右上 她/你 四格 + 血条
    "cups":   (1080, 480, 1100, 380),   # 三杯头顶的数字 / 问号
    "rules":  (240, 420, 1000, 330),    # 左上 梵诡规则条
    "hand":   (300, 1150, 2200, 700),   # 底部手牌 + 卡牌详情
    "dialog": (900, 80, 1500, 320),     # 顶部台词/提示
}

# 亮字掩码的异或占比阈值（占并集的比例）：超过才算这一区域变了
THRESHOLDS = {"hud": 0.18, "cups": 0.18, "rules": 0.20, "hand": 0.12, "dialog": 0.20}
BRIGHT = 165
_SIZE = (48, 28)


def _box(region, w, h):
    x, y, bw, bh = region
    sx, sy = w / 3200.0, h / 2000.0
    return (int(x * sx), int(y * sy), int((x + bw) * sx), int((y + bh) * sy))


def signature(shot: Image.Image) -> dict:
    """每个区域压成 48x28 的亮字掩码（uint8 0/1）。"""
    g = shot.convert("L")
    out = {}
    for name, reg in REGIONS.items():
        c = g.crop(_box(reg, *shot.size)).resize(_SIZE, Image.BILINEAR)
        out[name] = (np.asarray(c) >= BRIGHT).astype(np.uint8)
    return out


def changed(prev, cur, thresholds=None) -> list:
    """返回变化超过阈值的区域名；空列表 = 该帧不需要 OCR。"""
    thr = thresholds or THRESHOLDS
    res = []
    for name in REGIONS:
        a = prev.get(name)
        b = cur.get(name)
        if a is None or b is None or a.shape != b.shape:
            res.append(name)
            continue
        union = int((a | b).sum())
        if union == 0:
            continue
        xor = int((a ^ b).sum())
        if xor / union >= thr.get(name, 0.2):
            res.append(name)
    return res
