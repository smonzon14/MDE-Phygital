"""After routing: add the GND pours on both layers (KiCad Python).

    build_pcb.py --no-zones  ->  MCP export_dsn -> Freerouting -> MCP import_ses
    finish_pcb.py            ->  kicad-cli pcb drc --refill-zones --save-board
    stitch.py                ->  kicad-cli pcb drc --refill-zones --save-board
"""
import pcbnew

PCB = "bed_exit_18x64_jst.kicad_pcb"
OX, OY, W, H = 40.0, 40.0, 126.0, 92.0

b = pcbnew.LoadBoard(PCB)
# Freerouting necks tracks down to the board minimum next to fine-pitch pads; OSH Park needs
# 6 mil (0.1524 mm), so anything narrower becomes 0.16 mm.
narrow = [tr for tr in b.GetTracks() if tr.GetClass() == "PCB_TRACK" and tr.GetWidth() < pcbnew.FromMM(0.16)]
for tr in narrow:
    tr.SetWidth(pcbnew.FromMM(0.16))
# A necked-down track running between the two pad columns of a resistor array sits exactly 0.2 mm
# off one column (with a 0.2 mm track of the other side's net beside it); at 0.16 mm it would be
# 0.003 mm short of the 0.2 mm class clearance. Shift it 0.025 mm towards the gap centre (0.22 mm to
# both neighbours), moving the joints it shares with its neighbours along with it.
for fp in b.GetFootprints():
    if not fp.GetReference().startswith("RN"):
        continue
    c = fp.GetPosition()
    bb = fp.GetBoundingBox(False)
    for tr in narrow:
        s, e = tr.GetStart(), tr.GetEnd()
        if s.x != e.x or abs(s.x - c.x) > pcbnew.FromMM(0.5) or s.x == c.x:
            continue
        if not (bb.GetTop() <= min(s.y, e.y) <= bb.GetBottom() or bb.GetTop() <= max(s.y, e.y) <= bb.GetBottom()):
            continue
        old_x = s.x
        new_x = old_x - pcbnew.FromMM(0.025) * (1 if old_x > c.x else -1)
        for other in b.GetTracks():
            if other.GetClass() != "PCB_TRACK" or other.GetNetCode() != tr.GetNetCode():
                continue
            for get, put in ((other.GetStart, other.SetStart), (other.GetEnd, other.SetEnd)):
                q = get()
                if q.x == old_x and q.y in (s.y, e.y):
                    put(pcbnew.VECTOR2I(new_x, q.y))
        print("shifted", tr.GetNetname(), "0.025 mm between the pad columns of", fp.GetReference())
# Freerouting sometimes drops a 0.6/0.4 mm via where a 0.8/0.4 one does not fit (0.1 mm ring):
# make those 0.6/0.3 (0.15 mm ring, fab-safe; such spots only carry small currents).
for v in b.GetTracks():
    if v.GetClass() == "PCB_VIA":
        ring = (v.GetWidth(pcbnew.F_Cu) - v.GetDrillValue()) / 2
        if ring < pcbnew.FromMM(0.15):
            v.SetDrill(v.GetWidth(pcbnew.F_Cu) - pcbnew.FromMM(0.3))
            print("via ring fixed:", v.GetNetname(), pcbnew.ToMM(v.GetPosition().x) - OX, pcbnew.ToMM(v.GetPosition().y) - OY)
gnd = b.FindNet("GND")
for z in list(b.Zones()):
    if not z.GetIsRuleArea() and z.GetNetCode() == gnd.GetNetCode():
        b.Remove(z)
for layer, name in ((pcbnew.F_Cu, "GND_F"), (pcbnew.B_Cu, "GND_B")):
    z = pcbnew.ZONE(b)
    z.SetLayer(layer)
    z.SetNet(gnd)
    z.SetZoneName(name)
    ol = z.Outline()
    ol.NewOutline()
    for x, y in ((0.4, 0.4), (W - 0.4, 0.4), (W - 0.4, H - 0.4), (0.4, H - 0.4)):   # OSH Park: copper >= 15 mil from the edge
        ol.Append(pcbnew.FromMM(OX + x), pcbnew.FromMM(OY + y))
    z.SetLocalClearance(pcbnew.FromMM(0.3))
    z.SetMinThickness(pcbnew.FromMM(0.25))
    z.SetThermalReliefGap(pcbnew.FromMM(0.3))
    z.SetThermalReliefSpokeWidth(pcbnew.FromMM(0.4))
    z.SetPadConnection(pcbnew.ZONE_CONNECTION_THT_THERMAL)   # SMD pads solid, THT pads thermal
    z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
    z.SetAssignedPriority(0)
    b.Add(z)
pcbnew.SaveBoard(PCB, b)
print("GND pours added on F.Cu and B.Cu")
