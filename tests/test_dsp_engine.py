"""Unit tests for the standalone PipeWire + GStreamer DSP engine & daemon."""

from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

import rzropenaud_io.config as config_mod
from rzropenaud_io.dsp_daemon import (
    EQ_FREQUENCIES,
    OUTPUT_FILTER_NODE_NAME,
    VOICE_FX_DSP_PROFILES,
    MetallicRobotEffect,
    RubberBandLiveShifter,
    RzrDspDaemon,
    apply_bitcrush_inplace,
    build_output_filter_chain_config,
    build_pw_cli_params_arg,
    db_to_linear,
    semitones_to_pitch_factor,
)
from rzropenaud_io.dsp_engine import (
    VOICE_PRESETS,
    StandaloneDspEngine,
    build_systemd_service_unit,
)


class TestStandaloneDsp(unittest.TestCase):
    """Test standalone PipeWire filter-chain generation, DSP math, and IPC."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.orig_config_dir = config_mod.CONFIG_DIR
        self.orig_config_file = config_mod.CONFIG_FILE
        config_mod.CONFIG_DIR = Path(self.test_dir)
        config_mod.CONFIG_FILE = config_mod.CONFIG_DIR / "config.json"

    def tearDown(self):
        config_mod.CONFIG_DIR = self.orig_config_dir
        config_mod.CONFIG_FILE = self.orig_config_file
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_build_output_filter_chain_config(self):
        bands = [3, 4, 2, 0, 0, 1, 3, 4, 3, 2]
        cfg = build_output_filter_chain_config(
            bands=bands,
            bass_boost_percent=50,
            voice_clarity_percent=50,
            bypass=False,
        )
        self.assertIn("libpipewire-module-filter-chain", cfg)
        self.assertIn("priority.session    = 0", cfg)
        self.assertIn("priority.driver     = 0", cfg)
        self.assertIn("filter.smart        = true", cfg)
        self.assertIn('alsa.card_name = "Razer USB Sound Card"', cfg)
        self.assertIn(OUTPUT_FILTER_NODE_NAME, cfg)
        self.assertIn('"Gain" = 6.0', cfg)  # 50% of 12dB bass boost
        self.assertIn('"Gain" = 3.0', cfg)  # 50% of 6dB voice clarity & EQ bands
        for idx in range(len(EQ_FREQUENCIES)):
            self.assertIn(f"name = eq_{idx}", cfg)

    def test_build_output_filter_chain_bypass_zeros_all_gains(self):
        cfg = build_output_filter_chain_config(
            bands=[6, 5, 4, 3, 2, 1, -1, -2, -3, -4],
            bass_boost_percent=100,
            voice_clarity_percent=100,
            bypass=True,
        )
        self.assertNotIn('"Gain" = 12.0', cfg)
        self.assertNotIn('"Gain" = 6.0', cfg)
        self.assertIn('"Gain" = 0.0', cfg)

    def test_build_pw_cli_params_arg(self):
        arg = build_pw_cli_params_arg(
            bands=[1, -2, 3, 0, 0, 0, 0, 0, 0, 4],
            bass_boost_percent=25,
            voice_clarity_percent=50,
            bypass=False,
        )
        self.assertIn('"bass_boost:Gain" 3.0', arg)
        self.assertIn('"voice_clarity:Gain" 3.0', arg)
        self.assertIn('"eq_0:Gain" 1.0', arg)
        self.assertIn('"eq_1:Gain" -2.0', arg)
        self.assertIn('"eq_9:Gain" 4.0', arg)

        bypass_arg = build_pw_cli_params_arg(
            bands=[6] * 10,
            bass_boost_percent=100,
            voice_clarity_percent=100,
            bypass=True,
        )
        self.assertIn('"bass_boost:Gain" 0.0', bypass_arg)
        self.assertIn('"eq_0:Gain" 0.0', bypass_arg)

    def test_dsp_math_and_bitcrusher(self):
        self.assertAlmostEqual(semitones_to_pitch_factor(0.0), 1.0, places=4)
        self.assertAlmostEqual(semitones_to_pitch_factor(12.0), 2.0, places=4)
        self.assertAlmostEqual(semitones_to_pitch_factor(-12.0), 0.5, places=4)
        self.assertAlmostEqual(db_to_linear(0.0), 1.0, places=4)
        self.assertAlmostEqual(db_to_linear(-20.0), 0.1, places=4)

        # Bitcrusher bypass returns original values
        t = np.linspace(0, 1, 100, dtype=np.float32)
        sine = np.sin(2 * np.pi * 5 * t).astype(np.float32)
        untouched = apply_bitcrush_inplace(sine, bits=0, downsample=1, mix=0.0)
        np.testing.assert_allclose(untouched, sine)

        # Bitcrusher active modifies and clips cleanly to [-1, 1]
        crushed = apply_bitcrush_inplace(sine, bits=4, downsample=5, mix=0.8)
        self.assertEqual(crushed.dtype, np.float32)
        self.assertLessEqual(float(np.max(np.abs(crushed))), 1.0)
        self.assertFalse(np.allclose(crushed, sine))

        # MetallicRobotEffect (clean ring mod + 8ms comb resonator, zero static)
        robot = MetallicRobotEffect(sample_rate=48000)
        robot.set_params(ring_hz=68.0, ring_mix=0.35, comb_mix=0.32)
        rob_out = robot.process(sine)
        self.assertEqual(rob_out.shape, sine.shape)
        self.assertLessEqual(float(np.max(np.abs(rob_out))), 1.0)
        self.assertFalse(np.allclose(rob_out, sine))

        # RubberBandLiveShifter (1:1 synchronous pitch + independent formant shifting)
        shifter = RubberBandLiveShifter(sample_rate=48000)
        if shifter.available:
            shifter.set_params(semitones_to_pitch_factor(4.6), 1.16)
            block = np.sin(np.linspace(0, 12, shifter.block_size, dtype=np.float32)).astype(np.float32) * 0.5
            out = shifter.process_inplace(block)
            self.assertEqual(out.shape, block.shape)
            self.assertLessEqual(float(np.max(np.abs(out))), 1.1)
            shifter.close()

    def test_voice_fx_profiles_cover_all_presets(self):
        for key in VOICE_PRESETS:
            self.assertIn(key, VOICE_FX_DSP_PROFILES)
            profile = VOICE_FX_DSP_PROFILES[key]
            self.assertEqual(len(profile["eq_bands"]), 10)
            self.assertIn("semitones", profile)
            self.assertIn("formant_scale", profile)
            if key != "off":
                self.assertGreater(profile["gate_ratio"], 1.0)
                self.assertLess(profile["comp_ratio"], 1.0)

    def test_systemd_unit_generation(self):
        unit = build_systemd_service_unit(python_executable="/usr/bin/python3")
        self.assertIn("After=pipewire.service wireplumber.service", unit)
        self.assertIn("PartOf=pipewire.service", unit)
        self.assertIn("ExecStart=", unit)

    def test_daemon_ipc_roundtrip(self):
        """Test live UNIX socket IPC between StandaloneDspEngine and RzrDspDaemon."""
        sock_path = Path(self.test_dir) / "test-dsp.sock"
        daemon = RzrDspDaemon(socket_path=sock_path)

        # Mock PipeWire and GStreamer hardware layers so test runs fully isolated
        with patch("rzropenaud_io.dsp_daemon.find_razer_pipewire_nodes", return_value=("alsa_output.usb-Razer", "alsa_input.usb-Razer")), \
             patch("rzropenaud_io.dsp_daemon.get_pulse_default_sink", return_value="alsa_output.pci-0000_00_1f.3.analog-stereo"), \
             patch("rzropenaud_io.dsp_daemon.get_pulse_default_source", return_value="alsa_input.usb-046d_Logitech_BRIO.analog-stereo"), \
             patch.object(daemon.output_dsp, "start", return_value=True), \
             patch.object(daemon.output_dsp, "stop"), \
             patch.object(daemon.output_dsp, "is_running", return_value=True), \
             patch.object(daemon.output_dsp, "apply", return_value=True) as mock_out_apply, \
             patch.object(daemon.voice_fx, "apply", return_value=True) as mock_vfx_apply, \
             patch.object(daemon.voice_fx, "set_monitor", return_value=True) as mock_vfx_mon, \
             patch.object(daemon.voice_fx, "stop"):

            srv_thread = threading.Thread(target=daemon.run, daemon=True)
            srv_thread.start()

            # Wait for socket to bind
            for _ in range(30):
                if sock_path.exists():
                    break
                time.sleep(0.05)
            self.assertTrue(sock_path.exists())

            try:
                client = StandaloneDspEngine(socket_path=sock_path, auto_start=False)
                self.assertTrue(client.is_running())

                status = client.get_status()
                self.assertTrue(status["ok"])
                self.assertEqual(status["engine"], "rzropenaud-dsp")

                ok_out = client.apply_state(bands=[2, 2, 0, 0, 0, 0, 1, 2, 3, 2], bass_boost=45, voice_clarity=20, bypass=False)
                self.assertTrue(ok_out)
                mock_out_apply.assert_called_with(
                    bands=[2, 2, 0, 0, 0, 0, 1, 2, 3, 2],
                    bass_boost=45,
                    voice_clarity=20,
                    bypass=False,
                )

                ok_voice = client.apply_voice_preset("robotic", enabled=True, sync=True)
                self.assertTrue(ok_voice)
                mock_vfx_apply.assert_called_with("robotic", enabled=True)

                ok_mon = client.set_microphone_monitoring(True)
                self.assertTrue(ok_mon)
                mock_vfx_mon.assert_called_with(True)

                # Verify persistence in config.json
                self.assertEqual(config_mod.get_bass_boost(), 45)
                self.assertEqual(config_mod.get_voice_clarity(), 20)
                self.assertEqual(config_mod.get_eq_bands(), [2, 2, 0, 0, 0, 0, 1, 2, 3, 2])
                self.assertEqual(config_mod.get_voice_preset(), "robotic")
                self.assertTrue(config_mod.get_voice_fx_enabled())
                self.assertTrue(config_mod.get_voice_monitor_enabled())
            finally:
                daemon._send_shutdown = True
                daemon.shutdown()
                srv_thread.join(timeout=2.0)

    def test_hotplug_unplug_stops_dsp_and_restores_previous_sink_and_mic(self):
        """When Razer headset unplugs, Output DSP & Voice FX stop and prior audio devices restore."""
        sock_path = Path(self.test_dir) / "hotplug-dsp.sock"
        daemon = RzrDspDaemon(socket_path=sock_path)
        daemon._fallback_sink = "alsa_output.pci-0000_00_1f.3.analog-stereo"
        daemon._fallback_source = "alsa_input.usb-046d_Logitech_BRIO_EA204163-03.analog-stereo"
        daemon._headset_was_connected = True

        with patch("rzropenaud_io.dsp_daemon.find_razer_pipewire_nodes", return_value=(None, None)), \
             patch("rzropenaud_io.dsp_daemon.get_pulse_default_sink", return_value=OUTPUT_FILTER_NODE_NAME), \
             patch("rzropenaud_io.dsp_daemon.get_pulse_default_source", return_value="rzropenaud_voicefx_mic"), \
             patch.object(daemon.output_dsp, "is_running", return_value=True), \
             patch.object(daemon.output_dsp, "stop") as mock_out_stop, \
             patch.object(daemon.voice_fx, "is_active", return_value=True), \
             patch.object(daemon.voice_fx, "stop") as mock_vfx_stop, \
             patch("rzropenaud_io.dsp_daemon.restore_default_sink") as mock_rest_sink, \
             patch("rzropenaud_io.dsp_daemon.restore_default_source") as mock_rest_src:

            daemon._reconcile_hotplug_state()

            mock_out_stop.assert_called_once()
            mock_vfx_stop.assert_called_once_with(
                fallback_source="alsa_input.usb-046d_Logitech_BRIO_EA204163-03.analog-stereo"
            )
            mock_rest_sink.assert_called_once_with(
                preferred_sink="alsa_output.pci-0000_00_1f.3.analog-stereo"
            )
            mock_rest_src.assert_called_once_with(
                preferred_source="alsa_input.usb-046d_Logitech_BRIO_EA204163-03.analog-stereo"
            )
            self.assertFalse(daemon._headset_was_connected)


if __name__ == "__main__":
    unittest.main()
