# -*- coding: utf-8 -*-
"""窗口消息级的鼠标 / 键盘输入（只发给《酒鬼女神》的窗口句柄）。

给两个「半自动」功能用：
  * 自动查看状态：点一下右侧「查看状态」→ 读四数 → 点「返回」；
  * 一键按建议：按建议的杯子位置发 ←/→ + Enter。

不抢系统鼠标（PostMessage 到窗口）；坐标用法是「客户区比例 0~1」，
由调用方用 1600×1000 的标定截图换算后传入（例如 x=1345/1600 → 0.84）。
"""
from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

logger = logging.getLogger(__name__)

try:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
except (OSError, AttributeError):  # 非 Windows（如 CI 的 Linux）下 import 不炸
    user32 = None  # type: ignore[assignment]

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
MK_LBUTTON = 0x0001

VK = {
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    "ENTER": 0x0D,
    "ESC": 0x1B,
    "SPACE": 0x20,
    "TAB": 0x09,
}


def client_size(hwnd) -> tuple[int, int]:
    rect = wintypes.RECT()
    try:
        if not user32.GetClientRect(int(hwnd), ctypes.byref(rect)):
            return 0, 0
    except Exception:
        return 0, 0
    return int(rect.right), int(rect.bottom)


def _lparam(x: int, y: int) -> int:
    return (int(y) << 16) | (int(x) & 0xFFFF)


def click(hwnd, nx: float, ny: float) -> bool:
    """按客户区比例（0~1）点一下左键。"""
    w, h = client_size(hwnd)
    if w <= 0 or h <= 0:
        return False
    x, y = int(w * nx), int(h * ny)
    lp = _lparam(x, y)
    try:
        user32.PostMessageW(int(hwnd), WM_MOUSEMOVE, 0, lp)
        time.sleep(0.05)
        user32.PostMessageW(int(hwnd), WM_LBUTTONDOWN, MK_LBUTTON, lp)
        time.sleep(0.06)
        user32.PostMessageW(int(hwnd), WM_LBUTTONUP, 0, lp)
    except Exception as exc:
        logger.debug("click 失败：%s", exc)
        return False
    return True


def key(hwnd, name: str, hold: float = 0.06) -> bool:
    """发一次按键（WM_KEYDOWN + WM_KEYUP）。name 用 VK 字典里的名字。"""
    vk = VK.get(str(name).upper())
    if not vk:
        return False
    sc = user32.MapVirtualKeyW(vk, 0)
    lp_down = 1 | (int(sc) << 16)
    lp_up = 1 | (int(sc) << 16) | (1 << 30) | (1 << 31)
    try:
        user32.PostMessageW(int(hwnd), WM_KEYDOWN, vk, ctypes.c_long(lp_down).value)
        time.sleep(hold)
        user32.PostMessageW(int(hwnd), WM_KEYUP, vk, ctypes.c_long(lp_up).value)
    except Exception as exc:
        logger.debug("key 失败：%s", exc)
        return False
    return True


def set_foreground(hwnd) -> bool:
    """把游戏窗口置前（开始盯盘 / 自动查看状态前调一次，减少截屏和点击丢焦）。"""
    try:
        h = int(hwnd)
        if user32.IsIconic(h):
            user32.ShowWindow(h, 9)  # SW_RESTORE
        user32.SetForegroundWindow(h)
        return True
    except Exception:
        return False
