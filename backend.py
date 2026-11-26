"""
===============================================================================
 NodeVAYU — Hardware & Web Infrastructure Backend (backend.py)
 Project: atomQUEST 2026 | Track 1: Air, Reimagined for the Next Decade
 Repository: https://github.com/sravangantla007/AtomQuest2026

 Features:
  - Connects to RP2040 Supervisor over USB Serial (115,200 baud).
  - Robust serial watchdog with non-blocking write timeouts & self-healing reconnect.
  - Hosts high-performance aiohttp async server on port 8000.
  - Serves Desktop Dashboard on http://<ip>:8000/
  - Serves Mobile Phone Remote on http://<ip>:8000/remote
  - WebSocket hub on ws://<ip>:8000/ws (pushes telemetry, routes remote commands).
  - Binds custom ML/control model:
      * Calls model.predict(telemetry) -> int on each incoming sensor frame.
      * Automated deadband enforcement using model.min_speed_change.
      * Calls model.learn(user_speed, telemetry_context) on user overrides.
===============================================================================
"""

import os
import sys
import json
import time
import inspect
import asyncio
from pathlib import Path
from aiohttp import web

try:
    import serial
    import serial.tools.list_ports
    HAS_SERIAL = True
except ImportError:
    HAS_SERIAL = False
    print("[WARN] pyserial not found. Running in hardware simulation mode.")

# Fan Stepped Level Calibration (0 to 6)
PRESET_LEVELS = [0, 200, 265, 330, 395, 455, 511]


class NodeVayuBackend:
    def __init__(self, model=None, port: int = 8000, serial_port: str = None, baud_rate: int = 115200):
        self.model = model
        self.port = port
        self.configured_serial_port = serial_port or os.environ.get("NODEVAYU_PORT", "COM11")
        self.baud_rate = baud_rate

        # Directories
        self.dashboard_dir = Path(__file__).parent / "dashboard"
        self.index_html = self.dashboard_dir / "index.html"
        self.remote_html = self.dashboard_dir / "remote.html"

        # State (No queueing: always hold the single newest pending command)
        self.connected_clients = set()
        self.ser_handle = None
        self.pending_command = None  # Single slot for latest command (NO queue backlog!)
        self.last_dispatched_speed = 0
        self.last_cmd_tx_time = 0.0  # Epoch timestamp of last command sent to RP2040
        self.min_cmd_interval = 1.0  # Strict rate limit: 1 Hz max (min 1.0s between commands to RP2040)
        self.user_override_until = 0.0  # Grace period timestamp during which autonomous model cannot override user

        self.telemetry_state = {
            "type": "telemetry",
            "hardware_connected": False,
            "temp": None,
            "rh": None,
            "heat_index": None,
            "dew_point": None,
            "targets": [],
            "radar": {"connected": False, "total_frames": 0},
            "fan": {"level": 0, "counts": 0, "rpm": 0, "mode": 1, "last_pkt": "--"},
            "fan_location": getattr(self.model, "fan_location", {"x": 0.0, "y": 3.0}) if self.model else {"x": 0.0, "y": 3.0},
            "zone_polygon": getattr(self.model, "zone_polygon", []) if self.model else [],
            "target_fan_dist": None,
            "zone_occupied": False,
            "model_predicted_speed": 0,
            "model_predicted_rpm": 0
        }

    # =========================================================================
    # 1. SERIAL COMMUNICATION & HARDWARE WATCHDOG
    # =========================================================================
    def detect_pico_port(self) -> str:
        if not HAS_SERIAL:
            return self.configured_serial_port
        try:
            ports = list(serial.tools.list_ports.comports())
            # 1. Match Raspberry Pi Pico VID:PID (2E8A:0005)
            for p in ports:
                if p.vid == 0x2E8A and p.pid == 0x0005:
                    return p.device
            # 2. Match description containing Raspberry, Pico, RP2040
            for p in ports:
                desc = (p.description or "").lower()
                if "pico" in desc or "rp2040" in desc or "raspberry" in desc:
                    return p.device
            # 3. Match explicitly configured port if present
            for p in ports:
                if p.device.upper() == self.configured_serial_port.upper():
                    return p.device
            # 4. Fallback to any USB serial device
            for p in ports:
                if "usb" in (p.description or "").lower():
                    return p.device
        except Exception:
            pass
        return self.configured_serial_port

    def open_serial(self):
        if not HAS_SERIAL:
            print("[SERIAL] pyserial not available.")
            return None
        port = self.detect_pico_port()
        try:
            # write_timeout prevents any write from hanging the asyncio thread
            ser = serial.Serial(port, self.baud_rate, timeout=0.05, write_timeout=0.2)
            ser.dtr = True
            ser.rts = True
            try:
                ser.reset_input_buffer()
                ser.reset_output_buffer()
            except Exception:
                pass
            # Activate 5 Hz telemetry stream
            try:
                ser.write(b"\r\nstream on\r\n")
                self.last_cmd_tx_time = time.time()
            except Exception:
                pass
            time.sleep(0.05)
            print(f"[SERIAL] Connected to RP2040 on {port} @ {self.baud_rate} bps.")
            return ser
        except Exception as e:
            print(f"[SERIAL] Waiting for {port} ({e})...")
            return None

    def _write_serial(self, cmd_line: str):
        """Immediately writes command to RP2040 over serial link and updates timestamp."""
        if self.ser_handle and self.ser_handle.is_open:
            try:
                self.ser_handle.write((cmd_line.strip() + "\n").encode('utf-8'))
                self.last_cmd_tx_time = time.time()
                print(f"[SERIAL TX -> RP2040] (1Hz latest) {cmd_line.strip()}")
            except Exception as tx_err:
                print(f"[SERIAL TX ERR] {tx_err}")
                try:
                    self.ser_handle.reset_output_buffer()
                except Exception:
                    pass

    def send_command_to_rp2040(self, cmd_line: str, is_user: bool = False):
        """
        Dispatches command to RP2040 with 1 Hz max rate limit.
        Zero queueing: always holds only the newest command in a single slot.
        User commands take priority and establish an override grace period.
        """
        now = time.time()
        cmd_str = cmd_line.strip()
        if not cmd_str:
            return

        if is_user:
            self.user_override_until = now + 3.0
            if now - self.last_cmd_tx_time >= self.min_cmd_interval:
                # Cooldown elapsed: transmit immediately!
                self.pending_command = None
                self._write_serial(cmd_str)
            else:
                # Within 1s cooldown: overwrite pending slot with NEWEST user command
                self.pending_command = cmd_str
        else:
            # Autonomous model command: suppressed if user recently interacted
            if now < self.user_override_until:
                return
            if now - self.last_cmd_tx_time >= self.min_cmd_interval:
                self.pending_command = None
                self._write_serial(cmd_str)
            else:
                self.pending_command = cmd_str

    async def serial_worker(self, app):
        rx_buf = ""
        last_rx_epoch = time.time()
        last_wake_epoch = time.time()

        while True:
            try:
                # Reconnect if not open
                if not self.ser_handle or not self.ser_handle.is_open:
                    self.ser_handle = self.open_serial()
                    if not self.ser_handle or not self.ser_handle.is_open:
                        if self.telemetry_state["hardware_connected"]:
                            self.telemetry_state["hardware_connected"] = False
                            await self.broadcast_telemetry(self.telemetry_state)
                        await asyncio.sleep(2.0)
                        continue
                    else:
                        last_rx_epoch = time.time()
                        last_wake_epoch = time.time()

                # 1. Dispatch newest pending command if 1 Hz cooldown elapsed (no queue backlog)
                now_tx = time.time()
                if self.pending_command and (now_tx - self.last_cmd_tx_time >= self.min_cmd_interval):
                    cmd_to_send = self.pending_command
                    self.pending_command = None
                    self._write_serial(cmd_to_send)

                # 2. Read incoming telemetry from RP2040 -> Web
                if self.ser_handle and self.ser_handle.is_open:
                    try:
                        in_w = self.ser_handle.in_waiting
                    except Exception as inw_err:
                        in_w = 0
                        print(f"[SERIAL IN_WAITING ERR] {inw_err}")

                    if in_w > 0:
                        try:
                            chunk = self.ser_handle.read(in_w).decode('utf-8', errors='replace')
                            rx_buf += chunk
                            last_rx_epoch = time.time()
                        except Exception as read_err:
                            print(f"[SERIAL READ ERR] {read_err}")
                            chunk = ""

                        while '\n' in rx_buf:
                            raw_line, rx_buf = rx_buf.split('\n', 1)
                            line = raw_line.strip()
                            if not line:
                                continue

                            s = line.find('{')
                            e = line.rfind('}')
                            if s != -1 and e != -1 and e > s:
                                try:
                                    data = json.loads(line[s:e+1])
                                    if data.get("type") == "telemetry":
                                        # Normalize schema
                                        if "env" in data:
                                            env = data["env"]
                                            data["temp"] = env.get("temp_c")
                                            data["rh"] = env.get("rh_pct")
                                            data["heat_index"] = env.get("heat_index_c")
                                            data["dew_point"] = env.get("dew_point_c")
                                        if "radar" in data:
                                            data["targets"] = data["radar"].get("targets", [])
                                        elif "targets" not in data:
                                            data["targets"] = []
                                        if "fan" in data:
                                            fan = data["fan"]
                                            if "last_packet" in fan and "last_pkt" not in fan:
                                                fan["last_pkt"] = fan["last_packet"]
                                            elif "last_pkt" in fan and "last_packet" not in fan:
                                                fan["last_packet"] = fan["last_pkt"]

                                        # Attach model spatial coordinates (fan position & zone polygon)
                                        if self.model:
                                            data["fan_location"] = getattr(self.model, "fan_location", {"x": 0.0, "y": 3.0})
                                            data["zone_polygon"] = getattr(self.model, "zone_polygon", [])

                                        # =====================================
                                        # MODEL PREDICTION & ACTUATION DEADBAND
                                        # =====================================
                                        target_speed = self.run_model_predict(data)
                                        data["model_predicted_speed"] = target_speed
                                        data["model_predicted_rpm"] = round((target_speed * 1450) / 511)
                                        if self.model:
                                            data["target_fan_dist"] = getattr(self.model, "last_target_fan_dist", None)
                                            data["zone_occupied"] = getattr(self.model, "last_zone_occupied", False)

                                        # Keep fan state stable in UI during user override transition
                                        now_rx = time.time()
                                        if now_rx < self.user_override_until and self.last_dispatched_speed is not None:
                                            if "fan" in data:
                                                data["fan"]["counts"] = self.last_dispatched_speed
                                                data["fan"]["rpm"] = round((self.last_dispatched_speed * 1450) / 511)

                                        # Automated deadband check (only if user override window has expired)
                                        if now_rx >= self.user_override_until:
                                            threshold = getattr(self.model, "min_speed_change", 0) if self.model else 0
                                            delta = abs(target_speed - self.last_dispatched_speed)
                                            should_dispatch = (delta >= threshold) or (target_speed == 0 and self.last_dispatched_speed != 0)

                                            if should_dispatch and self.model is not None:
                                                self.last_dispatched_speed = target_speed
                                                self.send_command_to_rp2040(f"speed {target_speed}", is_user=False)

                                        data["hardware_connected"] = True
                                        self.telemetry_state.update(data)

                                        # Terminal telemetry log
                                        t_val = data.get("temp")
                                        rh_val = data.get("rh")
                                        tgt_cnt = len(data.get("targets", []))
                                        f_lvl = data.get("fan", {}).get("level", 0)
                                        f_rpm = data.get("fan", {}).get("rpm", 0)
                                        print(f"[TELEM RX] T={t_val}\u00b0C | RH={rh_val}% | Radar={tgt_cnt} tgt | Fan=L{f_lvl} ({f_rpm} RPM) | Pred={target_speed} counts")

                                        await self.broadcast_telemetry(data)
                                        continue
                                except Exception as parse_err:
                                    print(f"[PARSE ERR] {parse_err} | Line: {repr(line)}")

                    # 3. Watchdog: Un-stick REPL / Auto-Reconnect (tuned for 2 Hz telemetry)
                    now = time.time()
                    if (now - last_rx_epoch > 2.5) and (now - last_wake_epoch > 1.5) and (now - self.last_cmd_tx_time >= self.min_cmd_interval):
                        last_wake_epoch = now
                        try:
                            self.ser_handle.write(b"\r\nstream on\r\n")
                            self.last_cmd_tx_time = time.time()
                        except Exception:
                            pass

                    if (now - last_rx_epoch > 6.0):
                        print(f"[SERIAL WATCHDOG] No telemetry received for {now - last_rx_epoch:.1f}s. Resetting port connection...")
                        try:
                            self.ser_handle.close()
                        except Exception:
                            pass
                        self.ser_handle = None
                        self.telemetry_state["hardware_connected"] = False
                        await self.broadcast_telemetry(self.telemetry_state)
                        await asyncio.sleep(1.0)
                        continue

                await asyncio.sleep(0.015)

            except Exception as err:
                print(f"[SERIAL LOOP ERR] {err}")
                if self.ser_handle:
                    try:
                        self.ser_handle.close()
                    except Exception:
                        pass
                    self.ser_handle = None
                self.telemetry_state["hardware_connected"] = False
                await self.broadcast_telemetry(self.telemetry_state)
                await asyncio.sleep(2.0)

    def run_model_predict(self, data: dict) -> int:
        """Executes model.predict(telemetry) safely, returning an integer (0-511)."""
        if self.model is None or not hasattr(self.model, "predict"):
            # Default fallback if no model is registered
            targets = data.get("targets", [])
            hi = data.get("heat_index")
            temp = data.get("temp")
            if not targets:
                return 0
            eff = hi if (hi is not None) else (temp if temp is not None else 28.0)
            if eff >= 34.0: return 455
            elif eff >= 30.0: return 330
            elif eff >= 26.0: return 265
            else: return 200

        try:
            res = self.model.predict(data)
            if isinstance(res, (int, float)):
                return max(0, min(511, int(round(res))))
            elif isinstance(res, dict) and "speed" in res:
                return max(0, min(511, int(round(res["speed"]))))
        except Exception as e:
            print(f"[MODEL PREDICT ERR] {e}")

        return 0

    def trigger_model_learn(self, user_speed: int):
        """Dispatches accurate user setpoint to model.learn(user_speed, telemetry_context)."""
        if self.model is None or not hasattr(self.model, "learn"):
            return
        context = dict(self.telemetry_state)
        try:
            if inspect.iscoroutinefunction(self.model.learn):
                asyncio.create_task(self.model.learn(user_speed, context))
            else:
                self.model.learn(user_speed, context)
        except Exception as e:
            print(f"[MODEL LEARN ERR] {e}")

    # =========================================================================
    # 2. WEBSOCKET BROADCASTER & RECEIVER
    # =========================================================================
    async def broadcast_telemetry(self, data):
        if not self.connected_clients:
            return
        msg = json.dumps(data)
        closed = set()
        for ws in self.connected_clients:
            try:
                await ws.send_str(msg)
            except Exception:
                closed.add(ws)
        self.connected_clients.difference_update(closed)

    async def ws_handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.connected_clients.add(ws)
        print(f"[WS] Client connected from {request.remote}. Total active: {len(self.connected_clients)}")

        # Always refresh dynamic model spatial settings directly from model instance
        if self.model:
            self.telemetry_state["fan_location"] = getattr(self.model, "fan_location", {"x": 0.0, "y": 3.0})
            self.telemetry_state["zone_polygon"] = getattr(self.model, "zone_polygon", [])
            self.telemetry_state["target_fan_dist"] = getattr(self.model, "last_target_fan_dist", None)
            self.telemetry_state["zone_occupied"] = getattr(self.model, "last_zone_occupied", False)

        # Push current state immediately
        try:
            await ws.send_str(json.dumps(self.telemetry_state))
        except Exception:
            pass

        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    try:
                        payload = json.loads(msg.data)
                        if payload.get("type") == "command":
                            cmd = payload.get("cmd")
                            val = payload.get("val", "")

                            # Translate commands into accurate integer user_speed (0 to 511)
                            user_speed = None
                            fan = self.telemetry_state.get("fan", {})

                            if cmd == "speed":
                                user_speed = max(0, min(511, int(val)))
                                fan["counts"] = user_speed
                                fan["rpm"] = round((user_speed * 1450) / 511)
                            elif cmd in ("off", "stop"):
                                user_speed = 0
                                fan["counts"] = 0
                                fan["rpm"] = 0
                                fan["level"] = 0
                            elif cmd in ("on", "start"):
                                user_speed = PRESET_LEVELS[3]
                                fan["level"] = 3
                                fan["counts"] = user_speed
                                fan["rpm"] = round((user_speed * 1450) / 511)
                            elif cmd == "level":
                                lvl = max(0, min(6, int(val)))
                                user_speed = PRESET_LEVELS[lvl]
                                fan["level"] = lvl
                                fan["counts"] = user_speed
                                fan["rpm"] = round((user_speed * 1450) / 511)
                            elif cmd == "mode":
                                fan["mode"] = int(val)
                                self.send_command_to_rp2040(f"mode {val}".strip())

                            if user_speed is not None:
                                self.user_override_until = time.time() + 3.0

                                # 1. Trigger Model Online Learning Hook
                                self.trigger_model_learn(user_speed)

                                # 2. Update tracking so predict() deadband aligns with user
                                self.last_dispatched_speed = user_speed

                                # 3. Route to RP2040 Hardware (newest, no queue)
                                self.send_command_to_rp2040(f"speed {user_speed}", is_user=True)

                            self.telemetry_state["fan"] = fan
                            await self.broadcast_telemetry(self.telemetry_state)

                    except Exception as e:
                        print(f"[WS MSG ERR] {e}")

                elif msg.type == web.WSMsgType.ERROR:
                    print(f"[WS ERROR] {ws.exception()}")

        finally:
            self.connected_clients.discard(ws)
            print(f"[WS] Client disconnected. Total active: {len(self.connected_clients)}")

        return ws

    # =========================================================================
    # 3. HTTP STATIC ROUTES & APP LIFECYCLE
    # =========================================================================
    async def handle_index(self, request):
        return web.FileResponse(self.index_html, headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0"
        })

    async def handle_remote(self, request):
        return web.FileResponse(self.remote_html, headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0"
        })

    def create_app(self):
        app = web.Application()
        app.router.add_get('/', self.handle_index)
        app.router.add_get('/remote', self.handle_remote)
        app.router.add_get('/remote.html', self.handle_remote)
        app.router.add_get('/ws', self.ws_handler)
        app.router.add_static('/', path=str(self.dashboard_dir), show_index=False)

        async def start_tasks(app):
            app['serial_task'] = asyncio.create_task(self.serial_worker(app))

        async def cleanup_tasks(app):
            app['serial_task'].cancel()
            if self.ser_handle and self.ser_handle.is_open:
                self.ser_handle.close()

        app.on_startup.append(start_tasks)
        app.on_cleanup.append(cleanup_tasks)
        return app

    def get_local_ip(self) -> str:
        import socket
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    def start(self):
        """Starts the NodeVAYU server and binds to port."""
        local_ip = self.get_local_ip()
        print("=" * 68)
        print("  NodeVAYU Backend Server")
        print(f"  Desktop Dashboard : http://localhost:{self.port}/")
        print(f"  Phone Remote (LAN): http://{local_ip}:{self.port}/remote")
        print(f"  WebSocket Endpoint: ws://{local_ip}:{self.port}/ws")
        print(f"  Serial Hardware   : {self.configured_serial_port} @ {self.baud_rate} baud")
        if self.model:
            thresh = getattr(self.model, "min_speed_change", "N/A")
            print(f"  Model Bound       : {self.model.__class__.__name__} (Deadband: {thresh} counts)")
        else:
            print("  Model Bound       : None (Running heuristic fallback)")
        print("=" * 68)

        app = self.create_app()
        web.run_app(app, host="0.0.0.0", port=self.port, reuse_address=True)


if __name__ == "__main__":
    # Can run standalone if desired
    backend = NodeVayuBackend()
    backend.start()
