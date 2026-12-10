"""2026-12-10, terep: Lenovo 83DH, Build 457 -> 458, felhasználó: `C:\\Users\\Felhasználó`.

A frissítés háromszor egymás után `SIKERTELEN csere (asztal=0 futo=0)`-val ért véget, és a
programot sem indította újra: a csere-.bat cp1250-nel (ANSI) íródott, a cmd viszont az
OEM kódlapon (cp852) olvassa - az `á` `ß` lett, a copy rossz útvonalra ment.
Ezek a tesztek VALÓDI cmd.exe-vel futnak (ablak nélkül), egy ékezetes mappában."""
import os
import shutil
import subprocess
import tempfile
import unittest

from app import update_core


def _run_bat(path):
    return subprocess.run(['cmd.exe', '/c', path], capture_output=True,
                          creationflags=subprocess.CREATE_NO_WINDOW, timeout=60)


class SwapBatCodepageTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.user = os.path.join(self.root, 'Felhasználó', 'Desktop')
        os.makedirs(self.user)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_bat_kodlap_a_cmd_kodlapja(self):
        import ctypes
        self.assertEqual(update_core.bat_encoding(), f'cp{ctypes.windll.kernel32.GetOEMCP()}')

    def test_ekezetes_utvonal_a_batban_valtozatlan(self):
        exe = os.path.join(self.user, 'DriverVarazslo.exe')
        with open(exe, 'wb') as f:
            f.write(b'OLD')
        bat = os.path.join(self.root, 'swap.bat')
        update_core.write_swap_bat(bat, os.path.join(self.root, 'uj.exe'), exe, exe,
                                   os.path.join(self.root, 'jelentes.txt'))
        with open(bat, 'rb') as f:
            text = f.read().decode(update_core.bat_encoding())
        self.assertIn(f'set "FUTO={exe}"', text)
        self.assertIn(f'set "ASZTAL={exe}"', text)

    def test_valodi_cmd_masol_ekezetes_mappaba(self):
        """Ugyanaz a copy, ugyanazzal a kódlap-választással, mint a csere-szkriptben."""
        src = os.path.join(self.root, 'uj.bin')
        with open(src, 'wb') as f:
            f.write(b'NEW')
        dst = os.path.join(self.user, 'DriverVarazslo.exe')
        with open(dst, 'wb') as f:
            f.write(b'OLD')
        enc = update_core.bat_encoding()
        bat = os.path.join(self.root, 'copy.bat')
        with open(bat, 'w', encoding=enc, newline='') as f:
            f.write(f'@echo off\r\ncopy /y "{update_core._bat_safe_path(src, enc)}" '
                    f'"{update_core._bat_safe_path(dst, enc)}" >nul 2>&1\r\n')
        _run_bat(bat)
        with open(dst, 'rb') as f:
            self.assertEqual(f.read(), b'NEW', 'a cmd nem találta az ékezetes útvonalat')

    def test_oem_kodlapon_kivuli_nev_rovid_alakkal_vagy_hibaval(self):
        """Egy OEM-en le nem írható név (pl. görög betű a cp852-ben) nem kerülhet csonkolva
        a .bat-ba: vagy a rövid (8.3) alak, vagy kivétel."""
        enc = update_core.bat_encoding()
        odd = os.path.join(self.root, 'Ωmega')
        try:
            odd.encode(enc)
            self.skipTest(f'a(z) {enc} kódlap az Ω-t is leírja')
        except UnicodeEncodeError:
            pass
        os.makedirs(odd)
        exe = os.path.join(odd, 'DriverVarazslo.exe')
        with open(exe, 'wb') as f:
            f.write(b'OLD')
        try:
            safe = update_core._bat_safe_path(exe, enc)
        except Exception as e:
            self.assertIn('útvonal', str(e))
            return
        safe.encode(enc)
        self.assertTrue(os.path.exists(safe))


if __name__ == '__main__':
    unittest.main()
