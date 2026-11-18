"""Bundle the 3D viewer into one self-contained page.

    python3 design.py && python3 gen_schematic.py && python3 build_viewer.py

Reads viewer/template.html, layout.json and schematic.svg; writes viewer/index.html
(three.js still loads from the jsDelivr CDN, so the page needs internet).
"""
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent


def minify_svg(svg: str) -> str:
    svg = svg[svg.index("<svg"):]                          # drop XML prolog + DOCTYPE
    svg = re.sub(r"(\d+\.\d{2})\d+", r"\1", svg)            # 0.01 mm is plenty on an A2 sheet
    svg = re.sub(r"\.00(?=[\s\"L M])", "", svg)
    svg = re.sub(r"\s*\n\s*", " ", svg)
    svg = re.sub(r">\s+<", "><", svg)
    svg = re.sub(r'\s+(?=")', "", svg)
    return svg


def main():
    tpl = (HERE / "viewer" / "template.html").read_text()
    layout = json.loads((HERE / "layout.json").read_text())
    data = json.dumps(layout, separators=(",", ":")).replace("</", "<\\/")
    svg_path = HERE / "schematic.svg"
    svg = minify_svg(svg_path.read_text()) if svg_path.exists() else ""
    out = tpl.replace("__LAYOUT__", data).replace("__SCHEMATIC__", svg)
    (HERE / "viewer" / "index.html").write_text(out)
    print(f"viewer/index.html: {len(out) / 1e6:.2f} MB (layout {len(data) / 1e3:.0f} kB, schematic {len(svg) / 1e6:.2f} MB)")


if __name__ == "__main__":
    main()
