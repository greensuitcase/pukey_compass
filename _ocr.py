"""OCR 后端选择与区域裁剪识别。

后端顺序：
    1. N.E.K.O 宿主自带的 RapidOCR（``plugin.plugins._shared.rapidocr``）；
    2. Windows 自带 ``winsdk`` 的 ``Windows.Media.Ocr``（中文识别需要系统语言包）；
    3. 都没有 -> ``None``，调用方在结果里注明 ``ocr=unavailable``。

坐标系约定：所有标定区域都基于 3200x2000 的 16:10 全屏画面，实际截图大小
不同时按比例缩放。
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import logging
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from PIL import Image

logger = logging.getLogger(__name__)

#: 标定基准分辨率（calib/ 里的截图都是这个尺寸）
BASE_WIDTH = 3200
BASE_HEIGHT = 2000

#: 整图 OCR 前把长边缩到这个上限，过大的图会丢小字
MAX_LONG_EDGE = 2400

#: 声明区域（按 3200 基准算面积）小于这个值才转灰度；大区域转灰度反而会丢字
GRAYSCALE_AREA_LIMIT = 30_000

#: 区域放大倍数
REGION_ZOOM = 2

REGION_KEYS = ("coin", "level", "drunk", "candles", "hand", "round")

#: 默认标定区域，基于 3200x2000；用 ``set_regions`` 覆盖
DEFAULT_REGIONS: Dict[str, List[int]] = {
    "coin": [340, 400, 190, 110],
    "level": [660, 620, 480, 170],
    "drunk": [930, 780, 160, 70],
    "candles": [450, 950, 1000, 100],
    "hand": [450, 1035, 1000, 160],
    "round": [2300, 395, 320, 90],
}

_UNSET = object()
_BACKEND: Any = _UNSET


# ──────────────────────────────────────────────────────────────
# 后端
# ──────────────────────────────────────────────────────────────
class _RapidBackend:
    """包住宿主 ``RapidOcrBackend`` 的薄适配层。"""

    name = "rapidocr"

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def read(self, image: Image.Image) -> List[Dict[str, Any]]:
        result: Any = None
        extract_boxes = getattr(self._inner, "extract_text_with_boxes", None)
        if callable(extract_boxes):
            try:
                result = extract_boxes(image)
            except Exception as exc:  # 不同版本签名可能不一样
                logger.debug("RapidOCR extract_text_with_boxes 失败：%s", exc)
                result = None
        if result is None:
            extract_text = getattr(self._inner, "extract_text", None)
            if callable(extract_text):
                try:
                    text = extract_text(image)
                except Exception as exc:
                    logger.debug("RapidOCR extract_text 失败：%s", exc)
                    return []
                if text:
                    return [
                        {
                            "text": str(text),
                            "x": 0,
                            "y": 0,
                            "w": image.width,
                            "h": image.height,
                        }
                    ]
            return []
        return _normalize_rapid_result(result, image)


def _normalize_rapid_result(result: Any, image: Image.Image) -> List[Dict[str, Any]]:
    """把 RapidOCR 各种返回形状统一成 [{text, x, y, w, h}]。"""
    boxes: Any = result
    if isinstance(result, tuple):
        # 常见形式：(text, boxes)
        for item in result:
            if isinstance(item, (list, tuple)):
                boxes = item
                break
    items: List[Dict[str, Any]] = []
    if isinstance(boxes, Mapping):
        boxes = [boxes]
    if not isinstance(boxes, (list, tuple)):
        text = getattr(result, "text", None)
        if isinstance(result, str):
            text = result
        if text:
            items.append({"text": str(text), "x": 0, "y": 0, "w": image.width, "h": image.height})
        return items

    for box in boxes:
        if isinstance(box, Mapping):
            text = box.get("text") or box.get("content")
            left = box.get("left", box.get("x", 0))
            top = box.get("top", box.get("y", 0))
            right = box.get("right")
            bottom = box.get("bottom")
            width = box.get("w", box.get("width"))
            height = box.get("h", box.get("height"))
        else:
            text = getattr(box, "text", None)
            rect = getattr(box, "rect", None) or getattr(box, "bounding_rect", None)
            left = getattr(box, "left", None)
            top = getattr(box, "top", None)
            right = getattr(box, "right", None)
            bottom = getattr(box, "bottom", None)
            width = getattr(box, "w", None)
            height = getattr(box, "h", None)
            if rect is not None:
                left, top = getattr(rect, "x", left), getattr(rect, "y", top)
                width, height = getattr(rect, "width", width), getattr(rect, "height", height)
        if not text:
            continue
        try:
            x = int(round(float(left or 0)))
            y = int(round(float(top or 0)))
            if width is not None:
                w = int(round(float(width)))
            elif right is not None:
                w = int(round(float(right))) - x
            else:
                w = 0
            if height is not None:
                h = int(round(float(height)))
            elif bottom is not None:
                h = int(round(float(bottom))) - y
            else:
                h = 0
        except (TypeError, ValueError):
            x = y = w = h = 0
        items.append({"text": str(text), "x": x, "y": y, "w": w, "h": h})
    return items


def _await_ocr(operation: Any) -> Any:
    """winsdk 的 IAsyncOperation 只能在事件循环里 await，这里同步等结果。"""
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        async def _run() -> Any:
            return await operation

        return asyncio.run(_run())

    # 已经处在事件循环里（正常不会走到：调用方都在线程里跑 OCR）：
    # 换一个线程 + 新的事件循环执行，避免死锁。
    import concurrent.futures

    def _worker() -> Any:
        async def _run() -> Any:
            return await operation

        return asyncio.run(_run())

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_worker).result()



class _RapidOnnxBackend:
    """直接用宿主自带的 ``rapidocr_onnxruntime``（N.E.K.O. 打包了它，但没有 winsdk）。"""

    name = "rapidocr"

    def __init__(self) -> None:
        # 线程数：之前限成 2 线程是把帧率拖到 70 秒/帧的元凶（本机 24 逻辑核）。
        # 恢复 ONNX Runtime 默认（按核数自动开线程池）；OCR 只在后台线程里跑，不挡宿主。
        from rapidocr_onnxruntime import RapidOCR

        self._ocr = RapidOCR()

    def read(self, image):
        import numpy as np

        arr = np.asarray(image.convert("RGB"))[:, :, ::-1]  # BGR
        try:
            res, _elapse = self._ocr(arr)
        except Exception as exc:
            logger.debug("RapidOCR(onnx) 识别失败：%s", exc)
            return []
        items = []
        for row in (res or []):
            try:
                box, text = row[0], row[1]
                xs = [float(pt[0]) for pt in box]
                ys = [float(pt[1]) for pt in box]
                items.append({
                    "text": str(text),
                    "x": int(min(xs)), "y": int(min(ys)),
                    "w": int(max(xs) - min(xs)), "h": int(max(ys) - min(ys)),
                })
            except Exception:
                continue
        return items


class _WinSdkBackend:
    """Windows 自带的 Windows.Media.Ocr（winsdk）。"""

    name = "winsdk"

    def __init__(self) -> None:
        from winsdk.windows.globalization import Language
        from winsdk.windows.media.ocr import OcrEngine

        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            for tag in ("zh-Hans", "zh-CN", "zh-Hant", "zh-TW"):
                try:
                    engine = OcrEngine.try_create_from_language(Language(tag))
                except Exception:
                    engine = None
                if engine is not None:
                    break
        if engine is None:
            raise RuntimeError("Windows OCR 引擎不可用（系统缺少中文 OCR 语言包）")
        self._engine = engine

    def read(self, image: Image.Image) -> List[Dict[str, Any]]:
        from winsdk.windows.graphics.imaging import (
            BitmapAlphaMode,
            BitmapPixelFormat,
            SoftwareBitmap,
        )
        from winsdk.windows.security.cryptography import CryptographicBuffer

        rgba = image.convert("RGBA")
        raw = rgba.tobytes()
        bgra = bytearray(len(raw))
        bgra[0::4] = raw[2::4]  # R -> B
        bgra[1::4] = raw[1::4]  # G -> G
        bgra[2::4] = raw[0::4]  # B -> R
        bgra[3::4] = raw[3::4]  # A -> A
        buffer = CryptographicBuffer.create_from_byte_array(bytes(bgra))
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            buffer,
            BitmapPixelFormat.BGRA8,
            rgba.width,
            rgba.height,
            BitmapAlphaMode.IGNORE,
        )
        result = _await_ocr(self._engine.recognize_async(bitmap))

        items: List[Dict[str, Any]] = []
        for line in result.lines:
            words = list(line.words)
            text = " ".join(word.text for word in words) if words else line.text
            if not text or not text.strip():
                continue
            if words:
                left = min(word.bounding_rect.x for word in words)
                top = min(word.bounding_rect.y for word in words)
                right = max(word.bounding_rect.x + word.bounding_rect.width for word in words)
                bottom = max(word.bounding_rect.y + word.bounding_rect.height for word in words)
                x, y, w, h = int(left), int(top), int(right - left), int(bottom - top)
            else:
                x = y = w = h = 0
            items.append({"text": text, "x": x, "y": y, "w": w, "h": h})
        return items


class _PowerShellBackend:
    """纯系统 OCR：调 PowerShell 的 Windows.Media.Ocr（不依赖 winsdk / rapidocr）。

    优先用常驻的 ocr_server.ps1（省掉每次 ~0.4s 的启动），坏了回退到一次性进程。
    """

    name = "windows-ocr"

    def __init__(self) -> None:
        self._script = Path(__file__).resolve().parent / "ocr_win.ps1"
        self._server_script = Path(__file__).resolve().parent / "ocr_server.ps1"
        self._proc = None
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._lock = threading.Lock()
        self._server_ok = None  # None=未试 / True / False

    # ---------- 常驻服务 ----------
    def _pump(self, proc) -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                self._queue.put(line)
        except Exception:
            pass
        finally:
            self._queue.put("")

    def _start_server(self) -> bool:
        if self._server_ok is False or not self._server_script.exists():
            return False
        if self._proc is not None and self._proc.poll() is None:
            return True
        try:
            self._proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(self._server_script)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", creationflags=0x08000000,
            )
            threading.Thread(target=self._pump, args=(self._proc,), daemon=True).start()
            # 等它把 OCR 引擎初始化完（第一行不会来，用一次空图探活）
            self._server_ok = True
            return True
        except Exception:
            self._server_ok = False
            self._proc = None
            return False

    def _stop_server(self) -> None:
        try:
            if self._proc is not None:
                if self._proc.poll() is None:
                    self._proc.kill()
                self._proc = None
        except Exception:
            pass
        self._server_ok = False

    # ---------- 对外 ----------
    def read(self, image):
        import tempfile

        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp.close()
        try:
            image.save(tmp.name, "PNG")
            with self._lock:
                if self._start_server():
                    try:
                        self._proc.stdin.write(tmp.name + "\n")  # type: ignore[union-attr]
                        self._proc.stdin.flush()  # type: ignore[union-attr]
                        line = self._queue.get(timeout=8)
                        if line:
                            return self._parse(line)
                        self._stop_server()
                    except Exception:
                        self._stop_server()
            return self._read_oneshot(tmp.name)
        finally:
            try:
                Path(tmp.name).unlink(missing_ok=True)
            except Exception:
                pass

    def _parse(self, out: str) -> list[dict]:
        out = (out or "").strip()
        if not out:
            return []
        try:
            data = json.loads(out)
        except Exception:
            return []
        if isinstance(data, dict):
            if data.get("error"):
                return []
            data = [data]
        words = []
        for item in data or []:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            words.append({"text": text, "x": int(item.get("x", 0)), "y": int(item.get("y", 0)),
                          "w": int(item.get("w", 0)), "h": int(item.get("h", 0))})
        return words

    def _read_oneshot(self, path: str) -> list[dict]:
        if not self._script.exists():
            raise RuntimeError("ocr_win.ps1 不存在")
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(self._script), "-Path", path],
            capture_output=True, text=True, timeout=30, creationflags=0x08000000,
        )
        return self._parse((proc.stdout or "").strip())


def _load_backend() -> Any:
    try:
        from plugin.plugins._shared.rapidocr.ocr_backends import RapidOcrBackend

        inner = RapidOcrBackend()
        available = getattr(inner, "is_available", None)
        if not callable(available) or available():
            return _RapidBackend(inner)
        logger.info("RapidOCR 已安装但当前不可用，回退 winsdk OCR")
    except Exception as exc:
        logger.debug("RapidOCR 不可用：%s", exc)

    try:
        return _RapidOnnxBackend()
    except Exception as exc:
        logger.debug("rapidocr_onnxruntime 不可用：%s", exc)

    try:
        return _WinSdkBackend()
    except Exception as exc:
        logger.warning("Windows OCR（winsdk）不可用：%s", exc)

    try:
        if (Path(__file__).resolve().parent / "ocr_win.ps1").exists():
            return _PowerShellBackend()
    except Exception as exc:
        logger.debug("PowerShell OCR 也不可用：%s", exc)
    return None


def get_backend(refresh: bool = False) -> Any:
    """返回 OCR 后端对象（有 ``read`` 方法），没有可用后端时返回 None。"""
    global _BACKEND
    if refresh:
        _BACKEND = _UNSET
    if _BACKEND is _UNSET:
        _BACKEND = _load_backend()
        if _BACKEND is not None:
            logger.info("OCR 后端：%s", _BACKEND.name)
    return _BACKEND


def backend_status() -> str:
    """给结果里用的后端名字：``rapidocr`` / ``winsdk`` / ``unavailable``。"""
    backend = get_backend()
    return getattr(backend, "name", "unavailable") if backend is not None else "unavailable"


# ──────────────────────────────────────────────────────────────
# 识别
# ──────────────────────────────────────────────────────────────
def _prepare_full(image: Image.Image) -> "tuple[Image.Image, float]":
    """整图 OCR 预处理：长边超过 2400 就等比缩小。返回 (image, scale)。"""
    longest = max(image.width, image.height)
    if longest <= MAX_LONG_EDGE:
        return image, 1.0
    scale = MAX_LONG_EDGE / float(longest)
    resized = image.resize(
        (max(1, int(round(image.width * scale))), max(1, int(round(image.height * scale)))),
        Image.LANCZOS,
    )
    return resized, scale


def _prepare_region(image: Image.Image, declared_area: int) -> Image.Image:
    """区域预处理：先放大 2x，小区域再转灰度。"""
    resized = image.resize(
        (max(1, image.width * REGION_ZOOM), max(1, image.height * REGION_ZOOM)),
        Image.LANCZOS,
    )
    if declared_area <= GRAYSCALE_AREA_LIMIT:
        resized = resized.convert("L").convert("RGB")
    return resized


def ocr_image(image: Image.Image) -> List[Dict[str, Any]]:
    """整图 OCR，返回 ``[{text, x, y, w, h}]``（坐标已换算回原图尺寸）。"""
    backend = get_backend()
    if backend is None or image is None:
        return []
    prepared, scale = _prepare_full(image)
    try:
        items = backend.read(prepared)
    except Exception as exc:
        logger.warning("整图 OCR 失败：%s", exc)
        return []
    result: List[Dict[str, Any]] = []
    for item in items or []:
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        result.append(
            {
                "text": text,
                "x": int(round(item.get("x", 0) / scale)) if scale else 0,
                "y": int(round(item.get("y", 0) / scale)) if scale else 0,
                "w": int(round(item.get("w", 0) / scale)) if scale else 0,
                "h": int(round(item.get("h", 0) / scale)) if scale else 0,
            }
        )
    return result


def read_regions(image: Image.Image, regions: Optional[Mapping[str, Sequence[int]]] = None) -> Dict[str, str]:
    """按区域裁剪识别，返回 ``{key: 文本（多行用换行分隔）}``。"""
    active = dict(regions or DEFAULT_REGIONS)
    result: Dict[str, str] = {str(key): "" for key in active.keys()}
    backend = get_backend()
    if backend is None or image is None:
        return result

    scale_x = image.width / float(BASE_WIDTH)
    scale_y = image.height / float(BASE_HEIGHT)

    for key, rect in active.items():
        rect_values = normalize_rect(rect)
        if rect_values is None:
            logger.debug("区域 %s 无效：%r", key, rect)
            continue
        x, y, w, h = rect_values
        left = int(round(x * scale_x))
        top = int(round(y * scale_y))
        right = int(round((x + w) * scale_x))
        bottom = int(round((y + h) * scale_y))
        left = max(0, min(left, image.width))
        top = max(0, min(top, image.height))
        right = max(0, min(right, image.width))
        bottom = max(0, min(bottom, image.height))
        if right - left < 8 or bottom - top < 8:
            continue
        crop = image.crop((left, top, right, bottom))
        prepared = _prepare_region(crop, declared_area=w * h)
        try:
            items = backend.read(prepared)
        except Exception as exc:
            logger.debug("区域 %s OCR 失败：%s", key, exc)
            continue
        lines = [str(item.get("text", "")).strip() for item in items or []]
        result[str(key)] = "\n".join(line for line in lines if line)
    return result


# ──────────────────────────────────────────────────────────────
# 区域配置读写
# ──────────────────────────────────────────────────────────────
def normalize_rect(value: Any) -> Optional[List[int]]:
    """把 [x, y, w, h] 校验成四个非负整数，非法返回 None。"""
    if isinstance(value, str):
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        rect = [int(round(float(item))) for item in value]
    except (TypeError, ValueError):
        return None
    if rect[0] < 0 or rect[1] < 0 or rect[2] <= 0 or rect[3] <= 0:
        return None
    return rect


def load_regions(path: Any, defaults: Optional[Mapping[str, Sequence[int]]] = None) -> Dict[str, List[int]]:
    """读 regions.json，缺失/损坏时回退默认区域。"""
    regions: Dict[str, List[int]] = {
        str(key): list(value) for key, value in (defaults or DEFAULT_REGIONS).items()
    }
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return regions
    if not isinstance(raw, dict):
        return regions
    # 兼容 {"regions": {...}} 的写法
    if isinstance(raw.get("regions"), dict):
        raw = raw["regions"]
    for key, value in raw.items():
        if key not in regions:
            continue
        rect = normalize_rect(value)
        if rect is not None:
            regions[key] = rect
    return regions


def save_regions(path: Any, regions: Mapping[str, Sequence[int]]) -> Dict[str, List[int]]:
    """写 regions.json（扁平结构：coin / level / drunk / candles / hand / round）。"""
    cleaned: Dict[str, List[int]] = {}
    for key in REGION_KEYS:
        if key not in regions:
            continue
        rect = normalize_rect(regions[key])
        if rect is not None:
            cleaned[key] = rect
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return cleaned
