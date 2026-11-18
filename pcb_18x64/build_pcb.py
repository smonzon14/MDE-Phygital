"""Build bed_exit_18x64_pcb.kicad_pcb (placement, nets, outline, GND pours) from netlist.json.

Run with KiCad's Python (pcbnew):
    /Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3 build_pcb.py

Footprints are linked to the schematic symbols (same UUIDs as gen_schematic.py), so
"Update PCB from Schematic" recognises them. Routing is done afterwards with the
KiCad MCP (export_dsn -> Freerouting -> import_ses); this script never routes.

Board: 114 x 80 mm, 2 layers. Mat connectors on the bottom (columns) and left (rows)
edges; ESP32 antenna on the top edge; USB-C top-left; microSD on the right edge.
"""
import json
import sys
from pathlib import Path

import pcbnew

HERE = Path(__file__).resolve().parent
NAME = "bed_exit_18x64_pcb"
FPDIR = "/Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints/"
OX, OY = 40.0, 40.0          # board origin on the sheet
W, H = 114.0, 80.0

parts = json.loads((HERE / "netlist.json").read_text())
uuids = json.loads((HERE / "symbol_uuids.json").read_text())

# ------------------------------------------------------------------ placement
# ref: (x, y, rotation_deg, side) in board coordinates (mm from the top-left corner)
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
P["C3"] = (45.5, 9.0, 90)                      # 47 uF bulk at the module 3V3 pin
P["C4"] = (48.5, 9.0, 90)
P["C5"] = (48.5, 12.3, 90)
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
    P[ref] = (91.5, 9.5 + i * 2.2, 0)
P["C7"] = (87.5, 21.5, 90)
P["C8"] = (91.5, 23.0, 0)
# RTC + coin cell + BME280 socket
P["BT1"] = (99.0, 37.0, 0)
P["U11"] = (85.5, 34.0, 0)
P["C9"] = (82.5, 34.0, 90)
P["C10"] = (85.5, 30.8, 0)
P["R14"] = (85.5, 37.6, 0)
P["R5"] = (82.5, 29.5, 0)
P["R6"] = (82.5, 31.3, 0)
P["J5"] = (111.3, 29.5, 0)
# row drive: J4 on the left edge, arrays, 595s
P["J4"] = (6.6, 34.0, 0)
for k in range(5):
    P[f"RN{k + 1}"] = (12.6, 35.3 + k * 4.4, 180)
for i, ref in enumerate(["U4", "U5", "U6"]):
    P[ref] = (20.5, 33.5 + i * 11.2, 0)
    P[f"C{11 + i}"] = (25.6, 28.0 + i * 11.2, 90)
P["R7"] = (27.5, 36.0, 90)
P["C18"] = (28.3, 28.0, 90)
P["C20"] = (11.5, 26.5, 0)                     # user's 47 uF, row-driver end
# columns: J3 along the bottom edge, pulldown arrays, muxes
J3X, J3Y = 25.0, 73.4
P["J3"] = (J3X, J3Y, 90)
for k in range(16):
    P[f"RN{6 + k}"] = (J3X + 5.08 * k + 1.27, 66.8, 90)
for m, ref in enumerate(["U7", "U8", "U9", "U10"]):
    cx = J3X + 20.32 * m + 8.89
    P[ref] = (cx, 50.0, 0)
    P[f"C{14 + m}"] = (cx + 6.4, 45.2, 0)
P["C19"] = (101.5, 56.0, 90)
P["C21"] = (105.0, 51.5, 0)                    # user's 47 uF, mux end
for k, (x, y) in enumerate([(4, 4), (W - 4, 4), (4, H - 4), (W - 4, H - 4)]):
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
    if ref.startswith(("RN", "H")) or ref in {"R1", "R2", "R5", "R6", "R8", "R9", "R10", "R11", "R12",
                                               "R13", "R14", "C10", "C11", "C12", "C13", "C4", "C8"}:
        fp.Reference().SetLayer(pcbnew.F_Fab)
    x, y, rot = P[ref]
    board.Add(fp)
    fp.SetPosition(mm(x, y))
    fp.SetOrientationDegrees(rot)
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


silk("BED-EXIT MAT 18x64  rev A", 57, 40.5, 1.2)
silk("MAT COLUMNS: pin n = column n  (odd: top row, even: bottom row)", 64.4, 70.6, 0.8)
for m in range(4):
    silk(str(16 * m + 1), J3X + 20.32 * m, J3Y - 2.2, 0.9)
silk("64", J3X + 78.74, J3Y + 4.6, 0.9)
silk("ROWS", 3.0, 30.8, 0.8)
silk("1", 9.0, 34.0, 0.8)
silk("18", 2.0, 54.3 + 2.4, 0.8)
silk("BME280", 108.5, 27.0, 0.8)
silk("RESET", 36.0, 15.0, 0.8)
silk("BOOT", 76.3, 30.6, 0.8)
for txt, x, y in (("TX", 71.8, 10.0), ("RX", 71.8, 13.5), ("GND", 80.3, 10.0), ("3V3", 80.3, 13.5)):
    silk(txt, x, y, 0.8)

pcbnew.SaveBoard(str(pcb_path), board)
print("saved", pcb_path.name, "footprints", len(parts), "nets", len(nets))
