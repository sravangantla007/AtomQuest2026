"""
===============================================================================
 NodeVAYU — Predictive Machine Learning & Control Model (model.py)
 Project: atomQUEST 2026 | Track 1: Air, Reimagined for the Next Decade
 Repository: https://github.com/sravangantla007/AtomQuest2026

 Description:
  Clean user workspace for developing, training, and running the NodeVAYU
  climate intelligence model.

 Methods:
  - predict(telemetry) -> int:
      Calculates optimal fan speed (0-511 counts) based on live room climate
      and mmWave radar occupancy.
  - learn(user_speed, telemetry_context) -> None:
      Invoked whenever the user overrides the fan speed via the Phone Remote
      or Dashboard, enabling online preference tuning and reinforcement learning.
===============================================================================
"""

import math


class NodeVayuModel:
    # Deadband threshold: Only dispatch a new hardware command to the fan if the
    # predicted speed changes by at least this many counts (0 to 511).
    # Tune this threshold right here to balance responsiveness vs. motor IR spam.
    min_speed_change: int = 15

    current_speed: int = 0  # Current fan speed counts (0 to 511)

    # -------------------------------------------------------------------------
    # Spatial Geometry Configuration (Meters)
    # -------------------------------------------------------------------------
    # 1. Physical location of the ceiling fan in the room coordinate space.
    #    Sensor is mounted at (0.0, 0.0) on the wall/ceiling.
    #    X: [-3.0 to +3.0] meters (lateral)
    #    Y: [0.0 to 4.0] meters (depth away from sensor)
    fan_location: dict = {"x": -0.2, "y": 1.8}

    # 2. Custom active comfort / occupancy zone defined by arbitrary (x, y) vertices.
    #    Define any polygon with arbitrary number of points [[x1, y1], [x2, y2], ...]
    #    The Web GUI will render this polygon live on the Cartesian room grid.
    zone_polygon: list = [
        [-1.8, 0],
        [1.1, 0],
        [1.1, 2.5],
        [-1.8, 2.5]
    ]

    # -------------------------------------------------------------------------
    # Adaptive Heuristic Model Parameters (Linear Model, Pure Math)
    # Formula:
    #   speed = base_speed + t_gain * (T_eff - t_offset) + d_gain * (d_fan - d_offset)
    # -------------------------------------------------------------------------
    t_offset: float = 29.8       # Reference temperature setpoint in °C (requested: 29°C)
    t_gain: float = 20.0       # Temperature slope (counts per °C above/below t_offset)

    d_offset: float = 0        # Reference distance from fan in meters
    d_gain: float = 50.0         # Distance slope (counts per meter further from fan)

    base_speed: int = 200        # Base throttle counts at t_offset & d_offset (~L3, ~1050 RPM)
    min_active_speed: int = 200  # Minimum running speed (L1 stall boundary)
    max_active_speed: int = 511  # Maximum running speed (L6 Turbo)

    # Runtime state tracking for GUI telemetry & logging
    last_zone_occupied: bool = False
    last_target_fan_dist: float | None = None

    def is_point_in_zone(self, x: float, y: float) -> bool:
        """Ray-casting algorithm: checks if coordinate (x, y) is inside zone_polygon."""
        poly = self.zone_polygon
        if not poly or len(poly) < 3:
            return True
        n = len(poly)
        inside = False
        p1x, p1y = poly[0]
        for i in range(n + 1):
            p2x, p2y = poly[i % n]
            if y > min(p1y, p2y):
                if y <= max(p1y, p2y):
                    if x <= max(p1x, p2x):
                        if p1y != p2y:
                            xinters = (y - p1y) * (p2x - p1x) / (p2y - p1y) + p1x
                        if p1x == p2x or x <= xinters:
                            inside = not inside
            p1x, p1y = p2x, p2y
        return inside

    def __init__(self):
        """Initialize your model weights, polynomial coefficients, or ML buffers here."""
        self.learning_samples = []

    def predict(self, telemetry: dict) -> int:
        """
        Autonomous Inference Method.
        Adaptive linear regression based on effective temperature and distance from fan.
        """
        targets = telemetry.get("targets", [])
        hi = telemetry.get("heat_index")
        temp = telemetry.get("temp")

        # 1. Effective temperature selection (Heat Index preferred, fallback to temp)
        t_eff = hi if (hi is not None and hi > 10.0) else (temp if (temp is not None and temp > 10.0) else self.t_offset)

        # 2. Within-Zone Detection & Distance Calculation
        fan_x = self.fan_location.get("x", 0.0)
        fan_y = self.fan_location.get("y", 3.0)

        targets_in_zone = []
        for tgt in targets:
            raw_x = tgt.get("x", tgt.get("x_mm", 0.0))
            raw_y = tgt.get("y", tgt.get("y_mm", 0.0))
            # Convert mm to meters if needed
            x_m = (raw_x / 1000.0) if abs(raw_x) > 20 else float(raw_x)
            y_m = (raw_y / 1000.0) if abs(raw_y) > 20 else float(raw_y)
            # Flipped X to match room coordinate space
            x_room = -x_m
            y_room = y_m

            # Check if point is inside zone_polygon
            if self.is_point_in_zone(x_room, y_room):
                dist_fan = math.sqrt((x_room - fan_x) ** 2 + (y_room - fan_y) ** 2)
                targets_in_zone.append({
                    "id": tgt.get("id", 1),
                    "x_room": x_room,
                    "y_room": y_room,
                    "dist_fan": dist_fan
                })

        # 3. Decision Logic:
        # If no targets are in the comfort zone, fan turns off (speed = 0)
        if not targets_in_zone:
            self.last_zone_occupied = False
            self.last_target_fan_dist = None
            self.current_speed = 0
            return 0

        # Zone is occupied: pick primary target (closest to fan)
        primary_target = min(targets_in_zone, key=lambda t: t["dist_fan"])
        d_fan = primary_target["dist_fan"]
        self.last_zone_occupied = True
        self.last_target_fan_dist = round(d_fan, 2)

        # 4. Adaptive Linear Regression Formula (Pure Math, No ML Libraries):
        #    speed = base_speed + t_gain * (t_eff - t_offset) + d_gain * (d_fan - d_offset)
        temp_term = self.t_gain * (t_eff - self.t_offset)
        dist_term = self.d_gain * (d_fan - self.d_offset)
        raw_speed = self.base_speed + temp_term + dist_term

        # Clamp between min_active_speed (L1: 200 counts) and max_active_speed (L6: 511 counts)
        clamped_speed = max(self.min_active_speed, min(self.max_active_speed, int(round(raw_speed))))
        self.current_speed = clamped_speed
        return clamped_speed

    def learn(self, user_speed: int, telemetry_context: dict) -> None:
        """
        Online Learning & Preference Tuning Method.
        Softly updates base_speed when the user overrides fan speed.
        """
        self.current_speed = user_speed
        if user_speed == 0:
            print("[MODEL LEARN] User powered OFF fan.")
            return

        hi = telemetry_context.get("heat_index")
        temp = telemetry_context.get("temp")
        t_eff = hi if (hi is not None and hi > 10.0) else (temp if (temp is not None and temp > 10.0) else self.t_offset)

        d_fan = self.last_target_fan_dist
        if d_fan is None and telemetry_context.get("targets"):
            try:
                fan_x = self.fan_location.get("x", -0.2)
                fan_y = self.fan_location.get("y", 1.8)
                dists = []
                for tgt in telemetry_context["targets"]:
                    raw_x = tgt.get("x", tgt.get("x_mm", 0.0))
                    raw_y = tgt.get("y", tgt.get("y_mm", 0.0))
                    x_m = (raw_x / 1000.0) if abs(raw_x) > 20 else float(raw_x)
                    y_m = (raw_y / 1000.0) if abs(raw_y) > 20 else float(raw_y)
                    if self.is_point_in_zone(-x_m, y_m):
                        dists.append(math.sqrt((-x_m - fan_x) ** 2 + (y_m - fan_y) ** 2))
                if dists:
                    d_fan = min(dists)
                    self.last_target_fan_dist = round(d_fan, 2)
            except Exception:
                pass
        if d_fan is None:
            d_fan = self.d_offset

        # Calculate implied base speed from user preference:
        temp_term = self.t_gain * (t_eff - self.t_offset)
        dist_term = self.d_gain * (d_fan - self.d_offset)
        implied_base = user_speed - temp_term - dist_term

        # Directly adapt baseline so model prediction matches user input exactly:
        old_base = self.base_speed
        self.base_speed = max(0, min(self.max_active_speed, int(round(implied_base))))

        print(f"[MODEL LEARN] User setpoint: {user_speed} counts | T_eff: {t_eff:.1f}°C | d_fan: {d_fan:.2f}m")
        print(f"[MODEL LEARN] Baseline updated: {old_base} -> {self.base_speed} counts")

        self.learning_samples.append({
            "target_speed": user_speed,
            "t_eff": t_eff,
            "d_fan": d_fan,
            "updated_base": self.base_speed
        })


# =============================================================================
# ENTRY POINT
# =============================================================================
if __name__ == "__main__":
    from backend import NodeVayuBackend

    # Instantiate model and bind to the backend infrastructure
    model = NodeVayuModel()
    server = NodeVayuBackend(model=model)

    # Starts the web server (port 8000), serial watchdog, and WebSocket hub
    server.start()
