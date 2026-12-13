"""JLCPCB assembly files: jlcpcb/bom_jlcpcb.csv and jlcpcb/cpl_jlcpcb.csv (KiCad Python).

Parts come from netlist.json (in_bom parts) and are mapped from their DigiKey part number to the
LCSC part JLCPCB assembles with. Matched 2026-11-19 against JLCPCB's parts search; see README
("Assembly at JLCPCB") for stock, Basic/Extended and the substitutions.

Placement (CPL): footprint positions from the board in the same coordinates as the Gerbers
(absolute origin, Y up), mm, top side. Parts whose KiCad anchor is not the body centre (U1, J1)
are placed at the centre of their F.Fab body outline, which is what JLCPCB centres parts on.
Rotations are KiCad's, uncorrected: check every polarised part in JLCPCB's placement preview.

    $KP jlcpcb.py
"""
import csv
import json
from collections import defaultdict
from pathlib import Path

import pcbnew

HERE = Path(__file__).parent
PCB = HERE / "bed_exit_18x64_jst.kicad_pcb"
OUT = HERE / "jlcpcb"

# DigiKey part number (as in bom_digikey.csv / netlist.json) -> (LCSC part, part JLCPCB places)
LCSC = {
    "5407-ESP32-S3-WROOM-1-N16R2CT-ND": ("C2913205", "ESP32-S3-WROOM-1-N16R2"),
    "2073-USB4105-GF-ACT-ND": ("C3020560", "USB4105-GF-A"),
    "497-11882-1-ND": ("C7519", "USBLC6-2SC6"),             # non-automotive twin of USBLC6-2SC6Y
    "893-1133-1-ND": ("C86534", "XC6220B331MR-G"),
    "MF-NSMF050-2CT-ND": ("C75464", "MF-NSMF050-2"),
    "160-1446-1-ND": ("C2286", "KT-0603R red LED"),         # Basic part; the green LTST-C191KGKT isn't stocked as Basic
    "296-14857-1-ND": ("C10092", "SN74HC595DR"),
    "296-9226-1-ND": ("C98457", "CD74HC4067SM96"),
    "CAT16-4701F4LFCT-ND": ("C700514", "YC164-FR-074K7L 4.7k x4 1%"),
    "YC164J-220CT-ND": ("C29719", "4D03WGJ0221T5E 220R x4 5%"),
    "P10.0KHCT-ND": ("C25804", "10k 1% 0603"),
    "P5.10KHCT-ND": ("C23186", "5.1k 1% 0603"),
    "P1.00KHCT-ND": ("C21190", "1k 1% 0603"),
    "P4.70KHCT-ND": ("C23162", "4.7k 1% 0603"),
    "399-C0603C104K5RACTUCT-ND": ("C14663", "100nF 50V X7R 0603"),
    "399-C0603C101J5GACTUCT-ND": ("C14858", "100pF 50V C0G 0603"),
    "311-3502-1-ND": ("C15850", "10uF 25V X5R 0805"),
    "445-5146-1-ND": ("C15849", "1uF 50V X5R 0603"),
    "490-3907-1-ND": ("C96123", "47uF 10V X5R 1206"),
    "HR1964CT-ND": ("C114218", "DM3AT-SF-PEJM5"),
    "2195-RV-3032-C7-32.768KHZ-2.5PPM-TA-QCCT-ND": ("C5366550", "RV-3032-C7 (-TA-QA reel)"),
    "36-3000-ND": ("C238097", "Keystone 3000"),
}
# Not assembled by JLCPCB (soldered by hand): through-hole socket, and the buttons (TL3342F160QG out
# of stock at JLCPCB; the only stocked TL3342 has a 13-piece minimum with 7 in stock).
DNP = {"S7037-ND": "J5 1x4 socket (through-hole)", "EG2531CT-ND": "SW1, SW2 TL3342F160QG"}
CENTRE_ON_BODY = {"U1", "J1"}


def natural(ref):
    head = ref.rstrip("0123456789")
    return head, int(ref[len(head):] or 0)


def main():
    parts = json.loads((HERE / "netlist.json").read_text())
    b = pcbnew.LoadBoard(str(PCB))
    OUT.mkdir(exist_ok=True)

    groups = defaultdict(list)
    skipped = []
    for ref, p in parts.items():
        if not p.get("in_bom"):
            continue
        dk = p.get("dk")
        if dk in DNP:
            skipped.append(ref)
            continue
        if dk not in LCSC:
            raise SystemExit(f"{ref}: no LCSC part for {dk}")
        groups[dk].append(ref)

    placed = set()
    with open(OUT / "bom_jlcpcb.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Comment", "Designator", "Footprint", "LCSC Part #"])
        for dk, refs in sorted(groups.items(), key=lambda kv: natural(sorted(kv[1], key=natural)[0])):
            refs.sort(key=natural)
            placed.update(refs)
            fpname = parts[refs[0]]["footprint"].split(":")[-1]
            w.writerow([LCSC[dk][1], ",".join(refs), fpname, LCSC[dk][0]])

    rows = []
    for fp in b.GetFootprints():
        ref = fp.GetReference()
        if ref not in placed:
            continue
        pos = fp.GetPosition()
        if ref in CENTRE_ON_BODY:
            fab = [g for g in fp.GraphicalItems() if g.GetLayer() == pcbnew.F_Fab and g.GetClass() == "PCB_SHAPE"]
            bb = fab[0].GetBoundingBox()
            for g in fab[1:]:
                bb.Merge(g.GetBoundingBox())
            pos = bb.GetCenter()
        x, y = pcbnew.ToMM(pos.x), -pcbnew.ToMM(pos.y)   # Gerber frame: Y up
        layer = "Top" if fp.GetLayer() == pcbnew.F_Cu else "Bottom"
        rows.append([ref, f"{x:.4f}", f"{y:.4f}", layer, f"{fp.GetOrientationDegrees() % 360:.1f}"])
    rows.sort(key=lambda r: natural(r[0]))
    with open(OUT / "cpl_jlcpcb.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
        w.writerows(rows)

    missing = placed - {r[0] for r in rows}
    assert not missing, f"in BOM but not on the board: {missing}"
    print(f"BOM: {len(groups)} lines, {len(placed)} parts; CPL: {len(rows)} placements; "
          f"not assembled: {', '.join(sorted(skipped, key=natural))}")


main()
