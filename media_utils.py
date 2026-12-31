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
from PyQt6.QtGui import QImage, QPixmap

from win_utils import CREATE_NO_WINDOW, send_media_key

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3

_PS_SMTC_SCRIPT = r"""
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
if (-not $session) { Write-Output '{}'; exit 0 }
$pb = $session.GetPlaybackInfo()
$status = if ($pb) { $pb.PlaybackStatus.ToString() } else { '' }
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
@{
    title = [string]$title
    artist = [string]$artist
    playing = ($status -eq 'Playing')
    thumb = $thumbB64
} | ConvertTo-Json -Compress
"""


class MediaController(QObject):
    """Non-blocking Windows SMTC media session poller & transport controller."""

    media_updated = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.title: str = ""
        self.artist: str = ""
        self.is_playing: bool = False
        self.has_session: bool = False
        self.artwork: QPixmap | None = None
        self._last_thumb_sig: str = ""
        self._enabled: bool = True
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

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
                self.is_playing = not self.is_playing
        self.media_updated.emit()
        threading.Timer(0.35, self.refresh_now).start()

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
            encoded = base64.b64encode(_PS_SMTC_SCRIPT.encode("utf-16-le")).decode("ascii")
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", encoded],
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
        playing = bool(data.get("playing", False))
        thumb_b64 = str(data.get("thumb") or "")
        has_sess = bool(title or artist)
        thumb_sig = f"{len(thumb_b64)}:{thumb_b64[:24]}" if thumb_b64 else ""

        changed = False
        new_pm: QPixmap | None = self.artwork
        if thumb_sig != self._last_thumb_sig:
            if thumb_b64:
                try:
                    img = QImage()
                    if img.loadFromData(base64.b64decode(thumb_b64)):
                        pm = QPixmap.fromImage(img).scaled(
                            48, 48, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
                        )
                        new_pm = pm
                    else:
                        new_pm = None
                except Exception:
                    new_pm = None
            else:
                new_pm = None

        with self._lock:
            if (
                title != self.title
                or artist != self.artist
                or playing != self.is_playing
                or has_sess != self.has_session
                or thumb_sig != self._last_thumb_sig
            ):
                self.title = title
                self.artist = artist
                self.is_playing = playing
                self.has_session = has_sess
                self.artwork = new_pm
                self._last_thumb_sig = thumb_sig
                changed = True

        if changed:
            self.media_updated.emit()
