"""Real app and website icon extraction + local disk/memory caching."""

from __future__ import annotations

from pathlib import Path
import os
import re
import shutil
import threading
from typing import Callable
import urllib.parse
import urllib.request

from PyQt6.QtCore import QFileInfo, QObject, Qt, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import QFileIconProvider

from win_utils import find_chrome_executable

ICONS_DIR = Path(__file__).resolve().parent / "icons"


def _resolve_app_executable(target: str) -> str | None:
    """Resolve common Windows app aliases or paths to a real executable for icon extraction."""
    raw = os.path.expandvars((target or "").strip().strip('"'))
    if not raw:
        return None

    low = raw.lower()
    if low == "chrome":
        return find_chrome_executable()
    if low in {"wt", "wt.exe"}:
        found = shutil.which("wt")
        if found and Path(found).exists():
            return found
        alias = Path.home() / "AppData/Local/Microsoft/WindowsApps/wt.exe"
        return str(alias) if alias.exists() else None
    if low in {"explorer", "explorer.exe"}:
        p = Path(r"C:\Windows\explorer.exe")
        return str(p) if p.exists() else None
    if low in {"code", "vscode"}:
        candidates = [
            Path.home() / "AppData/Local/Programs/Microsoft VS Code/Code.exe",
            Path(r"C:\Program Files\Microsoft VS Code\Code.exe"),
        ]
        for c in candidates:
            if c.exists():
                return str(c)

    p = Path(raw)
    if p.exists():
        return str(p)

    which_path = shutil.which(raw)
    if which_path and Path(which_path).exists():
        return which_path
    return None


def _is_dark_monochrome(pm: QPixmap) -> bool:
    """Detect dark icons (e.g. GitHub black octocat) that need a bright backing pill."""
    if pm.isNull():
        return False
    img = pm.scaled(16, 16, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation).toImage()
    opaque = 0
    bright = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if c.alpha() > 60:
                opaque += 1
                if c.lightness() > 85:
                    bright += 1
    if opaque == 0:
        return False
    return (bright / opaque) < 0.18


class IconLoader(QObject):
    """Caches real app & website icons in memory and on disk with zero UI-thread blocking."""

    icon_ready = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        ICONS_DIR.mkdir(parents=True, exist_ok=True)
        self._provider: QFileIconProvider | None = None
        self._cache: dict[str, tuple[QPixmap, bool]] = {}
        self._pending: set[str] = set()
        self._lock = threading.Lock()

    @staticmethod
    def _cap_pixmap(pm: QPixmap, max_px: int = 48) -> QPixmap:
        """Downscale oversized 256px shell icons to 48x48 to save ~96% icon RAM."""
        if pm.width() > max_px or pm.height() > max_px:
            return pm.scaled(
                max_px,
                max_px,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        return pm

    def get_icon(self, action_type: str, target: str) -> tuple[QPixmap | None, bool]:
        """Return (pixmap, needs_light_backing) if ready, or (None, False) while fetching."""
        key = f"{action_type}:{target}".strip()
        if not target:
            return None, False

        with self._lock:
            if key in self._cache:
                pm, light_bg = self._cache[key]
                return (pm if not pm.isNull() else None), light_bg

        if action_type == "app":
            exe_path = _resolve_app_executable(target)
            if exe_path:
                if self._provider is None:
                    self._provider = QFileIconProvider()
                pm = self._provider.icon(QFileInfo(exe_path)).pixmap(48, 48)
                if not pm.isNull():
                    pm = self._cap_pixmap(pm)
                    light_bg = _is_dark_monochrome(pm)
                    with self._lock:
                        self._cache[key] = (pm, light_bg)
                    return pm, light_bg
            with self._lock:
                self._cache[key] = (QPixmap(), False)
            return None, False

        if action_type in {"url", "chrome_url"}:
            domain = urllib.parse.urlparse(target).netloc.lower()
            if not domain:
                return None, False
            safe_name = re.sub(r"[^a-z0-9._-]", "_", domain)
            disk_path = ICONS_DIR / f"{safe_name}.png"
            if disk_path.exists():
                pm = QPixmap(str(disk_path))
                if not pm.isNull():
                    pm = self._cap_pixmap(pm)
                    light_bg = _is_dark_monochrome(pm)
                    with self._lock:
                        self._cache[key] = (pm, light_bg)
                    return pm, light_bg

            self._fetch_favicon_async(key, domain, disk_path)
            return None, False

        return None, False

    def _fetch_favicon_async(self, key: str, domain: str, disk_path: Path) -> None:
        with self._lock:
            if key in self._pending:
                return
            self._pending.add(key)

        def worker() -> None:
            urls = [
                f"https://www.google.com/s2/favicons?domain={domain}&sz=64",
                f"https://{domain}/favicon.ico",
            ]
            data: bytes | None = None
            for url in urls:
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=4) as resp:
                        raw = resp.read()
                    if raw and len(raw) > 80:
                        data = raw
                        break
                except Exception:
                    continue

            img = QImage()
            saved = bool(data and img.loadFromData(data) and img.width() >= 16 and img.save(str(disk_path), "PNG"))
            with self._lock:
                if not saved:
                    self._cache[key] = (QPixmap(), False)
                self._pending.discard(key)
            self.icon_ready.emit(key)

        threading.Thread(target=worker, daemon=True).start()
