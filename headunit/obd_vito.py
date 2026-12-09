#!/usr/bin/env python3
"""
headunit/obd_vito.py — 2016 Mercedes-Benz Vito (W447) OBD-II Telemetry & DTC Daemon

Supports:
  - Vgate vLinker FS USB (/dev/ttyUSB0 — recommended for Pi 3B+)
  - Vgate iCar Pro / iCar Pro 2S / vLinker MC+ Bluetooth (/dev/rfcomm0)
  - Automatic bench simulation when no OBD dongle is connected
"""

import glob
import math
import threading
import time
from typing import Any, Dict, List, Optional

try:
    import obd  # python-obd (optional; falls back cleanly to simulation if absent)
except ImportError:
    obd = None


class VitoOBDReader:
    def __init__(self, port: Optional[str] = None) -> None:
        self.port = port
        self.lock = threading.RLock()
        self.running = False
        self.connected = False
        self.simulated = True
        self.adapter_port = "SIM (No OBD dongle)"
        self._conn = None

        self.telemetry: Dict[str, Any] = {
            "speed_kmh": 0.0,
            "speed_mph": 0.0,
            "rpm": 780,
            "coolant_c": 88.0,
            "battery_v": 14.1,
            "engine_load": 24.0,
            "intake_kpa": 108.0,
            "fuel_level": 76.0,
            "dtcs": [],
            "connected": False,
            "simulated": True,
            "port": self.adapter_port,
            "vehicle": "2016 Mercedes-Benz Vito (W447)",
        }
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)

    def start(self) -> None:
        self.running = True
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass

    def _detect_port(self) -> Optional[str]:
        if self.port:
            return self.port
        for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/rfcomm*"):
            matches = sorted(glob.glob(pattern))
            if matches:
                return matches[0]
        return None

    def _try_connect(self) -> bool:
        if obd is None:
            return False
        port = self._detect_port()
        if not port:
            return False
        try:
            conn = obd.OBD(portstr=port, fast=True, timeout=1.5)
            if conn.is_connected():
                self._conn = conn
                self.connected = True
                self.simulated = False
                self.adapter_port = port
                return True
            conn.close()
        except Exception:
            pass
        return False

    def _query_val(self, cmd_name: str, default: float) -> float:
        if not self._conn or obd is None:
            return default
        try:
            cmd = getattr(obd.commands, cmd_name, None)
            if cmd is None:
                return default
            resp = self._conn.query(cmd)
            if resp and not resp.is_null() and resp.value is not None:
                return float(resp.value.magnitude)
        except Exception:
            pass
        return default

    def read_dtcs(self) -> List[Dict[str, str]]:
        if self._conn and obd is not None:
            try:
                resp = self._conn.query(obd.commands.GET_DTC)
                if resp and not resp.is_null() and resp.value:
                    dtcs = [{"code": c, "desc": d} for c, d in resp.value]
                    with self.lock:
                        self.telemetry["dtcs"] = dtcs
                    return dtcs
            except Exception:
                pass
        with self.lock:
            return list(self.telemetry["dtcs"])

    def clear_dtcs(self) -> Dict[str, Any]:
        if self._conn and obd is not None:
            try:
                self._conn.query(obd.commands.CLEAR_DTC)
            except Exception:
                pass
        with self.lock:
            self.telemetry["dtcs"] = []
            return dict(self.telemetry)

    def _poll_loop(self) -> None:
        t0 = time.monotonic()
        last_retry = 0.0
        while self.running:
            now = time.monotonic()
            if not self.connected and (now - last_retry) > 8.0:
                last_retry = now
                self._try_connect()

            if self.connected and self._conn is not None:
                try:
                    kmh = self._query_val("SPEED", 0.0)
                    rpm = self._query_val("RPM", 0.0)
                    coolant = self._query_val("COOLANT_TEMP", 0.0)
                    batt = self._query_val("CONTROL_MODULE_VOLTAGE", 14.0)
                    load = self._query_val("ENGINE_LOAD", 0.0)
                    intake = self._query_val("INTAKE_PRESSURE", 101.0)
                    fuel = self._query_val("FUEL_LEVEL", 0.0)
                    with self.lock:
                        self.telemetry.update({
                            "speed_kmh": round(kmh, 1),
                            "speed_mph": round(kmh * 0.621371, 1),
                            "rpm": int(rpm),
                            "coolant_c": round(coolant, 1),
                            "battery_v": round(batt, 2),
                            "engine_load": round(load, 1),
                            "intake_kpa": round(intake, 1),
                            "fuel_level": round(fuel, 1),
                            "connected": True,
                            "simulated": False,
                            "port": self.adapter_port,
                        })
                except Exception:
                    self.connected = False
                    self.simulated = True
                time.sleep(0.5)
            else:
                # Smooth bench simulation so Vito dashboard looks alive before OBD plug-in
                dt = now - t0
                kmh = 62.0 + 14.0 * math.sin(dt * 0.25)
                rpm = int(1750 + 420 * math.sin(dt * 0.25))
                with self.lock:
                    self.telemetry.update({
                        "speed_kmh": round(kmh, 1),
                        "speed_mph": round(kmh * 0.621371, 1),
                        "rpm": rpm,
                        "coolant_c": round(88.5 + 1.2 * math.sin(dt * 0.08), 1),
                        "battery_v": round(14.15 + 0.08 * math.sin(dt * 0.3), 2),
                        "engine_load": round(32.0 + 12.0 * math.sin(dt * 0.25), 1),
                        "intake_kpa": round(128.0 + 22.0 * math.sin(dt * 0.25), 1),
                        "fuel_level": 76.0,
                        "connected": False,
                        "simulated": True,
                        "port": "SIM (Plug Vgate vLinker FS / iCar Pro)",
                    })
                time.sleep(0.6)

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            return dict(self.telemetry)
