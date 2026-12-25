"""Unit tests for RZROPENAUD-IO GNOME GUI components."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk

import rzropenaud_io.config as config_mod
from rzropenaud_io.gui import RzrOpenAudApp, RzrOpenAudWindow


class TestRzrOpenAudGUI(unittest.TestCase):
    """Test GUI instantiation and component hierarchy."""

    @classmethod
    def setUpClass(cls):
        # Initialize libadwaita
        Adw.init()

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.orig_config_dir = config_mod.CONFIG_DIR
        self.orig_config_file = config_mod.CONFIG_FILE
        config_mod.CONFIG_DIR = Path(self.test_dir)
        config_mod.CONFIG_FILE = config_mod.CONFIG_DIR / "config.json"
        # Isolate standalone DSP daemon IPC during GUI unit tests
        from unittest.mock import patch
        self._dsp_avail_patch = patch("rzropenaud_io.dsp_engine.StandaloneDspEngine.is_available", return_value=False)
        self._dsp_run_patch = patch("rzropenaud_io.dsp_engine.StandaloneDspEngine.ensure_running", return_value=False)
        self._dsp_avail_patch.start()
        self._dsp_run_patch.start()

    def tearDown(self):
        self._dsp_run_patch.stop()
        self._dsp_avail_patch.stop()
        config_mod.CONFIG_DIR = self.orig_config_dir
        config_mod.CONFIG_FILE = self.orig_config_file
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_app_instantiation(self):
        app = RzrOpenAudApp()
        self.assertEqual(app.get_application_id(), "io.github.rzropenaud.io")

    def test_window_components(self):
        # Create an app instance and window without calling run()
        app = RzrOpenAudApp()
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        win = RzrOpenAudWindow(application=app)

        # Check title and default dimensions
        self.assertEqual(win.get_title(), "RZROPENAUD-IO")
        width, height = win.get_default_size()
        self.assertEqual(width, 560)
        self.assertEqual(height, 720)

        # Check Audio Controls group title and rows
        self.assertEqual(win.audio_group.get_title(), "Audio Controls")
        self.assertIsNotNone(win.sidetone_row)
        self.assertIsNotNone(win.sidetone_scale)
        self.assertIsNotNone(win.mic_vol_row)
        self.assertIsNotNone(win.mic_vol_scale)
        self.assertIsNotNone(win.mic_boost_row)
        self.assertIsNotNone(win.mic_boost_switch)
        self.assertIsNotNone(win.eq_combo_row)

        # Verify slider ranges
        sidetone_adj = win.sidetone_scale.get_adjustment()
        self.assertEqual(sidetone_adj.get_lower(), 0.0)
        self.assertEqual(sidetone_adj.get_upper(), 100.0)

        mic_adj = win.mic_vol_scale.get_adjustment()
        self.assertEqual(mic_adj.get_lower(), 0.0)
        self.assertEqual(mic_adj.get_upper(), 100.0)

        # Verify EQ presets model
        model = win.eq_combo_row.get_model()
        self.assertGreaterEqual(model.get_n_items(), 7)

        # Verify Device Status rows
        self.assertIsNotNone(win.fw_row)
        self.assertIsNotNone(win.sn_row)
        self.assertIsNotNone(win.edit_sn_btn)
        self.assertIsNotNone(win.dsp_row)
        self.assertIsNotNone(win.dsp_status_badge)

        # Verify Voice Changer group and components
        self.assertEqual(win.voice_group.get_title(), "Voice Changer")
        self.assertIsNotNone(win.voice_header_toggle)
        self.assertIsNotNone(win.voice_master_switch)
        self.assertIsNotNone(win.voice_sidetone_row)
        self.assertIsNotNone(win.voice_sidetone_switch)
        self.assertEqual(len(win.voice_buttons), 7)
        for key in ["off", "deep", "female", "child", "robotic", "monster", "radio"]:
            self.assertIn(key, win.voice_buttons)

        # Verify Futuristic openSyn Hero & 10-Band EQ Graph components
        self.assertEqual(win.opensyn_lbl.get_label(), "openSyn")
        self.assertIsNotNone(win.profile_dropdown)
        self.assertIsNotNone(win.profile_save_btn)
        self.assertIsNotNone(win.profile_add_btn)
        self.assertIsNotNone(win.profile_delete_btn)
        self.assertIsNotNone(win.subnav_bar)
        self.assertEqual(len(win.nav_buttons), 6)
        self.assertIsNotNone(win.hero_group)
        self.assertIsNotNone(win.hero_image)
        self.assertIsNotNone(win.eq_visual_group)
        self.assertIsNotNone(win.eq_drawing_area)
        self.assertEqual(len(win._eq_preset_buttons), 7)

        # Clean up window
        win.destroy()

    def test_gui_controls_interaction(self):
        """Test user interaction events on all Audio Control components."""
        app = Adw.Application(
            application_id="io.github.rzropenaud.test.interact",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        app.register(None)
        win = RzrOpenAudWindow(application=app)

        # 1. Sidetone scale adjustment
        win.sidetone_scale.set_value(75.0)
        self.assertEqual(win.sidetone_scale.get_value(), 75.0)
        # Directly invoke debounced callback
        win._apply_sidetone(75)

        # 2. Mic volume scale adjustment
        win.mic_vol_scale.set_value(90.0)
        self.assertEqual(win.mic_vol_scale.get_value(), 90.0)
        win._apply_mic_volume(90)

        # 3. Mic boost toggle
        win.mic_boost_switch.set_active(True)
        self.assertTrue(win.mic_boost_switch.get_active())
        win._on_mic_boost_state_set(win.mic_boost_switch, True)

        # 4. EQ combo preset selection
        win.eq_combo_row.set_selected(1)  # Game
        self.assertEqual(win.eq_combo_row.get_selected(), 1)
        win._on_eq_preset_selected(win.eq_combo_row, None)

        # 5. Bass boost and voice clarity
        win.bass_boost_scale.set_value(40.0)
        win._apply_bass_boost(40)
        win.voice_clarity_scale.set_value(30.0)
        win._apply_voice_clarity(30)

        # 6. Banner retry button
        win._on_banner_button_clicked(win.banner)

        # 7. Serial configuration dialog response handling
        win._handle_serial_dialog_response("save", "PM99887766")
        self.assertIn("PM99887766", win.sn_row.get_subtitle())
        win._handle_serial_dialog_response("reset", "")
        self.assertTrue(
            "00000000" in win.sn_row.get_subtitle() or "Not Detected" in win.sn_row.get_subtitle()
        )

        # 8. Voice Changer toggle and preset buttons
        win.voice_header_toggle.set_active(True)
        self.assertTrue(win.voice_master_switch.get_active())

        # Select robotic preset button
        win.voice_buttons["robotic"].set_active(True)
        self.assertEqual(win.current_voice_preset, "robotic")
        self.assertTrue(win.voice_enabled)

        # Toggle master switch off
        win.voice_master_switch.set_active(False)
        self.assertFalse(win.voice_enabled)
        self.assertFalse(win.voice_header_toggle.get_active())

        # Select normal button (bypass)
        win.voice_buttons["off"].set_active(True)
        self.assertFalse(win.voice_enabled)

        # Test Voice FX Sidetone switch & hardware sidetone auto-muting to 0
        win.sidetone_scale.set_value(75.0)
        win.voice_master_switch.set_active(True)
        win.voice_sidetone_switch.set_active(True)
        self.assertTrue(win.voice_monitor_enabled)
        self.assertEqual(win.sidetone_scale.get_value(), 0.0)
        self.assertFalse(win.sidetone_scale.get_sensitive())
        win.voice_sidetone_switch.set_active(False)
        self.assertFalse(win.voice_monitor_enabled)
        self.assertEqual(win.sidetone_scale.get_value(), 75.0)
        self.assertTrue(win.sidetone_scale.get_sensitive())

        # 9. Notification switch toggle and persistence
        win.notify_switch.set_active(True)
        win._on_notify_state_set(win.notify_switch, True)
        from rzropenaud_io.config import get_notifications_enabled
        self.assertTrue(get_notifications_enabled())
        win.notify_switch.set_active(False)
        win._on_notify_state_set(win.notify_switch, False)
        self.assertFalse(get_notifications_enabled())

        # 10. Visual EQ preset buttons, STANDARD | E-SPORT header toggle, 24-Bit Stereo | DSP Engine toggle
        win._eq_preset_buttons["music"].set_active(True)
        self.assertEqual(win.eq_combo_row.get_selected(), win.preset_keys.index("music"))
        self.assertTrue(win.eq_mode_standard_btn.get_active())

        # Clicking E-SPORT in the AUDIO-EQUALIZER header selects esports preset
        win.eq_mode_esport_btn.set_active(True)
        self.assertEqual(win.eq_combo_row.get_selected(), win.preset_keys.index("esports"))
        self.assertTrue(win._eq_preset_buttons["esports"].get_active())

        # Clicking STANDARD switches back to previous standard preset (music)
        win.eq_mode_standard_btn.set_active(True)
        self.assertEqual(win.eq_combo_row.get_selected(), win.preset_keys.index("music"))

        # Clicking 24-BIT STEREO DAC vs RAZER AUDIO DSP ENGINE under headset
        win.mode_stereo_btn.set_active(True)
        self.assertFalse(win._dsp_engine_enabled)
        win.mode_dsp_btn.set_active(True)
        self.assertTrue(win._dsp_engine_enabled)

        win._on_eq_reset_clicked(win.eq_reset_btn)
        self.assertEqual(win.eq_combo_row.get_selected(), win.preset_keys.index("flat"))

        import cairo
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 600, 210)
        cr = cairo.Context(surface)
        win._draw_eq_graph(win.eq_drawing_area, cr, 600, 210)

        win.nav_buttons["sound"].set_active(True)
        self.assertTrue(win.eq_visual_group.get_visible())
        self.assertFalse(win.voice_group.get_visible())
        win.nav_buttons["all"].set_active(True)
        self.assertTrue(win.voice_group.get_visible())

        # 11. Interactive Profile Manager: Create, Save, Switch, and Delete
        win.bass_boost_scale.set_value(65.0)
        win.eq_combo_row.set_selected(win.preset_keys.index("game"))
        win._handle_new_profile_response("create", "Gaming")
        self.assertEqual(win.active_profile_name, "GAMING")
        self.assertTrue(win.profile_delete_btn.get_sensitive())

        # Switch back to DEFAULT (bass boost 0)
        win.profile_dropdown.set_selected(win._profile_names.index("DEFAULT"))
        self.assertEqual(win.active_profile_name, "DEFAULT")
        self.assertEqual(win.bass_boost_scale.get_value(), 0.0)
        self.assertFalse(win.profile_delete_btn.get_sensitive())

        # Switch back to GAMING (bass boost 65 restored!)
        win.profile_dropdown.set_selected(win._profile_names.index("GAMING"))
        self.assertEqual(win.active_profile_name, "GAMING")
        self.assertEqual(win.bass_boost_scale.get_value(), 65.0)

        # Delete GAMING -> returns to DEFAULT
        win._on_profile_delete_clicked(win.profile_delete_btn)
        self.assertEqual(win.active_profile_name, "DEFAULT")
        self.assertNotIn("GAMING", win._profile_names)

        win.destroy()

    def test_window_geometry_remembered(self):
        """Test that window size is remembered and loaded from config."""
        config_mod.set_window_geometry(640, 780, is_maximized=False)

        app = Adw.Application(
            application_id="io.github.rzropenaud.test.geom",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        app.register(None)
        win = RzrOpenAudWindow(application=app)

        w, h = win.get_default_size()
        self.assertEqual(w, 640)
        self.assertEqual(h, 780)

        # Trigger save
        win.set_default_size(700, 850)
        win._save_window_geometry()

        saved_w, saved_h, _ = config_mod.get_window_geometry()
        self.assertEqual(saved_w, 700)
        self.assertEqual(saved_h, 850)

        win.destroy()

    def test_connection_monitoring_and_unplug(self):
        """Test that unplugging headset updates UI status badge to Disconnected."""
        from unittest.mock import MagicMock
        app = Adw.Application(
            application_id="io.github.rzropenaud.test.monitor",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        app.register(None)
        win = RzrOpenAudWindow(application=app)

        # Simulate device connected
        mock_dev = MagicMock()
        mock_dev.is_connected.return_value = True
        win.device = mock_dev
        win._device_was_connected = True
        win.status_badge.set_label("Connected (0x1532:0x0529)")
        win.status_badge.add_css_class("success")

        # Verify polling maintains connected state
        res = win._poll_device_connection()
        self.assertTrue(res)
        self.assertEqual(win.status_badge.get_label(), "Connected (0x1532:0x0529)")

        # Simulate device unplug: is_connected returns False
        mock_dev.is_connected.return_value = False
        res = win._poll_device_connection()
        self.assertTrue(res)

        # Status badge must now say Disconnected
        self.assertEqual(win.status_badge.get_label(), "Disconnected")
        self.assertIsNone(win.device)
        self.assertFalse(win._device_was_connected)
        self.assertTrue(win.banner.get_revealed())

        win.destroy()

    def test_desktop_file_exists(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        desktop_path = os.path.join(root, "data", "rzropenaud.desktop")
        self.assertTrue(os.path.exists(desktop_path), "rzropenaud.desktop must exist in data/")

        with open(desktop_path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("Categories=Settings;HardwareSettings;", content)
        self.assertIn("Exec=", content)
        self.assertIn("Icon=audio-headset", content)


if __name__ == "__main__":
    unittest.main()
