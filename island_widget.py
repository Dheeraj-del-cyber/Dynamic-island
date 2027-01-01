"""Main Dynamic Island floating pill widget with smooth spring animations."""

from __future__ import annotations

from ctypes import wintypes
from datetime import datetime
import math
from pathlib import Path
import sys
import time
from typing import Any, Callable
import urllib.parse
import uuid

from PyQt6.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QDragEnterEvent,
    QDropEvent,
    QFocusEvent,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
    QWheelEvent,
)
from PyQt6.QtWidgets import QApplication, QMenu, QWidget

from icon_loader import IconLoader
from media_utils import MediaController
from win_utils import (
    BrightnessController,
    ForegroundEventHook,
    VolumeController,
    apply_acrylic_blur,
    apply_overlay_exstyle,
    get_battery_status,
    get_foreground_hwnd,
    is_foreground_fullscreen,
    launch_target,
    register_global_hotkey,
    restore_foreground_hwnd,
    set_no_activate,
    unregister_global_hotkey,
)

COMPACT_PAD = 8
SHADOW_PAD = 26  # Extra transparent margin to allow spring overshoot & soft glow
HOTKEY_ID = 0xD101
WM_HOTKEY = 0x0312


def _qcolor(hex_str: str, alpha: int = 255) -> QColor:
    c = QColor(hex_str)
    if not c.isValid():
        c = QColor("#0B0B10")
    c.setAlpha(max(0, min(255, alpha)))
    return c


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


class DynamicIslandWidget(QWidget):
    """Frameless, low-power Dynamic Island overlay with customizable quick-launch tabs."""

    open_settings_requested = pyqtSignal()
    add_tab_requested = pyqtSignal()
    edit_tab_requested = pyqtSignal(int)
    remove_tab_requested = pyqtSignal(int)
    quit_requested = pyqtSignal()
    hotkey_status_changed = pyqtSignal(str, object)
    timer_finished = pyqtSignal(str)

    def __init__(
        self,
        config: dict[str, Any],
        on_config_changed: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self._on_config_changed = on_config_changed

        # Animation & interaction state
        self._progress: float = 0.0  # 0.0 = collapsed, 1.0 = expanded
        self._is_expanded: bool = False
        self._is_pinned: bool = False
        self._menu_open: bool = False
        self._hidden_by_fullscreen: bool = False
        self._manually_hidden: bool = False
        self._hovered_tab_idx: int = -1
        self._hovered_action: str = ""  # "pin", "add", "settings"
        self._flash_tab_idx: int = -1
        self._scroll_offset: float = 0.0
        self._max_scroll: float = 0.0

        # Hitboxes computed during paint for crisp pointer handling
        self._tab_rects: list[QRectF] = []
        self._tab_base_centers: list[float] = []
        self._tab_base_width: float = 76.0
        self._action_rects: dict[str, QRectF] = {}
        self._pad_y: int = COMPACT_PAD
        self._expanded_bounds_active: bool = False

        # macOS Dock magnification & Liquid Glass specular cursor tracking
        self._dock_mouse_x: float | None = None
        self._dock_scales: list[float] = []
        self._glass_cursor: QPointF | None = None

        # Drag-to-reorder & Acrylic state
        self._drag_tab_idx: int = -1
        self._drag_start_pos: QPointF | None = None
        self._dragging_tab: bool = False
        self._drag_reordered: bool = False
        self._last_acrylic_state: tuple[bool, int, int, int, int, int, int] | None = None
        self._shell_cache_pm: QPixmap | None = None
        self._shell_cache_key: tuple | None = None

        # Keyboard-launch mode (triggered via global hotkey, e.g. Ctrl+Space)
        self._keyboard_mode: bool = False
        self._kb_selected_idx: int = -1
        self._kb_opened_at: float = 0.0
        self._prev_fg_hwnd: int = 0
        self.active_hotkey: str | None = None

        self._icon_loader = IconLoader()
        self._icon_loader.icon_ready.connect(lambda _: self.update())

        # Cached clock & battery strings (updated only on minute/second boundary)
        self._time_str: str = ""
        self._date_str: str = ""
        self._battery_pct: int | None = None
        self._battery_charging: bool = False

        # Creative Solar Liquid brightness / System Volume control
        self._brightness_ctrl = BrightnessController()
        self._brightness: int | None = self._brightness_ctrl.get_brightness()
        self._brightness_read_at: float = time.monotonic()
        self._volume_ctrl = VolumeController()
        self._volume, self._volume_muted = self._volume_ctrl.get_volume()
        self._volume_read_at: float = time.monotonic()
        self._capsule_mode: str = "brightness" if self._brightness is not None else "volume"
        self._brightness_dragging: bool = False
        self._brightness_hover: str = ""  # "", "mode", "down", "track", "up"
        self._bright_capsule_rect: QRectF = QRectF()
        self._capsule_mode_rect: QRectF = QRectF()
        self._bright_track_rect: QRectF = QRectF()
        self._bright_down_rect: QRectF = QRectF()
        self._bright_up_rect: QRectF = QRectF()

        # Live Media (SMTC) & Quick Timer / Pomodoro state
        self._media = MediaController()
        self._media.media_updated.connect(self._on_media_updated)
        self._media_rects: dict[str, QRectF] = {}
        self._hovered_media_btn: str = ""
        self._wave_phase: float = 0.0
        self._music_player_mode: bool = False
        self._music_morph: float = 0.0
        self._music_morph_vel: float = 0.0
        self._music_morph_ts: float = 0.0
        self._art_scale: float = 1.0
        self._timeline_rect: QRectF = QRectF()
        self._timeline_dragging: bool = False
        self._timeline_hover: bool = False
        self._compact_music_morph: float = 0.0
        self._compact_music_vel: float = 0.0
        self._compact_music_ts: float = 0.0

        self._timer_total_sec: int = 0
        self._timer_remaining_sec: int = 0
        self._timer_running: bool = False
        self._timer_label: str = "Focus"
        self._timer_done_flash: bool = False
        self._timer_rects: dict[str, QRectF] = {}
        self._hovered_timer_btn: str = ""

        self._setup_window_flags()
        self._setup_animations_and_timers()
        self.apply_config(config)
        self._refresh_clock_and_battery()

    def _setup_window_flags(self) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if self.config["behavior"].get("always_on_top", True):
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)

    def _setup_animations_and_timers(self) -> None:
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._on_anim_value)
        self._anim.finished.connect(self._on_anim_finished)

        # 120Hz ProMotion physical spring state
        self._spring_target: float = 0.0
        self._spring_vel: float = 0.0
        self._spring_last_ts: float = 0.0
        self._spring_timer = QTimer(self)
        self._spring_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._spring_timer.setInterval(8)
        self._spring_timer.timeout.connect(self._tick_spring)

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self.expand)

        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.timeout.connect(self._maybe_collapse)

        self._clock_timer = QTimer(self)
        self._clock_timer.setSingleShot(True)
        self._clock_timer.timeout.connect(self._refresh_clock_and_battery)

        self._fullscreen_timer = QTimer(self)
        self._fullscreen_timer.timeout.connect(self._check_fullscreen)
        self._fg_hook = ForegroundEventHook(lambda: QTimer.singleShot(40, self._check_fullscreen))

        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._clear_flash)

        self._dock_timer = QTimer(self)
        self._dock_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._dock_timer.setInterval(8)
        self._dock_timer.timeout.connect(self._tick_dock_magnification)

        self._wave_timer = QTimer(self)
        self._wave_timer.setInterval(90)
        self._wave_timer.timeout.connect(self._tick_waveform)

        self._music_timer = QTimer(self)
        self._music_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._music_timer.setInterval(8)
        self._music_timer.timeout.connect(self._tick_music_morph)

        self._compact_music_timer = QTimer(self)
        self._compact_music_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._compact_music_timer.setInterval(8)
        self._compact_music_timer.timeout.connect(self._tick_compact_music_morph)

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._tick_countdown)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        hwnd = int(self.winId())
        apply_overlay_exstyle(hwnd)
        self._sync_hotkey()
        self._sync_acrylic_blur()
        self.update()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._fg_hook.stop()
        self._fullscreen_timer.stop()
        self._clock_timer.stop()
        self._hover_timer.stop()
        self._collapse_timer.stop()
        self._flash_timer.stop()
        self._dock_timer.stop()
        self._spring_timer.stop()
        self._anim.stop()
        self._wave_timer.stop()
        self._music_timer.stop()
        self._compact_music_timer.stop()
        self._countdown_timer.stop()
        self._media.stop()
        unregister_global_hotkey(int(self.winId()), HOTKEY_ID)
        super().closeEvent(event)

    def _sync_hotkey(self) -> None:
        if not self.winId():
            return
        preferred = self.config["behavior"].get("hotkey", "Ctrl+Space")
        self.active_hotkey = register_global_hotkey(int(self.winId()), HOTKEY_ID, preferred)
        self.hotkey_status_changed.emit(preferred, self.active_hotkey)

    def _sync_acrylic_blur(self) -> None:
        if not self.winId():
            return
        hwnd = int(self.winId())
        app_cfg = self.config["appearance"]
        frosted = bool(app_cfg.get("frosted_glass", False))
        pill = self._pill_rect(self._progress)
        if frosted and self.isVisible() and pill.height() >= 10.0:
            dpr = self.devicePixelRatioF()
            clamped_p = max(0.0, min(1.0, self._progress))
            rc = float(app_cfg.get("corner_radius_collapsed", 17))
            re = float(app_cfg.get("corner_radius_expanded", 26))
            radius = min(pill.height() / 2.0, _lerp(rc, re, clamped_p))
            l = int(round(pill.left() * dpr))
            t = int(round(pill.top() * dpr))
            r = int(round(pill.right() * dpr))
            b = int(round(pill.bottom() * dpr))
            rad = int(round(radius * dpr))
            bg_c = _qcolor(app_cfg.get("bg_color", "#141824"), int(app_cfg.get("bg_opacity", 165)))
            tint_abgr = (
                (min(180, bg_c.alpha()) << 24)
                | (bg_c.blue() << 16)
                | (bg_c.green() << 8)
                | bg_c.red()
            )
            state = (True, l, t, r, b, rad, tint_abgr)
            if state != self._last_acrylic_state:
                apply_acrylic_blur(hwnd, True, (l, t, r, b), rad, tint_abgr)
                self._last_acrylic_state = state
        elif self._last_acrylic_state is not None:
            apply_acrylic_blur(hwnd, False)
            self._last_acrylic_state = None

    def apply_config(self, config: dict[str, Any]) -> None:
        """Apply updated configuration live without restarting."""
        self.config = config
        beh = config["behavior"]

        # Update top-most flag only if changed
        want_top = bool(beh.get("always_on_top", True))
        has_top = bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        if want_top != has_top:
            self._setup_window_flags()
            if not self._manually_hidden and not self._hidden_by_fullscreen:
                self.show()

        self._reposition_window(expanded_mode=self._is_expanded or self._anim.state() == QVariantAnimation.State.Running)
        self._refresh_clock_and_battery()
        if self.isVisible():
            self._sync_hotkey()

        if beh.get("hide_in_fullscreen", True):
            if self._fg_hook.start():
                self._fullscreen_timer.stop()
            elif not self._fullscreen_timer.isActive():
                self._fullscreen_timer.start(2500)
        else:
            self._fg_hook.stop()
            self._fullscreen_timer.stop()
            if self._hidden_by_fullscreen:
                self._hidden_by_fullscreen = False
                if not self._manually_hidden:
                    self.show()

        show_media = bool(config["appearance"].get("show_media", True))
        self._media.set_enabled(show_media and not self._manually_hidden and not self._hidden_by_fullscreen)

        self._shell_cache_key = None
        self.update()
        self._sync_acrylic_blur()

    def _target_screen_geometry(self):
        screens = QApplication.screens()
        idx = int(self.config["behavior"].get("screen_index", 0))
        if 0 <= idx < len(screens):
            return screens[idx].geometry()
        primary = QApplication.primaryScreen()
        return primary.geometry() if primary else screens[0].geometry()

    def _activity_bar_active(self) -> bool:
        show_media = bool(self.config["appearance"].get("show_media", True))
        media_on = show_media and self._media.has_session and (self._media.is_playing or self._music_player_mode)
        timer_on = self._timer_remaining_sec > 0 or self._timer_done_flash
        return media_on or timer_on

    def _effective_expanded_height(self) -> float:
        base_eh = float(self.config["appearance"]["expanded_height"])
        bar_h = base_eh + (34.0 if self._activity_bar_active() else 0.0)
        player_h = max(bar_h, 206.0)
        return _lerp(bar_h, player_h, max(0.0, min(1.0, self._music_morph)))

    def _is_animating(self) -> bool:
        return self._spring_timer.isActive() or self._anim.state() == QVariantAnimation.State.Running

    def _reposition_window(self, expanded_mode: bool | None = None) -> None:
        app_cfg = self.config["appearance"]
        if expanded_mode is None:
            expanded_mode = self._is_expanded or self._is_animating()
        self._expanded_bounds_active = expanded_mode

        cw = int(app_cfg["collapsed_width"])
        ch = int(app_cfg["collapsed_height"])
        screen_geo = self._target_screen_geometry()
        offset_x = int(app_cfg.get("horizontal_offset", 0))
        top_margin = int(app_cfg.get("top_margin", 2))

        if expanded_mode:
            max_w = max(cw, int(app_cfg["expanded_width"]))
            max_h = max(ch, int(self._effective_expanded_height()))
            pad = SHADOW_PAD
            win_w = int(max_w * 1.08) + pad * 2
            win_h = int(max_h * 1.08) + pad * 2 + 12
        else:
            pad = COMPACT_PAD
            compact_music = self._compact_music_active() or self._compact_music_morph > 0.01
            target_cw = max(cw, 204) if compact_music else cw
            target_ch = max(ch, 38) if compact_music else ch
            win_w = max(60, target_cw) + pad * 2
            win_h = max(12, target_ch) + pad * 2

        self._pad_y = pad
        x = screen_geo.x() + (screen_geo.width() - win_w) // 2 + offset_x
        y = screen_geo.y() + top_margin - pad
        self.setGeometry(x, y, win_w, win_h)
        self._sync_acrylic_blur()

    def _compact_music_active(self) -> bool:
        return bool(self.config["appearance"].get("show_media", True)) and self._media.has_session and self._media.is_playing

    def _pill_rect(self, progress: float | None = None) -> QRectF:
        p = self._progress if progress is None else progress
        app_cfg = self.config["appearance"]
        cm = max(0.0, min(1.0, self._compact_music_morph))
        base_cw = float(app_cfg["collapsed_width"])
        base_ch = float(app_cfg["collapsed_height"])
        cw = _lerp(base_cw, max(base_cw, 196.0), cm)
        ch = _lerp(base_ch, max(base_ch, 34.0), cm)
        ew = float(app_cfg["expanded_width"])
        eh = self._effective_expanded_height()

        # Clamp width/height safely; allow slim top-edge handle line when idle
        w = max(50.0, _lerp(cw, ew, p))
        h = max(4.0, _lerp(ch, eh, p))
        x = (self.width() - w) / 2.0
        idle_drop = _lerp(0.0, 4.0, cm) if base_ch <= 16.0 else 0.0
        expand_drop = 8.0 if base_ch <= 16.0 else 0.0
        y = float(self._pad_y) + _lerp(idle_drop, expand_drop, max(0.0, p))
        return QRectF(x, y, w, h)

    def _clock_needed(self) -> bool:
        if self._manually_hidden or self._hidden_by_fullscreen:
            return False
        if self._is_expanded or self._is_animating():
            return True
        return float(self.config["appearance"].get("collapsed_height", 6)) >= 18.0 or self._compact_music_active()

    def _refresh_clock_and_battery(self) -> None:
        if not self._clock_needed():
            self._clock_timer.stop()
            return

        clock_cfg = self.config["clock"]
        now = datetime.now()
        use_24h = bool(clock_cfg.get("use_24h", False))
        show_sec = bool(clock_cfg.get("show_seconds", False))

        if use_24h:
            fmt = "%H:%M:%S" if show_sec else "%H:%M"
            self._time_str = now.strftime(fmt)
        else:
            fmt = "%I:%M:%S %p" if show_sec else "%I:%M %p"
            self._time_str = now.strftime(fmt).lstrip("0")

        date_fmt = clock_cfg.get("date_format", "%a, %b %d")
        try:
            self._date_str = now.strftime(date_fmt)
        except ValueError:
            self._date_str = now.strftime("%a, %b %d")

        if clock_cfg.get("show_battery", True):
            self._battery_pct, self._battery_charging = get_battery_status()
        else:
            self._battery_pct = None

        self.update()

        # Schedule next wakeup precisely; 0 wakeups when collapsed into minimal handle line
        if show_sec:
            delay_ms = max(200, 1000 - (now.microsecond // 1000) + 15)
        else:
            delay_ms = max(1000, (60 - now.second) * 1000 - (now.microsecond // 1000) + 50)
        self._clock_timer.start(delay_ms)

    def _check_fullscreen(self) -> None:
        if not self.config["behavior"].get("hide_in_fullscreen", True):
            return
        if self._manually_hidden:
            return
        is_fs = is_foreground_fullscreen(int(self.winId()))
        if is_fs and not self._hidden_by_fullscreen:
            self._hidden_by_fullscreen = True
            self._clock_timer.stop()
            self.hide()
        elif not is_fs and self._hidden_by_fullscreen:
            self._hidden_by_fullscreen = False
            self.show()
            self._refresh_clock_and_battery()

    def set_manually_hidden(self, hidden: bool) -> None:
        self._manually_hidden = hidden
        if hidden:
            self._clock_timer.stop()
            self._wave_timer.stop()
            self._media.set_enabled(False)
            self.hide()
        elif not self._hidden_by_fullscreen:
            self.show()
            self._refresh_clock_and_battery()
            self._media.set_enabled(bool(self.config["appearance"].get("show_media", True)))
            self._sync_waveform_timer()

    def expand(self) -> None:
        self._collapse_timer.stop()
        if (time.monotonic() - self._brightness_read_at) > 8.0 and not self._brightness_dragging:
            b = self._brightness_ctrl.get_brightness()
            if b is not None:
                self._brightness = b
            self._brightness_read_at = time.monotonic()
        if (time.monotonic() - self._volume_read_at) > 4.0 and not self._brightness_dragging:
            v, m = self._volume_ctrl.get_volume()
            if v is not None:
                self._volume, self._volume_muted = v, m
            self._volume_read_at = time.monotonic()
        if self._is_expanded and not self._is_animating():
            return
        self._is_expanded = True
        self._refresh_clock_and_battery()
        self._start_animation(1.0, expanding=True)

    def _capsule_available(self) -> tuple[bool, bool]:
        app_cfg = self.config["appearance"]
        can_b = bool(app_cfg.get("show_brightness", True)) and self._brightness is not None
        can_v = bool(app_cfg.get("show_volume", True)) and self._volume is not None
        return can_b, can_v

    def _active_capsule_mode(self) -> str | None:
        can_b, can_v = self._capsule_available()
        if self._capsule_mode == "volume" and can_v:
            return "volume"
        if self._capsule_mode == "brightness" and can_b:
            return "brightness"
        if can_b:
            return "brightness"
        if can_v:
            return "volume"
        return None

    def _set_capsule_value(self, level: int) -> None:
        clamped = max(0, min(100, int(level)))
        mode = self._active_capsule_mode()
        if mode == "volume":
            self._volume = clamped
            self._volume_muted = clamped == 0
            self._volume_read_at = time.monotonic()
            self._volume_ctrl.set_volume(clamped)
            self.update()
        elif mode == "brightness":
            self._set_brightness(clamped)

    def _get_capsule_value(self) -> int | None:
        mode = self._active_capsule_mode()
        if mode == "volume":
            return 0 if self._volume_muted else self._volume
        if mode == "brightness":
            return self._brightness
        return None

    def _toggle_capsule_mode(self) -> None:
        can_b, can_v = self._capsule_available()
        if can_b and can_v:
            self._capsule_mode = "volume" if self._active_capsule_mode() == "brightness" else "brightness"
            self.update()
        elif can_v:
            self._volume_muted = self._volume_ctrl.toggle_mute()
            self.update()

    # ── Live Media & Timer / Pomodoro Helpers ──────────────────────────────

    def _sync_waveform_timer(self) -> None:
        show_media = bool(self.config["appearance"].get("show_media", True))
        need_wave = (
            show_media
            and self._media.has_session
            and self._media.is_playing
            and not self._manually_hidden
            and not self._hidden_by_fullscreen
            and (self._is_expanded or float(self.config["appearance"].get("collapsed_height", 6)) >= 18.0)
        )
        if need_wave:
            if not self._wave_timer.isActive():
                self._wave_timer.start()
        else:
            self._wave_timer.stop()

    def _tick_waveform(self) -> None:
        self._wave_phase = (self._wave_phase + 0.48) % (math.tau * 4.0)
        target_art = 1.0 if self._media.is_playing else 0.85
        self._art_scale += (target_art - self._art_scale) * 0.22
        self.update()

    def _set_music_player_mode(self, enabled: bool) -> None:
        want = bool(enabled) and bool(self.config["appearance"].get("show_media", True)) and self._media.has_session
        if want == self._music_player_mode:
            return
        self._music_player_mode = want
        self._music_morph_ts = time.monotonic()
        if self._expanded_bounds_active:
            self._reposition_window(expanded_mode=True)
        if not self._music_timer.isActive():
            self._music_timer.start()

    @staticmethod
    def _step_spring(pos: float, vel: float, target: float, dt: float, w0: float, zeta: float) -> tuple[float, float]:
        sub_dt = dt * 0.5
        for _ in range(2):
            accel = -(w0 * w0) * (pos - target) - (2.0 * zeta * w0) * vel
            vel += accel * sub_dt
            pos += vel * sub_dt
        return pos, vel

    def _tick_music_morph(self) -> None:
        now = time.monotonic()
        dt = max(0.002, min(0.032, now - self._music_morph_ts))
        self._music_morph_ts = now

        target = 1.0 if self._music_player_mode else 0.0
        self._music_morph, self._music_morph_vel = self._step_spring(
            self._music_morph, self._music_morph_vel, target, dt, 20.0, 0.78 if target > 0.5 else 0.92
        )
        self._art_scale += ((1.0 if self._media.is_playing else 0.85) - self._art_scale) * 0.25

        if abs(self._music_morph - target) < 0.0015 and abs(self._music_morph_vel) < 0.02:
            self._music_morph, self._music_morph_vel = target, 0.0
            self._music_timer.stop()

        self._sync_acrylic_blur()
        self.update()

    def _seek_from_x(self, x: float) -> float:
        r = self._timeline_rect
        dur = self._media.duration_sec
        if r.width() <= 1.0 or dur <= 0.0:
            return 0.0
        ratio = max(0.0, min(1.0, (x - r.left()) / r.width()))
        return ratio * dur

    def _tick_compact_music_morph(self) -> None:
        now = time.monotonic()
        dt = max(0.002, min(0.032, now - self._compact_music_ts))
        self._compact_music_ts = now

        target = 1.0 if self._compact_music_active() else 0.0
        self._compact_music_morph, self._compact_music_vel = self._step_spring(
            self._compact_music_morph,
            self._compact_music_vel,
            target,
            dt,
            18.0,
            0.78 if target > 0.5 else 0.92,
        )

        if abs(self._compact_music_morph - target) < 0.0015 and abs(self._compact_music_vel) < 0.02:
            self._compact_music_morph, self._compact_music_vel = target, 0.0
            self._compact_music_timer.stop()
            if not self._expanded_bounds_active:
                self._reposition_window(expanded_mode=False)

        self._sync_acrylic_blur()
        self.update()

    def _on_media_updated(self) -> None:
        if not self._media.has_session and self._music_player_mode:
            self._set_music_player_mode(False)

        want_compact = self._compact_music_active()
        target_cm = 1.0 if want_compact else 0.0
        if abs(self._compact_music_morph - target_cm) > 0.002:
            if want_compact and not self._expanded_bounds_active:
                self._reposition_window(expanded_mode=False)
            self._compact_music_ts = time.monotonic()
            if not self._compact_music_timer.isActive():
                self._compact_music_timer.start()

        if self._expanded_bounds_active:
            self._reposition_window(expanded_mode=True)
        self._sync_waveform_timer()
        self.update()

    def start_timer(self, seconds: int, label: str = "Focus") -> None:
        self._timer_total_sec = max(1, int(seconds))
        self._timer_remaining_sec = self._timer_total_sec
        self._timer_label = label
        self._timer_running = True
        self._timer_done_flash = False
        self._countdown_timer.start()
        if self._expanded_bounds_active:
            self._reposition_window(expanded_mode=True)
        self.update()

    def toggle_timer_pause(self) -> None:
        if self._timer_remaining_sec <= 0:
            return
        self._timer_running = not self._timer_running
        if self._timer_running:
            self._countdown_timer.start()
        else:
            self._countdown_timer.stop()
        self.update()

    def stop_timer(self) -> None:
        self._countdown_timer.stop()
        self._timer_total_sec = 0
        self._timer_remaining_sec = 0
        self._timer_running = False
        self._timer_done_flash = False
        if self._expanded_bounds_active:
            self._reposition_window(expanded_mode=True)
        self.update()

    def _tick_countdown(self) -> None:
        if not self._timer_running or self._timer_remaining_sec <= 0:
            self._countdown_timer.stop()
            return
        self._timer_remaining_sec -= 1
        if self._timer_remaining_sec <= 0:
            self._timer_running = False
            self._countdown_timer.stop()
            self._timer_done_flash = True
            self.timer_finished.emit(self._timer_label)
            QApplication.beep()
            QTimer.singleShot(4500, self._clear_timer_done_flash)
        self.update()

    def _clear_timer_done_flash(self) -> None:
        self._timer_done_flash = False
        if self._expanded_bounds_active:
            self._reposition_window(expanded_mode=True)
        self.update()

    @staticmethod
    def _format_timer(seconds: int) -> str:
        m, s = divmod(max(0, int(seconds)), 60)
        h, m = divmod(m, 60)
        return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"

    def _set_brightness(self, level: int) -> None:
        clamped = max(0, min(100, int(level)))
        self._brightness = clamped
        self._brightness_read_at = time.monotonic()
        self._brightness_ctrl.set_brightness(clamped)
        self.update()

    def _brightness_from_x(self, x: float) -> int:
        r = self._bright_track_rect
        if r.width() <= 1.0:
            return 50
        ratio = max(0.0, min(1.0, (x - r.left()) / r.width()))
        return int(round(ratio * 100.0))

    def collapse(self, force: bool = False) -> None:
        if self._is_pinned and not force:
            return
        self._hover_timer.stop()
        was_kb = self._keyboard_mode
        prev_fg = self._prev_fg_hwnd
        self._exit_keyboard_mode()
        self._brightness_dragging = False
        self._timeline_dragging = False
        self._drag_tab_idx = -1
        self._drag_start_pos = None
        self._dragging_tab = False
        self._drag_reordered = False
        self._music_player_mode = False
        self._music_morph = 0.0
        self._music_morph_vel = 0.0
        self._music_timer.stop()
        if not self._is_expanded and not self._is_animating():
            return
        self._is_expanded = False
        self._hovered_tab_idx = -1
        self._hovered_action = ""
        self._hovered_media_btn = ""
        self._hovered_timer_btn = ""
        self._brightness_hover = ""
        self._brightness_dragging = False
        self._timeline_dragging = False
        self._drag_tab_idx = -1
        self._drag_start_pos = None
        self._dragging_tab = False
        self._drag_reordered = False
        self._dock_mouse_x = None
        self._start_animation(0.0, expanding=False)
        if was_kb and prev_fg:
            restore_foreground_hwnd(prev_fg)

    def toggle_expand(self) -> None:
        if self._is_expanded:
            self.collapse(force=True)
        else:
            self.expand()

    def _exit_keyboard_mode(self) -> None:
        if not self._keyboard_mode:
            return
        self._keyboard_mode = False
        self._kb_selected_idx = -1
        if self.winId():
            set_no_activate(int(self.winId()), True)

    def toggle_keyboard_mode(self) -> None:
        """Open/close via global hotkey with 1-9 instant launch & arrow navigation."""
        if self._is_expanded and self._keyboard_mode:
            self.collapse(force=True)
            return

        if self._manually_hidden:
            self.set_manually_hidden(False)
        self._hidden_by_fullscreen = False
        if not self.isVisible():
            self.show()

        self._prev_fg_hwnd = get_foreground_hwnd()
        self._keyboard_mode = True
        self._kb_opened_at = time.monotonic()
        self._kb_selected_idx = 0 if self.config.get("tabs") else -1
        self.expand()

        hwnd = int(self.winId())
        set_no_activate(hwnd, False)
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.ShortcutFocusReason)
        if self._kb_selected_idx >= 0 and self._kb_selected_idx < len(self._tab_base_centers):
            self._dock_mouse_x = self._tab_base_centers[self._kb_selected_idx]
            if not self._dock_timer.isActive():
                self._dock_timer.start()
        self.update()

    def _launch_tab_by_index(self, idx: int) -> None:
        tabs = self.config.get("tabs", [])
        if not (0 <= idx < len(tabs)):
            return
        tab = tabs[idx]
        was_kb = self._keyboard_mode
        prev_fg = self._prev_fg_hwnd
        self._flash_tab_idx = idx
        self._flash_timer.start(160)
        self.update()
        launch_target(tab.get("action_type", "url"), tab.get("target", ""))
        self._exit_keyboard_mode()
        self._prev_fg_hwnd = 0
        if was_kb and prev_fg:
            restore_foreground_hwnd(prev_fg)
        if not self._is_pinned:
            self._collapse_timer.start(180)

    def nativeEvent(self, eventType, message):  # noqa: N802, N803
        if sys.platform == "win32" and eventType == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                self.toggle_keyboard_mode()
                return True, 0
        return False, 0

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        tabs = self.config.get("tabs", [])
        if Qt.Key.Key_1 <= key <= Qt.Key.Key_9:
            idx = key - Qt.Key.Key_1
            if idx < len(tabs):
                self._launch_tab_by_index(idx)
                return
        elif key == Qt.Key.Key_Escape:
            self.collapse(force=True)
            return
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right) and tabs:
            step = -1 if key == Qt.Key.Key_Left else 1
            if self._kb_selected_idx < 0:
                self._kb_selected_idx = 0
            else:
                self._kb_selected_idx = (self._kb_selected_idx + step) % len(tabs)
            if self._kb_selected_idx < len(self._tab_base_centers):
                self._dock_mouse_x = self._tab_base_centers[self._kb_selected_idx]
                if not self._dock_timer.isActive():
                    self._dock_timer.start()
            self.update()
            return
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and 0 <= self._kb_selected_idx < len(tabs):
            self._launch_tab_by_index(self._kb_selected_idx)
            return
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self._brightness is not None:
            delta = 10 if key == Qt.Key.Key_Up else -10
            self._set_brightness(self._brightness + delta)
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802
        super().focusOutEvent(event)
        if self._keyboard_mode and (time.monotonic() - self._kb_opened_at) > 0.25:
            prev_fg = self._prev_fg_hwnd
            self._exit_keyboard_mode()
            self._prev_fg_hwnd = 0
            if prev_fg:
                restore_foreground_hwnd(prev_fg)
            if not self._is_pinned:
                self._collapse_timer.start(80)

    def _start_animation(self, target: float, expanding: bool) -> None:
        beh = self.config["behavior"]
        duration = max(100, int(beh.get("animation_duration_ms", 280)))
        style = beh.get("animation_style", "spring")

        if not self._expanded_bounds_active:
            self._reposition_window(expanded_mode=True)

        self._anim.stop()

        if style == "spring":
            self._spring_target = float(target)
            self._spring_last_ts = time.monotonic()
            if not self._spring_timer.isActive():
                self._spring_timer.start()
            return

        self._spring_timer.stop()
        self._spring_vel = 0.0
        self._anim.setDuration(duration if expanding else int(duration * 0.8))
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(target)

        if style == "snappy":
            curve = QEasingCurve(QEasingCurve.Type.OutExpo)
        else:
            curve = QEasingCurve(QEasingCurve.Type.InOutCubic)

        self._anim.setEasingCurve(curve)
        self._anim.start()

    def _tick_spring(self) -> None:
        now = time.monotonic()
        dt = max(0.002, min(0.032, now - self._spring_last_ts))
        self._spring_last_ts = now

        duration_s = max(0.12, int(self.config["behavior"].get("animation_duration_ms", 280)) / 1000.0)
        self._progress, self._spring_vel = self._step_spring(
            self._progress,
            self._spring_vel,
            self._spring_target,
            dt,
            6.2 / duration_s,
            0.72 if self._spring_target > 0.5 else 0.94,
        )

        if abs(self._progress - self._spring_target) < 0.0012 and abs(self._spring_vel) < 0.015:
            self._spring_timer.stop()
            self._spring_vel = 0.0
            self._on_anim_finished()
            return

        self._sync_acrylic_blur()
        self.update()

    def _on_anim_value(self, value: float) -> None:
        self._progress = float(value)
        self._sync_acrylic_blur()
        self.update()

    def _on_anim_finished(self) -> None:
        self._progress = 1.0 if self._is_expanded else 0.0
        if not self._is_expanded:
            self._reposition_window(expanded_mode=False)
            if not self._clock_needed():
                self._clock_timer.stop()
        self._sync_acrylic_blur()
        self.update()

    def _maybe_collapse(self) -> None:
        if self._is_pinned or self._brightness_dragging or self._timeline_dragging or self._menu_open:
            return
        local_pos = self.mapFromGlobal(QCursor.pos())
        if not self._pill_rect().adjusted(-6, -6, 6, 8).contains(QPointF(local_pos)):
            self.collapse()

    def _clear_flash(self) -> None:
        self._flash_tab_idx = -1
        self.update()

    def _ensure_dock_scales(self, count: int) -> None:
        if len(self._dock_scales) != count:
            self._dock_scales = [1.0] * count

    def _tick_dock_magnification(self) -> None:
        tabs = self.config.get("tabs", [])
        count = len(tabs)
        self._ensure_dock_scales(count)
        if count == 0:
            self._dock_timer.stop()
            return

        sigma = max(48.0, self._tab_base_width * 1.15)
        max_boost = 0.42
        changed = False
        for i in range(count):
            if self._dock_mouse_x is not None and i < len(self._tab_base_centers):
                dist = abs(self._dock_mouse_x - self._tab_base_centers[i])
                influence = math.exp(-(dist * dist) / (2.0 * sigma * sigma))
                target = 1.0 + max_boost * influence
            else:
                target = 1.0

            cur = self._dock_scales[i]
            diff = target - cur
            if abs(diff) > 0.0025:
                self._dock_scales[i] = cur + diff * 0.22
                changed = True
            else:
                self._dock_scales[i] = target

        self.update()
        if not changed:
            self._dock_timer.stop()

    # ── Mouse & Wheel Events ───────────────────────────────────────────────

    def _trigger_hover_expand(self) -> None:
        self._collapse_timer.stop()
        if self._is_expanded:
            return
        delay = int(self.config["behavior"].get("hover_delay_ms", 0))
        if delay <= 0:
            self._hover_timer.stop()
            self.expand()
        elif not self._hover_timer.isActive():
            self._hover_timer.start(delay)

    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        if self.config["behavior"].get("expand_on_hover", True):
            self._trigger_hover_expand()

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self._hover_timer.stop()
        self._hovered_tab_idx = -1
        self._hovered_action = ""
        self._hovered_media_btn = ""
        self._hovered_timer_btn = ""
        self._brightness_hover = ""
        self._glass_cursor = None
        if self._dock_mouse_x is not None:
            self._dock_mouse_x = None
            if not self._dock_timer.isActive():
                self._dock_timer.start()
        if (
            self.config["behavior"].get("expand_on_hover", True)
            and not self._is_pinned
            and not self._brightness_dragging
            and not self._timeline_dragging
            and not self._menu_open
        ):
            delay = int(self.config["behavior"].get("collapse_delay_ms", 160))
            self._collapse_timer.start(max(40, delay))
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = QPointF(event.position())
        pill = self._pill_rect()

        if self._brightness_dragging:
            self._set_capsule_value(self._brightness_from_x(pos.x()))
            return

        if self._timeline_dragging:
            self._media.seek(self._seek_from_x(pos.x()))
            return

        if self._drag_tab_idx != -1 and self._drag_start_pos is not None:
            if (
                not self._dragging_tab
                and (pos - self._drag_start_pos).manhattanLength() >= QApplication.startDragDistance()
            ):
                self._dragging_tab = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._dragging_tab:
                tabs = self.config.get("tabs", [])
                for idx, rect in enumerate(self._tab_rects):
                    if rect.left() <= pos.x() <= rect.right() and idx != self._drag_tab_idx and idx < len(tabs):
                        tabs.insert(idx, tabs.pop(self._drag_tab_idx))
                        self._drag_tab_idx = idx
                        self._hovered_tab_idx = idx
                        self._drag_reordered = True
                        self.update()
                        break
                return

        if self.config["behavior"].get("expand_on_hover", True):
            if pill.contains(pos):
                self._trigger_hover_expand()
            elif (
                self._is_expanded
                and not self._is_pinned
                and not self._menu_open
                and not self._collapse_timer.isActive()
            ):
                delay = int(self.config["behavior"].get("collapse_delay_ms", 160))
                self._collapse_timer.start(max(40, delay))

        new_tab = -1
        new_action = ""
        new_b_hover = ""
        new_media_hov = ""
        new_timer_hov = ""
        dock_active = False
        if self._progress > 0.55:
            if self._capsule_mode_rect.contains(pos):
                new_b_hover = "mode"
            elif self._bright_down_rect.contains(pos):
                new_b_hover = "down"
            elif self._bright_up_rect.contains(pos):
                new_b_hover = "up"
            elif self._bright_track_rect.adjusted(-4, -5, 4, 5).contains(pos):
                new_b_hover = "track"

            for mkey, mrect in self._media_rects.items():
                if mkey != "player_card" and mrect.contains(pos):
                    new_media_hov = mkey
                    break
            if not new_media_hov and self._music_morph > 0.6 and self._timeline_rect.adjusted(-4, -6, 4, 6).contains(pos):
                new_media_hov = "timeline"
            for tkey, trect in self._timer_rects.items():
                if trect.contains(pos):
                    new_timer_hov = tkey
                    break

            row_top_approx = pill.top() + (70.0 if self._activity_bar_active() else 38.0)
            if self._music_morph < 0.35 and pos.y() >= row_top_approx and pill.contains(pos):
                dock_active = True
                self._dock_mouse_x = pos.x()
                if not self._dock_timer.isActive():
                    self._dock_timer.start()

            if not new_b_hover and not new_media_hov and not new_timer_hov:
                for idx, rect in enumerate(self._tab_rects):
                    if rect.contains(pos):
                        new_tab = idx
                        break
                if new_tab == -1:
                    for key, rect in self._action_rects.items():
                        if rect.contains(pos):
                            new_action = key
                            break

        if not dock_active and self._dock_mouse_x is not None:
            self._dock_mouse_x = None
            if not self._dock_timer.isActive():
                self._dock_timer.start()

        cursor_moved = False
        if self._progress > 0.35 and (
            self.config["appearance"].get("prism_glass", True)
            or self.config["appearance"].get("liquid_glass", True)
        ):
            new_cursor = pos if pill.contains(pos) else None
            if new_cursor is None and self._glass_cursor is not None:
                self._glass_cursor = None
                cursor_moved = True
            elif new_cursor is not None:
                if self._glass_cursor is None:
                    self._glass_cursor = new_cursor
                    cursor_moved = True
                else:
                    dx = new_cursor.x() - self._glass_cursor.x()
                    dy = new_cursor.y() - self._glass_cursor.y()
                    if (dx * dx + dy * dy) >= 25.0:  # >= 5px throttle
                        self._glass_cursor = new_cursor
                        cursor_moved = True
        elif self._glass_cursor is not None:
            self._glass_cursor = None

        if (
            new_tab != self._hovered_tab_idx
            or new_action != self._hovered_action
            or new_b_hover != self._brightness_hover
            or new_media_hov != self._hovered_media_btn
            or new_timer_hov != self._hovered_timer_btn
        ):
            self._hovered_tab_idx = new_tab
            self._hovered_action = new_action
            self._brightness_hover = new_b_hover
            self._hovered_media_btn = new_media_hov
            self._hovered_timer_btn = new_timer_hov
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if (new_tab != -1 or new_action or new_b_hover or new_media_hov or new_timer_hov)
                else Qt.CursorShape.ArrowCursor
            )
            self.update()
        elif cursor_moved and not self._dock_timer.isActive():
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = QPointF(event.position())
        if not self._pill_rect().contains(pos):
            return

        if event.button() == Qt.MouseButton.RightButton:
            for idx, rect in enumerate(self._tab_rects):
                if rect.contains(pos):
                    self._show_tab_context_menu(idx, event.globalPosition().toPoint())
                    return
            self._show_island_context_menu(event.globalPosition().toPoint())
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        if not self._is_expanded or self._progress < 0.65:
            self.expand()
            return

        # Check Brightness / Volume Vernier Capsule controls
        cap_val = self._get_capsule_value()
        if cap_val is not None:
            if self._capsule_mode_rect.contains(pos):
                self._toggle_capsule_mode()
                return
            if self._bright_down_rect.contains(pos):
                self._set_capsule_value(cap_val - 10)
                return
            if self._bright_up_rect.contains(pos):
                self._set_capsule_value(cap_val + 10)
                return
            if self._bright_track_rect.adjusted(-4, -5, 4, 5).contains(pos):
                self._brightness_dragging = True
                self._set_capsule_value(self._brightness_from_x(pos.x()))
                return

        # Check iPhone Music Timeline scrubbing
        if self._music_morph > 0.6 and self._media.duration_sec > 0.0 and self._timeline_rect.adjusted(-4, -6, 4, 6).contains(pos):
            self._timeline_dragging = True
            self._media.seek(self._seek_from_x(pos.x()))
            return

        # Check Live Media transport & player morph controls
        for mkey, mrect in self._media_rects.items():
            if mrect.contains(pos):
                if mkey == "prev":
                    self._media.prev_track()
                elif mkey == "play":
                    self._media.play_pause()
                elif mkey == "next":
                    self._media.next_track()
                elif mkey == "open_player":
                    self._set_music_player_mode(True)
                elif mkey == "close_player":
                    self._set_music_player_mode(False)
                elif mkey == "player_card":
                    pass
                return

        # Check Timer controls
        for tkey, trect in self._timer_rects.items():
            if trect.contains(pos):
                if tkey == "toggle":
                    self.toggle_timer_pause()
                elif tkey == "stop":
                    self.stop_timer()
                return

        # Check action buttons
        for key, rect in self._action_rects.items():
            if rect.contains(pos):
                if key == "pin":
                    self._is_pinned = not self._is_pinned
                    self.update()
                elif key == "add":
                    self.add_tab_requested.emit()
                elif key == "settings":
                    self.open_settings_requested.emit()
                elif key == "timer":
                    self._show_timer_menu(event.globalPosition().toPoint())
                return

        # Check tab tiles (start potential click or horizontal drag-to-reorder)
        tabs = self.config.get("tabs", [])
        for idx, rect in enumerate(self._tab_rects):
            if rect.contains(pos) and idx < len(tabs):
                self._drag_tab_idx = idx
                self._drag_start_pos = pos
                self._dragging_tab = False
                self._drag_reordered = False
                return

        # Clicking empty area in expanded island collapses back to compact mode
        self.collapse(force=True)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag_tab_idx != -1:
            idx = self._drag_tab_idx
            was_dragging = self._dragging_tab
            reordered = self._drag_reordered
            self._drag_tab_idx = -1
            self._drag_start_pos = None
            self._dragging_tab = False
            self._drag_reordered = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if was_dragging:
                if reordered and self._on_config_changed is not None:
                    self._on_config_changed(self.config)
            else:
                self._launch_tab_by_index(idx)
            super().mouseReleaseEvent(event)
            return

        if event.button() == Qt.MouseButton.LeftButton and self._timeline_dragging:
            self._timeline_dragging = False
            self.update()
            if (
                self.config["behavior"].get("expand_on_hover", True)
                and not self._is_pinned
                and not self._pill_rect().contains(QPointF(event.position()))
            ):
                delay = int(self.config["behavior"].get("collapse_delay_ms", 160))
                self._collapse_timer.start(max(40, delay))
            super().mouseReleaseEvent(event)
            return

        if event.button() == Qt.MouseButton.LeftButton and self._brightness_dragging:
            self._brightness_dragging = False
            self.update()
            if (
                self.config["behavior"].get("expand_on_hover", True)
                and not self._is_pinned
                and not self._pill_rect().contains(QPointF(event.position()))
            ):
                delay = int(self.config["behavior"].get("collapse_delay_ms", 160))
                self._collapse_timer.start(max(40, delay))
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        pos = QPointF(event.position())
        cap_val = self._get_capsule_value()
        if (
            self._is_expanded
            and cap_val is not None
            and self._bright_capsule_rect.adjusted(-6, -4, 6, 4).contains(pos)
        ):
            delta = event.angleDelta().y() or event.angleDelta().x()
            step = 5 if delta > 0 else -5
            self._set_capsule_value(cap_val + step)
            event.accept()
            return

        if self._is_expanded and self._max_scroll > 0:
            delta = event.angleDelta().y() or event.angleDelta().x()
            self._scroll_offset = max(
                0.0, min(self._max_scroll, self._scroll_offset - delta * 0.45)
            )
            self.update()
            event.accept()

    # ── Drag-and-Drop (External Apps/Links -> New Tab) ─────────────────────

    @staticmethod
    def _extract_dropped_tabs(event: QDragEnterEvent | QDropEvent) -> list[dict[str, Any]]:
        mime = event.mimeData()
        items: list[dict[str, Any]] = []
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    local_path = url.toLocalFile()
                    if not local_path:
                        continue
                    p = Path(local_path)
                    items.append({
                        "id": f"drop_{uuid.uuid4().hex[:6]}",
                        "label": p.stem or p.name,
                        "icon": "◈",
                        "color": "#0A84FF",
                        "action_type": "app",
                        "target": local_path,
                    })
                elif url.scheme().lower() in {"http", "https"}:
                    host = url.host().lower().removeprefix("www.")
                    label = host.split(".")[0].capitalize() if host else "Link"
                    items.append({
                        "id": f"drop_{uuid.uuid4().hex[:6]}",
                        "label": label,
                        "icon": "🌐",
                        "color": "#4285F4",
                        "action_type": "chrome_url",
                        "target": url.toString(),
                    })
        elif mime.hasText():
            text = mime.text().strip()
            if text.startswith(("http://", "https://")):
                parsed = urllib.parse.urlparse(text)
                host = parsed.netloc.lower().removeprefix("www.")
                label = host.split(".")[0].capitalize() if host else "Link"
                items.append({
                    "id": f"drop_{uuid.uuid4().hex[:6]}",
                    "label": label,
                    "icon": "🌐",
                    "color": "#4285F4",
                    "action_type": "chrome_url",
                    "target": text,
                })
        return items

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        has_valid = mime.hasUrls() or (
            mime.hasText() and mime.text().strip().startswith(("http://", "https://"))
        )
        if has_valid:
            event.acceptProposedAction()
            if not self._is_expanded:
                self.expand()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        new_tabs = self._extract_dropped_tabs(event)
        if not new_tabs:
            event.ignore()
            return
        self.config.setdefault("tabs", []).extend(new_tabs)
        if self._on_config_changed is not None:
            self._on_config_changed(self.config)
        else:
            self.update()
        event.acceptProposedAction()

    def _exec_menu(self, menu: QMenu, global_pos) -> Any:
        self._menu_open = True
        self._collapse_timer.stop()
        try:
            return menu.exec(global_pos)
        finally:
            self._menu_open = False

    def _schedule_menu_collapse(self) -> None:
        if self.config["behavior"].get("expand_on_hover", True) and not self._is_pinned:
            delay = int(self.config["behavior"].get("collapse_delay_ms", 160))
            self._collapse_timer.start(max(40, delay))

    def _show_tab_context_menu(self, idx: int, global_pos) -> None:
        tabs = self.config.get("tabs", [])
        if not (0 <= idx < len(tabs)):
            return
        tab = tabs[idx]
        menu = QMenu(self)
        menu.setStyleSheet(self._menu_stylesheet())
        open_act = menu.addAction(f"Open {tab.get('label', 'Tab')}")
        edit_act = menu.addAction("Edit Tab...")
        remove_act = menu.addAction("Remove Tab")
        menu.addSeparator()
        settings_act = menu.addAction("Customize Island...")

        chosen = self._exec_menu(menu, global_pos)
        if chosen == open_act:
            launch_target(tab.get("action_type", "url"), tab.get("target", ""))
        elif chosen == edit_act:
            self.edit_tab_requested.emit(idx)
        elif chosen == remove_act:
            self.remove_tab_requested.emit(idx)
        elif chosen == settings_act:
            self.open_settings_requested.emit()
        self._schedule_menu_collapse()

    def _populate_timer_menu(self, menu: QMenu) -> dict[Any, Any]:
        actions: dict[Any, Any] = {}
        if self._timer_remaining_sec > 0:
            lbl = "Pause Timer" if self._timer_running else "Resume Timer"
            actions[menu.addAction(lbl)] = ("toggle", None)
            actions[menu.addAction("Stop Timer")] = ("stop", None)
            menu.addSeparator()
        for mins, title in ((25, "25m Pomodoro Focus"), (5, "5m Short Break"), (10, "10m Timer"), (1, "1m Quick Timer")):
            actions[menu.addAction(title)] = ("start", (mins * 60, title.split(" ", 1)[1]))
        return actions

    def _show_timer_menu(self, global_pos) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(self._menu_stylesheet())
        actions = self._populate_timer_menu(menu)
        chosen = self._exec_menu(menu, global_pos)
        if chosen in actions:
            kind, arg = actions[chosen]
            if kind == "toggle":
                self.toggle_timer_pause()
            elif kind == "stop":
                self.stop_timer()
            elif kind == "start":
                self.start_timer(*arg)
        self._schedule_menu_collapse()

    def _show_island_context_menu(self, global_pos) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(self._menu_stylesheet())
        pin_act = menu.addAction("Unpin Island" if self._is_pinned else "Pin Expanded")
        add_act = menu.addAction("Add New Tab...")
        timer_menu = menu.addMenu("Timer / Pomodoro")
        timer_menu.setStyleSheet(self._menu_stylesheet())
        timer_actions = self._populate_timer_menu(timer_menu)
        settings_act = menu.addAction("Customize Island...")
        menu.addSeparator()
        hide_act = menu.addAction("Hide Island")
        quit_act = menu.addAction("Quit")

        chosen = self._exec_menu(menu, global_pos)
        if chosen == pin_act:
            self._is_pinned = not self._is_pinned
            if self._is_pinned:
                self.expand()
            self.update()
        elif chosen == add_act:
            self.add_tab_requested.emit()
        elif chosen in timer_actions:
            kind, arg = timer_actions[chosen]
            if kind == "toggle":
                self.toggle_timer_pause()
            elif kind == "stop":
                self.stop_timer()
            elif kind == "start":
                self.start_timer(*arg)
        elif chosen == settings_act:
            self.open_settings_requested.emit()
        elif chosen == hide_act:
            self.set_manually_hidden(True)
        elif chosen == quit_act:
            self.quit_requested.emit()
        self._schedule_menu_collapse()

    @staticmethod
    def _menu_stylesheet() -> str:
        return (
            "QMenu { background-color: #16161E; color: #F5F5F7; border: 1px solid #2E2E3B; "
            "border-radius: 10px; padding: 6px; font-family: 'Segoe UI'; font-size: 12px; }"
            "QMenu::item { padding: 6px 14px; border-radius: 6px; }"
            "QMenu::item:selected { background-color: #0A84FF; color: white; }"
            "QMenu::separator { height: 1px; background: #2A2A36; margin: 4px 8px; }"
        )

    # ── Custom Rendering ───────────────────────────────────────────────────

    @staticmethod
    def _draw_crisp_text(
        painter: QPainter,
        rect: QRectF,
        flags: Qt.AlignmentFlag,
        text: str,
        color: QColor,
        shadow_alpha: int = 90,
    ) -> None:
        if shadow_alpha > 0 and color.alpha() > 20:
            sh = QColor(0, 0, 0, int(shadow_alpha * (color.alpha() / 255.0)))
            painter.setPen(sh)
            painter.drawText(rect.translated(0.0, 0.9), flags, text)
        painter.setPen(color)
        painter.drawText(rect, flags, text)

    def _get_shell_pixmap(
        self,
        pill: QRectF,
        pill_path: QPainterPath,
        radius: float,
        clamped_p: float,
        app_cfg: dict[str, Any],
    ) -> QPixmap:
        """Render & cache the static drop shadow + glass pill shell to avoid per-frame rebuilds."""
        frosted = bool(app_cfg.get("frosted_glass", True))
        liquid = bool(app_cfg.get("liquid_glass", True))
        prism = bool(app_cfg.get("prism_glass", True))
        dpr = self.devicePixelRatioF()
        bg_opacity = int(app_cfg.get("bg_opacity", 148 if (prism or liquid) else 240))
        border_w = float(app_cfg.get("border_width", 1.4 if (prism or liquid) else 1.15))
        border_alpha = int(app_cfg.get("border_opacity", 58 if frosted else 210))

        key = (
            self.width(),
            self.height(),
            round(dpr, 2),
            round(clamped_p, 4),
            round(pill.x(), 2),
            round(pill.y(), 2),
            round(pill.width(), 2),
            round(pill.height(), 2),
            round(radius, 2),
            frosted,
            liquid,
            prism,
            app_cfg.get("bg_color", "#141824"),
            bg_opacity,
            app_cfg.get("border_color", "#FFFFFF"),
            border_alpha,
            border_w,
        )
        if key == self._shell_cache_key and self._shell_cache_pm is not None:
            return self._shell_cache_pm

        pm = QPixmap(max(1, int(round(self.width() * dpr))), max(1, int(round(self.height() * dpr))))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)

        sp = QPainter(pm)
        sp.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. Subtle soft drop shadow (layered rounded paths; tight to avoid big hit area)
        for i in range(4):
            spread = (4 - i) * 1.45
            shadow_alpha = int((10 + 14 * clamped_p) * ((i + 1) / 4.0))
            s_rect = pill.adjusted(-spread * 0.45, spread * 0.3, spread * 0.45, spread * 0.95)
            sp.setPen(Qt.PenStyle.NoPen)
            sp.setBrush(QColor(0, 0, 0, shadow_alpha))
            sp.drawRoundedRect(s_rect, radius + spread * 0.4, radius + spread * 0.4)

        # 2. Pill background + Prism / Liquid Glass / OLED Titanium optical layers
        bg_color = _qcolor(app_cfg.get("bg_color", "#050508"), bg_opacity)
        is_oled = bg_color.lightness() < 28
        sp.fillPath(pill_path, bg_color)

        if prism or liquid:
            top_lens = QLinearGradient(pill.topLeft(), pill.bottomLeft())
            top_alpha = int((52 if is_oled else 82) + 14 * clamped_p)
            top_lens.setColorAt(0.0, QColor(255, 255, 255, top_alpha))
            top_lens.setColorAt(0.22, QColor(240, 248, 255, 16 if is_oled else 30))
            top_lens.setColorAt(0.58, QColor(255, 255, 255, 2 if is_oled else 5))
            top_lens.setColorAt(0.84, QColor(255, 255, 255, 5 if is_oled else 10))
            top_lens.setColorAt(1.0, QColor(235, 245, 255, int((24 if is_oled else 42) + 8 * clamped_p)))
            sp.fillPath(pill_path, top_lens)

            if prism and pill.height() >= 14.0:
                sp.save()
                sp.setClipPath(pill_path)
                pw = pill.width()
                pl, pt, pr, pb = pill.left(), pill.top(), pill.right(), pill.bottom()

                facet1 = QPolygonF([
                    QPointF(pl, pt),
                    QPointF(pl + pw * 0.58, pt),
                    QPointF(pl + pw * 0.34, pb),
                    QPointF(pl, pb),
                ])
                f1_grad = QLinearGradient(QPointF(pl, pt), QPointF(pl + pw * 0.46, pb))
                f1_grad.setColorAt(0.0, QColor(185, 235, 255, int(30 * clamped_p + 12)))
                f1_grad.setColorAt(0.65, QColor(255, 255, 255, 10))
                f1_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
                sp.setPen(Qt.PenStyle.NoPen)
                sp.setBrush(f1_grad)
                sp.drawPolygon(facet1)

                facet2 = QPolygonF([
                    QPointF(pl + pw * 0.48, pt),
                    QPointF(pr, pt),
                    QPointF(pr, pb),
                    QPointF(pl + pw * 0.72, pb),
                ])
                f2_grad = QLinearGradient(QPointF(pr, pb), QPointF(pl + pw * 0.56, pt))
                f2_grad.setColorAt(0.0, QColor(225, 195, 255, int(26 * clamped_p + 10)))
                f2_grad.setColorAt(0.55, QColor(255, 230, 248, 9))
                f2_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
                sp.setBrush(f2_grad)
                sp.drawPolygon(facet2)

                crease1 = QLinearGradient(QPointF(pl + pw * 0.58, pt), QPointF(pl + pw * 0.34, pb))
                crease1.setColorAt(0.0, QColor(255, 255, 255, 52))
                crease1.setColorAt(0.5, QColor(195, 238, 255, 26))
                crease1.setColorAt(1.0, QColor(255, 255, 255, 8))
                sp.setPen(QPen(crease1, 0.8))
                sp.drawLine(QPointF(pl + pw * 0.58, pt), QPointF(pl + pw * 0.34, pb))

                crease2 = QLinearGradient(QPointF(pl + pw * 0.48, pt), QPointF(pl + pw * 0.72, pb))
                crease2.setColorAt(0.0, QColor(255, 255, 255, 34))
                crease2.setColorAt(0.5, QColor(232, 210, 255, 22))
                crease2.setColorAt(1.0, QColor(255, 255, 255, 10))
                sp.setPen(QPen(crease2, 0.75))
                sp.drawLine(QPointF(pl + pw * 0.48, pt), QPointF(pl + pw * 0.72, pb))
                sp.restore()

            if pill.height() >= 14.0:
                inner_rect = pill.adjusted(1.3, 1.3, -1.3, -1.3)
                inner_path = QPainterPath()
                inner_path.addRoundedRect(inner_rect, max(4.0, radius - 1.3), max(4.0, radius - 1.3))
                if prism:
                    inner_rim = QLinearGradient(inner_rect.bottomLeft(), inner_rect.topRight())
                    inner_rim.setColorAt(0.0, QColor(175, 235, 255, 95))
                    inner_rim.setColorAt(0.45, QColor(255, 255, 255, 24))
                    inner_rim.setColorAt(1.0, QColor(230, 205, 255, 105))
                else:
                    inner_rim = QLinearGradient(inner_rect.topLeft(), inner_rect.bottomLeft())
                    inner_rim.setColorAt(0.0, QColor(255, 255, 255, 115))
                    inner_rim.setColorAt(0.35, QColor(255, 255, 255, 26))
                    inner_rim.setColorAt(0.78, QColor(255, 255, 255, 14))
                    inner_rim.setColorAt(1.0, QColor(225, 240, 255, 64))
                sp.setPen(QPen(inner_rim, 0.95))
                sp.setBrush(Qt.BrushStyle.NoBrush)
                sp.drawPath(inner_path)

            if border_w > 0:
                rim = QLinearGradient(pill.topLeft(), pill.bottomRight())
                if prism:
                    rim.setColorAt(0.0, QColor(255, 255, 255, 230))
                    rim.setColorAt(0.20, QColor(150, 235, 255, 155))
                    rim.setColorAt(0.45, QColor(255, 255, 255, 68))
                    rim.setColorAt(0.70, QColor(198, 165, 255, 140))
                    rim.setColorAt(0.86, QColor(255, 195, 225, 130))
                    rim.setColorAt(1.0, QColor(255, 255, 255, 205))
                else:
                    rim.setColorAt(0.0, QColor(255, 255, 255, 215))
                    rim.setColorAt(0.28, QColor(200, 232, 255, 120))
                    rim.setColorAt(0.55, QColor(255, 255, 255, 62))
                    rim.setColorAt(0.82, QColor(230, 215, 255, 110))
                    rim.setColorAt(1.0, QColor(255, 255, 255, 185))
                sp.setPen(QPen(rim, border_w))
                sp.setBrush(Qt.BrushStyle.NoBrush)
                sp.drawPath(pill_path)
        else:
            sheen = QLinearGradient(pill.topLeft(), pill.bottomLeft())
            if frosted:
                sheen.setColorAt(0.0, QColor(255, 255, 255, int(36 + 10 * clamped_p)))
                sheen.setColorAt(0.45, QColor(255, 255, 255, 10))
                sheen.setColorAt(1.0, QColor(255, 255, 255, 4))
            else:
                sheen.setColorAt(0.0, QColor(255, 255, 255, int(14 + 6 * clamped_p)))
                sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            sp.fillPath(pill_path, sheen)

            if border_w > 0:
                border_color = _qcolor(app_cfg.get("border_color", "#FFFFFF"), border_alpha)
                sp.setPen(QPen(border_color, border_w))
                sp.setBrush(Qt.BrushStyle.NoBrush)
                sp.drawPath(pill_path)

        sp.end()
        self._shell_cache_pm = pm
        self._shell_cache_key = key
        return pm

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        app_cfg = self.config["appearance"]
        liquid = bool(app_cfg.get("liquid_glass", True))
        prism = bool(app_cfg.get("prism_glass", True))
        p = self._progress
        clamped_p = max(0.0, min(1.0, p))
        pill = self._pill_rect(p)

        rc = float(app_cfg.get("corner_radius_collapsed", 17))
        cm = max(0.0, min(1.0, self._compact_music_morph))
        rc_eff = _lerp(rc, 17.0, cm)
        re = float(app_cfg.get("corner_radius_expanded", 26))
        radius = min(pill.height() / 2.0, _lerp(rc_eff, re, clamped_p))

        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill, radius, radius)

        # 1 & 2. Blit cached static drop shadow + glass pill shell
        shell_pm = self._get_shell_pixmap(pill, pill_path, radius, clamped_p, app_cfg)
        painter.drawPixmap(0, 0, shell_pm)

        # 3. Interactive light catch following pointer (twin-lobe dispersion in Prism mode)
        if (prism or liquid) and self._glass_cursor is not None:
            r_glow = 105.0 + 40.0 * clamped_p
            if prism:
                c1 = QPointF(self._glass_cursor.x() - 10.0, self._glass_cursor.y())
                g1 = QRadialGradient(c1, r_glow)
                g1.setColorAt(0.0, QColor(175, 235, 255, 38))
                g1.setColorAt(0.5, QColor(215, 242, 255, 12))
                g1.setColorAt(1.0, QColor(255, 255, 255, 0))
                painter.fillPath(pill_path, g1)

                c2 = QPointF(self._glass_cursor.x() + 10.0, self._glass_cursor.y())
                g2 = QRadialGradient(c2, r_glow)
                g2.setColorAt(0.0, QColor(240, 215, 255, 34))
                g2.setColorAt(0.5, QColor(255, 235, 248, 10))
                g2.setColorAt(1.0, QColor(255, 255, 255, 0))
                painter.fillPath(pill_path, g2)
            else:
                glow = QRadialGradient(self._glass_cursor, r_glow)
                glow.setColorAt(0.0, QColor(255, 255, 255, 52))
                glow.setColorAt(0.45, QColor(225, 240, 255, 18))
                glow.setColorAt(1.0, QColor(255, 255, 255, 0))
                painter.fillPath(pill_path, glow)

        painter.save()
        painter.setClipPath(pill_path)

        # 4. Draw collapsed content (fades out cleanly from progress 0.0 -> 0.35)
        collapsed_alpha = max(0.0, 1.0 - (clamped_p / 0.35))
        if collapsed_alpha > 0.02:
            self._paint_collapsed(painter, pill, collapsed_alpha)

        # 5. Draw expanded content (fades in cleanly from progress 0.25 -> 1.0)
        expanded_alpha = max(0.0, min(1.0, (clamped_p - 0.25) / 0.75))
        if expanded_alpha > 0.02:
            self._paint_expanded(painter, pill, expanded_alpha)
        else:
            self._tab_rects = []
            self._action_rects = {}
            self._media_rects = {}
            self._timer_rects = {}
            self._timeline_rect = QRectF()
            self._bright_capsule_rect = QRectF()
            self._capsule_mode_rect = QRectF()
            self._bright_track_rect = QRectF()
            self._bright_down_rect = QRectF()
            self._bright_up_rect = QRectF()

        painter.restore()

    def _battery_dot_color(self) -> QColor:
        if self._battery_pct is None:
            return _qcolor(self.config["appearance"].get("accent_color", "#0A84FF"))
        if self._battery_charging:
            return QColor("#30D158")
        if self._battery_pct <= 20:
            return QColor("#FF453A")
        if self._battery_pct <= 45:
            return QColor("#FFD60A")
        return QColor("#30D158")

    def _paint_collapsed(self, painter: QPainter, pill: QRectF, alpha: float) -> None:
        cm = max(0.0, min(1.0, self._compact_music_morph))
        if pill.height() < 18.0 and cm < 0.05:
            return
        app_cfg = self.config["appearance"]
        font_family = app_cfg.get("font_family", "Segoe UI")
        font_size = int(app_cfg.get("collapsed_font_size", 11))
        text_col = _qcolor(app_cfg.get("text_color", "#F5F5F7"), int(255 * alpha))

        # Status / battery dot on left
        dot_color = self._battery_dot_color()
        dot_color.setAlpha(int(240 * alpha))
        dot_r = 3.6
        dot_x = pill.left() + 14.0
        dot_y = pill.center().y()
        show_dots = bool(app_cfg.get("show_mini_dots_collapsed", True))
        show_media = bool(app_cfg.get("show_media", True))
        tabs = self.config.get("tabs", [])

        timer_active = self._timer_remaining_sec > 0 or self._timer_done_flash
        media_active = show_media and ((self._media.has_session and self._media.is_playing) or cm > 0.05)

        if media_active and not timer_active:
            m_alpha = alpha * min(1.0, cm if float(app_cfg.get("collapsed_height", 6)) < 18.0 else 1.0)
            # Apple-inspired Compact Music Pill: Album Art (left) + Animated/Paused Waveform (right)
            art_base = max(14.0, min(22.0, pill.height() - 10.0))
            art_scale = 1.0 if self._media.is_playing else 0.88
            art_sz = art_base * art_scale
            art_cx = pill.left() + 7.0 + art_base / 2.0
            art_r = QRectF(art_cx - art_sz / 2.0, dot_y - art_sz / 2.0, art_sz, art_sz)
            accent = QColor(self._media.accent_color)
            accent.setAlpha(int((240 if self._media.is_playing else 135) * m_alpha))

            if self._media.artwork is not None and not self._media.artwork.isNull():
                art_p = QPainterPath()
                art_p.addRoundedRect(art_r, 6.0, 6.0)
                painter.save()
                painter.setOpacity(m_alpha)
                painter.setClipPath(art_p)
                painter.drawPixmap(art_r, self._media.artwork, QRectF(self._media.artwork.rect()))
                painter.restore()
                painter.setPen(QPen(QColor(255, 255, 255, int(65 * m_alpha)), 0.7))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(art_r, 6.0, 6.0)
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), int(60 * m_alpha)))
                painter.drawRoundedRect(art_r, 6.0, 6.0)
                painter.setFont(QFont("Segoe UI Emoji", 9))
                painter.setPen(QColor(255, 255, 255, int(235 * m_alpha)))
                painter.drawText(art_r, Qt.AlignmentFlag.AlignCenter, "♪")

            # Subtle paused badge or song hint in center if wide enough
            if not self._media.is_playing and pill.width() >= 150.0:
                p_font = QFont(font_family, 8, QFont.Weight.Medium)
                painter.setFont(p_font)
                p_col = QColor(255, 255, 255, int(145 * m_alpha))
                self._draw_crisp_text(
                    painter,
                    QRectF(art_r.right() + 6.0, pill.top(), pill.width() - art_base - 48.0, pill.height()),
                    Qt.AlignmentFlag.AlignCenter,
                    "Paused",
                    p_col,
                )

            # 6-bar Apple-style equalizer waveform on right
            bar_w = 2.2
            bar_gap = 2.0
            start_x = pill.right() - 11.0 - 5 * (bar_w + bar_gap)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            for b in range(6):
                if self._media.is_playing:
                    amp = 0.26 + 0.74 * abs(math.sin(self._wave_phase + b * 0.95))
                else:
                    amp = 0.22
                bh = max(3.5, (pill.height() - 12.0) * amp)
                bx = start_x + b * (bar_w + bar_gap)
                painter.drawRoundedRect(QRectF(bx, dot_y - bh / 2.0, bar_w, bh), 1.1, 1.1)
            return

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_color)
        painter.drawEllipse(QPointF(dot_x, dot_y), dot_r, dot_r)

        font = QFont(font_family, font_size, QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(text_col)

        if timer_active:
            time_rect = QRectF(dot_x + 9.0, pill.top(), pill.width() - 68.0, pill.height())
            self._draw_crisp_text(
                painter,
                time_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self._time_str,
                text_col,
            )
            t_txt = "Done!" if self._timer_done_flash else self._format_timer(self._timer_remaining_sec)
            t_col = QColor("#30D158" if self._timer_done_flash else "#FFD60A")
            t_col.setAlpha(int(240 * alpha))
            painter.setFont(QFont(font_family, max(8, font_size - 1), QFont.Weight.Bold))
            self._draw_crisp_text(
                painter,
                QRectF(pill.left(), pill.top(), pill.width() - 12.0, pill.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                t_txt,
                t_col,
            )
        elif show_dots and tabs:
            time_rect = QRectF(dot_x + 9.0, pill.top(), pill.width() - 78.0, pill.height())
            self._draw_crisp_text(
                painter,
                time_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self._time_str,
                text_col,
            )
            # Mini colored tab indicator dots on right
            visible_tabs = tabs[:4]
            spacing = 9.0
            start_x = pill.right() - 14.0 - (len(visible_tabs) - 1) * spacing
            for i, tab in enumerate(visible_tabs):
                c = _qcolor(tab.get("color", "#0A84FF"), int(225 * alpha))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(c)
                painter.drawEllipse(QPointF(start_x + i * spacing, dot_y), 3.1, 3.1)
        else:
            self._draw_crisp_text(
                painter,
                pill,
                Qt.AlignmentFlag.AlignCenter,
                self._time_str,
                text_col,
            )

    def _paint_expanded(self, painter: QPainter, pill: QRectF, alpha: float) -> None:
        app_cfg = self.config["appearance"]
        clock_cfg = self.config["clock"]
        font_family = app_cfg.get("font_family", "Segoe UI")
        text_col = _qcolor(app_cfg.get("text_color", "#F5F5F7"), int(255 * alpha))
        muted_col = _qcolor(app_cfg.get("muted_text_color", "#9A9AA6"), int(235 * alpha))

        slide_y = (1.0 - alpha) * 6.0
        pad_x = 18.0
        header_y = pill.top() + 12.0 + slide_y

        # ── Header: Time + Date (left) ──
        time_font = QFont(font_family, 14, QFont.Weight.Bold)
        painter.setFont(time_font)
        fm_time = QFontMetrics(time_font)
        time_w = fm_time.horizontalAdvance(self._time_str) + 8
        self._draw_crisp_text(
            painter,
            QRectF(pill.left() + pad_x, header_y, time_w, 24.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._time_str,
            text_col,
        )

        left_end = pill.left() + pad_x + time_w
        if clock_cfg.get("show_date_on_expand", True):
            date_font = QFont(font_family, 10, QFont.Weight.Medium)
            painter.setFont(date_font)
            date_str = f"•  {self._date_str}"
            date_w = QFontMetrics(date_font).horizontalAdvance(date_str) + 8.0
            self._draw_crisp_text(
                painter,
                QRectF(pill.left() + pad_x + time_w + 4, header_y + 1, date_w, 22.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                date_str,
                muted_col,
            )
            left_end += 4.0 + date_w

        # ── Header: Standard Battery Indicator (right) ──
        self._action_rects = {}
        cursor_x = pill.right() - pad_x
        right_start = cursor_x

        if self._battery_pct is not None:
            bat_text = f"{self._battery_pct}%"
            bat_font = QFont(font_family, 10, QFont.Weight.Medium)
            painter.setFont(bat_font)
            text_w = QFontMetrics(bat_font).horizontalAdvance(bat_text)

            # Standard iOS / macOS status-bar battery outline (no emoji / dot clutter)
            body_w = 21.0
            body_h = 10.5
            nub_w = 1.8
            gap_icon = 6.0

            body_x = cursor_x - body_w - nub_w
            body_y = header_y + (24.0 - body_h) / 2.0
            body_rect = QRectF(body_x, body_y, body_w, body_h)

            outline_col = QColor(text_col)
            outline_col.setAlpha(int(180 * alpha))
            painter.setPen(QPen(outline_col, 1.1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(body_rect, 2.8, 2.8)

            # Positive battery terminal nub
            nub_rect = QRectF(body_rect.right() + 0.8, body_rect.center().y() - 2.2, nub_w, 4.4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(outline_col)
            painter.drawRoundedRect(nub_rect, 0.9, 0.9)

            # Proportional inner fill
            pct_ratio = max(0.08, min(1.0, self._battery_pct / 100.0))
            inner_rect = body_rect.adjusted(1.8, 1.8, -1.8, -1.8)
            fill_rect = QRectF(
                inner_rect.left(),
                inner_rect.top(),
                inner_rect.width() * pct_ratio,
                inner_rect.height(),
            )
            if self._battery_charging:
                fill_col = QColor("#30D158")
            elif self._battery_pct <= 20:
                fill_col = QColor("#FF453A")
            else:
                fill_col = QColor(text_col)
            fill_col.setAlpha(int(235 * alpha))
            painter.setBrush(fill_col)
            painter.drawRoundedRect(fill_rect, 1.4, 1.4)

            # Crisp percentage label left of battery outline
            self._draw_crisp_text(
                painter,
                QRectF(body_x - gap_icon - text_w - 4.0, header_y, text_w + 4.0, 24.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                bat_text,
                muted_col,
            )
            right_start = body_x - gap_icon - text_w - 8.0

        # ── Header: Compact Action Buttons (Settings, Add, Pin) ──
        btn_sz = 18.0
        btn_gap = 4.0
        btn_y = header_y + (24.0 - btn_sz) / 2.0
        btn_x = right_start - btn_sz
        accent_col = _qcolor(app_cfg.get("accent_color", "#0A84FF"), int(235 * alpha))

        for key in ("settings", "add", "timer", "pin"):
            rect = QRectF(btn_x, btn_y, btn_sz, btn_sz)
            self._action_rects[key] = rect
            is_hov = self._hovered_action == key
            is_active_pin = (key == "pin" and self._is_pinned) or (
                key == "timer" and (self._timer_remaining_sec > 0 or self._timer_done_flash)
            )

            if is_active_pin:
                active_hex = "#FFD60A" if key == "timer" else app_cfg.get("accent_color", "#0A84FF")
                bg_c = _qcolor(active_hex, int((115 if is_hov else 85) * alpha))
                bd_c = _qcolor(active_hex, int(235 * alpha))
            elif is_hov:
                bg_c = QColor(255, 255, 255, int(52 * alpha))
                bd_c = QColor(255, 255, 255, int(135 * alpha))
            else:
                bg_c = QColor(255, 255, 255, int(20 * alpha))
                bd_c = QColor(255, 255, 255, int(50 * alpha))

            painter.setBrush(bg_c)
            painter.setPen(QPen(bd_c, 0.85))
            painter.drawEllipse(rect)

            c = rect.center()
            icon_pen = QPen(
                QColor(255, 255, 255, int((245 if (is_hov or is_active_pin) else 190) * alpha)),
                1.35,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
            painter.setPen(icon_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)

            if key == "add":
                painter.drawLine(QPointF(c.x() - 3.4, c.y()), QPointF(c.x() + 3.4, c.y()))
                painter.drawLine(QPointF(c.x(), c.y() - 3.4), QPointF(c.x(), c.y() + 3.4))
            elif key == "timer":
                painter.drawEllipse(c, 3.8, 3.8)
                painter.drawLine(c, QPointF(c.x(), c.y() - 2.3))
                painter.drawLine(c, QPointF(c.x() + 1.8, c.y() + 0.8))
            elif key == "pin":
                # Minimal pin/lock dot-and-ring glyph
                painter.drawEllipse(c, 3.0, 3.0)
                if is_active_pin:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(255, 255, 255, int(245 * alpha)))
                    painter.drawEllipse(c, 1.4, 1.4)
            elif key == "settings":
                # Three horizontal micro-dots for studio/settings
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, int((245 if is_hov else 190) * alpha)))
                for dx in (-3.4, 0.0, 3.4):
                    painter.drawEllipse(QPointF(c.x() + dx, c.y()), 1.05, 1.05)

            btn_x -= btn_sz + btn_gap

        right_start = btn_x + btn_sz - 4.0

        # ── Header Center: Creative Solar Liquid Brightness / Volume Capsule ──
        if self._active_capsule_mode() is not None:
            self._paint_brightness_capsule(
                painter, left_end + 10.0, right_start - 10.0, header_y, alpha, font_family, text_col
            )
        else:
            self._bright_capsule_rect = QRectF()
            self._capsule_mode_rect = QRectF()
            self._bright_track_rect = QRectF()
            self._bright_down_rect = QRectF()
            self._bright_up_rect = QRectF()

        # ── Optional Live Media / Timer Activity Strip & iPhone Music Player Morph ──
        self._media_rects = {}
        self._timer_rects = {}
        self._timeline_rect = QRectF()
        morph = max(0.0, min(1.0, self._music_morph))

        if morph > 0.02 and self._media.has_session:
            player_rect = QRectF(
                pill.left() + pad_x,
                header_y + 30.0,
                pill.width() - pad_x * 2,
                max(112.0, pill.bottom() - (header_y + 30.0) - 12.0),
            )
            self._paint_music_player(painter, player_rect, alpha * morph, font_family, text_col, muted_col)

        tabs_alpha = alpha * max(0.0, 1.0 - morph * 1.35)
        if tabs_alpha <= 0.02:
            self._tab_rects = []
            return

        if self._activity_bar_active():
            act_rect = QRectF(pill.left() + pad_x, header_y + 30.0, pill.width() - pad_x * 2, 28.0)
            self._paint_activity_bar(painter, act_rect, tabs_alpha, font_family, text_col, muted_col)
            row_top = header_y + 64.0
        else:
            row_top = header_y + 34.0

        alpha = tabs_alpha

        # ── Tabs Row ──
        tabs = self.config.get("tabs", [])
        self._tab_rects = []
        if not tabs:
            self._tab_base_centers = []
            painter.setFont(QFont(font_family, 10))
            painter.setPen(muted_col)
            painter.drawText(
                QRectF(pill.left() + pad_x, row_top + 4.0, pill.width() - pad_x * 2, 54.0),
                Qt.AlignmentFlag.AlignCenter,
                "No tabs yet — click + to add Chrome, ChatGPT, or any app",
            )
            return

        row_h = max(56.0, pill.bottom() - row_top - 12.0)
        avail_w = pill.width() - pad_x * 2
        gap = 8.0
        count = len(tabs)
        self._ensure_dock_scales(count)

        # Fit up to 6 tabs cleanly; beyond that enable horizontal wheel scroll
        min_tile_w = 64.0
        ideal_w = (avail_w - gap * (count - 1)) / count
        tile_w = max(min_tile_w, min(86.0, ideal_w))
        self._tab_base_width = tile_w
        base_total_w = count * tile_w + max(0, count - 1) * gap

        if base_total_w <= avail_w:
            self._max_scroll = 0.0
            self._scroll_offset = 0.0
            base_start_x = pill.left() + pad_x + (avail_w - base_total_w) / 2.0
        else:
            self._max_scroll = base_total_w - avail_w
            self._scroll_offset = min(self._scroll_offset, self._max_scroll)
            base_start_x = pill.left() + pad_x - self._scroll_offset

        self._tab_base_centers = [
            base_start_x + i * (tile_w + gap) + tile_w / 2.0 for i in range(count)
        ]

        # Compute macOS Dock magnified widths so neighbors gently glide apart
        tile_widths = [
            tile_w * (1.0 + (self._dock_scales[i] - 1.0) * 0.28) for i in range(count)
        ]
        mag_total_w = sum(tile_widths) + max(0, count - 1) * gap
        if base_total_w <= avail_w:
            cur_x = pill.left() + pad_x + (avail_w - mag_total_w) / 2.0
        else:
            cur_x = pill.left() + pad_x - self._scroll_offset

        row_clip = QRectF(pill.left() + 6.0, row_top - 12.0, pill.width() - 12.0, row_h + 18.0)
        painter.save()
        painter.setClipRect(row_clip)

        base_badge = min(30.0, row_h * 0.46)
        for idx, tab in enumerate(tabs):
            tw = tile_widths[idx]
            scale = self._dock_scales[idx]
            rect = QRectF(cur_x, row_top, tw, row_h)
            cur_x += tw + gap
            self._tab_rects.append(rect)

            if rect.right() < row_clip.left() or rect.left() > row_clip.right():
                continue

            is_hov = (idx == self._hovered_tab_idx) or (
                self._keyboard_mode and idx == self._kb_selected_idx
            )
            is_flash = idx == self._flash_tab_idx
            tab_hex = tab.get("color", "#0A84FF")
            tile_base_alpha = int(app_cfg.get("tile_bg_opacity", 22))
            tile_hov_alpha = int(app_cfg.get("tile_hover_opacity", 44))
            mag_t = max(0.0, min(1.0, (scale - 1.0) / 0.42))

            if is_flash:
                tile_bg = _qcolor(tab_hex, int(105 * alpha))
                tile_border = _qcolor(tab_hex, int(235 * alpha))
            elif mag_t > 0.05 or is_hov:
                blend_alpha = int(_lerp(tile_base_alpha, tile_hov_alpha, max(mag_t, 1.0 if is_hov else 0.0)) * alpha)
                tile_bg = _qcolor(app_cfg.get("tile_hover_color", "#FFFFFF"), blend_alpha)
                tile_border = _qcolor("#FFFFFF", int(_lerp(30, 92, max(mag_t, 1.0 if is_hov else 0.0)) * alpha))
            else:
                tile_bg = _qcolor(app_cfg.get("tile_bg_color", "#FFFFFF"), int(tile_base_alpha * alpha))
                tile_border = _qcolor("#FFFFFF", int(30 * alpha))

            lift_card = mag_t * 3.5
            draw_rect = rect.adjusted(0, -lift_card, 0, 0)
            if (app_cfg.get("prism_glass", True) or app_cfg.get("liquid_glass", True)) and not is_flash:
                is_prism = bool(app_cfg.get("prism_glass", True))
                card_grad = QLinearGradient(draw_rect.topLeft(), draw_rect.bottomRight() if is_prism else draw_rect.bottomLeft())
                top_a = int((52 + 48 * mag_t) * alpha)
                bot_a = int((18 + 26 * mag_t) * alpha)
                card_grad.setColorAt(0.0, QColor(230, 245, 255, top_a) if is_prism else QColor(255, 255, 255, top_a))
                card_grad.setColorAt(0.5, QColor(255, 255, 255, int((top_a + bot_a) * 0.36)))
                card_grad.setColorAt(1.0, QColor(235, 222, 255, bot_a) if is_prism else QColor(235, 244, 255, bot_a))
                painter.setBrush(card_grad)
                rim_grad = QLinearGradient(draw_rect.topLeft(), draw_rect.bottomRight())
                if is_prism:
                    rim_grad.setColorAt(0.0, QColor(255, 255, 255, int((155 + 85 * mag_t) * alpha)))
                    rim_grad.setColorAt(0.32, QColor(165, 232, 255, int((85 + 75 * mag_t) * alpha)))
                    rim_grad.setColorAt(0.68, QColor(215, 185, 255, int((80 + 75 * mag_t) * alpha)))
                    rim_grad.setColorAt(1.0, QColor(255, 255, 255, int((125 + 80 * mag_t) * alpha)))
                else:
                    rim_grad.setColorAt(0.0, QColor(255, 255, 255, int((135 + 85 * mag_t) * alpha)))
                    rim_grad.setColorAt(0.5, QColor(255, 255, 255, int(45 * alpha)))
                    rim_grad.setColorAt(1.0, QColor(225, 240, 255, int((95 + 70 * mag_t) * alpha)))
                painter.setPen(QPen(rim_grad, 1.0 + 0.35 * mag_t))
            else:
                painter.setBrush(tile_bg)
                painter.setPen(QPen(tile_border, 0.75 + 0.35 * mag_t))
            painter.drawRoundedRect(draw_rect, 15.0, 15.0)

            # macOS Dock icon magnification & upward lift
            badge_size = base_badge * scale
            badge_x = draw_rect.center().x() - badge_size / 2.0
            base_badge_y = rect.top() + max(6.0, (row_h - base_badge - 20.0) * 0.44)
            badge_y = base_badge_y - (badge_size - base_badge) * 0.5 - mag_t * 7.5
            badge_rect = QRectF(badge_x, badge_y, badge_size, badge_size)

            pm, needs_light_bg = self._icon_loader.get_icon(
                tab.get("action_type", "url"), tab.get("target", "")
            )
            if pm is not None and not pm.isNull():
                if needs_light_bg:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(255, 255, 255, int(230 * alpha)))
                    painter.drawRoundedRect(badge_rect, 9.0 * scale, 9.0 * scale)
                    pad_in = 3.2 * scale
                else:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(255, 255, 255, int((18 + 20 * mag_t) * alpha)))
                    painter.drawRoundedRect(badge_rect, 9.0 * scale, 9.0 * scale)
                    pad_in = 2.2 * scale

                icon_rect = badge_rect.adjusted(pad_in, pad_in, -pad_in, -pad_in)
                icon_path = QPainterPath()
                icon_path.addRoundedRect(icon_rect, 6.5 * scale, 6.5 * scale)
                painter.save()
                painter.setOpacity(alpha)
                painter.setClipPath(icon_path)
                painter.drawPixmap(icon_rect, pm, QRectF(pm.rect()))
                painter.restore()
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_qcolor(tab_hex, int((48 + 30 * mag_t) * alpha)))
                painter.drawRoundedRect(badge_rect, 10.0 * scale, 10.0 * scale)

                icon_text = tab.get("icon", "•")
                painter.setFont(QFont("Segoe UI Emoji", max(10, int(12 * scale))))
                painter.setPen(_qcolor("#FFFFFF", int(245 * alpha)))
                painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, icon_text)

            # Label anchored near bottom of card
            label_font = QFont(font_family, 9, QFont.Weight.DemiBold if is_hov else QFont.Weight.Medium)
            painter.setFont(label_font)
            fm_lbl = QFontMetrics(label_font)
            elided = fm_lbl.elidedText(
                tab.get("label", "Tab"),
                Qt.TextElideMode.ElideRight,
                int(tw - 6),
            )
            label_rect = QRectF(
                draw_rect.left() + 3.0,
                rect.bottom() - 18.0,
                draw_rect.width() - 6.0,
                16.0,
            )
            self._draw_crisp_text(
                painter,
                label_rect,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                elided,
                text_col if (is_hov or mag_t > 0.5) else muted_col,
                shadow_alpha=85,
            )

            # Keycap shortcut badge (1..9) shown only in keyboard hotkey mode
            if self._keyboard_mode and idx < 9:
                key_rect = QRectF(draw_rect.left() + 5.0, draw_rect.top() + 5.0, 15.0, 15.0)
                painter.setPen(QPen(QColor(255, 255, 255, int(130 * alpha)), 0.8))
                painter.setBrush(QColor(255, 255, 255, int((75 if is_hov else 38) * alpha)))
                painter.drawRoundedRect(key_rect, 4.5, 4.5)
                painter.setFont(QFont(font_family, 7, QFont.Weight.Bold))
                painter.setPen(QColor(255, 255, 255, int(235 * alpha)))
                painter.drawText(key_rect, Qt.AlignmentFlag.AlignCenter, str(idx + 1))

        painter.restore()

        # Overflow scroll affordance (subtle edge chevrons + bottom scroll indicator bar)
        if self._max_scroll > 1.0:
            ind_w = min(84.0, avail_w * 0.24)
            ind_h = 3.0
            ind_x = pill.center().x() - ind_w / 2.0
            ind_y = pill.bottom() - 6.5
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int(42 * alpha)))
            painter.drawRoundedRect(QRectF(ind_x, ind_y, ind_w, ind_h), 1.5, 1.5)

            ratio = max(0.18, min(0.85, avail_w / max(1.0, base_total_w)))
            thumb_w = ind_w * ratio
            scroll_t = max(0.0, min(1.0, self._scroll_offset / self._max_scroll))
            thumb_x = ind_x + (ind_w - thumb_w) * scroll_t
            painter.setBrush(QColor(255, 255, 255, int(190 * alpha)))
            painter.drawRoundedRect(QRectF(thumb_x, ind_y, thumb_w, ind_h), 1.5, 1.5)

            painter.setFont(QFont(font_family, 10, QFont.Weight.Bold))
            if self._scroll_offset > 2.0:
                self._draw_crisp_text(
                    painter,
                    QRectF(pill.left() + 4.0, row_top, 14.0, row_h),
                    Qt.AlignmentFlag.AlignCenter,
                    "‹",
                    QColor(255, 255, 255, int(175 * alpha)),
                    shadow_alpha=80,
                )
            if self._scroll_offset < self._max_scroll - 2.0:
                self._draw_crisp_text(
                    painter,
                    QRectF(pill.right() - 18.0, row_top, 14.0, row_h),
                    Qt.AlignmentFlag.AlignCenter,
                    "›",
                    QColor(255, 255, 255, int(175 * alpha)),
                    shadow_alpha=80,
                )

    def _paint_activity_bar(
        self,
        painter: QPainter,
        rect: QRectF,
        alpha: float,
        font_family: str,
        text_col: QColor,
        muted_col: QColor,
    ) -> None:
        """Render Now Playing media controls and/or active Countdown Timer chip."""
        show_media = bool(self.config["appearance"].get("show_media", True))
        media_on = show_media and self._media.has_session and (self._media.is_playing or self._music_player_mode)
        timer_on = self._timer_remaining_sec > 0 or self._timer_done_flash

        painter.setPen(QPen(QColor(255, 255, 255, int(48 * alpha)), 0.8))
        painter.setBrush(QColor(255, 255, 255, int(22 * alpha)))
        painter.drawRoundedRect(rect, 11.0, 11.0)

        right_lim = rect.right() - 6.0

        if timer_on:
            t_txt = "Done!" if self._timer_done_flash else self._format_timer(self._timer_remaining_sec)
            t_col = QColor("#30D158" if self._timer_done_flash else "#FFD60A")
            t_col.setAlpha(int(245 * alpha))

            stop_rect = QRectF(right_lim - 18.0, rect.center().y() - 9.0, 18.0, 18.0)
            self._timer_rects["stop"] = stop_rect
            s_hov = self._hovered_timer_btn == "stop"
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int((52 if s_hov else 24) * alpha)))
            painter.drawEllipse(stop_rect)
            sc = stop_rect.center()
            painter.setPen(QPen(QColor(255, 255, 255, int(220 * alpha)), 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(sc.x() - 2.6, sc.y() - 2.6), QPointF(sc.x() + 2.6, sc.y() + 2.6))
            painter.drawLine(QPointF(sc.x() + 2.6, sc.y() - 2.6), QPointF(sc.x() - 2.6, sc.y() + 2.6))

            right_lim = stop_rect.left() - 4.0
            if not self._timer_done_flash:
                tog_rect = QRectF(right_lim - 18.0, rect.center().y() - 9.0, 18.0, 18.0)
                self._timer_rects["toggle"] = tog_rect
                t_hov = self._hovered_timer_btn == "toggle"
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, int((52 if t_hov else 24) * alpha)))
                painter.drawEllipse(tog_rect)
                tc = tog_rect.center()
                painter.setBrush(QColor(255, 255, 255, int(230 * alpha)))
                if self._timer_running:
                    painter.drawRect(QRectF(tc.x() - 2.6, tc.y() - 3.0, 1.8, 6.0))
                    painter.drawRect(QRectF(tc.x() + 0.8, tc.y() - 3.0, 1.8, 6.0))
                else:
                    tri = QPolygonF([QPointF(tc.x() - 2.0, tc.y() - 3.2), QPointF(tc.x() + 3.2, tc.y()), QPointF(tc.x() - 2.0, tc.y() + 3.2)])
                    painter.drawPolygon(tri)
                right_lim = tog_rect.left() - 6.0

            t_font = QFont(font_family, 9, QFont.Weight.Bold)
            painter.setFont(t_font)
            tw = max(42.0, QFontMetrics(t_font).horizontalAdvance(t_txt) + 10.0)
            t_rect = QRectF(right_lim - tw, rect.top(), tw, rect.height())
            self._draw_crisp_text(painter, t_rect, Qt.AlignmentFlag.AlignCenter, t_txt, t_col)
            right_lim = t_rect.left() - 8.0

            if not media_on:
                lbl_font = QFont(font_family, 9, QFont.Weight.Medium)
                painter.setFont(lbl_font)
                self._draw_crisp_text(
                    painter,
                    QRectF(rect.left() + 10.0, rect.top(), max(40.0, right_lim - rect.left() - 10.0), rect.height()),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    f"⏱  {self._timer_label}",
                    text_col,
                )
                return

        if media_on:
            # Transport buttons on right of media strip
            btn_s = 20.0
            for mkey in ("next", "play", "prev"):
                mrect = QRectF(right_lim - btn_s, rect.center().y() - btn_s / 2.0, btn_s, btn_s)
                self._media_rects[mkey] = mrect
                mhov = self._hovered_media_btn == mkey
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, int((58 if mhov else 22) * alpha)))
                painter.drawEllipse(mrect)
                mc = mrect.center()
                painter.setBrush(QColor(255, 255, 255, int((250 if mhov else 210) * alpha)))
                if mkey == "play":
                    if self._media.is_playing:
                        painter.drawRect(QRectF(mc.x() - 2.8, mc.y() - 3.4, 2.0, 6.8))
                        painter.drawRect(QRectF(mc.x() + 0.8, mc.y() - 3.4, 2.0, 6.8))
                    else:
                        painter.drawPolygon(QPolygonF([QPointF(mc.x() - 2.2, mc.y() - 3.6), QPointF(mc.x() + 3.6, mc.y()), QPointF(mc.x() - 2.2, mc.y() + 3.6)]))
                elif mkey == "next":
                    painter.drawPolygon(QPolygonF([QPointF(mc.x() - 3.2, mc.y() - 3.0), QPointF(mc.x() + 1.4, mc.y()), QPointF(mc.x() - 3.2, mc.y() + 3.0)]))
                    painter.drawRect(QRectF(mc.x() + 1.8, mc.y() - 3.0, 1.4, 6.0))
                elif mkey == "prev":
                    painter.drawPolygon(QPolygonF([QPointF(mc.x() + 3.2, mc.y() - 3.0), QPointF(mc.x() - 1.4, mc.y()), QPointF(mc.x() + 3.2, mc.y() + 3.0)]))
                    painter.drawRect(QRectF(mc.x() - 3.2, mc.y() - 3.0, 1.4, 6.0))
                right_lim = mrect.left() - 3.0

            # Album art or music badge on left
            art_rect = QRectF(rect.left() + 5.0, rect.center().y() - 10.0, 20.0, 20.0)
            if self._media.artwork is not None and not self._media.artwork.isNull():
                art_path = QPainterPath()
                art_path.addRoundedRect(art_rect, 5.0, 5.0)
                painter.save()
                painter.setOpacity(alpha)
                painter.setClipPath(art_path)
                painter.drawPixmap(art_rect, self._media.artwork, QRectF(self._media.artwork.rect()))
                painter.restore()
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, int(35 * alpha)))
                painter.drawRoundedRect(art_rect, 5.0, 5.0)
                painter.setFont(QFont("Segoe UI Emoji", 9))
                painter.setPen(text_col)
                painter.drawText(art_rect, Qt.AlignmentFlag.AlignCenter, "♪")

            txt_x = art_rect.right() + 7.0
            txt_w = max(40.0, right_lim - txt_x - 4.0)
            self._media_rects["open_player"] = QRectF(rect.left() + 2.0, rect.top(), max(30.0, right_lim - rect.left() - 4.0), rect.height())
            track_str = self._media.title or "Playing Media"
            if self._media.artist:
                track_str = f"{track_str}  •  {self._media.artist}"
            m_font = QFont(font_family, 9, QFont.Weight.DemiBold)
            painter.setFont(m_font)
            elided = QFontMetrics(m_font).elidedText(track_str, Qt.TextElideMode.ElideRight, int(txt_w))
            self._draw_crisp_text(
                painter,
                QRectF(txt_x, rect.top(), txt_w, rect.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided,
                text_col if self._media.is_playing else muted_col,
            )

            # Subtle playback progress hairline along bottom of activity bar
            dur = self._media.duration_sec
            if dur > 0.0:
                pos_s = self._media.current_position_sec()
                ratio = max(0.0, min(1.0, pos_s / dur))
                prog_w = (rect.width() - 20.0) * ratio
                if prog_w > 1.0:
                    p_col = QColor(self._media.accent_color)
                    p_col.setAlpha(int(210 * alpha))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(p_col)
                    painter.drawRoundedRect(QRectF(rect.left() + 10.0, rect.bottom() - 2.4, prog_w, 1.8), 0.9, 0.9)

    def _paint_music_player(
        self,
        painter: QPainter,
        rect: QRectF,
        alpha: float,
        font_family: str,
        text_col: QColor,
        muted_col: QColor,
    ) -> None:
        """Render full iPhone (iOS) Dynamic Island Music Player with album art, waveform & timeline."""
        accent = QColor(self._media.accent_color)
        accent_glow = QColor(accent)
        accent_glow.setAlpha(int(68 * alpha))

        # Subtle album-tinted ambient glow inside the player card
        card_path = QPainterPath()
        card_path.addRoundedRect(rect, 18.0, 18.0)
        painter.setPen(QPen(QColor(255, 255, 255, int(44 * alpha)), 0.85))
        painter.setBrush(QColor(255, 255, 255, int(16 * alpha)))
        painter.drawPath(card_path)

        # 1. Large rounded-square Album Cover (scales smoothly on play/pause like iOS)
        base_art = 60.0
        art_sz = base_art * max(0.80, min(1.02, self._art_scale))
        art_cx = rect.left() + 12.0 + base_art / 2.0
        art_cy = rect.top() + 10.0 + base_art / 2.0
        art_rect = QRectF(art_cx - art_sz / 2.0, art_cy - art_sz / 2.0, art_sz, art_sz)

        glow_r = QRadialGradient(QPointF(art_cx, art_cy), base_art * 0.95)
        glow_r.setColorAt(0.0, accent_glow)
        glow_r.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow_r)
        painter.drawEllipse(QPointF(art_cx, art_cy), base_art * 0.9, base_art * 0.9)

        if self._media.artwork is not None and not self._media.artwork.isNull():
            art_path = QPainterPath()
            art_path.addRoundedRect(art_rect, 13.0, 13.0)
            painter.save()
            painter.setOpacity(alpha)
            painter.setClipPath(art_path)
            painter.drawPixmap(art_rect, self._media.artwork, QRectF(self._media.artwork.rect()))
            painter.restore()
            painter.setPen(QPen(QColor(255, 255, 255, int(75 * alpha)), 0.9))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(art_rect, 13.0, 13.0)
        else:
            painter.setPen(QPen(QColor(255, 255, 255, int(65 * alpha)), 0.9))
            painter.setBrush(QColor(255, 255, 255, int(30 * alpha)))
            painter.drawRoundedRect(art_rect, 13.0, 13.0)
            painter.setFont(QFont("Segoe UI Emoji", 20))
            painter.setPen(text_col)
            painter.drawText(art_rect, Qt.AlignmentFlag.AlignCenter, "♪")

        # 2. Top-Right: Live 6-bar iOS Waveform + Back-to-Apps pill
        back_w, back_h = 54.0, 20.0
        back_rect = QRectF(rect.right() - back_w - 10.0, rect.top() + 10.0, back_w, back_h)
        self._media_rects["close_player"] = back_rect
        b_hov = self._hovered_media_btn == "close_player"
        painter.setPen(QPen(QColor(255, 255, 255, int((95 if b_hov else 48) * alpha)), 0.8))
        painter.setBrush(QColor(255, 255, 255, int((52 if b_hov else 22) * alpha)))
        painter.drawRoundedRect(back_rect, 10.0, 10.0)
        painter.setFont(QFont(font_family, 8, QFont.Weight.DemiBold))
        self._draw_crisp_text(painter, back_rect, Qt.AlignmentFlag.AlignCenter, "‹ Apps", text_col)

        wave_x = back_rect.left() - 34.0
        wave_cy = back_rect.center().y()
        wave_col = QColor(accent)
        wave_col.setAlpha(int((240 if self._media.is_playing else 120) * alpha))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(wave_col)
        for b in range(6):
            amp = (0.28 + 0.72 * abs(math.sin(self._wave_phase + b * 0.95))) if self._media.is_playing else 0.25
            bh = max(3.0, 15.0 * amp)
            bx = wave_x + b * 4.4
            painter.drawRoundedRect(QRectF(bx, wave_cy - bh / 2.0, 2.4, bh), 1.2, 1.2)

        # 3. Track Title & Artist
        info_x = rect.left() + 12.0 + base_art + 12.0
        info_w = max(60.0, wave_x - info_x - 8.0)
        title_font = QFont(font_family, 12, QFont.Weight.Bold)
        painter.setFont(title_font)
        title_txt = QFontMetrics(title_font).elidedText(
            self._media.title or "Playing Media", Qt.TextElideMode.ElideRight, int(info_w)
        )
        self._draw_crisp_text(
            painter,
            QRectF(info_x, rect.top() + 12.0, info_w, 22.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            title_txt,
            text_col,
        )

        artist_font = QFont(font_family, 9, QFont.Weight.Medium)
        painter.setFont(artist_font)
        artist_txt = QFontMetrics(artist_font).elidedText(
            self._media.artist or "Unknown Artist", Qt.TextElideMode.ElideRight, int(info_w)
        )
        self._draw_crisp_text(
            painter,
            QRectF(info_x, rect.top() + 34.0, info_w, 18.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            artist_txt,
            muted_col,
        )

        # 4. iOS Music Timeline / Scrubber (elapsed • track • -remaining)
        dur = self._media.duration_sec
        pos_sec = self._media.current_position_sec()
        ratio = max(0.0, min(1.0, pos_sec / dur)) if dur > 0.0 else 0.0

        tl_y = rect.top() + 78.0
        time_font = QFont(font_family, 8, QFont.Weight.Medium)
        painter.setFont(time_font)
        elapsed_str = self._format_timer(int(pos_sec)) if dur > 0 else "0:00"
        rem_str = f"-{self._format_timer(int(max(0.0, dur - pos_sec)))}" if dur > 0 else "-0:00"

        el_rect = QRectF(rect.left() + 12.0, tl_y - 8.0, 36.0, 16.0)
        rem_rect = QRectF(rect.right() - 52.0, tl_y - 8.0, 40.0, 16.0)
        self._draw_crisp_text(painter, el_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elapsed_str, muted_col)
        self._draw_crisp_text(painter, rem_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, rem_str, muted_col)

        tl_active = self._timeline_dragging or self._hovered_media_btn == "timeline"
        bar_h = 6.0 if tl_active else 4.0
        bar_left = el_rect.right() + 6.0
        bar_right = rem_rect.left() - 6.0
        track_rect = QRectF(bar_left, tl_y - bar_h / 2.0, max(40.0, bar_right - bar_left), bar_h)
        self._timeline_rect = track_rect

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, int(45 * alpha)))
        painter.drawRoundedRect(track_rect, bar_h / 2.0, bar_h / 2.0)

        fill_w = track_rect.width() * ratio
        if fill_w > 0.5:
            fill_rect = QRectF(track_rect.left(), track_rect.top(), fill_w, bar_h)
            fill_col = QColor(255, 255, 255, int((245 if tl_active else 215) * alpha))
            painter.setBrush(fill_col)
            painter.drawRoundedRect(fill_rect, bar_h / 2.0, bar_h / 2.0)

        if tl_active and dur > 0.0:
            knob_x = track_rect.left() + fill_w
            painter.setBrush(QColor(255, 255, 255, int(250 * alpha)))
            painter.drawEllipse(QPointF(knob_x, tl_y), 5.0, 5.0)

        # 5. Centered iOS Transport Controls (Prev • Play/Pause • Next)
        ctrl_cy = rect.bottom() - 22.0
        cx = rect.center().x()
        specs = [
            ("prev", cx - 54.0, 28.0),
            ("play", cx, 34.0),
            ("next", cx + 54.0, 28.0),
        ]
        for mkey, bx, bsz in specs:
            brect = QRectF(bx - bsz / 2.0, ctrl_cy - bsz / 2.0, bsz, bsz)
            self._media_rects[mkey] = brect
            mhov = self._hovered_media_btn == mkey
            painter.setPen(Qt.PenStyle.NoPen)
            if mkey == "play":
                painter.setBrush(QColor(255, 255, 255, int((68 if mhov else 38) * alpha)))
            else:
                painter.setBrush(QColor(255, 255, 255, int((48 if mhov else 0) * alpha)))
            painter.drawEllipse(brect)

            mc = brect.center()
            painter.setBrush(QColor(255, 255, 255, int((255 if mhov else 230) * alpha)))
            if mkey == "play":
                if self._media.is_playing:
                    painter.drawRoundedRect(QRectF(mc.x() - 4.5, mc.y() - 5.5, 3.0, 11.0), 1.0, 1.0)
                    painter.drawRoundedRect(QRectF(mc.x() + 1.5, mc.y() - 5.5, 3.0, 11.0), 1.0, 1.0)
                else:
                    painter.drawPolygon(QPolygonF([
                        QPointF(mc.x() - 3.5, mc.y() - 6.0),
                        QPointF(mc.x() + 6.0, mc.y()),
                        QPointF(mc.x() - 3.5, mc.y() + 6.0),
                    ]))
            elif mkey == "next":
                painter.drawPolygon(QPolygonF([
                    QPointF(mc.x() - 5.5, mc.y() - 4.5),
                    QPointF(mc.x() + 2.0, mc.y()),
                    QPointF(mc.x() - 5.5, mc.y() + 4.5),
                ]))
                painter.drawRoundedRect(QRectF(mc.x() + 2.8, mc.y() - 4.5, 2.0, 9.0), 0.8, 0.8)
            elif mkey == "prev":
                painter.drawPolygon(QPolygonF([
                    QPointF(mc.x() + 5.5, mc.y() - 4.5),
                    QPointF(mc.x() - 2.0, mc.y()),
                    QPointF(mc.x() + 5.5, mc.y() + 4.5),
                ]))
                painter.drawRoundedRect(QRectF(mc.x() - 4.8, mc.y() - 4.5, 2.0, 9.0), 0.8, 0.8)

        # Register player_card last so transport/close buttons match first on click
        self._media_rects["player_card"] = rect

    def _paint_brightness_capsule(
        self,
        painter: QPainter,
        left_lim: float,
        right_lim: float,
        header_y: float,
        alpha: float,
        font_family: str,
        text_col: QColor,
    ) -> None:
        """Draw monochrome Liquid Glass Vernier tick-wave Brightness / Volume instrument."""
        avail = right_lim - left_lim
        mode = self._active_capsule_mode()
        val = self._get_capsule_value()
        if avail < 125.0 or mode is None or val is None:
            self._bright_capsule_rect = QRectF()
            self._capsule_mode_rect = QRectF()
            self._bright_track_rect = QRectF()
            self._bright_down_rect = QRectF()
            self._bright_up_rect = QRectF()
            return

        active = self._brightness_dragging or bool(self._brightness_hover)
        pct = max(0.0, min(1.0, val / 100.0))

        cap_w = min(236.0, avail)
        cap_h = 26.0 if active else 24.0
        cap_x = left_lim + (avail - cap_w) / 2.0
        cap_y = header_y + (24.0 - cap_h) / 2.0
        cap_rect = QRectF(cap_x, cap_y, cap_w, cap_h)
        self._bright_capsule_rect = cap_rect

        # Monochrome Liquid Glass lens shell (matches island palette)
        cap_grad = QLinearGradient(cap_rect.topLeft(), cap_rect.bottomLeft())
        cap_grad.setColorAt(0.0, QColor(255, 255, 255, int((58 if active else 34) * alpha)))
        cap_grad.setColorAt(0.55, QColor(255, 255, 255, int((24 if active else 14) * alpha)))
        cap_grad.setColorAt(1.0, QColor(235, 242, 255, int((34 if active else 18) * alpha)))
        painter.setBrush(cap_grad)

        rim = QLinearGradient(cap_rect.topLeft(), cap_rect.bottomRight())
        rim.setColorAt(0.0, QColor(255, 255, 255, int((185 if active else 115) * alpha)))
        rim.setColorAt(0.5, QColor(255, 255, 255, int((55 if active else 32) * alpha)))
        rim.setColorAt(1.0, QColor(255, 255, 255, int((145 if active else 85) * alpha)))
        painter.setPen(QPen(rim, 1.0 if active else 0.85))
        painter.drawRoundedRect(cap_rect, cap_h / 2.0, cap_h / 2.0)

        # Left mode toggle icon (Sun = Brightness, Speaker = Volume)
        mode_rect = QRectF(cap_rect.left() + 3.0, cap_rect.top() + 2.0, 20.0, cap_h - 4.0)
        self._capsule_mode_rect = mode_rect
        mode_hov = self._brightness_hover == "mode"
        if mode_hov:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int(45 * alpha)))
            painter.drawEllipse(mode_rect.adjusted(1.5, 1.5, -1.5, -1.5))
        mc = mode_rect.center()
        painter.setPen(
            QPen(
                _qcolor("#FFFFFF", int((245 if mode_hov else 190) * alpha)),
                1.25,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if mode == "brightness":
            painter.drawEllipse(mc, 2.5, 2.5)
            for a in range(0, 360, 60):
                rad = math.radians(a)
                painter.drawLine(
                    QPointF(mc.x() + math.cos(rad) * 4.0, mc.y() + math.sin(rad) * 4.0),
                    QPointF(mc.x() + math.cos(rad) * 5.2, mc.y() + math.sin(rad) * 5.2),
                )
        else:
            # Speaker glyph
            spk = QPolygonF([
                QPointF(mc.x() - 4.2, mc.y() - 1.8),
                QPointF(mc.x() - 2.2, mc.y() - 1.8),
                QPointF(mc.x() + 0.5, mc.y() - 3.8),
                QPointF(mc.x() + 0.5, mc.y() + 3.8),
                QPointF(mc.x() - 2.2, mc.y() + 1.8),
                QPointF(mc.x() - 4.2, mc.y() + 1.8),
            ])
            painter.drawPolygon(spk)
            if not self._volume_muted and val > 0:
                painter.drawArc(QRectF(mc.x() - 1.0, mc.y() - 3.2, 5.2, 6.4), -45 * 16, 90 * 16)
            else:
                painter.drawLine(QPointF(mc.x() + 2.0, mc.y() - 2.2), QPointF(mc.x() + 4.8, mc.y() + 2.2))
                painter.drawLine(QPointF(mc.x() + 4.8, mc.y() - 2.2), QPointF(mc.x() + 2.0, mc.y() + 2.2))

        btn_w = 18.0
        down_rect = QRectF(mode_rect.right() + 1.0, cap_rect.top() + 2.0, btn_w, cap_h - 4.0)
        up_rect = QRectF(cap_rect.right() - btn_w - 3.0, cap_rect.top() + 2.0, btn_w, cap_h - 4.0)
        self._bright_down_rect = down_rect
        self._bright_up_rect = up_rect

        # Minimal monochrome hairline '-' stepper
        down_hov = self._brightness_hover == "down"
        if down_hov:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int(45 * alpha)))
            painter.drawEllipse(down_rect.adjusted(1.5, 1.5, -1.5, -1.5))
        dc = down_rect.center()
        painter.setPen(
            QPen(
                _qcolor("#FFFFFF", int((245 if down_hov else 175) * alpha)),
                1.35,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(QPointF(dc.x() - 3.2, dc.y()), QPointF(dc.x() + 3.2, dc.y()))

        # Minimal monochrome hairline '+' stepper
        up_hov = self._brightness_hover == "up"
        if up_hov:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int(45 * alpha)))
            painter.drawEllipse(up_rect.adjusted(1.5, 1.5, -1.5, -1.5))
        uc = up_rect.center()
        painter.setPen(
            QPen(
                _qcolor("#FFFFFF", int((245 if up_hov else 175) * alpha)),
                1.35,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(QPointF(uc.x() - 3.2, uc.y()), QPointF(uc.x() + 3.2, uc.y()))
        painter.drawLine(QPointF(uc.x(), uc.y() - 3.2), QPointF(uc.x(), uc.y() + 3.2))

        # Monochrome percentage readout badge on right inside capsule
        pct_txt = "Mute" if (mode == "volume" and self._volume_muted) else f"{val}%"
        pct_font = QFont(font_family, 8, QFont.Weight.DemiBold)
        painter.setFont(pct_font)
        pct_w = max(26.0, QFontMetrics(pct_font).horizontalAdvance("100%") + 4.0)
        pct_rect = QRectF(up_rect.left() - pct_w - 2.0, cap_rect.top(), pct_w, cap_h)
        self._draw_crisp_text(
            painter,
            pct_rect,
            Qt.AlignmentFlag.AlignCenter,
            pct_txt,
            _qcolor("#FFFFFF", int((250 if active else 205) * alpha)),
            shadow_alpha=70,
        )

        # Center kinetic Vernier Tick-Wave scale (pure monochrome Liquid Glass)
        track_left = down_rect.right() + 4.0
        track_right = pct_rect.left() - 5.0
        track_h = cap_h - 6.0
        track_rect = QRectF(
            track_left,
            cap_rect.center().y() - track_h / 2.0,
            max(40.0, track_right - track_left),
            track_h,
        )
        self._bright_track_rect = track_rect

        thumb_x = track_rect.left() + track_rect.width() * pct
        cy = track_rect.center().y()

        # Subtle frosted liquid meniscus fill behind lit ticks
        if pct > 0.01:
            fill_w = max(2.0, thumb_x - track_rect.left())
            meniscus_rect = QRectF(track_rect.left(), track_rect.top() + 1.5, fill_w, track_h - 3.0)
            meniscus_grad = QLinearGradient(meniscus_rect.topLeft(), meniscus_rect.topRight())
            meniscus_grad.setColorAt(0.0, QColor(255, 255, 255, int(14 * alpha)))
            meniscus_grad.setColorAt(0.75, QColor(255, 255, 255, int((36 if active else 24) * alpha)))
            meniscus_grad.setColorAt(1.0, QColor(255, 255, 255, int((72 if active else 48) * alpha)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(meniscus_grad)
            painter.drawRoundedRect(meniscus_rect, 4.0, 4.0)

        # 21 precision micrometer ticks that ripple taller in a Gaussian wave around thumb_x
        num_ticks = 21
        sigma = max(14.0, track_rect.width() * 0.16)
        for i in range(num_ticks):
            t = i / (num_ticks - 1)
            tx = track_rect.left() + t * track_rect.width()
            dist = abs(tx - thumb_x)
            wave = math.exp(-(dist * dist) / (2.0 * sigma * sigma))
            is_major = (i % 5 == 0)
            base_h = 6.5 if is_major else 4.0
            tick_h = base_h + wave * (8.5 if active else 6.5)
            lit = tx <= thumb_x + 0.5
            tick_alpha = int(((195 + 55 * wave) if lit else (52 + 75 * wave)) * alpha)
            tick_w = 1.45 if (wave > 0.65 or is_major) else 1.05
            painter.setPen(
                QPen(
                    QColor(255, 255, 255, min(255, tick_alpha)),
                    tick_w,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(tx, cy - tick_h / 2.0), QPointF(tx, cy + tick_h / 2.0))

        # Crisp crystal needle at current brightness level
        needle_h = track_h - 1.0
        painter.setPen(
            QPen(
                QColor(255, 255, 255, int(250 * alpha)),
                1.8 if active else 1.5,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(QPointF(thumb_x, cy - needle_h / 2.0), QPointF(thumb_x, cy + needle_h / 2.0))
