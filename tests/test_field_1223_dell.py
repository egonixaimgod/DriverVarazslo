"""2026-12-23, terep: Dell G15 5530, Build 471, 1 kattintásos fix. A bemenetek a naplóból szó szerint.

1. A WU az Intel Display 31.0.101.5382-re „SIKERES”-t mondott, de az UHD Graphics a `display.inf`-en maradt;
   a hurok-védelem utána minden körben kihagyta („újra feltéve sem változna semmi”), csak a katalógus mentette meg.
2. 21 visszavont katalógus-csomag (`Thanks.aspx?id=190`) átmeneti hibának számított: újrapróba + letöltési link.
3. „👉 TEENDŐ” egy olyan eszközre, amelyik a tartalék csomagot megkapta (oem64.inf).
4. A Windows saját, helyes drivere (`sensorshidclassdriver.inf`, `intelpep.inf`) és a szabványos webkamera
   „gyári driver jobb lenne” címmel."""
import io
import logging
import os
import random
import re
import tempfile
import unittest
import subprocess
from unittest import mock

from tests.catalog_stub import CatalogStub, device, gen_scenario, quiet, row
from tests.test_chain_1222 import _ScanCase
from tests.test_clock import _ChainCase
from tests.test_search_guarantee_1223 import jo_csomagok, raszorulo
from app import common, wu_core
from app.gui import autofix as af
from app.gui import hwscan as hw
from app.gui.hwscan import GuiHwScanMixin, NO_BIND_REASON_OS

UID = '0d9456b3-713e-4bf2-b031-c4b942f9626c'
DISPLAY = 'Intel Corporation - Display - 31.0.101.5382'
IGPU = r'PCI\VEN_8086&DEV_468B&SUBSYS_0BF71028&REV_0C'
IGPU_PNP = IGPU + r'\3&11583659&0&10'
RAW_IGPU = {'Name': 'Általános Microsoft-videokártya', 'PNPClass': 'Display', 'PNPDeviceID': IGPU_PNP,
            'ConfigManagerErrorCode': 0, 'CompatibleID': [],
            'HardwareID': [IGPU, r'PCI\VEN_8086&DEV_468B&SUBSYS_0BF71028']}
WU_IGPU = {'Title': DISPLAY, 'DriverModel': 'Intel(R) UHD Graphics',
           'HardwareID': r'pci\ven_8086&dev_468b&subsys_0bf71028',
           'HardwareIDs': [r'pci\ven_8086&dev_468b&subsys_0bf71028'], 'DriverClass': 'Video',
           'DriverProvider': 'Intel Corporation', 'UpdateID': UID, 'Size': 561294040, 'DriverVerDate': '2024-03-27'}
ALAP = {'inf': 'display.inf', 'version': '10.0.26100.8521', 'date': '2006-06-21', 'provider': 'Microsoft'}
GYARI = {'inf': 'oem20.inf', 'version': '31.0.101.5382', 'date': '2024-03-27', 'provider': 'Intel Corporation'}


class FalseWuSuccessTest(_ScanCase):
    """Ami a WU szerint felment, de az eszköze egy KÉSŐBBI lábon sem kapta meg: egyszer újra."""

    def gep(self, inst, **k):
        c = self.scan(pnp=[RAW_IGPU], wu=[WU_IGPU], inst={IGPU_PNP.upper(): inst} if inst is not None else {}, **k)
        c._autofix_use_catalog = False
        return c

    def lab(self, c):
        """Egy telepítő láb WU-része."""
        c.requested.clear()
        c.emitted.clear()

        def _build(target_uids=(), **k):
            c.requested.append(list(target_uids))
            return 'PS'

        def _lines(proc, run, **k):
            yield f'FOUND: {DISPLAY}'
            yield f'OK: {DISPLAY}'
            yield 'DONE: Sikeres=1, Sikertelen=0'
        with mock.patch.object(af, '_build_wu_install_ps', side_effect=_build), \
                mock.patch.object(af, '_iter_process_lines', side_effect=_lines), \
                mock.patch.object(af.subprocess, 'Popen'), \
                mock.patch.object(af, 'is_reboot_pending', return_value=False), \
                mock.patch.object(af.time, 'sleep'):
            return c._scan_and_install_wu_sync()

    def test_ujrainditas_utan_egyszer_ujra_felmegy(self):
        c = self.gep(ALAP)
        self.assertEqual(self.lab(c), 1)
        self.assertEqual(c.requested, [[UID]])               # ugyanazon a lábon nem hurkol
        self.assertEqual(self.lab(c), 1)                     # következő láb, az eszköz még alapdriveren
        self.assertEqual(c.requested, [[UID]])
        self.assertIn('nem kapta meg', c.text())
        self.assertNotIn('sem változna semmi', c.text())
        self.assertEqual(self.lab(c), 0)                     # kétszer volt elég: nincs végtelen lánc
        self.assertEqual(c.requested, [])
        self.assertIn('kétszer', c.text())
        self.assertNotIn('sem változna semmi', c.text())

    def test_gyari_driveren_futo_eszkozre_a_hurok_vedelem_valtozatlan(self):
        # 2026-11-24: ugyanez a csomag körönként „SIKERES”, az eszköz már ezt futtatja (más verziószámmal is).
        c = self.gep(dict(GYARI, version='31.0.101.9999', date='2020-01-01'))
        c._autofix_stats_set('wu_ok_uids', [UID])
        self.assertEqual(self.lab(c), 0)
        self.assertEqual(c.requested, [])
        self.assertIn('sem változna semmi', c.text())

    def test_elbukott_driver_lekerdezes_nem_bizonyitek(self):
        c = self.gep(None)
        c._autofix_stats_set('wu_ok_uids', [UID])
        self.assertEqual(self.lab(c), 0)
        self.assertEqual(c.requested, [])

    def test_a_probalkozas_a_telepites_elott_mentve(self):
        # Ha a gép a második telepítés közben áll le, a következő láb ne kezdje harmadszor.
        c = self.gep(ALAP)
        c._autofix_stats_set('wu_ok_uids', [UID])
        with mock.patch.object(af, '_build_wu_install_ps', side_effect=RuntimeError('összeomlás')), \
                mock.patch.object(af.time, 'sleep'), self.assertRaises(RuntimeError):
            c._scan_and_install_wu_sync()
        self.assertEqual(c._autofix_stats_get('wu_ok_retry'), [UID])

    def test_kiegeszito_csomag_nem_itelheto_meg_az_alapdriverbol(self):
        ext = dict(WU_IGPU, DriverClass='Extension', Title='Intel - Extension - 31.0.101.5382')
        dev = wu_core._filter_wu_scan_devices([RAW_IGPU])
        inst = {IGPU_PNP.upper(): ALAP}
        self.assertEqual(wu_core.wu_ok_not_taken([ext], dev, inst), {})
        self.assertEqual(list(wu_core.wu_ok_not_taken([WU_IGPU], dev, inst)), [UID])


class ResultLineTest(_ChainCase):
    """A WUA eredménykódja (3 = „sikerült, hibákkal”) és HResult-ja a naplóba megy, a képernyőre nem."""

    def test_a_szkript_kiirja(self):
        ps = wu_core._build_wu_install_ps(target_uids=['a'])
        self.assertIn('"RESULT: ', ps)
        self.assertLess(ps.index('"RESULT: '), ps.index('"OKRB: $t"'))

    @unittest.skipUnless(os.name == 'nt', 'PowerShell csak Windowson')
    def test_az_eredmenysor_formaja(self):
        ps = wu_core._build_wu_install_ps(target_uids=['a'])
        sorok = [s for s in ps.splitlines() if '$hr' in s]
        self.assertTrue(sorok)
        elo = ("$t='Intel {x} - Display'; $rb=$true; $rc=3; "
               "$IR = New-Object psobject; $IR | Add-Member ScriptMethod GetUpdateResult { [pscustomobject]@{HResult=-2145124329} }\n")
        with tempfile.NamedTemporaryFile('w', suffix='.ps1', delete=False, encoding='utf-8-sig') as f:
            f.write(elo + '\n'.join(sorok))
        try:
            out = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', f.name],
                                 capture_output=True, text=True, timeout=60).stdout
        finally:
            os.remove(f.name)
        self.assertEqual(out.strip(), 'RESULT: rc=3 hr=0x80240017 reboot=True Intel {x} - Display')

    def test_naplozza_es_lenyeli(self):
        logging.disable(logging.NOTSET)
        self.addCleanup(quiet)
        with self.assertLogs(level='INFO') as log:
            self.assertTrue(wu_core.log_wu_result_line('RESULT: rc=3 hr=0x00000000 reboot=False X'))
            self.assertTrue(wu_core.log_wu_result_line('RESULT: rc=2 hr=0x00000000 reboot=False Y'))
            self.assertTrue(wu_core.log_wu_result_line('RESULT: rc=2 hr=0x00240005 reboot=True Y'))
            self.assertTrue(wu_core.log_wu_result_line('RESULT: rc=2 hr=0x80240017 reboot=False Y'))
        self.assertEqual([r.levelname for r in log.records], ['WARNING', 'INFO', 'INFO', 'WARNING'])
        self.assertFalse(wu_core.log_wu_result_line('OK: X'))

    def test_mindket_telepito_kezeli(self):
        for mod in (af, hw):
            with open(str(mod.__file__), encoding='utf-8') as f:
                self.assertIn('log_wu_result_line(line)', f.read())


VISSZAVONT = ('<html><div id="ctl00_catalogBody_thanksNoUpdate" class="textTopTitlePadding">'
              '<div id="thanksNoUpdate_Title" class="textContentPageBottomSpacer"><span id="ctl00_catalogBody_textNoUpdate">'
              'The update requested could not be found.  It may no longer be available through the Microsoft Update '
              'Catalog.</span></div></div></html>')
HIBA = '<html><div id="errorPageDisplayedError">[Error number: 8DDD0010]</div></html>'
JO = '<html><div id="scopedViewInline"><div id="driverhwIDs"><div>pci\\ven_8086&amp;dev_a170</div></div></div></html>'


class WithdrawnPageTest(unittest.TestCase):
    """A visszavont csomag lapja végleges válasz, nem átmeneti hiba (élőben 2×21/21, letöltési linkje sincs)."""

    def setUp(self):
        quiet()

    def gep(self, *valaszok):
        h = GuiHwScanMixin()
        self.keresek = []

        def _open(req, **k):
            self.keresek.append(req.full_url)
            return io.BytesIO(valaszok[len(self.keresek) - 1].encode())
        for p in (mock.patch('urllib.request.urlopen', side_effect=_open),):
            p.start()
            self.addCleanup(p.stop)
        self.alvas = mock.patch('time.sleep').start()
        self.addCleanup(mock.patch.stopall)
        return h

    def test_ket_egyforma_valasz_utan_vegleges(self):
        h = self.gep(VISSZAVONT, VISSZAVONT)
        self.assertIs(h._catalog_supported_hwids('g1', None), hw.WITHDRAWN)
        self.assertIs(h._catalog_supported_hwids('g1', None), hw.WITHDRAWN)   # megjegyezve
        self.assertEqual(len(self.keresek), 2)
        self.alvas.assert_not_called()

    def test_ha_masodszorra_megjon_az_szamit(self):
        self.assertEqual(self.gep(VISSZAVONT, JO)._catalog_supported_hwids('g1', None), ['pci\\ven_8086&dev_a170'])

    def test_a_forro_ciklus_nem_naplozza_hivasonkent(self):
        self.assertIn('_catalog_withdrawn', common._CALL_LOG_EXCLUDE)

    def test_mas_hiba_tovabbra_is_nem_tudjuk(self):
        for v in ((VISSZAVONT, HIBA), (HIBA, VISSZAVONT), (HIBA, HIBA)):
            self.assertIsNone(self.gep(*v)._catalog_supported_hwids('g1', None), v)

    def test_a_lanc_kovetkezo_laba_sem_kerdezi_ujra(self):
        h = self.gep(VISSZAVONT, VISSZAVONT)
        h._cat_chain = {'v': 1, 'created': 0, 'rows': {}, 'hwids': {}, 'empty': {}}
        h._catalog_supported_hwids('g1', None)
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(hw, 'catalog_chain_mem_path', return_value=os.path.join(d, 'm.json')):
            import time
            h._cat_chain['created'] = time.time()
            hw.catalog_chain_mem_save(h._cat_chain)
            uj = GuiHwScanMixin()
            uj._cat_chain = hw.catalog_chain_mem_load()
        self.assertIs(uj._catalog_supported_hwids('g1', None), hw.WITHDRAWN)
        self.assertEqual(len(self.keresek), 2)


class WithdrawnChoiceTest(unittest.TestCase):
    """A visszavont sor kiesik, linket sem kérünk rá; a mögötte álló, élő csomag felmegy."""

    HANG = r'HDAUDIO\FUNC_01&VEN_8086&DEV_2815'

    def stub(self, elok):
        quiet()
        sorok = [row(f'v{i}', 'Intel High Definition Audio', f'2025-0{9 - i}-01') for i in range(6)]
        sorok += [row(g, 'Intel High Definition Audio', '2023-01-01') for g in elok]
        s = CatalogStub(rows={'__base__': sorok}, supported={g: [self.HANG.lower()] for g in elok})
        eredeti, self.linkek = s._catalog_supported_hwids, []
        s._catalog_supported_hwids = lambda g, c: hw.WITHDRAWN if g.startswith('v') else eredeti(g, c)
        link = s._catalog_download_url

        def _link(g, c, name=''):
            self.linkek.append(g)
            return '' if g.startswith('v') else link(g, c, name)
        s._catalog_download_url = _link
        return s, dict(device([self.HANG]), generic_ok=True)

    INST = {'inf': 'hdaudio.inf', 'version': '10.0.26100.1', 'date': '2024-01-01', 'provider': 'Microsoft'}

    def test_az_elo_csomag_nyer(self):
        s, d = self.stub(['jo'])
        hit = s.find(d, {d['pnp_id'].upper(): self.INST})
        self.assertEqual(hit['cat_guid'], 'jo')
        self.assertFalse([g for g in self.linkek if g.startswith('v')])
        self.assertEqual(hit['alt_candidates'], [])

    def test_csupa_visszavontnal_nincs_ajanlat_es_nincs_linkkeres(self):
        s, d = self.stub([])
        self.assertIsNone(s.find(d, {d['pnp_id'].upper(): self.INST}))
        self.assertEqual(self.linkek, [])


class WithdrawnGuaranteeTest(unittest.TestCase):
    """A kereső két garanciája (test_search_guarantee_1223.py) úgy, hogy a sorok egy része visszavont."""

    def test_generalt_esetek(self):
        quiet()
        db, ures = 0, []
        for seed in range(2000):
            item, installed, stub, no_bind, sup = gen_scenario(seed)
            guidok = sorted({r[0] for v in stub.rows.values() if v != 'ERR' for r in v})
            halott = {g for g in guidok if random.Random(f'{seed}/{g}').random() < 0.5}
            eredeti = stub._catalog_supported_hwids
            stub._catalog_supported_hwids = lambda g, c: hw.WITHDRAWN if g in halott else eredeti(g, c)
            hit = stub.find(item, installed, no_bind)
            if hit:
                ajanlott = [hit['cat_guid']] + [a[0] for a in hit['alt_candidates']]
                self.assertFalse(halott.intersection(ajanlott), seed)
            inst = installed.get(item['pnp_id'].upper()) or {}
            if raszorulo(item, inst) and jo_csomagok(item, inst, stub, no_bind, sup) - halott:
                db += 1
                if not hit:
                    ures.append(seed)
        self.assertGreater(db, 200)
        self.assertEqual(ures[:20], [], f'{len(ures)} / {db} rászoruló eszköz üres kézzel maradt')


IGO_PNP = r'SWD\DRIVERENUM\{CEDDD3B4-1C8D-4834-805D-9DCEFA53921F}#INTELLIGOAPOSVC&6&1B8D4911&0'
IGO = {'pnp': IGO_PNP, 'name': 'intelliGo Audio Service Component', 'reason': NO_BIND_REASON_OS,
       'title': 'MS Katalógus: intelliGo SoftwareComponent Driver Update (100.2.601.1179)'}


class NoBindReportTest(_ChainCase):
    def jelentes(self, nb, inst, hiba=()):
        c = self.chain(('ok', 0.0))
        c._get_third_party_drivers = lambda *a, **k: []
        c._get_installed_driver_info = lambda: {nb['pnp'].upper(): inst} if inst else {}
        c._emit_catalog_no_bind([nb])
        return c.text()

    OEM = {'inf': 'oem64.inf', 'version': '100.1.901.2856', 'date': '2024-05-01', 'provider': 'intelliGo'}
    SWC = {'inf': 'c_swcomponent.inf', 'version': '10.0.26100.1', 'date': '2006-06-21', 'provider': 'Microsoft'}

    def test_a_masik_csomagot_megkapta_nincs_teendo(self):
        self.assertEqual(self.jelentes(IGO, self.OEM), '')
        self.assertEqual(self.jelentes(dict(IGO, reason='nem alkalmazható erre a gépre'), self.OEM), '')

    def test_gyari_driver_nelkul_marad_a_teendo(self):
        for inst in (self.SWC, None):
            self.assertIn('TEENDŐ', self.jelentes(IGO, inst))

    def test_amit_felraktunk_es_nem_kototte_az_marad(self):
        # RTX 3060, 2026-07-27: gyári driveren fut, de egy újabb, FELTELEPÍTETT csomagot nem vett át.
        self.assertIn('NEM vette át', self.jelentes(dict(IGO, reason='nem választotta ki'), self.OEM))


class HealthListTest(_ChainCase):
    """A záró lista a teljes keresés után."""

    DEVS = [{'name': 'HID-érzékelőgyűjtemény v2', 'id': r'HID\Vid_8087&Pid_0AC2', 'pclass': 'Sensor',
             'pnp_id': r'HID\VID_8087&PID_0AC2\6&10798523&0&0000', 'cat': '🔧 Egyéb (Sensor)'},
            {'name': 'Intel(R) energiaellátási beépülő modul', 'id': r'ACPI\VEN_INT&DEV_33A1', 'pclass': 'System',
             'pnp_id': r'ACPI\INT33A1\1', 'cat': '⚙️ Rendszereszköz'},
            {'name': 'Integrated Webcam', 'id': r'USB\VID_1BCF&PID_2B9D&REV_0012&MI_00', 'pclass': 'Camera',
             'pnp_id': r'USB\VID_1BCF&PID_2B9D&MI_00\6&1B2C&0&0000', 'cat': '📷 Webkamera'}]
    HANG = {'name': 'High Definition Audio-eszköz', 'id': r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0256', 'pclass': 'MEDIA',
            'pnp_id': r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0256\4&1&0&0001', 'cat': '🔊 Hang'}
    INFS = ('sensorshidclassdriver.inf', 'intelpep.inf', 'usbvideo.inf', 'hdaudio.inf')

    def jelentes(self, devs, gaps=()):
        c = self.chain(('ok', 0.0))
        c._autofix_summary_gaps = list(gaps)
        c._get_third_party_drivers = lambda *a, **k: []
        c._get_installed_driver_info = lambda: {
            d['pnp_id'].upper(): {'inf': i, 'version': '10.0.26100.1', 'date': '2006-06-21', 'provider': 'Microsoft'}
            for d, i in zip([*self.DEVS, self.HANG], self.INFS)}
        c._emit_driver_health(devs)
        return c.text()

    def test_a_dell_gepen_nincs_teendo(self):
        t = self.jelentes(self.DEVS)
        self.assertNotIn('gyári driver jobb lenne', t)
        self.assertNotIn('👉', t)
        self.assertRegex(t, r'ℹ️.*Integrated Webcam')
        self.assertIn('További 2 eszköz', t)

    def test_a_valodi_hiany_marad(self):
        t = self.jelentes([*self.DEVS, self.HANG])
        self.assertRegex(t, r'1 eszköz Windows-alapdriveren maradt')
        self.assertIn('High Definition Audio-eszköz', t)
        self.assertIn('👉', t)

    def test_hianyos_kereses_utan_a_webkamerarol_sem_mondunk_verdiktet(self):
        t = self.jelentes(self.DEVS, gaps=['a katalógus nem válaszolt'])
        self.assertRegex(t, r'•\s*Integrated Webcam')
        self.assertIsNone(re.search(r'ℹ️.*Integrated Webcam', t))


if __name__ == '__main__':
    unittest.main()
