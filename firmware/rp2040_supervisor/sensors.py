"""
===============================================================================
 NodeVAYU Edge AI Supervisor: Production Firmware (MicroPython)
 Repository: https://github.com/sravangantla007/AtomQuest2026
 Board: Raspberry Pi Pico (RP2040)

 Peripherals & Pinout:
   - PIN_IR_TX    = 16  : 38 kHz Infrared Actuation Link (Hardware PWM @ 38.0 kHz)
   - PIN_I2C_SDA  = 26  : HW-220 / HTU21D Temp & Humidity (I2C1 SDA @ 100 kHz)
   - PIN_I2C_SCL  = 27  : HW-220 / HTU21D Temp & Humidity (I2C1 SCL @ 100 kHz)
   - PIN_RADAR_TX = 28  : HLK-LD2450 24GHz mmWave Radar (UART0 TX @ 256,000 bps)
   - PIN_RADAR_RX = 29  : HLK-LD2450 24GHz mmWave Radar (UART0 RX @ 256,000 bps)

 Functions:
   - Parses 30-byte binary packets from the HLK-LD2450 24GHz mmWave radar
   - Reads Temperature and Relative Humidity from the HTU21D (HW-220) sensor
   - Computes Heat Index and Dew Point
   - Supports 38 kHz IR remote commands for fan speed & lighting control
   - Prints formatted real-time telemetry (human-readable dashboard and/or JSON stream)
===============================================================================
"""

import time
import math
import sys
import select
from machine import Pin, PWM, I2C, UART

# =============================================================================
# PIN DEFINITIONS
# =============================================================================
PIN_IR_TX    = 16
PIN_I2C_SDA  = 26
PIN_I2C_SCL  = 27
PIN_RADAR_TX = 28
PIN_RADAR_RX = 29

# =============================================================================
# CONFIGURATION
# =============================================================================
# Output format:
#   "BOTH"  : Prints human-readable dashboard lines + JSON telemetry string
#   "HUMAN" : Prints only human-readable dashboard lines (ideal for Thonny REPL)
#   "JSON"  : Prints only single-line JSON objects (ideal for dashboard/server.py)
OUTPUT_MODE = "JSON"

# HLK-LD2450 factory default baudrate
RADAR_BAUDRATE = 256000

# Telemetry and sensor sampling intervals (2 Hz = 500 ms)
TELEM_INTERVAL_MS   = 500   # Streamlined 2 Hz telemetry output interval (ms)
SENSOR_INTERVAL_MS  = 500   # HTU21D sampling interval (ms)

# Onboard LED indicator
try:
    led = Pin("LED", Pin.OUT)
except Exception:
    try:
        led = Pin(25, Pin.OUT)
    except Exception:
        led = None

def blink(times=1, d_ms=25):
    if not led:
        return
    for _ in range(times):
        led.value(1)
        time.sleep_ms(d_ms)
        led.value(0)
        time.sleep_ms(d_ms)


# =============================================================================
# 1. 38 kHz IR ACTUATION ENGINE (ICD 0xAF COMPLIANT)
# =============================================================================
class IRActuator:
    ADDR               = 0xAF
    CMD_ALL_OFF        = 0x00
    CMD_SET_RAW_SPEED  = 0x01
    CMD_SET_LEVEL      = 0x02
    CMD_TOGGLE_POWER   = 0x03
    CMD_SET_LIGHT_MODE = 0x04
    CMD_POWER_ON       = 0x07

    PRESETS = [0, 200, 265, 330, 395, 455, 511]

    def __init__(self, pin_num=PIN_IR_TX):
        self.pwm = PWM(Pin(pin_num))
        self.pwm.freq(38000)
        self.pwm.duty_u16(0)
        self.duty_on = 32768  # 50% duty cycle

    def encode(self, cmd, data_l, data_h_low=0):
        crc = (self.ADDR ^ cmd ^ data_h_low ^ data_l) & 0x0F
        data_h = (crc << 4) | (data_h_low & 0x0F)
        return ((self.ADDR << 24) | (cmd << 16) | (data_h << 8) | (data_l & 0xFF)) & 0xFFFFFFFF

    @micropython.native
    def _send_bits(self, packet: int):
        # 1. Leader (9000us mark, 4500us space)
        self.pwm.duty_u16(self.duty_on)
        time.sleep_us(9000)
        self.pwm.duty_u16(0)
        time.sleep_us(4500)

        # 2. 32 Data bits (MSB first)
        for bit in range(31, -1, -1):
            self.pwm.duty_u16(self.duty_on)
            time.sleep_us(560)
            self.pwm.duty_u16(0)
            if (packet >> bit) & 0x01:
                time.sleep_us(1690)
            else:
                time.sleep_us(560)

        # 3. Stop bit
        self.pwm.duty_u16(self.duty_on)
        time.sleep_us(560)
        self.pwm.duty_u16(0)

    def transmit(self, packet: int, repeats: int = 2):
        blink(repeats, 20)
        for r in range(repeats):
            self._send_bits(packet)
            if r < repeats - 1:
                time.sleep_ms(40)
        time.sleep_ms(20)

    def burst_carrier(self, ms: int = 500):
        self.pwm.duty_u16(self.duty_on)
        time.sleep_ms(ms)
        self.pwm.duty_u16(0)


# =============================================================================
# 2. HW-220 / HTU21D SENSOR DRIVER
# =============================================================================
class TempHumidSensor:
    ADDR               = 0x40
    CMD_SOFT_RESET     = b'\xFE'
    CMD_TRIGGER_TEMP   = b'\xF3'  # No-hold master mode
    CMD_TRIGGER_HUMID  = b'\xF5'  # No-hold master mode

    def __init__(self, i2c: I2C):
        self.i2c = i2c
        self.temp_c = 25.0
        self.rh = 50.0
        self.heat_index = 25.0
        self.dew_point = 14.0
        self.connected = False
        self.last_read = 0
        self.init_sensor()

    def init_sensor(self):
        try:
            devs = self.i2c.scan()
            if self.ADDR in devs:
                self.i2c.writeto(self.ADDR, self.CMD_SOFT_RESET)
                time.sleep_ms(25)
                self.connected = True
                # Perform an initial measurement
                self.read_sensors()
            else:
                self.connected = False
        except Exception:
            self.connected = False

    def read_sensors(self):
        try:
            # 1. Trigger Temperature (0xF3 No-Hold)
            self.i2c.writeto(self.ADDR, self.CMD_TRIGGER_TEMP)
            time.sleep_ms(55)  # 14-bit max conversion: 50ms

            raw_t = None
            for _ in range(5):
                try:
                    raw_t = self.i2c.readfrom(self.ADDR, 3)
                    break
                except OSError:
                    time.sleep_ms(10)

            if raw_t and len(raw_t) >= 2:
                val_t = ((raw_t[0] << 8) | raw_t[1]) & 0xFFFC
                self.temp_c = round(-46.85 + (175.72 * (val_t / 65536.0)), 2)

            # 2. Trigger Relative Humidity (0xF5 No-Hold)
            self.i2c.writeto(self.ADDR, self.CMD_TRIGGER_HUMID)
            time.sleep_ms(35)  # 12-bit max conversion: 16ms

            raw_h = None
            for _ in range(5):
                try:
                    raw_h = self.i2c.readfrom(self.ADDR, 3)
                    break
                except OSError:
                    time.sleep_ms(10)

            if raw_h and len(raw_h) >= 2:
                val_h = ((raw_h[0] << 8) | raw_h[1]) & 0xFFFC
                rh_raw = -6.0 + (125.0 * (val_h / 65536.0))
                self.rh = round(max(0.0, min(100.0, rh_raw)), 2)

            self.connected = True

            # 3. Calculate Derived Metrics (Heat Index & Dew Point)
            t = self.temp_c
            h = self.rh
            if h > 0:
                # Vapor pressure and Rothfusz heat index approximation
                vp = (h / 100.0) * 6.105 * math.exp((17.27 * t) / (237.7 + t))
                self.heat_index = round(t + 0.33 * vp - 4.0, 1)

                # Magnus-Tetens dew point approximation
                alpha = ((17.27 * t) / (237.7 + t)) + math.log(h / 100.0)
                self.dew_point = round((237.7 * alpha) / (17.27 - alpha), 1)

        except Exception:
            self.connected = False

    def update(self):
        now = time.ticks_ms()
        if time.ticks_diff(now, self.last_read) >= SENSOR_INTERVAL_MS:
            self.last_read = now
            self.read_sensors()


# =============================================================================
# 3. HLK-LD2450 mmWAVE RADAR DRIVER (24 GHz Multi-Target Tracker)
# =============================================================================
class RadarLD2450:
    """
    HLK-LD2450 24GHz mmWave radar packet parser.
    Standard frame structure (30 bytes):
      - Header: 4 bytes: 0xAA 0xFF 0x03 0x00
      - Target 1: 8 bytes (Offset 4..11)
      - Target 2: 8 bytes (Offset 12..19)
      - Target 3: 8 bytes (Offset 20..27)
      - Tail:   2 bytes: 0x55 0xCC

    Target layout (8 bytes each):
      - Bytes 0-1: X coordinate (mm, int16 signed)
      - Bytes 2-3: Y coordinate (mm, int16 signed)
      - Bytes 4-5: Speed (cm/s, int16 signed)
      - Bytes 6-7: Distance resolution (mm, uint16)

    Sign Bit Encoding (Official Hi-Link Protocol):
      - Bit 15 = 1 -> Positive value (value = raw & 0x7FFF)
      - Bit 15 = 0 -> Negative value (value = -(raw & 0x7FFF))
    """
    HEADER = b'\xAA\xFF\x03\x00'
    TAIL   = b'\x55\xCC'
    LEN    = 30

    def __init__(self, uart: UART):
        self.uart = uart
        self.buf = bytearray()
        self.targets = []
        self.total_frames = 0
        self.connected = False
        self.last_frame_ms = 0
        self.last_target_ms = 0

    @staticmethod
    def _decode_coord(low: int, high: int) -> int:
        """
        Decodes a 16-bit coordinate/speed using HLK-LD2450 sign-magnitude encoding.
        Bit 15 = 1 for positive, 0 for negative.
        """
        raw = low | (high << 8)
        if raw & 0x8000:
            return raw & 0x7FFF
        return -(raw & 0x7FFF)

    def update(self):
        # Read available bytes from UART buffer
        if self.uart and self.uart.any():
            try:
                chunk = self.uart.read()
                if chunk:
                    self.buf.extend(chunk)
            except Exception:
                pass

        # Check for communication timeout (no valid frame in > 2000 ms)
        now = time.ticks_ms()
        if self.last_frame_ms > 0 and time.ticks_diff(now, self.last_frame_ms) > 2000:
            self.connected = False
            self.targets = []

        # Guard against buffer bloat under heavy noise
        if len(self.buf) > 512:
            self.buf = self.buf[-256:]

        # Process all complete frames in the buffer
        while True:
            idx = self.buf.find(self.HEADER)
            if idx == -1:
                # Keep last 3 bytes in case header was split across chunks
                if len(self.buf) > 3:
                    self.buf = self.buf[-3:]
                break

            # Need at least 30 bytes starting from idx
            if len(self.buf) < idx + self.LEN:
                if idx > 0:
                    self.buf = self.buf[idx:]
                break

            frame = self.buf[idx : idx + self.LEN]

            # Check for valid tail at byte 28-29; resync by 1 byte if invalid
            if frame[28:30] != self.TAIL:
                self.buf = self.buf[idx + 1 :]
                continue

            self.buf = self.buf[idx + self.LEN :]
            self.total_frames += 1
            self.connected = True
            self.last_frame_ms = now

            parsed = []
            for i in range(3):
                o = 4 + (i * 8)
                raw_x = frame[o] | (frame[o+1] << 8)
                raw_y = frame[o+2] | (frame[o+3] << 8)
                raw_s = frame[o+4] | (frame[o+5] << 8)
                res   = frame[o+6] | (frame[o+7] << 8)

                x = self._decode_coord(frame[o], frame[o+1])
                y = self._decode_coord(frame[o+2], frame[o+3])
                spd = self._decode_coord(frame[o+4], frame[o+5])

                # Active targets have non-zero position
                if x != 0 or y != 0:
                    d_m = round(math.sqrt(x * x + y * y) / 1000.0, 2)
                    ang = round(math.degrees(math.atan2(x, y)), 1)
                    parsed.append({
                        "id": i + 1,
                        "x_mm": x,
                        "y_mm": y,
                        "dist_m": d_m,
                        "speed_cms": spd,
                        "res_mm": res,
                        "angle_deg": ang
                    })

            if parsed:
                self.targets = parsed
                self.last_target_ms = now
            else:
                # Hold previous targets for 1200ms to bridge momentary micro-dropouts while seated
                if self.last_target_ms > 0:
                    if time.ticks_diff(now, self.last_target_ms) > 1200:
                        self.targets = []
                else:
                    self.targets = []

        if self.targets and self.last_target_ms > 0:
            if time.ticks_diff(now, self.last_target_ms) > 1200:
                self.targets = []

        return self.targets


# =============================================================================
# 4. TELEMETRY FORMATTER & PRINTER
# =============================================================================
def print_telemetry(sensor: TempHumidSensor, radar: RadarLD2450, fan_state: dict, uptime_sec: float):
    """Prints parsed sensor and radar data in the chosen OUTPUT_MODE."""
    t  = sensor.temp_c
    h  = sensor.rh
    hi = sensor.heat_index
    dp = sensor.dew_point

    # --- 1. HUMAN-READABLE FORMATTED DASHBOARD ---
    if OUTPUT_MODE in ("HUMAN", "BOTH"):
        print("\n" + "=" * 68)
        status_env = "ONLINE" if sensor.connected else "NO SENSOR"
        print(f"[{status_env}] HTU21D: Temp: {t:.2f} \u00b0C | RH: {h:.1f} % | Heat Index: {hi:.1f} \u00b0C | Dew Pt: {dp:.1f} \u00b0C")

        status_rad = "ONLINE" if radar.connected else "WAITING"
        tgt_count = len(radar.targets)
        print(f"[{status_rad}] HLK-LD2450 Radar: {tgt_count} Active Target(s) | Total Frames: {radar.total_frames}")

        if tgt_count == 0:
            print("  --> No motion/occupancy targets detected in range.")
        else:
            for tgt in radar.targets:
                spd = tgt["speed_cms"]
                if spd > 0:
                    motion = f"+{spd} cm/s (Approaching)"
                elif spd < 0:
                    motion = f"{spd} cm/s (Moving Away)"
                else:
                    motion = "0 cm/s (Stationary)"

                sign_x = f"+{tgt['x_mm']}" if tgt['x_mm'] > 0 else f"{tgt['x_mm']}"
                print(
                    f"  --> Target #{tgt['id']}: "
                    f"X = {sign_x:>6} mm | Y = {tgt['y_mm']:>5} mm | "
                    f"Dist = {tgt['dist_m']:.2f} m | Angle = {tgt['angle_deg']:>5.1f}\u00b0 | "
                    f"Speed = {motion} | Res = {tgt['res_mm']} mm"
                )

        lvl = fan_state["level"]
        rpm = fan_state["rpm"]
        mode = fan_state["mode"]
        pkt = fan_state["last_pkt"]
        print(f"[STATUS] Fan Level: {lvl} ({rpm} RPM) | Light Mode: {mode} | Last IR: {pkt} | Uptime: {uptime_sec:.1f}s")
        print("=" * 68)

    # --- 2. STRUCTURED JSON TELEMETRY STREAM ---
    if OUTPUT_MODE in ("JSON", "BOTH"):
        # Format target array JSON
        tgts_json = "[" + ",".join([
            '{"id":%d,"x_mm":%d,"y_mm":%d,"dist_m":%.2f,"speed_cms":%d,"res_mm":%d,"angle_deg":%.1f}' % (
                tgt["id"], tgt["x_mm"], tgt["y_mm"], tgt["dist_m"],
                tgt["speed_cms"], tgt["res_mm"], tgt["angle_deg"]
            )
            for tgt in radar.targets
        ]) + "]"

        telem_json = (
            '{"type":"telemetry","uptime_ms":%d,'
            '"env":{"temp_c":%.2f,"rh_pct":%.2f,"heat_index_c":%.1f,"dew_point_c":%.1f,"connected":%s},'
            '"radar":{"connected":%s,"total_frames":%d,"targets":%s},'
            '"fan":{"level":%d,"rpm":%d,"counts":%d,"mode":%d,"last_packet":"%s"}}\n'
        ) % (
            int(uptime_sec * 1000),
            t, h, hi, dp, "true" if sensor.connected else "false",
            "true" if radar.connected else "false", radar.total_frames, tgts_json,
            fan_state["level"], fan_state["rpm"], fan_state["counts"], fan_state["mode"], fan_state["last_pkt"]
        )
        sys.stdout.write(telem_json)


# =============================================================================
# 5. MAIN LOOP & COMMAND BRIDGE
# =============================================================================
def main():
    print("\n======================================================================")
    print(" NodeVAYU RP2040 Supervisor - Sensor & mmWave Radar Engine")
    print("======================================================================")
    print(f" [PIN] IR TX Pin    : GPIO {PIN_IR_TX} (PWM 38 kHz)")
    print(f" [PIN] I2C Bus      : I2C1 (GP{PIN_I2C_SDA} SDA, GP{PIN_I2C_SCL} SCL @ 100 kHz)")
    print(f" [PIN] Radar UART   : UART0 (GP{PIN_RADAR_TX} TX, GP{PIN_RADAR_RX} RX @ {RADAR_BAUDRATE} bps)")
    print(f" [CFG] Output Mode  : {OUTPUT_MODE}")
    print("======================================================================")

    # 1. Initialize IR Actuator
    ir = IRActuator(PIN_IR_TX)

    # 2. Initialize I2C Bus and HTU21D
    try:
        i2c = I2C(1, sda=Pin(PIN_I2C_SDA), scl=Pin(PIN_I2C_SCL), freq=100000)
        sensor = TempHumidSensor(i2c)
        if sensor.connected:
            print(f" [I2C] HTU21D (0x40): CONNECTED (T={sensor.temp_c}\u00b0C, RH={sensor.rh}%)")
        else:
            print(f" [I2C] HTU21D (0x40): NOT DETECTED (Scan found: {[hex(x) for x in i2c.scan()]})")
    except Exception as e:
        print(f" [I2C] Error initializing I2C1: {e}")
        sensor = TempHumidSensor(None)

    # 3. Initialize UART0 for HLK-LD2450
    try:
        uart0 = UART(0, baudrate=RADAR_BAUDRATE, tx=Pin(PIN_RADAR_TX), rx=Pin(PIN_RADAR_RX), rxbuf=1024)
        print(f" [UART] UART0 initialized @ {RADAR_BAUDRATE} bps with 1024-byte RX buffer")
    except Exception:
        uart0 = UART(0, baudrate=RADAR_BAUDRATE, tx=Pin(PIN_RADAR_TX), rx=Pin(PIN_RADAR_RX))
        print(f" [UART] UART0 initialized @ {RADAR_BAUDRATE} bps (standard buffer)")

    radar = RadarLD2450(uart0)

    # Initial Fan State
    fan_state = {
        "level": 3,
        "counts": 330,
        "rpm": 1050,
        "mode": 1,
        "last_pkt": "0xAF02E003"
    }

    # Transmit boot command to fan (Level 3 preset)
    try:
        init_pkt = ir.encode(ir.CMD_SET_LEVEL, 3)
        ir.transmit(init_pkt, repeats=2)
    except Exception:
        pass

    # Poller for non-blocking stdin commands from USB CDC
    poller = select.poll()
    poller.register(sys.stdin, select.POLLIN)

    boot_time = time.ticks_ms()
    last_telem_out = 0
    input_line_buf = ""

    print(" [STATUS] Supervisor loop running. Streaming telemetry...\n")

    while True:
        now = time.ticks_ms()

        # Update sensor and radar drivers
        sensor.update()
        radar.update()

        # Check for incoming serial commands via stdin
        if poller.poll(0):
            ch = sys.stdin.read(1)
            if ch:
                if ch in ('\n', '\r'):
                    cmd_line = input_line_buf.strip()
                    input_line_buf = ""
                    if cmd_line:
                        try:
                            parts = cmd_line.split()
                            verb = parts[0].lower()

                            # Fan Level Command ("level 0" to "level 6")
                            if verb == "level" and len(parts) > 1:
                                lvl = int(parts[1])
                                if 1 <= lvl <= 6:
                                    fan_state["level"] = lvl
                                    fan_state["counts"] = ir.PRESETS[lvl]
                                    fan_state["rpm"] = round((ir.PRESETS[lvl] * 1450) / 511)
                                    pkt = ir.encode(ir.CMD_SET_LEVEL, lvl)
                                    fan_state["last_pkt"] = "0x%08X" % pkt
                                    ir.transmit(pkt)
                                elif lvl == 0:
                                    fan_state["level"] = 0
                                    fan_state["counts"] = 0
                                    fan_state["rpm"] = 0
                                    pkt = ir.encode(ir.CMD_ALL_OFF, 0)
                                    fan_state["last_pkt"] = "0x%08X" % pkt
                                    ir.transmit(pkt)

                            # Fan Raw Speed Command ("speed 0" to "speed 511")
                            elif verb == "speed" and len(parts) > 1:
                                spd = max(0, min(511, int(parts[1])))
                                fan_state["counts"] = spd
                                fan_state["rpm"] = round((spd * 1450) / 511)
                                pkt = ir.encode(ir.CMD_SET_RAW_SPEED, spd & 0xFF, (spd >> 8) & 0x01)
                                fan_state["last_pkt"] = "0x%08X" % pkt
                                ir.transmit(pkt)

                            # Turn Fan OFF
                            elif verb in ("off", "stop"):
                                fan_state["level"] = 0
                                fan_state["counts"] = 0
                                fan_state["rpm"] = 0
                                pkt = ir.encode(ir.CMD_ALL_OFF, 0)
                                fan_state["last_pkt"] = "0x%08X" % pkt
                                ir.transmit(pkt)

                            # Turn Fan ON
                            elif verb in ("on", "start"):
                                if fan_state["level"] == 0:
                                    fan_state["level"] = 3
                                    fan_state["counts"] = 330
                                    fan_state["rpm"] = 1050
                                pkt = ir.encode(ir.CMD_POWER_ON, 0)
                                fan_state["last_pkt"] = "0x%08X" % pkt
                                ir.transmit(pkt)

                            # Toggle Fan Power
                            elif verb in ("toggle", "power"):
                                if fan_state["counts"] > 0:
                                    fan_state["counts"] = 0
                                    fan_state["rpm"] = 0
                                    fan_state["level"] = 0
                                else:
                                    fan_state["level"] = 3
                                    fan_state["counts"] = 330
                                    fan_state["rpm"] = 1050
                                pkt = ir.encode(ir.CMD_TOGGLE_POWER, 0)
                                fan_state["last_pkt"] = "0x%08X" % pkt
                                ir.transmit(pkt)

                            # LED Lighting Mode ("mode 0" to "mode 5")
                            elif verb == "mode" and len(parts) > 1:
                                m = int(parts[1])
                                if 0 <= m <= 5:
                                    fan_state["mode"] = m
                                    pkt = ir.encode(ir.CMD_SET_LIGHT_MODE, m)
                                    fan_state["last_pkt"] = "0x%08X" % pkt
                                    ir.transmit(pkt)

                            # Optical Carrier Burst Test ("carrier 500")
                            elif verb == "carrier":
                                ms = int(parts[1]) if len(parts) > 1 else 1000
                                ir.burst_carrier(ms)

                        except Exception:
                            pass
                else:
                    input_line_buf += ch

        # Emit Telemetry Line every TELEM_INTERVAL_MS (e.g. 300ms)
        if time.ticks_diff(now, last_telem_out) >= TELEM_INTERVAL_MS:
            last_telem_out = now
            uptime_sec = time.ticks_diff(now, boot_time) / 1000.0
            print_telemetry(sensor, radar, fan_state, uptime_sec)

        time.sleep_ms(15)


if __name__ == "__main__":
    main()
