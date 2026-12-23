"""A közös megerősítő ablak nem örököl sort a fix dialógusától (2026-12-22, terep: Lenovo, Build 467:
a „Napló törlése” kérdésben ott volt a fix Wi-Fi-s sora). A ui.html valódi függvényein fut (node)."""
import os
import shutil
import subprocess
import unittest

import tests  # noqa: F401

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ConfirmLeakTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'nincs node a gépen')
    def test_forgatokonyvek(self):
        r = subprocess.run(['node', os.path.join(ROOT, 'tests', 'confirm_leak_harness.js'),
                            os.path.join(ROOT, 'ui.html')],
                           capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('MIND RENDBEN', r.stdout)


if __name__ == '__main__':
    unittest.main()
