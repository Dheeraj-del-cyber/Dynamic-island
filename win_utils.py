"""Lightweight Windows OS helpers using pure ctypes and winreg (zero extra deps)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from typing import Callable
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


class _DISPLAY_BRIGHTNESS(ctypes.Structure):
    _fields_ = [
        ("ucDisplayPolicy", ctypes.c_ubyte),
        ("ucACBrightness", ctypes.c_ubyte),
        ("ucDCBrightness", ctypes.c_ubyte),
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
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


def trim_working_set() -> None:
    """Ask Windows to trim cold initialization pages from the resident working set."""
    if sys.platform != "win32":
        return
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.K32EmptyWorkingSet.argtypes = [wintypes.HANDLE]
    k32.K32EmptyWorkingSet.restype = wintypes.BOOL
    k32.K32EmptyWorkingSet(k32.GetCurrentProcess())


class ForegroundEventHook:
    """Zero-polling Windows foreground change listener via SetWinEventHook."""

    def __init__(self, callback: Callable[[], None]) -> None:
        self._callback = callback
        self._hook: int | None = None
        self._proc = None

    def start(self) -> bool:
        if sys.platform != "win32" or self._hook:
            return bool(self._hook)
        user32 = ctypes.windll.user32
        hook_type = ctypes.WINFUNCTYPE(
            None,
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.HWND,
            ctypes.c_long,
            ctypes.c_long,
            wintypes.DWORD,
            wintypes.DWORD,
        )

        @hook_type
        def _cb(_h, _ev, _hwnd, _obj, _child, _tid, _ts):
            self._callback()

        self._proc = _cb
        user32.SetWinEventHook.restype = wintypes.HANDLE
        # EVENT_SYSTEM_FOREGROUND = 3, WINEVENT_OUTOFCONTEXT = 0
        self._hook = user32.SetWinEventHook(3, 3, None, self._proc, 0, 0, 0)
        return bool(self._hook)

    def stop(self) -> None:
        if sys.platform == "win32" and self._hook:
            u32 = ctypes.windll.user32
            u32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
            u32.UnhookWinEvent(self._hook)
            self._hook = None
            self._proc = None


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


def apply_acrylic_blur(
    hwnd: int,
    enable: bool,
    rect_px: tuple[int, int, int, int] | None = None,
    radius_px: int = 0,
    tint_abgr: int = 0x55141824,
) -> None:
    """Enable/disable Windows Acrylic backdrop blur clipped to a rounded pill region."""
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    try:
        set_wca = user32.SetWindowCompositionAttribute
    except AttributeError:
        return

    if enable and rect_px is not None:
        l, t, r, b = rect_px
        dia = max(2, int(radius_px * 2))
        hrgn = gdi32.CreateRoundRectRgn(int(l), int(t), int(r) + 1, int(b) + 1, dia, dia)
        if hrgn:
            if not user32.SetWindowRgn(hwnd, hrgn, True):
                gdi32.DeleteObject(hrgn)
        accent = _ACCENT_POLICY(4, 2, int(tint_abgr) & 0xFFFFFFFF, 0)  # ACCENT_ENABLE_ACRYLICBLURBEHIND
    else:
        user32.SetWindowRgn(hwnd, None, True)
        accent = _ACCENT_POLICY(0, 0, 0, 0)  # ACCENT_DISABLED

    data = _WINDOWCOMPOSITIONATTRIBDATA(19, ctypes.addressof(accent), ctypes.sizeof(accent))
    set_wca(hwnd, ctypes.byref(data))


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
            os.startfile(os.path.expandvars(target))  # type: ignore[attr-defined]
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
        os.startfile(os.path.expandvars(target))  # type: ignore[attr-defined]
        return True
    except OSError:
        return False


class BrightnessController:
    """Zero-COM laptop display brightness via direct kernel LCD DeviceIoControl (WMI fallback)."""

    _IOCTL_QUERY = 0x00230498
    _IOCTL_SET = 0x0023049C
    _INVALID_HANDLE = ctypes.c_void_p(-1).value

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._pending_level: int | None = None
        self._worker_started = False
        self._lcd_supported: bool | None = None

    @classmethod
    def _open_lcd(cls, access: int) -> int | None:
        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.DeviceIoControl.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        k32.DeviceIoControl.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        h = k32.CreateFileW(r"\\.\LCD", access, 3, None, 3, 0, None)
        if not h or h == cls._INVALID_HANDLE:
            return None
        return h

    def get_brightness(self) -> int | None:
        """Read current display brightness (0-100) in <0.1ms via \\\\.\\LCD."""
        if sys.platform != "win32":
            return None
        h = self._open_lcd(0x80000000)  # GENERIC_READ
        if h is not None:
            try:
                db = _DISPLAY_BRIGHTNESS()
                ret = wintypes.DWORD()
                ok = ctypes.windll.kernel32.DeviceIoControl(
                    h, self._IOCTL_QUERY, None, 0, ctypes.byref(db), ctypes.sizeof(db), ctypes.byref(ret), None
                )
                if ok:
                    self._lcd_supported = True
                    # Policy 1 = AC, 2 = DC, 3 = Both
                    val = db.ucDCBrightness if db.ucDisplayPolicy == 2 else db.ucACBrightness
                    return max(0, min(100, int(val)))
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        self._lcd_supported = False
        return self._wmi_get_brightness()

    def set_brightness(self, level: int) -> None:
        """Set display brightness immediately via \\\\.\\LCD (0.06ms) or async WMI fallback."""
        if sys.platform != "win32":
            return
        clamped = max(0, min(100, int(level)))
        if self._lcd_supported is not False:
            h = self._open_lcd(0xC0000000)  # GENERIC_READ | GENERIC_WRITE
            if h is not None:
                try:
                    db = _DISPLAY_BRIGHTNESS(3, clamped, clamped)
                    ret = wintypes.DWORD()
                    ok = ctypes.windll.kernel32.DeviceIoControl(
                        h, self._IOCTL_SET, ctypes.byref(db), ctypes.sizeof(db), None, 0, ctypes.byref(ret), None
                    )
                    if ok:
                        self._lcd_supported = True
                        return
                finally:
                    ctypes.windll.kernel32.CloseHandle(h)
            self._lcd_supported = False

        # Fallback only if \\.\LCD is unavailable
        with self._lock:
            self._pending_level = clamped
            if not self._worker_started:
                self._worker_started = True
                threading.Thread(target=self._wmi_worker_loop, daemon=True).start()
        self._event.set()

    @staticmethod
    def _wmi_get_brightness() -> int | None:
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            try:
                wmi = win32com.client.GetObject(r"winmgmts:\\.\root\wmi")
                items = list(wmi.InstancesOf("WmiMonitorBrightness"))
                if items:
                    return max(0, min(100, int(items[0].CurrentBrightness)))
            finally:
                pythoncom.CoUninitialize()
        except Exception:
            return None
        return None

    def _wmi_worker_loop(self) -> None:
        try:
            import pythoncom
            import win32com.client
        except ImportError:
            return

        pythoncom.CoInitialize()
        wmi = None
        try:
            while True:
                self._event.wait()
                while True:
                    with self._lock:
                        target = self._pending_level
                        self._pending_level = None
                        self._event.clear()
                    if target is None:
                        break
                    try:
                        if wmi is None:
                            wmi = win32com.client.GetObject(r"winmgmts:\\.\root\wmi")
                        for m in wmi.InstancesOf("WmiMonitorBrightnessMethods"):
                            in_params = m.Methods_("WmiSetBrightness").InParameters.SpawnInstance_()
                            in_params.Brightness = target
                            in_params.Timeout = 1
                            m.ExecMethod_("WmiSetBrightness", in_params)
                    except Exception:
                        wmi = None
                    with self._lock:
                        if self._pending_level is None:
                            break
        finally:
            pythoncom.CoUninitialize()


def send_media_key(vk_code: int) -> None:
    """Send a hardware media key event (Play/Pause, Next, Previous)."""
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    KEYEVENTF_KEYUP = 0x0002
    user32.keybd_event(vk_code, 0, 0, 0)
    user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, guid_str: str) -> "_GUID":
        import uuid as _uuid

        u = _uuid.UUID(guid_str)
        b = u.bytes_le
        g = cls()
        ctypes.memmove(ctypes.byref(g), b, 16)
        return g


class VolumeController:
    """Zero-dependency Windows Core Audio master volume & mute controller via ctypes COM."""

    _CLSID_MMDeviceEnumerator = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
    _IID_IMMDeviceEnumerator = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
    _IID_IAudioEndpointVolume = "{5CDF2C82-841E-4546-9722-0CF74078229A}"
    _CLSCTX_ALL = 23

    def __init__(self) -> None:
        self._ep_vol: ctypes.c_void_p | None = None
        self._com_init = False

    def _ensure_endpoint(self) -> ctypes.c_void_p | None:
        if sys.platform != "win32":
            return None
        if self._ep_vol is not None:
            return self._ep_vol

        ole32 = ctypes.windll.ole32
        if not self._com_init:
            ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
            self._com_init = True

        clsid_enum = _GUID.from_str(self._CLSID_MMDeviceEnumerator)
        iid_enum = _GUID.from_str(self._IID_IMMDeviceEnumerator)
        iid_vol = _GUID.from_str(self._IID_IAudioEndpointVolume)

        enum_ptr = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid_enum),
            None,
            self._CLSCTX_ALL,
            ctypes.byref(iid_enum),
            ctypes.byref(enum_ptr),
        )
        if hr != 0 or not enum_ptr.value:
            return None

        try:
            # IMMDeviceEnumerator::GetDefaultAudioEndpoint (vtable index 4)
            vtable_enum = ctypes.cast(enum_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            get_default = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
            )(vtable_enum[4])
            dev_ptr = ctypes.c_void_p()
            hr = get_default(enum_ptr, 0, 1, ctypes.byref(dev_ptr))  # eRender=0, eMultimedia=1
            if hr != 0 or not dev_ptr.value:
                return None

            try:
                # IMMDevice::Activate (vtable index 3)
                vtable_dev = ctypes.cast(dev_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                activate = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.POINTER(_GUID),
                    wintypes.DWORD,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                )(vtable_dev[3])
                ep_ptr = ctypes.c_void_p()
                hr = activate(dev_ptr, ctypes.byref(iid_vol), self._CLSCTX_ALL, None, ctypes.byref(ep_ptr))
                if hr == 0 and ep_ptr.value:
                    self._ep_vol = ep_ptr
                    return self._ep_vol
            finally:
                # Release IMMDevice (vtable index 2)
                vtable_dev = ctypes.cast(dev_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable_dev[2])(dev_ptr)
        finally:
            # Release IMMDeviceEnumerator (vtable index 2)
            vtable_enum = ctypes.cast(enum_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable_enum[2])(enum_ptr)

        return None

    def get_volume(self) -> tuple[int | None, bool]:
        """Return (volume_percent 0-100, is_muted)."""
        ep = self._ensure_endpoint()
        if not ep:
            return None, False
        try:
            vt = ctypes.cast(ep, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            get_scalar = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)
            )(vt[9])
            get_mute = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL)
            )(vt[15])
            level = ctypes.c_float()
            muted = wintypes.BOOL()
            if get_scalar(ep, ctypes.byref(level)) == 0:
                get_mute(ep, ctypes.byref(muted))
                return max(0, min(100, int(round(level.value * 100.0)))), bool(muted.value)
        except Exception:
            self._ep_vol = None
        return None, False

    def set_volume(self, level: int) -> None:
        """Set master volume (0-100) and unmute if raising above 0."""
        ep = self._ensure_endpoint()
        if not ep:
            return
        clamped = max(0, min(100, int(level)))
        try:
            vt = ctypes.cast(ep, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            set_scalar = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_float, ctypes.c_void_p
            )(vt[7])
            set_scalar(ep, ctypes.c_float(clamped / 100.0), None)
            if clamped > 0:
                set_mute = ctypes.WINFUNCTYPE(
                    ctypes.c_long, ctypes.c_void_p, wintypes.BOOL, ctypes.c_void_p
                )(vt[14])
                set_mute(ep, False, None)
        except Exception:
            self._ep_vol = None

    def toggle_mute(self) -> bool:
        """Toggle master mute and return new mute state."""
        ep = self._ensure_endpoint()
        if not ep:
            return False
        _, is_muted = self.get_volume()
        new_mute = not is_muted
        try:
            vt = ctypes.cast(ep, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            set_mute = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, wintypes.BOOL, ctypes.c_void_p
            )(vt[14])
            set_mute(ep, new_mute, None)
        except Exception:
            self._ep_vol = None
        return new_mute

    def close(self) -> None:
        if self._ep_vol is not None:
            try:
                vt = ctypes.cast(self._ep_vol, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])(self._ep_vol)
            except Exception:
                pass
            self._ep_vol = None

    def __del__(self) -> None:
        self.close()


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
                cmd = f'"{exe}" -B "{script_path}"'
                winreg.SetValueEx(key, APP_RUN_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
