"""Write bed_exit_18x64_jst.kicad_pro: net classes sized for each net's current, DRC rules.

Starts from ../bed_exit_v2.kicad_pro so every KiCad 10 setting is present.

Track widths (1 oz outer copper; IPC-2221, 10 C rise: 0.2 mm ~0.7 A, 0.4 mm ~1.2 A, 0.6 mm ~1.6 A):
  Power_IN   VBUS, +5V              0.6 mm   up to 0.5 A (fuse hold current)
  Power      +3V3, +3.3VA, GND      0.4 mm   ESP32 Wi-Fi TX peaks ~0.35-0.5 A; GND also poured
                                             on both layers. 0.4 mm still fits the 0.45 mm
                                             SSOP-24 VCC pads without a clearance violation.
  USB        USB_DP, USB_DN         0.25 mm  12 Mbit/s full speed, kept as a short pair
  Default    rows, columns, signals 0.2 mm   rows <= ~12 mA, columns < 1 mA, logic
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "bed_exit_18x64_jst"
pro = json.loads((HERE.parent / "bed_exit_v2.kicad_pro").read_text())

pro["meta"]["filename"] = f"{NAME}.kicad_pro"
root_uuid = None
for line in (HERE / f"{NAME}.kicad_sch").read_text().splitlines()[:8]:
    if line.strip().startswith("(uuid"):
        root_uuid = line.split('"')[1]
        break
pro["sheets"] = [[root_uuid, "Root"]]
pro["boards"] = []

base = next(c for c in pro["net_settings"]["classes"] if c["name"] == "Default")


def cls(name, track, via_d, via_drill, prio, clearance=0.2):
    c = dict(base)
    c.update(name=name, track_width=track, clearance=clearance, via_diameter=via_d,
             via_drill=via_drill, priority=prio)
    return c


pro["net_settings"]["classes"] = [
    cls("Default", 0.2, 0.6, 0.3, 2147483647),
    cls("Power_IN", 0.6, 0.8, 0.4, 0),
    cls("Power", 0.4, 0.8, 0.4, 1),
    cls("USB", 0.25, 0.6, 0.3, 2),
]
pro["net_settings"]["netclass_assignments"] = None
pro["net_settings"]["netclass_patterns"] = (
    [{"netclass": "Power_IN", "pattern": n} for n in ("VBUS", "+5V")] +
    [{"netclass": "Power", "pattern": n} for n in ("+3V3", "+3.3VA", "GND")] +
    [{"netclass": "USB", "pattern": n} for n in ("/USB_DP", "/USB_DN")]
)
rules = pro["board"]["design_settings"]["rules"]
# OSH Park 2-layer: 6 mil (0.1524) trace/space, 5 mil (0.127) annular ring, 10 mil drill,
# copper 15 mil (0.381) from the board edge.
rules.update(min_clearance=0.16, min_track_width=0.16, min_via_diameter=0.5, min_via_annular_width=0.13,
             min_through_hole_diameter=0.3, min_copper_edge_clearance=0.4,
             min_hole_clearance=0.19, min_hole_to_hole=0.25)
# track/via size lists offered in the editor
ds = pro["board"]["design_settings"]
ds["track_widths"] = [0.0, 0.2, 0.25, 0.4, 0.6, 0.8]
ds["via_dimensions"] = [{"diameter": 0.0, "drill": 0.0}, {"diameter": 0.6, "drill": 0.3},
                        {"diameter": 0.8, "drill": 0.4}]
(HERE / f"{NAME}.kicad_pro").write_text(json.dumps(pro, indent=2) + "\n")
print("wrote", f"{NAME}.kicad_pro", "root sheet", root_uuid, file=sys.stderr)
