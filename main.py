"""Entry point for the lightweight Windows Dynamic Island application."""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys

from PyQt6.QtCore import QPointF, Qt, QTimer
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QDialog, QMenu, QSystemTrayIcon

from config import CONFIG_PATH, load_config, save_config
from island_widget import DynamicIslandWidget
from win_utils import is_startup_enabled, set_startup_enabled, trim_working_set

MUTEX_NAME = "Local\\DheerajDynamicIslandSingletonMutex"


def _create_tray_icon() -> QIcon:
    """Generate a crisp Dynamic Island tray icon in memory (zero image asset files)."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#0B0B10"))
    p.drawRoundedRect(4, 18, 56, 28, 14, 14)
    p.setBrush(QColor("#30D158"))
    p.drawEllipse(QPointF(18, 32), 5, 5)
    p.setBrush(QColor("#0A84FF"))
    p.drawEllipse(QPointF(34, 32), 4, 4)
    p.setBrush(QColor("#10A37F"))
    p.drawEllipse(QPointF(46, 32), 4, 4)
    p.end()
    return QIcon(pm)


class DynamicIslandApp:
    """Coordinates the Dynamic Island widget, system tray, and lazy Settings Studio."""

    def __init__(self) -> None:
        self.config = load_config()
        self._settings_dlg: object | None = None
        self._last_hotkey_notice: tuple[str, str | None] | None = None

        self.island = DynamicIslandWidget(self.config, on_config_changed=self.apply_and_save)
        self.island.open_settings_requested.connect(self.open_settings)
        self.island.add_tab_requested.connect(self.open_add_tab)
        self.island.edit_tab_requested.connect(self.open_edit_tab)
        self.island.remove_tab_requested.connect(self.remove_tab)
        self.island.quit_requested.connect(self.quit)
        self.island.hotkey_status_changed.connect(self._on_hotkey_status)
        self.island.timer_finished.connect(self._on_timer_finished)

        self._setup_tray()
        want_startup = bool(self.config["behavior"].get("launch_at_startup", True))
        if want_startup != is_startup_enabled():
            set_startup_enabled(want_startup, Path(__file__).resolve())
        self.island.show()
        QTimer.singleShot(1500, trim_working_set)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_create_tray_icon(), self.island)
        self.tray.setToolTip("Dynamic Island")

        menu = QMenu()
        self._toggle_vis_act = QAction("Hide Island", menu)
        self._toggle_vis_act.triggered.connect(self._toggle_visibility)

        expand_act = QAction("Toggle Expand", menu)
        expand_act.triggered.connect(self.island.toggle_expand)

        customize_act = QAction("Customize Island...", menu)
        customize_act.triggered.connect(self.open_settings)

        reload_act = QAction("Reload config.json", menu)
        reload_act.triggered.connect(self.reload_from_disk)

        quit_act = QAction("Exit", menu)
        quit_act.triggered.connect(self.quit)

        menu.addAction(self._toggle_vis_act)
        menu.addAction(expand_act)
        menu.addSeparator()
        menu.addAction(customize_act)
        menu.addAction(reload_act)
        menu.addSeparator()
        menu.addAction(quit_act)

        menu.aboutToShow.connect(
            lambda: self._toggle_vis_act.setText(
                "Show Island" if self.island._manually_hidden else "Hide Island"
            )
        )
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self.island._manually_hidden:
                self._toggle_visibility()
            else:
                self.island.toggle_expand()

    def _toggle_visibility(self) -> None:
        hidden = not self.island._manually_hidden
        self.island.set_manually_hidden(hidden)
        self._toggle_vis_act.setText("Show Island" if hidden else "Hide Island")

    def apply_and_save(self, new_config: dict) -> None:
        self.config = new_config
        saved = save_config(self.config, CONFIG_PATH)
        self.island.apply_config(self.config)
        want_startup = bool(self.config["behavior"].get("launch_at_startup", True))
        if want_startup != is_startup_enabled():
            set_startup_enabled(want_startup, Path(__file__).resolve())
        if not saved:
            self.tray.showMessage(
                "Dynamic Island",
                "Could not save config.json. The change will apply until the app exits.",
                QSystemTrayIcon.MessageIcon.Warning,
                5000,
            )

    def reload_from_disk(self) -> None:
        self.config = load_config(CONFIG_PATH)
        self.island.apply_config(self.config)
        want_startup = bool(self.config["behavior"].get("launch_at_startup", True))
        if want_startup != is_startup_enabled():
            set_startup_enabled(want_startup, Path(__file__).resolve())

    def open_settings(self) -> None:
        if self._settings_dlg is not None:
            self._settings_dlg.raise_()
            self._settings_dlg.activateWindow()
            return
        from settings_dialog import SettingsDialog

        dlg = SettingsDialog(
            self.config,
            on_apply=self.apply_and_save,
            script_path=Path(__file__).resolve(),
            active_hotkey=self.island.active_hotkey,
        )
        dlg.destroyed.connect(lambda: setattr(self, "_settings_dlg", None))
        self._settings_dlg = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def open_add_tab(self) -> None:
        from settings_dialog import TabEditorDialog

        dlg = TabEditorDialog()
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.config.setdefault("tabs", []).append(dlg.result_tab())
            self.apply_and_save(self.config)

    def open_edit_tab(self, idx: int) -> None:
        tabs = self.config.get("tabs", [])
        if not (0 <= idx < len(tabs)):
            return
        from settings_dialog import TabEditorDialog

        dlg = TabEditorDialog(tab=tabs[idx])
        if dlg.exec() == QDialog.DialogCode.Accepted:
            tabs[idx] = dlg.result_tab()
            self.apply_and_save(self.config)

    def remove_tab(self, idx: int) -> None:
        tabs = self.config.get("tabs", [])
        if 0 <= idx < len(tabs):
            tabs.pop(idx)
            self.apply_and_save(self.config)

    def _on_hotkey_status(self, preferred: str, active: str | None) -> None:
        if self._settings_dlg is not None and hasattr(self._settings_dlg, "update_hotkey_status"):
            self._settings_dlg.update_hotkey_status(preferred, active)

        notice = (preferred, active)
        if preferred == "Disabled" or active == preferred or notice == self._last_hotkey_notice:
            return
        self._last_hotkey_notice = notice
        if active:
            msg = f"{preferred} is in use by another app. Using {active} instead."
        else:
            msg = f"Could not register {preferred} (all fallback hotkeys are in use)."
        self.tray.showMessage(
            "Dynamic Island Hotkey",
            msg,
            QSystemTrayIcon.MessageIcon.Warning,
            4500,
        )

    def _on_timer_finished(self, label: str) -> None:
        self.tray.showMessage(
            "Dynamic Island Timer",
            f"{label} completed!",
            QSystemTrayIcon.MessageIcon.Information,
            5000,
        )

    def quit(self) -> None:
        self.tray.hide()
        QApplication.quit()


def main() -> int:
    # Single-instance mutex on Windows so launching twice doesn't stack overlays
    mutex_handle = None
    if sys.platform == "win32":
        mutex_handle = ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return 0

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Dynamic Island")

    controller = DynamicIslandApp()
    code = app.exec()
    del controller
    if mutex_handle:
        ctypes.windll.kernel32.CloseHandle(mutex_handle)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
