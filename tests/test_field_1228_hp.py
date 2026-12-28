r"""2026-12-28, terep: HP EliteBook 830 G8, Build 479, 1 kattintásos fix. A bemenetek a naplóból.

Az SSD előtte egy Lenovo 20Q1-ben volt, ezért a törölt 66 csomag nagy része a Lenovóé. A gép hibátlan lett,
a jelentés és a könyvelés nem:

1. „⚠️ A HANGKÁRTYA 1 gyártói kiegészítője nem jött vissza … TEENDŐ” a Lenovo `hdx_lenovoext_dolby_forte_kd.inf`-jére,
   pedig a törlés előtti besorolás szerint semmi nem használta.
2. A „NEM került vissza” lista két okot ismert (nincs bedugva / programé), a harmadikat (másik gép drivere) nem.
3. `HP Inc. - Extension - 1.6.856.0` [kód=4], de felment (`oem5.inf`): az utóellenőrzés a telepítés ELŐTTI, 7 mp-es
   csomaglistát kapta vissza a gyorsítótárból, ezért „Véglegesen kizárt” lett."""
import subprocess
import unittest
from unittest import mock

from tests.catalog_stub import quiet
from tests.test_chain_1222 import WU_SMB, _RealScan, _ScanCase
from tests.test_field_1223_dell2 import _Lanc
from tests.test_manual_install_refresh import GPU, _S, _res
from app import drivers_core
from app.gui import autofix as af
from app.gui import hwscan as hs
from app.gui.drivers import GuiDriversMixin

LENOVO_HANG = {'original': 'hdx_lenovoext_dolby_forte_kd.inf', 'provider': 'Realtek Semiconductor Corp.',
               'version': '6.0.9430.1', 'class': 'Extension', 'devices': [], 'device_ids': [], 'program': None,
               'state': 'unused', 'ext_devices': []}
HP_HANG = {'published': 'oem51.inf', 'original': 'hdxhpext.inf', 'provider': 'Realtek Semiconductor Corp.',
           'version': '6.0.9929.1', 'class': 'Extension'}
ASROCK_HANG = {'original': 'hdx_asrokext_avo_rtk.inf', 'provider': 'Realtek Semiconductor Corp.', 'version': '6.0.9000.1',
               'class': 'Extension', 'devices': [], 'device_ids': [], 'program': None, 'state': 'active',
               'ext_devices': ['Realtek High Definition Audio']}
AKCCID = {'original': 'akccid.inf', 'provider': 'AlcorMicro', 'version': '1.8.17.1300', 'class': 'SmartCardReader',
          'devices': [], 'device_ids': [], 'program': None, 'state': 'standby', 'ext_devices': []}


class ReportTest(unittest.TestCase):
    def jelentes(self, *csomagok):
        quiet()
        c = _Lanc()
        c._health_lost_vendor = []
        c._driver_list_checked = lambda: ([dict(HP_HANG)], None)
        c._collect_extension_device_names = lambda cur=None: {}
        with mock.patch.object(af, '_present_devices', return_value=({'PCI\\X': 'pci.inf'}, {'x': {'pci.inf'}})):
            c._emit_missing_packages([dict(p) for p in csomagok])
        return '\n'.join(c.sorok)

    def test_a_masik_gep_nem_hasznalt_hangkiegeszitoje_nem_teendo(self):
        for allapot in ('unused', 'idle', 'standby'):
            t = self.jelentes(dict(LENOVO_HANG, state=allapot))
            self.assertNotIn('A HANGKÁRTYA', t, allapot)
            self.assertNotIn('TEENDŐ', t, allapot)
            self.assertIn('hdx_lenovoext_dolby_forte_kd.inf', t, allapot)      # nem tűnik el szó nélkül

    def test_a_hasznalt_hangkiegeszito_marad_teendo(self):
        self.assertIn('A HANGKÁRTYA', self.jelentes(ASROCK_HANG))

    def test_ismeretlen_elozmenynel_marad_a_figyelmeztetes(self):
        """Nemtudás nem „nem használta semmi” (3. elv): félbeszakadt, régi lánc `state` nélkül, vagy nem futott le."""
        regi = {k: v for k, v in LENOVO_HANG.items() if k != 'state'}
        for p in (regi, dict(LENOVO_HANG, state=None), dict(LENOVO_HANG, state='unknown')):
            self.assertIn('A HANGKÁRTYA', self.jelentes(p))

    def test_a_masik_gep_drivere_is_ok_lehet(self):
        t = self.jelentes(AKCCID)
        self.assertIn('akccid.inf', t)
        self.assertIn('másik gép', t.lower())
        self.assertIn('dugd be az eszközt', t)


class _Lista:
    """A valódi csomaglista-gyorsítótár egy csonk DriverStore fölött: a telepítés közben kerül fel az `oem5.inf`."""
    _get_third_party_drivers = GuiDriversMixin._get_third_party_drivers
    _get_third_party_drivers_once = GuiDriversMixin._get_third_party_drivers_once
    invalidate_driver_cache = GuiDriversMixin.invalidate_driver_cache


REGI = {'published': 'oem0.inf', 'original': 'netwtw08.inf', 'provider': 'Intel', 'version': '23.110.0.5', 'class': 'net'}


class _Lab(_Lista, _RealScan):
    _driver_list_checked = af.GuiAutofixMixin._driver_list_checked


class _Kezi(_Lista, _S):
    pass


class FreshListAfterWuInstallTest(_ScanCase):
    """A WU telepítője nem a `_run`-on át fut, ezért a csomaglista gyorsítótárát nem dobta el senki."""

    def lab(self, felmegy):
        cim, verzio = WU_SMB['Title'], WU_SMB['Title'].rsplit(' ', 1)[1]
        store = [dict(REGI)]
        c = self.chain(('ok', 0.0), cls=_Lab)
        c._autofix_stats_clear()
        c.wu = [WU_SMB]

        def outcome(_title):
            if felmegy and len(store) == 1:
                store.append(dict(REGI, published='oem5.inf', original='smb.inf', version=verzio))
            return [f'FAIL: [kód=4] {cim}']
        c.outcome = outcome
        with mock.patch.object(drivers_core, 'get_third_party_drivers', side_effect=lambda *a, **k: [dict(p) for p in store]):
            self.leg(c)
        return c

    def test_a_lancban_felment_csomag_nem_kizart(self):
        c = self.lab(felmegy=True)
        self.assertFalse(c._autofix_stats_get('wu_failed_uids'))
        self.assertIn('valójában FELKERÜLT', c.text())

    def test_a_tenyleg_bukott_tovabbra_is_kizart(self):
        c = self.lab(felmegy=False)
        self.assertEqual(c._autofix_stats_get('wu_failed_uids'), ['u1'])
        self.assertNotIn('valójában FELKERÜLT', c.text())

    def kezi(self, felmegy):
        quiet()
        cim = 'HP Inc. - Extension - 1.6.856.0'
        store = [dict(REGI)]

        def sorok():
            yield f'FOUND: {cim}\n'
            if felmegy:
                store.append(dict(REGI, published='oem5.inf', original='hpdevicehealthext.inf', version='1.6.856.0'))
            yield f'FAIL: [kód=4] {cim}\n'
            yield 'DONE: Sikeres=0, Sikertelen=1\n'
        s = _Kezi(lambda *a, **k: _res())
        pool = [dict(GPU, wu_title=cim, title=cim)]
        s.hw_updates_pool = pool
        proc = mock.Mock(spec=subprocess.Popen, stdout=sorok(), returncode=0, pid=1)
        with mock.patch.object(hs.subprocess, 'Popen', return_value=proc), \
                mock.patch.object(drivers_core, 'get_third_party_drivers', side_effect=lambda *a, **k: [dict(p) for p in store]):
            return s._install_wu_api_sync_inner(pool)[:2]

    def test_a_kezi_telepitesnel_is(self):
        self.assertEqual(self.kezi(felmegy=True), (1, 0))
        self.assertEqual(self.kezi(felmegy=False), (0, 1))


if __name__ == '__main__':
    unittest.main()
