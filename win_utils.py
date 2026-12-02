"""Lightweight Windows OS helpers using pure ctypes and winreg (zero extra deps)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import webbrowser
import winreg

APP_RUN_NAME = "DynamicIslandApp"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

# Windows constants for non-intrusive overlay behavior
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080

# Process creation flags
DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", wintypes.BYTE),
        ("BatteryFlag", wintypes.BYTE),
        ("BatteryLifePercent", wintypes.BYTE),
        ("SystemStatusFlag", wintypes.BYTE),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),
        ("AnimationId", ctypes.c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.POINTER(_ACCENT_POLICY)),
        ("SizeOfData", ctypes.c_size_t),
    ]


def update_dwm_blur_region(
    hwnd: int,
    left: int,
    top: int,
    right: int,
    bottom: int,
    radius_px: int,
    enabled: bool,
    tint_abgr: int = 0,
) -> None:
    """Ensure any prior DWM/WCA blur or region override is cleared so layered alpha is exact."""
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.windll.user32
    set_wca = getattr(user32, "SetWindowCompositionAttribute", None)
    if set_wca is not None:
        accent = _ACCENT_POLICY(0, 0, 0, 0)
        data = _WINDOWCOMPOSITIONATTRIBDATA(19, ctypes.pointer(accent), ctypes.sizeof(accent))
        set_wca(hwnd, ctypes.byref(data))
    user32.SetWindowRgn(hwnd, None, True)


def get_battery_status() -> tuple[int | None, bool]:
    """Return (battery_percent, is_charging). Returns (None, False) if no battery."""
    if sys.platform != "win32":
        return None, False
    status = _SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return None, False
    percent = int(status.BatteryLifePercent)
    if percent > 100 or status.BatteryFlag == 128:
        return None, False
    charging = status.ACLineStatus == 1
    return percent, charging


def apply_overlay_exstyle(hwnd: int) -> None:
    """Mark window as a tool window that does not steal focus or show in Alt+Tab."""
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.windll.user32
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)


def set_no_activate(hwnd: int, no_activate: bool) -> None:
    """Toggle WS_EX_NOACTIVATE so keyboard-triggered opens can accept 1-9 / Esc keys."""
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.windll.user32
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    if no_activate:
        new_style = style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    else:
        new_style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_NOACTIVATE
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)


def get_foreground_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    return int(ctypes.windll.user32.GetForegroundWindow())


def restore_foreground_hwnd(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.windll.user32
    if user32.IsWindow(hwnd):
        user32.SetForegroundWindow(hwnd)


HOTKEY_PRESETS: dict[str, tuple[int, int]] = {
    "Ctrl+Space": (0x0002 | 0x4000, 0x20),       # MOD_CONTROL | MOD_NOREPEAT, VK_SPACE
    "Alt+Shift+Space": (0x0001 | 0x0004 | 0x4000, 0x20),
    "Ctrl+Shift+Space": (0x0002 | 0x0004 | 0x4000, 0x20),
    "Ctrl+Alt+Space": (0x0001 | 0x0002 | 0x4000, 0x20),
    "Alt+Space": (0x0001 | 0x4000, 0x20),
}


def register_global_hotkey(hwnd: int, hotkey_id: int, preferred: str) -> str | None:
    """Register a system-wide hotkey, falling back cleanly if already claimed."""
    if sys.platform != "win32" or not hwnd or preferred == "Disabled":
        return None
    user32 = ctypes.windll.user32
    user32.UnregisterHotKey(hwnd, hotkey_id)

    order = [preferred] + [k for k in ("Ctrl+Space", "Alt+Shift+Space", "Ctrl+Shift+Space") if k != preferred]
    for name in order:
        spec = HOTKEY_PRESETS.get(name)
        if not spec:
            continue
        mod, vk = spec
        if user32.RegisterHotKey(hwnd, hotkey_id, mod, vk):
            return name
    return None


def unregister_global_hotkey(hwnd: int, hotkey_id: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    ctypes.windll.user32.UnregisterHotKey(hwnd, hotkey_id)


def is_foreground_fullscreen(own_hwnd: int = 0) -> bool:
    """Check if the active foreground window covers the entire monitor (games/videos)."""
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32
    fg = user32.GetForegroundWindow()
    if not fg or fg == own_hwnd:
        return False

    # Ignore desktop / shell windows
    cls_buf = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(fg, cls_buf, 64)
    if cls_buf.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
        return False

    rect = wintypes.RECT()
    if not user32.GetWindowRect(fg, ctypes.byref(rect)):
        return False

    monitor = user32.MonitorFromWindow(fg, 2)  # MONITOR_DEFAULTTONEAREST
    if not monitor:
        return False
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not user32.GetMonitorInfoW(monitor, ctypes.byref(mi)):
        return False

    m = mi.rcMonitor
    return (
        rect.left <= m.left
        and rect.top <= m.top
        and rect.right >= m.right
        and rect.bottom >= m.bottom
    )


def find_chrome_executable() -> str | None:
    """Locate Google Chrome executable on Windows if installed."""
    candidates = [
        shutil.which("chrome"),
        shutil.which("chrome.exe"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return str(candidate)
    return None


def launch_target(action_type: str, target: str) -> bool:
    """Launch a URL, Chrome tab, application, or shell command cleanly."""
    target = (target or "").strip()
    if not target:
        return False

    try:
        if action_type == "chrome_url":
            chrome = find_chrome_executable()
            if chrome:
                subprocess.Popen(
                    [chrome, target],
                    creationflags=DETACHED_PROCESS,
                    close_fds=True,
                )
                return True
            webbrowser.open(target)
            return True

        if action_type == "url":
            webbrowser.open(target)
            return True

        if action_type == "app":
            if target.lower() == "chrome":
                chrome = find_chrome_executable()
                if chrome:
                    subprocess.Popen([chrome], creationflags=DETACHED_PROCESS, close_fds=True)
                    return True
            os.startfile(target)  # type: ignore[attr-defined]
            return True

        if action_type == "command":
            subprocess.Popen(
                target,
                shell=True,
                creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS,
                close_fds=True,
            )
            return True

        # Fallback: try opening via shell
        os.startfile(target)  # type: ignore[attr-defined]
        return True
    except OSError:
        return False


def is_startup_enabled() -> bool:
    """Check if Dynamic Island is registered in Windows Startup."""
    if sys.platform != "win32":
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, APP_RUN_NAME)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_startup_enabled(enabled: bool, script_path: Path) -> bool:
    """Register or remove Dynamic Island from Windows HKCU Run startup key."""
    if sys.platform != "win32":
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                pythonw = Path(sys.executable).with_name("pythonw.exe")
                exe = str(pythonw if pythonw.exists() else sys.executable)
                cmd = f'"{exe}" "{script_path}"'
                winreg.SetValueEx(key, APP_RUN_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
