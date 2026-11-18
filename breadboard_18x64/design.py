"""18 x 64 pressure-matrix breadboard: the single source of truth.

Defines the parts and netlist, places everything on breadboard holes, then
re-derives the connectivity from the breadboard (strips, rails, wires) and checks
it against the netlist. The KiCad schematic generator (gen_schematic.py) and the
3D viewer (viewer/index.html, fed by layout.json) both read what this writes.

    python3 design.py        # writes netlist.json + layout.json, prints the check

Architecture (why it is laid out this way is in README.md):
  * 18 mat rows are DRIVEN: 3x SN74HC595N in a chain, each output -> 220R -> row.
  * 64 mat columns are SENSED: 4x CD74HC4067 breakout modules with shared
    selects (every channel used), each column has a 4.7k pulldown, each mux SIG
    goes to its own ADC1 pin. Enables tied low.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROWS, COLS = 18, 64
P = 2.54  # breadboard pitch, mm

# --------------------------------------------------------------------------
# GPIO map. Everything is on the devboard's J1 header (the 3V3 ... GPIO14 / 5V /
# GND side), so the other header can sit in holes you can't reach.
# --------------------------------------------------------------------------
GPIO = {  # net -> (gpio, J1 pin)
    "ADC_A": (4, 4), "ADC_B": (5, 5), "ADC_C": (6, 6), "ADC_D": (7, 7),
    "MUX_S0": (15, 8), "MUX_S1": (16, 9), "MUX_S2": (17, 10), "MUX_S3": (18, 11),
    "ROW_SER": (8, 12), "ROW_SRCLK": (9, 15), "ROW_RCLK": (10, 16), "ROW_OE_N": (11, 17),
    # BME280 on I2C. GPIO12/13 are free on J1 and are not strapping pins (GPIO3 and
    # GPIO46 are: a pulled-up GPIO46 would break BOOT-button download mode).
    "I2C_SCL": (12, 18), "I2C_SDA": (13, 19),
}

# ESP32-S3-DevKitC-1 headers (Espressif user guide v1.1). Symbol pin n = J1-n,
# pin 22+n = J3-n.
J1_NAMES = ["3V3", "3V3", "RST", "GPIO4", "GPIO5", "GPIO6", "GPIO7", "GPIO15", "GPIO16",
            "GPIO17", "GPIO18", "GPIO8", "GPIO3", "GPIO46", "GPIO9", "GPIO10", "GPIO11",
            "GPIO12", "GPIO13", "GPIO14", "5V", "GND"]
J3_NAMES = ["GND", "TX/GPIO43", "RX/GPIO44", "GPIO1", "GPIO2", "GPIO42", "GPIO41", "GPIO40",
            "GPIO39", "GPIO38", "GPIO37", "GPIO36", "GPIO35", "GPIO0", "GPIO45", "GPIO48",
            "GPIO47", "GPIO21", "GPIO20", "GPIO19", "GND", "GND"]

SR_PINS = {1: "QB", 2: "QC", 3: "QD", 4: "QE", 5: "QF", 6: "QG", 7: "QH", 8: "GND",
           9: "QH'", 10: "~{SRCLR}", 11: "SRCLK", 12: "RCLK", 13: "~{OE}", 14: "SER",
           15: "QA", 16: "VCC"}
# Muxes are CD74HC4067 breakout modules. Pin NUMBERS follow the bare chip (so the
# KiCad CD74HC4067 symbol still applies); pin NAMES are the module's silkscreen.
MUX_PINS = {1: "SIG", 10: "S0", 11: "S1", 12: "GND", 13: "S3", 14: "S2", 15: "EN", 24: "VCC"}
for _ch in range(16):
    MUX_PINS[9 - _ch if _ch < 8 else 31 - _ch] = f"C{_ch}"
MUX_NAME_TO_PIN = {v: k for k, v in MUX_PINS.items()}


def sr_out_pin(bit: int) -> int:
    """74HC595 pin for output bit (0 = QA ... 7 = QH)."""
    return 15 if bit == 0 else bit


def mux_in_pin(ch: int) -> int:
    return 9 - ch if ch < 8 else 31 - ch


MUX_REFS = ["U4", "U5", "U6", "U7"]
BME_REF = "U8"
BME_PINS = {1: "VIN", 2: "GND", 3: "SCL", 4: "SDA"}  # common 4-pin I2C module order
MUX_LETTER = "ABCD"
SR_REFS = ["U1", "U2", "U3"]

# --------------------------------------------------------------------------
# Parts + netlist
# --------------------------------------------------------------------------
parts: dict[str, dict] = {}


def part(ref, value, lib_id, footprint, desc, pins, names=None, group=""):
    parts[ref] = {
        "ref": ref, "value": value, "lib_id": lib_id, "footprint": footprint,
        "description": desc, "group": group,
        "pins": {str(n): {"name": (names or {}).get(n, str(n)), "net": net}
                 for n, net in pins.items()},
    }


# Devboard
dev_pins, dev_names = {}, {}
for i, nm in enumerate(J1_NAMES, 1):
    dev_pins[i], dev_names[i] = None, nm
for i, nm in enumerate(J3_NAMES, 1):
    dev_pins[22 + i], dev_names[22 + i] = None, nm
dev_pins[1] = dev_pins[2] = "+3V3"
for n in (22, 23, 43, 44):
    dev_pins[n] = "GND"
for net, (gpio, j1) in GPIO.items():
    assert dev_names[j1] == f"GPIO{gpio}", (net, gpio, j1)
    dev_pins[j1] = net
part("A1", "ESP32-S3-DevKitC-1 (N16R8)", "bed_exit_bb:ESP32-S3-DevKitC-1", "",
     "ESP32-S3-N16R8 devboard. Only the J1 header is used.", dev_pins, dev_names, "mcu")

# Shift registers
for i, ref in enumerate(SR_REFS):
    pins = {8: "GND", 16: "+3V3", 10: "+3V3", 11: "ROW_SRCLK", 12: "ROW_RCLK", 13: "ROW_OE_N",
            14: "ROW_SER" if i == 0 else f"SR_CHAIN{i}", 9: f"SR_CHAIN{i + 1}" if i < 2 else None}
    for bit in range(8):
        r = 8 * i + bit + 1
        pins[sr_out_pin(bit)] = f"DRV{r}" if r <= ROWS else None
    part(ref, "SN74HC595N", "74xx:74HC595", "Package_DIP:DIP-16_W7.62mm",
         f"Row driver {i + 1}/3: rows {8 * i + 1}-{min(8 * i + 8, ROWS)}", pins, SR_PINS, "drive")

# Muxes
for m, ref in enumerate(MUX_REFS):
    pins = {1: f"ADC_{MUX_LETTER[m]}", 10: "MUX_S0", 11: "MUX_S1", 14: "MUX_S2", 13: "MUX_S3",
            12: "GND", 15: "GND", 24: "+3V3"}
    for ch in range(16):
        c = 16 * m + ch + 1
        pins[mux_in_pin(ch)] = f"COL{c}" if c <= COLS else None
    hi = min(16 * m + 16, COLS)
    part(ref, "CD74HC4067 breakout", "74xx:CD74HC4067M", "",
         f"Column mux {MUX_LETTER[m]} (breakout module): columns {16 * m + 1}-{hi}", pins, MUX_PINS, "sense")

# Resistors / caps / mat connectors
for r in range(1, ROWS + 1):
    part(f"R{r}", "220", "Device:R", "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal",
         f"Row {r} series resistor", {1: f"DRV{r}", 2: f"ROW{r}"}, group="drive")
for c in range(1, COLS + 1):
    part(f"R{ROWS + c}", "4.7k", "Device:R", "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal",
         f"Column {c} pulldown", {1: f"COL{c}", 2: "GND"}, group="sense")
R_OE = f"R{ROWS + COLS + 1}"
part(R_OE, "10k", "Device:R", "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal",
     "OE pull-up: row outputs stay off until firmware enables them", {1: "ROW_OE_N", 2: "+3V3"},
     group="drive")
CAP_FOR = {}
for k, ref in enumerate(SR_REFS + MUX_REFS, 1):
    CAP_FOR[ref] = f"C{k}"
    part(f"C{k}", "100n", "Device:C", "Capacitor_THT:C_Disc_D3.0mm_W1.6mm_P2.50mm",
         f"Decoupling for {ref}", {1: "+3V3", 2: "GND"}, group="drive" if ref in SR_REFS else "sense")
# BME280 temperature sensor: a 4-pin I2C breakout (VIN GND SCL SDA). Such modules
# carry their own SDA/SCL pull-ups; SDO sets the address (0x76 or 0x77, the
# firmware tries both). On a 6-pin module leave CSB and SDO unconnected.
part(BME_REF, "BME280 module", "bed_exit_bb:BME280_Module", "",
     "Temperature sensor (BME280 I2C breakout)", {1: "+3V3", 2: "GND", 3: "I2C_SCL", 4: "I2C_SDA"},
     BME_PINS, "mcu")
part("J1", "MAT_ROWS", "Connector_Generic:Conn_01x18", "", "Mat rows 1-18 (driven)",
     {r: f"ROW{r}" for r in range(1, ROWS + 1)}, group="mat")
# KiCad's Connector_Generic stops at 01x60, so the 64-pin one is in bed_exit_bb.
part("J2", "MAT_COLS", "bed_exit_bb:Conn_01x64", "", "Mat columns 1-64 (sensed)",
     {c: f"COL{c}" for c in range(1, COLS + 1)}, group="mat")


def netlist_sets() -> dict[str, set]:
    nets = defaultdict(set)
    for ref, p in parts.items():
        for n, info in p["pins"].items():
            if info["net"]:
                nets[info["net"]].add((ref, n))
    return nets


# --------------------------------------------------------------------------
# Breadboard geometry
# --------------------------------------------------------------------------
ROW_LETTERS = "abcdefghij"
# y of each hole row from the board's top edge (mm); inner rail 3 pitches from
# row a/j, outer rail 4 pitches.
_M = 3.17
ROW_Y = {"T_OUT": _M, "T_IN": _M + P}
for k, L in enumerate("abcde"):
    ROW_Y[L] = _M + 4 * P + k * P
for k, L in enumerate("fghij"):
    ROW_Y[L] = ROW_Y["e"] + 3 * P + k * P
ROW_Y["B_IN"] = ROW_Y["j"] + 3 * P
ROW_Y["B_OUT"] = ROW_Y["B_IN"] + P
BOARD_H = 54.6

BOARD_TYPES = {
    "full": {"cols": 63, "w": 165.1, "rail_cols": [c for g in range(10) for c in range(3 + 6 * g, 8 + 6 * g)]},
    "half": {"cols": 30, "w": 82.5, "rail_cols": [c for g in range(5) for c in range(2 + 6 * g, 7 + 6 * g)]},
}
RAIL_NET_HINT = {"T_OUT": "+3V3", "T_IN": "GND", "B_IN": "GND", "B_OUT": "+3V3"}

boards = {
    # rot 0: world x = ox + local_x, world z = oz + local_y
    # rot 90 (clockwise in top view): world x = ox - local_y, world z = oz + local_x
    "DRIVE": {"type": "full", "ox": 0.0, "oz": 0.0, "rot": 0, "title": "Board 2 - row drive + mux D"},
    "SENSE": {"type": "full", "ox": 0.0, "oz": BOARD_H + 8.0, "rot": 0, "title": "Board 3 - column sense"},
    "MCU": {"type": "half", "ox": -6.0, "oz": 16.0, "rot": 90, "title": "Board 1 - MCU"},
}
for b in boards.values():
    bt = BOARD_TYPES[b["type"]]
    b.update(cols=bt["cols"], w=bt["w"], h=BOARD_H, x0=(bt["w"] - (bt["cols"] - 1) * P) / 2,
             rail_cols=bt["rail_cols"])


def T(board, col, row):
    assert 1 <= col <= boards[board]["cols"] and row in ROW_LETTERS, (board, col, row)
    return (board, "T", col, row)


def R(board, rail, col):
    assert col in boards[board]["rail_cols"], (board, rail, col)
    return (board, "R", rail, col)


def hole_local(h):
    b = boards[h[0]]
    if h[1] == "T":
        col, row = h[2], h[3]
    else:
        row, col = h[2], h[3]
    return b["x0"] + (col - 1) * P, ROW_Y[row]


def hole_world(h):
    b = boards[h[0]]
    lx, ly = hole_local(h)
    if b["rot"] == 0:
        return b["ox"] + lx, b["oz"] + ly
    return b["ox"] - ly, b["oz"] + lx


def strip_of(h):
    if h[1] == "T":
        return (h[0], "S", h[2], "top" if h[3] in "abcde" else "bot")
    return (h[0], "RAIL", h[2])


def hole_name(h):
    if h[1] == "T":
        return f"{h[0]} {h[3]}{h[2]}"
    return f"{h[0]} {h[2]} rail @{h[3]}"


# --------------------------------------------------------------------------
# Placement
# --------------------------------------------------------------------------
used: dict[tuple, str] = {}   # hole -> what occupies it
blocked: dict[tuple, str] = {}  # holes under a body
chips, resistors, caps, wires, matwires = [], [], [], [], []
devboard = {}


def occupy(h, who):
    if h in used:
        raise ValueError(f"hole {hole_name(h)} used twice: {used[h]} and {who}")
    if h in blocked:
        raise ValueError(f"hole {hole_name(h)} is under {blocked[h]} ({who})")
    used[h] = who


def rail_near(board, rail, col, avoid=()):
    cands = sorted(boards[board]["rail_cols"], key=lambda c: (abs(c - col), c))
    for c in cands:
        h = R(board, rail, c)
        if h not in used and c not in avoid:
            return h
    raise ValueError("no rail hole")


def rail_near_any(board, rails, col):
    cands = sorted(((abs(c - col), i, c) for i in range(len(rails)) for c in boards[board]["rail_cols"]))
    for _, i, c in cands:
        h = R(board, rails[i], c)
        if h not in used:
            return h
    raise ValueError("no rail hole")


WIRE_STYLE = {  # net/group -> color (dupont colour suggestion, hex for the viewer)
    "+3V3": ("red", "#d93a32"), "GND": ("black", "#2b2b2b"),
    "ADC": ("yellow", "#f2c12e"), "MUX_S0": ("blue", "#2f6fdb"), "MUX_S1": ("purple", "#8b55d6"),
    "MUX_S2": ("gray", "#9a9a9a"), "MUX_S3": ("white", "#f2f2f2"),
    "ROW_SER": ("green", "#2fa35a"), "SR_CHAIN": ("green", "#2fa35a"),
    "ROW_SRCLK": ("orange", "#f08a24"), "ROW_RCLK": ("brown", "#8a5a2e"), "ROW_OE_N": ("blue", "#4aa8e0"),
    "DRV": ("orange", "#e8a33a"), "ROW": ("mat lead", "#c94f8f"), "COL": ("mat lead", "#2c9c95"),
    "I2C_SCL": ("yellow", "#d9c84a"), "I2C_SDA": ("green", "#58b368"),
}


def style(net):
    for key in (net, net.rstrip("0123456789"), net.split("_")[0], net[:3]):
        if key in WIRE_STYLE:
            return WIRE_STYLE[key]
    raise KeyError(net)


STEPS = [
    "Boards and power distribution",
    "Place the 595s and the four mux breakouts",
    "Power, ground, enables and decoupling caps",
    "Shift-register bus, chain and OE pull-up",
    "220 Ω row resistors and output jumpers",
    "Mux select bus",
    "4.7 kΩ column pulldowns",
    "Devboard, BME280 and their wires",
    "Mat leads",
]


def wire(a, b, net, step, group, label=""):
    wid = f"W{len(wires) + 1}"
    occupy(a, wid)
    occupy(b, wid)
    name, color = style(net)
    wires.append({"id": wid, "a": a, "b": b, "net": net, "step": step, "group": group,
                  "color": color, "color_name": name, "label": label})


def dip(ref, board, x, npins, top_row, bot_row, step):
    """Notch on the RIGHT: pin 1 is top-right, pins run right-to-left along the top
    row, then left-to-right along the bottom row."""
    half = npins // 2
    pins = {}
    for p in range(1, npins + 1):
        pins[p] = T(board, x + half - p, top_row) if p <= half else T(board, x + p - half - 1, bot_row)
    for p, h in pins.items():
        occupy(h, f"{ref}.{p}")
    rows = ROW_LETTERS[ROW_LETTERS.index(top_row) + 1: ROW_LETTERS.index(bot_row)]
    for c in range(x, x + half):
        for rr in rows:
            if rr in "abcdefghij":
                blocked[T(board, c, rr)] = ref
    chips.append({"ref": ref, "board": board, "x": x, "npins": npins, "top": top_row,
                  "bot": bot_row, "step": step, "pins": {str(p): h for p, h in pins.items()},
                  "value": parts[ref]["value"], "kind": "dip"})
    return pins


MOD_CTRL = ["SIG", "S3", "S2", "S1", "S0", "EN", "VCC", "GND"]  # 1x8 header, left to right


def mux_module(ref, board, x, step):
    """CD74HC4067 breakout (~41 x 18.7 mm), 16 columns wide. Channel header in row c
    reading C15 ... C0 left to right; control header SIG S3 S2 S1 S0 EN VCC GND
    centred under it in row g (0.6 in. apart). The module covers rows d-f."""
    pins = {}
    for k in range(16):
        pins[MUX_NAME_TO_PIN[f"C{k}"]] = T(board, x + 15 - k, "c")
    for i, nm in enumerate(MOD_CTRL):
        pins[MUX_NAME_TO_PIN[nm]] = T(board, x + 4 + i, "g")
    for p, h in pins.items():
        occupy(h, f"{ref}.{p}")
    for c in range(x, x + 16):
        for rr in "def":
            blocked[T(board, c, rr)] = ref
    chips.append({"ref": ref, "board": board, "x": x, "npins": 24, "top": "c", "bot": "g",
                  "step": step, "pins": {str(p): h for p, h in pins.items()},
                  "value": parts[ref]["value"], "kind": "module"})
    return pins


def two_lead(lst, ref, a, b, step, kind):
    occupy(a, f"{ref}.1")
    occupy(b, f"{ref}.2")
    lst.append({"ref": ref, "a": a, "b": b, "step": step, "value": parts[ref]["value"], "kind": kind})


# ---------------- DRIVE board: 3x 595 + 18x 220R -------------------------------
SR_X = [1, 17, 33]
sr_pins = {}
for i, ref in enumerate(SR_REFS):
    sr_pins[ref] = dip(ref, "DRIVE", SR_X[i], 16, "e", "f", 2)

for i, ref in enumerate(SR_REFS):
    x, pins = SR_X[i], sr_pins[ref]
    col = lambda p: pins[p][2]
    wire(T("DRIVE", col(8), "a"), rail_near("DRIVE", "T_IN", col(8)), "GND", 3, "power", f"{ref} GND")
    wire(T("DRIVE", col(16), "j"), rail_near("DRIVE", "B_OUT", col(16)), "+3V3", 3, "power", f"{ref} VCC")
    wire(T("DRIVE", col(10), "j"), rail_near("DRIVE", "B_OUT", col(10)), "+3V3", 3, "power", f"{ref} SRCLR high")
    # decoupling cap across the bottom rails, right of the chip
    for c in sorted(boards["DRIVE"]["rail_cols"], key=lambda c: abs(c - (x + 4))):
        a, b = R("DRIVE", "B_OUT", c), R("DRIVE", "B_IN", c)
        if a not in used and b not in used:
            two_lead(caps, CAP_FOR[ref], a, b, 3, "cap")
            break

# bus: SRCLK / RCLK / OE daisy-chained along the bottom strips (in = h, out = i)
for p, net in ((11, "ROW_SRCLK"), (12, "ROW_RCLK"), (13, "ROW_OE_N")):
    for i in range(2):
        a, b = sr_pins[SR_REFS[i]][p], sr_pins[SR_REFS[i + 1]][p]
        wire(T("DRIVE", a[2], "i"), T("DRIVE", b[2], "h"), net, 4, "sr-bus")
for i in range(2):  # QH' -> next SER
    a, b = sr_pins[SR_REFS[i]][9], sr_pins[SR_REFS[i + 1]][14]
    wire(T("DRIVE", a[2], "i"), T("DRIVE", b[2], "h"), f"SR_CHAIN{i + 1}", 4, "sr-bus",
         f"{SR_REFS[i]} QH' → {SR_REFS[i + 1]} SER")
oe_col = sr_pins["U1"][13][2]
two_lead(resistors, R_OE, T("DRIVE", oe_col, "j"), rail_near("DRIVE", "B_OUT", oe_col), 4, "pullup")

# row resistors straddle the centre channel (lead in d, lead in g), right after each
# chip; outputs reach them with nested jumpers so R1..R18 read left to right.
ROW_RES_COL = {}
for i, ref in enumerate(SR_REFS):
    x, pins = SR_X[i], sr_pins[ref]
    for bit in range(8):
        r = 8 * i + bit + 1
        if r > ROWS:
            continue
        rc = x + 8 + bit
        ROW_RES_COL[r] = rc
        two_lead(resistors, f"R{r}", T("DRIVE", rc, "d"), T("DRIVE", rc, "g"), 5, "row")
        out = pins[sr_out_pin(bit)]
        if bit == 0:  # QA is on the bottom row: hop across the channel
            wire(T("DRIVE", out[2], "g"), T("DRIVE", rc, "c"), f"DRV{r}", 5, "drv",
                 f"{ref} QA → R{r}")
        else:
            wire(T("DRIVE", out[2], "b"), T("DRIVE", rc, "b"), f"DRV{r}", 5, "drv",
                 f"{ref} {SR_PINS[sr_out_pin(bit)]} → R{r}")
        matwires.append({"ref": "J1", "pin": r, "net": f"ROW{r}", "hole": T("DRIVE", rc, "i"),
                         "label": f"R{r}", "step": 9})
        occupy(T("DRIVE", rc, "i"), f"J1.{r}")

# ---------------- muxes: A, B, C on SENSE, D at the right end of DRIVE ----------
# Four 16-column breakouts don't fit on one 63-column board.
MUX_AT = {"U4": ("SENSE", 3), "U5": ("SENSE", 20), "U6": ("SENSE", 37), "U7": ("DRIVE", 46)}
mux_pins = {ref: mux_module(ref, bd, x, 2) for ref, (bd, x) in MUX_AT.items()}

for m, ref in enumerate(MUX_REFS):
    bd, pins = MUX_AT[ref][0], mux_pins[ref]
    col = lambda nm: pins[MUX_NAME_TO_PIN[nm]][2]
    wire(T(bd, col("EN"), "j"), rail_near(bd, "B_IN", col("EN")), "GND", 3, "power", f"{ref} EN low")
    wire(T(bd, col("VCC"), "j"), rail_near(bd, "B_OUT", col("VCC")), "+3V3", 3, "power", f"{ref} VCC")
    wire(T(bd, col("GND"), "j"), rail_near(bd, "B_IN", col("GND")), "GND", 3, "power", f"{ref} GND")
    for c in sorted(boards[bd]["rail_cols"], key=lambda c: abs(c - (col("GND") + 2))):
        a, b = R(bd, "B_OUT", c), R(bd, "B_IN", c)
        if a not in used and b not in used:
            two_lead(caps, CAP_FOR[ref], a, b, 3, "cap")
            break

# select bus along the control-header strips (in = h, out = i): A -> B -> C -> D
for nm in ("S0", "S1", "S2", "S3"):
    for m in range(3):
        ra, rb = MUX_REFS[m], MUX_REFS[m + 1]
        a, b = mux_pins[ra][MUX_NAME_TO_PIN[nm]], mux_pins[rb][MUX_NAME_TO_PIN[nm]]
        wire(T(a[0], a[2], "i"), T(b[0], b[2], "h"), f"MUX_{nm}", 6, "mux-bus", f"{ra} {nm} \u2192 {rb} {nm}")

# pulldowns (row a -> a top GND rail) + mat lead holes (row b). On both full boards
# both top rails are GND: a rail has no hole in every 6th column, and a second rail
# lets the strip next to such a gap still drop straight down into GND.
TOP_GND = {"SENSE": ["T_IN", "T_OUT"], "DRIVE": ["T_IN", "T_OUT"]}
for m, ref in enumerate(MUX_REFS):
    bd = MUX_AT[ref][0]
    for ch in range(16):
        c = 16 * m + ch + 1
        if c > COLS:
            continue
        h = mux_pins[ref][mux_in_pin(ch)]
        two_lead(resistors, f"R{ROWS + c}", T(bd, h[2], "a"), rail_near_any(bd, TOP_GND[bd], h[2]), 7,
                 "pulldown")
        lead = T(bd, h[2], "b")
        occupy(lead, f"J2.{c}")
        matwires.append({"ref": "J2", "pin": c, "net": f"COL{c}", "hole": lead, "label": f"C{c}",
                         "step": 9, "side": "top"})

# ---------------- MCU board: devboard + its wires --------------------------------
# J1 in row b (row a stays reachable), J3 in row j (unreachable; nothing needed there).
# J1 pin n sits in column 23 - n, so the USB end (pin 22) is at column 1.
dev_holes = {}
for n in range(1, 23):
    dev_holes[n] = T("MCU", 23 - n, "b")
    dev_holes[22 + n] = T("MCU", 23 - n, "j")
for n, h in dev_holes.items():
    occupy(h, f"A1.{n}")
for c in range(1, 23):
    for rr in "cdefghi":
        blocked[T("MCU", c, rr)] = "A1"
devboard = {"ref": "A1", "board": "MCU", "pins": {str(n): h for n, h in dev_holes.items()}, "step": 8}


def j1a(n):
    return T("MCU", dev_holes[n][2], "a")


# power: devboard -> MCU board right-hand rails -> the other two boards
wire(j1a(2), rail_near("MCU", "T_OUT", dev_holes[2][2]), "+3V3", 8, "power", "devboard 3V3 → rail")
wire(j1a(22), rail_near("MCU", "T_IN", dev_holes[22][2]), "GND", 8, "power", "devboard GND → rail")
wire(rail_near("MCU", "T_OUT", 10), rail_near("DRIVE", "B_OUT", 3), "+3V3", 1, "power", "3V3 to board 2")
wire(rail_near("MCU", "T_IN", 10), rail_near("DRIVE", "B_IN", 3), "GND", 1, "power", "GND to board 2")
wire(rail_near("MCU", "T_OUT", 28), rail_near("SENSE", "B_OUT", 3), "+3V3", 1, "power", "3V3 to board 3")
wire(rail_near("MCU", "T_IN", 28), rail_near("SENSE", "B_IN", 3), "GND", 1, "power", "GND to board 3")
for bd, c in (("DRIVE", 44), ("SENSE", 61)):
    wire(rail_near(bd, "B_IN", c), rail_near(bd, "T_IN", c), "GND", 1, "power",
         "bridge bottom GND rail to top GND rail")
wire(rail_near("SENSE", "T_IN", 59), rail_near("SENSE", "T_OUT", 59), "GND", 1, "power",
     "board 3: outer top rail is GND too")
wire(rail_near("DRIVE", "T_IN", 39), rail_near("DRIVE", "T_OUT", 39), "GND", 1, "power",
     "board 2: outer top rail is GND too")

# BME280 breakout standing upright in row c, columns 26-29 (past the devboard's
# antenna-end overhang): VIN GND SCL SDA left to right. Its wires leave from row a.
BME_X = 26
bme_holes = {n: T("MCU", BME_X + n - 1, "c") for n in BME_PINS}
for n, h in bme_holes.items():
    occupy(h, f"{BME_REF}.{n}")
chips.append({"ref": BME_REF, "board": "MCU", "x": BME_X, "npins": 4, "top": "c", "bot": "c", "step": 8,
              "pins": {str(n): h for n, h in bme_holes.items()}, "value": parts[BME_REF]["value"],
              "kind": "sensor"})
bme_a = lambda n: T("MCU", bme_holes[n][2], "a")
wire(bme_a(1), rail_near("MCU", "T_OUT", bme_holes[1][2]), "+3V3", 8, "power", "BME280 VIN → 3V3 rail")
wire(bme_a(2), rail_near("MCU", "T_IN", bme_holes[2][2]), "GND", 8, "power", "BME280 GND → GND rail")

# signal wires
targets = {
    "ROW_SER": T("DRIVE", sr_pins["U1"][14][2], "h"),
    "ROW_SRCLK": T("DRIVE", sr_pins["U1"][11][2], "h"),
    "ROW_RCLK": T("DRIVE", sr_pins["U1"][12][2], "h"),
    "ROW_OE_N": T("DRIVE", sr_pins["U1"][13][2], "h"),
}
for nm in ("S0", "S1", "S2", "S3"):
    targets[f"MUX_{nm}"] = T("SENSE", mux_pins["U4"][MUX_NAME_TO_PIN[nm]][2], "h")
for m, ref in enumerate(MUX_REFS):
    h = mux_pins[ref][1]
    targets[f"ADC_{MUX_LETTER[m]}"] = T(h[0], h[2], "h")
targets["I2C_SCL"] = bme_a(3)
targets["I2C_SDA"] = bme_a(4)
for net, (gpio, j1pin) in GPIO.items():
    wire(j1a(j1pin), targets[net], net, 8, "mcu", f"GPIO{gpio} → {net}")

# --------------------------------------------------------------------------
# Check: rebuild connectivity from the breadboard and compare with the netlist
# --------------------------------------------------------------------------
class DSU:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


def check():
    d = DSU()
    pin_node = {}
    for ch in chips:
        for p, h in ch["pins"].items():
            pin_node[(ch["ref"], p)] = strip_of(h)
    for p, h in devboard["pins"].items():
        pin_node[("A1", p)] = strip_of(h)
    for it in resistors + caps:
        pin_node[(it["ref"], "1")] = strip_of(it["a"])
        pin_node[(it["ref"], "2")] = strip_of(it["b"])
    for mw in matwires:
        pin_node[(mw["ref"], str(mw["pin"]))] = strip_of(mw["hole"])
    for w in wires:
        d.union(strip_of(w["a"]), strip_of(w["b"]))
    # the devboard ties its own 3V3 pins together and its GND pins together
    d.union(pin_node[("A1", "1")], pin_node[("A1", "2")])
    for n in ("23", "43", "44"):
        d.union(pin_node[("A1", "22")], pin_node[("A1", n)])

    got = defaultdict(set)
    for key, node in pin_node.items():
        got[d.find(node)].add(key)
    want = netlist_sets()
    errors = []
    connected_pins = {k for s in want.values() for k in s}
    got_sets = [s for s in got.values()]
    for net, s in want.items():
        match = [g for g in got_sets if s & g]
        if len(match) != 1:
            errors.append(f"{net}: split across {len(match)} breadboard nodes")
            continue
        extra = {k for k in match[0] - s if k in connected_pins}
        missing = s - match[0]
        if missing:
            errors.append(f"{net}: missing {sorted(missing)}")
        if extra:
            errors.append(f"{net}: shorted to {sorted(extra)}")
    for g in got_sets:  # unconnected pins must not share a node with anything else
        loose = [k for k in g if k not in connected_pins]
        if loose and len(g) > 1:
            errors.append(f"unconnected pins share a node: {sorted(g)}")
    for ref, p in parts.items():  # every netlist pin must exist on the board
        for n, info in p["pins"].items():
            if info["net"] and (ref, n) not in pin_node:
                errors.append(f"{ref}.{n} ({info['net']}) not placed")
    # net name of every strip / rail that anything touches (for the viewer's hover)
    root_net = {}
    for key, node in pin_node.items():
        net = parts[key[0]]["pins"][key[1]]["net"]
        if net:
            root_net[d.find(node)] = net
    nodes = set(pin_node.values()) | {strip_of(w[k]) for w in wires for k in "ab"}
    strip_net.clear()
    strip_net.update({n: root_net.get(d.find(n)) for n in nodes})
    return errors


strip_net: dict[tuple, str | None] = {}


def export():
    def hj(h):
        x, z = hole_world(h)
        return {"id": list(h), "x": round(x, 3), "z": round(z, 3), "name": hole_name(h)}

    lay = {
        "rows": ROWS, "cols": COLS, "pitch": P, "row_y": ROW_Y, "steps": STEPS,
        "boards": {k: {kk: vv for kk, vv in v.items()} for k, v in boards.items()},
        "chips": [{**c, "pins": {p: hj(h) for p, h in c["pins"].items()},
                   "pin_names": {p: parts[c["ref"]]["pins"][p]["name"] for p in c["pins"]},
                   "pin_nets": {p: parts[c["ref"]]["pins"][p]["net"] for p in c["pins"]},
                   "description": parts[c["ref"]]["description"]} for c in chips],
        "devboard": {**devboard, "pins": {p: hj(h) for p, h in devboard["pins"].items()},
                     "pin_names": {p: parts["A1"]["pins"][p]["name"] for p in devboard["pins"]},
                     "pin_nets": {p: parts["A1"]["pins"][p]["net"] for p in devboard["pins"]}},
        "resistors": [{**r, "a": hj(r["a"]), "b": hj(r["b"]),
                       "nets": [parts[r["ref"]]["pins"]["1"]["net"], parts[r["ref"]]["pins"]["2"]["net"]],
                       "description": parts[r["ref"]]["description"]} for r in resistors],
        "caps": [{**c, "a": hj(c["a"]), "b": hj(c["b"]), "description": parts[c["ref"]]["description"]}
                 for c in caps],
        "wires": [{**w, "a": hj(w["a"]), "b": hj(w["b"])} for w in wires],
        "matwires": [{**mw, "hole": hj(mw["hole"])} for mw in matwires],
        "gpio": {net: {"gpio": g, "j1": j} for net, (g, j) in GPIO.items()},
        "holes": {"|".join(map(str, h)): who for h, who in used.items()},
        "strips": {"|".join(map(str, k)): v for k, v in strip_net.items()},
        "parts": {ref: {"value": p["value"], "description": p["description"],
                        "pins": {n: [i["name"], i["net"]] for n, i in p["pins"].items()}}
                  for ref, p in parts.items()},
    }
    (HERE / "layout.json").write_text(json.dumps(lay, indent=1))
    (HERE / "netlist.json").write_text(json.dumps(parts, indent=1))


if __name__ == "__main__":
    errs = check()
    export()
    n_res = len(resistors)
    print(f"parts={len(parts)} chips={len(chips)} resistors={n_res} caps={len(caps)} "
          f"wires={len(wires)} mat leads={len(matwires)} holes used={len(used)}")
    by_step = defaultdict(int)
    for w in wires:
        by_step[w["step"]] += 1
    print("wires per step:", dict(sorted(by_step.items())))
    if errs:
        print("BREADBOARD != NETLIST:")
        for e in errs:
            print("  ", e)
        raise SystemExit(1)
    print("breadboard connectivity matches the netlist")
