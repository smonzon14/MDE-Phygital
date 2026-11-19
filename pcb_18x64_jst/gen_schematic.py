"""Generate the KiCad schematic for the 18 x 64 mat PCB from netlist.json.

    python3 design.py                  # writes netlist.json (the source of truth)
    python3 gen_schematic.py --check   # writes the .kicad_sch, runs ERC, compares the
                                       # exported netlist with netlist.json, exports PDF

Connectivity is by net labels on short stubs at pin ends (supplies use power
symbols). Pins without a net get a no-connect flag. Nothing electrical is typed in
here; the layout is an automatic flow layout inside labelled blocks.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import uuid
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "bed_exit_18x64_jst"
LIB = "pcb_18x64"
SYMDIR = Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols")
KICAD_CLI = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"
NS = uuid.UUID("5b2e9c1a-7d43-4f0e-a8c6-91d2e4f7b3a0")   # JST variant: own UUIDs
ROOT_UUID = str(uuid.uuid5(NS, "root"))
G = 1.27

parts = json.loads((HERE / "netlist.json").read_text())

SUPPLY = {"+3V3": "power:+3V3", "+3.3VA": "power:+3.3VA", "+5V": "power:+5V",
          "VBUS": "power:VBUS", "GND": "power:GND"}
POSITIVE = {"+3V3", "+3.3VA", "+5V", "VBUS"}


def uid(*k) -> str:
    return str(uuid.uuid5(NS, "/".join(map(str, k))))


def sym_uuid(ref: str) -> str:
    return uid(ref, "sym")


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
RECT_RE = re.compile(r'\(rectangle\s*\(start ([-\d.]+) ([-\d.]+)\)\s*\(end ([-\d.]+) ([-\d.]+)\)')


def raw_block(lib: str, name: str) -> str:
    t = (SYMDIR / f"{lib}.kicad_sym").read_text()
    start = t.find(f'\n\t(symbol "{name}"\n')
    assert start >= 0, (lib, name)
    nxt = t.find('\n\t(symbol "', start + 5)
    blk = t[start + 1: nxt if nxt >= 0 else t.rfind("\n)")]
    assert "(extends" not in blk, f"{lib}:{name} uses extends"
    return blk


def embed(blk: str, name: str, lib_id: str) -> str:
    blk = blk.replace(f'(symbol "{name}"', f'(symbol "{lib_id}"', 1)
    return "\n".join("\t" + ln if ln else ln for ln in blk.split("\n"))


def rv3032_block() -> str:
    """RV-3032-C7 from KiCad's RV-3028-C7 (same C7 package, different pinout):
    pin numbers re-assigned by pin name per the RV-3032-C7 App. Manual 2.2."""
    blk = raw_block("Timer_RTC", "RV-3028-C7").replace("RV-3028-C7", "RV-3032-C7")
    num = {"VBACKUP": "1", "SDA": "2", "~{INT}": "3", "EVI": "4", "VSS": "5", "VDD": "6",
           "CLKOUT": "7", "SCL": "8"}

    def fix(m):
        pin = m.group(0)
        nm = re.search(r'\(name "((?:[^"\\]|\\.)*)"', pin).group(1)
        return re.sub(r'\(number "[^"]*"', f'(number "{num[nm]}"', pin)
    blk = re.sub(r'\(pin \w+ \w+.*?\(number "[^"]*"', fix, blk, flags=re.S)
    blk = re.sub(r'\(property "Datasheet" "[^"]*"',
                 '(property "Datasheet" "https://www.microcrystal.com/fileadmin/Media/Products/RTC/'
                 'App.Manual/RV-3032-C7_App-Manual.pdf"', blk)
    blk = re.sub(r'\(property "Description" "[^"]*"',
                 '(property "Description" "Temperature compensated RTC, I2C 0x51, backup switchover, '
                 'C7 SON-8"', blk)
    got = {m.group(7): m.group(8) for m in PIN_RE.finditer(blk)}
    assert got == num, got
    return blk


CUSTOM_RAW = {f"{LIB}:RV-3032-C7": ("RV-3032-C7", rv3032_block())}

LIBS: dict[str, str] = {}
PINS: dict[str, dict] = {}
RECTS: dict[str, list] = {}
for lib_id in sorted({p["lib_id"] for p in parts.values()} | set(SUPPLY.values()) | {"power:PWR_FLAG"}):
    if lib_id in CUSTOM_RAW:
        nm, blk = CUSTOM_RAW[lib_id]
    else:
        lib, nm = lib_id.split(":")
        blk = raw_block(lib, nm)
    LIBS[lib_id] = embed(blk, nm, lib_id)
    PINS[lib_id] = {m.group(8): {"type": m.group(1), "x": float(m.group(3)), "y": float(m.group(4)),
                                 "angle": int(m.group(5)), "len": float(m.group(6)), "name": m.group(7)}
                    for m in PIN_RE.finditer(blk)}
    RECTS[lib_id] = [tuple(map(float, r.groups())) for r in RECT_RE.finditer(blk)]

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


def prop_txt(k, v, x, y, ang=0, hide=False, justify=None, size=1.27, ind="\t\t"):
    h = f"\n{ind}\t(hide yes)" if hide else ""
    j = f"\n{ind}\t\t(justify {justify})" if justify else ""
    return (f"{ind}(property {q(k)} {q(v)}\n{ind}\t(at {f(x)} {f(y)} {ang})\n{ind}\t(show_name no)\n"
            f"{ind}\t(do_not_autoplace no){h}\n{ind}\t(effects\n{ind}\t\t(font\n{ind}\t\t\t(size {size} {size})\n"
            f"{ind}\t\t){j}\n{ind}\t)\n{ind})")


def symbol(lib_id, ref, value, cx, cy, rot=0, footprint="", desc="", ref_at=None, val_at=None,
           ref_hide=False, val_hide=False, datasheet="", extra=(), in_bom=True):
    pins = PINS[lib_id]
    ra = ref_at or (cx, cy - 3, 0, None)
    va = val_at or (cx, cy + 3, 0, None)
    props = [
        prop_txt("Reference", ref, ra[0], ra[1], ra[2], ref_hide, ra[3]),
        prop_txt("Value", value, va[0], va[1], va[2], val_hide, va[3]),
        prop_txt("Footprint", footprint, cx, cy, 0, True),
        prop_txt("Datasheet", datasheet, cx, cy, 0, True),
        prop_txt("Description", desc, cx, cy, 0, True),
    ] + [prop_txt(k, v, cx, cy, 0, True) for k, v in extra]
    virtual = ref.startswith("#")
    pin_lines = "\n".join(f'\t\t(pin "{n}"\n\t\t\t(uuid "{uid(ref, "pin", n)}")\n\t\t)'
                          for n in sorted(pins, key=lambda s: (len(s), s)))
    bom = "no" if virtual or not in_bom else "yes"
    items.append(
        f'\t(symbol\n\t\t(lib_id {q(lib_id)})\n\t\t(at {f(cx)} {f(cy)} {rot})\n\t\t(unit 1)\n'
        f'\t\t(body_style 1)\n\t\t(exclude_from_sim no)\n\t\t(in_bom {bom})\n'
        f'\t\t(on_board {"no" if virtual else "yes"})\n\t\t(in_pos_files yes)\n\t\t(dnp no)\n'
        f'\t\t(uuid "{sym_uuid(ref)}")\n' + "\n".join(props) + "\n" + pin_lines +
        f'\n\t\t(instances\n\t\t\t(project {q(NAME)}\n\t\t\t\t(path "/{ROOT_UUID}"\n'
        f'\t\t\t\t\t(reference {q(ref)})\n\t\t\t\t\t(unit 1)\n\t\t\t\t)\n\t\t\t)\n\t\t)\n\t)')


def wire(x1, y1, x2, y2):
    if (round(x1, 3), round(y1, 3)) == (round(x2, 3), round(y2, 3)):
        return
    items.append(f'\t(wire\n\t\t(pts\n\t\t\t(xy {f(x1)} {f(y1)}) (xy {f(x2)} {f(y2)})\n\t\t)\n'
                 f'\t\t(stroke\n\t\t\t(width 0)\n\t\t\t(type default)\n\t\t)\n'
                 f'\t\t(uuid "{uid("w", x1, y1, x2, y2)}")\n\t)')


LABEL_JUST = {0: "left bottom", 90: "left bottom", 180: "right bottom", 270: "right bottom"}


def label(name, x, y, ang=0):
    items.append(f'\t(label {q(name)}\n\t\t(at {f(x)} {f(y)} {ang})\n\t\t(effects\n\t\t\t(font\n'
                 f'\t\t\t\t(size 1.27 1.27)\n\t\t\t)\n\t\t\t(justify {LABEL_JUST[ang]})\n\t\t)\n'
                 f'\t\t(uuid "{uid("lbl", name, x, y)}")\n\t)')


def no_connect(x, y):
    items.append(f'\t(no_connect\n\t\t(at {f(x)} {f(y)})\n\t\t(uuid "{uid("nc", x, y)}")\n\t)')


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
    """Power symbol with its pin at (x, y), sticking out toward `point`."""
    pwr_count[0] += 1
    ref = f"#PWR{pwr_count[0]:03d}"
    natural = "down" if net == "GND" else "up"
    point = point or natural
    order = ["up", "left", "down", "right"]
    rot = ((order.index(point) - order.index(natural)) % 4) * 90
    reach = 3.81 if net == "GND" else 3.556
    half = 0.6 * 1.27 * len(net) / 2 + 0.6
    va = {"up": (x, y - reach, 0, None), "down": (x, y + reach, 0, None),
          "left": (x - reach - half, y, 90, None), "right": (x + reach + half, y, 90, None)}[point]
    symbol(SUPPLY[net], ref, net, x, y, rot, ref_at=(x, y, 0, None), ref_hide=True, val_at=va,
           desc="Power symbol")


def flag(x, y, n):
    symbol("power:PWR_FLAG", f"#FLG{n:02d}", "PWR_FLAG", x, y, 0, ref_at=(x, y + 1.9, 0, None),
           ref_hide=True, val_at=(x, y - 3.81, 0, None), desc="Special symbol for telling ERC where power comes from")


# --------------------------------------------------------------------------
# Placement helpers
# --------------------------------------------------------------------------
SIDE_OF = {0: "left", 180: "right", 90: "down", 270: "up"}   # pin angle (after rot) -> stub direction
STEP = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}
CH = 1.0   # approx. character width of 1.27 mm text


def pin_groups(ref, rot):
    """Pins grouped by connection point (stacked pins share one), in symbol coordinates."""
    lib_id = parts[ref]["lib_id"]
    groups = defaultdict(list)
    for n, p in PINS[lib_id].items():
        groups[(p["x"], p["y"])].append(n)
    out = []
    for (px, py), nums in groups.items():
        nets = {parts[ref]["pins"][n]["net"] for n in nums}
        assert len(nets) == 1, (ref, nums, nets)
        a = (PINS[lib_id][nums[0]]["angle"] + rot) % 360
        out.append((px, py, nums, nets.pop(), SIDE_OF[a]))
    return out


def extent(ref, rot):
    """Bounding box (dx0, dy0, dx1, dy1) around the symbol origin, including stubs,
    labels and power symbols."""
    lib_id = parts[ref]["lib_id"]
    xs, ys = [0.0], [0.0]
    for x1, y1, x2, y2 in RECTS[lib_id]:
        for px, py in ((x1, y1), (x2, y2)):
            x, y = xform(px, py, 0, 0, rot)
            xs.append(x)
            ys.append(y)
    for px, py, nums, net, side in pin_groups(ref, rot):
        x, y = xform(px, py, 0, 0, rot)
        xs.append(x)
        ys.append(y)
        if net is None:
            reach = 1.5
        elif net in SUPPLY:
            reach = 2.54 + (6 if side in ("up", "down") else 4 + CH * len(net))
        else:
            reach = 2.54 + 1 + CH * len(net)
        dx, dy = STEP[side]
        xs.append(x + dx * reach)
        ys.append(y + dy * reach)
        if side in ("up", "down") and net not in SUPPLY and net:
            pass
    return min(xs), min(ys) - 3.5, max(xs), max(ys) + 3.5


def terminate_all(ref, cx, cy, rot):
    for px, py, nums, net, side in pin_groups(ref, rot):
        x, y = xform(px, py, cx, cy, rot)
        x, y = round(x, 4), round(y, 4)
        if net is None:
            no_connect(x, y)
            continue
        dx, dy = STEP[side]
        stub = 2.54
        ex, ey = x + dx * stub, y + dy * stub
        if net in SUPPLY:
            natural = "down" if net == "GND" else "up"
            if side == natural:
                power(net, x, y)
            elif side in ("left", "right"):
                wire(x, y, ex, ey)
                power(net, ex, ey, side)
            else:  # stub leaves the 'wrong' way: symbol points along the stub
                wire(x, y, ex, ey)
                power(net, ex, ey, side)
            continue
        wire(x, y, ex, ey)
        label(net, ex, ey, {"left": 180, "right": 0, "up": 90, "down": 270}[side])


def best_rot(ref):
    """Two-pin parts stand upright with GND at the bottom / supply at the top."""
    lib_id = parts[ref]["lib_id"]
    if 2 < len(PINS[lib_id]) <= 8:   # small multi-pin parts (resistor arrays): fewest upside-down supplies
        def wrong(rot):
            return sum(1 for *_, net, side in pin_groups(ref, rot)
                       if (net == "GND" and side == "up") or (net in POSITIVE and side == "down"))
        return min((0, 180), key=wrong)
    if len(PINS[lib_id]) != 2:
        return 0
    p1 = PINS[lib_id]["1"]
    vertical = p1["x"] == PINS[lib_id]["2"]["x"]
    cands = (0, 180) if vertical else (270, 90)
    n1, n2 = parts[ref]["pins"]["1"]["net"], parts[ref]["pins"]["2"]["net"]

    def score(rot):
        top_pin = min(("1", "2"), key=lambda n: xform(PINS[lib_id][n]["x"], PINS[lib_id][n]["y"], 0, 0, rot)[1])
        top, bot = (n1, n2) if top_pin == "1" else (n2, n1)
        return (bot == "GND") * 2 + (top in POSITIVE) * 2 + (top != "GND") + (bot not in POSITIVE)
    return max(cands, key=score)


def place(ref, cx, cy, rot):
    p = parts[ref]
    dx0, dy0, dx1, dy1 = extent(ref, rot)
    big = len(PINS[p["lib_id"]]) > 2
    extra = [("MPN", p["mpn"]), ("DigiKey", p["dk"])] if p["mpn"] else []
    if big:
        ra = (cx + dx0 + 1, cy + dy0 + 1.5, 0, "left")
        va = (cx + dx0 + 1, cy + dy1 - 1.5, 0, "left")
    else:
        side = rot in (90, 270)          # field angles are relative to the symbol
        off = 3.81 if side else 2.54
        ra = (cx + off, cy - 1.27, 90 if side else 0, "left")
        va = (cx + off, cy + 1.27, 90 if side else 0, "left")
    symbol(p["lib_id"], ref, p["value"], cx, cy, rot, p["footprint"], p["description"],
           ref_at=ra, val_at=va, extra=extra, in_bom=p["in_bom"])
    terminate_all(ref, cx, cy, rot)


def flow(refs, x0, y0, width, gap=5.08, rot_of=None):
    """Place refs left to right inside [x0, x0+width], wrapping rows. Returns bottom y."""
    x, y, row_h = x0, y0, 0.0
    for ref in refs:
        rot = (rot_of or {}).get(ref, best_rot(ref))
        dx0, dy0, dx1, dy1 = extent(ref, rot)
        w, h = dx1 - dx0, dy1 - dy0
        if x + w > x0 + width and x > x0:
            x, y, row_h = x0, y + row_h + gap, 0.0
        cx, cy = snap(x - dx0), snap(y - dy0)
        # small parts need room for their ref/value text on the right
        if len(PINS[parts[ref]["lib_id"]]) <= 2:
            w = max(w, dx1 - dx0 + 9)
        place(ref, cx, cy, rot)
        x += w + gap
        row_h = max(row_h, h)
    return y + row_h


# --------------------------------------------------------------------------
# Layout (A1 landscape, 841 x 594 mm)
# --------------------------------------------------------------------------
PAPER = "A1"
M = 10.16
blocks = [
    # title, x, y, width, refs
    ("Power: USB-C, fuse, ESD, 3.3 V LDO, star point", M, M, 190,
     ["J1", "U2", "F1", "U3", "R1", "R2", "C1", "C2", "C3", "NT1"]),
    ("MCU: ESP32-S3-WROOM-1-N16R2", 210, M, 215,
     ["U1", "C4", "C5", "R3", "C6", "SW1", "SW2", "R4", "D1", "TP1", "TP2", "TP3", "TP4",
      "C22", "C23", "C24", "C25"]),
    ("I2C: RTC with CR1220 backup, BME280 socket", 435, M, 190,
     ["U11", "R5", "R6", "R14", "C9", "C10", "BT1", "J5"]),
    ("microSD, 4-bit SDMMC", 635, M, 195, ["J2", "R8", "R9", "R10", "R11", "R12", "R13", "C7", "C8"]),
    ("Row drive: 3x 74HC595, 220R series, mat rows", M, 205, 300,
     ["U4", "U5", "U6", "RN1", "RN2", "RN3", "RN4", "RN5", "R7", "C11", "C12", "C13", "C18", "C20"]),
    ("Column sense: 4x CD74HC4067, 4.7k pulldowns, mat columns", 320, 205, 510,
     ["U7", "U8", "U9", "U10"] + [f"RN{k}" for k in range(6, 22)] +
     ["C14", "C15", "C16", "C17", "C19", "C21"]),
    ("Mat harness: JST-XH rows (5,3,5,3,2) - header pin 1 = highest line of each plug", M, 400, 300,
     [f"J{11 + i}" for i in range(5)]),
    ("Mat harness: JST-XH columns (5,3,3,5 per mux) - header pin 1 = highest line of each plug", 320, 400, 510,
     [f"J{21 + i}" for i in range(16)]),
]
placed = set()
bottoms = []
for title, x, y, w, refs in blocks:
    bottom = flow(refs, x + 2.54, y + 10.16, w - 5.08)
    box(x, y, x + w, bottom + 5.08, title)
    bottoms.append(bottom + 5.08)
    placed |= set(refs)

# mechanical + power flags
rest = [r for r in parts if r not in placed]
assert all(r.startswith("H") for r in rest), rest
ym = max(bottoms) + 10.16
flow(rest, M + 2.54, ym + 10.16, 120)
box(M, ym, M + 125, ym + 30, "Mounting holes")

fx, fy = snap(M + 140), snap(ym + 20)
for k, net in enumerate(["VBUS", "+5V", "+3.3VA", "GND"]):
    x = snap(fx + k * 15.24)
    flag(x, fy, k + 1)
    wire(x, fy, x, fy + 5.08)
    power(net, x, fy + 5.08, "down" if net != "GND" else None)
x = snap(fx + 4 * 15.24)
flag(x, fy, 5)
wire(x, fy, x, fy + 5.08)
label("VBAT", x, fy + 5.08, 270)
box(M + 130, ym, M + 230, ym + 30, "ERC power flags")

notes = (
    "NOTES\n"
    "- One 3.3 V regulator (U3). NT1 is the star point at its output: +3V3 feeds the module, microSD and RTC;\n"
    "  +3.3VA feeds only the row drivers and muxes, so module current never flows in the mat's supply copper.\n"
    "  C20/C21 are the user's own 47 uF capacitors (not in the BOM), one at each end of the mat circuit.\n"
    "- GPIO: ADC_A-D = IO4-7 (ADC1), MUX_S0-S3 = IO15-18, ROW SER/SRCLK/RCLK/~OE = IO8-11, I2C SCL/SDA = IO12/13\n"
    "  (same as the breadboard, firmware/mat18x64 runs unchanged). USB = IO19/20, BOOT = IO0, LED = IO48,\n"
    "  RTC ~INT = IO14 (use the internal pull-up), SD CMD/CLK/D0/D1/D2/D3/CD = IO38/39/40/41/42/2/1. IO35-37 unused.\n"
    "- C22-C25: 100 pF C0G at the ADC pads against 2.4 GHz radio pickup (tau 0.5 us with the 4.7k column source).\n"
    "  Value can be changed; up to ~1 nF works but needs a longer mux settle in firmware (now 20 us).\n"
    "- U1 is the N16R2 (quad PSRAM): the PCB firmware env needs a board file with qio PSRAM, not the devboard's opi.\n"
    "- RTC firmware setup (App. Manual): BSM = 10 (level switching), TCM = 00 (trickle charger off, CR1220 is not\n"
    "  rechargeable), NCLKE = 1 (CLKOUT off); store in EEPROM. I2C address 0x51; BME280 at 0x76.\n"
    "- Mat harness: 21 vertical JST-XH headers for the existing plugs. Header pin 1 carries the HIGHEST\n"
    "  row/column of its plug (e.g. J11: pin 1 = ROW5 ... pin 5 = ROW1).\n"
    "- Trace widths by current: VBUS/+5V 0.6 mm (0.5 A fuse), +3V3/+3.3VA/GND 0.4 mm (0.5 A Wi-Fi peaks, plus GND\n"
    "  pour on both layers), signals, rows (<12 mA) and columns (<1 mA) 0.2 mm."
)
text(notes, M + 245, ym + 2.54, 2.0)

# --------------------------------------------------------------------------
# Write files
# --------------------------------------------------------------------------
lib_symbols = "\t(lib_symbols\n" + "\n".join(LIBS[k] for k in sorted(LIBS)) + "\n\t)"
sch = (
    "(kicad_sch\n\t(version 20260306)\n\t(generator \"eeschema\")\n\t(generator_version \"10.0\")\n"
    f'\t(uuid "{ROOT_UUID}")\n\t(paper "{PAPER}")\n'
    "\t(title_block\n\t\t(title \"Bed-exit mat controller: 18 x 64 PCB, JST-XH harness\")\n"
    "\t\t(date \"2026-11-19\")\n\t\t(rev \"A-JST\")\n"
    "\t\t(comment 1 \"Generated by gen_schematic.py from netlist.json; edit design.py, not this file\")\n"
    "\t\t(comment 2 \"ESP32-S3-WROOM-1 + 3x 74HC595 (rows) + 4x CD74HC4067 (cols) + microSD + RV-3032 RTC\")\n"
    "\t)\n" + lib_symbols + "\n" + "\n".join(items) +
    "\n\t(sheet_instances\n\t\t(path \"/\"\n\t\t\t(page \"1\")\n\t\t)\n\t)\n\t(embedded_fonts no)\n)\n"
)
(HERE / f"{NAME}.kicad_sch").write_text(sch)

nm, blk = CUSTOM_RAW[f"{LIB}:RV-3032-C7"]
(HERE / f"{LIB}.kicad_sym").write_text(
    "(kicad_symbol_lib\n\t(version 20251024)\n\t(generator \"kicad_symbol_editor\")\n"
    "\t(generator_version \"10.0\")\n" + blk + "\n)\n")
(HERE / "sym-lib-table").write_text(
    "(sym_lib_table\n  (version 7)\n"
    f"  (lib (name \"{LIB}\")(type \"KiCad\")(uri \"${{KIPRJMOD}}/{LIB}.kicad_sym\")"
    "(options \"\")(descr \"Project symbols: RV-3032-C7\"))\n)\n")
(HERE / "symbol_uuids.json").write_text(json.dumps({r: sym_uuid(r) for r in parts}, indent=1) + "\n")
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
    for net, s in want.items():
        if got.get(net) != s:
            errors.append(f"{net}: got {sorted(got.get(net, set()))[:6]} want {sorted(s)[:6]}")
    for name, s in got.items():
        if len(s) > 1 and name not in want:
            errors.append(f"schematic net {name} {sorted(s)} not in netlist.json")
    return errors, len(want)


if "--check" in sys.argv:
    sch_path = str(HERE / f"{NAME}.kicad_sch")
    rc, msg = cli("sch", "erc", "--severity-all", "--format", "report", "-o", str(HERE / "erc.rpt"), sch_path)
    print(msg.strip().splitlines()[-1] if msg.strip() else f"erc rc={rc}")
    errs, n = compare_netlist()
    print(f"netlist: {n} nets in netlist.json; {'OK' if not errs else 'MISMATCH'}")
    for e in errs[:30]:
        print("  ", e)
    rc, msg = cli("sch", "export", "pdf", "-o", str(HERE / f"{NAME}.pdf"), sch_path)
    print("pdf:", "ok" if rc == 0 else msg)
    if errs:
        sys.exit(1)
