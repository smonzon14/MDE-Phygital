import ast
import unittest
from patch_cineremote_onebutton import patched, BEFORE

FAKE = '''import logging\nclass QWidget: pass\nclass TopBar(QWidget): pass\nclass MainWindow:\n    def record_all(self,start):\n        cams=[]\n        source="Record all"\n''' + BEFORE

class TestPatch(unittest.TestCase):
    def test_injects_hook_and_backs_off_duplicate(self):
        value = patched(FAKE)
        ast.parse(value)
        self.assertIn('_pressure_onebutton("start")', value)
        self.assertIn('_pressure_onebutton("stop")', value)
        self.assertLess(value.index('if start and cams:'), value.index('for k, h in cams:'))
        with self.assertRaises(ValueError): patched(value)
    def test_rejects_unrecognized_version(self):
        with self.assertRaises(ValueError): patched(FAKE.replace('self.backend.call', 'self.unrecognized.call'))

if __name__ == '__main__': unittest.main()
