"""After routing: add the GND pours on both layers (KiCad Python).

    build_pcb.py --no-zones  ->  MCP export_dsn -> Freerouting -> MCP import_ses
    finish_pcb.py            ->  kicad-cli pcb drc --refill-zones --save-board
    stitch.py                ->  kicad-cli pcb drc --refill-zones --save-board
"""
import pcbnew

PCB = "bed_exit_18x64_pcb.kicad_pcb"
OX, OY, W, H = 40.0, 40.0, 114.0, 80.0

b = pcbnew.LoadBoard(PCB)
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
    for x, y in ((0.3, 0.3), (W - 0.3, 0.3), (W - 0.3, H - 0.3), (0.3, H - 0.3)):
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
