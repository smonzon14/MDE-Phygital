"""Optional registration of the pressure mat in the AprilTag world frame, for drawing the mat in 3D.

calibration/mat.json (gitignored) says where the mat's four corners are, in metres, in the frame of one
AprilTag (x towards the tag's right edge, y towards its top edge as printed, z out of the printed face):

    {"tag_id": 1, "rows": 18, "cols": 64,
     "corners_m": {"r1c1": [x, y, z], "r1c64": [x, y, z], "r18c64": [x, y, z], "r18c1": [x, y, z]},
     "up_m": [x, y, z]}

up_m (optional) is the direction of "up" in the tag's frame (the bed's normal, pointing away from the floor); the
3D views use it to stand the scene upright.

r1c1 is the cell the firmware sends first (row 1, column 1). Measure from the tag's centre with a tape: for a
tag lying flat beside the mat, z is about 0. Any take whose cameras.json knows that tag's pose (`tags_world`)
can then place the mat in its world frame.

A take can carry its own mat.json (same format, in the take's folder), which wins over calibration/mat.json: the
mat shifts a cell or two between sessions. `"source": "fit"` marks one estimated from the take's pressure and
camera skeleton (ml: python -m mat2pose.matfit, about +-3 cm); anything else counts as measured.
"""
import json
from pathlib import Path

CORNER_KEYS = ('r1c1', 'r1c{cols}', 'r{rows}c{cols}', 'r{rows}c1')


def path_for(calibration_dir, take_folder=None):
    """The mat.json that applies: the take's own, else calibration/mat.json; None if neither exists."""
    for folder in (take_folder, calibration_dir):
        if folder is not None and (Path(folder) / 'mat.json').is_file():
            return Path(folder) / 'mat.json'
    return None


def load(calibration_dir, take_folder=None):
    """The registration dict (the take's own mat.json first, see path_for), or None (no file). Raises
    ValueError for a malformed file."""
    path = path_for(calibration_dir, take_folder)
    if path is None:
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
    up = d.get('up_m')
    if up is not None and not (isinstance(up, (list, tuple)) and len(up) == 3 and any(float(v) for v in up)):
        raise ValueError('mat.json: up_m must be [x, y, z], not all 0')
    return {'tag_id': int(d['tag_id']), 'rows': rows, 'cols': cols, 'corners_tag_m': pts,
            'up_tag': [float(v) for v in up] if up is not None else None,
            'source': str(d.get('source') or 'measured'), 'path': str(path)}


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
    up = reg.get('up_tag')
    if up is not None:
        up = [round(sum(R[i][j] * up[j] for j in range(3)), 5) for i in range(3)]    # a direction: no centre
    return {'corners': [[round(v, 5) for v in p] for p in out], 'rows': reg['rows'], 'cols': reg['cols'],
            'tag_id': reg['tag_id'], 'source': reg.get('source', 'measured'), 'up': up}
