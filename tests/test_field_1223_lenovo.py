"""Lenovo 20Q1, Build 468 (2026-12-23): a hibátlannak látszó fix naplójának átnézése.

A gép rendben volt, a napló viszont ezeket mutatta:
1. a WU két kiegészítő (Extension) csomagját minden körben kihagytuk, mert a dátumukat a Wi-Fi ALAP-
   driveréhez mértük (`prosetextension.inf` 2018, `netwtw08.inf` 2025) - a kiegészítő nem cseréli le azt;
2. „a Wi-Fi kártya ÚJABB drivert kapott”: ugyanaz a csomag jött vissza más oemNN számon;
3. „Microsoft Input Configuration Device … gyári driver jobb lenne”: ez a Windows saját, helyes drivere;
4. egy régi program driver nélküli virtuális eszköze (`ROOT\\SYSTEM\\0001`) hibakódosként a végén;
5. az intelligenskártya-szűrő típusneve (`ScFilter`) 300 idegen katalógus-sort hozott, ~90 mp-ért;
6. a „NEM került vissza” listán olyan csomag is, amit a fix előtt sem használt semmi, és egy vissza nem
   jött kiegészítő „LECSERÉLŐDÖTT”-ként.

Ugyanaz a gép, Build 470 (a javítások utáni futás):
7. a WU egy csomaghoz csak EGY azonosítót mutat a több közül, és nem mindig ugyanazt: ha az épp egy másik
   gép (régi, nem jelenlévő) eszközéé, az ajánlat némán kiesett;
8. a Wi-Fi driver újraépült, de ugyanazt az oemNN számot kapta, és a záró sor „MEGMARADT”-ot írt;
9. az újrakötés tételes listát ígért olyan eszközökről, amelyek a Windows saját driverén a helyükön vannak."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401
from tests.catalog_stub import quiet
from tests.test_chain_1222 import _RealScan, _ScanCase
from tests.test_clock import _ChainCase, _LastLeg
from app import devclean_core, driverusage_core, wu_core
from app.common import CommandResult
from app.gui import autofix as af

WIFI_PNP = r'PCI\VEN_8086&DEV_9DF0&SUBSYS_00308086&REV_30\3&11583659&0&A3'
WIFI = {'id': r'PCI\VEN_8086&DEV_9DF0&SUBSYS_00308086&REV_30', 'pnp_id': WIFI_PNP, 'err_code': 0,
        'name': 'Intel(R) Wireless-AC 9560 160MHz #3',
        'all_hwids': [r'PCI\VEN_8086&DEV_9DF0&SUBSYS_00308086&REV_30', r'PCI\VEN_8086&DEV_9DF0&SUBSYS_00308086']}
WIFI_INST = {'version': '23.110.0.5', 'date': '2025-01-02', 'provider': 'Intel', 'inf': 'oem0.inf'}
WU_PROSET = {'UpdateID': 'p1', 'Title': 'Intel Corporation - Extension - 11/20/2018 12:00:00 AM - 20.110.0.0',
             'DriverModel': 'Intel(R) PROSet/Wireless WiFi Software Extension', 'DriverClass': 'Extension',
             'HardwareID': r'pci\ven_8086&dev_9df0&subsys_00308086', 'DriverProvider': 'Intel Corporation',
             'DriverVerDate': '2018-11-20'}
GPU_PNP = r'PCI\VEN_8086&DEV_3EA0&SUBSYS_228617AA&REV_00\3&11583659&0&10'
GPU = {'id': r'PCI\VEN_8086&DEV_3EA0&SUBSYS_228617AA&REV_00', 'pnp_id': GPU_PNP, 'err_code': 0,
       'name': 'Intel(R) UHD Graphics 620', 'all_hwids': [r'PCI\VEN_8086&DEV_3EA0&SUBSYS_228617AA&REV_00',
                                                          r'PCI\VEN_8086&DEV_3EA0&SUBSYS_228617AA']}
GPU_INST = {'version': '30.0.101.1692', 'date': '2022-04-03', 'provider': 'Intel Corporation', 'inf': 'oem28.inf'}


def _igd(ver, date, uid):
    return {'UpdateID': uid, 'Title': f'Intel Corporation - Extension - {ver}', 'DriverVerDate': date,
            'DriverModel': 'Intel(R) UHD Graphics 620', 'DriverClass': 'Extension',
            'HardwareID': r'pci\ven_8086&dev_3ea0&subsys_228617aa', 'DriverProvider': 'Intel Corporation'}


def _ext_inf(ver, date, model='Intel(R) UHD Graphics 620', hwid=r'PCI\VEN_8086&DEV_3EA0&SUBSYS_228617AA',
             provider='Intel Corporation', cls='Extension'):
    """Egy kiegészítő INF a Windows INF-mappájából (a szerkezet az `iigd_ext.inf`-é)."""
    return f'''[Version]
Signature="$WINDOWS NT$"
Class={cls}
ClassGuid={{e2f84ce7-8efa-411c-aa69-97454ca4cb57}}
Provider=%PROV%
ExtensionId={{8ef7ce5e-1b1a-4ec5-ae7a-3a1ae4b8d2a5}}
DriverVer={date},{ver}
[Manufacturer]
%PROV%=Models,NTamd64.10.0
[Models.NTamd64.10.0]
%DEV%=Inst,{hwid}
[Strings]
PROV="{provider}"
DEV="{model}"
'''


class ExtensionIsNotADowngradeTest(unittest.TestCase):
    """A kiegészítő INF az alap-driver MELLÉ töltődik be: az alap-driver dátuma és verziója nem mérce."""

    def setUp(self):
        quiet()
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _write(self, name, text):
        with open(os.path.join(self.dir, name), 'w', encoding='utf-16') as f:
            f.write(text)

    def _filt(self, wu, dev, inst):
        m = {'uid': wu['UpdateID'], 'title': wu['Title'], 'device': dev}
        return wu_core._filter_wu_downgrades([m], {wu['UpdateID']: wu}, {dev['pnp_id'].upper(): inst},
                                             wu_core.installed_extensions(self.dir))

    def test_a_wifi_kiegeszitoje_felmegy(self):
        kept, skipped = self._filt(WU_PROSET, WIFI, WIFI_INST)
        self.assertEqual([m['uid'] for m in kept], ['p1'], skipped)

    def test_azonos_verzioszamu_kiegeszito_nem_mar_telepitve(self):
        # Az Intel grafikus alap-driver és a kiegészítője ugyanazt a verziót viseli: nem ugyanaz a csomag.
        kept, skipped = self._filt(_igd('30.0.101.1692', '2022-04-03', 'e1'), GPU, GPU_INST)
        self.assertEqual([m['uid'] for m in kept], ['e1'], skipped)

    def test_az_alap_driver_vedelme_valtozatlan(self):
        base = dict(WU_PROSET, DriverClass='Networking', Title='Intel - Net - 20.70.0.5', UpdateID='b1')
        kept, skipped = self._filt(base, WIFI, WIFI_INST)
        self.assertEqual((kept, len(skipped)), ([], 1))

    def test_a_kiegeszito_regi_kiadasai_nem_jonnek_vissza_koronkent(self):
        # A WU a csomag teljes történetét ajánlja (terep: 7-14 régi iigd_ext minden körben). Ha az újabb
        # már fent van, a régi hatástalan lenne, körönként eggyel nyújtaná a láncot.
        self._write('oem44.inf', _ext_inf('31.0.101.2137', '02/27/2025'))
        kept, skipped = self._filt(_igd('30.0.101.1692', '2022-04-03', 'e1'), GPU, GPU_INST)
        self.assertEqual(kept, [])
        self.assertIn('31.0.101.2137', skipped[0]['reason'])
        self.assertIn('oem44.inf', skipped[0]['reason'])
        # hibakódos eszközön is: a kiegészítő régebbi kiadása a hibán nem segít
        self.assertEqual(self._filt(_igd('30.0.101.1692', '2022-04-03', 'e1'), dict(GPU, err_code=43), GPU_INST)[0], [])

    def test_ujabb_kiegeszito_frissit(self):
        self._write('oem44.inf', _ext_inf('30.0.101.1692', '04/03/2022'))
        kept, _s = self._filt(_igd('31.0.101.2137', '2025-02-27', 'e2'), GPU, GPU_INST)
        self.assertEqual([m['uid'] for m in kept], ['e2'])

    def test_masik_kiegeszito_nem_takar_el(self):
        # Ugyanaz a gyártó, újabb dátum - de más eszközé, más nevű, illetve nem is kiegészítő.
        self._write('oem1.inf', _ext_inf('31.0.101.2137', '02/27/2025', hwid=r'PCI\VEN_8086&DEV_9DC8'))
        self._write('oem2.inf', _ext_inf('31.0.101.2137', '02/27/2025', model='Intel(R) Graphics Control Extension'))
        self._write('oem3.inf', _ext_inf('31.0.101.2137', '02/27/2025', cls='Display').replace(
            '{e2f84ce7-8efa-411c-aa69-97454ca4cb57}', '{4d36e968-e325-11ce-bfc1-08002be10318}'))
        self._write('oem4.inf', _ext_inf('31.0.101.2137', '02/27/2025', provider='Realtek Semiconductor Corp.'))
        kept, skipped = self._filt(_igd('30.0.101.1692', '2022-04-03', 'e1'), GPU, GPU_INST)
        self.assertEqual([m['uid'] for m in kept], ['e1'], skipped)

    def test_egyforma_kiadasu_testver_nem_esik_ki(self):
        # Három Realtek-kiegészítő azonos verzióval és dátummal (Lenovo 20Q1: oem53/55/57): a WU szerint
        # hiányzó csomagot nem mondjuk telepítettnek egy testvére alapján (a hurkot a `wu_ok_uids` zárja).
        self._write('oem44.inf', _ext_inf('30.0.101.1692', '04/03/2022'))
        self.assertEqual(len(self._filt(_igd('30.0.101.1692', '2022-04-03', 'e1'), GPU, GPU_INST)[0]), 1)

    def test_olvashatatlan_inf_mappa_nem_zar_ki(self):
        self.assertEqual(wu_core.installed_extensions(os.path.join(self.dir, 'nincs')), [])
        self.assertEqual(len(self._filt(WU_PROSET, WIFI, WIFI_INST)[0]), 1)

    def test_a_lanc_es_a_kezi_szken_is_atadja_a_kiegeszitoket(self):
        import inspect
        from app.gui.hwscan import GuiHwScanMixin
        self.assertIn('installed_extensions(', inspect.getsource(af.GuiAutofixMixin._scan_and_install_wu_sync))
        src = inspect.getsource(GuiHwScanMixin.start_hw_scan)
        self.assertIn('installed_extensions(', src)
        self.assertIn('wu_is_older_than_installed(', src)

    def test_a_kezi_szken_regebbi_jelzese(self):
        inst = {WIFI_PNP.upper(): WIFI_INST}
        self.assertFalse(wu_core.wu_is_older_than_installed(WU_PROSET['Title'], WU_PROSET, WIFI, inst[WIFI_PNP.upper()], []))
        base = dict(WU_PROSET, DriverClass='Networking', Title='Intel - Net - 20.70.0.5')
        self.assertTrue(wu_core.wu_is_older_than_installed(base['Title'], base, WIFI, WIFI_INST, []))
        self.assertFalse(wu_core.wu_is_older_than_installed(base['Title'], base, dict(WIFI, err_code=10), WIFI_INST, []))
        self._write('oem44.inf', _ext_inf('31.0.101.2137', '02/27/2025'))
        old = _igd('30.0.101.1692', '2022-04-03', 'e1')
        self.assertTrue(wu_core.wu_is_older_than_installed(old['Title'], old, GPU, GPU_INST,
                                                           wu_core.installed_extensions(self.dir)))


class ExtensionHistoryInChainTest(_ScanCase):
    """A valódi WU-kör: az új kiegészítő felmegy, a WU által utána ajánlott régi kiadásai nem - akkor sem, ha az
    INF-mappából nem ismerjük fel őket (nem mért feltevés, hogy az INF-ben ugyanaz az eszköznév áll)."""

    def test_csak_a_legujabb_megy_fel(self):
        raw = {'Name': GPU['name'], 'PNPClass': 'Display', 'PNPDeviceID': GPU_PNP, 'ConfigManagerErrorCode': 0,
               'HardwareID': GPU['all_hwids'], 'CompatibleID': []}
        history = [_igd('31.0.101.2137', '2025-02-27', 'e3'), _igd('30.0.101.1692', '2022-04-03', 'e2'),
                   _igd('27.20.100.9126', '2020-12-23', 'e1')]
        done = []

        def outcome(title):
            done.append(title)
            return [f'OK: {title}']
        for _leg in range(2):                       # a tudás az újraindítás után is megvan
            c = self.chain(('ok', 0.0), cls=_RealScan)
            c.pnp, c.inst, c.outcome, c.wu = [raw], {GPU_PNP.upper(): GPU_INST}, outcome, history
            with mock.patch.object(af, 'installed_extensions', return_value=[]):
                self.leg(c)
        self.assertEqual(done, ['Intel Corporation - Extension - 31.0.101.2137'])


class WifiClosingLineTest(_ChainCase):
    OLD = [{'published': 'oem44.inf', 'original': 'netwtw08.inf', 'provider': 'Intel', 'version': '23.110.0.5'}]

    def _swap(self, present, inf='oem0.inf'):
        c = self.chain(('ok', 0.0))
        c._autofix_stats_set('wifi_old_driver', self.OLD)
        c._get_third_party_drivers = lambda: present
        c._check_internet = lambda: True
        with mock.patch.object(af, 'detect_wifi_state', return_value={'inf': inf, 'wifi': True}), \
                mock.patch.object(af.dupdrivers_core, 'get_active_published_infs', return_value={inf}):
            c._replace_old_wifi_driver()
        c.emitted.clear()
        c._emit_wifi_closing('autofix')
        return c

    def test_ujraepites_utan_ugyanaz_a_driver_nem_ujabb(self):
        # A valódi eset: oem44 netwtw08 -> oem0 netwtw08, ugyanaz a verzió; az oem44 közben az iigd_ext.inf-é.
        c = self._swap([{'published': 'oem0.inf', 'original': 'netwtw08.inf', 'version': '23.110.0.5'},
                        {'published': 'oem44.inf', 'original': 'iigd_ext.inf', 'version': '31.0.101.2137'}])
        t = c.text()
        self.assertNotIn('ÚJABB', t)
        self.assertNotIn('DriverStore-ban maradt', t)
        self.assertIn('újraépült', t)
        self.assertIn('23.110.0.5', t)
        self.assertEqual([x for x in c.cmds if 'delete-driver' in x], [])

    def test_masnak_adott_szam_a_regi_csomag_eltunt(self):
        c = self._swap([{'published': 'oem0.inf', 'original': 'netwtw10.inf', 'version': '24.10.0.4'},
                        {'published': 'oem44.inf', 'original': 'iigd_ext.inf', 'version': '31.0.101.2137'}])
        self.assertIn('ÚJABB', c.text())
        self.assertNotIn('DriverStore-ban maradt', c.text())

    def test_valodi_csere_es_megmaradt_driver_valtozatlan(self):
        c = self._swap([dict(self.OLD[0])], inf='oem44.inf')
        self.assertIn('MEGMARADT', c.text())
        c = self._swap([dict(self.OLD[0]), {'published': 'oem0.inf', 'original': 'netwtw10.inf', 'version': '24.10.0.4'}])
        self.assertEqual(len([x for x in c.cmds if 'delete-driver oem44.inf' in x]), 1)
        self.assertIn('ÚJABB', c.text())


    def _rebuilt_then_swap(self, present, ok=True, inf='oem44.inf'):
        c = self.chain(('ok', 0.0))
        c._autofix_stats_set('wifi_old_driver', self.OLD)
        c._autofix_rebuild_wifi = True
        c._get_third_party_drivers = lambda: present
        c._check_internet = lambda: True
        c._wait_for_internet = lambda *a, **k: True
        with mock.patch.object(af, 'rebuild_wifi_driver', return_value=(ok, 'teszt')), \
                mock.patch.object(af, 'restore_wlan_profiles', return_value=True), \
                mock.patch.object(af, 'detect_wifi_state', return_value={'inf': inf, 'wifi': True}), \
                mock.patch.object(af.dupdrivers_core, 'get_active_published_infs', return_value={inf}):
            c._rebuild_wifi_driver_step(self.OLD)
            c._replace_old_wifi_driver()
        c.emitted.clear()
        c._emit_wifi_closing('autofix')
        return c.text()

    def test_ujraepites_ugyanazon_a_szamon_sem_megmaradt(self):
        # A Build 470 futása: oem0 -> oem0, az újraépítés 13:54:47-13:55:05 között bizonyítottan lefutott.
        t = self._rebuilt_then_swap([dict(self.OLD[0])])
        self.assertIn('újraépült', t)
        self.assertIn('23.110.0.5', t)
        self.assertNotIn('MEGMARADT', t)
        self.assertNotIn('kábelre', t)

    def test_bukott_ujraepites_utan_nem_mondjuk_ujraepultnek(self):
        t = self._rebuilt_then_swap([dict(self.OLD[0])], ok=False)
        self.assertIn('MEGMARADT', t)
        self.assertNotIn('újraépült', t)

    def test_uj_driver_a_regi_szamon_nem_megmaradt(self):
        # A régi száma az ÚJ Wi-Fi csomagé lett: ez csere.
        for uj in ({'original': 'netwtw10.inf', 'version': '24.10.0.4'}, {'original': 'netwtw08.inf', 'version': '24.10.0.4'}):
            with self.subTest(uj):
                c = self._swap([dict(uj, published='oem44.inf')], inf='oem44.inf')
                self.assertNotIn('MEGMARADT', c.text())
                self.assertIn('ÚJABB', c.text())


class RebindTextTest(unittest.TestCase):
    """„N eszköz fut Windows-alapdriveren … tételesen szerepelnek”: a záró jelentés nem sorolta fel őket, mert ezeken
    a Windows drivere a helyes (PS/2 billentyűzet, USB-elosztó, TPM)."""

    def _sweep(self, task):
        quiet()
        from app.gui import rebind as rb

        class R(rb.GuiRebindMixin):
            _cancel_flag = False

            def __init__(self):
                self.lines = []

            def emit(self, ch, data=None):
                self.lines.append(str((data or {}).get('log') or ''))

            def _run(self, *a, **k):
                return CommandResult(0, '', '')

            def _get_installed_driver_info(self):
                return {}

            def _get_third_party_drivers(self, problems=None):
                return [{'original': 'x.inf', 'published': 'oem1.inf'}]

            def _rebind_boot_chain_ids(self):
                return set()

            def _rebind_candidates(self, *a):
                return [({'name': 'Összetett USB-eszköz', 'pnp_id': 'USB\\VID_1&PID_2\\3'},
                         {'inf': 'usb.inf', 'provider': 'Microsoft'})]

            def _staged_vendor_inf_for(self, *a):
                return None, None
        r = R()
        with mock.patch.object(rb, 'query_pnp_devices', return_value=[]):
            self.assertEqual(r._rebind_sweep(task), (0, [], []))
        return '\n'.join(r.lines)

    def test_nem_iger_listat_es_gyari_drivert(self):
        for task in ('autofix', 'rebind'):
            t = self._sweep(task)
            self.assertIn('1 eszköz fut Windows-alapdriveren', t)
            self.assertNotIn('tételesen', t)
            self.assertNotIn('pótolható', t)
        self.assertNotIn('záró jelentés', self._sweep('rebind'))      # a kézi gombnak nincs záró jelentése


# A WUA nyers ajánlata (terep: ugyanaz az UpdateID egyik körben 9d84, a másikban 9dbc, a harmadikban 9dbf).
CHIPSET = {'UpdateID': 'c1', 'Title': 'INTEL - System - 7/18/1968 12:00:00 AM - 10.1.15.4', 'DriverClass': 'OtherHardware',
           'DriverModel': 'Intel(R) PCI Express Root Port #5 - 9DBC', 'DriverProvider': 'INTEL', 'DriverVerDate': '1968-07-18',
           'HardwareID': r'pci\ven_8086&dev_a154',
           'HardwareIDs': [r'pci\ven_8086&dev_a154', r'pci\ven_8086&dev_9dbc']}
PORT = {'id': r'PCI\VEN_8086&DEV_9DBC&SUBSYS_228617AA&REV_F0', 'pnp_id': r'PCI\VEN_8086&DEV_9DBC&SUBSYS_228617AA&REV_F0\3&1&0&E8',
        'name': 'PCI Express Root Port', 'err_code': 0,
        'all_hwids': [r'PCI\VEN_8086&DEV_9DBC&SUBSYS_228617AA&REV_F0', r'PCI\VEN_8086&DEV_9DBC']}


class EveryIdOfTheOfferCountsTest(_ScanCase):
    """A WUA `DriverHardwareID`-je a csomag EGYIK illő eszköze (jelen nem lévő is lehet), a teljes lista a
    `WindowsDriverUpdateEntries`-ben van."""

    def test_masik_gep_eszkoze_mogott_is_megtalaljuk(self):
        m = wu_core._match_wu_updates_to_devices([CHIPSET], [PORT])
        self.assertEqual([x['uid'] for x in m], ['c1'])
        self.assertIs(m[0]['device'], PORT)

    def test_idegen_csomag_tovabbra_is_kiesik(self):
        idegen = dict(CHIPSET, HardwareIDs=[r'pci\ven_8086&dev_a154', r'pci\ven_8086&dev_a112'])
        self.assertEqual(wu_core._match_wu_updates_to_devices([idegen], [PORT]), [])

    def test_regi_alak_lista_nelkul(self):
        regi = {k: v for k, v in CHIPSET.items() if k != 'HardwareIDs'}
        self.assertEqual(wu_core._match_wu_updates_to_devices([regi], [PORT]), [])
        self.assertEqual(len(wu_core._match_wu_updates_to_devices([dict(regi, HardwareID=r'pci\ven_8086&dev_9dbc')], [PORT])), 1)
        self.assertEqual(len(wu_core._match_wu_updates_to_devices([dict(CHIPSET, HardwareIDs=None)], [PORT])), 0)

    def test_a_csaladbol_akkor_is_csak_a_legujabb(self):
        # Ugyanannak a drivernek két kiadása, más-más „fő” azonosítóval: ez egy család.
        uj = dict(CHIPSET, UpdateID='c2', Title='INTEL - System - 10.1.45.9', DriverVerDate='2021-01-01',
                  HardwareID=r'pci\ven_8086&dev_9dbc')
        by = {'c1': CHIPSET, 'c2': uj}
        kept, skipped = wu_core._filter_wu_older_duplicates(
            wu_core._match_wu_updates_to_devices([CHIPSET, uj], [PORT]), by)
        self.assertEqual(([m['uid'] for m in kept], len(skipped)), (['c2'], 1))

    def test_a_kiegeszito_ujabb_kiadasa_csak_az_adott_eszkozon_szamit(self):
        # A fent lévő újabb kiadás csak a másik eszközre szól: ennek az eszköznek attól még kell a sajátja.
        ext = dict(CHIPSET, DriverClass='Extension', DriverModel='Intel(R) X Extension')
        fent = [{'inf': 'oem9.inf', 'provider': 'INTEL', 'descriptions': ['Intel(R) X Extension'], 'version': '11.0.0.1',
                 'date': '2024-01-01', 'hwids': [r'PCI\VEN_8086&DEV_A154']}]
        self.assertIsNone(wu_core._newer_installed_extension(ext['Title'], ext, PORT, fent))
        fent[0]['hwids'] = [r'PCI\VEN_8086&DEV_9DBC']
        self.assertIsNotNone(wu_core._newer_installed_extension(ext['Title'], ext, PORT, fent))

    def test_a_kereso_minden_bejegyzest_beker(self):
        from app.gui import hwscan
        cmds = []

        class H(hwscan.GuiHwScanMixin):
            def emit(self, *a, **k):
                pass

            def _run(self, cmd, **k):
                cmds.append(cmd[-1])
                return CommandResult(0, '[]', 'WUENTRIES_ERR|teszt')
        quiet()
        h = H()
        self.assertEqual(h._search_wu_api_inner(), [])            # a figyelmeztető sor nem keresési hiba
        self.assertIn('WindowsDriverUpdateEntries', cmds[0])
        self.assertIn('HardwareIDs', cmds[0])


class InputConfigurationDeviceTest(unittest.TestCase):
    def test_nem_teendo(self):
        dev = {'id': r'HID\VEN_ETD&DEV_0000&COL05', 'pnp_id': r'HID\ETDMINIPTP&COL05\8&1&0&0004', 'pclass': 'HIDClass',
               'name': 'Microsoft Input Configuration Device'}
        inst = {'inf': 'mtconfig.inf', 'version': '10.0.19041.1', 'provider': 'Microsoft'}
        self.assertFalse(af.GuiAutofixMixin._health_report_worth_listing(dev, inst, set()))
        self.assertFalse(wu_core.no_source_is_actionable({'inbox_now': True, 'hwid': dev['id'],
                                                          'installed_inf': 'mtconfig.inf'}))


VIGEM = {'id': r'ROOT\SYSTEM\0001', 'present': True, 'problem': 28, 'inf': None, 'cls': 'System', 'friendly': None,
         'desc': 'Virtual Gamepad Emulation Bus', 'hwids': [r'Nefarius\ViGEmBus\Gen1']}
FN_OK = {'id': r'ROOT\SYSTEM\0002', 'present': True, 'problem': 0, 'inf': 'oem16.inf', 'cls': 'System',
         'desc': 'Fn and function keys'}
VID_HW = {'id': r'USB\VID_1532&PID_00B9\1', 'present': True, 'problem': 28, 'inf': None, 'cls': None, 'desc': 'Razer'}
ROOT_10 = {'id': r'ROOT\NET\0000', 'present': True, 'problem': 10, 'inf': 'oem9.inf', 'cls': 'Net', 'desc': 'TAP'}
GHOST = dict(VIGEM, id=r'ROOT\SYSTEM\0009', present=False)


class LeftoverVirtualDeviceTest(_ChainCase):
    """Driver nélküli virtuális eszköz: a programja hozta létre, a drivere már nincs meg, a WU és a katalógus nem
    ismeri. Egy szűz Windowson nincs ilyen (ugyanaz a döntés, mint a tiszta lapé, 2026-12-16)."""

    def _remove(self, nodes, after, rc=0):
        cmds, log = [], []

        def run(cmd, **k):
            cmds.append(cmd)
            return CommandResult(rc, 'Device removed successfully.', '')
        out = devclean_core.remove_driverless_virtual(run, nodes, lambda: after, log=log.append)
        return out, cmds, '\n'.join(log)

    def test_csak_a_driver_nelkuli_virtualis_megy(self):
        out, cmds, log = self._remove([VIGEM, FN_OK, VID_HW, ROOT_10, GHOST], [FN_OK, VID_HW, ROOT_10])
        self.assertEqual(cmds, [['pnputil', '/remove-device', VIGEM['id']]])
        self.assertEqual(out['removed'], ['Virtual Gamepad Emulation Bus'])
        self.assertIn('Virtual Gamepad Emulation Bus', log)

    def test_a_verdikt_a_visszaolvasas(self):
        out, _c, log = self._remove([VIGEM], [VIGEM])
        self.assertEqual((out['removed'], len(out['failed'])), ([], 1))
        self.assertIn('⚠️', log)

    def test_nincs_mit_eltavolitani(self):
        out, cmds, log = self._remove([FN_OK, VID_HW], [])
        self.assertEqual((cmds, log), ([], ''))

    def _settle(self, gaps):
        c = self.chain(('ok', 0.0), cls=_LastLeg, resume_mode=True)
        c.gaps = gaps
        with mock.patch('app.win32.enumerate_device_nodes', side_effect=[[VIGEM, FN_OK], [FN_OK]] + [[FN_OK]] * 20):
            c.run_autofix()
        self.assertEqual(len(c.reboots), 1)
        return [x for x in c.cmds if '/remove-device' in x]

    def test_a_lanc_a_teljes_kereses_utan_teszi(self):
        self.assertEqual(self._settle([]), [f"pnputil /remove-device {VIGEM['id']}"])

    def test_hianyos_kereses_utan_nem(self):
        # Amíg egy forrás nem válaszolt, nem tudjuk, hogy nincs hozzá driver (3. elv).
        self.assertEqual(self._settle(['a katalógus nem válaszolt']), [])


class WindowsTypeNameIsNotAKeyTest(unittest.TestCase):
    def test_a_windows_sajat_tipusnevei(self):
        self.assertEqual(wu_core.catalog_query_key(r'{892EDE5E-BE49-443c-A0B3-005D74F2D69C}\ScFilter'), '')
        self.assertEqual(wu_core.catalog_query_key(r'{5d624f94-8850-40c3-a3fa-a4fd2080baf3}\vwifimp_wfd'), '')

    def test_a_gyartoi_nev_tovabbra_is(self):
        self.assertEqual(wu_core.catalog_query_key(r'{DEA5AE2A-D1FD-438A-A091-CBD484788436}\ISH_MINIPORT'), 'ISH_MINIPORT')


CUR = [{'published': 'oem0.inf', 'original': 'netwtw08.inf', 'provider': 'Intel', 'class': 'net', 'version': '23.110.0.5'},
       {'published': 'oem44.inf', 'original': 'iigd_ext.inf', 'provider': 'Intel Corporation', 'class': 'Extension',
        'version': '31.0.101.2137'}]
PROSET_PKG = {'original': 'prosetextension.inf', 'provider': 'Intel Corporation', 'version': '20.110.0.0', 'class': 'Extension',
              'devices': [], 'device_ids': [], 'program': None, 'state': 'active', 'ext_devices': ['Intel(R) Wireless-AC 9560 160MHz #3']}
GLPCI = {'original': 'glpcisd.inf', 'provider': 'Genesys Logic', 'version': '1.1.17.0', 'class': 'MTD', 'devices': [],
         'device_ids': [], 'program': 'lenovo', 'state': 'program', 'ext_devices': []}
WIREGUARD = {'original': 'wireguard.inf', 'provider': 'WireGuard LLC', 'version': '0.10.0.0', 'class': 'Net', 'devices': [],
             'device_ids': [], 'program': None, 'state': 'idle', 'ext_devices': []}
VIGEM_PKG = {'original': 'vigembus.inf', 'provider': 'Nefarius Software Solutions e.U.', 'version': '1.17.333.0', 'class': 'System',
             'devices': ['Nefarius Virtual Gamepad Emulation Bus'], 'device_ids': [r'ROOT\SYSTEM\0001'], 'program': None,
             'state': 'active', 'ext_devices': []}


class MissingPackagesTextTest(_ChainCase):
    def _report(self, pre, ext_now=None):
        c = self.chain(('ok', 0.0))
        c._driver_list_checked = lambda: (CUR, None)
        c._health_lost_vendor = []
        c._collect_present_device_names = lambda cur=None: {}
        c._collect_extension_device_names = lambda cur=None: ext_now
        with mock.patch.object(af, '_present_devices', return_value=({WIFI_PNP.upper()}, {WIFI['name'].lower()})):
            c._emit_missing_packages([dict(p) for p in pre])
        return c.text()

    def test_amit_a_fix_elott_sem_hasznalt_semmi_nem_figyelmeztetes(self):
        t = self._report([GLPCI, WIREGUARD, VIGEM_PKG])
        warn, info = t.split('NEM került vissza a fix után', 1)[1].split('a fix előtt sem használta', 1)
        self.assertIn('vigembus.inf', warn)
        self.assertNotIn('wireguard.inf', warn)
        self.assertIn('wireguard.inf', info)
        self.assertIn('glpcisd.inf', info)
        self.assertIn('1 db csomag NEM került vissza', t)

    def test_csak_nem_hasznalt_csomagnal_nincs_figyelmeztetes(self):
        t = self._report([GLPCI, WIREGUARD])
        self.assertNotIn('⚠️', t)
        self.assertIn('wireguard.inf', t)

    def test_regi_lanc_allapot_nelkul_marad_a_figyelmeztetes(self):
        old = {k: v for k, v in WIREGUARD.items() if k not in ('state', 'ext_devices')}
        self.assertIn('1 db csomag NEM került vissza', self._report([old]))

    def test_a_vissza_nem_jott_kiegeszito_nem_lecserelodott(self):
        # Az Intel grafika kiegészítője nem a Wi-Fi-é: attól, hogy a gyártó azonos, a PROSet nincs lecserélve.
        t = self._report([PROSET_PKG], ext_now={'oem44.inf': ['Intel(R) UHD Graphics 620']})
        self.assertNotIn('LECSERÉLŐDÖTT', t)
        self.assertIn('prosetextension.inf', t)
        self.assertIn('Intel(R) Wireless-AC 9560 160MHz #3', t)

    def test_ugyanazon_eszkoz_masik_kiegeszitoje_csere(self):
        t = self._report([PROSET_PKG], ext_now={'oem44.inf': ['Intel(R) Wireless-AC 9560 160MHz #3']})
        self.assertIn('1 csomag LECSERÉLŐDÖTT', t)

    def test_nem_eldontheto_marad_a_regi_szoveg(self):
        self.assertIn('1 csomag LECSERÉLŐDÖTT', self._report([PROSET_PKG], ext_now=None))

    def test_a_hasznalat_felderites_megnevezi_a_kiegeszito_eszkozet(self):
        nodes = [{'id': WIFI_PNP, 'present': True, 'friendly': WIFI['name'], 'hwids': WIFI['all_hwids'], 'inf': 'oem0.inf'}]
        facts = {'oem4.inf': driverusage_core.parse_inf_facts(_ext_inf(
            '20.110.0.0', '11/20/2018', model=WU_PROSET['DriverModel'], hwid=r'PCI\VEN_8086&DEV_9DF0&SUBSYS_00308086'))}
        out = driverusage_core.build_usage({'devices': [], 'services': [], 'filters': [], 'printers': [], 'nodes': nodes}, facts)
        self.assertEqual(out['oem4.inf']['ext_devices'], [WIFI['name']])


class SearchTimeoutTest(unittest.TestCase):
    def test_a_mert_leghosszabb_sikeres_kereses_felett(self):
        # 185,4 mp: ennyi volt a Lenovo első, SIKERES keresése (127 ajánlat); a 200-as korlátnál egy bukás
        # teljes WU-reset + plusz kör lett volna.
        from app.gui.hwscan import WU_SEARCH_TIMEOUT
        self.assertGreaterEqual(WU_SEARCH_TIMEOUT, 185.4 * 1.5)


if __name__ == '__main__':
    unittest.main()
