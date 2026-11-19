"""Build bed_exit_18x64_jst.kicad_pcb (placement, nets, outline, GND pours) from netlist.json.

Run with KiCad's Python (pcbnew):
    /Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3 build_pcb.py

Footprints are linked to the schematic symbols (same UUIDs as gen_schematic.py), so
"Update PCB from Schematic" recognises them. Routing is done afterwards with the
KiCad MCP (export_dsn -> Freerouting -> import_ses); this script never routes.

Board: 126 x 92 mm, 2 layers. JST variant: the user's mat harness plugs into 21 vertical
JST-XH headers, rows (5,3,5,3,2) down the left edge and columns (5,3,3,5 per mux) in two rows
along the bottom edge. ESP32 antenna on the top edge; USB-C top-left; microSD on the right edge.
"""
import json
import sys
from pathlib import Path

import pcbnew

HERE = Path(__file__).resolve().parent
NAME = "bed_exit_18x64_jst"
FPDIR = "/Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints/"
OX, OY = 40.0, 40.0          # board origin on the sheet
W, H = 126.0, 92.0

parts = json.loads((HERE / "netlist.json").read_text())
uuids = json.loads((HERE / "symbol_uuids.json").read_text())
sys.path.insert(0, str(HERE))
from design import ROW_PLUGS, COL_PLUGS  # noqa: E402

# ------------------------------------------------------------------ placement
# ref: (x, y, rotation_deg) in board coordinates (mm from the top-left corner)
DX = W - 114.0                                  # right-hand cluster moves with the wider board
P = {}
P["U1"] = (60, 12.75, 0)                       # module: antenna flush with the top edge
P["J1"] = (16, 3.1, 180)                       # USB-C, opening on the top edge ("PCB Edge" at y=0)
P["F1"] = (8.0, 13.5, 90)
P["U2"] = (16, 14.6, 90)                       # USB ESD: D+ flows 6->1, D- 4->3
P["R1"] = (21.6, 11.0, 90)                     # CC1, right of the connector
P["R2"] = (10.9, 10.4, 90)                     # CC2, left of the connector
P["U3"] = (14, 19.5, 0)                        # LDO
P["C1"] = (8.5, 19.5, 90)
P["C2"] = (19.5, 19.5, 90)
P["NT1"] = (22.5, 19.5, 0)                     # star point, right at the LDO output cap
# module 3V3 decoupling in a row level with pins 1 (GND) / 2 (3V3), smallest next to the pins;
# this keeps the strip beside pins 4-7 free for the ADC bypass caps
P["C3"] = (43.5, 7.5, 0)                       # 47 uF bulk at the module 3V3 pin
P["C4"] = (46.85, 8.3, 90)
P["C5"] = (48.75, 8.3, 90)
# ADC bypass caps (100 pF) in a column right beside U1 pins 4-7 (IO4-7, ADC_A-D): ADC pad facing
# the module pin, GND pad outward to its own via. 1.56 mm pitch (0603 courtyards just clear),
# centred on the four pins, so each pin-to-pad link is a ~1.8 mm straight track (pre-routed below).
ADC_CAPS = [("C22", "ADC_A", 4), ("C23", "ADC_B", 5), ("C24", "ADC_C", 6), ("C25", "ADC_D", 7)]
ADC_CAP_X, ADC_CAP_PITCH = 48.7, 1.56          # courtyard right edge 50.225 < U1 courtyard 50.255
ADC_VIA_X = 46.85                              # GND via just outside the cap courtyard
ADC_PIN_Y = {pin: round(12.75 - 5.26 + (pin - 1) * 1.27, 3) for _, _, pin in ADC_CAPS}   # 11.30 ... 15.11
ADC_MID = (ADC_PIN_Y[4] + ADC_PIN_Y[7]) / 2
ADC_CAP_Y = {ref: round(ADC_MID + (k - 1.5) * ADC_CAP_PITCH, 3) for k, (ref, _, _) in enumerate(ADC_CAPS)}
for ref, _, _ in ADC_CAPS:
    P[ref] = (ADC_CAP_X, ADC_CAP_Y[ref], 180)  # rot 180: pad 1 (ADC) on the module side
# hand-placed silkscreen references (board coordinates, upright)
P_REF = {"C5": (48.75, 6.1)}                   # above C5, clear of C4 and the pins
for ref, _, _ in ADC_CAPS:
    P_REF[ref] = (45.05, ADC_CAP_Y[ref])       # left of the GND vias, one per cap row
P["R3"] = (42.5, 12.5, 90)                     # EN pull-up
P["C6"] = (42.5, 15.8, 90)
P["SW1"] = (36.0, 11.0, 0)                     # RESET
P["SW2"] = (76.3, 26.5, 0)                     # BOOT, next to IO0 (pin 27)
P["R4"] = (68.5, 32.0, 0)
P["D1"] = (71.5, 32.0, 180)
P["TP1"] = (74.0, 10.0, 0)
P["TP2"] = (74.0, 13.5, 0)
P["TP3"] = (77.5, 10.0, 0)
P["TP4"] = (77.5, 13.5, 0)
# microSD on the right edge, card slot facing out
P["J2"] = (W - 8.8, 16.0, 90)
for i, ref in enumerate(["R8", "R9", "R10", "R11", "R12", "R13"]):
    P[ref] = (91.5 + DX, 9.5 + i * 2.2, 0)
P["C7"] = (87.5 + DX, 21.5, 90)
P["C8"] = (91.5 + DX, 23.0, 0)
# RTC + coin cell + BME280 socket
P["BT1"] = (99.0 + DX, 37.0, 0)
P["U11"] = (85.5 + DX, 34.0, 0)
P["C9"] = (82.5 + DX, 34.0, 90)
P["C10"] = (85.5 + DX, 30.8, 0)
P["R14"] = (85.5 + DX, 37.6, 0)
P["R5"] = (82.5 + DX, 29.5, 0)
P["R6"] = (82.5 + DX, 31.3, 0)
P["J5"] = (W - 2.7, 29.5, 0)

# ---- mat harness: vertical JST-XH headers (courtyard = pins +-2.95 along, -2.85/+3.9 across)
XH_GAP = 0.2


def xh_len(n):
    return (n - 1) * 2.5 + 5.9


# rows: one column on the left edge, rot 90 (pin 1 at the bottom, pins run up, latch wall to the
# edge). Header pin 1 = highest row of the plug, so row numbers increase downwards.
ROW_X, ROW_Y0 = 3.3, 21.5
ROW_PIN_Y = {}                                  # row number -> pin y (silk labels)
y = ROW_Y0
for i, n in enumerate(ROW_PLUGS):
    yp1 = y + (n - 1) * 2.5 + 2.95
    P[f"J{11 + i}"] = (ROW_X, yp1, 90)
    for k in range(1, n + 1):
        ROW_PIN_Y[sum(ROW_PLUGS[:i]) + n + 1 - k] = yp1 - (k - 1) * 2.5
    y += xh_len(n) + XH_GAP
ROW_END = y - XH_GAP

# columns: two rows along the bottom edge, rot 180 (pin 1 at the right end, pins run left, latch
# wall facing the bottom edge). Back row = columns 1-32 (J21-J28), front row = 33-64 (J29-J36),
# each row = two mux groups of 5,3,3,5.
COL_X0, GROUP_GAP = 9.0, 0.6               # x0 leaves room for the row 17/18 labels
COL_ROW_Y = {0: H - 13.3, 1: H - 3.3}          # pin-row y of the back / front row
COL_PIN = {}                                    # column number -> (x, y) of its pin
for row in (0, 1):
    x = COL_X0
    for g in range(2):
        for j, n in enumerate(COL_PLUGS[:4]):
            idx = row * 8 + g * 4 + j               # plug index 0..15
            xp1 = x + (n - 1) * 2.5 + 2.95
            P[f"J{21 + idx}"] = (xp1, COL_ROW_Y[row], 180)
            base = sum(COL_PLUGS[:idx])
            for k in range(1, n + 1):
                COL_PIN[base + n + 1 - k] = (xp1 - (k - 1) * 2.5, COL_ROW_Y[row])
            x += xh_len(n) + XH_GAP
        x += GROUP_GAP - XH_GAP
COL_END = x - GROUP_GAP

# row drive: 220R arrays next to the headers, 595s beside them
for k, yc in enumerate((28.2, 40.3, 55.4, 65.8, 70.4)):
    P[f"RN{k + 1}"] = (10.8, yc, 180)
for i, (ref, yc) in enumerate((("U4", 33.0), ("U5", 56.0), ("U6", 67.5))):
    P[ref] = (19.0, yc, 0)
P["C11"] = (24.1, 27.5, 90)
P["C12"] = (24.1, 50.5, 90)
P["C13"] = (24.1, 64.5, 90)
P["R7"] = (26.0, 36.0, 90)
P["C18"] = (26.8, 27.5, 90)
P["C20"] = (27.5, 45.0, 0)                     # user's 47 uF, row-driver end
# columns: muxes, then one line of pulldown arrays above the back header row
MUX_X = {"U7": 29.0, "U9": 50.0, "U8": 80.0, "U10": 101.0}   # A/C feed the left half, B/D the right
for m, ref in enumerate(["U7", "U8", "U9", "U10"]):
    cx = MUX_X[ref]
    P[ref] = (cx, 58.0, 0)
    P[f"C{14 + m}"] = (cx + 6.4, 53.2, 0)
ARR_ORDER = [6, 14, 7, 15, 8, 16, 9, 17, 10, 18, 11, 19, 12, 20, 13, 21]   # interleave back/front
for k, rn in enumerate(ARR_ORDER):
    P[f"RN{rn}"] = (25.0 + 6.0 * k, 71.0, 90)
P["C19"] = (110.5, 58.0, 90)
P["C21"] = (W - 10.0, 58.0, 0)                 # user's 47 uF, mux end
for k, (x, y) in enumerate([(4, 4), (W - 4, 4), (3.8, H - 3.8), (W - 3.8, H - 3.8)]):
    P[f"H{k + 1}"] = (x, y, 0)

missing = set(parts) - set(P)
assert not missing, missing

# ------------------------------------------------------------------ board
def mm(x, y):
    return pcbnew.VECTOR2I_MM(OX + x, OY + y)


pcb_path = HERE / f"{NAME}.kicad_pcb"
board = pcbnew.NewBoard(str(pcb_path))
board.SetCopperLayerCount(2)

GLOBAL = {"+3V3", "+3.3VA", "+5V", "VBUS", "GND"}   # power-symbol nets; label nets get the sheet prefix "/"


def net_name(n):
    return n if n in GLOBAL else "/" + n


nets = {}
for p in parts.values():
    for info in p["pins"].values():
        n = info["net"]
        if n and n not in nets:
            ni = pcbnew.NETINFO_ITEM(board, net_name(n))
            board.Add(ni)
            nets[n] = ni

for ref, p in parts.items():
    lib, name = p["footprint"].split(":")
    fp = pcbnew.FootprintLoad(FPDIR + lib + ".pretty", name)
    assert fp, p["footprint"]
    fp.SetFPID(pcbnew.LIB_ID(lib, name))
    fp.SetReference(ref)
    fp.SetValue(p["value"])
    d = fp.GetField(pcbnew.FIELD_T_DESCRIPTION) if hasattr(pcbnew, "FIELD_T_DESCRIPTION") else None
    if d is not None:
        d.SetText(p["description"])
    # dense parts: reference on the fab layer only
    if ref.startswith(("RN", "H")) or (ref.startswith("J") and int(ref[1:]) > 10) or ref in {"R1", "R2", "R5", "R6", "R8", "R9", "R10", "R11", "R12",
                                               "R13", "R14", "C10", "C11", "C12", "C13", "C4", "C8", "U11", "J5"}:
        fp.Reference().SetLayer(pcbnew.F_Fab)
    x, y, rot = P[ref]
    board.Add(fp)
    fp.SetPosition(mm(x, y))
    fp.SetOrientationDegrees(rot)
    if ref in ("U4", "U5", "U6"):
        fp.Reference().SetPosition(mm(x, y))
        fp.Reference().SetTextAngleDegrees(90)
    if ref in P_REF:
        fp.Reference().SetPosition(mm(*P_REF[ref]))
        fp.Reference().SetTextAngleDegrees(0)
    fp.SetPath(pcbnew.KIID_PATH(f"/{uuids[ref]}"))
    fp.SetSheetname("/")
    fp.SetSheetfile(f"{NAME}.kicad_sch")
    if not p["in_bom"]:
        fp.SetExcludedFromBOM(True)
    if p["mpn"]:
        for k, v in (("MPN", p["mpn"]), ("DigiKey", p["dk"])):
            fld = pcbnew.PCB_FIELD(fp, fp.GetNextFieldOrdinal(), k)
            fld.SetText(v)
            fld.SetVisible(False)
            fld.SetLayer(pcbnew.F_Fab)
            fp.Add(fld)
    pins = p["pins"]
    for pad in fp.Pads():
        num = pad.GetNumber()
        if num in pins and pins[num]["net"]:
            pad.SetNet(nets[pins[num]["net"]])
        elif num in pins:
            # no-connect pin: KiCad's own name for it, so schematic parity is clean
            nc = f"unconnected-({ref}-{pins[num]['name']}-Pad{num})"
            if nc not in nets:
                nets[nc] = pcbnew.NETINFO_ITEM(board, nc)
                board.Add(nets[nc])
            pad.SetNet(nets[nc])
        elif num == "":
            pass  # mechanical / paste-only pad
        else:
            raise SystemExit(f"{ref} pad {num} has no symbol pin")
    if ref == "J1":   # USB-C GND/shield tabs: solid to the pour
        for pad in fp.Pads():
            if pad.GetNet() and pad.GetNetname() == "GND":
                pad.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
    # ESP32 EPAD thermal vias: 0.2 mm drill in the library; make them 0.3 mm (fab minimum)
    if ref == "U1":
        for pad in fp.Pads():
            if pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH and pad.GetDrillSize().x < pcbnew.FromMM(0.3):
                pad.SetDrillSize(pcbnew.VECTOR2I_MM(0.3, 0.3))
                pad.SetSize(pcbnew.F_Cu, pcbnew.VECTOR2I_MM(0.6, 0.6)) if hasattr(pad, "SetSize") else None

# Pre-route (locked): the bridge between the two USB-C VBUS pads (A4/B9 at x=18.4, A9/B4 at
# x=13.6). In the first full autoroute these pads were boxed in by D+/D-/CC and the link failed.
def track(x1, y1, x2, y2, w, layer, net):
    t = pcbnew.PCB_TRACK(board)
    t.SetStart(mm(x1, y1))
    t.SetEnd(mm(x2, y2))
    t.SetWidth(pcbnew.FromMM(w))
    t.SetLayer(layer)
    t.SetNet(nets[net])
    t.SetLocked(True)
    board.Add(t)


def via(x, y, net, d=0.6, drill=0.3):
    v = pcbnew.PCB_VIA(board)
    v.SetPosition(mm(x, y))
    v.SetWidth(pcbnew.FromMM(d))
    v.SetDrill(pcbnew.FromMM(drill))
    v.SetNet(nets[net])
    v.SetLocked(True)
    board.Add(v)


VB_Y = 9.7
track(13.6, 6.78, 13.6, VB_Y, 0.6, pcbnew.F_Cu, "VBUS")
track(18.4, 6.78, 18.4, VB_Y, 0.6, pcbnew.F_Cu, "VBUS")
via(13.6, VB_Y, "VBUS")
via(18.4, VB_Y, "VBUS")
track(13.6, VB_Y, 18.4, VB_Y, 0.6, pcbnew.B_Cu, "VBUS")

# Pre-route (locked): each ADC bypass cap pad-to-pad to its U1 pin (so the cap really sits at the
# pin whatever the autorouter does with the rest of the net), and its GND pad to its own via.
fps = {fp.GetReference(): fp for fp in board.GetFootprints()}


def pad_xy(ref, num):
    p = fps[ref].FindPadByNumber(num).GetPosition()
    return pcbnew.ToMM(p.x) - OX, pcbnew.ToMM(p.y) - OY


for ref, net, pin in ADC_CAPS:
    ux, uy = pad_xy("U1", str(pin))
    assert abs(uy - ADC_PIN_Y[pin]) < 1e-3 and fps["U1"].FindPadByNumber(str(pin)).GetNetname() == "/" + net
    ax, ay = pad_xy(ref, "1")
    gx, gy = pad_xy(ref, "2")
    assert fps[ref].FindPadByNumber("2").GetNetname() == "GND" and gx < ax < ux
    track(ux, uy, ax, ay, 0.2, pcbnew.F_Cu, net)
    track(gx, gy, ADC_VIA_X, gy, 0.4, pcbnew.F_Cu, "GND")
    via(ADC_VIA_X, gy, "GND")

# outline
rect = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
rect.SetStart(mm(0, 0))
rect.SetEnd(mm(W, H))
rect.SetLayer(pcbnew.Edge_Cuts)
rect.SetWidth(pcbnew.FromMM(0.1))
board.Add(rect)

# GND pours, both layers (finish_pcb.py adds them after routing when built with --no-zones,
# so the autorouter routes GND as a normal net and every GND pad gets a real connection)
for layer in (() if "--no-zones" in sys.argv else (pcbnew.F_Cu, pcbnew.B_Cu)):
    z = pcbnew.ZONE(board)
    z.SetLayer(layer)
    z.SetNet(nets["GND"])
    z.SetZoneName(f"GND_{'F' if layer == pcbnew.F_Cu else 'B'}")
    ol = z.Outline()
    ol.NewOutline()
    for x, y in ((0.3, 0.3), (W - 0.3, 0.3), (W - 0.3, H - 0.3), (0.3, H - 0.3)):
        ol.Append(pcbnew.FromMM(OX + x), pcbnew.FromMM(OY + y))
    z.SetLocalClearance(pcbnew.FromMM(0.3))
    z.SetMinThickness(pcbnew.FromMM(0.25))
    z.SetThermalReliefGap(pcbnew.FromMM(0.3))
    z.SetThermalReliefSpokeWidth(pcbnew.FromMM(0.4))
    z.SetPadConnection(pcbnew.ZONE_CONNECTION_THT_THERMAL)   # SMD pads solid, THT pads thermal
    z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
    z.SetAssignedPriority(0)
    board.Add(z)


def silk(s, x, y, size=1.0, rot=0, layer=pcbnew.F_SilkS, just=None):
    t = pcbnew.PCB_TEXT(board)
    t.SetText(s)
    t.SetPosition(mm(x, y))
    t.SetLayer(layer)
    t.SetTextSize(pcbnew.VECTOR2I_MM(size, size))
    t.SetTextThickness(pcbnew.FromMM(size * 0.15))
    t.SetTextAngleDegrees(rot)
    if just == "left":
        t.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
    board.Add(t)


silk("BED-EXIT MAT 18x64  rev A-JST", 63, 44.0, 1.2)
silk("JST-XH: pin 1 (square pad) = highest number of each plug", 63, 46.2, 0.8)
silk("ROWS", ROW_X, ROW_Y0 - 1.0, 0.8)
for r, yp in ROW_PIN_Y.items():
    silk(str(r), 8.25, yp, 0.8)
for c, (xp, yp) in COL_PIN.items():
    silk(str(c), xp, yp - 5.0 if yp < H - 8 else yp - 5.5, 0.8)
silk("BME280", 108.5 + DX, 27.0, 0.8)
silk("RESET", 36.0, 15.0, 0.8)
silk("BOOT", 76.3, 30.6, 0.8)
for txt, x, y in (("TX", 71.8, 10.0), ("RX", 71.8, 13.5), ("GND", 80.3, 10.0), ("3V3", 80.3, 13.5)):
    silk(txt, x, y, 0.8)

pcbnew.SaveBoard(str(pcb_path), board)
print("saved", pcb_path.name, "footprints", len(parts), "nets", len(nets))
