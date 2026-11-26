# NodeVAYU Web Interfaces

This directory contains the two client web applications for the **NodeVAYU Climate Intelligence System**:

1. **`index.html` (Desktop Dashboard & Debug Console)**
   - **Real-Time Environment Metrics:** Live Temperature (°C / °F), Relative Humidity (%), and Heat Index apparent temperature with time-series historical trend sparklines.
   - **24 GHz mmWave Radar Spatial Field:** Real-time solid-state 2D radar display ($\pm 60^\circ$ FOV, 0 to 6 meters) rendering target points, distance labels, and velocity vectors.
   - **Actuator & Throttle HUD:** Full motor controls, continuous 9-bit PWM throttle bar ($0 \dots 511$ counts), preset levels ($0 \dots 6$), and 32-bit optical IR frame inspector with CRC-4 confirmation.
   - **Live Packet Debug Console:** Dedicated real-time monospace terminal showing every raw packet exchanged with `model.py` (`[RX TELEM]`, `[TX CMD]`, `[SYS]`, `[ERR]`), complete with filters, pause auto-scroll, and JSON inspector.

2. **`remote.html` (Mobile Phone Remote)**
   - **Touch Rotary Speed Dial:** Ergonomic, mobile-first SVG circular dial designed for thumb control, mapping 0 to 511 counts smoothly with haptic feedback.
   - **Power & Presets:** Large primary power button, quick step buttons (`+` / `-`), and direct level presets (`OFF`, `L1`–`L5`, `Turbo`).
   - **Lighting Modes:** Instant selector for LED HUD modes (Speed Gauge, Stealth Dark, Night Light, Triangle, Beacon, Diagnostics).
   - **Live Climate Peek:** Compact cards displaying current room Temperature, Humidity, and Radar occupant presence right on your phone.
   - **Configurable WebSocket:** Tap the settings icon to configure or update the target WebSocket URL (defaults to auto-detecting `ws://<host>/ws`).

---

## How to Access

When running `model.py` (which serves these pages on port 8000):
- **On PC:** Open `http://localhost:8000/` (or double-click `index.html`)
- **On Phone (same Wi-Fi):** Open `http://<your-pc-ip>:8000/remote` (e.g. `http://10.30.36.5:8000/remote`)
