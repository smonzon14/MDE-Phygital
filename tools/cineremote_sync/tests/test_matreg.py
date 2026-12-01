"""calibration/mat.json: the mat's corners in a tag's frame, placed in a take's world frame."""
import json
import tempfile
import unittest
from pathlib import Path

import matreg

CORNERS = {'r1c1': [0.2, 0.1, 0.0], 'r1c64': [2.1, 0.1, 0.0], 'r18c64': [2.1, 0.7, 0.0], 'r18c1': [0.2, 0.7, 0.0]}


class TestMatRegistration(unittest.TestCase):
    def test_load_and_place_through_a_rotated_tag(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / 'mat.json').write_text(json.dumps({'tag_id': 3, 'rows': 18, 'cols': 64, 'corners_m': CORNERS}))
            reg = matreg.load(td)
            self.assertEqual((reg['tag_id'], reg['rows'], reg['cols']), (3, 18, 64))
            # tag 3 sits at (1, 2, 0) in the world, turned 90 degrees about z: tag x -> world y, tag y -> world -x
            cams = {'tags_world': {'3': {'R': [[0, -1, 0], [1, 0, 0], [0, 0, 1]], 'centre_m': [1.0, 2.0, 0.0]}}}
            w = matreg.to_world(reg, cams)
            self.assertEqual(w['corners'][0], [0.9, 2.2, 0.0])
            self.assertEqual(w['corners'][2], [0.3, 4.1, 0.0])
            self.assertIsNone(matreg.to_world(reg, {'tags_world': {'0': cams['tags_world']['3']}}))   # tag unknown
            self.assertIsNone(w['up'])
            (Path(td) / 'mat.json').write_text(json.dumps({'tag_id': 3, 'corners_m': CORNERS, 'up_m': [1, 0, 0]}))
            self.assertEqual(matreg.to_world(matreg.load(td), cams)['up'], [0.0, 1.0, 0.0])     # turned, not moved

    def test_a_takes_own_mat_json_wins(self):
        with tempfile.TemporaryDirectory() as td:
            calib, take = Path(td) / 'calibration', Path(td) / 'T0001'
            calib.mkdir(); take.mkdir()
            (calib / 'mat.json').write_text(json.dumps({'tag_id': 1, 'corners_m': CORNERS}))
            self.assertEqual(matreg.load(calib, take)['source'], 'measured')          # only the global one
            moved = {k: [v[0] + 0.05, v[1], v[2]] for k, v in CORNERS.items()}
            (take / 'mat.json').write_text(json.dumps({'tag_id': 1, 'corners_m': moved, 'source': 'fit'}))
            reg = matreg.load(calib, take)
            self.assertEqual((reg['source'], Path(reg['path']).parent.name), ('fit', 'T0001'))
            self.assertAlmostEqual(reg['corners_tag_m'][0][0], 0.25)
            (calib / 'mat.json').unlink()
            self.assertEqual(matreg.load(calib, take)['source'], 'fit')
            self.assertIsNone(matreg.load(calib, None))

    def test_missing_and_malformed(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(matreg.load(td))
            bad = dict(CORNERS)
            bad.pop('r18c1')
            (Path(td) / 'mat.json').write_text(json.dumps({'tag_id': 0, 'corners_m': bad}))
            with self.assertRaises(ValueError):
                matreg.load(td)


if __name__ == '__main__':
    unittest.main()
