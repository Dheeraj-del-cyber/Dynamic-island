"""Configuration management and theme defaults for Dynamic Island."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "appearance": {
        "frosted_glass": False,
        "liquid_glass": True,
        "prism_glass": False,
        "bg_color": "#050508",
        "bg_opacity": 242,
        "border_color": "#D4D8E2",
        "border_opacity": 145,
        "border_width": 1.25,
        "text_color": "#FFFFFF",
        "muted_text_color": "#A1A6B3",
        "accent_color": "#0A84FF",
        "tile_bg_color": "#FFFFFF",
        "tile_bg_opacity": 20,
        "tile_hover_color": "#FFFFFF",
        "tile_hover_opacity": 46,
        "font_family": "Segoe UI",
        "collapsed_width": 130,
        "collapsed_height": 6,
        "expanded_width": 512,
        "expanded_height": 146,
        "corner_radius_collapsed": 3,
        "corner_radius_expanded": 34,
        "top_margin": 2,
        "horizontal_offset": 0,
        "show_mini_dots_collapsed": True,
        "collapsed_font_size": 11,
        "show_brightness": True,
        "show_volume": True,
        "show_media": True,
    },
    "clock": {
        "use_24h": False,
        "show_seconds": False,
        "show_date_on_expand": True,
        "date_format": "%a, %b %d",
        "show_battery": True,
    },
    "behavior": {
        "expand_on_hover": True,
        "hover_delay_ms": 0,
        "collapse_delay_ms": 160,
        "animation_duration_ms": 280,
        "animation_style": "spring",
        "always_on_top": True,
        "hide_in_fullscreen": True,
        "launch_at_startup": True,
        "hotkey": "Ctrl+Space",
        "screen_index": 0,
    },
    "tabs": [
        {
            "id": "chrome",
            "label": "Chrome",
            "icon": "🌐",
            "color": "#4285F4",
            "action_type": "app",
            "target": "chrome",
        },
        {
            "id": "chatgpt",
            "label": "ChatGPT",
            "icon": "✨",
            "color": "#10A37F",
            "action_type": "chrome_url",
            "target": "https://chatgpt.com",
        },
        {
            "id": "antigravity",
            "label": "Antigravity",
            "icon": "◈",
            "color": "#4F8EF7",
            "action_type": "app",
            "target": r"%LOCALAPPDATA%\Programs\Antigravity IDE\Antigravity IDE.exe",
        },
        {
            "id": "google",
            "label": "Google",
            "icon": "G",
            "color": "#4285F4",
            "action_type": "chrome_url",
            "target": "https://www.google.com",
        },
        {
            "id": "github",
            "label": "GitHub",
            "icon": "⌥",
            "color": "#A2845E",
            "action_type": "chrome_url",
            "target": "https://github.com",
        },
        {
            "id": "terminal",
            "label": "Terminal",
            "icon": ">_",
            "color": "#34C759",
            "action_type": "app",
            "target": "wt",
        },
    ],
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override onto base defaults without mutating base."""
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    """Load config from disk, filling in any missing keys from DEFAULT_CONFIG."""
    if not path.exists():
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        save_config(cfg, path)
        return cfg

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return copy.deepcopy(DEFAULT_CONFIG)
        return _deep_merge(DEFAULT_CONFIG, raw)
    except (OSError, json.JSONDecodeError):
        return copy.deepcopy(DEFAULT_CONFIG)


def save_config(config: dict[str, Any], path: Path = CONFIG_PATH) -> bool:
    """Persist config dictionary cleanly to JSON."""
    try:
        path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
        return True
    except OSError:
        return False


def reset_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    """Restore factory default configuration and save to disk."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    save_config(cfg, path)
    return cfg
