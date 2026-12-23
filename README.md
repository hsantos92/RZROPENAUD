# RZROPENAUD-IO

> [!WARNING]
> **Disclaimer — Testing Purposes Only:**
> This software is provided for testing and experimental purposes only. There is no guarantee that it will work out of the box with your specific hardware revision, firmware version, Linux distribution, or audio pipeline. However, it serves as a solid foundation and reference implementation for your own fork and customization.

> Linux CLI utility and native GNOME (GTK4/libadwaita) desktop application for the **Razer BlackShark V2** (Model **RZ04-0323**, USB **VID: 1532, PID: 0529**) designed for Arch Linux (GNOME / PipeWire).

`RZROPENAUD-IO` provides direct control over the hardware DSP inside the Razer USB Sound Card (microphone volume, zero-latency sidetone, and mic boost) and includes a **100% standalone built-in PipeWire + GStreamer DSP engine** (`rzropenaud-dsp`) for real-time 10-band headphone equalization, dynamic bass boost, vocal clarity, and microphone voice effects — **no third-party audio app (such as EasyEffects) required**.

---

## Features

- **100% Standalone PipeWire DSP Engine (`rzropenaud-dsp`):** Built-in headless background daemon using PipeWire's native `libpipewire-module-filter-chain` Smart Filter (targeting ONLY the Razer headset, leaving built-in speakers/HDMI untouched) and native GStreamer DSP for microphone effects — zero dependency on EasyEffects or third-party LV2 suites.
- **Hardware Sidetone (Mic Monitoring):** Configure zero-latency hardware sidetone level (`0` to `100%`) or toggle it on/off.
- **Microphone Volume & Boost:** Adjust mic input gain and hardware boost directly on the audio chip.
- **10-Band Equalizer & Direct DAC Bypass:** Apply built-in tuned presets (`game`, `movie`, `music`, `voice`, `esports`, `flat`, `bass-boost`), drag live nodes on the 10-band curve (31Hz to 16kHz), or toggle pure `24-BIT STEREO DAC` bypass.
- **Real-Time Voice Changer:** Built-in low-latency microphone voice effects (`deep`, `female`, `child`, `robotic`, `monster`, `radio`, `off`) with live Voice FX Sidetone monitoring (automatically muting hardware sidetone to 0% to prevent double feedback).
- **Razer Standard 90-Byte HID Protocol:** Full implementation of OpenRazer's 90-byte packet structure with dynamic XOR checksum calculation and status acknowledgement verification.
- **Direct DSP Memory Mapping:** High-fidelity register write fallback (Report ID `0x04`) reverse-engineered from Razer Synapse USB traffic captures.
- **GNOME Desktop Integration:** State changes automatically trigger native desktop notifications via `notify-send`.
- **Rootless Operation:** Includes `99-razer.rules` for `/dev/hidraw*` device node access without `sudo`.

---

## Arch Linux Setup & Installation

### 1. Install System Dependencies

On Arch Linux, install `python-hidapi` (for USB HID communication), `python-gobject`, `gtk4`, `libadwaita` (for the native GNOME GUI), `libnotify` (for desktop alerts), and standard PipeWire/GStreamer audio runtime libraries (`pipewire`, `wireplumber`, `gst-plugin-pipewire`, `gst-plugins-good`, `gst-plugins-bad`, `python-numpy`):

```bash
sudo pacman -S python-gobject gtk4 libadwaita python-hidapi libnotify pipewire wireplumber gst-plugin-pipewire gst-plugins-good gst-plugins-bad python-numpy
```

### 2. Configure Udev Rules (Rootless Access)

By default, Linux restricts access to `/dev/hidraw*` character devices to root (`0600`). Install the provided udev rule so your desktop user and audio group can interact with the headset without root privileges:

```bash
# Copy the udev rule to the system directory
sudo cp 99-razer.rules /etc/udev/rules.d/

# Reload udev rules and re-trigger permissions on connected devices
sudo udevadm control --reload-rules
sudo udevadm trigger

# Optionally restart the systemd udev daemon
sudo systemctl restart systemd-udevd.service
```

Verify that your user has access to the device node:
```bash
ls -la /dev/hidraw*
```
You should now see read/write permissions (`crw-rw-rw-` or group `audio`/`uaccess`).

### 3. Install RZROPENAUD-IO

You can install the utility in editable mode or into a Python virtual environment:

#### Option A: Pip install in local virtual environment (Recommended)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

#### Option B: Run directly via executable script
```bash
./bin/rzropenaud-io --help
```

### 4. Standalone Background DSP Service (`rzropenaud-dsp`)

`RZROPENAUD-IO` includes its own ultra-lightweight headless PipeWire DSP daemon (`rzropenaud-dsp`) so your 10-band EQ, Bass Boost, and Voice FX persist in the background even when the GUI window is closed. Install and enable it as a systemd user service with one command:

```bash
rzropenaud-io --install-dsp-service
```

Check status at any time:
```bash
systemctl --user status rzropenaud-dsp.service
```

> [!TIP]
> **Smart Filter Hotplug & Device Isolation:**
> The built-in playback DSP attaches via WirePlumber Smart Filters (`filter.smart = true`) exclusively to the `Razer USB Sound Card`. Built-in speakers and HDMI audio are never altered, and unplugging or re-plugging your headset seamlessly switches routing without requiring manual sound settings changes.

---
<img width="2050" height="2514" alt="Screenshot From 2026-10-30 00-45-44" src="https://github.com/user-attachments/assets/9168bf03-975f-48dd-8efe-ddc07b1de9cd" />

## Native GNOME GUI (GTK4 / Libadwaita)

`RZROPENAUD-IO` includes a modern native GNOME desktop interface built using `PyGObject` (GTK4) and `libadwaita`:

- **Audio Controls:** Hardware sidetone slider, microphone volume slider, hardware mic boost toggle, and 10-band equalizer preset dropdown.
- **Audio Enhancements:** Sliders for DSP bass boost and vocal clarity filters.
- **Voice Changer:** Dedicated card with master toggle switch, Voice FX Sidetone switch (to monitor altered voices in your headset), and 7 interactive push buttons with custom vector icons for instantly switching presets.
- **Preferences:** Persistent toggle for desktop alerts (disabled by default to avoid distracting popups; device connection and disconnection alerts are cleanly delivered).
- **Device Status & Hotplug Monitoring:** Real-time USB connection tracking that dynamically updates the connected badge and enables/disables controls when the headset is unplugged or re-plugged.
- **Window Geometry Persistence:** Automatically remembers and restores window dimensions and maximized state across restarts.
- **In-Window Alert Banners:** Helpful permission notifications and retry buttons if udev permissions are missing.

### Launching the GUI
```bash
# Launch directly from the repository
./bin/rzropenaud-gui

# Or if installed via pip:
rzropenaud-gui
```

### Install to GNOME App Grid (.desktop file)
To make the application appear in your GNOME application grid under **Settings > Hardware**:
```bash
mkdir -p ~/.local/share/applications
cp data/rzropenaud.desktop ~/.local/share/applications/
update-desktop-database ~/.local/share/applications/
```

---

## Usage & CLI Reference

```
usage: rzropenaud-io [-h] [--mic-volume 0-100] [--sidetone 0-100] [--eq PRESET|BANDS]
                     [--mic-boost {on,off}] [--bass-boost 0-100] [--voice-clarity 0-100]
                     [--voice-fx PRESET] [--voice-sidetone {on,off}] [--list-voice-fx]
                     [--set-serial SERIAL] [--clear-serial]
                     [-s] [--notify | --no-notify] [--direct] [-v]
```

### Examples

#### Real-Time Microphone Voice Changer & Sidetone Monitoring
```bash
# List available voice presets
rzropenaud-io --list-voice-fx

# Apply voice effects (real-time via Standalone PipeWire DSP)
rzropenaud-io --voice-fx child
rzropenaud-io --voice-fx robotic
rzropenaud-io --voice-fx monster

# Listen to the transformed voice in your headset (real-time software sidetone)
rzropenaud-io --voice-sidetone on

# Turn off headset monitoring of effects
rzropenaud-io --voice-sidetone off

# Disable voice effects (clean passthrough)
rzropenaud-io --voice-fx off
```

#### Query Device Information & Status
```bash
rzropenaud-io --status
```
Outputs:
```text
==================================================
           RZROPENAUD-IO DEVICE STATUS            
==================================================
Device:           Razer BlackShark V2 (RZ04-0323)
USB ID:           0x1532:0x0529
Interface:        3
Firmware:         v0.11
Serial Number:    00000000 (Hardware Dongle Default)
==================================================
```

#### Configure Physical Headset Serial Number
The BlackShark V2 connects to the USB Sound Card dongle via an analog 3.5mm TRRS jack; its physical serial number is printed on a sticker underneath the left ear cushion. You can save your physical headset serial number persistently:

```bash
# Save headset serial number
rzropenaud-io --set-serial PM2047H1234567

# Check status again
rzropenaud-io --status

# Clear and restore hardware dongle default (00000000)
rzropenaud-io --clear-serial
```

*(Note: You can also click the ✎ Edit button next to the Serial Number row in the GNOME GUI to view, set, or reset your headset's serial number.)*

#### Adjust Hardware Sidetone (Mic Monitoring)
```bash
# Set sidetone volume to 50%
rzropenaud-io --sidetone 50

# Turn off sidetone
rzropenaud-io --sidetone 0
```

#### Set Microphone Volume
```bash
# Set mic volume to 85%
rzropenaud-io --mic-volume 85
```

#### Set 10-Band Equalizer Preset
```bash
# Apply gaming EQ preset
rzropenaud-io --eq game

# Apply flat EQ preset
rzropenaud-io --eq flat

# Apply custom 10-band gains in dB (31Hz, 63Hz, 125Hz, 250Hz, 500Hz, 1kHz, 2kHz, 4kHz, 8kHz, 16kHz)
rzropenaud-io --eq "3,4,2,0,0,1,3,4,3,2"
```

Available presets: `flat`, `game`, `movie`, `music`, `voice`, `esports`, `bass-boost`.

#### Toggle Microphone Boost
```bash
rzropenaud-io --mic-boost on
rzropenaud-io --mic-boost off
```

#### Quiet Mode (Suppress GNOME Notifications)
```bash
rzropenaud-io --sidetone 60 --no-notify
```

#### Debug & Verbose Protocol Inspection
```bash
rzropenaud-io --sidetone 50 --verbose
```

---

## Protocol Specification

### Razer 90-Byte Binary Report

RZROPENAUD-IO constructs packets following the OpenRazer standard 90-byte structure:

| Offset | Field | Type | Description |
|:---|:---|:---|:---|
| `0` | Status | `uint8` | `0x00` (Request / New Command) |
| `1` | Transaction ID | `uint8` | `0x1F` / `0xFF` |
| `2-3` | Remaining Packets | `uint16` (BE) | `0x0000` |
| `4` | Protocol Type | `uint8` | `0x00` |
| `5` | Data Size | `uint8` | Length of parameter payload |
| `6` | Command Class | `uint8` | `0x00` (System) or `0x08` (Audio) |
| `7` | Command ID | `uint8` | Sub-command identifier |
| `8-87` | Arguments | `uint8[80]` | Command payload data |
| `88` | Checksum (CRC) | `uint8` | XOR of bytes `2` through `87` inclusive |
| `89` | Reserved | `uint8` | `0x00` |

### Status Acknowledgement Codes

When reading the response packet:
- `0x01` (`RAZER_CMD_BUSY`): Retries with short backoff.
- `0x02` (`RAZER_CMD_SUCCESSFUL`): Acknowledged and executed by device.
- `0x03` (`RAZER_CMD_FAILURE`): Command rejected.
- `0x04` (`RAZER_CMD_TIMEOUT`): Device timed out.
- `0x05` (`RAZER_CMD_NOT_SUPPORTED`): Command not supported by current firmware.

---

## License

GPL-2.0-or-later. Compatible with OpenRazer and Linux kernel licensing.
