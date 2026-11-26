# NodeVAYU WebSocket Protocol Specification

This document defines the WebSocket communication contract between **`model.py`** (the local core Python intelligence node) and the two web clients:
1. **Desktop Dashboard** (`dashboard/index.html`)
2. **Mobile Phone Remote** (`dashboard/remote.html`)

---

## 1. Connection Architecture

- **Transport:** WebSocket (`ws://<ip>:<port>/ws`)
- **Port:** Typically `8000` (e.g., `ws://10.30.36.5:8000/ws` over Wi-Fi, or `ws://localhost:8000/ws` locally).
- **Encoding:** UTF-8 encoded JSON strings.
- **Direction:** Full-duplex.
  - `model.py` $\rightarrow$ Web Clients: Periodic Telemetry Push (3 to 5 Hz).
  - Remote / Dashboard $\rightarrow$ `model.py`: Event-driven Commands (throttled $\le 10$ Hz).

---

## 2. Downstream Messages (`model.py` $\rightarrow$ Web Clients)

### 2.1 Live Telemetry Packet (`"type": "telemetry"`)
Broadcasted periodically whenever new sensor, radar, or fan state is available.

```json
{
  "type": "telemetry",
  "temp": 29.83,
  "rh": 70.39,
  "heat_index": 35.6,
  "targets": [
    {
      "id": 1,
      "x": -350,
      "y": 2100,
      "dist": 2.13,
      "speed": -15
    }
  ],
  "radar": {
    "connected": true,
    "total_frames": 1420
  },
  "fan": {
    "level": 3,
    "counts": 330,
    "rpm": 1050,
    "mode": 1,
    "last_pkt": "0xAF02E003"
  }
}
```

#### Field Definitions:
| Key | Type | Description |
| :--- | :--- | :--- |
| `temp` | Float | Ambient temperature in °C (from HW-220 / HTU21D) |
| `rh` | Float | Relative humidity in % (0.0 to 100.0) |
| `heat_index` | Float | Calculated apparent temperature in °C |
| `targets` | Array | Detected radar targets from HLK-LD2450 |
| `targets[i].id` | Int | Target tracking slot (1, 2, or 3) |
| `targets[i].x` | Int | Lateral distance in millimeters relative to boresight |
| `targets[i].y` | Int | Forward distance in millimeters |
| `targets[i].dist`| Float | Computed distance in meters ($r = \sqrt{x^2 + y^2} / 1000$) |
| `targets[i].speed`| Int | Radial velocity in cm/s (negative = approaching, positive = receding) |
| `radar.connected`| Bool | `true` if valid 30-byte radar frames are arriving |
| `fan.level` | Int | Calibrated preset level ($0 \dots 6$) |
| `fan.counts` | Int | 9-bit PWM throttle counts ($0 \dots 511$) |
| `fan.rpm` | Int | Fan speed ($0 \dots 1450$ RPM) |
| `fan.mode` | Int | Active LED lighting mode ($0 \dots 5$) |
| `fan.last_pkt` | String | Hex representation of 32-bit optical IR frame |

---

## 3. Upstream Messages (Web Clients $\rightarrow$ `model.py`)

Sent when the user adjusts the speed dial, presses power, selects a preset, or switches lighting modes.

### 3.1 Continuous Speed Adjustment (Dial / Slider)
```json
{
  "type": "command",
  "cmd": "speed",
  "val": 330
}
```
- `val`: Integer between `0` and `511` (9-bit DRV10983 throttle).

### 3.2 Discrete Preset Level
```json
{
  "type": "command",
  "cmd": "level",
  "val": 3
}
```
- `val`: Integer between `0` and `6`:
  - `0`: Coast to stop / OFF (`counts: 0`)
  - `1`: Gentle Breeze (`counts: 200`, ~650 RPM)
  - `2`: Low-Medium (`counts: 265`, ~900 RPM)
  - `3`: Medium (`counts: 330`, ~1050 RPM)
  - `4`: Medium-High (`counts: 395`, ~1200 RPM)
  - `5`: High (`counts: 455`, ~1350 RPM)
  - `6`: Turbo Full Throttle (`counts: 511`, ~1450 RPM)

### 3.3 Power Toggle / Turn Off
```json
{
  "type": "command",
  "cmd": "off",
  "val": 0
}
```
```json
{
  "type": "command",
  "cmd": "on",
  "val": 3
}
```

### 3.4 Lighting / HUD Mode
```json
{
  "type": "command",
  "cmd": "mode",
  "val": 1
}
```
- `val`: Mode index ($0 \dots 5$).

---

## 4. Error & Status Messages

If `model.py` encounters a hardware or serial disconnect:
```json
{
  "type": "status",
  "level": "error",
  "msg": "RP2040 serial link lost on COM11"
}
```
The Dashboard Live Console automatically displays these with a prominent `[ERR]` tag.
