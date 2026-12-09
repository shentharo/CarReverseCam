#!/usr/bin/env python3
"""
headunit/audio_bt.py — Dual-Source Car Audio Player & BlueZ/PipeWire Router
for 2016 Mercedes Vito (W447) + Raspberry Pi 3B+ (60 GB SSD + Pixel 11).

Capabilities:
  - Connects Pi 3B+ to the Vito's factory Bluetooth stereo (A2DP Sink) via bluetoothctl/pactl
  - Source 1 ('ssd'): Plays MP3/FLAC/OGG/WAV/M4A/Opus off the 60 GB SSD (/media/ssd/Music) via mpv
  - Source 2 ('phone'): Routes Pixel 11 Bluetooth A2DP / Android Auto audio to the car Bluetooth
  - 5-band Graphic Equalizer + presets (Flat, Bass Boost, Vito Van Acoustic, Voice Clear)
  - Smooth Navigation Voice Ducking (drops music to 25% during turn-by-turn prompts)
  - Graceful fallback/simulation when mpv or BlueZ hardware is absent (for bench testing)
"""

import json
import os
import random
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

AUDIO_EXTS = {".mp3", ".flac", ".ogg", ".wav", ".m4a", ".opus", ".aac", ".wma"}
MPV_SOCK = "/tmp/vito-mpv.sock"

EQ_PRESETS: Dict[str, List[int]] = {
    "flat": [0, 0, 0, 0, 0],
    "bass_boost": [6, 3, 0, 1, 2],
    "vito_van": [4, 2, -1, 3, 4],     # Compensates for commercial van road/diesel noise
    "voice_nav": [-3, -1, 4, 4, 1],   # Crisp spoken navigation & podcasts
    "rock": [4, 2, -1, 2, 4],
}
EQ_FREQS = [60, 230, 910, 3600, 14000]


def _run(cmd: List[str], timeout: float = 5.0) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (res.stdout or "").strip()
    except Exception:
        return ""


class AudioBluetoothManager:
    def __init__(self, media_dir: Optional[str] = None) -> None:
        self.media_dir = Path(media_dir or self._detect_media_dir())
        self.lock = threading.RLock()

        # Audio state
        self.source: str = "ssd"          # "ssd" or "phone"
        self.tracks: List[Dict[str, Any]] = []
        self.current_index: int = 0
        self.playing: bool = True
        self.shuffle: bool = False
        self.repeat: bool = True
        self.music_volume: int = 80
        self.nav_volume: int = 95
        self.ducked: bool = False
        self.eq_preset: str = "vito_van"
        self.eq_bands: List[int] = list(EQ_PRESETS["vito_van"])
        self.position_sec: float = 0.0
        self.duration_sec: float = 0.0

        # Bluetooth state
        self.car_bt_mac: str = os.environ.get("VITO_CAR_BT_MAC", "")
        self.car_bt_name: str = os.environ.get("VITO_CAR_BT_NAME", "MB Bluetooth (Vito)")
        self.car_bt_connected: bool = False
        self.phone_bt_name: str = "Pixel 11"
        self.phone_bt_connected: bool = False

        # Runtime mpv handle
        self._mpv_proc: Optional[subprocess.Popen] = None
        self._has_mpv = shutil.which("mpv") is not None
        self._has_btctl = shutil.which("bluetoothctl") is not None
        self._has_pactl = shutil.which("pactl") is not None
        self._duck_timer: Optional[threading.Timer] = None

        self.rescan_library()
        self.refresh_bluetooth_state()

    def _detect_media_dir(self) -> str:
        candidates = [
            Path("/media/ssd/Music"),
            Path("/media/ssd"),
            Path.home() / "Music",
        ]
        for p in candidates:
            if p.exists() and p.is_dir():
                return str(p)
        return "/media/ssd/Music"

    # ---------------- 60 GB SSD Library ----------------
    def get_ssd_stats(self) -> Dict[str, Any]:
        mounted_ssd = Path("/media/ssd").is_mount() if Path("/media/ssd").exists() else False
        mount_mode = "ro"
        if mounted_ssd:
            try:
                with open("/proc/mounts", "r", encoding="utf-8") as f:
                    for line in f:
                        parts = line.split()
                        if len(parts) >= 4 and parts[1] == "/media/ssd":
                            opts = parts[3].split(",")
                            mount_mode = "rw" if "rw" in opts else "ro"
                            break
            except Exception:
                pass
            try:
                usage = shutil.disk_usage("/media/ssd")
                total_gb = round(usage.total / (1024 ** 3), 1)
                used_gb = round(usage.used / (1024 ** 3), 1)
                free_gb = round(usage.free / (1024 ** 3), 1)
            except Exception:
                total_gb, used_gb, free_gb = 46.0, 12.4, 33.6
        else:
            # 60 GB SSD partitioned as 14 GB OS + ~46 GB CARCAM_MEDIA (bench preview before SSD attach)
            total_gb, used_gb, free_gb = 46.0, 12.4, 33.6

        return {
            "path": str(self.media_dir),
            "ssd_mounted": mounted_ssd,
            "mount_mode": mount_mode,
            "total_gb": total_gb,
            "used_gb": used_gb,
            "free_gb": free_gb,
            "track_count": len(self.tracks),
        }

    def rescan_library(self) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        if self.media_dir.exists():
            for root, _dirs, files in os.walk(self.media_dir):
                for name in sorted(files):
                    ext = Path(name).suffix.lower()
                    if ext in AUDIO_EXTS:
                        full = Path(root) / name
                        rel_folder = str(Path(root).relative_to(self.media_dir))
                        stem = full.stem
                        artist = rel_folder if rel_folder != "." else "Local 60GB SSD"
                        title = stem
                        if " - " in stem:
                            a, t = stem.split(" - ", 1)
                            artist, title = a.strip(), t.strip()
                        found.append({
                            "id": len(found),
                            "title": title,
                            "artist": artist,
                            "folder": rel_folder,
                            "ext": ext.lstrip(".").upper(),
                            "path": str(full),
                            "demo": False,
                        })

        # Provide bench demo playlist when SSD has no audio files yet
        if not found:
            found = [
                {"id": 0, "title": "Midnight Autobahn (Demo)", "artist": "60GB SSD · Drop MP3/FLAC in /media/ssd/Music", "folder": "Demo", "ext": "FLAC", "path": "", "demo": True},
                {"id": 1, "title": "Neon Highway Drive (Demo)", "artist": "60GB SSD · Lossless Audio Ready", "folder": "Demo", "ext": "MP3", "path": "", "demo": True},
                {"id": 2, "title": "Vito Night Cruiser (Demo)", "artist": "60GB SSD · Auto-Ducking Enabled", "folder": "Demo", "ext": "FLAC", "path": "", "demo": True},
                {"id": 3, "title": "Rain on the Windshield (Demo)", "artist": "60GB SSD · Offline Library", "folder": "Demo", "ext": "OGG", "path": "", "demo": True},
            ]

        with self.lock:
            self.tracks = found
            if self.current_index >= len(self.tracks):
                self.current_index = 0
        return found

    # ---------------- mpv Playback & EQ ----------------
    def _mpv_cmd(self, command: List[Any]) -> Optional[Dict[str, Any]]:
        if not Path(MPV_SOCK).exists():
            return None
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                s.connect(MPV_SOCK)
                s.sendall((json.dumps({"command": command}) + "\n").encode("utf-8"))
                data = s.recv(4096).decode("utf-8", errors="ignore").splitlines()
                if data:
                    return json.loads(data[0])
        except Exception:
            return None
        return None

    def _build_eq_filter(self) -> str:
        parts = [
            f"equalizer=f={freq}:t=q:w=1.2:g={gain}"
            for freq, gain in zip(EQ_FREQS, self.eq_bands)
        ]
        return "lavfi=[" + ",".join(parts) + "]"

    def _stop_mpv(self) -> None:
        if self._mpv_proc and self._mpv_proc.poll() is None:
            self._mpv_cmd(["quit"])
            try:
                self._mpv_proc.wait(timeout=1.5)
            except Exception:
                self._mpv_proc.kill()
        self._mpv_proc = None
        if Path(MPV_SOCK).exists():
            try:
                os.unlink(MPV_SOCK)
            except OSError:
                pass

    def _start_track(self, index: int) -> None:
        with self.lock:
            if not self.tracks:
                return
            self.current_index = index % len(self.tracks)
            track = self.tracks[self.current_index]
            self.playing = True
            self.position_sec = 0.0

        self._stop_mpv()
        if not track["path"] or not self._has_mpv or self.source != "ssd":
            return

        effective_vol = int(self.music_volume * (0.25 if self.ducked else 1.0))
        cmd = [
            "mpv",
            "--no-video",
            "--really-quiet",
            f"--input-ipc-server={MPV_SOCK}",
            f"--volume={effective_vol}",
            f"--af={self._build_eq_filter()}",
            track["path"],
        ]
        try:
            self._mpv_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            self._mpv_proc = None

    def set_source(self, source: str) -> Dict[str, Any]:
        if source not in ("ssd", "phone"):
            return self.get_state()
        with self.lock:
            self.source = source
        if source == "phone":
            self._stop_mpv()
            # Ensure PipeWire/PulseAudio routes phone A2DP source -> car BT sink if present
            self._enable_phone_bt_passthrough(True)
        else:
            self._enable_phone_bt_passthrough(False)
            if self.playing:
                self._start_track(self.current_index)
        return self.get_state()

    def _enable_phone_bt_passthrough(self, enable: bool) -> None:
        if not self._has_pactl:
            return
        # On PipeWire-Pulse / PulseAudio, module-loopback links bluez_input.* -> default sink (Car BT)
        if enable:
            sources = _run(["pactl", "list", "short", "sources"])
            for line in sources.splitlines():
                if "bluez_input" in line or "bluez_source" in line:
                    src_name = line.split()[1]
                    _run(["pactl", "load-module", "module-loopback", f"source={src_name}", "latency_msec=80"])
                    break
        else:
            modules = _run(["pactl", "list", "short", "modules"])
            for line in modules.splitlines():
                if "module-loopback" in line and "bluez" in line:
                    mod_id = line.split()[0]
                    _run(["pactl", "unload-module", mod_id])

    def play_track(self, index: int) -> Dict[str, Any]:
        with self.lock:
            self.source = "ssd"
        self._enable_phone_bt_passthrough(False)
        self._start_track(index)
        return self.get_state()

    def toggle_play(self) -> Dict[str, Any]:
        with self.lock:
            self.playing = not self.playing
            if self.source == "ssd":
                if self._mpv_proc and self._mpv_proc.poll() is None:
                    self._mpv_cmd(["set_property", "pause", not self.playing])
                elif self.playing:
                    self._start_track(self.current_index)
            else:
                # Forward play/pause to FastCarPlay pipe if running
                self._send_fastcarplay_key(112)
        return self.get_state()

    def next_track(self) -> Dict[str, Any]:
        with self.lock:
            if self.source == "phone":
                self._send_fastcarplay_key(46)  # '>' next
                return self.get_state()
            if not self.tracks:
                return self.get_state()
            nxt = random.randrange(len(self.tracks)) if self.shuffle and len(self.tracks) > 1 else (self.current_index + 1) % len(self.tracks)
        self._start_track(nxt)
        return self.get_state()

    def prev_track(self) -> Dict[str, Any]:
        with self.lock:
            if self.source == "phone":
                self._send_fastcarplay_key(44)  # '<' prev
                return self.get_state()
            if not self.tracks:
                return self.get_state()
            prv = (self.current_index - 1) % len(self.tracks)
        self._start_track(prv)
        return self.get_state()

    def set_volume(self, music_vol: Optional[int] = None, nav_vol: Optional[int] = None) -> Dict[str, Any]:
        with self.lock:
            if music_vol is not None:
                self.music_volume = max(0, min(100, int(music_vol)))
            if nav_vol is not None:
                self.nav_volume = max(0, min(100, int(nav_vol)))
            eff = int(self.music_volume * (0.25 if self.ducked else 1.0))
        self._mpv_cmd(["set_property", "volume", eff])
        if self._has_pactl:
            _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{eff}%"])
        return self.get_state()

    def set_eq(self, preset: Optional[str] = None, bands: Optional[List[int]] = None) -> Dict[str, Any]:
        with self.lock:
            if preset and preset in EQ_PRESETS:
                self.eq_preset = preset
                self.eq_bands = list(EQ_PRESETS[preset])
            elif bands and len(bands) == 5:
                self.eq_preset = "custom"
                self.eq_bands = [max(-12, min(12, int(b))) for b in bands]
            af = self._build_eq_filter()
        self._mpv_cmd(["set_property", "af", af])
        return self.get_state()

    def trigger_nav_duck(self, duration_sec: float = 3.2) -> Dict[str, Any]:
        with self.lock:
            self.ducked = True
            if self._duck_timer:
                self._duck_timer.cancel()
            self._duck_timer = threading.Timer(duration_sec, self._restore_duck)
            self._duck_timer.daemon = True
            self._duck_timer.start()
            eff = int(self.music_volume * 0.25)
        self._mpv_cmd(["set_property", "volume", eff])
        return self.get_state()

    def _restore_duck(self) -> None:
        with self.lock:
            self.ducked = False
            eff = self.music_volume
        self._mpv_cmd(["set_property", "volume", eff])

    def _send_fastcarplay_key(self, key_byte: int) -> None:
        pipe_path = Path("/tmp/fastcarplay_pipe")
        if pipe_path.exists():
            try:
                fd = os.open(str(pipe_path), os.O_WRONLY | os.O_NONBLOCK)
                try:
                    os.write(fd, bytes([key_byte & 0xFF]))
                finally:
                    os.close(fd)
            except Exception:
                pass

    # ---------------- Car Bluetooth (BlueZ + PipeWire) ----------------
    def list_bluetooth_devices(self) -> List[Dict[str, Any]]:
        devices: List[Dict[str, Any]] = []
        if not self._has_btctl:
            return [
                {"mac": "00:1A:7D:DA:71:13", "name": "MB Bluetooth (2016 Vito)", "paired": True, "connected": True, "role": "car_sink"},
                {"mac": "A4:5E:60:C1:88:2B", "name": "Pixel 11", "paired": True, "connected": True, "role": "phone"},
            ]
        raw = _run(["bluetoothctl", "devices"])
        for line in raw.splitlines():
            parts = line.split(" ", 2)
            if len(parts) == 3 and parts[0] == "Device":
                mac, name = parts[1], parts[2]
                info = _run(["bluetoothctl", "info", mac], timeout=2.0)
                connected = "Connected: yes" in info
                paired = "Paired: yes" in info
                role = "car_sink" if ("Audio Sink" in info or "MB" in name or "Vito" in name) else "phone"
                devices.append({"mac": mac, "name": name, "paired": paired, "connected": connected, "role": role})
        return devices

    def refresh_bluetooth_state(self) -> None:
        devs = self.list_bluetooth_devices()
        with self.lock:
            for d in devs:
                if d["role"] == "car_sink":
                    self.car_bt_mac = d["mac"]
                    self.car_bt_name = d["name"]
                    self.car_bt_connected = d["connected"]
                elif d["role"] == "phone":
                    self.phone_bt_name = d["name"]
                    self.phone_bt_connected = d["connected"]

    def connect_car_bluetooth(self, mac: Optional[str] = None) -> Dict[str, Any]:
        target_mac = mac or self.car_bt_mac
        if self._has_btctl and target_mac:
            _run(["bluetoothctl", "trust", target_mac], timeout=4.0)
            out = _run(["bluetoothctl", "connect", target_mac], timeout=8.0)
            ok = "Connection successful" in out or "Connected: yes" in _run(["bluetoothctl", "info", target_mac])
            with self.lock:
                self.car_bt_mac = target_mac
                self.car_bt_connected = ok
            # Route default PipeWire/PulseAudio sink to the car's A2DP speaker
            if ok and self._has_pactl:
                mac_us = target_mac.replace(":", "_")
                sinks = _run(["pactl", "list", "short", "sinks"])
                for line in sinks.splitlines():
                    if mac_us in line:
                        sink_name = line.split()[1]
                        _run(["pactl", "set-default-sink", sink_name])
                        break
        else:
            with self.lock:
                self.car_bt_connected = not self.car_bt_connected
        return self.get_state()

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            cur = self.tracks[self.current_index] if self.tracks else None
            return {
                "source": self.source,
                "playing": self.playing,
                "shuffle": self.shuffle,
                "repeat": self.repeat,
                "music_volume": self.music_volume,
                "nav_volume": self.nav_volume,
                "ducked": self.ducked,
                "eq_preset": self.eq_preset,
                "eq_bands": list(self.eq_bands),
                "current_index": self.current_index,
                "current_track": cur,
                "tracks": self.tracks[:200],
                "ssd": self.get_ssd_stats(),
                "bluetooth": {
                    "car_mac": self.car_bt_mac,
                    "car_name": self.car_bt_name,
                    "car_connected": self.car_bt_connected,
                    "phone_name": self.phone_bt_name,
                    "phone_connected": self.phone_bt_connected,
                    "devices": self.list_bluetooth_devices(),
                },
            }
