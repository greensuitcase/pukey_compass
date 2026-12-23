"""Windows 窗口查找与截图（DPI 感知；mss 优先，PIL.ImageGrab 兜底）。

只找《酒鬼女神》（Pukey Goddess Shot Trick）的窗口，不枚举/操作键鼠。
截图默认抓 **客户区**（游戏实际渲染区域），避免窗口边框影响标定坐标。
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from typing import List, Optional, Tuple

from PIL import Image

logger = logging.getLogger(__name__)

try:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
except (OSError, AttributeError):  # 非 Windows 环境下 import 不炸，函数调用时再报错
    user32 = None  # type: ignore[assignment]
    kernel32 = None  # type: ignore[assignment]

#: 游戏进程名关键词（exe 可能带 -Win64-Shipping 后缀）
PROCESS_KEYWORDS = (
    "pukey_goddess_shot_trick",
    "pukey-goddess",
    "pukeygoddess",
    "pukey goddess",
)

#: 窗口标题关键词
TITLE_KEYWORDS = (
    "酒鬼女神",
    "pukey goddess",
    "pukey",
    "酒诡",
)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_DPI_READY = False


def _require_windows() -> None:
    if user32 is None or kernel32 is None:
        raise OSError("当前不是 Windows 环境，无法查找窗口/截图")


def ensure_dpi_awareness() -> None:
    """让进程对高 DPI 显示器也能拿到真实像素坐标。"""
    global _DPI_READY
    if _DPI_READY:
        return
    _DPI_READY = True
    _require_windows()
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception as exc:
        logger.debug("设置 DPI 感知失败：%s", exc)


try:
    _EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
except AttributeError:  # 非 Windows 环境（CI）下 import 不炸
    _EnumWindowsProc = None  # type: ignore[assignment]


def _enum_visible_windows() -> List[int]:
    _require_windows()
    windows: List[int] = []

    def _callback(hwnd, _lparam):  # type: ignore[no-untyped-def]
        try:
            if user32.IsWindowVisible(hwnd):
                windows.append(int(hwnd))
        except Exception:
            pass
        return True

    user32.EnumWindows(_EnumWindowsProc(_callback), 0)
    return windows


def get_window_title(hwnd: int) -> str:
    _require_windows()
    try:
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value
    except Exception:
        return ""


def get_window_pid(hwnd: int) -> int:
    _require_windows()
    pid = wintypes.DWORD(0)
    try:
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    except Exception:
        return 0
    return int(pid.value)


def get_process_name(pid: int) -> str:
    """返回进程可执行文件完整路径（拿不到就空串）。"""
    _require_windows()
    if pid <= 0:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(2048)
        buffer = ctypes.create_unicode_buffer(2048)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        return ""
    except Exception:
        return ""
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:
            pass


def find_game_window() -> Optional[int]:
    """按进程名/窗口标题找游戏窗口，返回 hwnd；找不到返回 None。"""
    try:
        ensure_dpi_awareness()
    except OSError:
        raise
    best: Optional[Tuple[int, int]] = None
    for hwnd in _enum_visible_windows():
        title = get_window_title(hwnd).strip()
        pid = get_window_pid(hwnd)
        exe_path = get_process_name(pid).lower()
        exe_name = exe_path.rsplit("\\", 1)[-1]
        score = 0
        if exe_name and any(keyword in exe_name for keyword in PROCESS_KEYWORDS):
            score = 2
        elif title and any(keyword in title.lower() for keyword in TITLE_KEYWORDS):
            score = 1
        if score and (best is None or score > best[0]):
            best = (score, hwnd)
    if best is None:
        logger.debug("没有找到酒鬼女神游戏窗口")
        return None
    return best[1]


def find_window_for_pid(pid: int) -> Optional[int]:
    """找指定进程的第一个可见顶层窗口。"""
    for hwnd in _enum_visible_windows():
        if get_window_pid(hwnd) == pid:
            return hwnd
    return None


def get_window_rect(hwnd: int) -> "Tuple[int, int, int, int]":
    """窗口外框（含边框）屏幕坐标 (left, top, right, bottom)。"""
    _require_windows()
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise OSError(f"GetWindowRect 失败：hwnd={hwnd}")
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def get_client_rect(hwnd: int) -> Optional["Tuple[int, int, int, int]"]:
    """客户区（游戏渲染区域）屏幕坐标；拿不到返回 None。"""
    _require_windows()
    client = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(client)):
        return None
    origin = wintypes.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    width = int(client.right - client.left)
    height = int(client.bottom - client.top)
    if width <= 0 or height <= 0:
        return None
    left, top = int(origin.x), int(origin.y)
    return left, top, left + width, top + height


def window_size(hwnd: int) -> "Tuple[int, int]":
    """返回截取区域尺寸（优先客户区）。"""
    box = get_client_rect(hwnd) or get_window_rect(hwnd)
    return box[2] - box[0], box[3] - box[1]


def _grab_box(left: int, top: int, width: int, height: int) -> Image.Image:
    """抓屏幕一块矩形，mss 优先，失败回退 PIL.ImageGrab。"""
    try:
        import mss  # type: ignore[import-not-found]

        with mss.mss() as sct:
            shot = sct.grab(
                {
                    "left": int(left),
                    "top": int(top),
                    "width": int(width),
                    "height": int(height),
                }
            )
        return Image.frombytes("RGB", (shot.width, shot.height), shot.bgra, "raw", "BGRX")
    except Exception as exc:
        logger.debug("mss 截图不可用，回退 ImageGrab：%s", exc)

    from PIL import ImageGrab

    return ImageGrab.grab(
        bbox=(int(left), int(top), int(left + width), int(top + height)),
        all_screens=True,
    )


def capture_window(hwnd: int, client_area: bool = True) -> Image.Image:
    """截取指定窗口，返回 PIL.Image（默认只截客户区）。"""
    ensure_dpi_awareness()
    box: Optional[Tuple[int, int, int, int]] = None
    if client_area:
        box = get_client_rect(hwnd)
    if box is None:
        box = get_window_rect(hwnd)
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise OSError("游戏窗口尺寸为 0，可能已经最小化")
    # 优先 PrintWindow(PW_RENDERFULLCONTENT)：游戏被别的窗口挡住时也能截到内容
    shot = _print_window(hwnd, width, height)
    if shot is not None:
        return shot
    return _grab_box(left, top, width, height)


def _print_window(hwnd: int, width: int, height: int) -> Optional[Image.Image]:
    """用 PrintWindow 截窗口内容（不要求窗口在最前）；失败返回 None。"""
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hdc = user32.GetDC(hwnd)
        if not hdc:
            return None
        mdc = gdi32.CreateCompatibleDC(hdc)
        bmp = gdi32.CreateCompatibleBitmap(hdc, width, height)
        if not mdc or not bmp:
            user32.ReleaseDC(hwnd, hdc)
            return None
        old = gdi32.SelectObject(mdc, bmp)
        try:
            ok = user32.PrintWindow(hwnd, mdc, 2)  # 2 = PW_RENDERFULLCONTENT
        finally:
            gdi32.SelectObject(mdc, old)
        if not ok:
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mdc)
            user32.ReleaseDC(hwnd, hdc)
            return None

        class _BIH(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        bi = _BIH()
        bi.biSize = ctypes.sizeof(_BIH)
        bi.biWidth = width
        bi.biHeight = -height
        bi.biPlanes = 1
        bi.biBitCount = 32
        buf = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(mdc, bmp, 0, height, buf, ctypes.byref(bi), 0)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mdc)
        user32.ReleaseDC(hwnd, hdc)
        img = Image.frombuffer("RGBA", (width, height), buf, "raw", "BGRA", 0, 1).convert("RGB")
        # 全黑通常是某些独占全屏/D3D 窗口截不到，交给回退路径
        if img.getbbox() is None:
            return None
        return img
    except Exception as exc:  # noqa: BLE001
        logger.debug("PrintWindow 截屏失败：%s", exc)
        return None


def capture_fullscreen(monitor: int = 1) -> Image.Image:
    """截整个显示器（1 = 主显示器），用于没找到窗口时的手动排查。"""
    ensure_dpi_awareness()
    try:
        import mss  # type: ignore[import-not-found]

        with mss.mss() as sct:
            index = monitor if monitor < len(sct.monitors) else 1
            shot = sct.grab(sct.monitors[index])
        return Image.frombytes("RGB", (shot.width, shot.height), shot.bgra, "raw", "BGRX")
    except Exception as exc:
        logger.debug("mss 全屏截图不可用，回退 ImageGrab：%s", exc)

    from PIL import ImageGrab

    return ImageGrab.grab(all_screens=True)
