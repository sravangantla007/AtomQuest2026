# NodeVAYU — Autonomous Climate Intelligence Node

**Event:** atomQUEST 2026 | Track 1: Air, Reimagined for the Next Decade  
**Author:** Gantla Venkata Sravan (EE24B013), Dept. of Electrical Engineering, IIT Tirupati  
**Repository:** [github.com/sravangantla007/AtomQuest2026](https://github.com/sravangantla007/AtomQuest2026)

---

## Overview

**NodeVAYU** transforms an off-the-shelf **Atomberg Renesa BLDC ceiling fan** into a fully autonomous, remote-free climate intelligence node. No cloud, no proprietary app — just physics-driven adaptive comfort.

```
┌──────────────────────────────────────────────────────────┐
│          NodeVAYU Edge AI Supervisor (RP2040 Pico)       │
│                                                          │
│  ┌─────────────────┐  ┌──────────────────┐              │
│  │ 24 GHz FMCW     │  │ HTU21D Temp/RH   │              │
│  │ Radar HLK-LD2450│  │ Sensor (I2C)     │              │
│  │ (UART @ 256kbps)│  │                  │              │
│  └────────┬────────┘  └───────┬──────────┘              │
│           └──────────┬────────┘                          │
│                      ▼                                   │
│           Adaptive Linear Control Model                  │
│  speed = base + t_gain·(T_eff − T₀) + d_gain·(d − d₀)  │
│                      │                                   │
│          38 kHz Hardware PWM IR Transmitter (GPIO 16)    │
└──────────────────────┬───────────────────────────────────┘
                       │  Custom 32-bit IR Protocol (Address 0xAF)
                       ▼
┌──────────────────────────────────────────────────────────┐
│          Atomberg Fan Controller (STM8S003F3)            │
│                                                          │
│  Custom C firmware (replaces factory code)               │
│  TI DRV10983 3-Phase BLDC Driver (I2C @ 0x52)           │
│  9-bit continuous speed (0–511 counts → 0–1450 RPM)     │
│  EEPROM state retention, 4-bit CRC, safety latches       │
└──────────────────────────────────────────────────────────┘
                       │
                       ▼
         USB Serial ↔ Python Backend (port 8000)
         ┌─────────────────────────────────────┐
         │  Desktop Dashboard  http://<ip>:8000 │
         │  Phone Remote      http://<ip>:8000/remote │
         └─────────────────────────────────────┘
```

---

## Competition Reports

| Round | Report |
|:---:|:---|
| **Round 3** | [`atomQUEST2026_NodeVAYU_IITTirupati_Track1_R3_Report.pdf`](atomQUEST2026_NodeVAYU_IITTirupati_Track1_R3_Report.pdf) |
| **Round 2** | [`atomquest_NodeVayu_Sravan_Round_2_Report.pdf`](atomquest_NodeVayu_Sravan_Round_2_Report.pdf) |

---

## Project Architecture — Three Layers

### Layer 1 — Custom Fan Firmware (`firmware/stm8_fan_controller/`)
Silicon reverse engineering of the Atomberg Renesa fan controller (STM8S003F3):
- Dumped factory Flash, EEPROM, and option bytes via ST-Link/SWIM
- Fully disassembled and annotated original machine code
- Wrote **new C firmware from scratch** replacing the factory code, adding:
  - Continuous 9-bit speed control (0–511 counts → 0–1450 RPM)
  - Custom 32-bit pulse-distance IR protocol with 4-bit CRC (address `0xAF`)
  - Wear-free EEPROM state retention
  - Sub-millisecond hardware safety latches
  - 6-LED circular HUD feedback

### Layer 2 — RP2040 Edge Supervisor (`firmware/rp2040_supervisor/`, `main.py`)
MicroPython firmware running on a Raspberry Pi Pico:
- **`sensors.py`** (deployed as `main.py` on Pico): Production supervisor — parses HLK-LD2450 24 GHz radar frames, reads HTU21D temperature/humidity, computes heat index & dew point, streams 2 Hz JSON telemetry over USB serial
- **`IR.py`**: IR command encoder/transmitter — 38 kHz hardware PWM, full protocol command set
- **`main.py`** (repo root): Full-featured interactive test bench for hardware verification

### Layer 3 — PC Backend & Web Interface (`backend.py`, `model.py`, `dashboard/`)
Python async server bridging hardware to browser:
- **`model.py`**: Adaptive linear control model — `speed = base + t_gain·(T_eff − T₀) + d_gain·(d − d₀)`. Online learning via `learn()` instantly adapts `base_speed` to match user preferences. Entry point to start the full system.
- **`backend.py`**: aiohttp async server on port 8000. Manages USB serial to RP2040, 1 Hz max command rate to fan, WebSocket hub broadcasting 2 Hz telemetry to all connected clients, 3-second user override protection preventing autonomous control from fighting manual inputs.
- **`dashboard/index.html`**: Desktop debug console — radar spatial display, T/RH sparklines, fan actuator HUD, model prediction bar, live JSON packet log.
- **`dashboard/remote.html`**: Mobile phone remote — touch rotary speed dial, preset levels, lighting modes, climate peek cards.

---

## Hardware Wiring (RP2040 Pico)

| Peripheral | Signal | GPIO | Physical Pin |
|:---|:---|:---:|:---:|
| **HLK-LD2450 Radar** | UART TX (→ Radar) | GP28 | 34 |
| | UART RX (← Radar) | GP29 | 35 |
| | VCC | VBUS (5V) | 40 |
| **HTU21D (HW-220)** | I2C SDA | GP26 | 31 |
| | I2C SCL | GP27 | 32 |
| | VCC | 3V3 OUT | 36 |
| **IR Transmitter** | 38 kHz PWM Out | GP16 | 21 |
| **Status LED** | Activity | GP25 / `LED` | — |

---

## Quick Start

### Prerequisites
```bash
pip install aiohttp pyserial
```

### Run the system
```bash
# 1. Flash sensors.py to the Pico as main.py using Thonny, mpremote, or the upload tool:
python tools/upload_to_pico.py

# 2. Start the backend (auto-detects Pico on COM port, serves on port 8000):
python model.py

# 3. Open in browser:
#    Desktop dashboard: http://localhost:8000/
#    Phone remote:      http://<your-pc-ip>:8000/remote
```

### Flash the custom STM8 fan firmware
> **Requires** an ST-Link V2 programmer connected to the fan's SWIM header.

```bash
# Flash NodeVAYU custom firmware:
stm8flash -c stlinkv2 -p stm8s003f3 -w binaries/nodevayu_release/nodevayu_fan_firmware.hex

# Revert to original factory firmware:
stm8flash -c stlinkv2 -p stm8s003f3 -w binaries/factory_dumps/fan_firmware_original.bin
```

---

## Repository Structure

```
AtomQuest2026/
│
├── model.py                        ← START HERE: Entry point, adaptive control model
├── backend.py                      ← aiohttp server, serial bridge, WebSocket hub
├── main.py                         ← Interactive RP2040 hardware test bench (run on Pico)
├── verify_hardware.py              ← Hardware diagnostics CLI
│
├── dashboard/
│   ├── index.html                  ← Desktop dashboard (radar, sensor, fan HUD, log console)
│   └── remote.html                 ← Mobile phone rotary remote
│
├── firmware/
│   ├── rp2040_supervisor/
│   │   ├── sensors.py              ← Production Pico firmware (deploy as main.py on Pico)
│   │   └── IR.py                   ← IR protocol encoder/transmitter library
│   └── stm8_fan_controller/
│       ├── src/main.c              ← Custom STM8 fan controller firmware (C, PlatformIO)
│       ├── src/drv10983.c          ← TI DRV10983 BLDC driver interface
│       └── include/drv10983.h
│
├── binaries/
│   ├── factory_dumps/              ← Original Atomberg firmware, EEPROM, option bytes, disassembly
│   └── nodevayu_release/           ← Compiled NodeVAYU STM8 firmware (.bin, .hex, .elf, .map)
│
├── captures/
│   ├── logic_traces/               ← Saleae Logic .sal I2C captures (motor startup, bench, power-cut)
│   └── csv/                        ← Decoded I2C register transaction logs (DRV10983 at 0x52)
│
├── docs/
│   ├── NODEVAYU_IR_INTERFACE_SPEC.md    ← IR protocol ICD (32-bit frame, timing, CRC-4)
│   ├── NODEVAYU_UART_PROTOCOL_SPEC.md  ← UART JSON telemetry protocol spec
│   ├── NODEVAYU_WEBSOCKET_SPEC.md      ← WebSocket message protocol spec
│   └── REVERSE_ENGINEERING.md          ← Silicon teardown technical dossier
│
├── tools/
│   ├── upload_to_pico.py           ← Uploads sensors.py to Pico flash as main.py
│   ├── ir_tx.py                    ← Standalone MicroPython IR transmitter script
│   ├── test_ir.py                  ← IR hardware diagnostic & verification tool
│   ├── live_ir_debugger.py         ← Real-time IR signal scope
│   ├── analyze_i2c.py              ← I2C capture parser
│   └── parse_map.py                ← Linker map memory analyzer
│
└── atomQUEST2026_NodeVAYU_IITTirupati_Track1_R3_Report.pdf   ← Round 3 Report
    atomquest_NodeVayu_Sravan_Round_2_Report.pdf               ← Round 2 Report
```

---

## Binary Artifacts

### Factory Baseline (Original Atomberg)
| File | Description |
|:---|:---|
| `binaries/factory_dumps/fan_firmware_original.bin` | 8 KB Flash dump (`0x8000`–`0x9FFF`) via ST-Link SWIM |
| `binaries/factory_dumps/fan_eeprom_original.bin` | 128 B EEPROM dump (`0x4000`–`0x407F`) |
| `binaries/factory_dumps/fan_opt.bin` | Option bytes (`0x4800`–`0x483F`) |
| `binaries/factory_dumps/fan_firmware_disassembly.asm` | ~202 KB annotated assembly disassembly |

### NodeVAYU Release (Custom Firmware)
| File | Description |
|:---|:---|
| `binaries/nodevayu_release/nodevayu_fan_firmware.hex` | Intel HEX — flash with `stm8flash` |
| `binaries/nodevayu_release/nodevayu_fan_firmware.bin` | Raw binary image |
| `binaries/nodevayu_release/nodevayu_fan_firmware.elf` | ELF with full debug symbols |
| `binaries/nodevayu_release/nodevayu_fan_firmware.map` | Linker map — 96.8% Flash, 28.5% RAM |

---

## Technical References

- [`docs/NODEVAYU_IR_INTERFACE_SPEC.md`](docs/NODEVAYU_IR_INTERFACE_SPEC.md) — IR hardware ICD (32-bit frame structure, pulse timing, 4-bit CRC algorithm, full command set)
- [`docs/NODEVAYU_UART_PROTOCOL_SPEC.md`](docs/NODEVAYU_UART_PROTOCOL_SPEC.md) — UART JSON telemetry protocol (2 Hz stream format)
- [`docs/NODEVAYU_WEBSOCKET_SPEC.md`](docs/NODEVAYU_WEBSOCKET_SPEC.md) — WebSocket message protocol (telemetry push & command receive)
- [`docs/REVERSE_ENGINEERING.md`](docs/REVERSE_ENGINEERING.md) — Full silicon reverse engineering dossier
