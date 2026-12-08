#!/usr/bin/env bash
# Install CarReverseCam initramfs hooks & scripts on Raspberry Pi OS Lite (Bookworm/Trixie)
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Run as root: sudo $0" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

install -m 0755 "$SCRIPT_DIR/hooks/carcam-hook" /etc/initramfs-tools/hooks/carcam-hook
install -m 0755 "$SCRIPT_DIR/scripts/local-top/carcam-provision" /etc/initramfs-tools/scripts/local-top/carcam-provision
install -m 0755 "$SCRIPT_DIR/scripts/local-bottom/carcam-overlay" /etc/initramfs-tools/scripts/local-bottom/carcam-overlay

echo "Rebuilding initramfs for all installed kernels..."
update-initramfs -u -k all

echo "Done! Verify /boot/firmware/config.txt has 'auto_initramfs=1' (default on Pi OS Bookworm)."
echo "Tip: Add 'carcam.rw=1' to /boot/firmware/cmdline.txt whenever you want to boot read-write for updates."
