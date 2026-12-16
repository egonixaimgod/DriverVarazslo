"""2026-12-16 (a fejlesztő B450M-je, Build 462, `--resume-step1`): a fix-láb ablaka a DOM kész
után 1 mp-cel, dump és Windows-hiba nélkül bezárult; a program "a technikus bezárta"-nak vette,
kilépett, és a lánc a következő bejelentkezésig állt. Most egy bejelentkezéskori indítás gyors,
munka nélküli bezárulása ugyanúgy újrapróbál (`--gui-retry`), mint ha a felület fel sem jött
volna; a második bukás után CLI."""

import os
import unittest

import tests
from app import common


class QuickCloseTest(unittest.TestCase):
    def test_fix_lab_gyors_bezarulasa_ujraprobal(self):
        for flag in common.LOGON_LAUNCH_FLAGS:
            self.assertTrue(common.logon_quick_close([flag], 1.0, None))
            self.assertTrue(common.logon_quick_close([flag, common.GUI_RETRY_FLAG], 1.0, None))

    def test_kezi_inditas_bezarasa_kilepes(self):
        self.assertFalse(common.logon_quick_close([], 1.0, None))

    def test_futo_munka_vagy_hosszu_futas_utan_kilepes(self):
        self.assertFalse(common.logon_quick_close(['--resume-autofix'], 1.0, 'autofix'))
        self.assertFalse(common.logon_quick_close(['--resume-autofix'], common.GUI_QUICK_CLOSE + 1, None))

    def test_a_belepesi_pont_a_hiba_agra_tereli(self):
        src = open(os.path.join(tests.ROOT, 'driver_tool.py'), encoding='utf-8').read()
        quick = src.index('elif logon_quick_close(sys.argv[1:], gui_open_sec')
        block = src[quick:src.index('else:', quick)]
        self.assertIn('gui_failed = True', block)
        self.assertLess(quick, src.index('if gui_failed:'))
        self.assertLess(src.index('webview.start(func=on_start'), src.index('gui_open_sec = time.monotonic()'))


if __name__ == '__main__':
    unittest.main()
