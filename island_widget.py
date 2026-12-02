"""Main Dynamic Island floating pill widget with smooth spring animations."""

from __future__ import annotations

from ctypes import wintypes
from datetime import datetime
import math
import sys
import time
from typing import Any, Callable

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
    QRadialGradient,
    QWheelEvent,
)
from PyQt6.QtWidgets import QApplication, QMenu, QWidget

from icon_loader import IconLoader
from win_utils import (
    apply_overlay_exstyle,
    get_battery_status,
    get_foreground_hwnd,
    is_foreground_fullscreen,
    launch_target,
    register_global_hotkey,
    restore_foreground_hwnd,
    set_no_activate,
    unregister_global_hotkey,
    update_dwm_blur_region,
)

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
        self._last_blur_key: tuple[int, int, int, int, int, bool] | None = None

        # macOS Dock magnification & Liquid Glass specular cursor tracking
        self._dock_mouse_x: float | None = None
        self._dock_scales: list[float] = []
        self._glass_cursor: QPointF | None = None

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

    def _setup_animations_and_timers(self) -> None:
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._on_anim_value)
        self._anim.finished.connect(self._on_anim_finished)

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

        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._clear_flash)

        self._dock_timer = QTimer(self)
        self._dock_timer.setInterval(16)
        self._dock_timer.timeout.connect(self._tick_dock_magnification)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        hwnd = int(self.winId())
        apply_overlay_exstyle(hwnd)
        self._sync_hotkey()
        self._last_blur_key = None
        self.update()

    def closeEvent(self, event) -> None:  # noqa: N802
        unregister_global_hotkey(int(self.winId()), HOTKEY_ID)
        super().closeEvent(event)

    def _sync_hotkey(self) -> None:
        if not self.winId():
            return
        preferred = self.config["behavior"].get("hotkey", "Ctrl+Space")
        self.active_hotkey = register_global_hotkey(int(self.winId()), HOTKEY_ID, preferred)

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

        self._reposition_window()
        self._refresh_clock_and_battery()
        if self.isVisible():
            self._sync_hotkey()

        if beh.get("hide_in_fullscreen", True):
            if not self._fullscreen_timer.isActive():
                self._fullscreen_timer.start(2500)
        else:
            self._fullscreen_timer.stop()
            if self._hidden_by_fullscreen:
                self._hidden_by_fullscreen = False
                if not self._manually_hidden:
                    self.show()

        self.update()

    def _target_screen_geometry(self):
        screens = QApplication.screens()
        idx = int(self.config["behavior"].get("screen_index", 0))
        if 0 <= idx < len(screens):
            return screens[idx].geometry()
        primary = QApplication.primaryScreen()
        return primary.geometry() if primary else screens[0].geometry()

    def _reposition_window(self) -> None:
        app_cfg = self.config["appearance"]
        max_w = max(int(app_cfg["collapsed_width"]), int(app_cfg["expanded_width"]))
        max_h = max(int(app_cfg["collapsed_height"]), int(app_cfg["expanded_height"]))

        # Account for up to ~8% spring overshoot + expanded drop offset
        win_w = int(max_w * 1.08) + SHADOW_PAD * 2
        win_h = int(max_h * 1.08) + SHADOW_PAD * 2 + 12

        screen_geo = self._target_screen_geometry()
        offset_x = int(app_cfg.get("horizontal_offset", 0))
        top_margin = int(app_cfg.get("top_margin", 2))

        x = screen_geo.x() + (screen_geo.width() - win_w) // 2 + offset_x
        y = screen_geo.y() + top_margin - SHADOW_PAD
        self.setGeometry(x, y, win_w, win_h)

    def _pill_rect(self, progress: float | None = None) -> QRectF:
        p = self._progress if progress is None else progress
        app_cfg = self.config["appearance"]
        cw = float(app_cfg["collapsed_width"])
        ch = float(app_cfg["collapsed_height"])
        ew = float(app_cfg["expanded_width"])
        eh = float(app_cfg["expanded_height"])

        # Clamp width/height safely; allow slim top-edge handle line when collapsed
        w = max(50.0, _lerp(cw, ew, p))
        h = max(4.0, _lerp(ch, eh, p))
        x = (self.width() - w) / 2.0
        expand_drop = 8.0 if ch <= 16.0 else 0.0
        y = float(SHADOW_PAD) + _lerp(0.0, expand_drop, max(0.0, p))
        return QRectF(x, y, w, h)

    def _refresh_clock_and_battery(self) -> None:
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

        # Schedule next wakeup precisely to minimize CPU wakeups & battery drain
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
            self.hide()
        elif not is_fs and self._hidden_by_fullscreen:
            self._hidden_by_fullscreen = False
            self.show()

    def set_manually_hidden(self, hidden: bool) -> None:
        self._manually_hidden = hidden
        if hidden:
            self.hide()
        elif not self._hidden_by_fullscreen:
            self.show()

    def expand(self) -> None:
        self._collapse_timer.stop()
        if self._is_expanded and self._anim.state() != QVariantAnimation.State.Running:
            return
        self._is_expanded = True
        self._start_animation(1.0, expanding=True)

    def collapse(self, force: bool = False) -> None:
        if self._is_pinned and not force:
            return
        self._hover_timer.stop()
        was_kb = self._keyboard_mode
        prev_fg = self._prev_fg_hwnd
        self._exit_keyboard_mode()
        if not self._is_expanded and self._anim.state() != QVariantAnimation.State.Running:
            return
        self._is_expanded = False
        self._hovered_tab_idx = -1
        self._hovered_action = ""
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
        self._prev_fg_hwnd = 0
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
        self._flash_tab_idx = idx
        self._flash_timer.start(160)
        self.update()
        launch_target(tab.get("action_type", "url"), tab.get("target", ""))
        self._exit_keyboard_mode()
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
        super().keyPressEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802
        super().focusOutEvent(event)
        if self._keyboard_mode and (time.monotonic() - self._kb_opened_at) > 0.25:
            self._exit_keyboard_mode()
            if not self._is_pinned:
                self._collapse_timer.start(80)

    def _start_animation(self, target: float, expanding: bool) -> None:
        beh = self.config["behavior"]
        duration = max(100, int(beh.get("animation_duration_ms", 240)))
        style = beh.get("animation_style", "spring")

        # Disable DWM blur region churn while animating so Qt paints at locked 60+ fps
        if self._last_blur_key is not None and self._last_blur_key[5]:
            self._last_blur_key = (0, 0, 0, 0, 0, False, 0)
            update_dwm_blur_region(int(self.winId()), 0, 0, 0, 0, 0, False)

        self._anim.stop()
        self._anim.setDuration(duration if expanding else int(duration * 0.8))
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(target)

        if style == "spring":
            if expanding:
                curve = QEasingCurve(QEasingCurve.Type.OutBack)
                curve.setOvershoot(0.42)
            else:
                curve = QEasingCurve(QEasingCurve.Type.OutCubic)
        elif style == "snappy":
            curve = QEasingCurve(QEasingCurve.Type.OutExpo)
        else:
            curve = QEasingCurve(QEasingCurve.Type.InOutCubic)

        self._anim.setEasingCurve(curve)
        self._anim.start()

    def _on_anim_value(self, value: float) -> None:
        self._progress = float(value)
        self.update()

    def _on_anim_finished(self) -> None:
        self._progress = 1.0 if self._is_expanded else 0.0
        self._last_blur_key = None
        self.update()

    def _maybe_collapse(self) -> None:
        if self._is_pinned:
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
            if abs(diff) > 0.003:
                self._dock_scales[i] = cur + diff * 0.28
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
        self._glass_cursor = None
        if self._dock_mouse_x is not None:
            self._dock_mouse_x = None
            if not self._dock_timer.isActive():
                self._dock_timer.start()
        if self.config["behavior"].get("expand_on_hover", True) and not self._is_pinned:
            delay = int(self.config["behavior"].get("collapse_delay_ms", 160))
            self._collapse_timer.start(max(40, delay))
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = QPointF(event.position())
        pill = self._pill_rect()

        if self.config["behavior"].get("expand_on_hover", True):
            if pill.contains(pos):
                self._trigger_hover_expand()
            elif self._is_expanded and not self._is_pinned and not self._collapse_timer.isActive():
                delay = int(self.config["behavior"].get("collapse_delay_ms", 160))
                self._collapse_timer.start(max(40, delay))

        new_tab = -1
        new_action = ""
        dock_active = False
        if self._progress > 0.55:
            row_top_approx = pill.top() + 38.0
            if pos.y() >= row_top_approx and pill.contains(pos):
                dock_active = True
                self._dock_mouse_x = pos.x()
                if not self._dock_timer.isActive():
                    self._dock_timer.start()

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

        old_cursor = self._glass_cursor
        self._glass_cursor = pos if pill.contains(pos) else None
        cursor_moved = self.config["appearance"].get("liquid_glass", True) and (
            self._glass_cursor != old_cursor
        )

        if new_tab != self._hovered_tab_idx or new_action != self._hovered_action:
            self._hovered_tab_idx = new_tab
            self._hovered_action = new_action
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if (new_tab != -1 or new_action)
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
                return

        # Check tab tiles
        tabs = self.config.get("tabs", [])
        for idx, rect in enumerate(self._tab_rects):
            if rect.contains(pos) and idx < len(tabs):
                tab = tabs[idx]
                self._flash_tab_idx = idx
                self._flash_timer.start(180)
                self.update()
                launch_target(tab.get("action_type", "url"), tab.get("target", ""))
                if not self._is_pinned:
                    self._collapse_timer.start(260)
                return

        # Clicking empty area in header toggles collapse if not expand_on_hover
        if not self.config["behavior"].get("expand_on_hover", True):
            self.collapse(force=True)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if self._is_expanded and self._max_scroll > 0:
            delta = event.angleDelta().y() or event.angleDelta().x()
            self._scroll_offset = max(
                0.0, min(self._max_scroll, self._scroll_offset - delta * 0.45)
            )
            self.update()
            event.accept()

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

        chosen = menu.exec(global_pos)
        if chosen == open_act:
            launch_target(tab.get("action_type", "url"), tab.get("target", ""))
        elif chosen == edit_act:
            self.edit_tab_requested.emit(idx)
        elif chosen == remove_act:
            self.remove_tab_requested.emit(idx)
        elif chosen == settings_act:
            self.open_settings_requested.emit()

    def _show_island_context_menu(self, global_pos) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(self._menu_stylesheet())
        pin_act = menu.addAction("Unpin Island" if self._is_pinned else "Pin Expanded")
        add_act = menu.addAction("Add New Tab...")
        settings_act = menu.addAction("Customize Island...")
        menu.addSeparator()
        hide_act = menu.addAction("Hide Island")
        quit_act = menu.addAction("Quit")

        chosen = menu.exec(global_pos)
        if chosen == pin_act:
            self._is_pinned = not self._is_pinned
            if self._is_pinned:
                self.expand()
            self.update()
        elif chosen == add_act:
            self.add_tab_requested.emit()
        elif chosen == settings_act:
            self.open_settings_requested.emit()
        elif chosen == hide_act:
            self.set_manually_hidden(True)
        elif chosen == quit_act:
            self.quit_requested.emit()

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

    def _sync_dwm_blur(self, pill: QRectF, radius: float, enabled: bool) -> None:
        if self._anim.state() == QVariantAnimation.State.Running:
            return
        app_cfg = self.config["appearance"]
        bg_c = _qcolor(app_cfg.get("bg_color", "#F4F8FF"))
        alpha_u8 = max(20, min(220, int(app_cfg.get("bg_opacity", 36))))
        tint_abgr = (alpha_u8 << 24) | (bg_c.blue() << 16) | (bg_c.green() << 8) | bg_c.red()
        dpr = self.devicePixelRatioF()
        key = (
            round(pill.left() * dpr),
            round(pill.top() * dpr),
            round(pill.right() * dpr),
            round(pill.bottom() * dpr),
            round(radius * dpr),
            enabled,
            tint_abgr,
        )
        if key == self._last_blur_key:
            return
        self._last_blur_key = key
        update_dwm_blur_region(int(self.winId()), *key)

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

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        app_cfg = self.config["appearance"]
        frosted = bool(app_cfg.get("frosted_glass", True))
        liquid = bool(app_cfg.get("liquid_glass", True))
        p = self._progress
        clamped_p = max(0.0, min(1.0, p))
        pill = self._pill_rect(p)

        rc = float(app_cfg.get("corner_radius_collapsed", 17))
        re = float(app_cfg.get("corner_radius_expanded", 26))
        radius = min(pill.height() / 2.0, _lerp(rc, re, clamped_p))

        self._sync_dwm_blur(pill, radius, frosted)

        # 1. Subtle soft drop shadow (layered rounded paths; tight to avoid big hit area)
        for i in range(3):
            spread = (3 - i) * 1.6
            shadow_alpha = int((14 + 16 * clamped_p) * ((i + 1) / 3.0))
            s_rect = pill.adjusted(-spread * 0.5, spread * 0.35, spread * 0.5, spread)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, shadow_alpha))
            painter.drawRoundedRect(s_rect, radius + spread * 0.4, radius + spread * 0.4)

        # 2. Pill background + iOS .glassEffect(.regular) optical layers
        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill, radius, radius)

        bg_opacity = int(app_cfg.get("bg_opacity", 152 if liquid else 240))
        bg_color = _qcolor(app_cfg.get("bg_color", "#161B28"), bg_opacity)
        painter.fillPath(pill_path, bg_color)

        if liquid:
            # Top curved specular lens highlight + subtle bottom internal light bounce
            top_lens = QLinearGradient(pill.topLeft(), pill.bottomLeft())
            top_lens.setColorAt(0.0, QColor(255, 255, 255, int(88 + 16 * clamped_p)))
            top_lens.setColorAt(0.24, QColor(245, 250, 255, 34))
            top_lens.setColorAt(0.58, QColor(255, 255, 255, 6))
            top_lens.setColorAt(0.84, QColor(255, 255, 255, 10))
            top_lens.setColorAt(1.0, QColor(235, 245, 255, int(44 + 10 * clamped_p)))
            painter.fillPath(pill_path, top_lens)

            # Interactive liquid light catch following pointer
            if self._glass_cursor is not None:
                glow = QRadialGradient(self._glass_cursor, 105.0 + 40.0 * clamped_p)
                glow.setColorAt(0.0, QColor(255, 255, 255, 52))
                glow.setColorAt(0.45, QColor(225, 240, 255, 18))
                glow.setColorAt(1.0, QColor(255, 255, 255, 0))
                painter.fillPath(pill_path, glow)

            # Inner caustic refraction rim (skip when collapsed into ultra-slim line)
            if pill.height() >= 14.0:
                inner_rect = pill.adjusted(1.2, 1.2, -1.2, -1.2)
                inner_path = QPainterPath()
                inner_path.addRoundedRect(inner_rect, max(4.0, radius - 1.2), max(4.0, radius - 1.2))
                inner_rim = QLinearGradient(inner_rect.topLeft(), inner_rect.bottomLeft())
                inner_rim.setColorAt(0.0, QColor(255, 255, 255, 115))
                inner_rim.setColorAt(0.35, QColor(255, 255, 255, 26))
                inner_rim.setColorAt(0.78, QColor(255, 255, 255, 14))
                inner_rim.setColorAt(1.0, QColor(225, 240, 255, 64))
                painter.setPen(QPen(inner_rim, 0.95))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(inner_path)

            # Outer luminous .glassEffect specular edge
            border_w = float(app_cfg.get("border_width", 1.35))
            if border_w > 0:
                rim = QLinearGradient(pill.topLeft(), pill.bottomRight())
                rim.setColorAt(0.0, QColor(255, 255, 255, 215))
                rim.setColorAt(0.28, QColor(200, 232, 255, 120))
                rim.setColorAt(0.55, QColor(255, 255, 255, 62))
                rim.setColorAt(0.82, QColor(230, 215, 255, 110))
                rim.setColorAt(1.0, QColor(255, 255, 255, 185))
                painter.setPen(QPen(rim, border_w))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(pill_path)
        else:
            sheen = QLinearGradient(pill.topLeft(), pill.bottomLeft())
            if frosted:
                sheen.setColorAt(0.0, QColor(255, 255, 255, int(36 + 10 * clamped_p)))
                sheen.setColorAt(0.45, QColor(255, 255, 255, 10))
                sheen.setColorAt(1.0, QColor(255, 255, 255, 4))
            else:
                sheen.setColorAt(0.0, QColor(255, 255, 255, int(14 + 6 * clamped_p)))
                sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillPath(pill_path, sheen)

            border_w = float(app_cfg.get("border_width", 1.15))
            if border_w > 0:
                border_alpha = int(app_cfg.get("border_opacity", 58 if frosted else 210))
                border_color = _qcolor(app_cfg.get("border_color", "#FFFFFF"), border_alpha)
                painter.setPen(QPen(border_color, border_w))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(pill_path)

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
        if pill.height() < 18.0:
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
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_color)
        painter.drawEllipse(QPointF(dot_x, dot_y), dot_r, dot_r)

        # Time string
        font = QFont(font_family, font_size, QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(text_col)
        show_dots = bool(app_cfg.get("show_mini_dots_collapsed", True))
        tabs = self.config.get("tabs", [])

        if show_dots and tabs:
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

        if clock_cfg.get("show_date_on_expand", True):
            date_font = QFont(font_family, 10, QFont.Weight.Medium)
            painter.setFont(date_font)
            self._draw_crisp_text(
                painter,
                QRectF(pill.left() + pad_x + time_w + 4, header_y + 1, 140.0, 22.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                f"•  {self._date_str}",
                muted_col,
            )

        # ── Header: Standard Battery Indicator (right) ──
        self._action_rects = {}
        cursor_x = pill.right() - pad_x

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

        # ── Tabs Row ──
        tabs = self.config.get("tabs", [])
        self._tab_rects = []
        if not tabs:
            painter.setFont(QFont(font_family, 10))
            painter.setPen(muted_col)
            painter.drawText(
                QRectF(pill.left() + pad_x, header_y + 38.0, pill.width() - pad_x * 2, 54.0),
                Qt.AlignmentFlag.AlignCenter,
                "No tabs yet — click + to add Chrome, ChatGPT, or any app",
            )
            return

        row_top = header_y + 34.0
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
            if app_cfg.get("liquid_glass", True) and not is_flash:
                card_grad = QLinearGradient(draw_rect.topLeft(), draw_rect.bottomLeft())
                top_a = int((52 + 48 * mag_t) * alpha)
                bot_a = int((18 + 26 * mag_t) * alpha)
                card_grad.setColorAt(0.0, QColor(255, 255, 255, top_a))
                card_grad.setColorAt(0.55, QColor(255, 255, 255, int((top_a + bot_a) * 0.42)))
                card_grad.setColorAt(1.0, QColor(235, 244, 255, bot_a))
                painter.setBrush(card_grad)
                rim_grad = QLinearGradient(draw_rect.topLeft(), draw_rect.bottomRight())
                rim_grad.setColorAt(0.0, QColor(255, 255, 255, int((135 + 85 * mag_t) * alpha)))
                rim_grad.setColorAt(0.5, QColor(255, 255, 255, int(45 * alpha)))
                rim_grad.setColorAt(1.0, QColor(225, 240, 255, int((95 + 70 * mag_t) * alpha)))
                painter.setPen(QPen(rim_grad, 0.95 + 0.35 * mag_t))
            else:
                painter.setBrush(tile_bg)
                painter.setPen(QPen(tile_border, 0.75 + 0.35 * mag_t))
            painter.drawRoundedRect(draw_rect, 14.0, 14.0)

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
