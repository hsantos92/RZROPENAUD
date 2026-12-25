"""Standalone PipeWire + GStreamer DSP Daemon for RZROPENAUD-IO.

Replaces third-party EasyEffects completely with a lightweight native Linux DSP
background service (rzropenaud-dsp):

1. Playback DSP (10-Band EQ + Bass Boost + Voice Clarity + Direct DAC Bypass):
   Runs a native PipeWire built-in `libpipewire-module-filter-chain` Smart Filter
   targeting ONLY the Razer USB Sound Card (`alsa.card_name = "Razer USB Sound Card"`).
   - Zero fake default sinks in GNOME Sound Settings
   - Built-in speakers and HDMI audio are never affected
   - Live glitch-free parameter updates via `pw-cli set-param`
   - 100% USB hotplug resilient via WirePlumber smart filter matching

2. Microphone Voice FX + Voice FX Sidetone:
   Runs a native GStreamer-on-PipeWire pipeline using core system elements
   (SoundTouch `pitch`, `equalizer-10bands`, `audiodynamic`, `freeverb`,
   `audiocheblimit`, and an in-place NumPy bitcrusher) ONLY while Voice FX is enabled.
   - Zero CPU / zero mic latency when Voice FX is Off
   - Live preset switching without dropping recording apps
   - Automatic routing & instant teardown on disable or USB headset unplug
"""

from __future__ import annotations

import ctypes
import fcntl
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from rzropenaud_io.config import (
    CONFIG_DIR,
    get_bass_boost,
    get_dsp_bypass,
    get_eq_bands,
    get_fallback_audio_devices,
    get_voice_clarity,
    get_voice_fx_enabled,
    get_voice_monitor_enabled,
    get_voice_preset,
    set_fallback_audio_devices,
)
from rzropenaud_io.constants import DEVICE_NAME_SOUND_CARD

logger = logging.getLogger("rzropenaud_io.dsp_daemon")

# 10 standard frequency bands matching Razer BlackShark V2 DSP
EQ_FREQUENCIES: List[float] = [
    31.0,
    63.0,
    125.0,
    250.0,
    500.0,
    1000.0,
    2000.0,
    4000.0,
    8000.0,
    16000.0,
]

OUTPUT_FILTER_NODE_NAME = "rzropenaud_output_dsp.input"
OUTPUT_FILTER_PLAYBACK_NAME = "rzropenaud_output_dsp.output"
OUTPUT_FILTER_SMART_NAME = "rzropenaud.output.dsp"
VOICEFX_SOURCE_NODE_NAME = "rzropenaud_voicefx_mic"
VOICEFX_SOURCE_DESCRIPTION = "RZROPENAUD-IO Voice FX Microphone"


def get_ipc_socket_path() -> Path:
    """Return the UNIX domain socket path for talking to rzropenaud-dsp."""
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir:
        return Path(runtime_dir) / "rzropenaud-dsp.sock"
    return Path("/tmp") / f"rzropenaud-dsp-{os.getuid()}.sock"


def get_lock_path(socket_path: Optional[Path] = None) -> Path:
    """Return the singleton lockfile path corresponding to the IPC socket."""
    sp = socket_path or get_ipc_socket_path()
    return sp.with_suffix(".lock")


def get_output_filter_conf_path() -> Path:
    """Return the path where the PipeWire output filter-chain config is generated."""
    return CONFIG_DIR / "output-dsp.conf"


def db_to_linear(db: float) -> float:
    """Convert decibels to linear amplitude ratio."""
    return float(10.0 ** (db / 20.0))


def semitones_to_pitch_factor(semitones: float) -> float:
    """Convert pitch shift in semitones to GStreamer/SoundTouch pitch ratio."""
    clamped = max(-12.0, min(12.0, float(semitones)))
    return float(2.0 ** (clamped / 12.0))


# DSP parameter profiles for each voice changer preset
# Uses Rubber Band Live Shifter (independent pitch + vocal-tract formant scaling)
# Note: In GStreamer audiodynamic:
#   - mode=expander (noise gate): ratio > 1.0 attenuates quiet signals below threshold
#   - mode=compressor: ratio < 1.0 compresses loud signals above threshold (e.g. 0.45 ~= 2.2:1)
VOICE_FX_DSP_PROFILES: Dict[str, Dict[str, Any]] = {
    "off": {
        "semitones": 0.0,
        "formant_scale": 1.0,
        "tempo": 1.0,
        "gate_db": -60.0,
        "gate_ratio": 1.0,
        "highpass_hz": 20.0,
        "lowpass_hz": 22000.0,
        "crush_bits": 0,
        "crush_downsample": 1,
        "crush_mix": 0.0,
        "eq_bands": [0.0] * 10,
        "reverb_level": 0.0,
        "reverb_room": 0.2,
        "reverb_damp": 0.5,
        "comp_db": -12.0,
        "comp_ratio": 1.0,
        "makeup_db": 0.0,
    },
    "deep": {
        "semitones": -3.6,
        "formant_scale": 0.88,
        "tempo": 1.0,
        "gate_db": -48.0,
        "gate_ratio": 1.8,
        "highpass_hz": 55.0,
        "lowpass_hz": 16000.0,
        "crush_bits": 0,
        "crush_downsample": 1,
        "crush_mix": 0.0,
        "eq_bands": [0.0, 2.0, 3.5, 1.5, -0.5, 0.0, 1.0, 0.5, -1.0, -2.0],
        "reverb_level": 0.0,
        "reverb_room": 0.2,
        "reverb_damp": 0.5,
        "comp_db": -16.0,
        "comp_ratio": 0.42,
        "makeup_db": 2.0,
    },
    "female": {
        "semitones": 3.4,
        "formant_scale": 1.11,
        "tempo": 1.0,
        "gate_db": -50.0,
        "gate_ratio": 1.6,
        "highpass_hz": 95.0,
        "lowpass_hz": 18000.0,
        "crush_bits": 0,
        "crush_downsample": 1,
        "crush_mix": 0.0,
        "robot_ring_hz": 0.0,
        "robot_ring_mix": 0.0,
        "robot_comb_mix": 0.0,
        "eq_bands": [-3.0, -2.5, -1.5, 0.0, 1.0, 1.5, 2.0, 1.5, 1.5, 0.5],
        "reverb_level": 0.0,
        "reverb_room": 0.2,
        "reverb_damp": 0.5,
        "comp_db": -18.0,
        "comp_ratio": 0.45,
        "makeup_db": 1.8,
    },
    "child": {
        "semitones": 6.8,
        "formant_scale": 1.26,
        "tempo": 1.0,
        "gate_db": -48.0,
        "gate_ratio": 1.8,
        "highpass_hz": 140.0,
        "lowpass_hz": 18000.0,
        "crush_bits": 0,
        "crush_downsample": 1,
        "crush_mix": 0.0,
        "robot_ring_hz": 0.0,
        "robot_ring_mix": 0.0,
        "robot_comb_mix": 0.0,
        "eq_bands": [-8.0, -6.0, -4.0, -1.5, 0.5, 1.5, 2.5, 2.5, 2.0, 0.5],
        "reverb_level": 0.0,
        "reverb_room": 0.2,
        "reverb_damp": 0.5,
        "comp_db": -17.0,
        "comp_ratio": 0.45,
        "makeup_db": 1.8,
    },
    "robotic": {
        "semitones": -1.2,
        "formant_scale": 0.94,
        "tempo": 1.0,
        "gate_db": -48.0,
        "gate_ratio": 1.8,
        "highpass_hz": 120.0,
        "lowpass_hz": 12000.0,
        "crush_bits": 0,
        "crush_downsample": 1,
        "crush_mix": 0.0,
        "robot_ring_hz": 68.0,
        "robot_ring_mix": 0.35,
        "robot_comb_mix": 0.32,
        "eq_bands": [-3.0, -1.0, 1.5, -2.0, 2.5, 1.5, 3.0, 1.0, -1.0, -3.0],
        "reverb_level": 0.06,
        "reverb_room": 0.22,
        "reverb_damp": 0.75,
        "comp_db": -16.0,
        "comp_ratio": 0.40,
        "makeup_db": 2.2,
    },
    "monster": {
        "semitones": -5.0,
        "formant_scale": 0.80,
        "tempo": 1.0,
        "gate_db": -48.0,
        "gate_ratio": 1.8,
        "highpass_hz": 45.0,
        "lowpass_hz": 13000.0,
        "crush_bits": 0,
        "crush_downsample": 1,
        "crush_mix": 0.0,
        "robot_ring_hz": 0.0,
        "robot_ring_mix": 0.0,
        "robot_comb_mix": 0.0,
        "eq_bands": [2.5, 4.0, 3.0, 0.5, -1.0, 1.0, 3.0, 2.5, 1.0, -1.0],
        "reverb_level": 0.14,
        "reverb_room": 0.48,
        "reverb_damp": 0.72,
        "comp_db": -15.0,
        "comp_ratio": 0.38,
        "makeup_db": 2.5,
    },
    "radio": {
        "semitones": 0.0,
        "formant_scale": 1.0,
        "tempo": 1.0,
        "gate_db": -46.0,
        "gate_ratio": 2.0,
        "highpass_hz": 450.0,
        "lowpass_hz": 3400.0,
        "crush_bits": 9,
        "crush_downsample": 3,
        "crush_mix": 0.30,
        "eq_bands": [-12.0, -12.0, -10.0, -4.0, 2.0, 4.5, 5.0, -2.0, -10.0, -12.0],
        "reverb_level": 0.0,
        "reverb_room": 0.15,
        "reverb_damp": 0.8,
        "comp_db": -20.0,
        "comp_ratio": 0.25,
        "makeup_db": 4.0,
    },
}


def build_output_filter_chain_config(
    bands: List[float],
    bass_boost_percent: int = 0,
    voice_clarity_percent: int = 0,
    bypass: bool = False,
    target_card_name: str = DEVICE_NAME_SOUND_CARD,
) -> str:
    """Generate a PipeWire native built-in filter-chain config for Razer playback DSP.

    Uses PipeWire's built-in biquad filters (`bq_lowshelf`, `bq_peaking`) with
    WirePlumber Smart Filter matching so ONLY the Razer USB Sound Card is processed.
    """
    bb_gain = 0.0 if bypass else round((max(0, min(100, int(bass_boost_percent))) / 100.0) * 12.0, 2)
    vc_gain = 0.0 if bypass else round((max(0, min(100, int(voice_clarity_percent))) / 100.0) * 6.0, 2)

    nodes_lines = [
        f'                    {{ type = builtin name = bass_boost label = bq_lowshelf control = {{ "Freq" = 85.0 "Q" = 0.707 "Gain" = {bb_gain} }} }}',
        f'                    {{ type = builtin name = voice_clarity label = bq_peaking control = {{ "Freq" = 2500.0 "Q" = 1.0 "Gain" = {vc_gain} }} }}',
    ]
    links_lines = [
        '                    { output = "bass_boost:Out" input = "voice_clarity:In" }',
    ]

    prev_name = "voice_clarity"
    for idx, freq in enumerate(EQ_FREQUENCIES):
        raw_gain = float(bands[idx]) if idx < len(bands) else 0.0
        clamped_gain = 0.0 if bypass else round(max(-12.0, min(12.0, raw_gain)), 2)
        node_name = f"eq_{idx}"
        nodes_lines.append(
            f'                    {{ type = builtin name = {node_name} label = bq_peaking control = {{ "Freq" = {freq} "Q" = 1.41 "Gain" = {clamped_gain} }} }}'
        )
        links_lines.append(
            f'                    {{ output = "{prev_name}:Out" input = "{node_name}:In" }}'
        )
        prev_name = node_name

    nodes_block = "\n".join(nodes_lines)
    links_block = "\n".join(links_lines)

    return f"""# RZROPENAUD-IO Standalone Native PipeWire Output DSP Filter-Chain
# Auto-generated by rzropenaud-dsp (10-Band EQ + Bass Boost + Voice Clarity)
context.properties = {{
    log.level = 0
}}

context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}

context.modules = [
    {{ name = libpipewire-module-rt
        flags = [ ifexists nofail ]
    }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-filter-chain
        args = {{
            node.description = "RZROPENAUD-IO Output DSP"
            media.name       = "RZROPENAUD-IO Output DSP"
            filter.graph = {{
                nodes = [
{nodes_block}
                ]
                links = [
{links_block}
                ]
            }}
            audio.channels = 2
            audio.position = [ FL FR ]
            capture.props = {{
                node.name           = "{OUTPUT_FILTER_NODE_NAME}"
                node.description    = "RZROPENAUD-IO Output DSP"
                media.class         = Audio/Sink
                node.virtual        = true
                priority.session    = 0
                priority.driver     = 0
                filter.smart        = true
                filter.smart.name   = "{OUTPUT_FILTER_SMART_NAME}"
                filter.smart.target = {{ alsa.card_name = "{target_card_name}" media.class = "Audio/Sink" }}
            }}
            playback.props = {{
                node.name          = "{OUTPUT_FILTER_PLAYBACK_NAME}"
                node.passive       = true
                node.dont-fallback = true
            }}
        }}
    }}
]
"""


def build_pw_cli_params_arg(
    bands: List[float],
    bass_boost_percent: int = 0,
    voice_clarity_percent: int = 0,
    bypass: bool = False,
) -> str:
    """Build the SPA Props params string for live `pw-cli set-param` updates."""
    bb_gain = 0.0 if bypass else round((max(0, min(100, int(bass_boost_percent))) / 100.0) * 12.0, 2)
    vc_gain = 0.0 if bypass else round((max(0, min(100, int(voice_clarity_percent))) / 100.0) * 6.0, 2)

    parts = [
        f'"bass_boost:Gain" {bb_gain}',
        f'"voice_clarity:Gain" {vc_gain}',
    ]
    for idx in range(len(EQ_FREQUENCIES)):
        raw_gain = float(bands[idx]) if idx < len(bands) else 0.0
        clamped_gain = 0.0 if bypass else round(max(-12.0, min(12.0, raw_gain)), 2)
        parts.append(f'"eq_{idx}:Gain" {clamped_gain}')

    return "{ params = [ " + " ".join(parts) + " ] }"


def apply_bitcrush_inplace(samples: Any, bits: int, downsample: int, mix: float) -> Any:
    """Apply digital bit-depth reduction and sample-rate hold aliasing to float32 PCM.

    Pure vectorized NumPy implementation so Robotic and Walkie-Talkie presets need
    zero external LV2/LADSPA plugins.
    """
    if mix <= 0.0 or bits <= 0:
        return samples

    import numpy as np

    wet = samples.copy()

    # Sample-and-hold decimation (aliasing effect)
    step = max(1, int(downsample))
    if step > 1 and len(wet) >= step:
        n_blocks = len(wet) // step
        held = np.repeat(wet[: n_blocks * step : step], step)
        wet[: len(held)] = held
        if len(held) < len(wet):
            wet[len(held) :] = wet[len(held) - 1]

    # Bit-depth quantization
    levels = float(2 ** max(2, min(16, int(bits)) - 1))
    wet = np.round(wet * levels) / levels

    clamped_mix = max(0.0, min(1.0, float(mix)))
    out = (1.0 - clamped_mix) * samples + clamped_mix * wet
    return np.clip(out, -1.0, 1.0).astype(np.float32, copy=False)


def is_razer_or_dsp_node(name: Optional[str]) -> bool:
    """Return True if a PipeWire/PulseAudio node name belongs to Razer or RZROPENAUD DSP."""
    if not name:
        return True
    low = name.lower()
    return (
        "rzropenaud" in low
        or "razer_usb_sound_card" in low
        or low.endswith(".monitor")
    )


def get_pulse_default_sink() -> Optional[str]:
    if not shutil.which("pactl"):
        return None
    try:
        out = subprocess.check_output(["pactl", "get-default-sink"], text=True, timeout=2.0).strip()
        return out or None
    except Exception:
        return None


def get_pulse_default_source() -> Optional[str]:
    if not shutil.which("pactl"):
        return None
    try:
        out = subprocess.check_output(["pactl", "get-default-source"], text=True, timeout=2.0).strip()
        return out or None
    except Exception:
        return None


def list_pulse_nodes(kind: str) -> List[str]:
    """List available PulseAudio/PipeWire 'sinks' or 'sources' names."""
    if not shutil.which("pactl"):
        return []
    try:
        out = subprocess.check_output(["pactl", "list", "short", kind], text=True, timeout=2.0)
        names: List[str] = []
        for line in out.splitlines():
            cols = line.split("\t")
            if len(cols) >= 2 and cols[1].strip():
                names.append(cols[1].strip())
        return names
    except Exception:
        return []


def pick_fallback_device(kind: str, preferred: Optional[str] = None) -> Optional[str]:
    """Choose the best non-Razer hardware sink or source to restore on headset unplug."""
    available = [n for n in list_pulse_nodes(kind) if not is_razer_or_dsp_node(n)]
    if not available:
        return None
    if preferred and preferred in available:
        return preferred
    # Prefer analog/built-in audio or USB webcam mics over HDMI outputs
    for cand in available:
        if "analog-stereo" in cand:
            return cand
    return available[0]


def restore_default_sink(preferred_sink: Optional[str] = None) -> Optional[str]:
    """Restore default output sink to the user's previous non-Razer audio device."""
    target = pick_fallback_device("sinks", preferred=preferred_sink)
    if not target or not shutil.which("pactl"):
        return None
    try:
        subprocess.run(
            ["pactl", "set-default-sink", target],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        # Move any active playback streams stuck on rzropenaud_output_dsp.input onto target
        sinks_out = subprocess.check_output(["pactl", "list", "short", "sinks"], text=True, timeout=2.0)
        dsp_sink_id: Optional[str] = None
        for line in sinks_out.splitlines():
            cols = line.split("\t")
            if len(cols) >= 2 and cols[1] == OUTPUT_FILTER_NODE_NAME:
                dsp_sink_id = cols[0]
                break
        if dsp_sink_id:
            si_out = subprocess.check_output(["pactl", "list", "short", "sink-inputs"], text=True, timeout=2.0)
            for line in si_out.splitlines():
                cols = line.split("\t")
                if len(cols) >= 2 and cols[1] == dsp_sink_id:
                    subprocess.run(
                        ["pactl", "move-sink-input", cols[0], target],
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2.0,
                    )
        logger.info("Restored default output sink to %s", target)
        return target
    except Exception as e:
        logger.debug("Could not restore default sink: %s", e)
        return None


def restore_default_source(preferred_source: Optional[str] = None) -> Optional[str]:
    """Restore default microphone source to the user's previous non-Razer input device."""
    target = pick_fallback_device("sources", preferred=preferred_source)
    if not target or not shutil.which("pactl"):
        return None
    try:
        subprocess.run(
            ["pactl", "set-default-source", target],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        logger.info("Restored default input source to %s", target)
        return target
    except Exception as e:
        logger.debug("Could not restore default source: %s", e)
        return None


def find_razer_pipewire_nodes() -> Tuple[Optional[str], Optional[str]]:
    """Return (sink_node_name, source_node_name) for the connected Razer USB Sound Card."""
    if not shutil.which("pw-dump"):
        return None, None

    try:
        out = subprocess.check_output(["pw-dump"], text=True, timeout=3.0)
        data = json.loads(out)
    except Exception as e:
        logger.debug("pw-dump failed while locating Razer nodes: %s", e)
        return None, None

    sink_name: Optional[str] = None
    source_name: Optional[str] = None
    for obj in data:
        props = obj.get("info", {}).get("props", {})
        if not props:
            continue
        card_name = props.get("alsa.card_name", "")
        node_name = props.get("node.name", "")
        media_class = props.get("media.class", "")
        if card_name == DEVICE_NAME_SOUND_CARD or "Razer_USB_Sound_Card" in node_name:
            if media_class == "Audio/Sink" and not sink_name:
                sink_name = node_name
            elif media_class == "Audio/Source" and not source_name:
                source_name = node_name
    return sink_name, source_name


def find_pipewire_node_id(target_node_name: str) -> Optional[int]:
    """Locate the numeric PipeWire node ID for a given `node.name`."""
    if not shutil.which("pw-dump"):
        return None
    try:
        out = subprocess.check_output(["pw-dump"], text=True, timeout=3.0)
        data = json.loads(out)
        for obj in data:
            props = obj.get("info", {}).get("props", {})
            if props.get("node.name") == target_node_name:
                node_id = obj.get("id")
                if isinstance(node_id, int):
                    return node_id
    except Exception as e:
        logger.debug("Failed to query PipeWire node ID for %s: %s", target_node_name, e)
    return None


class OutputDspController:
    """Manages the standalone PipeWire built-in 10-band EQ + Bass Boost filter-chain."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._node_id: Optional[int] = None
        self.bands: List[float] = [float(b) for b in get_eq_bands()]
        self.bass_boost: int = get_bass_boost()
        self.voice_clarity: int = get_voice_clarity()
        self.bypass: bool = get_dsp_bypass()
        self.conf_path: Path = get_output_filter_conf_path()

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self, require_headset: bool = True) -> bool:
        """Write PipeWire filter-chain config and launch native PipeWire filter client.

        When `require_headset=True`, only launches the smart filter while the Razer
        USB Sound Card is physically present so GNOME Sound Output never shows an
        orphaned `RZROPENAUD-IO Output DSP` sink when unplugged.
        """
        if not shutil.which("pipewire"):
            logger.warning("pipewire binary not found; output DSP disabled.")
            return False

        if require_headset:
            razer_sink, _ = find_razer_pipewire_nodes()
            if not razer_sink:
                logger.debug("Razer headset not connected; keeping output DSP stopped.")
                return False

        with self._lock:
            if self.is_running():
                return True

            self.conf_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_text = build_output_filter_chain_config(
                bands=self.bands,
                bass_boost_percent=self.bass_boost,
                voice_clarity_percent=self.voice_clarity,
                bypass=self.bypass,
            )
            self.conf_path.write_text(cfg_text, encoding="utf-8")

            try:
                self._proc = subprocess.Popen(
                    ["pipewire", "-c", str(self.conf_path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            except Exception as e:
                logger.error("Failed to launch PipeWire output filter-chain: %s", e)
                self._proc = None
                return False

        # Wait briefly for PipeWire to register the smart filter node
        for _ in range(25):
            if not self.is_running():
                break
            nid = find_pipewire_node_id(OUTPUT_FILTER_NODE_NAME)
            if nid is not None:
                self._node_id = nid
                logger.info("Output DSP Smart Filter active (node_id=%d)", nid)
                return True
            time.sleep(0.1)

        logger.warning("Output DSP process started, but node ID was not found immediately.")
        return self.is_running()

    def stop(self) -> None:
        """Terminate the PipeWire output filter-chain process cleanly."""
        with self._lock:
            proc = self._proc
            self._proc = None
            self._node_id = None

        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass

    def apply(
        self,
        bands: Optional[List[float]] = None,
        bass_boost: Optional[int] = None,
        voice_clarity: Optional[int] = None,
        bypass: Optional[bool] = None,
    ) -> bool:
        """Update output DSP parameters live with zero audio interruption."""
        with self._lock:
            if bands is not None:
                self.bands = [float(b) for b in bands[:10]]
                while len(self.bands) < 10:
                    self.bands.append(0.0)
            if bass_boost is not None:
                self.bass_boost = max(0, min(100, int(bass_boost)))
            if voice_clarity is not None:
                self.voice_clarity = max(0, min(100, int(voice_clarity)))
            if bypass is not None:
                self.bypass = bool(bypass)

            cur_bands = list(self.bands)
            cur_bb = self.bass_boost
            cur_vc = self.voice_clarity
            cur_bypass = self.bypass

        if not self.is_running():
            if not self.start():
                return False

        # Resolve node ID if needed
        if self._node_id is None:
            self._node_id = find_pipewire_node_id(OUTPUT_FILTER_NODE_NAME)
        if self._node_id is None:
            return False

        params_str = build_pw_cli_params_arg(
            bands=cur_bands,
            bass_boost_percent=cur_bb,
            voice_clarity_percent=cur_vc,
            bypass=cur_bypass,
        )

        # Apply live via pw-cli set-param
        if self._send_pw_set_param(self._node_id, params_str):
            return True

        # Retry once after re-resolving node ID (e.g. if PipeWire restarted)
        self._node_id = find_pipewire_node_id(OUTPUT_FILTER_NODE_NAME)
        if self._node_id is not None:
            return self._send_pw_set_param(self._node_id, params_str)
        return False

    @staticmethod
    def _send_pw_set_param(node_id: int, params_str: str) -> bool:
        if not shutil.which("pw-cli"):
            return False
        try:
            res = subprocess.run(
                ["pw-cli", "set-param", str(node_id), "Props", params_str],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
            return res.returncode == 0
        except Exception as e:
            logger.debug("pw-cli set-param failed: %s", e)
            return False


class RubberBandLiveShifter:
    """Low-latency 1:1 synchronous pitch + independent formant shifter using librubberband.

    Uses Rubber Band's `RubberBandLiveShifter` C API (`WindowShort | FormantPreserved`)
    for studio-grade vocal formant shifting (natural female/child/deep/monster voices)
    with fixed 512-sample (10.67 ms) frames, zero burst drops, and soft peak limiting.
    """

    OPTION_WINDOW_SHORT = 0x00000000
    OPTION_FORMANT_PRESERVED = 0x01000000

    def __init__(self, sample_rate: int = 48000) -> None:
        self.sample_rate = sample_rate
        self._lib: Any = None
        self._state: Any = None
        self.block_size: int = 512
        self._pitch_scale: float = 1.0
        self._formant_scale: float = 1.0
        self._in_fifo: Any = None
        self._out_fifo: Any = None
        self._out_block: Any = None
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        lib = None
        for soname in ("librubberband.so.3", "librubberband.so.2", "librubberband.so"):
            try:
                lib = ctypes.CDLL(soname)
                break
            except OSError:
                continue
        if lib is None or not hasattr(lib, "rubberband_live_new"):
            return

        lib.rubberband_live_new.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_int]
        lib.rubberband_live_new.restype = ctypes.c_void_p
        lib.rubberband_live_delete.argtypes = [ctypes.c_void_p]
        lib.rubberband_live_reset.argtypes = [ctypes.c_void_p]
        lib.rubberband_live_set_pitch_scale.argtypes = [ctypes.c_void_p, ctypes.c_double]
        lib.rubberband_live_set_formant_scale.argtypes = [ctypes.c_void_p, ctypes.c_double]
        lib.rubberband_live_get_block_size.argtypes = [ctypes.c_void_p]
        lib.rubberband_live_get_block_size.restype = ctypes.c_uint
        lib.rubberband_live_shift.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_float)),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_float)),
        ]

        opts = self.OPTION_WINDOW_SHORT | self.OPTION_FORMANT_PRESERVED
        state = lib.rubberband_live_new(self.sample_rate, 1, opts)
        if not state:
            return

        import numpy as np

        self._lib = lib
        self._state = state
        self.block_size = int(lib.rubberband_live_get_block_size(state))
        self._in_fifo = np.zeros(0, dtype=np.float32)
        self._out_fifo = np.zeros(0, dtype=np.float32)
        self._out_block = np.zeros(self.block_size, dtype=np.float32)

    @property
    def available(self) -> bool:
        return self._state is not None

    def set_params(self, pitch_scale: float, formant_scale: float) -> None:
        with self._lock:
            self._pitch_scale = max(0.25, min(4.0, float(pitch_scale)))
            self._formant_scale = max(0.5, min(2.0, float(formant_scale)))
            if self._state is not None:
                self._lib.rubberband_live_set_pitch_scale(self._state, self._pitch_scale)
                self._lib.rubberband_live_set_formant_scale(self._state, self._formant_scale)

    def process_inplace(self, samples: Any) -> Any:
        """Process a float32 1D numpy buffer 1:1 without dropping samples or clipping."""
        import numpy as np

        with self._lock:
            if self._state is None:
                return samples
            if abs(self._pitch_scale - 1.0) < 1e-3 and abs(self._formant_scale - 1.0) < 1e-3:
                return samples

            bs = self.block_size
            n = int(samples.size)

            # Fast zero-concatenation path when audiobuffersplit provides exact block_size frames
            if n == bs and self._in_fifo.size == 0 and self._out_fifo.size == 0:
                in_arr = np.ascontiguousarray(samples, dtype=np.float32)
                in_ptr = (ctypes.POINTER(ctypes.c_float) * 1)(in_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_float)))
                out_ptr = (ctypes.POINTER(ctypes.c_float) * 1)(self._out_block.ctypes.data_as(ctypes.POINTER(ctypes.c_float)))
                self._lib.rubberband_live_shift(self._state, in_ptr, out_ptr)
                return np.tanh(self._out_block * 0.92) / 0.92

            # Arbitrary block-size FIFO path
            self._in_fifo = np.concatenate((self._in_fifo, samples.astype(np.float32, copy=False)))
            while self._in_fifo.size >= bs:
                chunk = np.ascontiguousarray(self._in_fifo[:bs], dtype=np.float32)
                self._in_fifo = self._in_fifo[bs:]
                in_ptr = (ctypes.POINTER(ctypes.c_float) * 1)(chunk.ctypes.data_as(ctypes.POINTER(ctypes.c_float)))
                out_ptr = (ctypes.POINTER(ctypes.c_float) * 1)(self._out_block.ctypes.data_as(ctypes.POINTER(ctypes.c_float)))
                self._lib.rubberband_live_shift(self._state, in_ptr, out_ptr)
                limited = (np.tanh(self._out_block * 0.92) / 0.92).astype(np.float32, copy=False)
                self._out_fifo = np.concatenate((self._out_fifo, limited))

            if self._out_fifo.size >= n:
                res = self._out_fifo[:n].copy()
                self._out_fifo = self._out_fifo[n:]
                return res

            # Initial startup fill (<10ms)
            res = np.zeros(n, dtype=np.float32)
            if self._out_fifo.size > 0:
                res[-self._out_fifo.size :] = self._out_fifo
                self._out_fifo = np.zeros(0, dtype=np.float32)
            return res

    def close(self) -> None:
        with self._lock:
            if self._state is not None and self._lib is not None:
                try:
                    self._lib.rubberband_live_delete(self._state)
                except Exception:
                    pass
                self._state = None


class MetallicRobotEffect:
    """Clean, static-free sci-fi robot effect using phase-continuous ring modulation + 8ms comb resonator."""

    def __init__(self, sample_rate: int = 48000, delay_ms: float = 8.0) -> None:
        self.sample_rate = sample_rate
        self.delay_samples = max(64, int(sample_rate * (delay_ms / 1000.0)))
        self._phase: float = 0.0
        self._comb_buf: Any = None
        self.ring_hz: float = 0.0
        self.ring_mix: float = 0.0
        self.comb_mix: float = 0.0

    def set_params(self, ring_hz: float, ring_mix: float, comb_mix: float) -> None:
        self.ring_hz = max(0.0, float(ring_hz))
        self.ring_mix = max(0.0, min(1.0, float(ring_mix)))
        self.comb_mix = max(0.0, min(0.8, float(comb_mix)))

    def process(self, samples: Any) -> Any:
        if self.ring_mix <= 0.0 and self.comb_mix <= 0.0:
            return samples

        import numpy as np

        n = int(samples.size)
        if n == 0:
            return samples

        out = samples.astype(np.float32, copy=True)

        # 1. Clean phase-continuous sine ring modulation (classic sci-fi metallic voice)
        if self.ring_mix > 0.0 and self.ring_hz > 0.0:
            step = (2.0 * np.pi * self.ring_hz) / float(self.sample_rate)
            phases = self._phase + step * np.arange(n, dtype=np.float64)
            self._phase = float((self._phase + step * n) % (2.0 * np.pi))
            carrier = np.sin(phases).astype(np.float32)
            out = (1.0 - self.ring_mix) * out + self.ring_mix * (out * carrier * 1.35)

        # 2. Short 8ms metallic tube comb resonator (zero static, clean hollow resonance)
        if self.comb_mix > 0.0:
            if self._comb_buf is None:
                self._comb_buf = np.zeros(self.delay_samples, dtype=np.float32)
            d = self.delay_samples
            combined = np.concatenate((self._comb_buf, out))
            delayed = combined[:n]
            out = (1.0 - self.comb_mix * 0.4) * out + self.comb_mix * delayed
            self._comb_buf = combined[-d:].copy()

        return np.clip(out, -1.0, 1.0).astype(np.float32, copy=False)


class VoiceFxWorker:
    """In-process GStreamer + Rubber Band Live Voice FX runner (executes inside worker subprocess).

    Uses a clean 2-stage appsink -> RubberBandLiveShifter/MetallicRobot/Bitcrusher -> appsrc bridge
    with fixed 512-sample (10.67 ms) frames and non-leaky queues:
      - Zero read-only buffer warnings
      - Zero dropped syllables ("missing voice packages") when speaking fast
      - Independent pitch + vocal-tract formant shifting (natural Female/Child/Deep/Monster voices)
      - Smooth low-latency Voice FX Sidetone monitoring without crackle
    """

    def __init__(self, razer_source: str, razer_sink: Optional[str], preset: str, monitor: bool) -> None:
        self.razer_source = razer_source
        self.razer_sink = razer_sink
        self.preset = preset
        self.monitor_enabled = monitor
        self._p_in: Any = None
        self._p_out: Any = None
        self._out_src: Any = None
        self._elements: Dict[str, Any] = {}
        self._crush_params: Dict[str, Any] = {"bits": 0, "downsample": 1, "mix": 0.0}
        self._rb_shifter: RubberBandLiveShifter = RubberBandLiveShifter(sample_rate=48000)
        self._robot_fx: MetallicRobotEffect = MetallicRobotEffect(sample_rate=48000)
        self._Gst: Any = None

    def _on_new_sample(self, sink: Any) -> Any:
        """Pull each fixed 512-sample frame, apply Rubber Band + Robot/Bitcrusher, push to output pipeline."""
        Gst = self._Gst
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK

        buf = sample.get_buffer()
        if buf is None or self._out_src is None:
            return Gst.FlowReturn.OK

        ok, map_info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK

        try:
            import numpy as np

            arr = np.frombuffer(map_info.data, dtype=np.float32)
            out = arr
            if arr.size > 0:
                if self._rb_shifter.available:
                    out = self._rb_shifter.process_inplace(out)
                out = self._robot_fx.process(out)
                params = self._crush_params
                if params["mix"] > 0.0 and params["bits"] > 0:
                    out = apply_bitcrush_inplace(
                        out,
                        bits=params["bits"],
                        downsample=params["downsample"],
                        mix=params["mix"],
                    )
            raw_bytes = np.ascontiguousarray(out, dtype=np.float32).tobytes()
            new_buf = Gst.Buffer.new_wrapped(raw_bytes)
            new_buf.pts = buf.pts
            new_buf.duration = buf.duration
            self._out_src.emit("push-buffer", new_buf)
        except Exception:
            pass
        finally:
            buf.unmap(map_info)

        return Gst.FlowReturn.OK

    def apply_preset(self, preset_key: str) -> None:
        profile = VOICE_FX_DSP_PROFILES.get(preset_key, VOICE_FX_DSP_PROFILES["off"])
        self.preset = preset_key
        els = self._elements
        if not els:
            return

        gate = els.get("gate")
        if gate is not None:
            gate.set_property("mode", 1)  # expander (noise gate)
            gate.set_property("characteristics", 1)  # soft-knee
            gate.set_property("threshold", min(1.0, max(0.0001, db_to_linear(profile["gate_db"]))))
            gate.set_property("ratio", float(profile.get("gate_ratio", 1.8 if preset_key != "off" else 1.0)))

        pitch_factor = semitones_to_pitch_factor(profile["semitones"])
        formant_scale = float(profile.get("formant_scale", 1.0))

        if self._rb_shifter.available:
            self._rb_shifter.set_params(pitch_factor, formant_scale)
        else:
            pitch = els.get("pitch")
            if pitch is not None:
                pitch.set_property("pitch", pitch_factor)
                pitch.set_property("tempo", float(profile["tempo"]))

        hpf = els.get("hpf")
        if hpf is not None:
            hpf.set_property("cutoff", float(profile["highpass_hz"]))
        lpf = els.get("lpf")
        if lpf is not None:
            lpf.set_property("cutoff", float(profile["lowpass_hz"]))

        self._crush_params = {
            "bits": int(profile["crush_bits"]),
            "downsample": int(profile["crush_downsample"]),
            "mix": float(profile["crush_mix"]),
        }
        self._robot_fx.set_params(
            ring_hz=float(profile.get("robot_ring_hz", 0.0)),
            ring_mix=float(profile.get("robot_ring_mix", 0.0)),
            comb_mix=float(profile.get("robot_comb_mix", 0.0)),
        )

        eq = els.get("eq")
        if eq is not None:
            gains = profile["eq_bands"]
            for i in range(10):
                val = float(gains[i]) if i < len(gains) else 0.0
                eq.set_property(f"band{i}", max(-24.0, min(12.0, val)))

        reverb = els.get("reverb")
        if reverb is not None:
            reverb.set_property("level", float(profile["reverb_level"]))
            reverb.set_property("room-size", float(profile["reverb_room"]))
            reverb.set_property("damping", float(profile["reverb_damp"]))

        comp = els.get("comp")
        if comp is not None:
            comp.set_property("mode", 0)  # compressor
            comp.set_property("characteristics", 1)  # soft-knee
            comp.set_property("threshold", min(1.0, max(0.01, db_to_linear(profile["comp_db"]))))
            comp.set_property("ratio", float(profile["comp_ratio"]))

        makeup = els.get("makeup")
        if makeup is not None:
            makeup.set_property("volume", db_to_linear(profile["makeup_db"]))

    def set_monitor(self, enabled: bool) -> None:
        self.monitor_enabled = bool(enabled)
        mon_vol = self._elements.get("mon_vol")
        if mon_vol is not None:
            mon_vol.set_property("mute", not self.monitor_enabled)

    def start(self) -> bool:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        self._Gst = Gst

        caps = Gst.Caps.from_string("audio/x-raw,format=F32LE,rate=48000,channels=1,layout=interleaved")

        # Stage 1: Capture Razer mic -> fixed 512-sample frames -> gentle noise gate -> appsink
        p_in = Gst.Pipeline.new("rzropenaud-voicefx-in")
        src = Gst.ElementFactory.make("pulsesrc", "src")
        conv_in = Gst.ElementFactory.make("audioconvert", "conv_in")
        resamp_in = Gst.ElementFactory.make("audioresample", "resamp_in")
        caps_in = Gst.ElementFactory.make("capsfilter", "caps_in")
        splitter = Gst.ElementFactory.make("audiobuffersplit", "splitter")
        gate = Gst.ElementFactory.make("audiodynamic", "gate")
        in_sink = Gst.ElementFactory.make("appsink", "in_sink")

        # Stage 2: appsrc -> optional fallback pitch -> filters/EQ/reverb/comp -> tee -> Virtual Mic + Sidetone
        p_out = Gst.Pipeline.new("rzropenaud-voicefx-out")
        out_src = Gst.ElementFactory.make("appsrc", "out_src")
        pitch = None if self._rb_shifter.available else Gst.ElementFactory.make("pitch", "pitch")
        hpf = Gst.ElementFactory.make("audiocheblimit", "hpf")
        lpf = Gst.ElementFactory.make("audiocheblimit", "lpf")
        eq = Gst.ElementFactory.make("equalizer-10bands", "eq")
        reverb = Gst.ElementFactory.make("freeverb", "reverb")
        comp = Gst.ElementFactory.make("audiodynamic", "comp")
        makeup = Gst.ElementFactory.make("volume", "makeup")
        tee = Gst.ElementFactory.make("tee", "tee")

        q_mic = Gst.ElementFactory.make("queue", "q_mic")
        conv_mic = Gst.ElementFactory.make("audioconvert", "conv_mic")
        sink_mic = Gst.ElementFactory.make("pulsesink", "sink_mic")

        q_mon = Gst.ElementFactory.make("queue", "q_mon")
        mon_vol = Gst.ElementFactory.make("volume", "mon_vol")
        conv_mon = Gst.ElementFactory.make("audioconvert", "conv_mon")
        sink_mon = Gst.ElementFactory.make("pulsesink", "sink_mon")

        in_chain: List[Any] = [src, conv_in, resamp_in, caps_in]
        if splitter is not None:
            splitter.set_property(
                "output-buffer-duration",
                Gst.Fraction(self._rb_shifter.block_size, 48000),
            )
            in_chain.append(splitter)
        in_chain.extend([gate, in_sink])

        out_chain: List[Any] = [out_src]
        if pitch is not None:
            out_chain.append(pitch)
        out_chain.extend([hpf, lpf, eq, reverb, comp, makeup, tee])

        if any(el is None for el in in_chain + out_chain + [q_mic, conv_mic, sink_mic, q_mon, mon_vol, conv_mon, sink_mon]):
            return False

        # Configure capture (steady 10.67ms cadence, smooth 42.7ms buffer headroom)
        src.set_property("device", self.razer_source)
        src.set_property("client-name", "rzropenaud-dsp")
        src.set_property("buffer-time", 42666)
        src.set_property("latency-time", 10666)
        src.set_property("do-timestamp", True)
        caps_in.set_property("caps", caps)

        in_sink.set_property("emit-signals", True)
        in_sink.set_property("sync", False)
        in_sink.set_property("max-buffers", 8)
        in_sink.set_property("drop", False)
        in_sink.connect("new-sample", self._on_new_sample)

        # Configure output injection
        out_src.set_property("is-live", True)
        out_src.set_property("format", Gst.Format.TIME)
        out_src.set_property("caps", caps)
        out_src.set_property("block", False)
        self._out_src = out_src

        hpf.set_property("mode", 1)
        hpf.set_property("poles", 4)
        lpf.set_property("mode", 0)
        lpf.set_property("poles", 4)

        # Non-leaky smooth queues so fast speech NEVER drops syllables ("voice packages")
        for q in (q_mic, q_mon):
            q.set_property("leaky", 0)
            q.set_property("max-size-buffers", 0)
            q.set_property("max-size-bytes", 0)
            q.set_property("max-size-time", 120_000_000)

        # Branch 1: Virtual Voice FX Microphone
        sink_mic.set_property("device", VOICEFX_SOURCE_NODE_NAME)
        sink_mic.set_property("client-name", "rzropenaud-dsp")
        sink_mic.set_property("buffer-time", 42666)
        sink_mic.set_property("latency-time", 10666)
        sink_mic.set_property("sync", False)
        sink_mic.set_property("async", False)

        # Branch 2: Voice FX Sidetone Monitor -> Razer Headset
        mon_vol.set_property("mute", not self.monitor_enabled)
        mon_vol.set_property("volume", 1.0)
        if self.razer_sink:
            sink_mon.set_property("device", self.razer_sink)
        sink_mon.set_property("client-name", "rzropenaud-dsp")
        sink_mon.set_property("buffer-time", 42666)
        sink_mon.set_property("latency-time", 10666)
        sink_mon.set_property("sync", False)
        sink_mon.set_property("async", False)

        for el in in_chain:
            p_in.add(el)
        for a, b in zip(in_chain, in_chain[1:]):
            if not a.link(b):
                return False

        for el in out_chain + [q_mic, conv_mic, sink_mic, q_mon, mon_vol, conv_mon, sink_mon]:
            p_out.add(el)
        for a, b in zip(out_chain, out_chain[1:]):
            if not a.link(b):
                return False
        if not (tee.link(q_mic) and q_mic.link(conv_mic) and conv_mic.link(sink_mic)):
            return False
        if not (tee.link(q_mon) and q_mon.link(mon_vol) and mon_vol.link(conv_mon) and conv_mon.link(sink_mon)):
            return False

        self._elements = {
            "gate": gate,
            "pitch": pitch,
            "hpf": hpf,
            "lpf": lpf,
            "eq": eq,
            "reverb": reverb,
            "comp": comp,
            "makeup": makeup,
            "mon_vol": mon_vol,
        }
        self.apply_preset(self.preset)

        if p_out.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            return False
        if p_in.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            p_out.set_state(Gst.State.NULL)
            return False
        self._p_in = p_in
        self._p_out = p_out
        return True

    def run_stdin_loop(self) -> int:
        if not self.start():
            return 1
        print("READY", flush=True)
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                cmd_obj = json.loads(line)
                cmd = cmd_obj.get("cmd")
                if cmd == "preset":
                    self.apply_preset(str(cmd_obj.get("preset", "off")))
                elif cmd == "monitor":
                    self.set_monitor(bool(cmd_obj.get("enabled", False)))
                elif cmd == "stop":
                    break
            except Exception:
                continue
        for pipe in (self._p_in, self._p_out):
            if pipe is not None:
                try:
                    pipe.set_state(self._Gst.State.NULL)
                except Exception:
                    pass
        self._rb_shifter.close()
        os._exit(0)


class VoiceFxController:
    """Manages the isolated GStreamer-on-PipeWire Voice FX worker subprocess.

    Running GStreamer in a dedicated child process keeps idle daemon memory minimal
    (~15 MB when Voice FX is Off) and guarantees instant (<100ms) virtual microphone
    teardown on disable or USB unplug.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.enabled: bool = False
        self.preset: str = get_voice_preset()
        self.monitor_enabled: bool = get_voice_monitor_enabled()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._null_sink_module_id: Optional[str] = None
        self._saved_default_source: Optional[str] = None

    def is_active(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _send_worker_cmd_locked(self, payload: Dict[str, Any]) -> bool:
        if not self.is_active() or self._proc is None or self._proc.stdin is None:
            return False
        try:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
            return True
        except Exception as e:
            logger.debug("Voice FX worker stdin error: %s", e)
            return False

    def _cleanup_stale_virtual_mic(self) -> None:
        """Unload any leftover rzropenaud_voicefx_mic null-sink module."""
        if not shutil.which("pactl"):
            return
        try:
            out = subprocess.check_output(["pactl", "list", "short", "modules"], text=True, timeout=2.0)
            for line in out.splitlines():
                if VOICEFX_SOURCE_NODE_NAME in line:
                    mod_id = line.split("\t")[0].strip()
                    if mod_id:
                        subprocess.run(
                            ["pactl", "unload-module", mod_id],
                            check=False,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=2.0,
                        )
        except Exception:
            pass

    def _create_virtual_mic_locked(self) -> bool:
        """Create a PipeWire Audio/Duplex virtual mic node (low sink priority, feeds Audio/Source)."""
        if not shutil.which("pactl"):
            return False
        self._cleanup_stale_virtual_mic()
        desc = VOICEFX_SOURCE_DESCRIPTION.replace(" ", "_")
        try:
            mod_id = subprocess.check_output(
                [
                    "pactl",
                    "load-module",
                    "module-null-sink",
                    "media.class=Audio/Duplex",
                    f"sink_name={VOICEFX_SOURCE_NODE_NAME}",
                    "channel_map=mono",
                    f'sink_properties=device.description="{desc}" priority.session=0',
                ],
                text=True,
                timeout=3.0,
            ).strip()
            if mod_id:
                self._null_sink_module_id = mod_id
                return True
        except Exception as e:
            logger.error("Failed to create virtual Voice FX mic: %s", e)
        return False

    def _destroy_virtual_mic_locked(self) -> None:
        mod_id = self._null_sink_module_id
        self._null_sink_module_id = None
        if mod_id and shutil.which("pactl"):
            subprocess.run(
                ["pactl", "unload-module", mod_id],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
        self._cleanup_stale_virtual_mic()

    def _start_worker_locked(self) -> bool:
        razer_sink, razer_source = find_razer_pipewire_nodes()
        if not razer_source:
            logger.warning("Razer microphone PipeWire source not found; cannot start Voice FX.")
            return False

        # Save current default source before activating Voice FX virtual mic
        cur_def = self._get_default_source()
        if cur_def and cur_def != VOICEFX_SOURCE_NODE_NAME:
            self._saved_default_source = cur_def
        elif not self._saved_default_source:
            self._saved_default_source = razer_source

        if not self._create_virtual_mic_locked():
            return False

        cmd = [
            sys.executable,
            "-m",
            "rzropenaud_io.dsp_daemon",
            "--voicefx-worker",
            razer_source,
            razer_sink or "",
            self.preset,
            "1" if self.monitor_enabled else "0",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        except Exception as e:
            logger.error("Failed to launch Voice FX worker subprocess: %s", e)
            self._destroy_virtual_mic_locked()
            return False

        self._proc = proc

        # Wait briefly for worker READY handshake
        for _ in range(30):
            if proc.poll() is not None:
                logger.error("Voice FX worker exited prematurely (rc=%s)", proc.returncode)
                self._proc = None
                self._destroy_virtual_mic_locked()
                return False
            if find_pipewire_node_id(VOICEFX_SOURCE_NODE_NAME) is not None:
                break
            time.sleep(0.05)

        self._route_default_source(VOICEFX_SOURCE_NODE_NAME, move_from=razer_source)
        logger.info("Voice FX worker started (pid=%d, preset=%s, monitor=%s)", proc.pid, self.preset, self.monitor_enabled)
        return True

    def _stop_worker_locked(self, fallback_source: Optional[str] = None) -> None:
        proc = self._proc
        self._proc = None

        # Restore default source BEFORE tearing down virtual mic so apps transition smoothly
        _, razer_source = find_razer_pipewire_nodes()
        if razer_source:
            restore_target = razer_source
        else:
            # Headset unplugged -> restore last known non-Razer mic (or pick best available)
            pref = fallback_source or (
                self._saved_default_source
                if not is_razer_or_dsp_node(self._saved_default_source)
                else None
            )
            restore_target = pick_fallback_device("sources", preferred=pref)

        if restore_target and restore_target != VOICEFX_SOURCE_NODE_NAME:
            self._route_default_source(restore_target, move_from=VOICEFX_SOURCE_NODE_NAME)

        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.write(json.dumps({"cmd": "stop"}) + "\n")
                    proc.stdin.flush()
                    proc.stdin.close()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.5)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=0.5)
                    except Exception:
                        pass

        self._destroy_virtual_mic_locked()
        logger.info("Voice FX worker stopped cleanly.")

    @staticmethod
    def _get_default_source() -> Optional[str]:
        if not shutil.which("pactl"):
            return None
        try:
            out = subprocess.check_output(["pactl", "get-default-source"], text=True, timeout=2.0).strip()
            return out or None
        except Exception:
            return None

    @staticmethod
    def _route_default_source(target_source: str, move_from: Optional[str] = None) -> None:
        """Set default microphone source and smoothly move active recording streams."""
        if not shutil.which("pactl"):
            return
        try:
            subprocess.run(
                ["pactl", "set-default-source", target_source],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
            if not move_from:
                return
            sources_out = subprocess.check_output(["pactl", "list", "short", "sources"], text=True, timeout=2.0)
            from_id: Optional[str] = None
            for line in sources_out.splitlines():
                cols = line.split("\t")
                if len(cols) >= 2 and cols[1] == move_from:
                    from_id = cols[0]
                    break
            if not from_id:
                return
            so_out = subprocess.check_output(["pactl", "list", "short", "source-outputs"], text=True, timeout=2.0)
            for line in so_out.splitlines():
                cols = line.split("\t")
                if len(cols) >= 3 and cols[1] == from_id:
                    stream_id = cols[0]
                    info = subprocess.check_output(["pactl", "list", "source-outputs"], text=True, timeout=2.0)
                    if f"Source Output #{stream_id}" in info:
                        block = info.split(f"Source Output #{stream_id}", 1)[1].split("Source Output #", 1)[0]
                        if "rzropenaud-dsp" in block or "rzropenaud_voicefx" in block:
                            continue
                    subprocess.run(
                        ["pactl", "move-source-output", stream_id, target_source],
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2.0,
                    )
        except Exception as e:
            logger.debug("Source routing helper note: %s", e)

    def apply(self, preset_key: str, enabled: bool) -> bool:
        """Apply a voice changer preset (starts, updates live, or stops worker)."""
        key = preset_key.lower().strip()
        if key not in VOICE_FX_DSP_PROFILES:
            key = "off"
        should_run = bool(enabled) and (key != "off")

        with self._lock:
            self.preset = key
            self.enabled = should_run
            if not should_run:
                self._stop_worker_locked()
                return True

            if not self.is_active():
                return self._start_worker_locked()

            # Worker already running -> live instant preset swap via stdin JSON!
            return self._send_worker_cmd_locked({"cmd": "preset", "preset": key})

    def set_monitor(self, enabled: bool) -> bool:
        """Enable or disable live Voice FX Sidetone monitoring in headset."""
        with self._lock:
            self.monitor_enabled = bool(enabled)
            if self.is_active():
                self._send_worker_cmd_locked({"cmd": "monitor", "enabled": self.monitor_enabled})
        return True

    def check_health(self, fallback_source: Optional[str] = None) -> None:
        """Watch for worker exit or USB headset unplug so virtual mic never lingers."""
        with self._lock:
            if self._proc is None:
                return
            if self._proc.poll() is not None:
                logger.info("Voice FX worker exited; restoring hardware mic.")
                self._stop_worker_locked(fallback_source=fallback_source)
                return
            _, razer_source = find_razer_pipewire_nodes()
            if razer_source is None:
                logger.info("Razer USB Sound Card unplugged; stopping Voice FX worker.")
                self._stop_worker_locked(fallback_source=fallback_source)

    def stop(self, fallback_source: Optional[str] = None) -> None:
        with self._lock:
            self._stop_worker_locked(fallback_source=fallback_source)


class RzrDspDaemon:
    """Main standalone DSP background daemon coordinating IPC, Output DSP, and Voice FX."""

    def __init__(self, socket_path: Optional[Path] = None) -> None:
        self.socket_path = socket_path or get_ipc_socket_path()
        self.lock_path = get_lock_path(self.socket_path)
        self.output_dsp = OutputDspController()
        self.voice_fx = VoiceFxController()
        self._stop_event = threading.Event()
        self._server_sock: Optional[socket.socket] = None
        self._lock_fp: Optional[Any] = None
        fb_sink, fb_source = get_fallback_audio_devices()
        self._fallback_sink: Optional[str] = fb_sink
        self._fallback_source: Optional[str] = fb_source
        self._headset_was_connected: bool = False

    def _record_non_razer_defaults(self) -> None:
        """Remember the user's preferred non-Razer sink & source whenever active."""
        cur_sink = get_pulse_default_sink()
        cur_src = get_pulse_default_source()
        new_sink: Optional[str] = None
        new_src: Optional[str] = None

        if cur_sink and not is_razer_or_dsp_node(cur_sink):
            self._fallback_sink = cur_sink
            new_sink = cur_sink
        if cur_src and not is_razer_or_dsp_node(cur_src):
            self._fallback_source = cur_src
            new_src = cur_src

        if new_sink or new_src:
            set_fallback_audio_devices(sink=new_sink, source=new_src)

    def _reconcile_hotplug_state(self) -> None:
        """Tie Output DSP & Voice FX lifecycle tightly to Razer headset presence.

        - Connected: ensure Output DSP Smart Filter is running.
        - Disconnected: tear down Output DSP & Voice FX immediately and restore the
          user's previous non-Razer output sink and microphone source.
        """
        self._record_non_razer_defaults()
        razer_sink, razer_source = find_razer_pipewire_nodes()
        headset_present = razer_sink is not None or razer_source is not None

        if headset_present:
            self._headset_was_connected = True
            if razer_sink is not None and not self.output_dsp.is_running():
                logger.info("Razer USB Sound Card connected; starting Output DSP Smart Filter.")
                self.output_dsp.start(require_headset=False)
            self.voice_fx.check_health(fallback_source=self._fallback_source)
        else:
            just_unplugged = self._headset_was_connected
            self._headset_was_connected = False

            was_output_running = self.output_dsp.is_running()
            was_voice_active = self.voice_fx.is_active()

            if was_voice_active:
                logger.info("Razer headset unplugged; stopping Voice FX and restoring previous mic.")
                self.voice_fx.stop(fallback_source=self._fallback_source)

            if was_output_running:
                logger.info("Razer headset unplugged; stopping Output DSP Smart Filter.")
                self.output_dsp.stop()

            # Ensure neither default sink nor default source stays stranded on a DSP/Razer node
            cur_sink = get_pulse_default_sink()
            cur_src = get_pulse_default_source()
            if just_unplugged or was_output_running or is_razer_or_dsp_node(cur_sink):
                restore_default_sink(preferred_sink=self._fallback_sink)
            if just_unplugged or was_voice_active or is_razer_or_dsp_node(cur_src):
                restore_default_source(preferred_source=self._fallback_source)

    def handle_request(self, req: Dict[str, Any]) -> Dict[str, Any]:
        """Dispatch a single JSON RPC command."""
        cmd = str(req.get("cmd", "")).strip().lower()

        if cmd == "ping":
            return {"ok": True, "pid": os.getpid(), "engine": "rzropenaud-dsp"}

        if cmd == "status":
            return {
                "ok": True,
                "pid": os.getpid(),
                "engine": "rzropenaud-dsp",
                "output_running": self.output_dsp.is_running(),
                "output_node_id": self.output_dsp._node_id,
                "bands": list(self.output_dsp.bands),
                "bass_boost": self.output_dsp.bass_boost,
                "voice_clarity": self.output_dsp.voice_clarity,
                "bypass": self.output_dsp.bypass,
                "voice_enabled": self.voice_fx.enabled,
                "voice_preset": self.voice_fx.preset,
                "voice_monitor": self.voice_fx.monitor_enabled,
                "voice_active": self.voice_fx.is_active(),
            }

        if cmd == "apply_output":
            ok = self.output_dsp.apply(
                bands=req.get("bands"),
                bass_boost=req.get("bass_boost"),
                voice_clarity=req.get("voice_clarity"),
                bypass=req.get("bypass"),
            )
            return {"ok": ok}

        if cmd == "apply_voice":
            preset = str(req.get("preset", "off"))
            enabled = bool(req.get("enabled", False))
            ok = self.voice_fx.apply(preset, enabled=enabled)
            return {"ok": ok, "voice_active": self.voice_fx.is_active()}

        if cmd == "set_voice_monitor":
            enabled = bool(req.get("enabled", False))
            ok = self.voice_fx.set_monitor(enabled)
            return {"ok": ok, "voice_monitor": self.voice_fx.monitor_enabled}

        if cmd == "shutdown":
            self._stop_event.set()
            return {"ok": True}

        return {"ok": False, "error": f"Unknown command: {cmd}"}

    def _serve_client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(3.0)
            chunks: List[bytes] = []
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
            raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if not raw:
                return
            req = json.loads(raw)
            resp = self.handle_request(req)
            conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
        except Exception as e:
            try:
                conn.sendall((json.dumps({"ok": False, "error": str(e)}) + "\n").encode("utf-8"))
            except Exception:
                pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _watchdog_loop(self) -> None:
        """Continuously reconcile Output DSP & Voice FX with physical headset hotplug."""
        while not self._stop_event.wait(0.8):
            try:
                self._reconcile_hotplug_state()
            except Exception as e:
                logger.debug("Watchdog loop error: %s", e)

    def run(self) -> int:
        """Start the standalone DSP engine and serve IPC commands until stopped."""
        # Enforce single-instance execution via non-blocking flock
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fp = open(self.lock_path, "w", encoding="utf-8")
        try:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_fp.write(f"{os.getpid()}\n")
            lock_fp.flush()
            self._lock_fp = lock_fp
        except OSError:
            lock_fp.close()
            logger.info("Another rzropenaud-dsp instance is already running; exiting.")
            return 0

        # Clean up stale socket if present
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass

        # Record current non-Razer defaults and start Output Smart Filter ONLY if headset is connected
        self._record_non_razer_defaults()
        razer_sink, razer_source = find_razer_pipewire_nodes()
        if razer_sink is not None or razer_source is not None:
            self._headset_was_connected = True
            if razer_sink is not None:
                self.output_dsp.start(require_headset=False)
            # Restore persisted Voice FX state if user had it enabled
            if get_voice_fx_enabled():
                saved_preset = get_voice_preset()
                if saved_preset not in ("off", "normal"):
                    self.voice_fx.apply(saved_preset, enabled=True)
        else:
            # Make sure no stale DSP node is left as default on boot while unplugged
            if is_razer_or_dsp_node(get_pulse_default_sink()):
                restore_default_sink(preferred_sink=self._fallback_sink)
            if is_razer_or_dsp_node(get_pulse_default_source()):
                restore_default_source(preferred_source=self._fallback_source)

        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        srv.listen(16)
        srv.settimeout(0.5)
        self._server_sock = srv

        watchdog = threading.Thread(target=self._watchdog_loop, daemon=True)
        watchdog.start()

        logger.info("rzropenaud-dsp listening on %s", self.socket_path)
        try:
            while not self._stop_event.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                threading.Thread(target=self._serve_client, args=(conn,), daemon=True).start()
        finally:
            self.shutdown()
        return 0

    def shutdown(self) -> None:
        """Cleanly shut down socket, Voice FX pipeline, and PipeWire output filter."""
        self._stop_event.set()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except Exception:
                pass
            self._server_sock = None
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass
        self.voice_fx.stop()
        self.output_dsp.stop()
        if self._lock_fp is not None:
            try:
                fcntl.flock(self._lock_fp.fileno(), fcntl.LOCK_UN)
                self._lock_fp.close()
            except Exception:
                pass
            self._lock_fp = None


def main(argv: Optional[List[str]] = None) -> int:
    """Entrypoint for `rzropenaud-dsp` standalone background service."""
    args = list(sys.argv[1:] if argv is None else argv)

    # Internal isolated Voice FX GStreamer worker mode
    if len(args) >= 5 and args[0] == "--voicefx-worker":
        worker = VoiceFxWorker(
            razer_source=args[1],
            razer_sink=args[2] or None,
            preset=args[3],
            monitor=(args[4] == "1"),
        )
        return worker.run_stdin_loop()

    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    daemon = RzrDspDaemon()

    def _handle_signal(signum: int, _frame: Any) -> None:
        logger.info("Received signal %d; shutting down rzropenaud-dsp...", signum)
        daemon._stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    return daemon.run()


if __name__ == "__main__":
    sys.exit(main())
