"""Compatibility shim redirecting legacy EasyEffects imports to StandaloneDspEngine.

RZROPENAUD-IO is now 100% standalone using its built-in PipeWire + GStreamer DSP
engine (`rzropenaud_io.dsp_engine` and `rzropenaud_io.dsp_daemon`) and no longer
requires EasyEffects or any third-party audio application.
"""

from __future__ import annotations

from rzropenaud_io.dsp_engine import (
    EQ_FREQUENCIES,
    VOICE_PRESETS,
    StandaloneDspEngine,
)

EasyEffectsBridge = StandaloneDspEngine

__all__ = [
    "EQ_FREQUENCIES",
    "VOICE_PRESETS",
    "EasyEffectsBridge",
    "StandaloneDspEngine",
]
