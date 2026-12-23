"""Standalone DSP Client Controller for RZROPENAUD-IO.

Provides a clean, zero-third-party-app interface to the built-in `rzropenaud-dsp`
PipeWire + GStreamer background engine. Completely removes any dependency on
EasyEffects.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from rzropenaud_io.config import (
    get_bass_boost,
    get_dsp_bypass,
    get_eq_bands,
    get_voice_clarity,
    get_voice_fx_enabled,
    get_voice_monitor_enabled,
    get_voice_preset,
    set_bass_boost,
    set_dsp_bypass,
    set_eq_bands,
    set_voice_clarity,
    set_voice_fx_enabled,
    set_voice_monitor_enabled,
    set_voice_preset,
)
from rzropenaud_io.dsp_daemon import (
    EQ_FREQUENCIES,
    VOICE_FX_DSP_PROFILES,
    get_ipc_socket_path,
)

logger = logging.getLogger("rzropenaud_io.dsp_engine")

SYSTEMD_SERVICE_NAME = "rzropenaud-dsp.service"

VOICE_PRESETS: Dict[str, Dict[str, Any]] = {
    "off": {
        "title": "Normal",
        "subtitle": "Natural microphone passthrough",
        "icon": "voice_normal.svg",
        "symbolic": "audio-input-microphone-symbolic",
        "preset_name": "Voice-Off",
        "default_pitch": 0.0,
        "default_tempo": 0.0,
        "supports_tuning": False,
    },
    "deep": {
        "title": "Deep Voice",
        "subtitle": "Deep announcer tone & resonance",
        "icon": "voice_deep.svg",
        "symbolic": "avatar-default-symbolic",
        "preset_name": "Voice-Deep",
        "default_pitch": -3.8,
        "default_tempo": 0.0,
        "supports_tuning": True,
    },
    "female": {
        "title": "Female Voice",
        "subtitle": "Higher pitch & bright formants",
        "icon": "voice_female.svg",
        "symbolic": "face-smile-symbolic",
        "preset_name": "Voice-Female",
        "default_pitch": 3.8,
        "default_tempo": 0.0,
        "supports_tuning": True,
    },
    "child": {
        "title": "Child Voice",
        "subtitle": "Natural young child pitch & timbre",
        "icon": "voice_child.svg",
        "symbolic": "face-cool-symbolic",
        "preset_name": "Voice-Child",
        "default_pitch": 6.8,
        "default_tempo": 0.0,
        "supports_tuning": True,
    },
    "robotic": {
        "title": "Robotic",
        "subtitle": "8-bit digital aliasing & resonance",
        "icon": "voice_robot.svg",
        "symbolic": "computer-symbolic",
        "preset_name": "Voice-Robotic",
        "default_pitch": -1.5,
        "default_tempo": 0.0,
        "supports_tuning": True,
    },
    "monster": {
        "title": "Monster",
        "subtitle": "Sub-bass downward pitch & reverb",
        "icon": "voice_monster.svg",
        "symbolic": "dialog-warning-symbolic",
        "preset_name": "Voice-Monster",
        "default_pitch": -7.5,
        "default_tempo": 0.0,
        "supports_tuning": True,
    },
    "radio": {
        "title": "Walkie-Talkie",
        "subtitle": "Bandpass filtered radio comms",
        "icon": "voice_radio.svg",
        "symbolic": "radio-symbolic",
        "preset_name": "Voice-Radio",
        "default_pitch": 0.0,
        "default_tempo": 0.0,
        "supports_tuning": True,
    },
}


def get_systemd_user_service_path() -> Path:
    """Return `~/.config/systemd/user/rzropenaud-dsp.service`."""
    return Path.home() / ".config" / "systemd" / "user" / SYSTEMD_SERVICE_NAME


def build_systemd_service_unit(python_executable: Optional[str] = None) -> str:
    """Generate the headless systemd user unit file for `rzropenaud-dsp`."""
    exe = shutil.which("rzropenaud-dsp")
    if exe:
        exec_start = exe
    else:
        py = python_executable or sys.executable or "/usr/bin/python3"
        exec_start = f"{py} -m rzropenaud_io.dsp_daemon"

    return f"""[Unit]
Description=RZROPENAUD-IO Standalone PipeWire DSP Engine
PartOf=pipewire.service
Wants=pipewire.service wireplumber.service
After=pipewire.service wireplumber.service

[Service]
Type=simple
ExecStart={exec_start}
Restart=on-failure
RestartSec=2

[Install]
WantedBy=pipewire.service default.target
"""


def install_systemd_service(enable: bool = False) -> Path:
    """Write the systemd user service file and optionally enable/start it."""
    service_path = get_systemd_user_service_path()
    service_path.parent.mkdir(parents=True, exist_ok=True)
    service_path.write_text(build_systemd_service_unit(), encoding="utf-8")

    if enable and shutil.which("systemctl"):
        subprocess.run(
            ["systemctl", "--user", "daemon-reload"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            ["systemctl", "--user", "enable", "--now", SYSTEMD_SERVICE_NAME],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return service_path


class StandaloneDspEngine:
    """Client controller communicating with the built-in `rzropenaud-dsp` engine."""

    def __init__(self, socket_path: Optional[Path] = None, auto_start: bool = True) -> None:
        self.socket_path: Path = socket_path or get_ipc_socket_path()
        self.auto_start: bool = auto_start
        self.current_bands: List[int] = get_eq_bands()
        self.current_bass_boost: int = get_bass_boost()
        self.current_voice_clarity: int = get_voice_clarity()
        self.bypass_enabled: bool = get_dsp_bypass()
        self.current_voice_preset: str = get_voice_preset()
        self.voice_enabled: bool = get_voice_fx_enabled()
        self.voice_monitor_enabled: bool = get_voice_monitor_enabled()
        self._lock = threading.Lock()

        if self.auto_start and self.is_available():
            self.ensure_running()

    @staticmethod
    def is_available() -> bool:
        """Check whether PipeWire is available on this system."""
        return shutil.which("pipewire") is not None

    # Keep alias for seamless drop-in compatibility
    is_installed = is_available

    def _send_ipc(self, payload: Dict[str, Any], timeout: float = 2.0) -> Optional[Dict[str, Any]]:
        """Send a JSON RPC command over the local UNIX domain socket."""
        if not self.socket_path.exists():
            return None
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                sock.connect(str(self.socket_path))
                sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
                chunks: List[bytes] = []
                while True:
                    data = sock.recv(4096)
                    if not data:
                        break
                    chunks.append(data)
                    if b"\n" in data:
                        break
                raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
                if raw:
                    return json.loads(raw)
        except Exception as e:
            logger.debug("DSP IPC error (%s): %s", payload.get("cmd"), e)
        return None

    def is_running(self) -> bool:
        """Check if `rzropenaud-dsp` daemon is responsive."""
        resp = self._send_ipc({"cmd": "ping"}, timeout=0.4)
        return bool(resp and resp.get("ok"))

    def ensure_running(self) -> bool:
        """Ensure the standalone `rzropenaud-dsp` engine is running."""
        if self.is_running():
            return True
        if not self.is_available():
            return False

        # Prefer systemd user service if installed
        service_path = get_systemd_user_service_path()
        started = False
        if service_path.exists() and shutil.which("systemctl"):
            res = subprocess.run(
                ["systemctl", "--user", "start", SYSTEMD_SERVICE_NAME],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
            )
            started = res.returncode == 0

        if not started:
            exe = shutil.which("rzropenaud-dsp")
            cmd = [exe] if exe else [sys.executable, "-m", "rzropenaud_io.dsp_daemon"]
            try:
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except Exception as e:
                logger.debug("Could not spawn rzropenaud-dsp: %s", e)
                return False

        # Wait briefly for socket readiness
        for _ in range(25):
            if self.is_running():
                return True
            time.sleep(0.08)
        return False

    def get_status(self) -> Dict[str, Any]:
        """Query live status from `rzropenaud-dsp`."""
        resp = self._send_ipc({"cmd": "status"}, timeout=1.0)
        if resp and resp.get("ok"):
            return resp
        return {
            "ok": False,
            "engine": "rzropenaud-dsp",
            "output_running": False,
            "bands": list(self.current_bands),
            "bass_boost": self.current_bass_boost,
            "voice_clarity": self.current_voice_clarity,
            "bypass": self.bypass_enabled,
            "voice_enabled": self.voice_enabled,
            "voice_preset": self.current_voice_preset,
            "voice_monitor": self.voice_monitor_enabled,
            "voice_active": False,
        }

    def apply_state(
        self,
        bands: Optional[List[int]] = None,
        bass_boost: Optional[int] = None,
        voice_clarity: Optional[int] = None,
        bypass: Optional[bool] = None,
        delay_seconds: float = 0.0,
    ) -> bool:
        """Update playback DSP parameters live in the standalone PipeWire filter-chain."""
        with self._lock:
            if bands is not None:
                self.current_bands = [max(-12, min(12, int(b))) for b in bands[:10]]
                while len(self.current_bands) < 10:
                    self.current_bands.append(0)
                set_eq_bands(self.current_bands)
            if bass_boost is not None:
                self.current_bass_boost = max(0, min(100, int(bass_boost)))
                set_bass_boost(self.current_bass_boost)
            if voice_clarity is not None:
                self.current_voice_clarity = max(0, min(100, int(voice_clarity)))
                set_voice_clarity(self.current_voice_clarity)
            if bypass is not None:
                self.bypass_enabled = bool(bypass)
                set_dsp_bypass(self.bypass_enabled)

            req = {
                "cmd": "apply_output",
                "bands": list(self.current_bands),
                "bass_boost": self.current_bass_boost,
                "voice_clarity": self.current_voice_clarity,
                "bypass": self.bypass_enabled,
            }

        if not self.ensure_running():
            return False

        resp = self._send_ipc(req, timeout=2.0)
        return bool(resp and resp.get("ok"))

    def set_bypass(self, bypass: bool) -> bool:
        """Toggle 24-Bit Stereo DAC Direct Bypass without losing saved EQ/Bass settings."""
        return self.apply_state(bypass=bypass)

    def apply_voice_preset(
        self,
        preset_key: str,
        enabled: bool = True,
        sync: bool = False,
    ) -> bool:
        """Apply a microphone voice changer preset via the standalone GStreamer Voice FX engine."""
        key = preset_key.lower().strip()
        if key not in VOICE_PRESETS:
            key = "off"

        self.current_voice_preset = key
        self.voice_enabled = bool(enabled) and (key != "off")
        set_voice_preset(self.current_voice_preset)
        set_voice_fx_enabled(self.voice_enabled)

        req = {
            "cmd": "apply_voice",
            "preset": self.current_voice_preset,
            "enabled": self.voice_enabled,
        }

        def _worker() -> bool:
            if not self.ensure_running():
                return False
            resp = self._send_ipc(req, timeout=5.0)
            return bool(resp and resp.get("ok"))

        if sync:
            return _worker()

        threading.Thread(target=_worker, daemon=True).start()
        return True

    def get_active_voice_preset(self) -> str:
        """Return the active voice preset key, or 'off' if disabled."""
        if not self.voice_enabled:
            return "off"
        return self.current_voice_preset

    def set_microphone_monitoring(self, enabled: bool) -> bool:
        """Enable or disable live Voice FX Sidetone monitoring in headset."""
        self.voice_monitor_enabled = bool(enabled)
        set_voice_monitor_enabled(self.voice_monitor_enabled)

        if not self.is_running():
            return True

        resp = self._send_ipc(
            {"cmd": "set_voice_monitor", "enabled": self.voice_monitor_enabled},
            timeout=2.0,
        )
        return bool(resp and resp.get("ok"))

    def get_microphone_monitoring(self) -> bool:
        """Return whether Voice FX Sidetone monitoring is currently active."""
        status = self.get_status()
        if status.get("ok"):
            return bool(status.get("voice_monitor", False)) and bool(status.get("voice_active", False))
        return bool(self.voice_monitor_enabled and self.voice_enabled)


__all__ = [
    "EQ_FREQUENCIES",
    "SYSTEMD_SERVICE_NAME",
    "VOICE_FX_DSP_PROFILES",
    "VOICE_PRESETS",
    "StandaloneDspEngine",
    "build_systemd_service_unit",
    "get_systemd_user_service_path",
    "install_systemd_service",
]
