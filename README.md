# CarReverseCam — 2016 Mercedes Vito (W447) + Raspberry Pi 3B+ Head Unit

Complete, ignition-power-cut-proof **Raspberry Pi 3B+ infotainment & reverse camera system** tailored for a **2016 Mercedes-Benz Vito (W447)** with a **60 GB SSD**, **Pixel 11**, and **Vgate OBD-II**.

## Features
- **Wireless Android Auto & CarPlay (`third_party/FastCarPlay`):** Hardware-decoded H.264 receiver for Carlinkit `CPC200-CCPA` — projects Google Maps, Waze, Calls, and your Pixel 11's 5G internet/GPS onto the HDMI touchscreen (`config/fastcarplay.vito.txt`).
- **Dual-Source Car Bluetooth Sound Player (`headunit/audio_bt.py`):**
  - Routes all audio to your **2016 Vito's car Bluetooth stereo (A2DP sink)** via PipeWire + BlueZ.
  - 1-tap switching between **Pixel 11 (Phone)** and your **60 GB SSD local music drive (`/media/ssd/Music` — MP3/FLAC/OGG/WAV/M4A/Opus)**.
  - Live **5-Band Graphic Equalizer** (with *Vito Van Acoustic*, *Bass Boost*, *Voice/Nav*, *Flat* presets) + automatic **Navigation Voice Ducking** (-12 dB music fade).
- **2016 Mercedes Vito (W447) OBD-II Gauges & Fault Codes (`headunit/obd_vito.py`):**
  - Auto-connects to **Vgate vLinker FS USB** (`/dev/ttyUSB0`) or **Vgate iCar Pro / vLinker MC+ Bluetooth** (`/dev/rfcomm0`).
  - Live Speed, RPM, Coolant Temp, Battery/Alternator Voltage, Engine Load, Boost/MAP, Fuel Level, and DTC scan/clear.
- **Instant `/dev/fb0` Reverse Camera (`carcam.c`):** Zero-dependency V4L2 capture with rear-view mirror, parking guidelines, optional GPIO reverse-gear trigger (`VITO_REVERSE_GPIO=17`), and `--demo` fallback.
- **60 GB SSD Dual-Partition Auto-Provisioner + RAM `overlayfs` (`initramfs/`):**
  - **`/dev/sda1` (`CARCAM_ROOT`, 14 GB, `ext4`):** Auto-cloned from SD card on first boot, mounted **Read-Only + 128 MB RAM `overlayfs`** (100% immune to abrupt car power cuts).
  - **`/dev/sda2` (`CARCAM_MEDIA`, ~46 GB, `ext4`):** Dedicated music library auto-mounted **Read-Only** at `/media/ssd` while driving (`vito-media-rw` / UI button unlocks RW when adding tracks).

---

## Quick Test Over SSH Right Now (Works on Stretch OR Bookworm/Trixie)

```bash
git clone --recursive https://github.com/shentharo/CarReverseCam.git
cd CarReverseCam

# 1. Test the Head Unit UI + OBD-II simulator + Dual-Source Audio Server:
python3 headunit/server.py
# Open http://10.0.0.144:8080 from your PC or Pixel 11 browser!

# 2. Test the native /dev/fb0 Reverse Camera on HDMI:
make && sudo ./carcam --demo
```

---

## Full Car Install (Fresh SD Card — Raspberry Pi OS 64-bit Bookworm / Trixie)

```bash
git clone --recursive https://github.com/shentharo/CarReverseCam.git
cd CarReverseCam
sudo ./setup-pi3b-vito.sh
```

Then plug in a blank (or `CARCAM_NEW`-labeled) **60 GB SSD** and `sudo reboot`:
- The Pi auto-partitions the 60 GB SSD into **14 GB OS (`CARCAM_ROOT`)** + **~46 GB Music (`CARCAM_MEDIA`)**, clones itself from the SD card, and boots Read-Only + RAM overlay automatically.
- To copy music onto the 60 GB SSD over SSH:
  ```bash
  vito-media-rw rw
  # copy MP3/FLAC files into /media/ssd/Music/
  vito-media-rw ro
  ```
