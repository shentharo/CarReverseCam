#!/usr/bin/env bash
# setup-pi3b-vito.sh — One-command installer for 2016 Mercedes Vito (W447) + Raspberry Pi 3B+
#
# Installs & configures:
#   1. Zero-dependency /dev/fb0 Reverse Camera (carcam)
#   2. niellun/FastCarPlay (Wireless Android Auto & CarPlay for Carlinkit CPC200-CCPA)
#   3. PipeWire + BlueZ Car Bluetooth A2DP Router + mpv 60GB SSD Sound Player + 5-band EQ
#   4. 2016 Vito W447 OBD-II Telemetry Daemon (python-obd for Vgate vLinker FS / iCar Pro)
#   5. Vito Head Unit Web/Touch UI service (http://localhost:8080)
#   6. 60 GB SSD Dual-Partition (14 GB RO OS + ~46 GB CARCAM_MEDIA) + RAM overlayfs initramfs
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Run as root: sudo $0" >&2
    exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_USER="${SUDO_USER:-pi}"

echo "=== [1/6] Installing dependencies for Pi 3B+ (FastCarPlay, PipeWire, BlueZ, mpv, OBD) ==="
apt-get update
apt-get install -y \
    build-essential git xxd \
    libsdl2-dev libsdl2-ttf-dev libavformat-dev libavcodec-dev libavutil-dev \
    libswscale-dev libusb-1.0-0-dev libssl-dev ffmpeg \
    pipewire pipewire-audio wireplumber pipewire-pulse bluez bluez-tools \
    mpv python3 python3-pip python3-serial \
    initramfs-tools

pip3 install --break-system-packages obd 2>/dev/null || pip3 install obd || true

echo "=== [2/6] Building native /dev/fb0 Reverse Camera (carcam) ==="
make -C "$REPO_DIR" clean all
install -m 0755 "$REPO_DIR/carcam" /usr/local/bin/carcam
install -m 0644 "$REPO_DIR/carcam.service" /etc/systemd/system/carcam.service

echo "=== [3/6] Building FastCarPlay (Android Auto & CarPlay for Carlinkit CPC200-CCPA) ==="
if [[ ! -f "$REPO_DIR/third_party/FastCarPlay/Makefile" ]]; then
    git -C "$REPO_DIR" submodule update --init --recursive
fi
make -C "$REPO_DIR/third_party/FastCarPlay" clean release
mkdir -p "$REPO_DIR/third_party/FastCarPlay/conf"
cp "$REPO_DIR/config/fastcarplay.vito.txt" "$REPO_DIR/third_party/FastCarPlay/conf/settings.txt"

# udev rules for Carlinkit CPC200-CCPA / CPC200-CCPM (1314:1520 & 1314:1521)
cat > /etc/udev/rules.d/50-carlinkit.rules <<'EOF'
SUBSYSTEMS=="usb", ATTRS{idVendor}=="1314", ATTRS{idProduct}=="1520", GROUP="plugdev", MODE="0660"
SUBSYSTEMS=="usb", ATTRS{idVendor}=="1314", ATTRS{idProduct}=="1521", GROUP="plugdev", MODE="0660"
EOF
usermod -aG plugdev,video,audio,bluetooth,dialout "$TARGET_USER" || true
udevadm control --reload-rules && udevadm trigger || true

echo "=== [4/6] Installing helper scripts (Reverse Cam toggle + 60GB SSD RW/RO toggle) ==="
cat > /usr/local/bin/vito-toggle-cam <<'EOF'
#!/bin/sh
curl -s -X POST http://127.0.0.1:8080/api/camera -H 'Content-Type: application/json' -d '{}' >/dev/null 2>&1 || true
EOF
chmod +x /usr/local/bin/vito-toggle-cam

cat > /usr/local/bin/vito-media-rw <<'EOF'
#!/bin/sh
# Remount the 60GB SSD music partition (/media/ssd) Read-Write for copying music, or 'ro' to lock
MODE="${1:-rw}"
sudo mount -o "remount,${MODE}" /media/ssd && echo "/media/ssd remounted ${MODE}"
EOF
chmod +x /usr/local/bin/vito-media-rw

echo "=== [5/6] Installing Vito Head Unit systemd service (http://0.0.0.0:8080) ==="
cat > /etc/systemd/system/vito-headunit.service <<EOF
[Unit]
Description=2016 Mercedes Vito (W447) Pi 3B+ Head Unit Server
After=network-online.target bluetooth.service sound.target
Wants=bluetooth.service

[Service]
Type=simple
User=${TARGET_USER}
WorkingDirectory=${REPO_DIR}
Environment=VITO_PORT=8080
ExecStart=/usr/bin/python3 ${REPO_DIR}/headunit/server.py
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now vito-headunit.service

echo "=== [6/6] Installing 60 GB SSD Dual-Partition + Read-Only RAM overlayfs initramfs ==="
"$REPO_DIR/initramfs/install-initramfs.sh"

echo ""
echo "================================================================="
echo " 2016 Mercedes Vito (W447) Pi 3B+ Head Unit Installed!"
echo " - Open UI: http://$(hostname -I | awk '{print $1}'):8080"
echo " - Pair Vito Bluetooth once: bluetoothctl -> scan on -> pair/trust"
echo " - Plug a blank 60 GB SSD & reboot to auto-provision OS + Music!"
echo "================================================================="
