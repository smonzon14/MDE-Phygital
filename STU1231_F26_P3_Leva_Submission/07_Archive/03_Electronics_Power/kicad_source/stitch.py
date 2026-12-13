"""Add GND stitching vias to the routed board (KiCad Python).

After the pours are filled some F.Cu GND
islands and pads only reach the rest of GND through vias. This places 0.6/0.3 mm
vias on a grid plus a ring search around every GND SMD pad, accepting a spot only if:
  - it is inside the board (1 mm margin) and outside every rule area (antenna and
    microSD keepouts included; the MCP stitching tool ignores those),
  - it is outside every courtyard (under the module body is allowed, not the antenna),
  - it is not on silkscreen text,
  - it clears all non-GND copper on both layers by >= 0.25 mm,
  - its copper stays >= 0.2 mm from every pad's solder-mask opening, GND pads
    included, so the mask fully tents it and solder can't run from a pad into the
    hole (the board is ordered with plain tented vias),
  - both layers have filled GND copper at that spot.
--replace first removes the existing stitching vias (unlocked GND vias with no
track attached), so the script can be re-run on a stitched board.
Run kicad-cli DRC with --refill-zones afterwards.
"""
import math
import sys

import pcbnew

PCB = "bed_exit_18x64_jst.kicad_pcb"
VIA_D, VIA_DRILL, CLR = 0.6, 0.3, 0.25
MASK_GAP = 0.2   # via copper to any pad's solder-mask opening
GRID = 4.0

b = pcbnew.LoadBoard(PCB)
gnd = b.FindNet("GND")
gnd_code = gnd.GetNetCode()

if "--replace" in sys.argv:
    ends = set()
    for t in b.GetTracks():
        if t.GetClass() == "PCB_TRACK":
            ends.add((t.GetStart().x, t.GetStart().y))
            ends.add((t.GetEnd().x, t.GetEnd().y))
    stale = [v for v in b.GetTracks() if v.GetClass() == "PCB_VIA" and v.GetNetCode() == gnd_code
             and not v.IsLocked() and (v.GetPosition().x, v.GetPosition().y) not in ends]
    for v in stale:
        b.Remove(v)
    print(f"removed {len(stale)} stitching vias")
ec = b.GetBoardEdgesBoundingBox()
X0, Y0 = pcbnew.ToMM(ec.GetLeft()), pcbnew.ToMM(ec.GetTop())
X1, Y1 = pcbnew.ToMM(ec.GetRight()), pcbnew.ToMM(ec.GetBottom())

rule_areas = [z for z in b.Zones() if z.GetIsRuleArea()]
for fp in b.GetFootprints():
    rule_areas += [z for z in fp.Zones() if z.GetIsRuleArea()]
gnd_zones = {z.GetLayer(): z for z in b.Zones() if not z.GetIsRuleArea() and z.GetNetCode() == gnd_code}

courtyards = []
u1_body = None
for fp in b.GetFootprints():
    if fp.GetReference() == "U1":
        # module body only (y -6.75..12.75 in footprint coordinates = below the antenna)
        p = fp.GetPosition()
        u1_body = (pcbnew.ToMM(p.x) - 9.0, pcbnew.ToMM(p.y) - 6.75, pcbnew.ToMM(p.x) + 9.0, pcbnew.ToMM(p.y) + 12.75)
        continue
    for layer in (pcbnew.F_CrtYd, pcbnew.B_CrtYd):
        cy = fp.GetCourtyard(layer)
        if cy.OutlineCount():
            courtyards.append(cy)

others = [t for t in b.GetTracks() if t.GetNetCode() != gnd_code]
# keep vias out of silkscreen text (pin numbers, labels, references)
silk_boxes = []
texts = [d for d in b.GetDrawings() if isinstance(d, pcbnew.PCB_TEXT)]
for fp in b.GetFootprints():
    texts += [f for f in fp.GetFields() if f.IsVisible()]
for d in texts:
    if d.GetLayer() == pcbnew.F_SilkS:
        bb = d.GetBoundingBox()
        silk_boxes.append((pcbnew.ToMM(bb.GetLeft()) - 0.4, pcbnew.ToMM(bb.GetTop()) - 0.4,
                           pcbnew.ToMM(bb.GetRight()) + 0.4, pcbnew.ToMM(bb.GetBottom()) + 0.4))
pads = [p for fp in b.GetFootprints() for p in fp.Pads() if p.GetNetCode() != gnd_code]
# solder-mask openings of every pad (any net), with bounding boxes for a quick reject
mask_openings = []
for fp in b.GetFootprints():
    for p in fp.Pads():
        for layer in (pcbnew.F_Mask, pcbnew.B_Mask):
            if p.IsOnLayer(layer):
                poly = pcbnew.SHAPE_POLY_SET()
                p.TransformShapeToPolygon(poly, layer, p.GetSolderMaskExpansion(layer), pcbnew.FromMM(0.005),
                                          pcbnew.ERROR_INSIDE)
                bb = poly.BBox()
                mask_openings.append((poly, pcbnew.ToMM(bb.GetLeft()), pcbnew.ToMM(bb.GetTop()),
                                      pcbnew.ToMM(bb.GetRight()), pcbnew.ToMM(bb.GetBottom())))
new_vias = []
old_vias = [(pcbnew.ToMM(v.GetPosition().x), pcbnew.ToMM(v.GetPosition().y))
            for v in b.GetTracks() if v.GetClass() == "PCB_VIA"]   # routed vias of every net, GND too


def ok(x, y):
    if not (X0 + 1.0 <= x <= X1 - 1.0 and Y0 + 1.0 <= y <= Y1 - 1.0):
        return False
    pt = pcbnew.VECTOR2I_MM(x, y)
    for z in rule_areas:   # the whole via, not just its centre, must be outside
        if z.Outline().Contains(pt) or z.Outline().SquaredDistance(pt) ** 0.5 < pcbnew.FromMM(VIA_D / 2 + 0.05):
            return False
    for cy in courtyards:
        if cy.Contains(pt):
            return False
    if u1_body and u1_body[0] <= x <= u1_body[2] and u1_body[1] - 0.5 <= y <= u1_body[1]:
        return False  # band between antenna and body
    if any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in silk_boxes):
        return False
    acc = pcbnew.FromMM(VIA_D / 2 + CLR)
    for t in others:
        if t.HitTest(pt, acc):
            return False
    for p in pads:
        if p.HitTest(pt, acc):
            return False
    reach = VIA_D / 2 + MASK_GAP
    for poly, x0, y0, x1, y1 in mask_openings:
        if x0 - reach <= x <= x1 + reach and y0 - reach <= y <= y1 + reach:
            if poly.Contains(pt) or poly.SquaredDistance(pt) ** 0.5 < pcbnew.FromMM(reach):
                return False
    for v in new_vias:
        if math.hypot(v[0] - x, v[1] - y) < 1.5:
            return False
    for v in old_vias:
        if math.hypot(v[0] - x, v[1] - y) < 1.2:
            return False
    for layer in (pcbnew.F_Cu, pcbnew.B_Cu):
        z = gnd_zones.get(layer)
        if not z or not z.HitTestFilledArea(layer, pt, -pcbnew.FromMM(VIA_D / 2)):
            return False
    return True


def add(x, y):
    v = pcbnew.PCB_VIA(b)
    v.SetPosition(pcbnew.VECTOR2I_MM(x, y))
    v.SetWidth(pcbnew.FromMM(VIA_D))
    v.SetDrill(pcbnew.FromMM(VIA_DRILL))
    v.SetNet(gnd)
    b.Add(v)
    new_vias.append((x, y))


# 1) next to every GND SMD pad (shortest path for its return current / island)
near = 0
for fp in b.GetFootprints():
    for p in fp.Pads():
        if p.GetNetCode() != gnd_code or p.GetAttribute() != pcbnew.PAD_ATTRIB_SMD:
            continue
        if fp.GetReference() == "U1" and p.GetNumber() == "41":
            continue  # EPAD has its own via array
        c = p.GetPosition()
        cx, cy = pcbnew.ToMM(c.x), pcbnew.ToMM(c.y)
        if any(math.hypot(v[0] - cx, v[1] - cy) < 2.0 for v in new_vias):
            continue
        done = False
        for r in (0.9, 1.2, 1.5, 1.9, 2.4):
            for k in range(16):
                a = 2 * math.pi * k / 16
                x, y = round(cx + r * math.cos(a), 3), round(cy + r * math.sin(a), 3)
                if ok(x, y):
                    add(x, y)
                    near += 1
                    done = True
                    break
            if done:
                break

# 2) grid
grid = 0
y = Y0 + 2.0
while y < Y1 - 1.0:
    x = X0 + 2.0
    while x < X1 - 1.0:
        if ok(x, y):
            add(x, y)
            grid += 1
        x += GRID
    y += GRID

pcbnew.SaveBoard(PCB, b)
print(f"stitching vias: {near} next to GND pads, {grid} on the {GRID} mm grid")
