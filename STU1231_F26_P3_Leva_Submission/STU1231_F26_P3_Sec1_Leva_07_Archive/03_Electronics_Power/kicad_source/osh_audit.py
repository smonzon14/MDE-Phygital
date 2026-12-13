"""Check the board against OSH Park's 2-layer limits (KiCad Python)."""
import sys
import pcbnew
MIL = 0.0254
b = pcbnew.LoadBoard(sys.argv[1])
worst = {}
def note(k, v, what):
    if k not in worst or v < worst[k][0]:
        worst[k] = (v, what)
for t in b.GetTracks():
    if t.GetClass() == "PCB_TRACK":
        note("track width", pcbnew.ToMM(t.GetWidth()), t.GetNetname())
    elif t.GetClass() == "PCB_VIA":
        d, dr = pcbnew.ToMM(t.GetWidth(pcbnew.F_Cu)), pcbnew.ToMM(t.GetDrillValue())
        note("drill", dr, f"via {t.GetNetname()}")
        note("annular ring", (d - dr) / 2, f"via {t.GetNetname()}")
for fp in b.GetFootprints():
    for p in fp.Pads():
        if p.GetAttribute() not in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH):
            continue
        ds = p.GetDrillSize()
        dmin = pcbnew.ToMM(min(ds.x, ds.y))
        what = f"{fp.GetReference()} pad {p.GetNumber() or '(mech)'}"
        if ds.x != ds.y:
            note("slot width", dmin, what)
        else:
            note("drill", dmin, what)
        if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH:
            for layer in (pcbnew.F_Cu, pcbnew.B_Cu):
                sz = p.GetSize(layer)
                ring = min(pcbnew.ToMM(sz.x - ds.x), pcbnew.ToMM(sz.y - ds.y)) / 2
                note("annular ring", ring, what)
limits = {"track width": 6 * MIL, "drill": 10 * MIL, "annular ring": 5 * MIL, "slot width": 20 * MIL}
ok = True
for k, (v, what) in sorted(worst.items()):
    good = v >= limits[k] - 1e-9
    ok &= good
    print(f"{k:13s} min {v:.3f} mm ({v / MIL:.1f} mil) at {what:28s} OSH Park min {limits[k]:.4f} mm  {'OK' if good else 'FAIL'}")
# The DRC only enforces OSH Park's spacing and edge limits if the project's rules say so. KiCad (the GUI or the
# MCP's import_ses) has rewritten .kicad_pro with looser ones, so check the file the DRC actually reads.
import json, os
pro = os.path.splitext(sys.argv[1])[0] + ".kicad_pro"
rules = json.load(open(pro))["board"]["design_settings"]["rules"]
for key, need in (("min_clearance", 0.16), ("min_track_width", 0.16), ("min_copper_edge_clearance", 0.4),
                  ("min_via_annular_width", 0.13)):
    good = rules.get(key, 0) >= need - 1e-9
    ok &= good
    print(f"DRC rule {key:27s} {rules.get(key)} (needs >= {need})  {'OK' if good else 'FAIL: run make_project.py, then DRC again'}")
print("ALL OK" if ok else "FAILURES")
