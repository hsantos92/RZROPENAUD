"""Backwards-compatibility tests verifying easyeffects shim maps to StandaloneDspEngine."""

import unittest

from rzropenaud_io.dsp_engine import VOICE_PRESETS, StandaloneDspEngine
from rzropenaud_io.easyeffects import (
    VOICE_PRESETS as SHIM_VOICE_PRESETS,
    EasyEffectsBridge,
)


class TestEasyEffectsShim(unittest.TestCase):
    """Ensure legacy imports continue working without EasyEffects."""

    def test_shim_aliases_standalone_engine(self):
        self.assertIs(EasyEffectsBridge, StandaloneDspEngine)
        self.assertIs(SHIM_VOICE_PRESETS, VOICE_PRESETS)
        for key in ["off", "deep", "female", "child", "robotic", "monster", "radio"]:
            self.assertIn(key, SHIM_VOICE_PRESETS)


if __name__ == "__main__":
    unittest.main()
