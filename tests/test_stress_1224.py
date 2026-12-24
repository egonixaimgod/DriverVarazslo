r"""2026-12-24: a „CPU + Memória + GPU teszt” és a RAM TEST átnézése.

A TM5-minta valódi: a felhasználó gépén (Ryzen 5 5600, 64 GB, 2026-12-05) a TestMem5 `Log.txt`-je, az első
hibás TM5-futás, aminek megvan a naplója."""
import ctypes
import os
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.catalog_stub import quiet
from tests.fake_winreg import FakeWinreg
from app import ramtest_core as rc
from app import win32
from app.gui import benchmark as bg
from app.gui import ramtest as rt
from app.gui import stress as gs
from app.gui import stress_automation as sa
from app.stress_defs import STRESS_POWER_REG_KEY, STRESS_TOOLS_BULK

TM5_HIBA = ("-------- TestMem5 0.13.1 2026-12-05 15:21 --------\n"
            "0:00:00  Configuration: DriverVarazslo @ anta777\n"
            "0:00:00  Testing 4880 MB x 12 (89%) out of 65462 MB\n"
            "0:08:18  Error in test 1\n"
            "0:08:18  Testing stopped\n")
TM5_FUT = ''.join(TM5_HIBA.splitlines(True)[:3])
TM5_CSAK_FEJLEC = ''.join(TM5_HIBA.splitlines(True)[:2])


def setUpModule():
    quiet()


class ProcessRunningTest(unittest.TestCase):
    def test_elo_kilepett_es_ujra_nem_kiosztott_pid(self):
        p = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], stdin=subprocess.PIPE)
        self.addCleanup(p.stdin.close)
        self.assertIs(win32.process_running(p.pid), True)
        p.stdin.close()
        p.wait(20)
        # Amíg a Popen (nyitott handle) él, a PID nem kerül máshoz, és kilépettnek látszik.
        self.assertIs(win32.process_running(p.pid), False)


class RamBase(rt.GuiRamTestMixin, gs.GuiStressMixin):
    """A RAM TEST valódi lépései, folyamat, ablak és hálózat nélkül."""

    def __init__(self):
        self.events, self.killed, self._stress_pids, self.cancel = [], [], {}, False

    def emit(self, ev, data=None):
        self.events.append((ev, data))

    def _check_cancel(self):
        return self.cancel

    def _ramtest_kill(self, pids=(), images=()):
        self.killed += list(pids) + list(images)

    def _ramtest_image_running(self, image):
        return True

    def _ramtest_whea(self, since):
        return []

    def _debug_dump_pid_windows(self, pid, context):
        pass

    def logs(self):
        return '\n'.join(str((d or {}).get('log', '')) for _e, d in self.events)


class Ora:
    """Álóra: a `time.sleep` lépteti, így egy órás várakozás is azonnal lefut."""

    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


def ram_ora(test):
    ora = Ora()
    p = mock.patch.object(rt, 'time', SimpleNamespace(monotonic=ora.monotonic, sleep=ora.sleep))
    p.start()
    test.addCleanup(p.stop)
    return ora


class Tm5Test(unittest.TestCase):
    def setUp(self):
        self.ora = ram_ora(self)
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, 'bin'))
        with open(os.path.join(self.dir, 'bin', rc.TM5_CONFIG_SOURCE), 'w', newline='') as f:
            f.write('Config Name=Extreme\r\nCycles=3\r\n')
        self.exe = os.path.join(self.dir, 'TM5.exe')

    def futtat(self, log, mod='gyors', api=None):
        def popen(cmd, **kw):
            if log is not None:
                with open(os.path.join(self.dir, 'Log.txt'), 'w') as f:
                    f.write(log)
            return SimpleNamespace(pid=77, poll=lambda: None, returncode=None)
        api = api or RamBase()
        with mock.patch.object(rt.subprocess, 'Popen', popen):
            return api._ramtest_tm5(self.exe, rc.RAMTEST_MODES[mod], None, {'n': 0}), api

    def test_valodi_hiba(self):
        r, _ = self.futtat(TM5_HIBA)
        self.assertEqual(r['state'], 'errors')
        self.assertIn('Error in test 1', r['detail'])

    def test_a_keret_vegen_csak_a_tenyleges_teszteles_szamit(self):
        self.assertEqual(self.futtat(TM5_FUT)[0]['state'], 'ok')
        for log in (None, '', TM5_CSAK_FEJLEC):      # hibaablak / el sem indult teszt
            with self.subTest(log=log):
                self.assertEqual(self.futtat(log)[0]['state'], 'tool_error')

    def test_a_normal_mod_nem_var_orakat_egy_el_nem_indult_tesztre(self):
        t0 = self.ora.t
        r, _ = self.futtat(None, 'normal')
        self.assertEqual(r['state'], 'tool_error')
        self.assertLess(self.ora.t - t0, 20 * 60)

    def test_kivetelnel_is_leall_a_tm5(self):
        api = RamBase()
        with mock.patch.object(rt, 'parse_tm5_log', side_effect=RuntimeError('x')):
            with self.assertRaises(RuntimeError):
                self.futtat(TM5_FUT, api=api)
        self.assertIn(77, api.killed)
        self.assertNotIn('tm5', api._stress_pids)

    def test_egy_pillanatra_zarolt_naplo_nem_allitja_le_a_tesztet(self):
        valodi, hivas = open, []

        def zart(path, *a, **kw):
            if str(path).endswith('Log.txt') and a[:1] == ('r',):
                hivas.append(path)
                if len(hivas) == 2:
                    raise PermissionError(13, 'zárolva', path)
            return valodi(path, *a, **kw)
        with mock.patch.object(rt, 'open', zart, create=True):
            self.assertEqual(self.futtat(TM5_FUT)[0]['state'], 'ok')
        self.assertGreater(len(hivas), 2)


class HciTest(unittest.TestCase):
    def futtat(self, allapotok):
        ram_ora(self)
        api = RamBase()
        api._get_ram_gb = lambda: (16, 2.0)
        szam = iter(range(1, 99))
        api._ramtest_hci_start_instance = lambda exe, mb: (lambda n: (n, n * 10))(next(szam))
        api._ramtest_hci_dismiss_popups = lambda pid, main: []
        api._ramtest_hci_layout = lambda mains: None
        api._ramtest_dlg_item = lambda main, cid: main + 1
        api._ramtest_ctrl_text = lambda h: '' if h % 10 == 0 else allapotok[(h // 10 - 1) % len(allapotok)]
        api._stress_user32 = lambda: SimpleNamespace(IsWindow=lambda h: True)
        with mock.patch.object(rt.os, 'cpu_count', return_value=4):
            return api._ramtest_hci('x', rc.RAMTEST_MODES['gyors'], None, {'n': 0})

    def test_a_keret_vegen_minden_peldanynak_tesztelnie_kell(self):
        jo = ' [/]   5.1% Coverage, 0 Errors'
        self.assertEqual(self.futtat([jo])['state'], 'ok')
        self.assertEqual(self.futtat([jo, jo, ''])['state'], 'tool_error')
        self.assertEqual(self.futtat([jo, ' [/]   0.0% Coverage, 0 Errors'])['state'], 'tool_error')


class WheaTest(unittest.TestCase):
    def test_az_uj_bejegyzest_irja_ki(self):
        # A Get-WinEvent a LEGÚJABBAL kezdi a listát.
        ram_ora(self)
        api = RamBase()
        regi, uj1, uj2 = ({'id': i, 'time': t, 'message': m} for i, t, m in
                          ((17, '10:00', 'regi'), (19, '10:05', 'uj1'), (18, '10:06', 'uj2')))
        api._ramtest_whea = lambda since: [uj2, uj1, regi]
        kor = iter([None] * 70)
        api._ramtest_wait(lambda: next(kor, {'state': 'ok'}), 1e9, None, {'n': 1}, lambda: None)
        sorok = [l for l in api.logs().splitlines() if 'WHEA' in l]
        self.assertEqual([('uj1' in s, 'uj2' in s) for s in sorok], [(True, False), (False, True)])


class PowerBase(gs.GuiStressMixin):
    """Két energiaséma, élő értékekkel; a powercfg csonkolt."""
    A = '381b4222-f694-41f0-9685-ff5bb260df2e'
    B = '8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c'

    def __init__(self, olvashatatlan=()):
        self.active, self._stress_pids, self.events = self.A, {}, []
        self.v = {(g, s): (600, 300) for g in (self.A, self.B) for s in ('VIDEOIDLE', 'STANDBYIDLE', 'HIBERNATEIDLE')}
        self.rossz = set(olvashatatlan)

    def emit(self, ev, data):
        self.events.append((ev, data))

    def _run(self, cmd, **kw):
        out, rc_ = '', 0
        guid = lambda s: self.active if s == 'SCHEME_CURRENT' else s
        if cmd[1] == '/getactivescheme':
            out = f'Power Scheme GUID: {self.active}  (x)'
        elif cmd[1] == '/query':
            if cmd[4] in self.rossz:
                rc_ = 1
            else:
                ac, dc = self.v[(guid(cmd[2]), cmd[4])]
                out = f'    0x00000000\n    0xffffffff\n    Current AC: 0x{ac:08x}\n    Current DC: 0x{dc:08x}\n'
        elif cmd[1] in ('/setacvalueindex', '/setdcvalueindex'):
            k = (guid(cmd[2]), cmd[4])
            ac, dc = self.v[k]
            self.v[k] = (int(cmd[5]), dc) if 'ac' in cmd[1] else (ac, int(cmd[5]))
        return SimpleNamespace(returncode=rc_, stdout=out, stderr='')


class PowerTest(unittest.TestCase):
    def setUp(self):
        self.reg = FakeWinreg()
        self.reg.KEY_READ = self.reg.KEY_WRITE = 0
        self.reg.DeleteKey = lambda root, sub: self.reg.keys.pop(f'{root}\\{sub}'.lower())
        p = mock.patch.object(gs, 'winreg', self.reg)
        p.start()
        self.addCleanup(p.stop)

    def mentve(self):
        return f'HKLM\\{STRESS_POWER_REG_KEY}'.lower() in self.reg.keys

    def test_zar_es_visszaallitas(self):
        s = PowerBase()
        eredeti = dict(s.v)
        s._lock_power_for_stress()
        self.assertEqual({v for (g, _), v in s.v.items() if g == s.A}, {(0, 0)})
        s._restore_power_after_stress()
        self.assertEqual(s.v, eredeti)
        self.assertFalse(self.mentve())

    def test_kozben_masik_sema_lett_aktiv(self):
        """Az 1 kattintásos fix közben a Kiegyensúlyozottról Nagy teljesítményre vált: a mentett
        értékek abba a sémába valók, amelyikből jöttek."""
        s = PowerBase()
        s.v[(s.B, 'VIDEOIDLE')] = (0, 0)
        eredeti = dict(s.v)
        s._lock_power_for_stress()
        s.active = s.B
        s._restore_power_after_stress()
        self.assertEqual(s.v, eredeti)

    def test_ujabb_zar_masik_semaban_nem_veszit_erteket(self):
        s = PowerBase()
        eredeti = dict(s.v)
        s._lock_power_for_stress()
        s.active = s.B
        s._lock_power_for_stress()
        self.assertEqual({v for (g, _), v in s.v.items() if g == s.B}, {(0, 0)})
        s._restore_power_after_stress()
        self.assertEqual(s.v, eredeti)

    def test_ami_nem_olvashato_azt_nem_irja_at(self):
        """Mentés nélkül nem lenne mit visszaállítani: örökre „soha” maradna."""
        s = PowerBase(olvashatatlan=['HIBERNATEIDLE'])
        s._lock_power_for_stress()
        self.assertEqual(s.v[(s.A, 'HIBERNATEIDLE')], (600, 300))
        self.assertEqual(s.v[(s.A, 'VIDEOIDLE')], (0, 0))

    def test_visszaall_ha_mar_semmi_nem_fut(self):
        s = PowerBase()
        eredeti = dict(s.v)
        for pids, futnak, vissza in (({}, {}, True), ({'furmark': 5}, {5: True}, False), ({'furmark': 5}, {5: False}, True),
                                     ({'treesize': 6}, {6: True}, True), ({'hwinfo': -1}, {}, False),
                                     ({'prime95': 7}, {7: None}, False)):
            with self.subTest(pids=pids, futnak=futnak), \
                    mock.patch.object(gs, 'process_running', futnak.get):
                s._stress_pids = pids
                s._lock_power_for_stress()
                s._restore_power_if_idle()
                self.assertEqual(s.v == eredeti, vissza)
                s._restore_power_after_stress()

    def test_sikertelen_egyedi_inditas_utan_visszaall(self):
        """Terep (Z690, 2026-12-21): a Linpack indítása `WinError 1392`-vel elbukott, a zár bent maradt."""
        s = PowerBase()
        eredeti = dict(s.v)
        s._toollib_last_error = 'x'
        s._download_stresstools = lambda **k: None
        s._find_installed_tool_exe = lambda name: None
        with mock.patch('threading.Thread') as T:
            s.start_stress_tool('linpack')
            T.call_args.kwargs['target']()
        self.assertEqual(s.v, eredeti)


class LaunchTest(unittest.TestCase):
    class F(gs.GuiStressMixin):
        def __init__(self):
            self._stress_pids = {}

    def indit(self, ok, handle, pid=4242):
        def shellexec(ptr):
            ptr._obj.hProcess = handle
            return ok
        f = self.F()
        k32 = mock.Mock()
        k32.GetProcessId.return_value = pid
        w = SimpleNamespace(shell32=SimpleNamespace(ShellExecuteExW=shellexec), kernel32=k32)
        hiba = OSError('emelés kell')
        hiba.winerror = 740
        with mock.patch.object(gs.subprocess, 'Popen', side_effect=hiba), mock.patch.object(gs.ctypes, 'windll', w), \
                mock.patch.object(gs, 'HeldProcess', lambda h: ('tartva', h)):
            return f._launch_stress_exe(r'C:\x\hwinfo64.exe', 'HWiNFO64'), f

    def test_elutasitott_uac_nem_siker(self):
        self.assertIsNone(self.indit(0, None)[0])
        self.assertEqual(self.indit(1, None)[0], -1)      # elindult, de nincs róla handle

    def test_a_folyamat_handle_nyitva_marad(self):
        """Amíg a handle él, a Windows nem adja ki újra a PID-et: a „bezárás” nem lőhet le idegen programot."""
        pid, f = self.indit(1, 99)
        self.assertEqual((pid, f._stress_held), (4242, {4242: ('tartva', 99)}))
        proc = SimpleNamespace(pid=11)
        f = self.F()
        with mock.patch.object(gs.subprocess, 'Popen', return_value=proc):
            f._launch_stress_exe(r'C:\x\furmark.exe', 'FurMark')
        self.assertIs(f._stress_held[11], proc)


class Bulk(gs.GuiStressMixin):
    """A piros gomb teljes munkamenete, programok és ablakok nélkül."""

    def __init__(self, exe, cancel_after=None, elhalt=(), konzol='', futo=()):
        self.exe, self.cancel_after, self.elhalt, self.konzol, self.futo = exe, cancel_after, elhalt, konzol, list(futo)
        self.events, self.launched, self.cmds, self._stress_pids, self.power = [], [], [], {}, []
        self._cancel_flag, self._task_busy, self.elrendezve = False, None, 0

    def emit(self, ev, data):
        self.events.append((ev, data))

    def _safe_thread(self, task, fn):
        self._task_busy = task
        fn()
        self._task_busy = None

    def _check_cancel(self):
        return self._cancel_flag

    def _lock_power_for_stress(self):
        self.power.append('zar')

    def _restore_power_after_stress(self):
        self.power.append('vissza')

    def _task_dl_progress(self, task):
        return None

    def _download_stresstools(self, **kw):
        self._toollib_last_error = 'FurMark: HTTP 404'
        return os.path.dirname(self.exe) if self.exe else None

    def _find_stress_tool_exes(self, d, keys):
        return {k: self.exe for k in keys}

    def _build_linpack_console_script(self):
        return []

    def _find_running_tools(self, patterns):
        return list(self.futo)

    def _run(self, cmd, **kw):
        self.cmds.append(cmd)
        self.futo = [(n, p) for n, p in self.futo if str(p) not in cmd]
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def _launch_stress_exe(self, exe, name, result_sink=None, result_key=None, **kw):
        self.launched.append(result_key)
        result_sink[result_key] = True
        if len(self.launched) == self.cancel_after:
            self._cancel_flag = True
        return 100 + len(self.launched)

    def _position_stress_windows(self, pid_map, task_id='stress'):
        self.elrendezve += 1

    def _read_console_screen(self, pid, max_rows=50):
        return self.konzol

    def futtat(self):
        elhalt = {100 + 1 + STRESS_TOOLS_BULK.index(k) for k in self.elhalt}
        with mock.patch.object(gs.time, 'sleep', lambda s: None), \
                mock.patch.object(gs, 'process_running', lambda pid: pid not in elhalt):
            self.start_stress_tests()
        return next((d.get('status') or d.get('error') for e, d in reversed(self.events) if e in ('task_complete', 'task_error')), None)


class BulkTest(unittest.TestCase):
    def setUp(self):
        fd, self.exe = tempfile.mkstemp(suffix='.exe')
        os.close(fd)
        self.addCleanup(os.remove, self.exe)

    def test_hibatlan(self):
        b = Bulk(self.exe)
        self.assertIn('Mind a 4', b.futtat())
        self.assertEqual((b.launched, b.elrendezve, b.power), (STRESS_TOOLS_BULK, 1, ['zar']))

    def test_megszakitas_utan_nem_indul_tobb_program(self):
        b = Bulk(self.exe, cancel_after=2)
        st = b.futtat()
        self.assertEqual(len(b.launched), 2)
        self.assertIn('Megszakítva', st)
        self.assertNotIn('Kézi', st)
        self.assertIn('FurMark', st)          # ami fut, azt megnevezi
        self.assertEqual(b.elrendezve, 0)

    def test_letoltes_kozbeni_megszakitas(self):
        b = Bulk(self.exe)
        letolt = b._download_stresstools

        def dl(**kw):
            b._cancel_flag = True
            return letolt(**kw)
        b._download_stresstools = dl
        self.assertIn('Megszakítva', b.futtat())
        self.assertEqual((b.launched, b.power), ([], ['zar', 'vissza']))

    def test_letoltesi_hiba_oka_latszik_es_a_zar_visszaall(self):
        b = Bulk(None)
        self.assertIn('HTTP 404', b.futtat())
        self.assertEqual(b.power, ['zar', 'vissza'])

    def test_kozben_kilepett_program_nem_siker(self):
        st = Bulk(self.exe, elhalt=['furmark']).futtat()
        self.assertNotIn('Mind a 4', st)
        self.assertIn('FurMark', st)

    def test_linpack_memoriahiany(self):
        st = Bulk(self.exe, konzol='Cannot run linpack_amd64.exe - not enough memory').futtat()
        self.assertNotIn('Mind a 4', st)
        self.assertIn('Linpack', st)

    def test_a_mar_futo_peldanyokat_elobb_bezarja(self):
        b = Bulk(self.exe, futo=[('FurMark', 9001), ('HWiNFO64', 9002)])
        self.assertIn('Mind a 4', b.futtat())
        self.assertEqual([c[-1] for c in b.cmds if '/PID' in c], ['9001', '9002'])
        self.assertTrue(any('FurMark' in str(d.get('log')) and 'futó' in str(d.get('log')) for _e, d in b.events))

    def test_futo_benchmark_mellett_nem_indul(self):
        b = Bulk(self.exe)
        b._bench_auto_running = True
        self.assertIn('benchmark', b.futtat())
        self.assertEqual(b.launched, [])


class StopTest(unittest.TestCase):
    def leallit(self, b):
        with mock.patch('threading.Thread') as T, mock.patch.object(gs.time, 'sleep', lambda s: None):
            b.stop_stress_tests()
            T.call_args.kwargs['target']()
        return [d for e, d in b.events if e == 'toast'][-1]

    def test_ami_bent_maradt_azt_megnevezi(self):
        b = Bulk('x')
        self.assertEqual(self.leallit(b)['type'], 'success')
        b = Bulk('x')
        b._find_running_tools = lambda patterns: [('TM5', 5)]
        t = self.leallit(b)
        self.assertNotEqual(t['type'], 'success')
        self.assertIn('TM5', t['message'])
        b = Bulk('x')
        b._find_running_tools = lambda patterns: None      # nem olvasható: nem állítjuk, hogy kész
        self.assertNotEqual(self.leallit(b)['type'], 'success')

    def test_a_futo_inditast_is_megszakitja(self):
        for task, vart in (('stress', True), ('ramtest', True), ('wu_scan', False)):
            b = Bulk('x')
            b._task_busy = task
            self.leallit(b)
            self.assertIs(b._cancel_flag, vart, task)

    def test_bezaras_kozben_elindult_program_is_leall(self):
        fd, exe = tempfile.mkstemp(suffix='.exe')
        os.close(fd)
        self.addCleanup(os.remove, exe)
        b = Bulk(exe)
        indit = b._launch_stress_exe

        def lassu(*a, **kw):
            pid = indit(*a, **kw)
            if len(b.launched) == 2:
                with mock.patch('threading.Thread'):
                    b.stop_stress_tests()
            return pid
        b._launch_stress_exe = lassu
        b.futtat()
        self.assertEqual(len(b.launched), 2)
        self.assertTrue(any(c[:3] == ['taskkill', '/PID', '102'] for c in b.cmds))


class RunningToolsTest(unittest.TestCase):
    def test_a_kepnevek_mintaja(self):
        class F(gs.GuiStressMixin):
            def _run(self, cmd, **kw):
                self.script = cmd[-1]
                return SimpleNamespace(returncode=0, stdout=self.out, stderr='')
        f = F()
        f.out = 'FOUND:TM5|12\nDONE\n'
        self.assertEqual(f._find_running_tools(['TM5.exe', 'cpuz*']), [('TM5', 12)])
        self.assertIn("'tm5','cpuz*'", f.script)
        f.out = 'FOUND:TM5|12\n'
        self.assertIsNone(f._find_running_tools(['TM5.exe']))      # nem ért végig: nem tudjuk


class AutomationTest(unittest.TestCase):
    def setUp(self):
        self.ora = Ora()
        p = mock.patch.object(sa, 'time', SimpleNamespace(monotonic=self.ora.monotonic, sleep=self.ora.sleep))
        p.start()
        self.addCleanup(p.stop)
        self.f = sa.GuiStressAutomationMixin()
        self.f.emit = lambda *a: None
        self.f._check_cancel = lambda: False

    def test_kilepett_program_ablakara_nem_var(self):
        t0 = self.ora.t
        with mock.patch.object(sa, 'process_running', lambda pid: False):
            self.f._stress_user32 = lambda: mock.Mock()
            self.assertEqual(self.f._find_pid_window_with_child_text(5, 'OK'), (None, None))
            self.f._find_window_for_pid = lambda pid: None
            self.assertIsNone(self.f._find_main_window_for_pid(5))
        self.assertLess(self.ora.t - t0, 10)

    def test_a_keson_jovo_hwinfo_ablakot_megnyomja(self):
        """A felugró ablak a szenzor-ablak ELŐTT jön, a 20 mp-es opcionális lépés után."""
        allapot = {'popup': True}
        self.f._find_window_for_pid = lambda pid: 50 if allapot['popup'] else 60
        self.f._window_title = lambda h: {50: 'HWiNFO® 64 Update', 60: 'Sensor Status'}[h]
        nyomva = []

        def press(pid, main=None):
            if allapot['popup']:
                allapot['popup'] = False
                nyomva.append(pid)
                return True
            return False
        self.f._press_late_popup = press
        with mock.patch.object(sa, 'process_running', lambda pid: True):
            self.assertEqual(self.f._find_main_window_for_pid(5, popups=True), 60)
        self.assertEqual(nyomva, [5])

    def test_melyik_ablak_felugro(self):
        """A szenzor-ablak saját „Bezárás” gombja nem felugró ablak; az „Update” ablaké igen."""
        ablak = {50: ('HWiNFO® 64 Update', 'Bezárás'), 51: ('HWiNFO64', 'OK'), 60: ('HWiNFO® 64 - Sensor Status', 'Close')}
        for hwnd, vart in ((50, True), (51, True), (60, False)):
            posted = []
            u = mock.Mock()
            u.EnumWindows.side_effect = lambda cb, _l, h=hwnd: cb(h, 0)
            u.IsWindowVisible.return_value = True

            def owner(h, ref):
                ref._obj.value = 5
            u.GetWindowThreadProcessId.side_effect = owner
            u.PostMessageW.side_effect = lambda *a: posted.append(a[0]) or True
            self.f._stress_user32 = lambda u=u: u
            self.f._window_title = lambda h: ablak.get(h, ('', ''))[0]
            self.f._find_child_by_text = lambda h, labels, exact=False: h + 1000 if exact and ablak[h][1] in labels else None
            self.assertIs(self.f._press_late_popup(5), vart, ablak[hwnd])
            self.assertEqual(posted, [hwnd + 1000] if vart else [])

    def test_gepeles_elott_megvarja_az_eloteret(self):
        u = mock.Mock()
        eloter = iter([1, 1, 7])
        u.GetForegroundWindow.side_effect = lambda: next(eloter)
        self.assertTrue(self.f._bring_to_front(u, 7))
        u.GetForegroundWindow.side_effect = lambda: 1
        t0 = self.ora.t
        self.assertFalse(self.f._bring_to_front(u, 7))
        self.assertLess(self.ora.t - t0, 5)


class RamChainTest(unittest.TestCase):
    def api(self):
        api = RamBase()
        api._safe_thread = lambda name, fn: fn()
        api._lock_power_for_stress = api._restore_power_after_stress = lambda: None
        api._ramtest_whea = lambda since: []
        api._task_dl_progress = lambda task: None
        api._find_running_tools = lambda patterns: [('prime95', 31)]
        api._find_stress_tool_exes = lambda d, names: {}
        api.upload_run_log = lambda *a: None
        api.cmds = []
        api._run = lambda cmd, **k: api.cmds.append(cmd)
        return api

    def test_a_futo_terhelot_bezarja_es_kiirja(self):
        api = self.api()
        api._download_stresstools = lambda **k: 'X:\\st'
        api.start_ram_test('gyors')
        self.assertTrue(any('31' in c for c in api.cmds))
        self.assertIn('prime95', api.logs())

    def test_a_letoltes_oka_latszik(self):
        api = self.api()
        api._toollib_last_error = 'TestMem5: HTTP 404'
        api._download_stresstools = lambda **k: None
        api.start_ram_test('gyors')
        self.assertIn('HTTP 404', next(d['error'] for e, d in api.events if e == 'task_error'))


class BenchmarkTest(unittest.TestCase):
    def test_futo_stresszteszt_mellett_nem_indul(self):
        for task in ('stress', 'ramtest'):
            b = bg.GuiBenchmarkMixin()
            b.events, b._task_busy = [], task
            b.emit = lambda ev, data: b.events.append((ev, data))
            with mock.patch.object(bg.threading, 'Thread') as T:
                b.run_benchmark_suite()
            self.assertFalse(T.called, task)
            self.assertFalse(getattr(b, '_bench_auto_running', False))


class ExitTest(unittest.TestCase):
    def test_kilepes_elott_visszaall_az_energiagazdalkodas(self):
        """A program kilépése a saját folyamatfáját is kilövi (a teszteket is): a zárnak ott a vége."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, 'driver_tool.py'), encoding='utf-8') as f:
            src = f.read()
        i = src.index('A felület ablaka bezárult')
        self.assertLess(0, src.index('_restore_power_after_stress()', i))
        with open(os.path.join(root, 'app', 'cli', 'menu.py'), encoding='utf-8') as f:
            menu = f.read()
        i = menu.index("[CLI] Kilépés a menüből.")
        self.assertIn('_restore_power_after_stress()', menu[i - 300:i + 200])


if __name__ == '__main__':
    unittest.main()
