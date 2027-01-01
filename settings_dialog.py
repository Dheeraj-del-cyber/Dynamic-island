"""Live Customization Studio UI (created lazily and freed on close to save RAM)."""

from __future__ import annotations

import copy
import os
from typing import Any, Callable
import uuid

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from config import CONFIG_PATH, reset_config
from win_utils import is_startup_enabled, set_startup_enabled

PRESET_TABS: list[dict[str, str]] = [
    {"label": "ChatGPT", "icon": "✨", "color": "#10A37F", "action_type": "chrome_url", "target": "https://chatgpt.com"},
    {"label": "Claude", "icon": "◈", "color": "#D97757", "action_type": "chrome_url", "target": "https://claude.ai"},
    {"label": "Gemini", "icon": "✦", "color": "#8E75B2", "action_type": "chrome_url", "target": "https://gemini.google.com"},
    {"label": "Chrome", "icon": "🌐", "color": "#4285F4", "action_type": "app", "target": "chrome"},
    {"label": "YouTube", "icon": "▶", "color": "#FF2D55", "action_type": "chrome_url", "target": "https://www.youtube.com"},
    {"label": "Gmail", "icon": "✉", "color": "#EA4335", "action_type": "chrome_url", "target": "https://mail.google.com"},
    {"label": "Spotify", "icon": "🎵", "color": "#1DB954", "action_type": "chrome_url", "target": "https://open.spotify.com"},
    {"label": "VS Code", "icon": "⌘", "color": "#007ACC", "action_type": "app", "target": "code"},
    {"label": "Files", "icon": "📁", "color": "#FF9F0A", "action_type": "app", "target": "explorer"},
    {"label": "Settings", "icon": "⚙", "color": "#8E8E93", "action_type": "app", "target": "ms-settings:"},
]

THEME_PRESETS: dict[str, dict[str, Any]] = {
    "iPhone 18 Pro Max": {
        "frosted_glass": False,
        "liquid_glass": True,
        "prism_glass": False,
        "bg_color": "#050508",
        "bg_opacity": 242,
        "border_color": "#D4D8E2",
        "border_opacity": 145,
        "text_color": "#FFFFFF",
        "muted_text_color": "#A1A6B3",
        "accent_color": "#0A84FF",
        "tile_bg_color": "#FFFFFF",
        "tile_bg_opacity": 20,
        "tile_hover_color": "#FFFFFF",
        "tile_hover_opacity": 46,
    },
    "Prism Glass": {
        "frosted_glass": False,
        "liquid_glass": True,
        "prism_glass": True,
        "bg_color": "#141824",
        "bg_opacity": 148,
        "border_color": "#FFFFFF",
        "border_opacity": 190,
        "text_color": "#FFFFFF",
        "muted_text_color": "#E2E6F2",
        "accent_color": "#0A84FF",
        "tile_bg_color": "#FFFFFF",
        "tile_bg_opacity": 32,
        "tile_hover_color": "#FFFFFF",
        "tile_hover_opacity": 68,
    },
    "Liquid Glass": {
        "frosted_glass": False,
        "liquid_glass": True,
        "prism_glass": False,
        "bg_color": "#161B28",
        "bg_opacity": 152,
        "border_color": "#FFFFFF",
        "border_opacity": 185,
        "text_color": "#FFFFFF",
        "muted_text_color": "#E2E6F2",
        "accent_color": "#0A84FF",
        "tile_bg_color": "#FFFFFF",
        "tile_bg_opacity": 32,
        "tile_hover_color": "#FFFFFF",
        "tile_hover_opacity": 68,
    },
    "Frosted Glass": {
        "frosted_glass": True,
        "liquid_glass": False,
        "prism_glass": False,
        "bg_color": "#141620",
        "bg_opacity": 165,
        "border_color": "#FFFFFF",
        "border_opacity": 58,
        "text_color": "#F5F5F7",
        "muted_text_color": "#B4B6C4",
        "accent_color": "#0A84FF",
        "tile_bg_color": "#FFFFFF",
        "tile_bg_opacity": 22,
        "tile_hover_color": "#FFFFFF",
        "tile_hover_opacity": 44,
    },
    "Obsidian Glass": {
        "frosted_glass": False,
        "liquid_glass": False,
        "prism_glass": False,
        "bg_color": "#0B0B10",
        "bg_opacity": 240,
        "border_color": "#2C2C38",
        "border_opacity": 210,
        "text_color": "#F5F5F7",
        "muted_text_color": "#9A9AA6",
        "accent_color": "#0A84FF",
        "tile_bg_color": "#171720",
        "tile_bg_opacity": 205,
        "tile_hover_color": "#232331",
        "tile_hover_opacity": 235,
    },
    "Midnight Indigo": {
        "frosted_glass": False,
        "liquid_glass": False,
        "prism_glass": False,
        "bg_color": "#0C1022",
        "bg_opacity": 236,
        "border_color": "#2C3866",
        "border_opacity": 210,
        "text_color": "#EEF2FF",
        "muted_text_color": "#93A2CE",
        "accent_color": "#6366F1",
        "tile_bg_color": "#161D3B",
        "tile_bg_opacity": 205,
        "tile_hover_color": "#222C54",
        "tile_hover_opacity": 235,
    },
    "Emerald Stealth": {
        "frosted_glass": False,
        "liquid_glass": False,
        "prism_glass": False,
        "bg_color": "#07130F",
        "bg_opacity": 240,
        "border_color": "#1A4234",
        "border_opacity": 210,
        "text_color": "#ECFDF5",
        "muted_text_color": "#7EB6A0",
        "accent_color": "#10B981",
        "tile_bg_color": "#0F241D",
        "tile_bg_opacity": 205,
        "tile_hover_color": "#17362B",
        "tile_hover_opacity": 235,
    },
    "Crimson Neon": {
        "frosted_glass": False,
        "liquid_glass": False,
        "prism_glass": False,
        "bg_color": "#14090E",
        "bg_opacity": 242,
        "border_color": "#4B1E31",
        "border_opacity": 210,
        "text_color": "#FFF1F5",
        "muted_text_color": "#C28EA2",
        "accent_color": "#FF2D55",
        "tile_bg_color": "#231119",
        "tile_bg_opacity": 205,
        "tile_hover_color": "#341925",
        "tile_hover_opacity": 235,
    },
    "Frosted Light": {
        "frosted_glass": False,
        "liquid_glass": False,
        "prism_glass": False,
        "bg_color": "#F2F2F7",
        "bg_opacity": 235,
        "border_color": "#C7C7D1",
        "border_opacity": 210,
        "text_color": "#111116",
        "muted_text_color": "#555562",
        "accent_color": "#007AFF",
        "tile_bg_color": "#E2E2EA",
        "tile_bg_opacity": 205,
        "tile_hover_color": "#D3D3DF",
        "tile_hover_opacity": 235,
    },
}

DARK_STYLE = """
QDialog { background-color: #111118; color: #F2F2F7; font-family: 'Segoe UI'; font-size: 12px; }
QTabWidget::pane { border: 1px solid #262633; border-radius: 10px; background: #15151E; padding: 8px; }
QTabBar::tab { background: #1B1B26; color: #9C9CA8; padding: 8px 16px; border-top-left-radius: 8px; border-top-right-radius: 8px; margin-right: 4px; }
QTabBar::tab:selected { background: #0A84FF; color: #FFFFFF; font-weight: 600; }
QGroupBox { border: 1px solid #262633; border-radius: 10px; margin-top: 12px; padding: 12px 10px 10px 10px; font-weight: 600; color: #D8D8E2; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }
QListWidget { background: #0E0E14; border: 1px solid #262633; border-radius: 8px; padding: 4px; color: #F2F2F7; }
QListWidget::item { padding: 8px 10px; border-radius: 6px; margin: 2px 0; }
QListWidget::item:selected { background: #1F3A5F; color: #FFFFFF; }
QLineEdit, QComboBox { background: #0E0E14; border: 1px solid #2E2E3D; border-radius: 7px; padding: 6px 10px; color: #F5F5F7; }
QLineEdit:focus, QComboBox:focus { border-color: #0A84FF; }
QPushButton { background: #222230; color: #F2F2F7; border: 1px solid #323244; border-radius: 7px; padding: 6px 12px; }
QPushButton:hover { background: #2D2D3F; border-color: #4A4A64; }
QPushButton#primary { background: #0A84FF; border-color: #0A84FF; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #1B8FFF; }
QPushButton#danger { background: #3B161C; border-color: #7D2632; color: #FF8A98; }
QPushButton#danger:hover { background: #541D26; }
QCheckBox { spacing: 8px; color: #EAEAF2; }
QScrollArea { border: none; background: transparent; }
"""


class TabEditorDialog(QDialog):
    """Add or edit a single Dynamic Island tab."""

    def __init__(self, parent: QWidget | None = None, tab: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Tab" if tab else "Add Tab")
        self.setMinimumWidth(420)
        self.setStyleSheet(DARK_STYLE)

        data = copy.deepcopy(tab) if tab else {
            "id": uuid.uuid4().hex[:8],
            "label": "",
            "icon": "🌐",
            "color": "#0A84FF",
            "action_type": "chrome_url",
            "target": "https://",
        }
        self._tab_id = data.get("id") or uuid.uuid4().hex[:8]
        self._color = data.get("color", "#0A84FF")

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)

        self.label_edit = QLineEdit(data.get("label", ""))
        self.label_edit.setPlaceholderText("e.g. ChatGPT, Chrome, Notes")
        form.addRow("Label:", self.label_edit)

        icon_row = QHBoxLayout()
        self.icon_edit = QLineEdit(data.get("icon", "🌐"))
        self.icon_edit.setMaxLength(4)
        self.icon_edit.setFixedWidth(70)
        icon_row.addWidget(self.icon_edit)
        for emoji in ["🌐", "✨", "✦", "▶", "🎵", "⌘", "📁", "✉", "⚡", "📝"]:
            b = QPushButton(emoji)
            b.setFixedSize(30, 28)
            b.clicked.connect(lambda _, e=emoji: self.icon_edit.setText(e))
            icon_row.addWidget(b)
        icon_row.addStretch()
        form.addRow("Icon:", icon_row)

        self.color_btn = QPushButton(self._color)
        self._refresh_color_btn()
        self.color_btn.clicked.connect(self._pick_color)
        form.addRow("Badge Color:", self.color_btn)

        self.type_combo = QComboBox()
        self.type_combo.addItem("Open URL in Chrome", "chrome_url")
        self.type_combo.addItem("Open URL (Default Browser)", "url")
        self.type_combo.addItem("Launch Application / File", "app")
        self.type_combo.addItem("Run Shell Command", "command")
        idx = self.type_combo.findData(data.get("action_type", "chrome_url"))
        if idx >= 0:
            self.type_combo.setCurrentIndex(idx)
        form.addRow("Action Type:", self.type_combo)

        target_row = QHBoxLayout()
        self.target_edit = QLineEdit(data.get("target", ""))
        self.target_edit.setPlaceholderText("https://chatgpt.com  or  chrome  or  C:\\path\\app.exe")
        target_row.addWidget(self.target_edit)
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_app)
        target_row.addWidget(browse_btn)
        form.addRow("Target:", target_row)

        layout.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Tab")
        save_btn.setObjectName("primary")
        save_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def _refresh_color_btn(self) -> None:
        self.color_btn.setText(self._color)
        self.color_btn.setStyleSheet(
            f"background-color: {self._color}; color: #FFFFFF; font-weight: 600; border-radius: 7px;"
        )

    def _pick_color(self) -> None:
        c = QColorDialog.getColor(QColor(self._color), self, "Pick Tab Badge Color")
        if c.isValid():
            self._color = c.name()
            self._refresh_color_btn()

    def _browse_app(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Application or File", "", "Programs (*.exe *.lnk *.bat);;All Files (*.*)"
        )
        if path:
            self.target_edit.setText(path)
            self.type_combo.setCurrentIndex(self.type_combo.findData("app"))

    def _on_save(self) -> None:
        if not self.label_edit.text().strip():
            QMessageBox.warning(self, "Missing Label", "Please enter a label for this tab.")
            return
        if not self.target_edit.text().strip():
            QMessageBox.warning(self, "Missing Target", "Please enter a URL, app, or command.")
            return
        self.accept()

    def result_tab(self) -> dict[str, Any]:
        return {
            "id": self._tab_id,
            "label": self.label_edit.text().strip(),
            "icon": self.icon_edit.text().strip() or "•",
            "color": self._color,
            "action_type": self.type_combo.currentData(),
            "target": self.target_edit.text().strip(),
        }


class SettingsDialog(QDialog):
    """Full live Customization Studio for Dynamic Island."""

    def __init__(
        self,
        config: dict[str, Any],
        on_apply: Callable[[dict[str, Any]], None],
        script_path: Any,
        parent: QWidget | None = None,
        active_hotkey: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Dynamic Island — Customization Studio")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMinimumSize(640, 560)
        self.setStyleSheet(DARK_STYLE)

        self.config = copy.deepcopy(config)
        self._on_apply = on_apply
        self._script_path = script_path
        self._active_hotkey = active_hotkey
        self._color_buttons: dict[str, QPushButton] = {}
        self._sliders: dict[tuple[str, str], tuple[QSlider, QLabel]] = {}
        self._hotkey_status_lbl: QLabel | None = None

        root = QVBoxLayout(self)
        title = QLabel("Dynamic Island Studio")
        title.setFont(QFont("Segoe UI", 15, QFont.Weight.Bold))
        subtitle = QLabel("All changes apply live and save automatically.")
        subtitle.setStyleSheet("color: #9A9AA6; margin-bottom: 4px;")
        root.addWidget(title)
        root.addWidget(subtitle)

        self.tabs_widget = QTabWidget()
        self.tabs_widget.addTab(self._build_tabs_page(), "Quick Tabs")
        self.tabs_widget.addTab(self._build_appearance_page(), "Appearance & Size")
        self.tabs_widget.addTab(self._build_behavior_page(), "Clock, Motion & Power")
        root.addWidget(self.tabs_widget)

        footer = QHBoxLayout()
        reset_btn = QPushButton("Reset Defaults")
        reset_btn.setObjectName("danger")
        reset_btn.clicked.connect(self._reset_defaults)
        open_json_btn = QPushButton("Open config.json")
        open_json_btn.clicked.connect(lambda: os.startfile(str(CONFIG_PATH)))  # type: ignore[attr-defined]
        close_btn = QPushButton("Done")
        close_btn.setObjectName("primary")
        close_btn.clicked.connect(self.close)

        footer.addWidget(reset_btn)
        footer.addWidget(open_json_btn)
        footer.addStretch()
        footer.addWidget(close_btn)
        root.addLayout(footer)

    def _emit_apply(self) -> None:
        self._on_apply(copy.deepcopy(self.config))

    # ── Page 1: Tabs Manager ───────────────────────────────────────────────

    def _build_tabs_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        row = QHBoxLayout()
        self.tab_list = QListWidget()
        self.tab_list.itemDoubleClicked.connect(lambda _: self._edit_selected_tab())
        row.addWidget(self.tab_list, 1)

        btn_col = QVBoxLayout()
        add_btn = QPushButton("+ Add Custom Tab")
        add_btn.setObjectName("primary")
        add_btn.clicked.connect(self.open_add_tab_dialog)
        edit_btn = QPushButton("Edit")
        edit_btn.clicked.connect(self._edit_selected_tab)
        up_btn = QPushButton("Move Up")
        up_btn.clicked.connect(lambda: self._move_tab(-1))
        down_btn = QPushButton("Move Down")
        down_btn.clicked.connect(lambda: self._move_tab(1))
        del_btn = QPushButton("Remove")
        del_btn.setObjectName("danger")
        del_btn.clicked.connect(self._remove_selected_tab)

        for b in (add_btn, edit_btn, up_btn, down_btn, del_btn):
            btn_col.addWidget(b)
        btn_col.addStretch()
        row.addLayout(btn_col)
        layout.addLayout(row)

        # Quick-add presets
        preset_box = QGroupBox("1-Click Quick Presets")
        preset_wrap = QVBoxLayout(preset_box)
        row1 = QHBoxLayout()
        row2 = QHBoxLayout()
        for i, p in enumerate(PRESET_TABS):
            btn = QPushButton(f"{p['icon']} {p['label']}")
            btn.clicked.connect(lambda _, preset=p: self._add_preset_tab(preset))
            (row1 if i < 5 else row2).addWidget(btn)
        preset_wrap.addLayout(row1)
        preset_wrap.addLayout(row2)
        layout.addWidget(preset_box)

        self._refresh_tab_list()
        return page

    def _refresh_tab_list(self) -> None:
        self.tab_list.clear()
        for tab in self.config.get("tabs", []):
            txt = f"{tab.get('icon', '•')}   {tab.get('label', 'Tab')}   —   [{tab.get('action_type')}] {tab.get('target')}"
            self.tab_list.addItem(QListWidgetItem(txt))

    def open_add_tab_dialog(self) -> None:
        dlg = TabEditorDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.config.setdefault("tabs", []).append(dlg.result_tab())
            self._refresh_tab_list()
            self._emit_apply()

    def _add_preset_tab(self, preset: dict[str, str]) -> None:
        item = copy.deepcopy(preset)
        item["id"] = f"{preset['label'].lower()}_{uuid.uuid4().hex[:4]}"
        self.config.setdefault("tabs", []).append(item)
        self._refresh_tab_list()
        self._emit_apply()

    def _edit_selected_tab(self) -> None:
        idx = self.tab_list.currentRow()
        tabs = self.config.get("tabs", [])
        if not (0 <= idx < len(tabs)):
            return
        dlg = TabEditorDialog(self, tabs[idx])
        if dlg.exec() == QDialog.DialogCode.Accepted:
            tabs[idx] = dlg.result_tab()
            self._refresh_tab_list()
            self.tab_list.setCurrentRow(idx)
            self._emit_apply()

    def _move_tab(self, delta: int) -> None:
        idx = self.tab_list.currentRow()
        tabs = self.config.get("tabs", [])
        new_idx = idx + delta
        if not (0 <= idx < len(tabs)) or not (0 <= new_idx < len(tabs)):
            return
        tabs[idx], tabs[new_idx] = tabs[new_idx], tabs[idx]
        self._refresh_tab_list()
        self.tab_list.setCurrentRow(new_idx)
        self._emit_apply()

    def _remove_selected_tab(self) -> None:
        idx = self.tab_list.currentRow()
        tabs = self.config.get("tabs", [])
        if 0 <= idx < len(tabs):
            tabs.pop(idx)
            self._refresh_tab_list()
            self._emit_apply()

    # ── Page 2: Appearance & Size ──────────────────────────────────────────

    def _build_appearance_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        layout = QVBoxLayout(inner)

        # Theme Presets
        theme_box = QGroupBox("Theme Presets")
        theme_wrap = QVBoxLayout(theme_box)
        theme_row1 = QHBoxLayout()
        theme_row2 = QHBoxLayout()
        for idx, (name, values) in enumerate(THEME_PRESETS.items()):
            b = QPushButton(name)
            b.clicked.connect(lambda _, v=values: self._apply_theme_preset(v))
            (theme_row1 if idx < 5 else theme_row2).addWidget(b)
        theme_wrap.addLayout(theme_row1)
        theme_wrap.addLayout(theme_row2)
        layout.addWidget(theme_box)

        # Colors
        color_box = QGroupBox("Colors")
        color_form = QFormLayout(color_box)
        color_fields = [
            ("bg_color", "Pill Background"),
            ("border_color", "Border Color"),
            ("text_color", "Primary Text"),
            ("accent_color", "Accent Color"),
            ("tile_bg_color", "Tab Card Fill"),
            ("tile_hover_color", "Tab Hover Fill"),
        ]
        for key, label in color_fields:
            btn = QPushButton()
            self._color_buttons[key] = btn
            self._update_color_btn(key)
            btn.clicked.connect(lambda _, k=key: self._pick_appearance_color(k))
            color_form.addRow(label + ":", btn)
        layout.addWidget(color_box)

        # Dimensions & Opacity
        dim_box = QGroupBox("Dimensions, Position & Opacity")
        dim_form = QFormLayout(dim_box)
        sliders = [
            ("bg_opacity", "Opacity", 15, 255),
            ("collapsed_width", "Collapsed Width (px)", 60, 320),
            ("collapsed_height", "Collapsed Height (px)", 4, 56),
            ("expanded_width", "Expanded Width (px)", 320, 760),
            ("expanded_height", "Expanded Height (px)", 110, 240),
            ("corner_radius_collapsed", "Collapsed Corner Radius", 2, 28),
            ("corner_radius_expanded", "Expanded Corner Radius", 12, 40),
            ("top_margin", "Top Screen Margin (px)", 0, 40),
            ("horizontal_offset", "Horizontal Offset (px)", -400, 400),
            ("collapsed_font_size", "Collapsed Clock Size", 8, 16),
        ]
        for key, label, lo, hi in sliders:
            self._add_slider_row(dim_form, "appearance", key, label, lo, hi)

        self.prism_chk = QCheckBox("Enable Prism Glass crystal facets & edge dispersion")
        self.prism_chk.setChecked(bool(self.config["appearance"].get("prism_glass", True)))
        self.prism_chk.toggled.connect(
            lambda v: self._set_cfg("appearance", "prism_glass", v)
        )
        dim_form.addRow(self.prism_chk)

        self.liquid_chk = QCheckBox("Enable iOS Liquid Glass specular highlights & refraction")
        self.liquid_chk.setChecked(bool(self.config["appearance"].get("liquid_glass", True)))
        self.liquid_chk.toggled.connect(
            lambda v: self._set_cfg("appearance", "liquid_glass", v)
        )
        dim_form.addRow(self.liquid_chk)

        self.frosted_chk = QCheckBox("Enable Frosted Glass backdrop blur")
        self.frosted_chk.setChecked(bool(self.config["appearance"].get("frosted_glass", True)))
        self.frosted_chk.toggled.connect(
            lambda v: self._set_cfg("appearance", "frosted_glass", v)
        )
        dim_form.addRow(self.frosted_chk)

        self.mini_dots_chk = QCheckBox("Show mini tab indicator dots when collapsed")
        self.mini_dots_chk.setChecked(bool(self.config["appearance"].get("show_mini_dots_collapsed", True)))
        self.mini_dots_chk.toggled.connect(
            lambda v: self._set_cfg("appearance", "show_mini_dots_collapsed", v)
        )
        dim_form.addRow(self.mini_dots_chk)

        self.brightness_chk = QCheckBox("Show Solar Brightness bar in expanded header")
        self.brightness_chk.setChecked(bool(self.config["appearance"].get("show_brightness", True)))
        self.brightness_chk.toggled.connect(
            lambda v: self._set_cfg("appearance", "show_brightness", v)
        )
        dim_form.addRow(self.brightness_chk)

        self.volume_chk = QCheckBox("Enable System Volume toggle on control capsule")
        self.volume_chk.setChecked(bool(self.config["appearance"].get("show_volume", True)))
        self.volume_chk.toggled.connect(
            lambda v: self._set_cfg("appearance", "show_volume", v)
        )
        dim_form.addRow(self.volume_chk)

        self.media_chk = QCheckBox("Show Live Media / Now Playing pill & visualizer")
        self.media_chk.setChecked(bool(self.config["appearance"].get("show_media", True)))
        self.media_chk.toggled.connect(
            lambda v: self._set_cfg("appearance", "show_media", v)
        )
        dim_form.addRow(self.media_chk)
        layout.addWidget(dim_box)
        layout.addStretch()

        scroll.setWidget(inner)
        return scroll

    def _update_color_btn(self, key: str) -> None:
        val = self.config["appearance"].get(key, "#0B0B10")
        btn = self._color_buttons[key]
        btn.setText(val)
        lum = QColor(val).lightness()
        fg = "#111111" if lum > 150 else "#FFFFFF"
        btn.setStyleSheet(f"background-color: {val}; color: {fg}; font-weight: 600;")

    def _pick_appearance_color(self, key: str) -> None:
        cur = self.config["appearance"].get(key, "#0B0B10")
        c = QColorDialog.getColor(QColor(cur), self, f"Select {key}")
        if c.isValid():
            self.config["appearance"][key] = c.name()
            self._update_color_btn(key)
            self._emit_apply()

    def _apply_theme_preset(self, values: dict[str, Any]) -> None:
        self.config["appearance"].update(values)
        for key in self._color_buttons:
            self._update_color_btn(key)

        for (section, key), (slider, val_lbl) in self._sliders.items():
            if section == "appearance" and key in self.config["appearance"]:
                val = int(self.config["appearance"][key])
                slider.blockSignals(True)
                slider.setValue(val)
                slider.blockSignals(False)
                val_lbl.setText(str(val))

        for chk, key in (
            (self.prism_chk, "prism_glass"),
            (self.liquid_chk, "liquid_glass"),
            (self.frosted_chk, "frosted_glass"),
        ):
            chk.blockSignals(True)
            chk.setChecked(bool(self.config["appearance"].get(key, False)))
            chk.blockSignals(False)

        self._emit_apply()

    # ── Page 3: Clock, Motion & Power ──────────────────────────────────────

    def _build_behavior_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        layout = QVBoxLayout(inner)

        # Animation & Interaction
        anim_box = QGroupBox("Animation & Interaction")
        anim_form = QFormLayout(anim_box)

        style_combo = QComboBox()
        style_combo.addItem("Apple Spring (Subtle Bounce)", "spring")
        style_combo.addItem("Smooth Ease", "smooth")
        style_combo.addItem("Snappy Expo", "snappy")
        cur_style = self.config["behavior"].get("animation_style", "spring")
        idx = style_combo.findData(cur_style)
        if idx >= 0:
            style_combo.setCurrentIndex(idx)
        style_combo.currentIndexChanged.connect(
            lambda: self._set_cfg("behavior", "animation_style", style_combo.currentData())
        )
        anim_form.addRow("Animation Style:", style_combo)

        self._add_slider_row(anim_form, "behavior", "animation_duration_ms", "Animation Duration (ms)", 140, 600)
        self._add_slider_row(anim_form, "behavior", "hover_delay_ms", "Hover Expand Delay (ms)", 0, 500)
        self._add_slider_row(anim_form, "behavior", "collapse_delay_ms", "Auto-Collapse Delay (ms)", 100, 1200)

        hover_chk = QCheckBox("Expand automatically on mouse hover (otherwise click to expand)")
        hover_chk.setChecked(bool(self.config["behavior"].get("expand_on_hover", True)))
        hover_chk.toggled.connect(lambda v: self._set_cfg("behavior", "expand_on_hover", v))
        anim_form.addRow(hover_chk)

        hotkey_combo = QComboBox()
        for hk in ("Ctrl+Space", "Alt+Shift+Space", "Ctrl+Shift+Space", "Ctrl+Alt+Space", "Alt+Space", "Disabled"):
            hotkey_combo.addItem(hk, hk)
        cur_hk = self.config["behavior"].get("hotkey", "Ctrl+Space")
        hk_idx = hotkey_combo.findData(cur_hk)
        if hk_idx >= 0:
            hotkey_combo.setCurrentIndex(hk_idx)
        hotkey_combo.currentIndexChanged.connect(
            lambda: self._set_cfg("behavior", "hotkey", hotkey_combo.currentData())
        )
        anim_form.addRow("Global Hotkey (1-9 launch):", hotkey_combo)

        self._hotkey_status_lbl = QLabel()
        self._hotkey_status_lbl.setWordWrap(True)
        self.update_hotkey_status(cur_hk, self._active_hotkey)
        anim_form.addRow("", self._hotkey_status_lbl)
        layout.addWidget(anim_box)

        # Clock & Battery Saving
        clock_box = QGroupBox("Clock & Low-Power Options")
        clock_form = QFormLayout(clock_box)

        chk_24h = QCheckBox("Use 24-hour clock format")
        chk_24h.setChecked(bool(self.config["clock"].get("use_24h", False)))
        chk_24h.toggled.connect(lambda v: self._set_cfg("clock", "use_24h", v))

        chk_sec = QCheckBox("Show seconds (wakes CPU every 1s; off = 1 wakeup/min for max battery)")
        chk_sec.setChecked(bool(self.config["clock"].get("show_seconds", False)))
        chk_sec.toggled.connect(lambda v: self._set_cfg("clock", "show_seconds", v))

        chk_date = QCheckBox("Show date when expanded")
        chk_date.setChecked(bool(self.config["clock"].get("show_date_on_expand", True)))
        chk_date.toggled.connect(lambda v: self._set_cfg("clock", "show_date_on_expand", v))

        chk_bat = QCheckBox("Show battery indicator")
        chk_bat.setChecked(bool(self.config["clock"].get("show_battery", True)))
        chk_bat.toggled.connect(lambda v: self._set_cfg("clock", "show_battery", v))

        for w in (chk_24h, chk_sec, chk_date, chk_bat):
            clock_form.addRow(w)
        layout.addWidget(clock_box)

        # System & Display
        sys_box = QGroupBox("Display & Windows Integration")
        sys_form = QFormLayout(sys_box)

        screen_combo = QComboBox()
        for i, scr in enumerate(QApplication.screens()):
            geo = scr.geometry()
            screen_combo.addItem(f"Display {i + 1} ({geo.width()}x{geo.height()})", i)
        scr_idx = int(self.config["behavior"].get("screen_index", 0))
        if 0 <= scr_idx < screen_combo.count():
            screen_combo.setCurrentIndex(scr_idx)
        screen_combo.currentIndexChanged.connect(
            lambda: self._set_cfg("behavior", "screen_index", screen_combo.currentData())
        )
        sys_form.addRow("Monitor:", screen_combo)

        chk_top = QCheckBox("Keep Dynamic Island always on top")
        chk_top.setChecked(bool(self.config["behavior"].get("always_on_top", True)))
        chk_top.toggled.connect(lambda v: self._set_cfg("behavior", "always_on_top", v))

        chk_fs = QCheckBox("Auto-hide during fullscreen videos & games")
        chk_fs.setChecked(bool(self.config["behavior"].get("hide_in_fullscreen", True)))
        chk_fs.toggled.connect(lambda v: self._set_cfg("behavior", "hide_in_fullscreen", v))

        chk_startup = QCheckBox("Launch automatically when Windows starts")
        chk_startup.setChecked(is_startup_enabled())
        chk_startup.toggled.connect(self._toggle_startup)

        for w in (chk_top, chk_fs, chk_startup):
            sys_form.addRow(w)
        layout.addWidget(sys_box)
        layout.addStretch()

        scroll.setWidget(inner)
        return scroll

    def _add_slider_row(
        self, form: QFormLayout, section: str, key: str, label: str, lo: int, hi: int
    ) -> None:
        row = QHBoxLayout()
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(lo, hi)
        val = int(self.config[section].get(key, lo))
        slider.setValue(val)
        val_lbl = QLabel(str(val))
        val_lbl.setFixedWidth(38)
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def on_change(v: int) -> None:
            val_lbl.setText(str(v))
            self._set_cfg(section, key, v)

        slider.valueChanged.connect(on_change)
        self._sliders[(section, key)] = (slider, val_lbl)
        row.addWidget(slider)
        row.addWidget(val_lbl)
        form.addRow(label + ":", row)

    def update_hotkey_status(self, preferred: str, active: str | None) -> None:
        self._active_hotkey = active
        if self._hotkey_status_lbl is None:
            return
        if preferred == "Disabled":
            self._hotkey_status_lbl.setText("Global hotkey is disabled.")
            self._hotkey_status_lbl.setStyleSheet("color: #9A9AA6; font-size: 11px;")
        elif active == preferred:
            self._hotkey_status_lbl.setText(f"Active: {active}")
            self._hotkey_status_lbl.setStyleSheet("color: #30D158; font-size: 11px;")
        elif active:
            self._hotkey_status_lbl.setText(
                f"Conflict: {preferred} is in use — fell back to {active}."
            )
            self._hotkey_status_lbl.setStyleSheet("color: #FFD60A; font-size: 11px;")
        else:
            self._hotkey_status_lbl.setText(
                f"Unavailable: {preferred} and fallback hotkeys are in use."
            )
            self._hotkey_status_lbl.setStyleSheet("color: #FF453A; font-size: 11px;")

    def _set_cfg(self, section: str, key: str, value: Any) -> None:
        self.config[section][key] = value
        self._emit_apply()

    def _toggle_startup(self, enabled: bool) -> None:
        applied = set_startup_enabled(enabled, self._script_path)
        actual = is_startup_enabled()
        self.config["behavior"]["launch_at_startup"] = actual if applied else is_startup_enabled()
        for checkbox in self.findChildren(QCheckBox):
            if checkbox.text() == "Launch automatically when Windows starts":
                checkbox.blockSignals(True)
                checkbox.setChecked(actual)
                checkbox.blockSignals(False)
                break
        if not applied:
            QMessageBox.warning(
                self,
                "Startup Setting",
                "Windows rejected the startup registry change. The setting was not applied.",
            )
        self._emit_apply()

    def _reset_defaults(self) -> None:
        ans = QMessageBox.question(
            self,
            "Reset Configuration",
            "Reset all tabs, colors, and sizes back to factory defaults?",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.config = reset_config()
            set_startup_enabled(
                bool(self.config["behavior"].get("launch_at_startup", True)),
                self._script_path,
            )
            self._emit_apply()
            self.close()
