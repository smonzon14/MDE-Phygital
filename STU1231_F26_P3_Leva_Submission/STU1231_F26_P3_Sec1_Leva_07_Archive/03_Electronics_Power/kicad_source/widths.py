"""Report track widths against each net's class width (KiCad Python)."""
import collections, json, sys
import pcbnew
b = pcbnew.LoadBoard(sys.argv[1])
cls = {"VBUS": 0.6, "+5V": 0.6, "+3V3": 0.4, "+3.3VA": 0.4, "GND": 0.4, "/USB_DP": 0.25, "/USB_DN": 0.25}
narrow = collections.defaultdict(float)
used = collections.defaultdict(collections.Counter)
vias = collections.Counter()
for t in b.GetTracks():
    n = t.GetNetname()
    want = cls.get(n, 0.2)
    if t.GetClass() == "PCB_VIA":
        vias[(n in cls and n not in ("/USB_DP", "/USB_DN"), round(pcbnew.ToMM(t.GetWidth(pcbnew.F_Cu)), 2), round(pcbnew.ToMM(t.GetDrillValue()), 2))] += 1
        continue
    w = round(pcbnew.ToMM(t.GetWidth()), 3)
    L = pcbnew.ToMM(t.GetLength())
    used[want][w] += round(L, 1)
    if w < want - 1e-6:
        narrow[(n, w)] += L
print("width use by class (mm of track per width):")
for want, c in sorted(used.items()):
    print(f"  class {want}: " + ", ".join(f"{w} mm x {round(L)} mm" for w, L in sorted(c.items())))
print("narrower than class:")
for (n, w), L in sorted(narrow.items(), key=lambda x: -x[1]):
    print(f"  {n}: {w} mm for {L:.2f} mm")
print("vias (power?, dia, drill):", dict(vias))
