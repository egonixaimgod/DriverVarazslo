"""2026-12-05, a fejlesztő ASRock B450M Pro4 gépe, Build 450, 1 kattintásos fix.

A fix törölte a Nefarius HidHide csomagját (`oem6.inf`). A setupapi szó szerint:
    Unable to stop service 'HidHide'. Error = 0x0000041C
    Reboot required to stop service 'HidHide'.
    Deleted service 'HidHide'.
Az osztály-bejegyzés megmaradt (a gép offline regisztrációs adatbázisából olvasva):
    {745a17a0-74d3-11d0-b6fe-00a0c90f57da} [HIDClass]      UpperFilters=HidHide
    {05f5cfe2-4733-4950-a6bb-07aad01a3a84} [XboxComposite] UpperFilters=HidHide
    {d61ca365-5af4-4486-998b-9db4734c6ca3} [XnaComposite]  UpperFilters=HidHide
    Services\\HidHide -> nem létezik
Újraindítás után egyetlen USB-s billentyűzet/egér sem indult, a jelszót nem lehetett beírni.
A többi osztály-szűrő és az eszköz-szintű szűrők ugyanarról a gépről, élőben olvasva (élő
Windows-szűrők, ezekhez NEM szabad nyúlni)."""

import contextlib
import types
import unittest
from unittest import mock

from tests.catalog_stub import quiet
from app import filters_core

C = 'Control\\Class\\'


def _field_entries():
    return [
        {'key': C + '{05f5cfe2-4733-4950-a6bb-07aad01a3a84}', 'label': 'XboxComposite', 'values': {'UpperFilters': ['HidHide']}},
        {'key': C + '{4d36e967-e325-11ce-bfc1-08002be10318}', 'label': 'DiskDrive', 'values': {'UpperFilters': ['partmgr'], 'LowerFilters': ['EhStorClass']}},
        {'key': C + '{4d36e96b-e325-11ce-bfc1-08002be10318}', 'label': 'Keyboard', 'values': {'UpperFilters': ['kbdclass']}},
        {'key': C + '{4d36e96f-e325-11ce-bfc1-08002be10318}', 'label': 'Mouse', 'values': {'UpperFilters': ['mouclass']}},
        {'key': C + '{71a27cdd-812a-11d0-bec7-08002be2092f}', 'label': 'Volume', 'values': {'UpperFilters': ['volsnap'], 'LowerFilters': ['fvevol', 'iorate', 'rdyboost']}},
        {'key': C + '{745a17a0-74d3-11d0-b6fe-00a0c90f57da}', 'label': 'HIDClass', 'values': {'UpperFilters': ['HidHide']}},
        {'key': C + '{d61ca365-5af4-4486-998b-9db4734c6ca3}', 'label': 'XnaComposite', 'values': {'UpperFilters': ['HidHide']}},
        {'key': 'Enum\\ACPI\\PNP0501\\0', 'label': 'Communications Port (COM1)', 'values': {'UpperFilters': ['serenum']}},
        {'key': 'Enum\\SWD\\MSRRAS\\MS_NDISWANIP', 'label': 'WAN Miniport (IP)', 'values': {'LowerFilters': ['NdisTapi']}},
        {'key': 'Enum\\USB\\VID_0B05&PID_190E\\00E04C239987', 'label': 'ASUS USB-BT500', 'values': {'LowerFilters': ['RtkBtFilter']}},
    ]


LIVE = {'partmgr', 'ehstorclass', 'kbdclass', 'mouclass', 'volsnap', 'fvevol', 'iorate', 'rdyboost',
        'serenum', 'ndistapi', 'rtkbtfilter'}


def _state(dead=('hidhide',), unknown=()):
    s = {n: 'ok' for n in LIVE}
    s.update({n: 'dead' for n in dead})
    s.update({n: None for n in unknown})
    return s


class SelectDeadTest(unittest.TestCase):
    def test_terepi_eset_csak_a_hidhide_kerul_ki(self):
        changes, unknown = filters_core.select_dead(_field_entries(), _state())
        self.assertEqual(sorted(c['label'] for c in changes), ['HIDClass', 'XboxComposite', 'XnaComposite'])
        self.assertTrue(all(c['new'] == [] and c['dead'] == ['HidHide'] for c in changes))
        self.assertEqual(unknown, [])

    def test_eszkoz_szintu_halott_szuro_is_kikerul(self):
        # Ha a BT-adapter saját szűrőjének (RtkBtFilter) szolgáltatása törlődött, az adapter
        # LowerFilters-éből ki kell kerülnie - különben az adapter nem indul.
        changes, _ = filters_core.select_dead(_field_entries(), _state(dead=('rtkbtfilter',)))
        self.assertEqual([(c['key'], c['value'], c['new']) for c in changes],
                         [('Enum\\USB\\VID_0B05&PID_190E\\00E04C239987', 'LowerFilters', [])])

    def test_vegyes_lista_a_tobbi_nev_es_sorrend_marad(self):
        e = [{'key': C + '{g}', 'label': 'Volume', 'values': {'LowerFilters': ['fvevol', 'HidHide', 'iorate']}}]
        (ch,), _ = filters_core.select_dead(e, _state())
        self.assertEqual(ch['new'], ['fvevol', 'iorate'])

    def test_nem_eldontheto_szolgaltatas_marad(self):
        changes, unknown = filters_core.select_dead(_field_entries(), _state(dead=(), unknown=('hidhide',)))
        self.assertEqual(changes, [])
        self.assertEqual(len(unknown), 3)

    def test_elo_gepen_nincs_teendo(self):
        e = [x for x in _field_entries() if 'HidHide' not in str(x['values'])]
        self.assertEqual(filters_core.select_dead(e, _state()), ([], []))


class _FakeKey:
    def __init__(self, values):
        self.values = values

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_winreg(services):
    """`services`: {név: {érték: adat}} - a hiányzó név = nincs kulcs."""
    def open_key(root, path, *a):
        name = path.rsplit('\\', 1)[-1]
        if name not in services:
            raise FileNotFoundError(path)
        return _FakeKey(services[name])

    def query(k, vn):
        if vn not in k.values:
            raise FileNotFoundError(vn)
        return k.values[vn], 4
    return types.SimpleNamespace(HKEY_LOCAL_MACHINE=0, OpenKey=open_key, QueryValueEx=query)


class ServiceStateTest(unittest.TestCase):
    """A HidHide FUTOTT ("Reboot required to stop service"): a Windows ilyenkor a szolgáltatást
    csak törlésre jelöli (DeleteFlag = 1), a kulcs az újraindításig megvan - a mi takarításunk
    pont ekkor fut, tehát a jelölt szolgáltatás is halott (élőben mérve, docs/terep)."""

    def _st(self, services, name):
        with mock.patch.object(filters_core, 'winreg', _fake_winreg(services)):
            return filters_core._service_state(name)

    def test_nincs_kulcs_halott(self):
        self.assertEqual(self._st({}, 'HidHide'), 'dead')

    def test_torlesre_jelolt_halott(self):
        self.assertEqual(self._st({'HidHide': {'DeleteFlag': 1, 'Start': 3}}, 'HidHide'), 'dead')

    def test_elo_szolgaltatas_ok(self):
        self.assertEqual(self._st({'kbdclass': {'Start': 3}}, 'kbdclass'), 'ok')


def _fake_registry(write_ok=True, dead=('hidhide',)):
    reg = {e['key']: dict(e['values']) for e in _field_entries()}
    labels = {e['key']: e['label'] for e in _field_entries()}
    writes, bases = [], []

    def read(base=filters_core.LIVE_BASE):
        bases.append(base)
        return [{'key': k, 'label': labels[k], 'values': {v: list(n) for v, n in vals.items() if n}}
                for k, vals in reg.items() if any(vals.values())]

    def write(key, value, names, base=filters_core.LIVE_BASE):
        writes.append((key, value, list(names), base))
        if write_ok:
            reg[key][value] = list(names)

    patches = [mock.patch.object(filters_core, '_read_entries', read),
               mock.patch.object(filters_core, '_service_state',
                                 lambda n, base=filters_core.LIVE_BASE: _state(dead=dead).get(n.lower())),
               mock.patch.object(filters_core, '_write_value', write)]
    return reg, writes, bases, patches


class CleanTest(unittest.TestCase):
    """A teljes kör csonkolt registryvel: mit ír, és a verdikt a visszaolvasás."""

    def _run(self, write_ok=True, dead=('hidhide',)):
        reg, writes, bases, patches = _fake_registry(write_ok, dead)
        lines = []
        with patches[0], patches[1], patches[2]:
            quiet()
            rep = filters_core.clean_dead_filters(log=lines.append)
        return rep, writes, reg, lines

    def test_kiveszi_es_visszaolvassa(self):
        rep, writes, reg, lines = self._run()
        self.assertEqual(sorted(w[0] for w in writes), [C + '{05f5cfe2-4733-4950-a6bb-07aad01a3a84}',
                                                        C + '{745a17a0-74d3-11d0-b6fe-00a0c90f57da}',
                                                        C + '{d61ca365-5af4-4486-998b-9db4734c6ca3}'])
        self.assertTrue(all(w[1] == 'UpperFilters' and w[2] == [] for w in writes))
        self.assertEqual(len(rep['changed']), 3)
        self.assertEqual(rep['failed'], [])
        self.assertEqual(reg[C + '{71a27cdd-812a-11d0-bec7-08002be2092f}']['LowerFilters'], ['fvevol', 'iorate', 'rdyboost'])
        self.assertTrue(any('HIDClass' in m and 'HidHide' in m for m in lines))

    def test_eszkoz_szintu_bejegyzest_is_javit(self):
        rep, writes, reg, lines = self._run(dead=('rtkbtfilter',))
        self.assertEqual([w[:3] for w in writes], [('Enum\\USB\\VID_0B05&PID_190E\\00E04C239987', 'LowerFilters', [])])
        self.assertTrue(any('ASUS USB-BT500' in m for m in lines))

    def test_ha_nem_valtozott_az_bukas(self):
        rep, writes, reg, lines = self._run(write_ok=False)
        self.assertEqual(rep['changed'], [])
        self.assertEqual(len(rep['failed']), 3)
        self.assertTrue(any(m.startswith('❌') for m in lines))


class OfflineTest(unittest.TestCase):
    """Egy másik, nem futó Windows lemezén: a SYSTEM-hive betöltve, a `Select\\Current`
    vezérlőkészletben javít, és a hive-ot MINDIG leválasztja."""

    def _run(self, load_rc=0, boom=False):
        cmds = []

        def run(cmd, **k):
            cmds.append(cmd)
            return types.SimpleNamespace(returncode=load_rc if cmd[1] == 'load' else 0, stdout='', stderr='')
        reg, writes, bases, patches = _fake_registry()
        lines = []
        with patches[0], patches[1], patches[2], \
                mock.patch.object(filters_core, '_current_control_set', lambda m: 2), \
                (mock.patch.object(filters_core, 'clean_dead_filters', side_effect=RuntimeError('x'))
                 if boom else contextlib.nullcontext()):
            quiet()
            try:
                rep = filters_core.clean_offline_dead_filters(run, 'D:\\', log=lines.append)
            except RuntimeError:
                rep = 'kivétel'
        return rep, cmds, writes, bases, lines

    def test_a_masik_windows_registryjet_javitja(self):
        rep, cmds, writes, bases, lines = self._run()
        self.assertEqual(cmds[0], ['reg', 'load', 'HKLM\\DV_OFFLINE_SYSTEM', 'D:\\Windows\\System32\\config\\SYSTEM'])
        self.assertEqual(cmds[-1], ['reg', 'unload', 'HKLM\\DV_OFFLINE_SYSTEM'])
        self.assertEqual(set(bases), {'DV_OFFLINE_SYSTEM\\ControlSet002'})
        self.assertEqual(len(rep['changed']), 3)
        self.assertTrue(all(w[3] == 'DV_OFFLINE_SYSTEM\\ControlSet002' for w in writes))

    def test_ha_nem_toltheto_be_nem_ellenorizheto(self):
        rep, cmds, writes, bases, lines = self._run(load_rc=1)
        self.assertIsNone(rep)
        self.assertEqual([c[1] for c in cmds], ['load'])
        self.assertTrue(any(m.startswith('⚠️') for m in lines))

    def test_hiba_eseten_is_levalaszt(self):
        rep, cmds, writes, bases, lines = self._run(boom=True)
        self.assertEqual(rep, 'kivétel')
        self.assertEqual(cmds[-1], ['reg', 'unload', 'HKLM\\DV_OFFLINE_SYSTEM'])


class _Chain:
    _cancel_flag = False

    def __init__(self):
        self.cmds, self.events = [], []

    def _run(self, cmd, **k):
        self.cmds.append(cmd)

    def emit(self, ev, payload=None):
        self.events.append((ev, payload))

    def _chain_timer_leg_end(self, reboot=False):
        pass


class ChainRebootTest(unittest.TestCase):
    """Minden láncos újraindítás (`_reboot_or_cancel`) előtt lefut; ha nem sikerült, nincs újraindítás."""

    def _reboot(self, rep):
        from app.gui.autofix import GuiAutofixMixin

        class Ch(_Chain, GuiAutofixMixin):
            pass
        c = Ch()
        with mock.patch.object(filters_core, 'clean_dead_filters', return_value=rep) as m, \
                mock.patch('app.gui.autofix.time.sleep'):
            quiet()
            try:
                c._reboot_or_cancel('teszt')
                err = None
            except Exception as e:
                err = str(e)
        shut = [x for x in c.cmds if x and x[0] == 'shutdown']
        return m.call_count, shut, err, c.events

    def test_sikeres_takaritas_utan_ujraindul(self):
        n, shut, err, ev = self._reboot({'changed': [1], 'failed': [], 'unknown': []})
        self.assertEqual((n, len(shut), err), (1, 1, None))

    def test_maradt_halott_bejegyzes_nincs_ujrainditas(self):
        n, shut, err, ev = self._reboot({'changed': [], 'failed': [({}, 'x')], 'unknown': []})
        self.assertEqual((n, shut), (1, []))
        self.assertIn('szűrő', err)
        self.assertNotIn('task_complete', [e for e, _p in ev])


class ManualDeleteRunsFilterCleanupTest(unittest.TestCase):
    """A Driverek nézet törlése is takarít: élő rendszeren a futó gépen, másik Windows lemezén
    annak a registryjében; bukásnál a kért újraindítás elmarad."""

    OK = {'changed': [], 'failed': [], 'unknown': []}
    BAD = {'changed': [], 'failed': [({}, 'x')], 'unknown': []}

    def _delete(self, offline, rep, reboot=False):
        from tests.test_delete_truth import _Host, _res
        from app.gui import drivers as gdrv
        from app import audiofx_core

        class D(_Host, gdrv.GuiDriversMixin):
            pass

        d = D(lambda cmd, **k: _res('', 0))
        cmds = []
        d._run = lambda cmd, **k: cmds.append(cmd) or _res('', 0)
        target = 'D:\\' if offline else None
        with mock.patch.object(filters_core, 'clean_dead_filters', return_value=rep) as live, \
                mock.patch.object(filters_core, 'clean_offline_dead_filters', return_value=rep) as off, \
                mock.patch.object(audiofx_core, 'clean_dangling_effects', return_value={}), \
                mock.patch('app.gui.drivers.time.sleep'):
            quiet()
            d.target_os_path = target
            d.delete_drivers(['oem6.inf'], reboot=reboot, list_target=target)
        return live.call_count, off, [c for c in cmds if c and c[0] == 'shutdown']

    def test_elo_rendszeren_a_futo_gepen(self):
        live, off, _ = self._delete(False, self.OK)
        self.assertEqual((live, off.call_count), (1, 0))

    def test_masik_windowson_annak_a_registryjeben(self):
        live, off, _ = self._delete(True, self.OK)
        self.assertEqual((live, off.call_count), (0, 1))
        self.assertEqual(off.call_args[0][1], 'D:\\')

    def test_bukasnal_nincs_ujrainditas(self):
        self.assertEqual(len(self._delete(False, self.OK, reboot=True)[2]), 1)
        self.assertEqual(self._delete(False, self.BAD, reboot=True)[2], [])



# ---------------------------------------------------------------------------
# A 2026-12-05-i futás naplójából talált három további hiba (a felhasználó kérésére javítva)
# ---------------------------------------------------------------------------
from tests.test_clock import _ChainCase, _LastLeg  # noqa: E402
from app.gui import autofix as af  # noqa: E402
from app import wusettings_core  # noqa: E402


class ClockGapWordingTest(_ChainCase):
    """A napló és a záró sor azt állította: „a rendszeróra elállítódott” - pedig az óra minden
    láb elején ±3 mp-re pontos volt, a 18 perces rés a másik Windowsban töltött idő volt. Az ok
    nem tudható (3. elv): mindkét lehetőséget meg kell nevezni, egyiket sem tényként."""

    def test_nem_allitja_hogy_az_ora_allt_el(self):
        c = self.chain(('ok', 0.0))
        c._autofix_stats_set('chain_timer', {'work_s': 80.0, 'gap_s': 38.0, 'estimated': False,
                                             'last_end_wall': 1796425677.5, 'reboots': 2})
        with mock.patch('app.win32.system_uptime_seconds', return_value=19.14), \
                mock.patch.object(af.time, 'time', return_value=1796425677.5 + 1074), \
                mock.patch.object(af.logging, 'warning') as warn:
            c._chain_timer_leg_begin()
        msg = '\n'.join(str(a[0][0]) for a in warn.call_args_list)
        self.assertIn('másik rendszert futtatott', msg)
        self.assertNotIn('a rendszeróra elállítódott', msg)
        self.assertTrue(c._autofix_stats_get('chain_timer')['estimated'])

    def test_a_zaro_sor_sem(self):
        import inspect
        self.assertNotIn('a rendszeróra a lánc közben elállítódott', inspect.getsource(af))


CUR = [{'published': 'oem3.inf', 'original': 'xvdd.inf', 'provider': 'Xbox', 'class': 'SCSIAdapter', 'version': '10.0.22030.1'},
       {'published': 'oem4.inf', 'original': 'gameflt.inf', 'provider': 'Xbox', 'class': 'HSM', 'version': '10.0.22021.3'},
       {'published': 'oem9.inf', 'original': 'rz00b9dev.inf', 'provider': 'Razer Inc', 'class': 'HIDClass', 'version': '6.2.9200.16547'}]
XBOX_GONE = [
    {'original': 'synthgpdriver.inf', 'provider': 'XBOX', 'version': '18.14.58.767', 'class': 'HIDClass',
     'devices': ['XBOX Synthetic Gamepad Bus'], 'device_ids': ['SWD\\SYNTHETICGAMEPADENUM\\SYNTHETICGAMEPAD0'],
     'program': 'xboxservice'},
    {'original': 'xboxsyntheticdeviceext.inf', 'provider': 'XBOX', 'version': '18.14.58.940', 'class': 'Extension',
     'devices': [], 'device_ids': [], 'program': 'xboxservice'}]
RAZER_OLD = {'original': 'rzold.inf', 'provider': 'Razer Inc', 'version': '1.0.0.1', 'class': 'HIDClass',
             'devices': ['Razer Basilisk V3 X HyperSpeed'], 'device_ids': ['USB\\VID_1532&PID_00B9&MI_00\\7&1&0&0000'],
             'program': None}


class ReplacedNeedsEvidenceTest(_ChainCase):
    """A záró jelentés az Xbox-szolgáltatás két driverére azt írta: „a gyártó MÁSIK csomagja került
    fel … az eszköz működik” - a Gaming Services (másik program) csomagjai miatt, közben a
    szintetikus gamepad el is tűnt. „Működik” csak akkor mondható, ha az eszköz itt van, és a
    csomag nem egy programé."""

    def _report(self, pre, present):
        c = self.chain(('ok', 0.0))
        c._driver_list_checked = lambda: (CUR, None)
        c._health_lost_vendor = []
        c._collect_present_device_names = lambda cur=None: {}
        with mock.patch.object(af, '_present_devices', return_value=present):
            c._emit_missing_packages(pre)
        return c.text()

    def test_xbox_szolgaltatas_driverei_nem_kerultek_vissza(self):
        # a Razer egér itt van (példány-azonosító szerint), csak a neve más az új driverrel
        t = self._report(XBOX_GONE + [RAZER_OLD],
                         ({'USB\\VID_1532&PID_00B9&MI_00\\7&1&0&0000'}, {'hid-compliant mouse'}))
        gone = t.split('NEM került vissza', 1)[1]
        self.assertIn('synthgpdriver.inf', gone)
        self.assertIn('xboxsyntheticdeviceext.inf', gone)
        self.assertNotIn('MÁSIK csomagja', t)
        self.assertIn('1 csomag LECSERÉLŐDÖTT', t)
        self.assertNotIn('rzold.inf', gone)

    def test_eltunt_eszkoz_nem_mukodik(self):
        razer = dict(RAZER_OLD)
        t = self._report([razer], (set(), set()))
        self.assertIn('rzold.inf', t.split('NEM került vissza', 1)[1])
        self.assertNotIn('LECSERÉLŐDÖTT', t)

    def test_olvashatatlan_eszkozfa_eseten_nem_dontunk(self):
        t = self._report([dict(RAZER_OLD)], None)
        self.assertIn('1 csomag LECSERÉLŐDÖTT', t)
        self.assertNotIn('NEM került vissza', t)


class _CountingLeg(_LastLeg):
    def _scan_and_install_wu_sync(self, task_id='autofix'):
        self.searches = getattr(self, 'searches', 0) + 1
        return super()._scan_and_install_wu_sync(task_id)


class SettleLegNoSecondSearchTest(_ChainCase):
    """A lezáró újraindítás utáni láb 7,5 percig újra keresett (236 katalógus-kérés, 0 eredmény),
    pedig az előző kör teljes kereséssel már 0-t talált. Hiányos keresés után viszont az az
    újrapróba - ott keresnie KELL."""

    def _two_legs(self, gaps):
        leg1 = self.chain(('ok', 0.0), cls=_CountingLeg, resume_mode=True)
        leg1.gaps = gaps
        leg1.run_autofix()
        self.assertEqual((leg1.searches, len(leg1.reboots)), (1, 1))
        leg2 = self.chain(('ok', 0.0), cls=_CountingLeg, resume_mode=True)
        leg2._autofix_stats_set('rebind_done', True)
        with mock.patch.object(af.dupdrivers_core, 'auto_cleanup_duplicates'), \
                mock.patch.object(wusettings_core, 'wu_paused_until', return_value='2036-11-21T10:00:00Z'):
            leg2.run_autofix()
        return leg2

    def test_teljes_kereses_utan_nincs_masodik(self):
        leg2 = self._two_legs([])
        self.assertEqual(getattr(leg2, 'searches', 0), 0)
        self.assertIn('a lezárás következik', leg2.text())
        self.assertIn('SIKERESEN BEFEJEZŐDÖTT', leg2.text())

    def test_hianyos_kereses_utan_ujraprobal(self):
        leg2 = self._two_legs(['a WU-keresés elbukott'])
        self.assertEqual(leg2.searches, 1)



KBD = r'HID\VID_046D&PID_C534&MI_00\8&2DD85851&0&0000'
NODES_BEFORE = [
    {'id': KBD, 'friendly': 'HID Keyboard Device', 'present': True, 'problem': 0},
    {'id': r'PCI\VEN_10EC&DEV_8168&SUBSYS_81681849&REV_15\01000000684CE00000',
     'desc': '@net.inf,%x%;Realtek PCIe GbE Family Controller', 'present': True, 'problem': 0},
    {'id': r'DISPLAY\AOCA610\5&1&0&UID4352', 'friendly': 'AG276QZD2', 'present': True, 'problem': 0},
    {'id': r'ROOT\SYSTEM\0009', 'friendly': 'Nefarius HidHide Device', 'present': True, 'problem': 0},
    {'id': r'USB\VID_0B05&PID_190E\00E04C239987', 'friendly': 'ASUS USB-BT500', 'present': True, 'problem': 24},
]


class BrokenSinceTest(unittest.TestCase):
    """A fix végén név szerint: ami előtte hibátlanul működött, és most eltűnt / hibakódos lett."""

    def test_csak_a_mukodo_hardver_kerul_a_pillanatkepbe(self):
        got = af.working_hardware(NODES_BEFORE)
        self.assertEqual([d['name'] for d in got],
                         ['HID Keyboard Device', 'Realtek PCIe GbE Family Controller', 'AG276QZD2'])

    def test_a_hidhide_eset(self):
        pre = af.working_hardware(NODES_BEFORE)
        after = [dict(NODES_BEFORE[0], problem=19),                                   # billentyűzet: kód 19
                 dict(NODES_BEFORE[2], id=r'DISPLAY\AOCA610\5&2&0&UID4353')]          # új példány = nem eltűnés
        gone, bad = af.broken_since(pre, after)
        self.assertEqual([d['name'] for d in gone], ['Realtek PCIe GbE Family Controller'])
        self.assertEqual([(d['name'], c) for d, c in bad], [('HID Keyboard Device', 19)])

    def test_minden_megvan(self):
        self.assertEqual(af.broken_since(af.working_hardware(NODES_BEFORE), NODES_BEFORE), ([], []))


class BrokenSinceReportTest(_ChainCase):
    def test_zaro_jelentes(self):
        pre = [{'id': KBD, 'name': 'HID Keyboard Device'}]
        c = self.chain(('ok', 0.0))
        with mock.patch('app.win32.enumerate_device_nodes', return_value=[]):
            c._emit_broken_since(pre)
        self.assertIn('a fix ELŐTT még hibátlanul működött', c.text())
        self.assertIn('HID Keyboard Device - nincs meg', c.text())
        c2 = self.chain(('ok', 0.0))
        with mock.patch('app.win32.enumerate_device_nodes',
                        return_value=[{'id': KBD, 'present': True, 'problem': 0}]):
            c2._emit_broken_since(pre)
        self.assertIn('Mind a(z) 1 hardvereszköz', c2.text())


# ---- 2026-12-05: RTSS/Afterburner csak a fix idejére (a fejlesztő RTX 5070-es gépe) ----
from app import overlay_core  # noqa: E402


def _q():
    quiet()                      # a catalog_stub.quiet() hívás, nem kontextuskezelő
    return contextlib.nullcontext()

from app.common import CommandResult  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402

# Élőben olvasva (win32.enumerate_device_nodes), a fejlesztő gépéről.
NV = {'id': 'PCI\\VEN_10DE&DEV_2F04&SUBSYS_F32710B0&REV_A1\\052411A3062DB04800', 'present': True,
      'problem': 0, 'desc': 'NVIDIA GeForce RTX 5070', 'cls': 'Display', 'inf': 'oem6.inf'}
BASIC = {'id': 'ROOT\\BasicDisplay\\0000', 'present': True, 'problem': 0, 'cls': 'System',
         'desc': 'Microsoft Basic Display Driver', 'inf': 'basicdisplay.inf'}
MSBDA = dict(NV, desc='Microsoft Basic Display Adapter', inf='display.inf')


class OverlayStartupTest(unittest.TestCase):
    def test_gpu_driver(self):
        self.assertTrue(overlay_core.gpu_driver_ok([BASIC, NV]))
        self.assertFalse(overlay_core.gpu_driver_ok([BASIC, MSBDA]))      # driver nélkül, a fix közben
        self.assertFalse(overlay_core.gpu_driver_ok([BASIC, dict(NV, problem=43)]))
        self.assertFalse(overlay_core.gpu_driver_ok([BASIC, dict(NV, present=False)]))
        self.assertFalse(overlay_core.gpu_driver_ok([]))

    def test_ok(self):
        r = overlay_core.startup_reason
        self.assertIsNone(r(['x.exe'], lambda: [NV]))
        self.assertIsNotNone(r(['x.exe', '--resume-autofix'], lambda: [NV]))   # a fix lábán mindig
        self.assertIsNotNone(r(['x.exe'], lambda: [MSBDA]))

        def boom():
            raise OSError('cfgmgr32')
        with _q():
            self.assertIsNotNone(r(['x.exe'], boom))                           # nem eldönthető -> leállít

    def test_mukodo_driverrel_nem_nyul_hozza(self):
        run = mock.Mock()
        with mock.patch('app.common.default_run', run), \
                mock.patch('app.win32.enumerate_device_nodes', return_value=[NV]), _q():
            r = overlay_core.run_at_startup(['DriverVarazslo.exe'])
        run.assert_not_called()
        self.assertIsNone(overlay_core.startup_notice_text(r))

    def test_fix_laban_csak_leallit(self):
        out = "KILL|RTSS|9036|\nLEFT|\nDONE\n"
        run = mock.Mock(return_value=CommandResult(0, out, ''))
        with mock.patch('app.common.default_run', run), \
                mock.patch.object(overlay_core, 'overlay_installed', return_value=['x']), _q():
            r = overlay_core.run_at_startup(['DriverVarazslo.exe', '--resume-step1'])
        ps = run.call_args[0][0][-1]
        self.assertIn('if ($false)', ps)                   # az ütemezett feladatokhoz nem nyúl
        self.assertNotIn('$__DISABLE__', ps)
        self.assertTrue(r['ok'])
        self.assertEqual(r['disabled'], [])


class OverlayFixTest(unittest.TestCase):
    OUT = ("TASK|\\MSIAfterburner|Ready|Disabled|C:\\Program Files (x86)\\MSI Afterburner\\MSIAfterburner.exe|\n"
           "TASK|\\RTSS|Disabled|Disabled|RTSS.exe|\nKILL|RTSS|9036|\nKILL|MSIAfterburner|8176|\nLEFT|\nDONE\n")

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        os.remove(self.path)

    def tearDown(self):
        if os.path.exists(self.path):
            os.remove(self.path)

    def _disable(self, out=None):
        run = mock.Mock(return_value=CommandResult(0, out or self.OUT, ''))
        with _q():
            return overlay_core.fix_disable(run, self.path, exists=lambda p: True), run

    def test_csak_a_most_letiltottat_jegyzi(self):
        r, run = self._disable()
        self.assertIn('if ($true)', run.call_args[0][0][-1])
        self.assertTrue(r['ok'])
        with open(self.path, encoding='utf-8') as f:
            self.assertEqual(json.load(f)['tasks'], ['\\MSIAfterburner'])   # a már tiltott RTSS nem

    def test_felbemaradt_elozo_lista_megmarad(self):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({'tasks': ['\\RTSS']}, f)
        self._disable()
        with open(self.path, encoding='utf-8') as f:
            self.assertEqual(json.load(f)['tasks'], ['\\RTSS', '\\MSIAfterburner'])

    def test_visszakapcsolas_visszaolvasva(self):
        self._disable()
        run = mock.Mock(return_value=CommandResult(0, "EN|\\MSIAfterburner|Ready|\nDONE\n", ''))
        with _q():
            r = overlay_core.fix_restore(run, self.path)
        ps = run.call_args[0][0][-1]
        self.assertIn("Enable-ScheduledTask -TaskPath '\\' -TaskName 'MSIAfterburner'", ps)
        self.assertEqual(r, {'restored': ['\\MSIAfterburner'], 'gone': [], 'problems': []})
        self.assertFalse(os.path.exists(self.path))

    def test_letiltva_maradt_nem_siker_a_lista_marad(self):
        self._disable()
        run = mock.Mock(return_value=CommandResult(0, "EN|\\MSIAfterburner|Disabled|Access is denied\nDONE\n", ''))
        with _q():
            r = overlay_core.fix_restore(run, self.path)
        self.assertEqual(len(r['problems']), 1)
        self.assertTrue(os.path.exists(self.path))

    def test_nincs_valasz_nem_siker(self):
        self._disable()
        with _q():
            r = overlay_core.fix_restore(mock.Mock(return_value=CommandResult(1, '', 'x')), self.path)
        self.assertEqual(r['restored'], [])
        self.assertEqual(len(r['problems']), 1)

    def test_azota_eltavolitott_feladat_nem_hiba(self):
        self._disable()
        with _q():
            r = overlay_core.fix_restore(mock.Mock(return_value=CommandResult(0, "EN|\\MSIAfterburner||x\nDONE\n", '')), self.path)
        self.assertEqual((r['gone'], r['problems']), (['\\MSIAfterburner'], []))

    def test_nem_tiltott_semmit_nincs_powershell(self):
        run = mock.Mock()
        self.assertEqual(overlay_core.fix_restore(run, self.path)['restored'], [])
        run.assert_not_called()

    def test_a_lanc_vege_a_jelentes_elott_kapcsol_vissza(self):
        import inspect
        from app.gui import autofix as af
        src = inspect.getsource(af)
        self.assertLess(src.index('self._autofix_overlays_restore()\r\n                    self._emit_autofix_summary(')
                        if '\r\n' in src else src.index('self._autofix_overlays_restore()\n                    self._emit_autofix_summary('),
                        src.index('self._emit_autofix_summary(chain_total,'))
        self.assertIn('self._autofix_overlays_off()', src)


if __name__ == '__main__':
    unittest.main()
