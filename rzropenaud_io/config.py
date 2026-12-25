"""Configuration management and persistence for RZROPENAUD-IO.

Handles persistent settings such as user-configured physical headset serial numbers
stored under ~/.config/rzropenaud/config.json.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

CONFIG_DIR = Path.home() / ".config" / "rzropenaud"
CONFIG_FILE = CONFIG_DIR / "config.json"


def load_config() -> Dict[str, Any]:
    """Load configuration from ~/.config/rzropenaud/config.json.

    Returns:
        Dictionary containing configuration keys, or empty dict if not found/invalid.
    """
    if not CONFIG_FILE.exists():
        return {}

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
            return {}
    except Exception as e:
        logger.warning("Failed to read config file %s: %s", CONFIG_FILE, e)
        return {}


def save_config(data: Dict[str, Any]) -> None:
    """Save configuration dictionary to ~/.config/rzropenaud/config.json atomically.

    Args:
        data: Dictionary of configuration keys to persist.
    """
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        # Write to temporary file first, then atomically replace
        tmp_file = CONFIG_DIR / f"config.json.tmp.{os.getpid()}"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        tmp_file.replace(CONFIG_FILE)
    except Exception as e:
        logger.error("Failed to save config to %s: %s", CONFIG_FILE, e)


def get_custom_serial() -> Optional[str]:
    """Retrieve user-configured physical headset serial number if set.

    Returns:
        Configured serial number string or None.
    """
    cfg = load_config()
    sn = cfg.get("serial_number")
    if sn and isinstance(sn, str):
        sn = sn.strip()
        if sn and sn != "00000000":
            return sn
    return None


def set_custom_serial(serial: Optional[str]) -> None:
    """Set or update user-configured physical headset serial number.

    Args:
        serial: Serial number string (e.g. from under left ear cushion),
                or None/empty/'default' to clear.
    """
    cfg = load_config()
    if serial is None or not serial.strip() or serial.strip().lower() == "default":
        cfg.pop("serial_number", None)
    else:
        cfg["serial_number"] = serial.strip()
    save_config(cfg)


def clear_custom_serial() -> None:
    """Remove user-configured serial number from config, restoring hardware default."""
    set_custom_serial(None)


def get_voice_fx_enabled() -> bool:
    """Retrieve whether the microphone voice changer is currently active.

    Returns:
        True if voice changer is enabled in config, False otherwise.
    """
    cfg = load_config()
    return bool(cfg.get("voice_fx_enabled", False))


def set_voice_fx_enabled(enabled: bool) -> None:
    """Set whether the microphone voice changer is enabled.

    Args:
        enabled: Boolean state to persist.
    """
    cfg = load_config()
    cfg["voice_fx_enabled"] = bool(enabled)
    save_config(cfg)


def get_voice_preset() -> str:
    """Retrieve the last selected voice changer preset key.

    Returns:
        Preset identifier (e.g. 'deep', 'robotic', 'female', etc.), default 'deep'.
    """
    cfg = load_config()
    preset = cfg.get("voice_preset", "deep")
    if isinstance(preset, str) and preset.strip():
        return preset.strip().lower()
    return "deep"


def set_voice_preset(preset: str) -> None:
    """Set the last selected voice changer preset key.

    Args:
        preset: Preset identifier string.
    """
    cfg = load_config()
    cfg["voice_preset"] = str(preset).strip().lower()
    save_config(cfg)


def get_voice_monitor_enabled() -> bool:
    """Retrieve whether Voice FX sidetone / monitoring is active.

    Returns:
        True if voice sidetone is enabled, False otherwise.
    """
    cfg = load_config()
    return bool(cfg.get("voice_monitor_enabled", False))


def set_voice_monitor_enabled(enabled: bool) -> None:
    """Set whether Voice FX sidetone / monitoring is enabled.

    Args:
        enabled: Boolean state to persist.
    """
    cfg = load_config()
    cfg["voice_monitor_enabled"] = bool(enabled)
    save_config(cfg)


def get_notifications_enabled() -> bool:
    """Retrieve whether desktop notifications on state changes are enabled.

    Returns:
        True if enabled in config, False otherwise (defaults to False).
    """
    cfg = load_config()
    return bool(cfg.get("notifications_enabled", False))


def set_notifications_enabled(enabled: bool) -> None:
    """Set whether desktop notifications on state changes are enabled.

    Args:
        enabled: Boolean state to persist.
    """
    cfg = load_config()
    cfg["notifications_enabled"] = bool(enabled)
    save_config(cfg)


def get_window_geometry() -> Tuple[int, int, bool]:
    """Retrieve saved window size (width, height) and maximized state.

    Returns:
        Tuple of (width, height, is_maximized). Defaults to (560, 720, False).
    """
    cfg = load_config()
    win_cfg = cfg.get("window", {})
    if isinstance(win_cfg, dict):
        width = int(win_cfg.get("width", 560))
        height = int(win_cfg.get("height", 720))
        is_maximized = bool(win_cfg.get("maximized", False))
        width = max(400, min(3840, width))
        height = max(400, min(2160, height))
        return width, height, is_maximized
    return 560, 720, False


def set_window_geometry(width: int, height: int, is_maximized: bool = False) -> None:
    """Save window size and maximized state to configuration.

    Args:
        width: Window width in pixels.
        height: Window height in pixels.
        is_maximized: Whether window was maximized.
    """
    cfg = load_config()
    cfg["window"] = {
        "width": int(width),
        "height": int(height),
        "maximized": bool(is_maximized),
    }
    save_config(cfg)


def get_eq_bands() -> List[int]:
    """Retrieve persisted 10-band equalizer gains (-12 to +12 dB)."""
    cfg = load_config()
    bands = cfg.get("eq_bands")
    if isinstance(bands, list) and len(bands) == 10:
        try:
            return [max(-12, min(12, int(round(float(x))))) for x in bands]
        except (ValueError, TypeError):
            pass
    return [0] * 10


def set_eq_bands(bands: List[int]) -> None:
    """Persist 10-band equalizer gains."""
    cfg = load_config()
    normalized = [max(-12, min(12, int(round(float(x))))) for x in bands[:10]]
    while len(normalized) < 10:
        normalized.append(0)
    cfg["eq_bands"] = normalized
    save_config(cfg)


def get_bass_boost() -> int:
    """Retrieve persisted bass boost level (0 to 100%)."""
    cfg = load_config()
    try:
        return max(0, min(100, int(cfg.get("bass_boost", 0))))
    except (ValueError, TypeError):
        return 0


def set_bass_boost(level: int) -> None:
    """Persist bass boost level (0 to 100%)."""
    cfg = load_config()
    cfg["bass_boost"] = max(0, min(100, int(level)))
    save_config(cfg)


def get_voice_clarity() -> int:
    """Retrieve persisted voice clarity level (0 to 100%)."""
    cfg = load_config()
    try:
        return max(0, min(100, int(cfg.get("voice_clarity", 0))))
    except (ValueError, TypeError):
        return 0


def set_voice_clarity(level: int) -> None:
    """Persist voice clarity level (0 to 100%)."""
    cfg = load_config()
    cfg["voice_clarity"] = max(0, min(100, int(level)))
    save_config(cfg)


def get_dsp_bypass() -> bool:
    """Retrieve whether 24-Bit Stereo DAC direct bypass mode is enabled."""
    cfg = load_config()
    return bool(cfg.get("dsp_bypass", False))


def set_dsp_bypass(bypass: bool) -> None:
    """Persist 24-Bit Stereo DAC direct bypass state."""
    cfg = load_config()
    cfg["dsp_bypass"] = bool(bypass)
    save_config(cfg)


def get_fallback_audio_devices() -> Tuple[Optional[str], Optional[str]]:
    """Retrieve the last known non-Razer default output sink and input source."""
    cfg = load_config()
    sink = cfg.get("fallback_sink")
    source = cfg.get("fallback_source")
    return (
        sink.strip() if isinstance(sink, str) and sink.strip() else None,
        source.strip() if isinstance(source, str) and source.strip() else None,
    )


def set_fallback_audio_devices(
    sink: Optional[str] = None,
    source: Optional[str] = None,
) -> None:
    """Persist the last known non-Razer default output sink and/or input source."""
    cfg = load_config()
    changed = False
    if sink is not None and sink.strip() and cfg.get("fallback_sink") != sink.strip():
        cfg["fallback_sink"] = sink.strip()
        changed = True
    if source is not None and source.strip() and cfg.get("fallback_source") != source.strip():
        cfg["fallback_source"] = source.strip()
        changed = True
    if changed:
        save_config(cfg)


DEFAULT_PROFILE_NAME = "DEFAULT"


def _default_profile_snapshot() -> Dict[str, Any]:
    """Build the clean baseline DEFAULT audio profile."""
    return {
        "eq_bands": [0] * 10,
        "bass_boost": 0,
        "voice_clarity": 0,
        "dsp_bypass": False,
        "sidetone": 50,
        "mic_volume": 80,
        "mic_boost": False,
        "voice_fx_enabled": False,
        "voice_preset": "off",
        "voice_monitor_enabled": False,
    }


def _normalize_profile_name(name: str) -> str:
    clean = " ".join(str(name).strip().split()).upper()
    return clean[:32] if clean else DEFAULT_PROFILE_NAME


def get_profiles() -> Dict[str, Dict[str, Any]]:
    """Return all saved audio profiles, always guaranteeing the DEFAULT profile exists."""
    cfg = load_config()
    raw = cfg.get("profiles")
    profiles: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, dict):
                profiles[_normalize_profile_name(k)] = dict(v)
    if DEFAULT_PROFILE_NAME not in profiles:
        profiles[DEFAULT_PROFILE_NAME] = _default_profile_snapshot()
    return profiles


def get_active_profile() -> str:
    """Return the name of the currently active profile."""
    cfg = load_config()
    profiles = get_profiles()
    active = _normalize_profile_name(str(cfg.get("active_profile", DEFAULT_PROFILE_NAME)))
    return active if active in profiles else DEFAULT_PROFILE_NAME


def set_active_profile(name: str) -> str:
    """Set the active profile name in configuration."""
    profiles = get_profiles()
    norm = _normalize_profile_name(name)
    if norm not in profiles:
        norm = DEFAULT_PROFILE_NAME
    cfg = load_config()
    cfg["profiles"] = profiles
    cfg["active_profile"] = norm
    save_config(cfg)
    return norm


def save_profile(name: str, state: Dict[str, Any]) -> str:
    """Create or overwrite a named audio profile and mark it active."""
    norm = _normalize_profile_name(name)
    cfg = load_config()
    profiles = get_profiles()
    bands = state.get("eq_bands", [0] * 10)
    normalized_bands = [max(-12, min(12, int(round(float(x))))) for x in list(bands)[:10]]
    while len(normalized_bands) < 10:
        normalized_bands.append(0)

    profiles[norm] = {
        "eq_bands": normalized_bands,
        "bass_boost": max(0, min(100, int(state.get("bass_boost", 0)))),
        "voice_clarity": max(0, min(100, int(state.get("voice_clarity", 0)))),
        "dsp_bypass": bool(state.get("dsp_bypass", False)),
        "sidetone": max(0, min(100, int(state.get("sidetone", 50)))),
        "mic_volume": max(0, min(100, int(state.get("mic_volume", 80)))),
        "mic_boost": bool(state.get("mic_boost", False)),
        "voice_fx_enabled": bool(state.get("voice_fx_enabled", False)),
        "voice_preset": str(state.get("voice_preset", "off")).strip().lower(),
        "voice_monitor_enabled": bool(state.get("voice_monitor_enabled", False)),
    }
    cfg["profiles"] = profiles
    cfg["active_profile"] = norm
    save_config(cfg)
    return norm


def delete_profile(name: str) -> bool:
    """Delete a custom profile (DEFAULT cannot be deleted)."""
    norm = _normalize_profile_name(name)
    if norm == DEFAULT_PROFILE_NAME:
        return False
    cfg = load_config()
    profiles = get_profiles()
    if norm not in profiles:
        return False
    del profiles[norm]
    cfg["profiles"] = profiles
    if _normalize_profile_name(str(cfg.get("active_profile", DEFAULT_PROFILE_NAME))) == norm:
        cfg["active_profile"] = DEFAULT_PROFILE_NAME
    save_config(cfg)
    return True



