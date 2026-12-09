#!/usr/bin/env python3
"""
headunit/server.py — Unified 2016 Mercedes Vito (W447) + Raspberry Pi 3B+ Head Unit Server

Zero external Python web framework dependencies (uses stdlib ThreadingHTTPServer)
so it boots fast and runs lightly on a 1 GB Raspberry Pi 3B+.

Integrates:
  - FastCarPlay (Wireless/Wired Android Auto & CarPlay via Carlinkit CPC200-CCPA)
  - Dual-Source Car Bluetooth Audio (Pixel 11 Phone OR 60 GB SSD Local Library + 5-band EQ)
  - 2016 Mercedes Vito W447 OBD-II Live Gauges & Fault Codes (Vgate vLinker FS / iCar Pro)
  - Instant Reverse Camera (/dev/fb0 carcam + optional GPIO reverse-gear trigger)
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
UI_DIR = ROOT_DIR / "ui"
FASTCARPLAY_BIN = ROOT_DIR / "third_party" / "FastCarPlay" / "out" / "app"
FASTCARPLAY_CFG = ROOT_DIR / "config" / "fastcarplay.vito.txt"
CARCAM_BIN = Path("/usr/local/bin/carcam") if Path("/usr/local/bin/carcam").exists() else ROOT_DIR / "carcam"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_bt import AudioBluetoothManager  # noqa: E402
from obd_vito import VitoOBDReader          # noqa: E402


class SystemController:
    def __init__(self) -> None:
        self.audio = AudioBluetoothManager()
        self.obd = VitoOBDReader()
        self.obd.start()

        self._cam_proc: Optional[subprocess.Popen] = None
        self._aa_proc: Optional[subprocess.Popen] = None
        self.reverse_active: bool = False
        self.aa_running: bool = False
        self.night_mode: bool = True
        self.settings: Dict[str, Any] = {
            "theme": "cyan",
            "scanlines": True,
            "brightness": 90,
            "aa_resolution": "720p",
            "aa_dpi": 140,
            "aa_mic": "phone",
            "aa_lhd": True,
            "aa_audio_fade": 25,
            "reverse_gpio": int(os.environ.get("VITO_REVERSE_GPIO", "17") or "17"),
            "obd_mode": "auto",
            "night_vision": False,
        }
        self.lock = threading.RLock()

        # Optional GPIO reverse-gear polling thread (e.g. VITO_REVERSE_GPIO=17)
        self.reverse_gpio = os.environ.get("VITO_REVERSE_GPIO", "").strip()
        if self.reverse_gpio.isdigit():
            threading.Thread(target=self._gpio_reverse_loop, daemon=True).start()

    def _gpio_reverse_loop(self) -> None:
        pin = self.reverse_gpio
        val_path = Path(f"/sys/class/gpio/gpio{pin}/value")
        try:
            if not val_path.exists():
                Path("/sys/class/gpio/export").write_text(pin)
                time.sleep(0.2)
                Path(f"/sys/class/gpio/gpio{pin}/direction").write_text("in")
        except Exception:
            return

        last_state = False
        while True:
            try:
                active = val_path.read_text().strip() == "1"
                if active != last_state:
                    last_state = active
                    self.set_reverse_camera(active)
            except Exception:
                pass
            time.sleep(0.12)

    def set_reverse_camera(self, enable: bool) -> Dict[str, Any]:
        with self.lock:
            self.reverse_active = enable
            if enable:
                if self._cam_proc is None or self._cam_proc.poll() is not None:
                    if CARCAM_BIN.exists() and Path("/dev/fb0").exists():
                        try:
                            self._cam_proc = subprocess.Popen(
                                [str(CARCAM_BIN), "--fb", "/dev/fb0", "--device", "/dev/video0"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                        except Exception:
                            self._cam_proc = None
            else:
                if self._cam_proc and self._cam_proc.poll() is None:
                    self._cam_proc.terminate()
                    try:
                        self._cam_proc.wait(timeout=1.0)
                    except Exception:
                        self._cam_proc.kill()
                self._cam_proc = None
        return self.get_full_state()

    def set_android_auto(self, enable: bool) -> Dict[str, Any]:
        with self.lock:
            if enable:
                if self._aa_proc is None or self._aa_proc.poll() is not None:
                    if FASTCARPLAY_BIN.exists() and FASTCARPLAY_CFG.exists():
                        try:
                            self._aa_proc = subprocess.Popen(
                                [str(FASTCARPLAY_BIN), str(FASTCARPLAY_CFG)],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                            self.aa_running = True
                        except Exception:
                            self.aa_running = False
                    else:
                        # Record logical state on bench even if FastCarPlay isn't compiled yet
                        self.aa_running = True
            else:
                if self._aa_proc and self._aa_proc.poll() is None:
                    self._aa_proc.terminate()
                    try:
                        self._aa_proc.wait(timeout=1.5)
                    except Exception:
                        self._aa_proc.kill()
                self._aa_proc = None
                self.aa_running = False
        return self.get_full_state()

    def toggle_night_mode(self, night: bool) -> Dict[str, Any]:
        with self.lock:
            self.night_mode = night
        # Forward day/night toggle to FastCarPlay named pipe (Z=122 night, X=120 day)
        self.audio._send_fastcarplay_key(122 if night else 120)
        return self.get_full_state()

    def remount_ssd_media(self, rw: bool) -> Dict[str, Any]:
        if Path("/media/ssd").is_mount():
            mode = "remount,rw" if rw else "remount,ro"
            subprocess.run(["mount", "-o", mode, "/media/ssd"], capture_output=True)
        return self.get_full_state()

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            for k, v in patch.items():
                if k in self.settings:
                    self.settings[k] = v
        return self.get_full_state()

    def get_full_state(self) -> Dict[str, Any]:
        with self.lock:
            aa_live = self.aa_running and (self._aa_proc is None or self._aa_proc.poll() is None)
            return {
                "vehicle": "2016 Mercedes-Benz Vito (W447)",
                "hardware": "Raspberry Pi 3B+ · 60GB SSD · RO+RAM",
                "reverse_active": self.reverse_active,
                "android_auto": {
                    "running": aa_live,
                    "binary_ready": FASTCARPLAY_BIN.exists(),
                    "config_path": str(FASTCARPLAY_CFG),
                },
                "night_mode": self.night_mode,
                "settings": dict(self.settings),
                "audio": self.audio.get_state(),
                "obd": self.obd.get_state(),
            }

    def shutdown(self) -> None:
        self.set_reverse_camera(False)
        self.set_android_auto(False)
        self.audio._stop_mpv()
        self.obd.stop()


def make_handler(ctrl: SystemController):
    class VitoHeadUnitHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(UI_DIR), **kwargs)

        def log_message(self, format: str, *args) -> None:
            pass

        def _send_json(self, data: Any, status: int = 200) -> None:
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/state":
                self._send_json(ctrl.get_full_state())
            elif path == "/api/obd/dtcs":
                self._send_json({"dtcs": ctrl.obd.read_dtcs()})
            elif path == "/api/audio/rescan":
                ctrl.audio.rescan_library()
                self._send_json(ctrl.get_full_state())
            else:
                super().do_GET()

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self._read_json()

            if path == "/api/audio/source":
                ctrl.audio.set_source(str(body.get("source", "ssd")))
            elif path == "/api/audio/play":
                if "index" in body:
                    ctrl.audio.play_track(int(body["index"]))
                else:
                    ctrl.audio.toggle_play()
            elif path == "/api/audio/next":
                ctrl.audio.next_track()
            elif path == "/api/audio/prev":
                ctrl.audio.prev_track()
            elif path == "/api/audio/volume":
                ctrl.audio.set_volume(body.get("music"), body.get("nav"))
            elif path == "/api/audio/eq":
                ctrl.audio.set_eq(body.get("preset"), body.get("bands"))
            elif path == "/api/audio/duck":
                ctrl.audio.trigger_nav_duck(float(body.get("duration", 3.2)))
            elif path == "/api/audio/shuffle":
                ctrl.audio.shuffle = bool(body.get("shuffle", not ctrl.audio.shuffle))
            elif path == "/api/bt/connect":
                ctrl.audio.connect_car_bluetooth(body.get("mac"))
            elif path == "/api/camera":
                ctrl.set_reverse_camera(bool(body.get("active", not ctrl.reverse_active)))
            elif path == "/api/android-auto":
                ctrl.set_android_auto(bool(body.get("active", not ctrl.aa_running)))
            elif path == "/api/night-mode":
                ctrl.toggle_night_mode(bool(body.get("night", not ctrl.night_mode)))
            elif path == "/api/obd/clear-dtcs":
                ctrl.obd.clear_dtcs()
            elif path == "/api/ssd/mode":
                ctrl.remount_ssd_media(bool(body.get("rw", False)))
            elif path == "/api/settings":
                ctrl.update_settings(body)
            else:
                self._send_json({"error": "unknown endpoint"}, status=404)
                return

            self._send_json(ctrl.get_full_state())

    return VitoHeadUnitHandler


def main() -> None:
    host = os.environ.get("VITO_HOST", "0.0.0.0")
    port = int(os.environ.get("VITO_PORT", "8080"))
    ctrl = SystemController()
    server = ThreadingHTTPServer((host, port), make_handler(ctrl))

    def _stop(_sig, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    print(f"[VitoHeadUnit] Serving UI & API on http://{host}:{port} (UI: {UI_DIR})", flush=True)
    try:
        server.serve_forever()
    finally:
        ctrl.shutdown()


if __name__ == "__main__":
    main()
