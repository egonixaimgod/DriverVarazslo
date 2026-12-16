"""2026-12-16, explicit user decision (*„indulaskor mindig minden esetben zarja ki az rtss
overlay … nem kell a programomba rtss overlay amugyse”*): az RTSS ne injektáljon a WebView2-be.
Terep: a fejlesztő gépén (Build 461, működő GPU-driverrel) a WebView2 böngésző-folyamata
`0xC0000005`-tel az `RTSSHooks64.dll`-ben omlott össze. Az RTSS a Chrome-ot / Edge-et gyárilag
kizárja (`ProfileTemplates\\msedge.exe.cfg`: `EnableHooking = 0`), a WebView2-t nem."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401
from app import overlay_core as oc
from tests.test_field_1129 import quiet


class WebviewExclusionTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='dv_rtss_')
        self.addCleanup(shutil.rmtree, self.root, True)
        self.rtss = os.path.join(self.root, 'RivaTuner Statistics Server')
        self.ab = os.path.join(self.root, 'MSI Afterburner')
        os.makedirs(os.path.join(self.rtss, 'Profiles'))
        os.makedirs(self.ab)
        self.cfg = os.path.join(self.rtss, 'Profiles', oc.WEBVIEW_PROFILE)

    def _read(self):
        with open(self.cfg, encoding='utf-8') as f:
            return f.read()

    def test_hianyzo_profil_letrejon(self):
        with quiet():
            r = oc.ensure_webview_exclusion([self.rtss, self.ab])
        self.assertEqual(r, {'changed': [self.cfg], 'problems': []})
        self.assertRegex(self._read(), r'\[Hooking\]\s*\nEnableHooking=0')
        self.assertFalse(os.path.exists(os.path.join(self.ab, 'Profiles')))   # az Afterburnerhez nem nyúl

    def test_bekapcsolt_hooking_atirva_a_tobbi_sor_marad(self):
        with open(self.cfg, 'w', encoding='utf-8') as f:
            f.write('[OSD]\nEnableOSD=1\n[Hooking]\nEnableHooking\t\t= 1\nHookDirect3D9=1\n')
        with quiet():
            r = oc.ensure_webview_exclusion([self.rtss])
        t = self._read()
        self.assertEqual(r['changed'], [self.cfg])
        self.assertIn('EnableHooking\t\t= 0', t)
        self.assertIn('EnableOSD=1', t)
        self.assertIn('HookDirect3D9=1', t)

    def test_mar_kizarva_nem_irja_ujra(self):
        with open(self.cfg, 'w', encoding='utf-8') as f:
            f.write('[Hooking]\nEnableHooking = 0\n')
        os.utime(self.cfg, (1, 1))
        with quiet():
            r = oc.ensure_webview_exclusion([self.rtss])
        self.assertEqual(r, {'changed': [], 'problems': []})
        self.assertEqual(os.path.getmtime(self.cfg), 1)

    def test_irhatatlan_problema_nem_kivetel(self):
        os.makedirs(self.cfg)   # a fájl helyén mappa: nem írható
        with quiet():
            r = oc.ensure_webview_exclusion([self.rtss])
        self.assertEqual(r['changed'], [])
        self.assertEqual(len(r['problems']), 1)

    def test_indulaskor_mindig_fut_es_a_hiba_latszik(self):
        prob = {'changed': [], 'problems': ['X nem sikerült']}
        with mock.patch.object(oc, 'ensure_webview_exclusion', return_value=prob) as ens, \
                mock.patch('app.win32.enumerate_device_nodes',
                           return_value=[{'cls': 'Display', 'present': True, 'inf': 'oem3.inf'}]), \
                quiet():
            r = oc.run_at_startup(['DriverVarazslo.exe'])   # működő GPU-driver, nem fix-láb
        ens.assert_called_once()
        self.assertEqual(r['problems'], ['X nem sikerült'])
        self.assertIn('X nem sikerült', oc.startup_notice_text(r))


if __name__ == '__main__':
    unittest.main()
