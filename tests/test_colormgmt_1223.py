"""Kijelző & Színkezelés: a nézet teljes átnézése (2026-12-23, a felhasználó kérésére).

A bemenet a fejlesztői gépen mért adat (AOC AG276QZD2, Win11 26200), ahol volt ilyen:
- `ICMProfile`: a lista UTOLSÓ eleme az alapértelmezett profil (a modern API-val mérve);
- bekapcsolt ACM: aci9=0x7, aci2=0xD7, mód=1; SDR: aci9=0x1, aci2=0x51, mód=0;
- EDID: a CTA-blokk a harmadik blokk elé kerül (0x02, 0x70), a monitor.inf a Windows általános drivere.

Semmi nem nyúl a valódi registryhez, kijelzőhöz, feladathoz vagy a Program Fileshoz."""
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401
from tests.catalog_stub import quiet
from tests.fake_winreg import FakeWinreg
from tests.test_colormgmt import _formula, _icc_with_vcgt
from app import colormgmt_core as cm, display_core as dc, win32 as w32
from app.cli import menu
from app.common import CMD_TIMEOUT_RETURNCODE, CommandResult
from app.gui import display as gd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUID = '{4d36e96e-e325-11ce-bfc1-08002be10318}'
ASSOC = 'HKCU\\' + cm._ICM_ASSOC + '\\' + GUID
CLASS = 'HKLM\\SYSTEM\\CurrentControlSet\\Control\\Class\\' + GUID


def disp(inst='0004', **k):
    d = {'index': 0, 'name': 'AOC', 'gdi_name': '\\\\.\\DISPLAY1', 'monitor_device_id': f'MONITOR\\AOCA610\\{GUID}\\{inst}',
         'adapter_low': 1, 'adapter_high': 0, 'target_id': 5, 'hdr': {'enabled': False, 'wcg_enabled': False}}
    d.update(k)
    return d


class Base(unittest.TestCase):
    def setUp(self):
        quiet()
        self.dir = tempfile.mkdtemp(prefix='dv_szin_')
        self.addCleanup(shutil.rmtree, self.dir, True)

    def patch(self, obj, name, *a, **k):
        p = mock.patch.object(obj, name, *a, **k)
        self.addCleanup(p.stop)
        return p.start()

    def registry(self, tree=None):
        reg = FakeWinreg(tree)
        self.patch(cm, 'winreg', reg)
        self.patch(dc, 'winreg', reg)
        return reg


# ---------------------------------------------------------------- monitor-felderítés

class FakeUser32:
    """Két monitor EGY adapteren (tükrözött mód), az első a listában nem az, amelyik az út célja."""
    MON = [('Általános PnP monitor', f'MONITOR\\DELA0C1\\{GUID}\\0001', '\\\\?\\DISPLAY#DELA0C1#5&1&0&UID1#{e6f07b5f}'),
           ('Általános PnP monitor', f'MONITOR\\AOCA610\\{GUID}\\0004', '\\\\?\\DISPLAY#AOCA610#5&1&0&UID2#{e6f07b5f}')]

    def EnumDisplayDevicesW(self, dev, i, ref, flags):
        d = ref._obj
        if dev is None:
            if i:
                return 0
            d.DeviceName, d.DeviceString, d.StateFlags = '\\\\.\\DISPLAY1', 'NVIDIA GeForce RTX 5070', 5
            return 1
        if i >= len(self.MON):
            return 0
        d.DeviceString, d.DeviceID, d.StateFlags = self.MON[i][0], self.MON[i][2 if flags & 1 else 1], 3
        return 1


class EnumerateTest(Base):
    def enumerate(self, friendly=('', ''), tech=(5, 5), edids=None, inf='monitor.inf'):
        self.registry({CLASS + '\\0001': {'InfPath': inf}, CLASS + '\\0004': {'InfPath': 'oem12.inf'}})
        self.patch(dc, '_user32', FakeUser32())
        paths = []
        for n in (0, 1):
            p = w32._DISPLAYCONFIG_PATH_INFO()
            p.targetInfo.id = n
            paths.append(p)
        self.patch(dc, '_query_display_paths', return_value=(paths, []))

        def info(o, typ, _a, target):
            if typ == w32.DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME:
                o.viewGdiDeviceName = '\\\\.\\DISPLAY1'
            elif typ == w32.DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME:
                o.monitorFriendlyDeviceName, o.outputTechnology = friendly[target], tech[target]
                o.monitorDevicePath = FakeUser32.MON[target][2].upper()
            else:
                return 1
            return 0
        self.patch(dc, '_device_info', side_effect=info)
        self.patch(dc, 'read_gamma_ramp', return_value=None)
        self.patch(dc, 'collect_edids', return_value=edids or {})
        return dc.enumerate_displays()

    def test_tukrozott_kijelzok_sajat_monitor_peldanyt_kapnak(self):
        a, b = self.enumerate()
        self.assertEqual((a['monitor_device_id'][-4:], b['monitor_device_id'][-4:]), ('0001', '0004'))

    def test_a_magyar_windows_altalanos_drivere_nem_gyari(self):
        a, b = self.enumerate()
        self.assertEqual((a['generic_monitor'], b['generic_monitor']), (True, False))
        self.assertTrue(dc.is_generic_monitor(None, 'Általános PnP monitor'))
        self.assertTrue(dc.is_generic_monitor(None, 'Generic PnP Monitor'))
        self.assertIsNone(dc.is_generic_monitor(None, 'Dell U2415'))       # INF nélkül nem állítjuk, hogy gyári

    def test_a_laptop_kijelzoje_nem_a_videokartya_nevet_kapja(self):
        a, b = self.enumerate(tech=(0x80000000, 5), edids={'AOCA610\\5&1&0&UID2': {'name': 'AG276QZD2', 'bytes': 128}})
        self.assertEqual((a['name'], b['name']), ('Beépített kijelző', 'AG276QZD2'))
        a, b = self.enumerate(friendly=('DELL P2414H', ''))
        self.assertEqual((a['name'], b['name']), ('DELL P2414H', 'Kijelző (DISPLAY1)'))


class QueryPathsTest(Base):
    def test_kozben_valtozo_kijelzoszam_ujraprobal(self):
        u = mock.MagicMock()
        u.GetDisplayConfigBufferSizes.return_value = 0
        u.QueryDisplayConfig.side_effect = [122, 0]
        self.patch(dc, '_user32', u)
        dc._query_display_paths()
        self.assertEqual((u.GetDisplayConfigBufferSizes.call_count, u.QueryDisplayConfig.call_count), (2, 2))


class HdrStateTest(Base):
    def state(self, aci9, aci2=None, mode=0):
        def info(o, typ, *_a):
            if typ == w32.DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO:
                o.value = aci9
                return 0
            if aci2 is None:
                return 87
            o.value, o.activeColorMode = aci2, mode
            return 0
        self.patch(dc, '_device_info', side_effect=info)
        return dc.read_hdr_state(None, 1)

    def test_regi_windows_acm_nem_hdr(self):
        s = self.state(0x7)
        self.assertEqual((s['enabled'], s['wcg_enabled'], s['wcg_supported']), (False, True, False))

    def test_regi_windows_hdr(self):
        s = self.state(0x3)
        self.assertEqual((s['enabled'], s['wcg_enabled']), (True, False))

    def test_uj_windows_mert_ertekei(self):
        s = self.state(0x7, 0xD7, 1)
        self.assertEqual((s['enabled'], s['wcg_enabled']), (False, True))


def edid(cta=b'', dtd=None, chroma=True):
    raw = bytearray(128)
    raw[23] = 120
    if chroma:
        raw[25:35] = bytes([0xEE, 0x91, 0xAF, 0x4D, 0x3D, 0xB6, 0x24, 0x0E, 0x50, 0x54])
    if cta:
        b = bytearray(128)
        b[0], b[1], b[2] = 2, 3, dtd if dtd is not None else 4 + len(cta)
        b[4:4 + len(cta)] = cta
        raw += b
    return raw


HDR_BLOCK = bytes([0xE6, 0x06, 0x07, 0x01])           # + csúcs, átlag, minimum


class EdidTest(Base):
    def test_a_nulla_nincs_megadva_nem_50_nit(self):
        lum = dc._edid_luminance(edid(HDR_BLOCK + bytes([0, 0, 0])))
        self.assertEqual((lum['peak_nits'], lum['frame_avg_nits'], lum['min_nits']), (None, None, None))
        lum = dc._edid_luminance(edid(HDR_BLOCK + bytes([139, 75, 2])))
        self.assertEqual((lum['peak_nits'], lum['frame_avg_nits']), (1015, 254))

    def test_a_cta_blokk_nem_az_elso_kiterjesztes(self):
        raw = edid()
        raw += bytes([0x70]) + bytes(127) + edid(HDR_BLOCK + bytes([139, 75, 2]))[128:]
        self.assertEqual(dc._edid_luminance(raw)['peak_nits'], 1015)

    def test_adatblokk_nelkuli_cta(self):
        """d=4: a 4. bájttól már időzítés-leírók jönnek, nem adatblokk."""
        self.assertIsNone(dc._edid_luminance(edid(HDR_BLOCK + bytes([139, 75, 2]), dtd=4)))

    def test_ures_szinpontok(self):
        self.assertIsNone(dc._edid_chromaticity(edid(chroma=False)))
        self.assertIsNotNone(dc._edid_chromaticity(edid()))

    def test_kis_es_nagybetu(self):
        e = {'AOCA610\\5&ecd234d&4&UID28933': {'bytes': 384, 'instance': 'jo'}, 'AOCA610\\x': {'bytes': 512, 'instance': 'rossz'}}
        self.assertEqual(dc.match_edid('\\\\?\\DISPLAY#aoca610#5&ECD234D&4&uid28933#{g}', e)['instance'], 'jo')


class GammaReadTest(Base):
    def test_masik_monitor_gammajat_nem_mutatja(self):
        w = mock.MagicMock()
        w.gdi32.CreateDCW.return_value = 0
        w.user32.GetDC.return_value = 7
        with mock.patch('ctypes.windll', w, create=True):
            self.assertIsNone(dc.read_gamma_ramp('\\\\.\\DISPLAY2'))
        w.gdi32.GetDeviceGammaRamp.assert_not_called()


class InstallProfileTest(Base):
    def test_ugyanolyan_nevu_mas_tartalmu_profil(self):
        src, col = os.path.join(self.dir, 'src'), os.path.join(self.dir, 'color')
        for d, data in ((src, b'uj'), (col, b'regi')):
            os.makedirs(d)
            with open(os.path.join(d, 'dell.icm'), 'wb') as f:
                f.write(data)
        self.patch(dc, 'color_directory', return_value=col)
        self.patch(dc, '_mscms').InstallColorProfileW.return_value = 1
        ok, msg = dc.install_profile(os.path.join(src, 'dell.icm'))
        self.assertFalse(ok)
        self.assertIn('ugyanilyen nevű', msg)
        shutil.copy(os.path.join(src, 'dell.icm'), col)
        self.assertEqual(dc.install_profile(os.path.join(src, 'dell.icm')), (True, 'dell.icm'))


class RepairRegisteredTest(Base):
    def test_a_windows_alapbejegyzese_visszakerul(self):
        self.patch(dc, 'color_directory', return_value=self.dir)
        key = 'HKLM\\' + dc._ICM_REGISTERED
        reg = self.registry({key: {'rip': 'nincs.gmmp', 'sajat': 'nincs2.icm'}})
        removed, errors = dc.repair_registered_profiles(cm.REGISTERED_DEFAULTS)
        self.assertEqual((len(removed), errors), (2, []))
        self.assertEqual((reg.get(key, 'rip'), reg.get(key, 'sajat')), ('Photo.gmmp', None))


# ---------------------------------------------------------------- profilok

class ProfileBase(Base):
    def setUp(self):
        super().setUp()
        self.reg = self.registry()
        self.gamma = []
        self.patch(dc, 'color_directory', return_value=self.dir)
        self.patch(dc, 'calibration_management', return_value=1)
        self.patch(cm, 'set_gamma', side_effect=lambda g, ramp, why='': (self.gamma.append(ramp == cm._linear_ramp()) or (True, '')))
        self.removed_api = []

        def add(_scope, name, _luid, _sid, _default, hdr):
            self.assoc(name, hdr)
            return 0

        def remove(_scope, name, _luid, _sid, hdr):
            self.removed_api.append((name, bool(hdr)))
            return 0
        self.patch(cm, '_API_ADD', side_effect=add)
        self.patch(cm, '_API_REMOVE', side_effect=remove)
        self.win = {}                 # a Windows válasza: subtype -> profil
        self.patch(cm, '_API_DEFAULT', mock.Mock())
        self.patch(cm, '_get_default', side_effect=lambda d, sub: self.win.get(sub))

    def assoc(self, name, hdr=False, inst='0004'):
        v = 'ICMProfileAC' if hdr else 'ICMProfile'
        k = self.reg.CreateKeyEx('HKCU', f'{cm._ICM_ASSOC}\\{GUID}\\{inst}')
        cur = [p for p in (self.reg.get(f'{ASSOC}\\{inst}', v) or []) if p != name]
        self.reg.SetValueEx(k, v, 0, 7, cur + [name])
        self.reg.SetValueEx(k, 'UsePerUserProfiles', 0, 4, 1)

    def file(self, name, data=None):
        with open(os.path.join(self.dir, name), 'wb') as f:
            f.write(data if data is not None else _icc_with_vcgt(_formula(2.2)))

    def sdr_list(self, inst='0004'):
        return self.reg.get(f'{ASSOC}\\{inst}', 'ICMProfile')


class ActivateTest(ProfileBase):
    def test_a_lista_utolso_eleme_az_aktiv(self):
        """Mérve: az API az új alapértelmezettet a lista VÉGÉRE teszi; a tartalék-út az elejére írta."""
        self.patch(cm, '_API_ADD', None)
        self.patch(cm, '_API_DEFAULT', None)
        self.assoc('regi.icm')
        self.file('uj.icm')
        r = cm.activate_profile(disp(), 'uj.icm')
        self.assertEqual(self.sdr_list(), ['regi.icm', 'uj.icm'])
        self.assertTrue(r['ok'])
        self.assertEqual(cm.display_profiles(disp())['active_sdr'], 'uj.icm')

    def test_a_windows_mast_mutat_az_bukas(self):
        self.win[cm.CPST_SDR] = 'masik.icm'
        self.file('uj.icm')
        r = cm.activate_profile(disp(), 'uj.icm')
        self.assertFalse(r['ok'])
        self.assertIn('masik.icm', r['error'])

    def test_a_windows_nem_valaszol_az_nem_igazolt(self):
        self.file('uj.icm')
        r = cm.activate_profile(disp(), 'uj.icm')
        self.assertEqual((r['ok'], r['verified']), (True, False))

    def test_acm_alatt_a_windows_nincs_profil_valasza_nem_tenyallitas(self):
        """A Microsoft leírása: bekapcsolt Advanced Color mellett a lekérdezés „nincs profil”-t ad."""
        self.assoc('p.icm')
        d = disp(hdr={'enabled': False, 'wcg_enabled': True})
        self.assertEqual(cm.display_profiles(d)['active_sdr'], 'p.icm')
        self.assertIsNone(cm.display_profiles(disp())['active_sdr'])

    def test_hdr_modban_nem_tolt_sdr_gorbet(self):
        self.win[cm.CPST_SDR] = 'uj.icm'
        self.file('uj.icm')
        r = cm.activate_profile(disp(hdr={'enabled': True}), 'uj.icm')
        self.assertEqual((r['ok'], self.gamma), (True, []))
        self.assertIn('HDR', r['gamma'])
        cm.activate_profile(disp(), 'uj.icm')
        self.assertEqual(self.gamma, [False])

    def test_a_windows_kalibralojanak_profilja(self):
        """MS00 tag (dccw): nincs VCGT, de VAN kalibráció - a Windows saját betöltője tölti be."""
        self.win[cm.CPST_SDR] = 'CalibratedDisplayProfile-0.icc'
        self.file('CalibratedDisplayProfile-0.icc', _icc_with_vcgt(_formula(2.2)).replace(b'vcgt', b'MS00'))
        run = mock.Mock(return_value=CommandResult(0, '', ''))
        self.patch(dc, 'read_gamma_ramp', return_value={'linear': False, 'max_deviation': 9000})
        r = cm.activate_profile(disp(), 'CalibratedDisplayProfile-0.icc', run=run)
        self.assertIn(cm.CALIB_LOADER_TASK, run.call_args[0][0])
        self.assertNotIn('nincs gamma-görbéje', r['gamma'])
        self.assertTrue(r['gamma_ok'])


class GammaAfterHdrTest(ProfileBase):
    def test_be_es_kikapcsolas(self):
        self.win[cm.CPST_SDR] = 'p.icm'
        self.file('p.icm')
        self.patch(dc, 'read_gamma_ramp', return_value={'linear': False, 'max_deviation': 9000})
        cm.gamma_after_hdr(disp(), True)
        self.assertEqual(self.gamma, [True])
        cm.gamma_after_hdr(disp(), False)
        self.assertEqual(self.gamma, [True, False])

    def test_profil_nelkul_nem_nyul_a_gammahoz(self):
        self.assertIsNone(cm.gamma_after_hdr(disp(), True))
        self.assertIsNone(cm.gamma_after_hdr(disp(), False))
        self.assertEqual(self.gamma, [])


class RemoveTest(ProfileBase):
    def test_levetel_gamma_hibaja_latszik(self):
        self.assoc('p.icm')
        self.patch(cm, 'set_gamma', return_value=(False, 'felülírta'))
        r = cm.clear_slot(disp())
        self.assertEqual((r['ok'], r['gamma_ok'], r['gamma']), (True, False, 'felülírta'))

    def test_levetel_maradek_tarsitas_bukas(self):
        self.assoc('p.icm')
        self.reg.readonly.add((f'{ASSOC}\\0004'.lower(), 'icmprofile'))
        r = cm.clear_slot(disp())
        self.assertFalse(r['ok'])
        self.assertIn('p.icm', r['error'])

    def test_osszes_tarsitas_az_elo_kijelzorol_api_val(self):
        """Csak a registryből törölve a képen a régi profil a következő bejelentkezésig megmaradna."""
        self.assoc('s.icm')
        self.assoc('h.icm', True)
        cm.remove_all_associations('teszt', [disp()])
        self.assertEqual(sorted(set(self.removed_api)), [('h.icm', True), ('s.icm', False)])
        self.assertEqual(cm.all_associations(), [])


class DeleteProfileTest(ProfileBase):
    def setUp(self):
        super().setUp()
        m = self.patch(cm, '_mscms')
        m.UninstallColorProfileW.side_effect = lambda _m, f, _d: os.remove(os.path.join(self.dir, f)) or 1
        self.patch(cm, 'is_windows_file', return_value=False)

    def test_az_aktiv_profil_gorbeje_is_lekerul(self):
        self.assoc('p.icm')
        self.file('p.icm')
        self.assertEqual(cm.delete_profile('p.icm', [disp()]), (True, ''))
        self.assertIn(('p.icm', False), self.removed_api)
        self.assertEqual(self.gamma, [True])

    def test_nem_hasznalt_profilnal_a_gamma_marad(self):
        self.assoc('masik.icm')
        self.file('p.icm')
        cm.delete_profile('p.icm', [disp()])
        self.assertEqual(self.gamma, [])

    def test_a_regisztracio_sem_mutat_a_torolt_fajlra(self):
        self.file('p.icm')
        k = self.reg.CreateKeyEx('HKCU', cm._ICM_REGISTERED)
        self.reg.SetValueEx(k, 'sRGB', 0, 1, 'P.icm')
        k = self.reg.CreateKeyEx('HKLM', cm._ICM_REGISTERED)
        self.reg.SetValueEx(k, 'rip', 0, 1, 'p.icm')
        cm.delete_profile('p.icm')
        self.assertIsNone(self.reg.get('HKCU\\' + cm._ICM_REGISTERED, 'sRGB'))
        self.assertEqual(self.reg.get('HKLM\\' + cm._ICM_REGISTERED, 'rip'), 'Photo.gmmp')

    def test_mappan_kivuli_utvonal(self):
        out = os.path.join(self.dir, 'color')
        os.makedirs(out)
        self.patch(dc, 'color_directory', return_value=out)
        self.file('fontos.icm')
        self.assertFalse(cm.delete_profile('..\\fontos.icm')[0])
        self.assertFalse(cm.delete_profile('')[0])
        self.assertTrue(os.path.exists(os.path.join(self.dir, 'fontos.icm')))


# ---------------------------------------------------------------- zárak

class GuardTest(Base):
    def setUp(self):
        super().setUp()
        self.data, self.pf = os.path.join(self.dir, 'adat'), os.path.join(self.dir, 'Program Files', 'DriverVarazslo')
        os.makedirs(self.data)
        self.patch(cm, '_app_data_dir', return_value=self.data)
        self.patch(cm, '_guard_dir', return_value=self.pf)
        self.task = None                 # a „feladat”: (exe, args)
        self.rc = None

    def run_(self, cmd, **_k):
        if cmd[0] == 'powershell':
            exe, args = cm.guard_action(cm.guard_script_path(self.g))
            self.assertIn(args, cmd[-1])
            self.task = (exe, args)
            return CommandResult(0, 'REG:system', '')
        if self.rc is not None:
            return CommandResult(self.rc, '', '')
        if '/delete' in cmd:
            self.task = None
        if self.task is None:
            return CommandResult(1, '', 'ERROR')
        xml = '<Exec><Command>{}</Command><Arguments>{}</Arguments></Exec>'.format(self.task[0], self.task[1].replace('"', '&quot;'))
        return CommandResult(0, xml, '')

    def install(self, g):
        self.g = g
        ok, msg = cm.install_guard(self.run_, g)
        self.assertTrue(ok, msg)
        with open(cm.guard_script_path(g), encoding='utf-8-sig') as f:
            return f.read()

    def test_a_szkript_vedett_mappaba_kerul(self):
        """A SYSTEM-feladat szkriptje nem lehet olyan mappában, amit egy sima felhasználó átírhat."""
        old = os.path.join(self.data, 'profile_guard.ps1')
        open(old, 'w').close()
        txt = self.install(cm.PROFILE_GUARD)
        self.assertTrue(cm.guard_script_path(cm.PROFILE_GUARD).startswith(self.pf))
        self.assertIn(os.path.join(self.pf, 'profile_guard.log'), txt)       # a SYSTEM naplója is ott
        self.assertFalse(os.path.exists(old))
        self.assertIn(os.path.join(self.data, 'color_guard.log'), self.install(cm.ACM_GUARD))

    def test_valodi_utvonal(self):
        with mock.patch.dict(os.environ, {'ProgramW6432': 'C:\\Program Files'}):
            self.assertEqual(tests.REAL_GUARD_DIR(), 'C:\\Program Files\\DriverVarazslo')

    def test_eltavolitas_nem_hagy_mappat(self):
        self.install(cm.PROFILE_GUARD)
        with open(cm.guard_log_path(cm.PROFILE_GUARD), 'w') as f:
            f.write('2026-12-23 kesz')
        self.assertTrue(cm.remove_guard(self.run_, cm.PROFILE_GUARD))
        self.assertFalse(os.path.exists(self.pf))

    def test_a_masik_zar_mappaja_marad(self):
        self.install(cm.PROFILE_GUARD)
        self.install(cm.ACM_GUARD)
        cm.remove_guard(self.run_, cm.PROFILE_GUARD)
        self.assertTrue(os.path.exists(cm.guard_script_path(cm.ACM_GUARD)))

    def test_frissites(self):
        g = cm.PROFILE_GUARD
        self.install(g)
        self.assertFalse(cm.refresh_guard(self.run_, g))                       # ép
        with open(cm.guard_script_path(g), 'w') as f:
            f.write('regi valtozat')
        self.assertTrue(cm.refresh_guard(self.run_, g))
        self.task = cm.guard_action(os.path.join(self.data, 'profile_guard.ps1'))   # régi mappára mutató feladat
        self.assertTrue(cm.refresh_guard(self.run_, g))
        self.assertIn(self.pf, self.task[1])

    def test_nem_eldontheto_allapot(self):
        self.rc = CMD_TIMEOUT_RETURNCODE
        self.assertIsNone(cm.guard_installed(self.run_, cm.ACM_GUARD))
        self.assertFalse(cm.remove_guard(self.run_, cm.ACM_GUARD))
        self.rc = 1
        self.assertIs(cm.guard_installed(self.run_, cm.ACM_GUARD), False)

    def test_entra_felhasznalo_is(self):
        rx = re.search(r"PSChildName -match '([^']+)'", cm.PROFILE_GUARD_PS).group(1)
        for sid, want in (('S-1-5-21-1-2-3-1001', True), ('S-1-12-1-111-222-333-444', True), ('S-1-5-18', False),
                          ('S-1-5-21-1-2-3-1001_Classes', False), ('S-1-12-1-111-222-333-444_Classes', False), ('.DEFAULT', False)):
            self.assertEqual(bool(re.match(rx, sid)), want, sid)


class EnforceAcmTest(Base):
    def test_a_bukas_is_visszajon(self):
        self.patch(dc, 'find_display_target', return_value=(object(), 5))
        self.patch(dc, 'set_acm', side_effect=[(True, {}), (False, {})])
        on = {'enabled': False, 'wcg_enabled': True, 'wcg_supported': True}
        self.assertEqual(cm.enforce_acm_off([disp(name='A', hdr=on), disp(name='B', hdr=on), disp(name='C')], 't'), (['A'], ['B']))


# ---------------------------------------------------------------- gyári visszaállítás

class FactoryResetTest(ProfileBase):
    def reset(self, displays, run=None, keep=()):
        for name, val in (('factory_reset_plan', {'files': [], 'printer_files': [], 'calibration': 1, 'acm_guard': False,
                                                  'profile_guard': False}), ('_registered_changes', []), ('_datastore_changes', [])):
            if name not in keep:
                self.patch(cm, name, return_value=val)
        self.patch(dc, 'set_calibration_management', return_value=(True, 1))
        self.patch(dc, 'read_hdr_state', return_value={'enabled': False, 'wcg_enabled': False})
        return cm.factory_reset(run or (lambda *a, **k: CommandResult(0, '', '')), displays)

    def test_eltunt_kijelzo_nem_mar_alapallapotban(self):
        self.patch(dc, 'find_display_target', return_value=(None, None))
        r = self.reset([disp(hdr={'enabled': True})])
        self.assertTrue(any('AOC' in e and 'HDR' in e for e in r['errors']), r)
        self.assertFalse(any('már alapállapotban' in d for d in r['done']), r)

    def test_nincs_kijelzo(self):
        self.assertTrue(any('kijelző' in e for e in self.reset([])['errors']))

    def test_a_mar_kikapcsolt_szinszuro_nem_eredmeny(self):
        self.patch(dc, 'find_display_target', return_value=(object(), 5))
        k = self.reg.CreateKeyEx('HKCU', cm._COLOR_FILTER_KEY)
        self.reg.SetValueEx(k, 'Active', 0, 4, 0)
        self.assertNotIn('Színszűrők', ' '.join(self.reset([disp()])['done']))
        self.reg.SetValueEx(k, 'Active', 0, 4, 1)
        self.assertIn('Színszűrők: kikapcsolva', self.reset([disp()])['done'])
        self.assertEqual(self.reg.get('HKCU\\' + cm._COLOR_FILTER_KEY, 'Active'), 0)

    def test_sajat_beallitas_jelzo_is_torlodik(self):
        """UsePerUserProfiles=1: a felhasználó saját (üres) listája érvényes - egy friss Windowson nincs ilyen érték."""
        self.patch(dc, 'find_display_target', return_value=(object(), 5))
        self.assoc('p.icm')
        self.assertEqual(cm.per_user_flags(), [f'{GUID}\\0004'])
        self.assertEqual(self.reset([disp()])['errors'], [])
        self.assertEqual(cm.per_user_flags(), [])

    def test_nem_lekerdezheto_zar_nem_marad_ki_neman(self):
        """None = nem tudni, van-e zár: a kihagyása után a következő bejelentkezés mindent visszatiltana."""
        self.patch(dc, 'find_display_target', return_value=(object(), 5))
        self.patch(cm, 'factory_reset_plan', return_value={'files': [], 'printer_files': [], 'calibration': 1,
                                                           'acm_guard': None, 'profile_guard': False})
        rem = self.patch(cm, 'remove_guard', return_value=False)
        r = self.reset([disp()], keep=('factory_reset_plan',))
        rem.assert_called_once()
        self.assertTrue(any(cm.ACM_GUARD['label'] in e for e in r['errors']), r)

    def test_a_windows_gamma_betoltoje_nem_engedelyezheto(self):
        self.patch(dc, 'find_display_target', return_value=(object(), 5))
        r = self.reset([disp()], run=lambda *a, **k: CommandResult(1, '', 'ERROR: Access is denied.'))
        self.assertTrue(any('gamma-betöltő' in e for e in r['errors']), r)


# ---------------------------------------------------------------- a nézet műveletei

class Gui(gd.GuiDisplayMixin):
    def __init__(self):
        self.out = []

    def emit(self, ev, data):
        self.out.append((ev, data))

    def _run(self, *a, **k):
        return CommandResult(0, '', '')

    def _display_action(self, _name, fn):
        fn()

    def toasts(self):
        return ' | '.join(d['message'] for e, d in self.out if e == 'toast')


class GuiTest(Base):
    def setUp(self):
        super().setUp()
        self.g = Gui()
        self.patch(gd.time, 'sleep')
        self.patch(dc, 'enumerate_displays', return_value=[disp()])
        self.target = self.patch(dc, 'find_display_target', return_value=(object(), 5))

    def test_a_gyari_visszaallitas_kivetele_utan_is_jon_eredmeny(self):
        """Enélkül az ablak mindkét gombja letiltva maradt."""
        self.patch(cm, 'factory_reset', side_effect=RuntimeError('bumm'))
        self.g.factory_reset_colors(True)
        res = [d for e, d in self.g.out if e == 'color_reset_result']
        self.assertEqual(len(res), 1)
        self.assertIn('bumm', res[0]['errors'][0])

    def test_elbukott_lekerdezes_latszik_a_kepernyon(self):
        """Az elbukott felmérés nem „nincs hiba”: a technikusnak is látnia kell."""
        self.patch(cm, 'guard_installed', return_value=False)
        self.patch(cm, 'list_library', return_value=('', []))
        for mod, name in ((cm, 'orphan_associations'), (dc, 'calibration_management'), (dc, 'registered_profiles_report')):
            self.patch(mod, name, side_effect=RuntimeError(f'bukott {name}'))
        st = self.g._collect_display_state()
        self.assertIsNone(st['orphans'])         # nem üres lista: az „nincs árva társítás” lenne
        self.assertIsNone(st['registered'])
        err = ' '.join(st['errors'])
        for name in ('orphan_associations', 'calibration_management', 'registered_profiles_report'):
            self.assertIn(name, err)

    def test_eltunt_kijelzonel_van_uzenet(self):
        self.target.return_value = (None, None)
        for f in (self.g.set_display_hdr, self.g.set_display_acm):
            self.g.out.clear()
            self.patch(cm, 'guard_installed', return_value=False)
            f(0, True)
            self.assertIn('nem elérhető', self.g.toasts())

    def test_zar_mellett_az_acm_nem_kapcsolhato_be(self):
        """A nézet frissítése azonnal visszakapcsolná, a program mégis „BE”-t mondott."""
        self.patch(cm, 'guard_installed', return_value=True)
        s = self.patch(dc, 'set_acm', return_value=(True, {}))
        self.g.set_display_acm(0, True)
        s.assert_not_called()
        self.assertIn('tartósan le van tiltva', self.g.toasts())
        self.g.set_display_acm(0, False)
        s.assert_called_once()

    def test_a_zar_nem_mond_sikert_ha_egy_kijelzon_be_maradt(self):
        self.patch(cm, 'install_acm_guard', return_value=(True, ''))
        self.patch(cm, 'enforce_acm_off', return_value=([], ['AOC']))
        self.g.set_acm_lock(True)
        self.assertIn('AOC', self.g.toasts())
        self.assertNotEqual(self.g.out[-1][1]['type'], 'success')

    def test_javitas_maradekkal_nem_siker(self):
        self.patch(dc, 'repair_registered_profiles', return_value=([], []))
        self.patch(cm, 'remove_orphans', return_value=(['x'], ['HKLM 0003 SDR: p.icm']))
        self.g.repair_color_registration()
        self.assertEqual(self.g.out[-1][1]['type'], 'error')

    def test_hdr_utan_a_gamma_is_rendbe_kerul(self):
        self.patch(dc, 'set_hdr', return_value=(True, {'bits': 10}))
        ga = self.patch(cm, 'gamma_after_hdr', return_value=(False, 'felülírta'))
        self.g.set_display_hdr(0, False)
        self.assertIs(ga.call_args[0][1], False)
        self.assertIn('felülírta', self.g.toasts())


class ViewTest(unittest.TestCase):
    def test_nezet_meghajtasa(self):
        if not shutil.which('node'):
            self.skipTest('nincs node')
        r = subprocess.run(['node', os.path.join(ROOT, 'tests', 'color_view_harness.js'), os.path.join(ROOT, 'ui.html')],
                           capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('OK', r.stdout)


# ---------------------------------------------------------------- CLI

class CliTest(Base):
    def drive(self, choices, confirms=(), state=None, plan=None, events=None):
        ui = mock.MagicMock()
        ui.menu.side_effect = list(choices) + ['0']
        ui.confirm.side_effect = list(confirms)
        self.patch(menu, 'ui', ui)
        self.patch(menu, '_header')
        self.patch(menu, '_sync')
        self.patch(menu, '_run_screen', side_effect=lambda _a, _t, fn: fn())
        api = mock.MagicMock()
        st = {'displays': [disp()], 'calibration': 1, 'acm_guard': False}
        st.update(state or {})
        ev = dict(events or {}, display_info=st)
        api._cli_take.side_effect = lambda name, default=None: ev.get(name, default)
        api.get_color_reset_preview.return_value = plan if plan is not None else {}
        menu._menu_display(api)
        self.ui = ui
        return api

    def said(self):
        return ' | '.join(str(a) for c in self.ui.mock_calls if c[0] in ('warn', 'err', 'ok', 'dim', 'info') for a in c[1])

    def test_a_nem_valasz_nem_csinal_semmit(self):
        """„Nem” = mégse. Eddig a „Nem” TARTÓSAN letiltott, vagy kikapcsolta a HDR-t."""
        for c in ('1', '2', '3', '4'):
            api = self.drive([c], [False])
            for m in (api.set_display_hdr, api.set_display_acm, api.set_acm_lock, api.set_profile_loading):
                m.assert_not_called()
            self.assertFalse(self.ui.confirm.call_args[0][1])         # a Ctrl+C az alapértéket adja

    def test_igen_valasz(self):
        self.drive(['4'], [True]).set_profile_loading.assert_called_once_with(False)
        self.drive(['4'], [True], {'calibration': 0, 'profile_guard': True}).set_profile_loading.assert_called_once_with(True)
        self.drive(['4'], [False, True], {'calibration': 0}).set_profile_loading.assert_called_once_with(False)   # hiányzó zár
        self.drive(['3'], [True]).set_acm_lock.assert_called_once_with(True)
        self.drive(['3'], [True], {'acm_guard': True}).set_acm_lock.assert_called_once_with(False)
        on = {'displays': [disp(hdr={'supported': True, 'enabled': True})]}
        self.drive(['1'], [True], on).set_display_hdr.assert_called_once_with(0, False)
        self.drive(['1'], [True]).set_display_hdr.assert_called_once_with(0, True)

    def test_hibas_elonezetbol_nem_indul(self):
        api = self.drive(['8'], [True, True], plan={'error': 'bumm'})
        api.factory_reset_colors.assert_not_called()
        self.assertIn('bumm', self.said())

    def test_a_hibak_kiirva(self):
        self.drive(['8'], [True, True], plan={'files': []},
                   events={'color_reset_result': {'done': ['Gamma: ok'], 'errors': ['AOC: a HDR nem kapcsolható ki']}})
        self.assertIn('a HDR nem kapcsolható ki', self.said())
        self.drive([], state={'errors': ['Kijelzők felderítése: x']})
        self.assertIn('Kijelzők felderítése: x', self.said())

    def test_ures_konyvtarbol_nem_lehet_torolni(self):
        api = self.drive(['6'], [True], {'library': []})
        self.ui.pick_indices.assert_not_called()
        api.uninstall_icc_profile.assert_not_called()


if __name__ == '__main__':
    unittest.main()
