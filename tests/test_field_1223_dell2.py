"""2026-12-23, terep: Dell G15 5530, Build 472, a második 1 kattintásos fix. A bemenetek a naplóból.

1. A hangkártya 159 katalógus-sorának 3 címe volt, 107 csomagja visszavont. Egy adagba címenként egy sor
   fért, ezért egyesével kérdeztük végig őket: a kör 125 mp helyett 373 mp-ig tartott.
2. 14 részletlap-kérés 30 mp-ig néma kapcsolaton várt, kétszeri próbával.
3. A beépített kijelzőre „⚠️ TOVÁBBRA IS a Windows driverén fut - valószínűleg más gépre szabott változat”
   jött, pedig a pnputil a SAJÁT példányára telepítettnek írta, és a következő lábon már a gyárin futott."""
import json
import os
import shutil
import subprocess
import threading
import time
import unittest
import urllib.error
from unittest import mock

from tests import REAL_READ_INSTALLED_DRIVERS
from tests.catalog_stub import device, quiet
from app import dupdrivers_core, win32, wu_core
from app.catalogpick_core import KERES_SZALAK_MAX, Picker
from app.gui import autofix as af
from app.gui import hwscan as hw
from app.gui.hwscan import GuiHwScanMixin

HANG = r'INTELAUDIO\FUNC_01&VEN_8086&DEV_2815&SUBSYS_80860101'


class SiblingBatchTest(unittest.TestCase):
    """Azonos című testvérek: ha egy már kiesett, a többit együtt nézzük meg."""

    def bejar(self, sorok, valasz, raszorulo=True, need=6, keses=0.004):
        quiet()
        zar, self.egyszerre, self.csucs, self.kerdezett = threading.Lock(), 0, 0, []

        def supported(guid):
            with zar:
                self.egyszerre += 1
                self.csucs = max(self.csucs, self.egyszerre)
                self.kerdezett.append(guid)
            time.sleep(keses)
            with zar:
                self.egyszerre -= 1
            return valasz(guid)
        p = Picker(dict(device([HANG]), generic_ok=True), supported, lambda g: '', raszorulo)
        return [r[1] for r in p.walk([('a gép saját kulcsa', sorok)], need)], p

    @staticmethod
    def sorok():
        """A mért lista: 48 + 48 + 52 visszavont vagy idegen testvér, a legvégén az egyetlen jó."""
        def r(guid, cim, datum):
            return 2, guid, cim, datum
        ki = [r(f'a{i}', 'Intel Corporation - MEDIA - 31.0.101.4091', '2023-01-23') for i in range(27)]
        ki += [r(f'v{i}', 'Intel Corporation - MEDIA - 31.0.101.4032', '2022-12-20') for i in range(120)]
        return ki + [r('jo', 'Intel(R) Corporation - MEDIA - 10.26.0.4', '2018-11-20')]

    @staticmethod
    def valasz(guid):
        return hw.WITHDRAWN if guid[0] == 'v' else [HANG.lower()] if guid == 'jo' else ['intelaudio\\func_01&ven_8086&dev_281c']

    def test_a_testverek_egyutt_mennek(self):
        # 30 ms: terhelt gépen (párhuzamos tesztfutás) 4 ms alatt nem indult el minden szál.
        lanc, _p = self.bejar(self.sorok(), self.valasz, keses=0.03)
        self.assertEqual(lanc, ['jo'])
        self.assertGreaterEqual(self.csucs, 8)
        self.assertLessEqual(self.csucs, KERES_SZALAK_MAX)

    def test_egyetlen_sort_sem_kerdez_ketszer_es_egy_sem_marad_ki(self):
        self.bejar(self.sorok(), self.valasz)
        self.assertEqual(sorted(self.kerdezett), sorted(r[1] for r in self.sorok()))

    def test_ha_az_elso_testver_jo_a_tobbit_nem_kerdezi(self):
        sorok = [(2, f't{i}', 'Egy cím', '2024-01-01') for i in range(20)]
        lanc, _p = self.bejar(sorok, lambda g: [HANG.lower()])
        self.assertEqual((lanc, self.kerdezett), (['t0'], ['t0']))

    def test_cimenkent_a_sorrendben_elso_jo_nyer(self):
        # t0 kiesik, utána egy adagban t1..t4 is megjön: a t2 az első jó, a t3/t4 ugyanaz a csomag máshogy.
        sorok = [(2, f't{i}', 'Egy cím', '2024-01-01') for i in range(5)]
        lanc, _p = self.bejar(sorok, lambda g: [HANG.lower()] if g in ('t2', 't3', 't4') else ['pci\\ven_1&dev_2'])
        self.assertEqual(lanc, ['t2'])


class DetailTimeoutTest(unittest.TestCase):
    """A részletlap 1-3 mp alatt jön; egy néma kapcsolaton nem várunk fél percet, inkább újra kérünk."""

    def lap(self, *valaszok):
        quiet()

        class F(GuiHwScanMixin):
            target_os_path = None
        sor, self.kapott = list(valaszok), []

        def _open(req, **k):
            self.kapott.append(k.get('timeout'))
            v = sor.pop(0)
            if isinstance(v, Exception):
                raise v
            m = mock.Mock()
            m.read.return_value = v.encode()
            return m
        with mock.patch('urllib.request.urlopen', side_effect=_open), mock.patch.object(hw.time, 'sleep'):
            return F()._catalog_detail_page('g1', None)

    JO = '<div id="scopedViewInline">x</div>'

    def test_a_harmadik_probara_megjon(self):
        nema = TimeoutError('The read operation timed out')
        self.assertEqual(self.lap(nema, nema, self.JO), self.JO)
        self.assertLessEqual(sum(self.kapott), 45)

    def test_visszavontnal_nincs_harmadik_keres(self):
        lap = '<span id="thanksNoUpdate_Title">x</span>'
        self.assertEqual(self.lap(lap, lap, self.JO), '')
        self.assertEqual(len(self.kapott), 2)

    def test_tartos_hiba_utan_nem_tudjuk(self):
        self.assertEqual(self.lap(*[urllib.error.URLError('x')] * 3), '')


KIJELZO = r'DISPLAY\AUO5C9C\4&2b9e6141&2&UID8388688'
PNPUTIL = ("Microsoft PnP Utility\n\nAdding driver package:  alienware_x15_x17_r2_panel.Inf\n"
           "Driver package added successfully.\nPublished Name:         oem73.inf\n"
           "Driver package installed on device: DISPLAY\\AUO5C9C\\4&2b9e6141&2&UID0\n"
           "Driver package installed on device: DISPLAY\\AUO5C9C\\4&2b9e6141&2&UID8388688\n\n"
           "Total driver packages:  1\nAdded driver packages:  1\n")
ALAP = {'inf': 'monitor.inf', 'version': '10.0.26100.9818', 'date': '2006-06-21', 'provider': 'Microsoft'}


class _Gep(GuiHwScanMixin):
    target_os_path = None

    def __init__(self):
        self.sorok = []

    def emit(self, ev, data=None):
        self.sorok.append((data or {}).get('log') or '')


class MonitorVerdictTest(unittest.TestCase):
    """A kötés-ellenőrzés két sora ugyanarról az eszközről nem mondhat ellent egymásnak."""

    def ellenoriz(self, kimenet):
        quiet()
        c = _Gep()
        c._get_installed_driver_info = lambda: {KIJELZO.upper(): ALAP}
        pnp = json.dumps([{'PNPDeviceID': KIJELZO, 'ConfigManagerErrorCode': 0, 'HardwareID': [r'MONITOR\AUO5C9C']}])

        def _run(cmd, **k):
            ps = cmd[-1] if isinstance(cmd, list) else cmd
            ki = pnp if 'Win32_PnPEntity' in ps else 'CLEAN' if 'RebootPending' in ps else ''
            return subprocess.CompletedProcess(cmd, 0, ki, '')
        c._run = _run
        drv = {'name': 'Integrated Monitor', 'pnp_id': KIJELZO, 'hwid': r'MONITOR\AUO5C9C',
               'all_hwids': [r'MONITOR\AUO5C9C'], 'installed_inf': 'monitor.inf',
               'bind_seen': hw.installed_on_own_instance(kimenet, KIJELZO)}
        with mock.patch.object(hw.time, 'sleep'):
            c._verify_generic_replacements([(drv, ['oem73.inf'])], 'autofix')
        return '\n'.join(c.sorok), c._generic_not_replaced

    def test_amit_a_pnputil_feltett_arra_nincs_hamis_figyelmeztetes(self):
        ki, nem_csere = self.ellenoriz(PNPUTIL)
        self.assertNotIn('TOVÁBBRA IS', ki)
        self.assertNotIn('más gépre szabott', ki)
        self.assertIn('Integrated Monitor', ki)
        self.assertIn('újraindítás', ki)
        self.assertEqual(len(nem_csere), 1)          # a visszaolvasott állapot marad a verdikt: még nem csere

    def test_amit_nem_vett_at_arra_marad(self):
        ki, _n = self.ellenoriz(PNPUTIL.replace('installed on device', 'is up-to-date on device'))
        self.assertIn('TOVÁBBRA IS', ki)

    def test_a_sajat_peldany_szamit(self):
        self.assertTrue(hw.installed_on_own_instance(PNPUTIL, KIJELZO.upper()))
        self.assertFalse(hw.installed_on_own_instance(PNPUTIL, r'DISPLAY\LGD0690\4&1&0&UID1'))
        self.assertFalse(hw.installed_on_own_instance('', KIJELZO))
        self.assertFalse(hw.installed_on_own_instance(PNPUTIL, ''))


class LiveDriverStateTest(unittest.TestCase):
    """A telepített driver az eszközfából jön: a WMI (`Win32_PnPSignedDriver`) ~100 mp-ig a régi választ
    adja. A terepi naplókban 27-szer nőtt legalább 3-mal az eszközlista két lekérdezés között: 100 mp-en
    belül 7-ből 5-ször a WMI darabszáma nem változott, 100 mp fölött 20-ból egyszer sem maradt a régi."""
    SWC = r'SWC\VID8086&PID0001&SID0001\5&1&0'
    FA = {SWC.upper(): {'version': '2.4.10717.1', 'date': '2024-05-01', 'provider': 'Intel', 'inf': 'oem41.inf'},
          'ROOT\\X\\0000': {'version': '', 'date': '', 'provider': '', 'inf': 'x.inf'}}
    WMI = json.dumps([{'DeviceID': SWC, 'DriverVersion': '10.0.26100.1', 'D': '2006-06-21',
                       'DriverProviderName': 'Microsoft', 'InfName': 'c_swcomponent.inf'}])

    def gep(self, fa):
        quiet()
        c, self.wmi = _Gep(), []

        def _run(cmd, **k):
            self.wmi.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, self.WMI, '')
        c._run = _run
        with mock.patch.object(win32, 'read_installed_drivers', side_effect=fa if callable(fa) else lambda: fa):
            return c._get_installed_driver_info()

    def test_az_eszkozfa_a_forras(self):
        info = self.gep(self.FA)
        self.assertEqual(info[self.SWC.upper()]['inf'], 'oem41.inf')
        self.assertEqual(self.wmi, [])
        self.assertNotIn('ROOT\\X\\0000', info)          # verzió nélkül nincs mihez hasonlítani

    def test_ha_nem_olvashato_vagy_ures_a_wmi_a_tartalek(self):
        def hiba():
            raise OSError('CR=13')
        for fa in (hiba, {}):
            with self.subTest(fa=fa):
                self.assertEqual(self.gep(fa)[self.SWC.upper()]['inf'], 'c_swcomponent.inf')
                self.assertEqual(len(self.wmi), 1)

    def test_a_frissen_kotott_csomag_aktiv(self):
        """A duplikátum-takarítás nem veheti használatlannak azt, amit a WMI még nem lát."""
        quiet()
        run = lambda *a, **k: subprocess.CompletedProcess(a, 0, '[{"InfName":"prnms009.inf"}]', '')
        with mock.patch.object(win32, 'read_installed_drivers', side_effect=lambda: self.FA):
            self.assertEqual(dupdrivers_core.get_active_published_infs(run), {'prnms009.inf', 'oem41.inf', 'x.inf'})
        with mock.patch.object(win32, 'read_installed_drivers', side_effect=OSError('x')):
            self.assertEqual(dupdrivers_core.get_active_published_infs(run), {'prnms009.inf'})

    def test_a_wmi_hibaja_tovabbra_is_nemtudas(self):
        quiet()
        ures = lambda *a, **k: subprocess.CompletedProcess(a, 1, '', '')
        with mock.patch.object(win32, 'read_installed_drivers', side_effect=lambda: self.FA):
            self.assertIsNone(dupdrivers_core.get_active_published_infs(ures))

    def test_a_valodi_olvaso_elo_gepen(self):
        """Csak olvas. Az eszközfa bejárása közös az `enumerate_device_nodes`-szal: ugyanazt a kötést adják."""
        elo = REAL_READ_INSTALLED_DRIVERS()
        fa = {n['id'].upper(): n['inf'] for n in win32.enumerate_device_nodes() if n['present'] and n['inf']}
        self.assertEqual({k: v['inf'] for k, v in elo.items()}, fa)
        self.assertGreater(len(elo), 20)
        for d in elo.values():
            self.assertRegex(d['date'] or '2000-01-01', r'^\d{4}-\d{2}-\d{2}$')


IGPU = r'PCI\VEN_8086&DEV_468B&SUBSYS_0BF71028&REV_0C\3&11583659&0&10'
SETUPAPI = r"""[Device Install Log]
     OS Version = 10.0.26200
>>>  [Device Install (Hardware initiated) - PCI\VEN_10DE&DEV_28E1&SUBSYS_0BF71028&REV_A1\4&1a2b3c4d&0&0008]
>>>  Section start 2026/12/23 15:49:01.100
     dvi: {Select Best Driver} 15:49:01.120
<<<  Section end 2026/12/23 15:49:02.000
<<<  [Exit status: SUCCESS]

>>>  [Device Install (Install Windows Update driver) - pci\ven_8086&dev_468b&subsys_0bf71028]
>>>  Section start 2026/12/23 15:50:45.100
      cmd: "C:\Windows\system32\wuauclt.exe" /RunHandlerComServer
     dvs: INF path: C:\Windows\SoftwareDistribution\Download\Install
     flq:                Copying 'C:\Windows\SoftwareDistribution\Download\Install\igdkmdn64.sys' to 'C:\Windows\System32\DriverStore\Temp'.
!!!  dvs: Failed to import driver package. Error = 0x00000005: Access is denied.
<<<  Section end 2026/12/23 15:50:56.900
<<<  [Exit status: FAILURE(0x00000005)]
"""


class SetupapiEvidenceTest(unittest.TestCase):
    """A Windows Update sikert mondott, az eszköz nem kapta meg: a Windows saját naplója mondja meg, miért."""
    DEV = {'name': 'Intel(R) UHD Graphics', 'pnp_id': IGPU, 'all_hwids': [IGPU.rsplit('\\', 1)[0]]}

    def test_csak_az_eszkoz_szakasza_zaj_nelkul(self):
        ki = wu_core.setupapi_sections_for(SETUPAPI, self.DEV)
        self.assertEqual(len(ki), 1)
        self.assertIn('Install Windows Update driver', ki[0])
        self.assertIn('Access is denied', ki[0])
        self.assertIn('FAILURE(0x00000005)', ki[0])
        self.assertNotIn('Copying', ki[0])

    def test_a_hosszu_szakasz_vagva_de_a_hiba_benne_marad(self):
        hosszu = SETUPAPI.replace('     dvs: INF path', '     dvi: sor\n' * 5000 + '     dvs: INF path')
        ki = wu_core.setupapi_sections_for(hosszu, self.DEV)[0]
        self.assertLess(len(ki), 12000)
        self.assertIn('Access is denied', ki)

    def test_mas_eszkoz_nem_kerul_bele(self):
        self.assertEqual(wu_core.setupapi_sections_for(SETUPAPI, {'pnp_id': r'USB\VID_1234&PID_5678\1'}), [])
        self.assertEqual(wu_core.setupapi_sections_for('', self.DEV), [])
        self.assertEqual(wu_core.setupapi_sections_for(SETUPAPI, {}), [])

    def test_a_lanc_a_naploba_irja_eszkozonkent_egyszer(self):
        quiet()
        c = _Lanc()
        w = {'UpdateID': '0d94', 'Title': 'Intel Corporation - Display - 31.0.101.5382'}
        with mock.patch.object(af, 'wu_ok_not_taken', return_value={'0d94': self.DEV}), \
                mock.patch.object(af, 'log_setupapi_evidence') as naplo:
            for _ in range(2):
                c._autofix_wu_repeat([w], [self.DEV], {'x': {}}, set(), set())
        naplo.assert_called_once()
        self.assertEqual(naplo.call_args[0][0], [self.DEV])

    def test_olvashatatlan_naplo_nem_dob(self):
        quiet()
        with mock.patch.object(wu_core, 'SETUPAPI_DEV_LOG', r'X:\nincs\setupapi.dev.log'):
            wu_core.log_setupapi_evidence([self.DEV])


class _Lanc(af.GuiAutofixMixin, _Gep):
    def _run(self, cmd, **k):
        return subprocess.CompletedProcess(cmd, 0, '', '')


class ProgramOwnedMissingTest(unittest.TestCase):
    """Terep: `dellinstrumentation.inf` (a Dell Core Services tette fel) - „dugd be az eszközt” volt a teendő."""
    DELL = {'original': 'dellinstrumentation.inf', 'provider': 'Dell Technologies', 'version': '2.10.1.0',
            'class': 'DellInstrumentation', 'devices': ['DellInstrumentation Device'],
            'device_ids': [r'ROOT\DELLINSTRUMENTATION\0000'], 'program': 'Dell Core Services', 'state': 'active',
            'ext_devices': []}
    USB = dict(DELL, original='rtwlanu.inf', provider='Realtek', devices=['Realtek USB Wi-Fi'],
               device_ids=[r'USB\VID_0BDA&PID_8179\1'], program=None)

    def jelentes(self, *csomagok):
        quiet()
        c = _Lanc()
        c._health_lost_vendor = []
        c._driver_list_checked = lambda: ([{'published': 'oem0.inf', 'original': 'x.inf', 'provider': 'Intel'}], None)
        c._collect_extension_device_names = lambda cur=None: {}
        with mock.patch.object(af, '_present_devices', return_value=({'PCI\\X': 'pci.inf'}, {'x': {'pci.inf'}})):
            c._emit_missing_packages([dict(p) for p in csomagok])
        return '\n'.join(c.sorok)

    def test_program_csomagjanal_a_programot_nevezi_meg(self):
        t = self.jelentes(self.DELL)
        self.assertIn('dellinstrumentation.inf', t)
        self.assertIn('Dell Core Services', t)
        self.assertNotIn('dugd be', t)

    def test_eszkoz_csomagjanal_marad_a_bedugas(self):
        t = self.jelentes(self.USB)
        self.assertIn('dugd be az eszközt', t)
        self.assertNotIn('Dell Core Services', t)

    def test_vegyesen_mindketto_a_sajat_teendojevel(self):
        t = self.jelentes(self.DELL, self.USB)
        self.assertIn('1 db csomag NEM került vissza', t)
        self.assertLess(t.index('rtwlanu.inf'), t.index('dugd be az eszközt'))
        self.assertIn('Dell Core Services', t)


class NoReloadBeforeRebootTest(unittest.TestCase):
    """Újraindítás előtt 5 mp-cel nem kérünk friss driver-listát: a leállás kilőtte a DISM-et, és a képernyőn
    „A driver-lista lekérdezése nem sikerült” állt (3-szor egy láncban)."""

    def test_a_lanc_megmondja_hogy_ujraindul(self):
        quiet()
        c, ki = _Lanc(), []
        c.emit = lambda ev, data=None: ki.append((ev, data))
        c._autofix_clean_dead_filters = lambda *a: True
        c._chain_timer_leg_end = lambda **k: None
        c._restart_now = lambda *a, **k: True
        with mock.patch.object(af.time, 'sleep'):
            c._reboot_or_cancel('Újraindulás felkészítve...')
        self.assertTrue([d for ev, d in ki if ev == 'task_complete'][0]['reboot'])

    @unittest.skipUnless(shutil.which('node'), 'nincs node a gépen')
    def test_a_felulet_csak_akkor_frissit_ha_nem_indul_ujra(self):
        js = r"""
const h = require('fs').readFileSync(process.argv[1], 'utf8');
const i = h.indexOf("case 'task_complete':"), blokk = h.slice(i, h.indexOf('break;', i) + 6);
const f = new Function('data', 'ki', `let currentTask = 'autofix';
  const onTaskComplete = () => {}, refreshDriversIfStale = t => ki.push(t);
  switch ('task_complete') { ${blokk} }`);
const a = [], b = []; f({task: 'autofix', reboot: true}, a); f({task: 'autofix'}, b);
console.log(JSON.stringify([a, b]));"""
        ut = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'ui.html')
        r = subprocess.run(['node', '-e', js, ut], capture_output=True, encoding='utf-8', timeout=60)
        self.assertEqual(json.loads(r.stdout or 'null'), [[], ['autofix']], r.stderr)


if __name__ == '__main__':
    unittest.main()
