"""Optional registration of the pressure mat in the AprilTag world frame, for drawing the mat in 3D.

calibration/mat.json (gitignored) says where the mat's four corners are, in metres, in the frame of one
AprilTag (x towards the tag's right edge, y towards its top edge as printed, z out of the printed face):

    {"tag_id": 1, "rows": 18, "cols": 64,
     "corners_m": {"r1c1": [x, y, z], "r1c64": [x, y, z], "r18c64": [x, y, z], "r18c1": [x, y, z]}}

r1c1 is the cell the firmware sends first (row 1, column 1). Measure from the tag's centre with a tape: for a
tag lying flat beside the mat, z is about 0. Any take whose cameras.json knows that tag's pose (`tags_world`)
can then place the mat in its world frame.
"""
import json
from pathlib import Path

CORNER_KEYS = ('r1c1', 'r1c{cols}', 'r{rows}c{cols}', 'r{rows}c1')


def load(calibration_dir):
    """The registration dict, or None (no file). Raises ValueError for a malformed file."""
    path = Path(calibration_dir) / 'mat.json'
    if not path.is_file():
        return None
    d = json.loads(path.read_text(encoding='utf-8'))
    rows, cols = int(d.get('rows', 18)), int(d.get('cols', 64))
    corners = d.get('corners_m') or {}
    keys = [k.format(rows=rows, cols=cols) for k in CORNER_KEYS]
    pts = []
    for k in keys:
        v = corners.get(k)
        if not (isinstance(v, (list, tuple)) and len(v) == 3):
            raise ValueError(f'mat.json: corners_m.{k} must be [x, y, z] in metres')
        pts.append([float(x) for x in v])
    return {'tag_id': int(d['tag_id']), 'rows': rows, 'cols': cols, 'corners_tag_m': pts}


def to_world(reg, cameras_json):
    """The mat's corners in a take's world frame (r1c1, r1cN, rRcN, rRc1), or None if that take doesn't
    know the registration tag."""
    if not reg or not cameras_json:
        return None
    tag = (cameras_json.get('tags_world') or {}).get(str(reg['tag_id']))
    if not tag:
        return None
    R, c = tag['R'], tag['centre_m']
    out = [[sum(R[i][j] * p[j] for j in range(3)) + c[i] for i in range(3)] for p in reg['corners_tag_m']]
    return {'corners': [[round(v, 5) for v in p] for p in out], 'rows': reg['rows'], 'cols': reg['cols'],
            'tag_id': reg['tag_id']}
