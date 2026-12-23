# -*- coding: utf-8 -*-
"""诊断包导出：把运行环境、插件数据、宿主日志、截图和开发日志打成一个 zip。

出问题时让用户跑一次 ``export_logs``，把生成的 zip 发回来即可复现现场。
只用标准库，缺的目录自动跳过，绝不因为某个文件失败而整体炸掉。
"""
from __future__ import annotations

import logging
import os
import platform
import sys
import time
import zipfile
from pathlib import Path

MAX_FILE = 8 * 1024 * 1024        # 单文件上限 8MB
MAX_TOTAL = 30 * 1024 * 1024      # 整包上限 30MB（聊天里发得动）
MAX_FRAMES = 20                   # 最多带最近 20 张对局截图（转 jpg 压小）


def _plugin_version(plugin_dir: Path) -> str:
    try:
        text = (plugin_dir / "plugin.toml").read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("version") and "=" in line:
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return "?"


def _env_text(data_dir: Path, plugin_dir: Path) -> str:
    lines = [
        f"time: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"platform: {platform.platform()}",
        f"machine: {platform.machine()} / {platform.processor()}",
        f"python: {sys.version}",
        f"executable: {sys.executable}",
        f"cwd: {os.getcwd()}",
        f"plugin_dir: {plugin_dir}",
        f"data_dir: {data_dir}",
        f"plugin_version: {_plugin_version(plugin_dir)}",
    ]
    try:  # 屏幕分辨率（Windows），拿不到就算了
        import ctypes

        user32 = ctypes.windll.user32
        lines.append(f"screen: {user32.GetSystemMetrics(0)}x{user32.GetSystemMetrics(1)}")
    except Exception:
        pass
    for name in ("numpy", "PIL", "mss", "winocr", "rapidocr"):
        try:
            mod = __import__(name)
            lines.append(f"module {name}: {getattr(mod, '__version__', 'ok')}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"module {name}: MISSING ({exc.__class__.__name__})")
    for key in ("PUKEY_COMPASS_ART", "LOCALAPPDATA", "APPDATA"):
        if os.environ.get(key):
            lines.append(f"env {key}: {os.environ[key]}")
    return "\n".join(lines) + "\n"


def _collect_host_logs(limit: int = 4) -> list[Path]:
    """宿主日志：优先带插件名的，再补最常见的总日志/错误日志。"""
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        return []
    base = Path(root) / "N.E.K.O"
    if not base.is_dir():
        return []
    cutoff = time.time() - 7 * 86400
    mine: list[tuple[float, Path]] = []
    common: list[tuple[float, Path]] = []
    for path in base.rglob("*.log"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime < cutoff:
            continue
        low = path.name.lower()
        if "pukey" in low:
            mine.append((mtime, path))
        elif low in ("n.e.k.o_plugin.log", "n.e.k.o_plugin_error.log", "error.log"):
            common.append((mtime, path))
    mine.sort(reverse=True)
    common.sort(reverse=True)
    return [p for _, p in mine[:limit]] + [p for _, p in common[:2]]


def _frame_jpeg(path: Path, quality: int = 75) -> bytes | None:
    """把截图压成 jpg（有 PIL 才转，没有就返回 None）。"""
    try:
        from io import BytesIO

        from PIL import Image
    except Exception:  # noqa: BLE001
        return None
    try:
        img = Image.open(path).convert("RGB")
        img.thumbnail((1280, 800))
        buf = BytesIO()
        img.save(buf, "JPEG", quality=quality, optimize=True)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


def _collect_logger_files(logger: logging.Logger | None) -> list[Path]:
    out = []
    if logger is None:
        return out
    for handler in list(getattr(logger, "handlers", []) or []):
        name = getattr(handler, "baseFilename", None)
        if name and Path(name).is_file():
            out.append(Path(name))
    return out


def export_zip(
    data_dir: Path,
    plugin_dir: Path,
    logger: logging.Logger | None = None,
    stamp: str | None = None,
) -> dict:
    data_dir = Path(data_dir)
    plugin_dir = Path(plugin_dir)
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    out_dir = data_dir / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"pukey-compass-diag-{stamp}.zip"

    skipped: list[str] = []
    added: list[str] = []
    total = 0

    def add(zf: zipfile.ZipFile, path: Path, arc: str) -> None:
        nonlocal total
        try:
            if not path.is_file():
                return
            size = path.stat().st_size
            if size > MAX_FILE:
                skipped.append(f"{arc} (too big: {size // 1024}KB)")
                return
            if total + size > MAX_TOTAL:
                skipped.append(f"{arc} (budget)")
                return
            zf.write(path, arc)
            total += size
            added.append(arc)
        except OSError as exc:
            skipped.append(f"{arc} ({exc})")

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("env.txt", _env_text(data_dir, plugin_dir))

        # 1) 插件数据目录：运行时 json / 宿主落在 data 目录里的日志
        if data_dir.is_dir():
            for path in sorted(data_dir.rglob("*")):
                if path.is_file() and "exports" not in path.parts:
                    add(zf, path, f"data/{path.relative_to(data_dir)}")

        # 2) 插件目录下的小文件：配置/说明/知识库，方便分析配置问题
        for name in ("plugin.toml", "README.md", "card_catalog.json", "goal.json"):
            add(zf, plugin_dir / name, f"plugin/{name}")
        for name in ("knowledge/rules.json", "notes/game-mechanics.md"):
            add(zf, plugin_dir / name, f"plugin/{name}")

        # 3) 宿主日志 + 插件 logger 自己写的文件
        for idx, path in enumerate(_collect_logger_files(logger)):
            add(zf, path, f"logs/logger-{idx}-{path.name}")
        for idx, path in enumerate(_collect_host_logs()):
            add(zf, path, f"logs/host-{idx}-{path.name}")

        # 4) 开发期日志和最近对局截图（装到宿主机上时没有 _dev，自动跳过）
        dev = plugin_dir / "_dev" / "out"
        for name in ("experiment.log", "live.log", "advice.log", "now.png"):
            add(zf, dev / name, f"dev/{name}")
        watch = dev / "watch"
        if watch.is_dir():
            frames = sorted(
                (p for p in watch.glob("f*.png")),
                key=lambda p: p.stat().st_mtime if p.exists() else 0,
                reverse=True,
            )[:MAX_FRAMES]
            for path in frames:
                data = _frame_jpeg(path)
                if data is None:  # 没有 PIL 就原样带
                    add(zf, path, f"dev/watch/{path.name}")
                    continue
                if total + len(data) > MAX_TOTAL:
                    skipped.append(f"dev/watch/{path.name} (budget)")
                    continue
                arc = f"dev/watch/{path.stem}.jpg"
                zf.writestr(arc, data)
                total += len(data)
                added.append(arc)

    result = {
        "path": str(out_path),
        "bytes": out_path.stat().st_size,
        "files": len(added),
        "skipped": skipped[:20],
        "text": f"诊断包已导出（{len(added)} 个文件，{out_path.stat().st_size // 1024}KB）：{out_path}",
    }
    return result
