r"""2026-12-23, terep: HP EliteBook 830 G8, Build 473, 1 kattintásos fix. A bemenetek a naplóból.

1. `snapo64.inf` (Sonitude): „⚠️ NEM találtunk pótlást … a Windows beépített driverével működik”, pedig az
   eszközt a Sound Research gyári csomagja hajtotta. A csoport csak gyári csomagon futó eszközt láthatott,
   ami viszont tényleg Windows-driverre esett vissza, arra „dugd be az eszközt” jött.
2. „nincs meg a gépben”: a Smart Sound észlelés-ellenőrzője másik busz alatt, új példánnyal ott volt.
3. Az ujjlenyomat-olvasó (kód 43) a fix előtt is hibás volt, a jelentés ezt nem mondta ki.
4. A Platformfigyelő eszközt a záró kör eltávolította egy 1968-as dátumú chipset-INF miatt, és újraindított.
5. Thunderbolt Control Center: 0x8024001E (a Windows Update szolgáltatás épp leállt), egyetlen próbával.
6. „naprakész” jött olyan alkalmazásra, amelynél a frissítés-keresés el sem indult."""
import subprocess
import unittest
from unittest import mock

from tests.catalog_stub import quiet
from tests.test_clock import _ChainCase
from tests.test_field_1223_dell2 import _Lanc
from app import storeapps_core as sc
from app import wu_core
from app.gui import autofix as af
from app.gui import rebind as rb
from app.gui.storeapps import GuiStoreAppsMixin

APO = r'SWD\DRIVERENUM\{CE55C9E8-5DDF-4346-9C42-6B72AA38EF7C}#SEAPO&6&5957188&0'
APO_NEV = 'Sound Research Audio Effects Component'
SNAPO = {'original': 'snapo64.inf', 'provider': 'Sonitude', 'version': '2.1.2.24', 'class': 'AudioProcessingObject',
         'devices': [APO_NEV], 'device_ids': [APO], 'program': None, 'state': 'active', 'ext_devices': []}
SEAPO = {'published': 'oem62.inf', 'original': 'seapo64.inf', 'provider': 'Sound Research Corp.',
         'version': '2.0.11.38', 'class': 'AudioProcessingObject'}
AOC = {'original': 'aoc.inf', 'provider': 'AOC', 'version': '1.0.0.0', 'class': 'Monitor', 'devices': ['AG276QZD2'],
       'device_ids': [r'DISPLAY\AOCA610\5&1&0&UID4353'], 'program': None, 'state': 'active', 'ext_devices': []}


class MissingPackageFateTest(unittest.TestCase):
    """Mi lett annak a csomagnak az eszközével, ami nem jött vissza: az eszközfa mondja meg."""

    def jelentes(self, csomag, by_id, by_name=None, hiany=None):
        quiet()
        c = _Lanc()
        c._health_lost_vendor = []
        c._autofix_summary_gaps = hiany or []
        c._driver_list_checked = lambda: ([SEAPO], None)
        c._collect_extension_device_names = lambda cur=None: {}
        with mock.patch.object(af, '_present_devices', return_value=(by_id, by_name or {})):
            c._emit_missing_packages([dict(csomag)])
        return '\n'.join(c.sorok)

    def test_mas_gyarto_csomagja_hajtja_nem_figyelmeztetes(self):
        for by_id, by_name in (({APO: 'oem62.inf'}, {}),
                               ({'SWD\\UJ': 'oem62.inf'}, {APO_NEV.lower(): {'oem62.inf'}})):   # új példány, név szerint
            t = self.jelentes(SNAPO, by_id, by_name)
            self.assertNotIn('⚠️', t)
            self.assertNotIn('beépített driverével', t)
            self.assertIn('MÁSIK gyártó', t)
            self.assertIn('seapo64.inf', t)
            self.assertIn('Sound Research Corp.', t)

    def test_windows_driverre_esett_eszkoz_nem_bedugas(self):
        """A csoport eredeti célja (AOC monitor): az eszköz a gépben van, a Windows drivere viszi."""
        t = self.jelentes(AOC, {AOC['device_ids'][0]: 'monitor.inf'})
        self.assertIn('A GÉPBEN VAN', t)
        self.assertIn('monitor.inf', t)
        self.assertNotIn('dugd be', t)

    def test_hianyos_keresesnel_nem_allitja_hogy_nincs_csomag(self):
        by_id = {AOC['device_ids'][0]: 'monitor.inf'}
        self.assertIn('nem adott', self.jelentes(AOC, by_id))
        self.assertNotIn('nem adott', self.jelentes(AOC, by_id, hiany=['a WU-keresés elbukott']))

    def test_kihuzott_eszkoznel_marad_a_bedugas(self):
        t = self.jelentes(AOC, {'PCI\\X': 'pci.inf'}, {'x': {'pci.inf'}})
        self.assertIn('dugd be az eszközt', t)
        self.assertNotIn('A GÉPBEN VAN', t)

    def test_a_nyomtatosor_nem_a_nyomtato(self):
        """A kihúzott nyomtató sora a gépben marad: attól az eszköz még nincs itt."""
        t = self.jelentes(AOC, {}, {'ag276qzd2': {'printqueue.inf'}})
        self.assertIn('dugd be az eszközt', t)

    def test_program_csomagja_a_programe(self):
        t = self.jelentes(dict(AOC, program='Dell Core Services'), {AOC['device_ids'][0]: 'monitor.inf'})
        self.assertIn('Dell Core Services', t)
        self.assertNotIn('A GÉPBEN VAN', t)

    def test_driver_nelkuli_eszkoz(self):
        self.assertIn('nincs drivere', self.jelentes(AOC, {AOC['device_ids'][0]: ''}))

    def test_azonos_nevnel_a_windows_driveres_is_szamit(self):
        """Két azonos nevű eszköz, az egyik Windows-driveren: a hiányt nem hallgatjuk el."""
        t = self.jelentes(SNAPO, {}, {APO_NEV.lower(): {'oem62.inf', 'c_swdevice.inf'}})
        self.assertIn('A GÉPBEN VAN', t)


DV = 'Intel® Smart Sound technológia észlelés ellenőrzés'
DV_REGI = {'id': r'INTELAUDIO\DIF_0000&UIF_0000&CTLR_DEV_A0C8&VEN_8086&DetectionVerification\5&538fb7e&0&DIF_0000&UIF_0000',
           'name': DV}
DV_UJ = {'id': r'{dd8e82ae-334b-49a2-aeae-aeb0fd5c40dd}\DetectionVerification\6&1&0&0', 'present': True, 'problem': 0, 'desc': DV,
         'inf': 'oem18.inf'}
FP = {'id': r'USB\VID_06CB&PID_00F0\b84a4c1a5cd2', 'present': True, 'problem': 43, 'desc':
      'Synaptics FS7605 Touch Fingerprint Sensor with PurePrint(TM)'}


class MovedDeviceTest(unittest.TestCase):
    """Eltűnt példány, de ugyanazon a néven ÚJ, hibátlan példány van: átkerült, nem tűnt el."""

    def test_masik_busz_ala_kerult_eszkoz_megvan(self):
        self.assertEqual(af.broken_since([DV_REGI], [DV_UJ]), ([], []))

    def test_uj_peldany_nelkul_eltunt(self):
        self.assertEqual(af.broken_since([DV_REGI], [FP]), ([DV_REGI], []))
        self.assertEqual(af.broken_since([DV_REGI], [dict(DV_UJ, problem=10)])[0], [DV_REGI])
        self.assertEqual(af.broken_since([DV_REGI], [dict(DV_UJ, present=False)])[0], [DV_REGI])

    def test_egy_uj_peldany_csak_egy_eltunest_magyaraz(self):
        masik = dict(DV_REGI, id=DV_REGI['id'].replace('DIF_0000', 'DIF_0001'))
        self.assertEqual(len(af.broken_since([DV_REGI, masik], [DV_UJ])[0]), 1)

    def test_a_fix_elott_is_meglevo_azonos_nevu_eszkoz_nem_bizonyitek(self):
        """Két egyforma egér: az egyik eltűnt. A másik végig itt volt (hibátlanul vagy hibásan)."""
        a, b = ({'id': 'HID\\VID_1&PID_%d\\1' % i, 'name': 'HID-egér'} for i in (1, 2))
        most = [{'id': b['id'], 'present': True, 'problem': 0, 'desc': 'HID-egér', 'inf': 'oem5.inf'}]
        self.assertEqual(af.broken_since([a, b], most)[0], [a])
        self.assertEqual(af.broken_since([a], most, [dict(b, code=10)])[0], [a])


    def test_a_windows_altalanos_neve_nem_bizonyitek(self):
        """Egy eltűnt „USB beviteli eszköz” helyett megjelent másik ugyanilyen nevű bármi lehet."""
        self.assertEqual(af.broken_since([DV_REGI], [dict(DV_UJ, inf='input.inf')])[0], [DV_REGI])


class FaultyBeforeTest(_ChainCase):
    """Az ujjlenyomat-olvasó a fix előtt is kód 43-mal állt: a záró jelentés mondja ki."""

    def test_pillanatkep(self):
        got = af.faulty_hardware([FP, dict(DV_UJ), dict(FP, present=False), dict(FP, id=r'ROOT\X\0000')])
        self.assertEqual(got, [{'id': FP['id'], 'name': FP['desc'], 'code': 43}])

    def zaro(self, pre):
        c = self.chain(('ok', 0.0))
        dev = {'Name': FP['desc'], 'PNPClass': 'Biometric', 'PNPDeviceID': FP['id'].upper(),
               'HardwareID': [r'USB\VID_06CB&PID_00F0&REV_0000'], 'CompatibleID': [], 'ConfigManagerErrorCode': 43}
        c._query_pnp_devices = lambda *a, **k: [dev]
        for nev in ('_emit_missing_packages', '_emit_catalog_no_bind', '_emit_broken_since', '_emit_driver_health',
                    '_emit_fast_startup_note', '_apply_performance_power_plan'):
            setattr(c, nev, lambda *a, **k: None)
        c._emit_autofix_summary(1, pre_problem=pre)
        return next(s for s in c.text().split('\n') if '(kód 43)' in s)

    def test_kimondja_hogy_elotte_is_hibas_volt(self):
        self.assertIn('a fix ELŐTT is hibás volt', self.zaro([{'id': FP['id'], 'name': FP['desc'], 'code': 43}]))

    def test_amit_nem_tudunk_azt_nem_allitja(self):
        for pre in (None, [], [{'id': r'USB\VID_1&PID_2\3', 'name': 'x', 'code': 43}]):
            self.assertNotIn('ELŐTT is', self.zaro(pre))


PMT = r'PCI\VEN_8086&DEV_9A0D&SUBSYS_880D103C&REV_01\3&11583659&0&50'
TGL_KI = ('Adding driver package:  TigerlakeSystem.inf\nDriver package added successfully. (Already exists in the system)\n'
          'Published Name:         oem4.inf\nDriver package is up-to-date on device: ' + PMT + '\n')
CHIPSET = '[Version]\nSignature="$WINDOWS NT$"\nClass=System\nDriverVer={},10.1.43.5\n'


class PlaceholderChipsetInfTest(unittest.TestCase):
    """Az Intel chipset-INF 1968-as dátuma szándékos: azonos egyezésnél mindig veszít. Ha a pnputil a saját
    példányra ki is mondja, hogy a Windows a meglévőt tartja, az eltávolítás nem hozhat mást."""

    def kor(self, datum='07/18/1968', kimenet=TGL_KI):
        quiet()
        parancsok = []

        class Gep(rb.GuiRebindMixin):
            def emit(self, *a, **k):
                pass

            def _device_on_vendor_driver(self, pnp):
                return False

            def _run(self, cmd, **k):
                parancsok.append(' '.join(cmd))
                return subprocess.CompletedProcess(cmd, 0, kimenet if '/add-driver' in cmd else '', '')
        with mock.patch.object(rb, '_read_text_best_effort', return_value=CHIPSET.format(datum)):
            allapot = Gep()._rebind_device(PMT, r'C:\DS\tigerlakesystem.inf', 'PMT', 'System', 't', verify=False)
        return allapot, any('/remove-device' in p for p in parancsok)

    def test_nem_tavolitja_el(self):
        self.assertEqual(self.kor(), ('kept', False))

    def test_valodi_datumu_csomagnal_marad_az_eltavolitas(self):
        self.assertEqual(self.kor(datum='06/22/2025'), ('removed', True))
        self.assertEqual(self.kor(datum=''), ('removed', True))

    def test_ha_a_pnputil_nem_a_sajat_peldanyt_nevezi_marad_az_eltavolitas(self):
        self.assertEqual(self.kor(kimenet=TGL_KI.replace('&0&50', '&0&51')), ('removed', True))
        self.assertEqual(self.kor(kimenet=''), ('removed', True))

    def test_a_kor_nem_ker_ujrainditast(self):
        quiet()
        sorok = []

        class Gep(rb.GuiRebindMixin):
            _cancel_flag = False
            _run = _get_third_party_drivers = lambda self, *a, **k: [{'original': 'tigerlakesystem.inf'}]
            _get_installed_driver_info = lambda self: {}
            _rebind_boot_chain_ids = lambda self: set()
            _rebind_candidates = lambda self, *a: [({'name': 'PMT', 'pnp_id': PMT, 'pclass': 'System'}, {'inf': 'intelpmt.inf'})]
            _staged_vendor_inf_for = lambda self, *a: (r'C:\DS\t.inf', 'tigerlakesystem.inf')
            _rebind_device = lambda self, *a, **k: 'kept'

            def emit(self, _ev, d):
                sorok.append(d.get('log', ''))
        with mock.patch.object(rb, 'query_pnp_devices', return_value=[]):
            self.assertEqual(Gep()._rebind_sweep('autofix'), (0, [], []))
        self.assertNotIn('❌', '\n'.join(sorok))
        self.assertIn('intelpmt.inf', '\n'.join(sorok))

    def test_a_platformfigyelo_nem_teendo_a_zaro_jelentesben(self):
        self.assertIn('intelpmt.inf', wu_core.HEALTH_REPORT_SKIP_INFS)


TBT = 'AppUp.ThunderboltControlCenter_8j3eq9eme6ctt'
HPA = 'RealtekSemiconductorCorp.HPAudioControl_dt26b99r8h8gj'
CERT_KI = ("Failed when opening source(s); try the 'source reset' command if the problem persists.\n"
           'An unexpected error occurred while executing the command: \n'
           '0x8a15005e : The server certificate did not match any of the expected values.\n')


class StoreRetryTest(unittest.TestCase):
    def szinkron(self, valaszok, fent=None):
        """A valódi telepítő-út, csak a parancsok kimenete csonk. `valaszok`: az AppInstallManager DONE sorai."""
        quiet()
        self.log, self.varas, self.winget = [], [], 0
        valaszok, allapot = list(valaszok), {HPA.lower(): '2.54.396.0'} if fent is None else dict(fent)

        def run(cmd, **k):
            if 'winget' in cmd[0].lower():
                self.winget += 1
                return subprocess.CompletedProcess(cmd, 0x8A15005E, CERT_KI, '')
            sor = valaszok.pop(0)
            if 'Completed' in sor:
                allapot[TBT.lower()] = '1.0.37.0'
            return subprocess.CompletedProcess(cmd, 0, sor, '')
        req = {p.lower(): {'pfn': p, 'min_version': '', 'infs': ['oem27.inf']} for p in (TBT, HPA)}
        ids = {TBT: ('9N6F0JV38PH1', 'Thunderbolt Control Center'), HPA: ('9N77PW08DT9S', 'HP Audio Control')}
        with mock.patch.object(sc, 'collect_required_store_apps', return_value=req), \
                mock.patch.object(sc, 'installed_store_apps', side_effect=lambda r: dict(allapot)), \
                mock.patch.object(sc, 'lookup_store_product', side_effect=lambda p, f: ids[p]), \
                mock.patch('shutil.which', return_value=r'C:\winget.exe'), \
                mock.patch.object(sc.time, 'sleep', side_effect=self.varas.append):
            self.rep = sc.sync_driver_store_apps(run, self.log.append, ['oem27.inf'], None)
        self.maradt = valaszok
        return self.rep

    def test_leallo_szolgaltatasnal_ujraprobal(self):
        rep = self.szinkron(['DONE|Error|0x8024001E', 'DONE|Error|0x8024001E', 'DONE|Completed|0x00000000'])
        self.assertEqual([e['pfn'] for e in rep['installed']], [TBT])
        self.assertEqual(rep['failed'], [])
        self.assertEqual(sum(self.varas), 15 + 30)

    def test_nem_probalkozik_orokke(self):
        rep = self.szinkron(['DONE|Error|0x8024001E'] * 20)
        self.assertEqual([e['pfn'] for e in rep['failed']], [TBT])
        self.assertLessEqual(sum(self.varas), 120)

    def test_vegleges_hibara_nem_var(self):
        self.szinkron(['DONE|Error|0x803FB005'])
        self.assertEqual(self.varas, [])

    def test_a_nem_hasznalhato_wingetet_nem_kerdezi_ujra(self):
        self.szinkron(['DONE|Completed|0x00000000'])
        self.assertEqual(self.winget, 1)

    def test_nem_mondja_naprakesznek_amit_nem_ellenorzott(self):
        self.szinkron(['DONE|Completed|0x00000000'])
        sor = [s for s in self.log if 'HP Audio Control' in s][-1]
        self.assertIn('fent van (2.54.396.0)', sor)
        self.assertNotIn('naprakész', sor)


class SecondTryAfterScanTest(unittest.TestCase):
    """A Store teljes frissítés-keresése után (ez az App Installert is frissíti) a kimaradt még egyszer sorra kerül."""

    def zaras(self, elso, masodik, update_all=True):
        quiet()
        hivasok, sorok = [], []

        class Gep(GuiStoreAppsMixin):
            target_os_path = None
            _run = None
            _driver_infs_for_store_apps = lambda self, *a: {'oem27.inf'}
            _store_present_hwids = lambda self, **k: []

            def emit(self, _ev, d):
                sorok.append(d.get('log', ''))

        def szinkron(*a, only=None, **k):
            hivasok.append(only)
            return dict(elso if len(hivasok) == 1 else masodik)
        with mock.patch.object(sc, 'sync_driver_store_apps', side_effect=szinkron), \
                mock.patch.object(sc, 'run_store_update_scan', return_value=('ok', 'RV=0')):
            rep = Gep()._sync_driver_store_apps('autofix', update_all=update_all)
        return rep, hivasok, '\n'.join(sorok)

    @staticmethod
    def rep(ok=(), installed=(), failed=(), ok_szoveg='fail: Error 0x8024001E'):
        def e(p, r):
            return {'pfn': p, 'title': p.split('.')[1].split('_')[0], 'result': r, 'method_result': ok_szoveg, 'product_id': '9N'}
        d = {'ok': [e(p, 'naprakesz') for p in ok], 'installed': [e(p, 'telepitve') for p in installed],
             'failed': [e(p, 'hiba') for p in failed], 'unverified': False}
        d['required'] = d['ok'] + d['installed'] + d['failed']
        return d

    def test_masodik_probara_felmegy(self):
        rep, hivasok, _t = self.zaras(self.rep(ok=[HPA], failed=[TBT]), self.rep(installed=[TBT]))
        self.assertEqual(hivasok, [None, {TBT.lower()}])
        self.assertEqual(sc.report_gap(rep), '')
        self.assertEqual((len(rep['ok']), len(rep['installed']), len(rep['required'])), (1, 1, 2))

    def test_ha_masodszorra_sem_megy_a_hiany_megmarad(self):
        rep, _h, _t = self.zaras(self.rep(ok=[HPA], failed=[TBT]), self.rep(failed=[TBT]))
        self.assertIn('ThunderboltControlCenter', sc.report_gap(rep))
        self.assertEqual(len(rep['ok']), 1)

    def test_nincs_masodik_probat_ha_nincs_mire(self):
        self.assertEqual(len(self.zaras(self.rep(ok=[HPA]), None)[1]), 1)
        self.assertEqual(len(self.zaras(self.rep(failed=[TBT], ok_szoveg='fail: Error 0x803FB005'), None)[1]), 1)
        self.assertEqual(len(self.zaras(self.rep(failed=[TBT]), None, update_all=False)[1]), 1)


if __name__ == '__main__':
    unittest.main()
