# CarReverseCam (Raspberry Pi 3B)

Fast, ignition-power-cut-proof car reverse camera system for Raspberry Pi 3 Model B:
- **`carcam.c`** — Zero-dependency Linux framebuffer (`/dev/fb0`) + V4L2 (`YUYV` `mmap`) reverse camera viewer with rear-view horizontal mirroring, scaled green/yellow/red parking guidelines, and an automatic 30 FPS `--demo` fallback when no camera is connected.
- **`carcam.service`** — Early-boot `systemd` service for instant fullscreen display on HDMI.
- **`initramfs/`** — Self-provisioning SD-card + USB SSD + Read-Only Root + RAM `overlayfs` boot architecture (for fresh Raspberry Pi OS Lite builds).

---

## Quick Start (Works Right Now on Raspbian 9 Stretch or Raspberry Pi OS Lite)

```bash
make
sudo ./carcam --demo
```

Press `Ctrl+C` to exit. When a USB webcam or analog RCA-to-USB capture dongle is connected at `/dev/video0`, simply run:

```bash
sudo ./carcam
```

### Install & Auto-Start on Boot
```bash
sudo make install
sudo systemctl enable --now carcam
```

---

## Full Car Build (Fresh SD Card at Work — Raspberry Pi OS Lite 32-bit)

1. Flash **Raspberry Pi OS Lite (32-bit)** to a fresh SD card (configure SSH + hostname in Raspberry Pi Imager).
2. Clone this repo on the Pi, build & install `carcam`:
   ```bash
   make && sudo make install
   sudo systemctl enable carcam
   ```
3. Install the **SSD auto-provisioner + Read-Only Root + RAM `overlayfs`** initramfs:
   ```bash
   sudo ./initramfs/install-initramfs.sh
   sudo reboot
   ```
4. **Boot behavior:**
   - **Provisioned SSD (`LABEL=CARCAM_ROOT` + `/etc/carcam-ready`):** Boots directly from SSD in Read-Only + RAM `overlayfs` mode.
   - **Blank SSD or `LABEL=CARCAM_NEW`:** Shows a 5-second cancel countdown on HDMI, partitions & formats `ext4` (`CARCAM_ROOT`), clones the master SD card system, writes `/etc/carcam-ready`, and boots straight into the SSD.
   - **No SSD attached:** Falls back cleanly to the SD card in Read-Only + RAM `overlayfs` mode.
   - **Maintenance mode:** Append `carcam.rw=1` to `/boot/firmware/cmdline.txt` to boot read-write for updates.
