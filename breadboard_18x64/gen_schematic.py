"""Generate the KiCad schematic for the 18 x 64 breadboard build from netlist.json.

    python3 design.py          # writes netlist.json (the source of truth)
    python3 gen_schematic.py   # writes the .kicad_sch / .kicad_pro / bed_exit_bb.kicad_sym
    python3 gen_schematic.py --check   # also runs ERC, compares nets, exports PDF + SVG

Connectivity is by net labels on short stubs at pin ends (power uses power
symbols). Every pin in netlist.json that has a net gets that net; every pin with
no net gets a no-connect flag. Nothing electrical is typed in here by hand.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "bed_exit_18x64_breadboard"
SYMDIR = Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols")
KICAD_CLI = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"
NS = uuid.UUID("6b1d6a0e-2f7e-4d55-9a53-1f8e0c0b18a4")
ROOT_UUID = str(uuid.uuid5(NS, "root"))
G = 1.27  # grid

parts = json.loads((HERE / "netlist.json").read_text())
design_src = (HERE / "design.py").read_text()


def uid(*k) -> str:
    return str(uuid.uuid5(NS, "/".join(map(str, k))))


def q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def f(v: float) -> str:
    v = round(v, 4)
    return str(int(v)) if v == int(v) else f"{v:g}"


def snap(v: float) -> float:
    return round(round(v / G) * G, 4)


# --------------------------------------------------------------------------
# Library symbols
# --------------------------------------------------------------------------
PIN_RE = re.compile(
    r'\(pin (\w+) (\w+)\s*\(at ([-\d.]+) ([-\d.]+) (\d+)\)\s*\(length ([\d.]+)\).*?'
    r'\(name "((?:[^"\\]|\\.)*)".*?\(number "([^"]*)"', re.S)


def lib_block(lib: str, name: str) -> str:
    t = (SYMDIR / f"{lib}.kicad_sym").read_text()
    start = t.find(f'\n\t(symbol "{name}"\n')
    assert start >= 0, (lib, name)
    nxt = t.find('\n\t(symbol "', start + 5)
    blk = t[start + 1: nxt if nxt >= 0 else t.rfind("\n)")]
    assert "(extends" not in blk, f"{lib}:{name} uses extends"
    blk = blk.replace(f'(symbol "{name}"', f'(symbol "{lib}:{name}"', 1)
    return "\n".join("\t" + ln if ln else ln for ln in blk.split("\n"))


def pins_of(block: str) -> dict[str, dict]:
    out = {}
    for m in PIN_RE.finditer(block):
        typ, _, x, y, a, ln, nm, num = m.groups()
        out[num] = {"type": typ, "x": float(x), "y": float(y), "angle": int(a), "name": nm}
    return out


def devboard_symbol() -> str:
    """Custom ESP32-S3-DevKitC-1: J1 (pins 1-22) on the left, J3 (23-44) on the right."""
    a1 = parts["A1"]["pins"]
    lines = []
    for n in range(1, 45):
        left = n <= 22
        k = n - 1 if left else n - 23
        y = 26.67 - k * 2.54
        x, ang = (-17.78, 0) if left else (17.78, 180)
        lines.append(
            f'\t\t\t\t(pin passive line\n\t\t\t\t\t(at {f(x)} {f(y)} {ang})\n\t\t\t\t\t(length 2.54)\n'
            f'\t\t\t\t\t(name {q(a1[str(n)]["name"])}\n\t\t\t\t\t\t(effects\n\t\t\t\t\t\t\t(font\n'
            f'\t\t\t\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t\t\t\t)\n\t\t\t\t\t\t)\n\t\t\t\t\t)\n'
            f'\t\t\t\t\t(number "{n}"\n\t\t\t\t\t\t(effects\n\t\t\t\t\t\t\t(font\n'
            f'\t\t\t\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t\t\t\t)\n\t\t\t\t\t\t)\n\t\t\t\t\t)\n\t\t\t\t)')
    pins_txt = "\n".join(lines)

    def prop(k, v, x, y, hide=False):
        h = "\n\t\t\t(hide yes)" if hide else ""
        return (f'\t\t(property {q(k)} {q(v)}\n\t\t\t(at {f(x)} {f(y)} 0)\n\t\t\t(show_name no)\n'
                f'\t\t\t(do_not_autoplace no){h}\n\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1.27 1.27)\n'
                f'\t\t\t\t)\n\t\t\t)\n\t\t)')

    body = (
        '\t(symbol "ESP32-S3-DevKitC-1"\n'
        '\t\t(pin_names\n\t\t\t(offset 1.016)\n\t\t)\n'
        '\t\t(exclude_from_sim no)\n\t\t(in_bom yes)\n\t\t(on_board yes)\n\t\t(in_pos_files yes)\n'
        '\t\t(duplicate_pin_numbers_are_jumpers no)\n'
        + prop("Reference", "A", 0, 31.75) + "\n"
        + prop("Value", "ESP32-S3-DevKitC-1", 0, -31.75) + "\n"
        + prop("Footprint", "", 0, -34.29, True) + "\n"
        + prop("Datasheet", "https://docs.espressif.com/projects/esp-dev-kits/en/latest/esp32s3/"
               "esp32-s3-devkitc-1/user_guide.html", 0, -36.83, True) + "\n"
        + prop("Description", "ESP32-S3-DevKitC-1 devboard, 2x22 headers (J1, J3)", 0, -39.37, True) + "\n"
        '\t\t(symbol "ESP32-S3-DevKitC-1_0_1"\n'
        '\t\t\t(rectangle\n\t\t\t\t(start -15.24 29.21)\n\t\t\t\t(end 15.24 -29.21)\n'
        '\t\t\t\t(stroke\n\t\t\t\t\t(width 0.254)\n\t\t\t\t\t(type default)\n\t\t\t\t)\n'
        '\t\t\t\t(fill\n\t\t\t\t\t(type background)\n\t\t\t\t)\n\t\t\t)\n'
        '\t\t\t(text "J1"\n\t\t\t\t(at -12.7 30.48 0)\n\t\t\t\t(effects\n\t\t\t\t\t(font\n'
        '\t\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t\t)\n\t\t\t\t)\n\t\t\t)\n'
        '\t\t\t(text "J3"\n\t\t\t\t(at 12.7 30.48 0)\n\t\t\t\t(effects\n\t\t\t\t\t(font\n'
        '\t\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t\t)\n\t\t\t\t)\n\t\t\t)\n'
        '\t\t)\n'
        '\t\t(symbol "ESP32-S3-DevKitC-1_1_1"\n' + pins_txt + '\n\t\t)\n'
        '\t\t(embedded_fonts no)\n'
        '\t)'
    )
    return body


def bme_symbol() -> str:
    """4-pin BME280 I2C breakout: VIN, GND on the left; SCL, SDA on the right."""
    u8 = parts["U8"]["pins"]
    at = {"1": (-10.16, 2.54, 0), "2": (-10.16, -2.54, 0), "3": (10.16, 2.54, 180), "4": (10.16, -2.54, 180)}
    pins_txt = "\n".join(
        f'\t\t\t\t(pin passive line\n\t\t\t\t\t(at {f(x)} {f(y)} {ang})\n\t\t\t\t\t(length 2.54)\n'
        f'\t\t\t\t\t(name {q(u8[n]["name"])}\n\t\t\t\t\t\t(effects\n\t\t\t\t\t\t\t(font\n'
        f'\t\t\t\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t\t\t\t)\n\t\t\t\t\t\t)\n\t\t\t\t\t)\n'
        f'\t\t\t\t\t(number "{n}"\n\t\t\t\t\t\t(effects\n\t\t\t\t\t\t\t(font\n'
        f'\t\t\t\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t\t\t\t)\n\t\t\t\t\t\t)\n\t\t\t\t\t)\n\t\t\t\t)'
        for n, (x, y, ang) in at.items())

    def prop(k, v, x, y, hide=False):
        h = "\n\t\t\t(hide yes)" if hide else ""
        return (f'\t\t(property {q(k)} {q(v)}\n\t\t\t(at {f(x)} {f(y)} 0)\n\t\t\t(show_name no)\n'
                f'\t\t\t(do_not_autoplace no){h}\n\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1.27 1.27)\n'
                f'\t\t\t\t)\n\t\t\t)\n\t\t)')

    return (
        '\t(symbol "BME280_Module"\n'
        '\t\t(pin_names\n\t\t\t(offset 1.016)\n\t\t)\n'
        '\t\t(exclude_from_sim no)\n\t\t(in_bom yes)\n\t\t(on_board yes)\n\t\t(in_pos_files yes)\n'
        '\t\t(duplicate_pin_numbers_are_jumpers no)\n'
        + prop("Reference", "U", 0, 7.62) + "\n"
        + prop("Value", "BME280_Module", 0, -7.62) + "\n"
        + prop("Footprint", "", 0, -10.16, True) + "\n"
        + prop("Datasheet", "https://www.bosch-sensortec.com/products/environmental-sensors/"
               "humidity-sensors-bme280/", 0, -12.7, True) + "\n"
        + prop("Description", "BME280 temperature/humidity/pressure breakout, I2C, 4-pin", 0, -15.24, True) + "\n"
        '\t\t(symbol "BME280_Module_0_1"\n'
        '\t\t\t(rectangle\n\t\t\t\t(start -7.62 5.08)\n\t\t\t\t(end 7.62 -5.08)\n'
        '\t\t\t\t(stroke\n\t\t\t\t\t(width 0.254)\n\t\t\t\t\t(type default)\n\t\t\t\t)\n'
        '\t\t\t\t(fill\n\t\t\t\t\t(type background)\n\t\t\t\t)\n\t\t\t)\n'
        '\t\t)\n'
        '\t\t(symbol "BME280_Module_1_1"\n' + pins_txt + '\n\t\t)\n'
        '\t\t(embedded_fonts no)\n'
        '\t)'
    )


def conn_symbol(n: int) -> str:
    """Single-row connector in the style of KiCad's Connector_Generic, which stops at
    01x60. Pin 1 at the top, pins on the left, 2.54 mm pitch."""
    name = f"Conn_01x{n}"
    y1 = (n // 2 - 1) * 2.54
    yn = y1 - (n - 1) * 2.54

    def font(ind):
        return (f"{ind}(effects\n{ind}\t(font\n{ind}\t\t(size 1.27 1.27)\n{ind}\t)\n{ind})")

    def prop(k, v, y, hide=False):
        h = "\n\t\t\t(hide yes)" if hide else ""
        return (f'\t\t(property {q(k)} {q(v)}\n\t\t\t(at 0 {f(y)} 0)\n\t\t\t(show_name no)\n'
                f'\t\t\t(do_not_autoplace no){h}\n' + font("\t\t\t") + "\n\t\t)")

    def rect(x1, ya, x2, yb, width, fill):
        return (f"\t\t\t(rectangle\n\t\t\t\t(start {f(x1)} {f(ya)})\n\t\t\t\t(end {f(x2)} {f(yb)})\n"
                f"\t\t\t\t(stroke\n\t\t\t\t\t(width {width})\n\t\t\t\t\t(type default)\n\t\t\t\t)\n"
                f"\t\t\t\t(fill\n\t\t\t\t\t(type {fill})\n\t\t\t\t)\n\t\t\t)")

    graphics = [rect(-1.27, y1 + 1.27, 1.27, yn - 1.27, 0.254, "background")]
    pins = []
    for k in range(n):
        y = y1 - k * 2.54
        graphics.append(rect(-1.27, y + 0.127, 0, y - 0.127, 0.1524, "none"))
        pins.append(f"\t\t\t(pin passive line\n\t\t\t\t(at -5.08 {f(y)} 0)\n\t\t\t\t(length 3.81)\n"
                    f'\t\t\t\t(name "Pin_{k + 1}"\n' + font("\t\t\t\t\t") + "\n\t\t\t\t)\n"
                    f'\t\t\t\t(number "{k + 1}"\n' + font("\t\t\t\t\t") + "\n\t\t\t\t)\n\t\t\t)")
    return (
        f'\t(symbol "{name}"\n'
        '\t\t(pin_names\n\t\t\t(offset 1.016)\n\t\t\t(hide yes)\n\t\t)\n'
        '\t\t(exclude_from_sim no)\n\t\t(in_bom yes)\n\t\t(on_board yes)\n\t\t(in_pos_files yes)\n'
        '\t\t(duplicate_pin_numbers_are_jumpers no)\n'
        + prop("Reference", "J", y1 + 2.54) + "\n"
        + prop("Value", name, yn - 2.54) + "\n"
        + prop("Footprint", "", 0, True) + "\n"
        + prop("Datasheet", "", 0, True) + "\n"
        + prop("Description", f"Generic connector, single row, 01x{n}", 0, True) + "\n"
        f'\t\t(symbol "{name}_1_1"\n' + "\n".join(graphics + pins) + "\n\t\t)\n"
        '\t\t(embedded_fonts no)\n'
        '\t)'
    )


DEV_LIB = "bed_exit_bb"
dev_block_lib = devboard_symbol()  # as it appears in bed_exit_bb.kicad_sym
bme_block_lib = bme_symbol()
J2_PINS = len(parts["J2"]["pins"])
conn_block_lib = conn_symbol(J2_PINS)
assert parts["J2"]["lib_id"] == f"{DEV_LIB}:Conn_01x{J2_PINS}", parts["J2"]["lib_id"]


def embedded(block_lib: str, name: str) -> str:
    """A library block as it appears inside the schematic's lib_symbols."""
    return "\n".join("\t" + ln if ln else ln for ln in
                     block_lib.replace(f'(symbol "{name}"', f'(symbol "{DEV_LIB}:{name}"', 1).split("\n"))


CUSTOM = {f"{DEV_LIB}:ESP32-S3-DevKitC-1": embedded(dev_block_lib, "ESP32-S3-DevKitC-1"),
          f"{DEV_LIB}:BME280_Module": embedded(bme_block_lib, "BME280_Module"),
          f"{DEV_LIB}:Conn_01x{J2_PINS}": embedded(conn_block_lib, f"Conn_01x{J2_PINS}")}

LIBS: dict[str, str] = {}
PINS: dict[str, dict] = {}
for lib_id in sorted({p["lib_id"] for p in parts.values()} |
                     {"power:+3V3", "power:GND", "power:PWR_FLAG"}):
    if lib_id in CUSTOM:
        LIBS[lib_id] = CUSTOM[lib_id]
    else:
        lib, nm = lib_id.split(":")
        LIBS[lib_id] = lib_block(lib, nm)
    PINS[lib_id] = pins_of(LIBS[lib_id])

# --------------------------------------------------------------------------
# Schematic items
# --------------------------------------------------------------------------
items: list[str] = []
pwr_count = [0]


def xform(px, py, cx, cy, rot):
    if rot == 0:
        return cx + px, cy - py
    if rot == 180:
        return cx - px, cy + py
    if rot == 90:
        return cx - py, cy - px
    if rot == 270:
        return cx + py, cy + px
    raise ValueError(rot)


def pin_xy(ref_or_lib, cx, cy, rot, num):
    lib_id = parts[ref_or_lib]["lib_id"] if ref_or_lib in parts else ref_or_lib
    p = PINS[lib_id][str(num)]
    x, y = xform(p["x"], p["y"], cx, cy, rot)
    return round(x, 4), round(y, 4)


def prop_txt(k, v, x, y, ang=0, hide=False, justify=None, size=1.27, ind="\t\t"):
    h = f"\n{ind}\t(hide yes)" if hide else ""
    j = f"\n{ind}\t\t(justify {justify})" if justify else ""
    return (f"{ind}(property {q(k)} {q(v)}\n{ind}\t(at {f(x)} {f(y)} {ang})\n{ind}\t(show_name no)\n"
            f"{ind}\t(do_not_autoplace no){h}\n{ind}\t(effects\n{ind}\t\t(font\n{ind}\t\t\t(size {size} {size})\n"
            f"{ind}\t\t){j}\n{ind}\t)\n{ind})")


def symbol(lib_id, ref, value, cx, cy, rot=0, footprint="", desc="", ref_at=None, val_at=None,
           ref_hide=False, val_hide=False, datasheet=""):
    """ref_at / val_at: (x, y, angle, justify) absolute; default puts them above-left."""
    pins = PINS[lib_id]
    ra = ref_at or (cx, cy - 3, 0, None)
    va = val_at or (cx, cy + 3, 0, None)
    props = [
        prop_txt("Reference", ref, ra[0], ra[1], ra[2], ref_hide, ra[3]),
        prop_txt("Value", value, va[0], va[1], va[2], val_hide, va[3]),
        prop_txt("Footprint", footprint, cx, cy, 0, True),
        prop_txt("Datasheet", datasheet, cx, cy, 0, True),
        prop_txt("Description", desc, cx, cy, 0, True),
    ]
    pin_lines = "\n".join(f'\t\t(pin "{n}"\n\t\t\t(uuid "{uid(ref, "pin", n)}")\n\t\t)'
                          for n in sorted(pins, key=lambda s: (len(s), s)))
    items.append(
        f'\t(symbol\n\t\t(lib_id {q(lib_id)})\n\t\t(at {f(cx)} {f(cy)} {rot})\n\t\t(unit 1)\n'
        f'\t\t(body_style 1)\n\t\t(exclude_from_sim no)\n\t\t(in_bom {"no" if ref.startswith("#") else "yes"})\n'
        f'\t\t(on_board {"no" if ref.startswith("#") else "yes"})\n\t\t(in_pos_files yes)\n\t\t(dnp no)\n'
        f'\t\t(uuid "{uid(ref, "sym")}")\n' + "\n".join(props) + "\n" + pin_lines +
        f'\n\t\t(instances\n\t\t\t(project {q(NAME)}\n\t\t\t\t(path "/{ROOT_UUID}"\n'
        f'\t\t\t\t\t(reference {q(ref)})\n\t\t\t\t\t(unit 1)\n\t\t\t\t)\n\t\t\t)\n\t\t)\n\t)')


def wire(x1, y1, x2, y2):
    if (round(x1, 3), round(y1, 3)) == (round(x2, 3), round(y2, 3)):
        return
    items.append(f'\t(wire\n\t\t(pts\n\t\t\t(xy {f(x1)} {f(y1)}) (xy {f(x2)} {f(y2)})\n\t\t)\n'
                 f'\t\t(stroke\n\t\t\t(width 0)\n\t\t\t(type default)\n\t\t)\n'
                 f'\t\t(uuid "{uid("w", x1, y1, x2, y2)}")\n\t)')


def polyline(pts):
    for (a, b), (c, d) in zip(pts, pts[1:]):
        wire(a, b, c, d)


LABEL_JUST = {0: "left bottom", 90: "left bottom", 180: "right bottom", 270: "right bottom"}


def label(name, x, y, ang=0):
    items.append(f'\t(label {q(name)}\n\t\t(at {f(x)} {f(y)} {ang})\n\t\t(effects\n\t\t\t(font\n'
                 f'\t\t\t\t(size 1.27 1.27)\n\t\t\t)\n\t\t\t(justify {LABEL_JUST[ang]})\n\t\t)\n'
                 f'\t\t(uuid "{uid("lbl", name, x, y)}")\n\t)')


def no_connect(x, y):
    items.append(f'\t(no_connect\n\t\t(at {f(x)} {f(y)})\n\t\t(uuid "{uid("nc", x, y)}")\n\t)')


def junction(x, y):
    items.append(f'\t(junction\n\t\t(at {f(x)} {f(y)})\n\t\t(diameter 0)\n\t\t(color 0 0 0 0)\n'
                 f'\t\t(uuid "{uid("j", x, y)}")\n\t)')


def text(s, x, y, size=1.5, justify="left top", bold=False):
    b = "\n\t\t\t\t(bold yes)" if bold else ""
    items.append(f'\t(text {q(s)}\n\t\t(exclude_from_sim no)\n\t\t(at {f(x)} {f(y)} 0)\n\t\t(effects\n'
                 f'\t\t\t(font\n\t\t\t\t(size {size} {size}){b}\n\t\t\t)\n\t\t\t(justify {justify})\n\t\t)\n'
                 f'\t\t(uuid "{uid("txt", s[:40], x, y)}")\n\t)')


def box(x1, y1, x2, y2, title):
    items.append(f'\t(rectangle\n\t\t(start {f(x1)} {f(y1)})\n\t\t(end {f(x2)} {f(y2)})\n'
                 f'\t\t(stroke\n\t\t\t(width 0.254)\n\t\t\t(type dash)\n\t\t)\n\t\t(fill\n\t\t\t(type none)\n\t\t)\n'
                 f'\t\t(uuid "{uid("box", title)}")\n\t)')
    text(title, x1 + 2.54, y1 + 2.54, 2.5, "left top", bold=True)


def power(net, x, y, point=None):
    """Power symbol whose pin sits at (x, y). point = direction the symbol sticks
    out: default up for +3V3, down for GND; 'left'/'right' rotate it sideways."""
    pwr_count[0] += 1
    ref = f"#PWR{pwr_count[0]:03d}"
    lib = {"+3V3": "power:+3V3", "GND": "power:GND"}[net]
    point = point or ("down" if net == "GND" else "up")
    natural = "down" if net == "GND" else "up"
    # rotation (CCW) that turns the natural direction into `point`
    order = ["up", "left", "down", "right"]
    rot = ((order.index(point) - order.index(natural)) % 4) * 90
    reach = 3.81 if net == "GND" else 3.556
    # Field angles are stored relative to the symbol, so a sideways symbol needs
    # 90 to read horizontally; centred text avoids justify flipping with rotation.
    half = 0.6 * 1.27 * len(net) / 2 + 0.6
    va = {"up": (x, y - reach, 0, None), "down": (x, y + reach, 0, None),
          "left": (x - reach - half, y, 90, None), "right": (x + reach + half, y, 90, None)}[point]
    symbol(lib, ref, net, x, y, rot, ref_at=(x, y, 0, None), ref_hide=True, val_at=va,
           desc="Power symbol")


def flag(x, y, n):
    symbol("power:PWR_FLAG", f"#FLG{n:02d}", "PWR_FLAG", x, y, 0, ref_at=(x, y + 1.9, 0, None),
           ref_hide=True, val_at=(x, y - 3.81, 0, None), desc="Special symbol for telling ERC where power comes from")


# ---- pin terminations ---------------------------------------------------
def net_of(ref, num):
    return parts[ref]["pins"][str(num)]["net"]


def terminate(ref, cx, cy, rot, num, stub=2.54, side=None):
    """Stub + label (or power symbol, or NC) at a pin end. side: direction the
    stub leaves the pin, derived from the pin angle when None."""
    lib_id = parts[ref]["lib_id"]
    p = PINS[lib_id][str(num)]
    x, y = pin_xy(ref, cx, cy, rot, num)
    net = net_of(ref, num)
    if side is None:
        # pin angle points from the connection end INTO the body; leave the other way
        a = (p["angle"] + rot) % 360
        side = {0: "left", 180: "right", 90: "down", 270: "up"}[a]
    if net is None:
        no_connect(x, y)
        return
    dx, dy = {"left": (-stub, 0), "right": (stub, 0), "up": (0, -stub), "down": (0, stub)}[side]
    ex, ey = x + dx, y + dy
    if net in ("+3V3", "GND"):
        if side in ("left", "right"):
            # go sideways, then a symbol pointing the same way (keeps neighbours clear)
            wire(x, y, ex, ey)
            power(net, ex, ey, side)
        elif (side == "up") == (net == "+3V3"):
            power(net, x, y)
        else:
            wire(x, y, ex, ey)
            power(net, ex, ey)
        return
    wire(x, y, ex, ey)
    label(net, ex, ey, {"left": 180, "right": 0, "up": 90, "down": 270}[side])


def ic(ref, cx, cy, ref_xy, val_xy):
    p = parts[ref]
    symbol(p["lib_id"], ref, p["value"], cx, cy, 0, p["footprint"], p["description"],
           ref_at=(*ref_xy, 0, "left"), val_at=(*val_xy, 0, "left"))


def vres(ref, cx, cy, rot=180):
    """Vertical resistor/cap. rot 180 puts pin 1 at the bottom."""
    p = parts[ref]
    symbol(p["lib_id"], ref, p["value"], cx, cy, rot, p["footprint"], p["description"],
           ref_at=(cx + 2.032, cy, 90, None), val_at=(cx, cy, 90, None))


def vcap(ref, cx, cy):
    p = parts[ref]
    symbol(p["lib_id"], ref, p["value"], cx, cy, 0, p["footprint"], p["description"],
           ref_at=(cx + 1.905, cy - 1.27, 0, "left"), val_at=(cx + 1.905, cy + 1.27, 0, "left"))
    for n in ("1", "2"):
        x, y = pin_xy(ref, cx, cy, 0, n)
        power(net_of(ref, n), x, y)


# --------------------------------------------------------------------------
# Layout (A2 landscape, 594 x 420 mm)
# --------------------------------------------------------------------------
PAPER = "A2"
SR = ["U1", "U2", "U3"]
MUX = ["U4", "U5", "U6", "U7"]
FAN0 = 17.78   # first fan-out column right of the output pin ends
PITCH = 5.08   # fan-out / resistor pitch


def power_group(ref, cx, cy, nums, side, stub=5.08):
    """Several adjacent pins on the same power net: stubs, one join wire, one symbol."""
    pts = [pin_xy(ref, cx, cy, 0, n) for n in nums]
    dx = -stub if side == "left" else stub
    ends = [(x + dx, y) for x, y in pts]
    for (x, y), (ex, ey) in zip(pts, ends):
        wire(x, y, ex, ey)
    for a, b in zip(ends, ends[1:]):
        wire(*a, *b)
    for e in ends[1:-1]:
        junction(*e)
    if len(ends) > 1:
        junction(*ends[0])
    power(net_of(ref, nums[0]), *ends[0], side)


# --- MCU ------------------------------------------------------------------
DX, DY = snap(71.12), snap(106.68)
symbol(parts["A1"]["lib_id"], "A1", parts["A1"]["value"], DX, DY, 0, "", parts["A1"]["description"],
       ref_at=(DX, DY - 31.75, 0, None), val_at=(DX, DY + 31.75, 0, None))
power_nums = defaultdict(list)
for n in range(1, 45):
    net = net_of("A1", n)
    if net in ("+3V3", "GND"):
        power_nums[(net, n <= 22)].append(n)
    else:
        terminate("A1", DX, DY, 0, n, stub=5.08)
for (net, left), nums in power_nums.items():
    runs, cur = [], [nums[0]]          # split into runs of adjacent pins
    for n in nums[1:]:
        if n == cur[-1] + 1:
            cur.append(n)
        else:
            runs.append(cur)
            cur = [n]
    runs.append(cur)
    for run in runs:
        power_group("A1", DX, DY, run, "left" if left else "right")
box(10.16, 15.24, 121.92, 292.1, "MCU: ESP32-S3-DevKitC-1 (N16R8)")

# PWR_FLAGs (the devboard's LDO is the supply, but ERC can't see inside it)
fx, fy = snap(30.48), snap(45.72)
flag(fx, fy, 1)
wire(fx, fy, fx, fy + 5.08)
power("+3V3", fx, fy + 5.08, "down")
flag(fx + 15.24, fy, 2)
wire(fx + 15.24, fy, fx + 15.24, fy + 5.08)
power("GND", fx + 15.24, fy + 5.08)
text("PWR_FLAG: power comes from the\ndevboard's own 3.3 V regulator", fx + 25.4, fy - 2.54, 1.27)

gpio_rows = []
for n in range(1, 23):
    net = net_of("A1", n)
    if net and net not in ("+3V3", "GND"):
        gpio_rows.append((parts["A1"]["pins"][str(n)]["name"], n, net))
gpio_rows.sort(key=lambda r: int(r[0][4:]))
text("GPIO MAP (all on header J1)\n" + "\n".join(f"  {nm:<7} J1-{n:<3} {net}" for nm, n, net in gpio_rows),
     15.24, snap(DY + 43.18), 1.75)
text("J1 = the header with 3V3, GPIO4...GPIO14, 5V, GND.\n"
     "J3 sits in breadboard holes you can't reach;\n"
     "nothing on it is used.\n"
     "GPIO35-37 belong to the octal PSRAM: don't use.",
     15.24, snap(DY + 96.52), 1.5)

# BME280 breakout on I2C
BX, BY = snap(60.96), snap(251.46)
p8 = parts["U8"]
symbol(p8["lib_id"], "U8", p8["value"], BX, BY, 0, p8["footprint"], p8["description"],
       ref_at=(BX, BY - 7.62, 0, None), val_at=(BX, BY + 7.62, 0, None))
for n in range(1, 5):
    terminate("U8", BX, BY, 0, n, stub=5.08)
text("TEMPERATURE: BME280 breakout (I2C)", 15.24, snap(231.14), 1.75, bold=True)
text("The module has its own SDA/SCL pull-ups.\nI2C address 0x76 or 0x77 (SDO); the\nfirmware tries both. On a 6-pin module\nleave CSB and SDO unconnected.",
     15.24, snap(266.7), 1.5)

# --- Row drive ----------------------------------------------------------------
SRY = snap(68.58)
SRX = [snap(160.02 + i * 106.68) for i in range(3)]
for i, ref in enumerate(SR):
    cx = SRX[i]
    ic(ref, cx, SRY, (cx - 7.62, SRY - 17.78), (cx + 5.08, SRY + 22.86))
    for n in (14, 11, 12, 13, 10):          # left-side inputs (SRCLR -> +3V3 sideways)
        terminate(ref, cx, SRY, 0, n, stub=5.08)
    terminate(ref, cx, SRY, 0, 16)          # VCC up
    terminate(ref, cx, SRY, 0, 8)           # GND down
    terminate(ref, cx, SRY, 0, 9, stub=5.08)  # QH'
    for bit in range(8):
        num = 15 if bit == 0 else bit
        x, y = pin_xy(ref, cx, SRY, 0, num)
        net = net_of(ref, num)
        if net is None:
            no_connect(x, y)
            continue
        r = int(net[3:])
        rx = snap(x + FAN0 + bit * PITCH)
        rb = snap(SRY - 10.16 - 10.16)         # resistor pin 1 (bottom)
        polyline([(x, y), (rx, y), (rx, rb)])
        label(net, x + 1.27, y, 0)
        rref = f"R{r}"
        vres(rref, rx, rb - 3.81)
        tx, ty = pin_xy(rref, rx, rb - 3.81, 180, 2)
        wire(tx, ty, tx, ty - 2.54)
        label(net_of(rref, 2), tx, ty - 2.54, 90)
    vcap(f"C{i + 1}", snap(cx - 25.4), snap(SRY - 27.94))
# OE pull-up, right of U3
roe = next(r for r, p in parts.items() if p["lib_id"] == "Device:R" and p["pins"]["1"]["net"] == "ROW_OE_N")
ox, oy = snap(441.96), snap(SRY - 5.08)
vres(roe, ox, oy)
x1, y1 = pin_xy(roe, ox, oy, 180, 1)
wire(x1, y1, x1, y1 + 2.54)
label(net_of(roe, 1), x1, y1 + 2.54, 270)
x2, y2 = pin_xy(roe, ox, oy, 180, 2)
power("+3V3", x2, y2)
text(f"{roe}: pulls ~OE high so the\nrow outputs stay off while\nthe ESP32 boots",
     ox + 5.08, oy - 2.54, 1.27)
box(127.0, 15.24, 482.6, 101.6, "Row drive: 3x SN74HC595N chain, one row high at a time, 220R in series")
text("Row r = U((r-1)/8+1) output bit (r-1)%8, QA = bit 0.  U3 QC..QH and QH' unused.",
     129.54, 96.52, 1.5, "left bottom")

# --- Column sense -------------------------------------------------------------
MYS = [snap(163.83), snap(248.92)]
MXS = [snap(160.02), snap(320.04)]
for m, ref in enumerate(MUX):
    cx, cy = MXS[m % 2], MYS[m // 2]
    gb = snap(cy - 17.78 - 10.16 - 7.62 - 5.08)   # GND bus y
    ic(ref, cx, cy, (cx - 8.89, cy - 24.13), (cx + 5.08, cy + 33.02))
    for n in (1, 10, 11, 14, 13, 15):
        terminate(ref, cx, cy, 0, n, stub=5.08)
    terminate(ref, cx, cy, 0, 24)
    terminate(ref, cx, cy, 0, 12)
    used_x = []
    for ch in range(16):
        num = 9 - ch if ch < 8 else 31 - ch
        x, y = pin_xy(ref, cx, cy, 0, num)
        net = net_of(ref, num)
        if net is None:
            no_connect(x, y)
            continue
        rx = snap(x + FAN0 + ch * PITCH)
        rb = snap(cy - 17.78 - 10.16)
        polyline([(x, y), (rx, y), (rx, rb)])
        label(net, x + 1.27, y, 0)
        pref = next(r for r, p in parts.items()
                    if p["lib_id"] == "Device:R" and p["pins"]["1"]["net"] == net)
        vres(pref, rx, rb - 3.81)
        tx, ty = pin_xy(pref, rx, rb - 3.81, 180, 2)
        assert net_of(pref, 2) == "GND"
        wire(tx, ty, tx, gb)
        used_x.append(rx)
    # GND bus over the pulldowns, ending in one GND symbol on the right
    end = used_x[-1] + 7.62
    pts = used_x + [end]
    for a, b in zip(pts, pts[1:]):
        wire(a, gb, b, gb)
    for xx in used_x[1:]:
        junction(xx, gb)
    power("GND", end, gb)
    vcap(f"C{4 + m}", snap(cx - 25.4), snap(cy - 33.02))
box(127.0, 107.95, 482.6, 292.1,
    "Column sense: 4x CD74HC4067 breakout, shared S0-S3, EN tied low, 4.7k pulldown on every column")
text("Column c = mux (c-1)/16 (U4..U7), channel (c-1)%16.  Every channel is used.",
     129.54, 287.02, 1.5, "left bottom")

# --- Mat connectors -------------------------------------------------------------
JX = snap(568.96)
for ref, cy in (("J1", snap(60.96)), ("J2", snap(195.58))):
    p = parts[ref]
    npins = len(p["pins"])
    y1 = cy - PINS[p["lib_id"]]["1"]["y"]
    yn = cy - PINS[p["lib_id"]][str(npins)]["y"]
    symbol(p["lib_id"], ref, p["value"], JX, cy, 0, p["footprint"], p["description"],
           ref_at=(JX - 1.27, y1 - 5.08, 0, None), val_at=(JX - 1.27, yn + 5.08, 0, None))
    for n in range(1, npins + 1):
        terminate(ref, JX, cy, 0, n, stub=5.08)
box(510.54, 15.24, 581.66, 292.1, "Mat")
text("J1: 18 driven rows\nJ2: 64 sensed columns\nOn the breadboard these\nare jumper leads to\nthe mat.", 513.08, 22.86, 1.27)

# --- Notes ----------------------------------------------------------------------
notes = [
    (12.7, 302.26,
     "HOW IT SCANS\n"
     "1. Shift a single 1 through the 24-bit 595 chain and latch it. That row sits at\n"
     "   ~3.3 V behind its 220R; every other row is driven low (no ghosting).\n"
     "2. Step the shared selects S0-S3 through channels 0-15. At each step read\n"
     "   ADC_A..ADC_D: muxes A..D each pass column 16m+ch+1 to their own COM pin.\n"
     "3. A cell's reading is its column's voltage across the 4.7k pulldown.\n"
     "   An open (unpressed) cell reads ~0 V; more pressure, higher voltage.\n"
     "4. Repeat for all 18 rows: one 18 x 64 frame = 1152 cells."),
    (200.66, 302.26,
     "PARTS NOTES\n"
     "- U4-U7 are CD74HC4067 breakout modules: SIG = COM, C0-C15 = I0-I15,\n"
     "  EN = ~E (tied low), S0-S3, VCC = 3V3, GND.\n"
     "  On a PCB use the bare CD74HC4067 with this symbol.\n"
     "- Every IC runs from the devboard's 3V3, never 5 V: the mux COM pins go\n"
     "  straight to ESP32 ADC pins, which must stay at or below 3.3 V.\n"
     "- The ADC pins are all ADC1 (GPIO4-7), so Wi-Fi can stay on while scanning.\n"
     "- 220R limits row current and protects against shorts on the mat leads.\n"
     "  4.7k pulldowns set the column sensitivity (about 1/5 of a loaded cell).\n"
     "- C1-C7 (100 nF, one per IC) weren't in the parts list but are recommended.\n"
     "- U8 BME280 breakout on I2C (SCL GPIO12, SDA GPIO13): room temperature."),
]
for x, y, s in notes:
    text(s, x, y, 2.0)

# --------------------------------------------------------------------------
# Write files
# --------------------------------------------------------------------------
lib_symbols = "\t(lib_symbols\n" + "\n".join(LIBS[k] for k in sorted(LIBS)) + "\n\t)"
sch = (
    "(kicad_sch\n\t(version 20260306)\n\t(generator \"eeschema\")\n\t(generator_version \"10.0\")\n"
    f'\t(uuid "{ROOT_UUID}")\n\t(paper "{PAPER}")\n'
    "\t(title_block\n\t\t(title \"Bed-exit mat: 18 x 64 breadboard controller\")\n"
    "\t\t(date \"2026-11-17\")\n\t\t(rev \"B\")\n"
    "\t\t(comment 1 \"Generated by gen_schematic.py from netlist.json; edit design.py, not this file\")\n"
    "\t\t(comment 2 \"ESP32-S3 N16R8 + 3x 74HC595 (rows) + 4x HC4067 breakout (cols)\")\n"
    "\t)\n" + lib_symbols + "\n" + "\n".join(items) +
    "\n\t(sheet_instances\n\t\t(path \"/\"\n\t\t\t(page \"1\")\n\t\t)\n\t)\n\t(embedded_fonts no)\n)\n"
)
(HERE / f"{NAME}.kicad_sch").write_text(sch)

(HERE / f"{DEV_LIB}.kicad_sym").write_text(
    "(kicad_symbol_lib\n\t(version 20251024)\n\t(generator \"kicad_symbol_editor\")\n"
    "\t(generator_version \"10.0\")\n" + dev_block_lib + "\n" + bme_block_lib + "\n" + conn_block_lib + "\n)\n")
(HERE / "sym-lib-table").write_text(
    "(sym_lib_table\n  (version 7)\n"
    f"  (lib (name \"{DEV_LIB}\")(type \"KiCad\")(uri \"${{KIPRJMOD}}/{DEV_LIB}.kicad_sym\")"
    "(options \"\")(descr \"Devboard, BME280 module and 64-pin mat connector symbols for the breadboard build\"))\n)\n")
pro = {
    "meta": {"filename": f"{NAME}.kicad_pro", "version": 3},
    "sheets": [[ROOT_UUID, "Root"]],
    "text_variables": {},
}
pro_path = HERE / f"{NAME}.kicad_pro"
if not pro_path.exists():  # KiCad rewrites this with its own defaults; don't clobber that
    pro_path.write_text(json.dumps(pro, indent=2) + "\n")
print(f"wrote {NAME}.kicad_sch ({len(items)} items)")


# --------------------------------------------------------------------------
# Checks / exports
# --------------------------------------------------------------------------
def cli(*args):
    r = subprocess.run([KICAD_CLI, *args], capture_output=True, text=True)
    out = "\n".join(l for l in (r.stdout + r.stderr).splitlines() if "Fontconfig" not in l)
    return r.returncode, out


def compare_netlist():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "n.net"
        rc, msg = cli("sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out),
                      str(HERE / f"{NAME}.kicad_sch"))
        assert rc == 0, msg
        t = out.read_text()
    got = {}
    for m in re.finditer(r'\(net\s+\(code "?\d+"?\)\s+\(name "([^"]*)"\)(.*?)\n\t\t\)', t, re.S):
        nodes = set(re.findall(r'\(node\s+\(ref "([^"]+)"\)\s+\(pin "([^"]+)"\)', m.group(2)))
        nodes = {n for n in nodes if not n[0].startswith("#")}
        if nodes:
            got[m.group(1).lstrip("/")] = nodes
    want = defaultdict(set)
    for ref, p in parts.items():
        for n, info in p["pins"].items():
            if info["net"]:
                want[info["net"]].add((ref, n))
    errors = []
    got_by_pin = {pin: name for name, s in got.items() for pin in s}
    for net, s in want.items():
        names = {got_by_pin.get(pin) for pin in s}
        if len(names) != 1 or None in names:
            errors.append(f"{net}: pins land in {names}")
            continue
        g = got[names.pop()]
        if g != s:
            errors.append(f"{net}: extra {sorted(g - s)} missing {sorted(s - g)}")
    for name, s in got.items():
        if len(s) > 1 and not any(s <= w for w in want.values()):
            errors.append(f"schematic net {name} {sorted(s)} not in netlist.json")
    named_ok = sum(1 for net in want if net in got and got[net] == want[net])
    return errors, len(want), named_ok


if "--check" in sys.argv:
    sch_path = str(HERE / f"{NAME}.kicad_sch")
    rc, msg = cli("sch", "erc", "--severity-all", "--format", "report", "-o",
                  str(HERE / "erc.rpt"), sch_path)
    print(msg.strip().splitlines()[-1] if msg.strip() else f"erc rc={rc}")
    errs, n, named = compare_netlist()
    print(f"netlist: {n} nets in netlist.json, {named} match by name and pin set; "
          f"{'OK' if not errs else 'MISMATCH'}")
    for e in errs[:30]:
        print("  ", e)
    rc, msg = cli("sch", "export", "pdf", "-o", str(HERE / f"{NAME}.pdf"), sch_path)
    print("pdf:", "ok" if rc == 0 else msg)
    with tempfile.TemporaryDirectory() as td:
        rc, msg = cli("sch", "export", "svg", "-o", td, sch_path)
        svgs = list(Path(td).glob("*.svg"))
        assert rc == 0 and len(svgs) == 1, (rc, msg, svgs)
        shutil.copy(svgs[0], HERE / "schematic.svg")
    print("svg: ok")
    if errs:
        sys.exit(1)
