import json, sys, collections
d = json.load(open(sys.argv[1]))
c = collections.Counter(v["type"] for v in d["violations"])
print("violations:", dict(c), "unconnected:", len(d.get("unconnected_items", [])), "parity:", len(d.get("schematic_parity", [])))
skip = set(sys.argv[2:])
for v in d["violations"]:
    if v["type"] in skip: continue
    print(" ", v["type"], "|", " / ".join(i["description"][:70] for i in v["items"]))
for v in d.get("schematic_parity", [])[:10]:
    print("  parity", v["description"], [i["description"][:60] for i in v["items"]])
