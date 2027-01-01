"""Windows Global System Media Transport Controls (SMTC) listener."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import threading
import time
from typing import Any

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPixmap

from win_utils import CREATE_NO_WINDOW, send_media_key

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3

_PS_WINRT_PRELUDE = r"""
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$session = $mgr.GetCurrentSession()
"""

_PS_SMTC_SCRIPT = _PS_WINRT_PRELUDE + r"""
if (-not $session) { Write-Output '{}'; exit 0 }
$pb = $session.GetPlaybackInfo()
$status = if ($pb) { $pb.PlaybackStatus.ToString() } else { '' }
$tl = $session.GetTimelineProperties()
$posSec = if ($tl) { [math]::Max(0.0, ($tl.Position - $tl.StartTime).TotalSeconds) } else { 0.0 }
$durSec = if ($tl) { [math]::Max(0.0, ($tl.EndTime - $tl.StartTime).TotalSeconds) } else { 0.0 }
$props = Await ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
$title = if ($props) { $props.Title } else { '' }
$artist = if ($props) { $props.Artist } else { '' }
$thumbB64 = ''
if ($props -and $props.Thumbnail) {
    try {
        $stream = Await ($props.Thumbnail.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
        $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
        $bytes = New-Object byte[] $stream.Size
        Await ($reader.LoadAsync([uint32]$stream.Size)) ([uint32]) | Out-Null
        $reader.ReadBytes($bytes)
        $thumbB64 = [Convert]::ToBase64String($bytes)
    } catch {}
}
@{ title = [string]$title; artist = [string]$artist; status = [string]$status; playing = ($status -eq 'Playing'); pos = [math]::Round($posSec, 2); dur = [math]::Round($durSec, 2); thumb = $thumbB64 } | ConvertTo-Json -Compress
"""

_PS_SMTC_B64 = base64.b64encode(_PS_SMTC_SCRIPT.encode("utf-16-le")).decode("ascii")

_PS_SEEK_TEMPLATE = _PS_WINRT_PRELUDE + r"""
if ($session) {
    $tl = $session.GetTimelineProperties()
    $startTicks = if ($tl) { $tl.StartTime.Ticks } else { 0 }
    $targetTicks = [int64]($startTicks + __TICKS__)
    Await ($session.TryChangePlaybackPositionAsync($targetTicks)) ([bool]) | Out-Null
}
"""


def _extract_accent_color(img: QImage) -> QColor:
    """Sample a vibrant accent color from album artwork for iOS Dynamic Island glow/waveform."""
    small = img.scaled(12, 12, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
    best = QColor("#0A84FF")
    best_score = -1.0
    for y in range(small.height()):
        for x in range(small.width()):
            c = small.pixelColor(x, y)
            if c.alpha() < 120:
                continue
            h, s, v, _ = c.getHsvF()
            if h < 0.0 or s < 0.12 or v < 0.18:
                continue
            score = s * 1.4 + v * 0.4
            if score > best_score:
                best_score = score
                best = QColor.fromHsvF(h, max(0.45, min(0.95, s)), max(0.68, v))
    return best


class MediaController(QObject):
    """Non-blocking Windows SMTC media session poller & transport controller."""

    media_updated = pyqtSignal()
    artwork_ready = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self.title: str = ""
        self.artist: str = ""
        self.is_playing: bool = False
        self.has_session: bool = False
        self.artwork: QPixmap | None = None
        self.accent_color: QColor = QColor("#FA2D48")
        self.position_sec: float = 0.0
        self.duration_sec: float = 0.0
        self._pos_synced_at: float = time.monotonic()
        self._last_thumb_sig: str = ""
        self._enabled: bool = True
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.artwork_ready.connect(self._apply_thumbnail)

    def start(self) -> None:
        if sys.platform != "win32" or (self._thread and self._thread.is_alive()):
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        if enabled:
            self.start()
            self._wake_event.set()

    def refresh_now(self) -> None:
        self._wake_event.set()

    def play_pause(self) -> None:
        send_media_key(VK_MEDIA_PLAY_PAUSE)
        with self._lock:
            if self.has_session:
                self.position_sec = self.current_position_sec()
                self._pos_synced_at = time.monotonic()
                self.is_playing = not self.is_playing
        self.media_updated.emit()
        threading.Timer(0.35, self.refresh_now).start()

    def current_position_sec(self) -> float:
        with self._lock:
            pos = self.position_sec
            dur = self.duration_sec
            playing = self.is_playing
            synced_at = self._pos_synced_at
        if playing:
            pos += max(0.0, time.monotonic() - synced_at)
        if dur > 0.0:
            return max(0.0, min(dur, pos))
        return max(0.0, pos)

    def seek(self, position_seconds: float) -> None:
        with self._lock:
            dur = self.duration_sec
            clamped = max(0.0, min(dur if dur > 0 else position_seconds, float(position_seconds)))
            self.position_sec = clamped
            self._pos_synced_at = time.monotonic()
        self.media_updated.emit()
        ticks = int(clamped * 10_000_000)

        def _do_seek() -> None:
            try:
                script = _PS_SEEK_TEMPLATE.replace("__TICKS__", str(ticks))
                encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", encoded],
                    capture_output=True,
                    timeout=4,
                    creationflags=CREATE_NO_WINDOW,
                )
            except Exception:
                pass
            self.refresh_now()

        threading.Thread(target=_do_seek, daemon=True).start()

    def _apply_thumbnail(self, thumb_b64: str) -> None:
        """Decode artwork on Qt's main thread to avoid cross-thread QPixmap access."""
        new_pm: QPixmap | None = None
        new_accent = QColor("#FA2D48")
        if thumb_b64:
            try:
                img = QImage()
                if img.loadFromData(base64.b64decode(thumb_b64)):
                    new_accent = _extract_accent_color(img)
                    new_pm = QPixmap.fromImage(img).scaled(
                        96,
                        96,
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
            except Exception:
                new_pm = None
                new_accent = QColor("#FA2D48")
        with self._lock:
            self.artwork = new_pm
            self.accent_color = new_accent
        self.media_updated.emit()

    def next_track(self) -> None:
        send_media_key(VK_MEDIA_NEXT_TRACK)
        threading.Timer(0.45, self.refresh_now).start()

    def prev_track(self) -> None:
        send_media_key(VK_MEDIA_PREV_TRACK)
        threading.Timer(0.45, self.refresh_now).start()

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._enabled:
                self._query_smtc()
            self._wake_event.wait(timeout=3.0)
            self._wake_event.clear()

    def _query_smtc(self) -> None:
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", _PS_SMTC_B64],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=CREATE_NO_WINDOW,
            )
            raw = (proc.stdout or "").strip()
            data: dict[str, Any] = json.loads(raw) if raw.startswith("{") else {}
        except Exception:
            return

        title = str(data.get("title") or "").strip()
        artist = str(data.get("artist") or "").strip()
        status = str(data.get("status") or "").strip()
        playing = bool(data.get("playing", False))
        try:
            pos_sec = float(data.get("pos") or 0.0)
        except (TypeError, ValueError):
            pos_sec = 0.0
        try:
            dur_sec = float(data.get("dur") or 0.0)
        except (TypeError, ValueError):
            dur_sec = 0.0
        thumb_b64 = str(data.get("thumb") or "")
        has_sess = bool(title or artist) and status not in {"Stopped", "Closed"}
        thumb_sig = f"{len(thumb_b64)}:{thumb_b64[:24]}" if thumb_b64 else ""

        changed = False
        artwork_changed = thumb_sig != self._last_thumb_sig

        now_ts = time.monotonic()
        with self._lock:
            pos_drifted = abs(pos_sec - self.position_sec) >= 0.8 or abs(dur_sec - self.duration_sec) >= 0.5
            if (
                title != self.title
                or artist != self.artist
                or playing != self.is_playing
                or has_sess != self.has_session
                or artwork_changed
                or pos_drifted
            ):
                self.title = title
                self.artist = artist
                self.is_playing = playing
                self.has_session = has_sess
                self.position_sec = pos_sec
                self.duration_sec = dur_sec
                self._pos_synced_at = now_ts
                if artwork_changed:
                    self._last_thumb_sig = thumb_sig
                changed = True

        if artwork_changed:
            self.artwork_ready.emit(thumb_b64)
        if changed:
            self.media_updated.emit()
