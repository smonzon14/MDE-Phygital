"""Silkscreen tidy-up after routing (KiCad Python): reference texts that collided."""
import pcbnew

PCB = "bed_exit_18x64_pcb.kicad_pcb"
OX = OY = 40.0
b = pcbnew.LoadBoard(PCB)
for fp in b.GetFootprints():
    ref = fp.GetReference()
    if ref in ("U4", "U5", "U6"):          # inside the SOIC body outline, along its length
        fp.Reference().SetPosition(fp.GetPosition())
        fp.Reference().SetTextAngleDegrees(90)
    if ref in ("J5", "U11"):               # labelled by "BME280" text / too tight next to C10
        fp.Reference().SetLayer(pcbnew.F_Fab)
for d in b.GetDrawings():
    if isinstance(d, pcbnew.PCB_TEXT) and d.GetText().startswith("MAT COLUMNS"):
        d.SetPosition(pcbnew.VECTOR2I_MM(OX + 60.0, OY + 78.9))
# test-pad labels: one per pad (TP1 TX, TP2 RX, TP3 GND, TP4 3V3)
texts = [d for d in b.GetDrawings() if isinstance(d, pcbnew.PCB_TEXT)]
have = {d.GetText() for d in texts}
for d in texts:
    if d.GetText() in ("TX   RX", "TX GND"):
        b.Remove(d)
for txt, x, y in (("TX", 71.8, 10.0), ("RX", 71.8, 13.5), ("GND", 80.3, 10.0), ("3V3", 80.3, 13.5)):
    if txt in have:
        continue
    t = pcbnew.PCB_TEXT(b)
    t.SetText(txt)
    t.SetPosition(pcbnew.VECTOR2I_MM(OX + x, OY + y))
    t.SetLayer(pcbnew.F_SilkS)
    t.SetTextSize(pcbnew.VECTOR2I_MM(0.8, 0.8))
    t.SetTextThickness(pcbnew.FromMM(0.12))
    b.Add(t)
pcbnew.SaveBoard(PCB, b)
print("silkscreen tidied")
