"""A Driverek kezelése nézet átnézése (2026-12-28): a törlés visszaolvasott verdiktje, a másik Windows nyomtatói,
a szellemeszközök, az újrakötés visszaszámlálása, a duplikátumok (GUI + CLI) és a nézet JS-e.

A törlésbe SEMMILYEN új szűrő nem került (CLAUDE.md 1. elv): a tesztek a jelentés őszinteségét fogják.
A valódi géphez semmi nem nyúl."""
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import tests
from tests.catalog_stub import quiet
from tests.test_machinemap_field_1113 import node
from app import backup_core, drivers_core, machinemap_core, win32, wu_core
from app.cli import bridge, menu
from app.common import CMD_TIMEOUT_RETURNCODE
from app.gui import drivers as gdrv, dupdrivers as gdup, ghost as gghost, rebind as grb

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(os.path.dirname(HERE), 'ui.html')
IN_USE = drivers_core.DELETE_IN_USE_RETURNCODE
NO_SPAWN = 0xC0000142
real_inf_left = getattr(tests, 'REAL_PUBLISHED_INF_LEFT', None)


def _res(rc=0, stdout=''):
    return SimpleNamespace(stdout=stdout, stderr='', returncode=rc)


def dism(*pubs):
    """A `dism /English /Get-Drivers` kimenete a megadott csomagokkal."""
    return ('Deployment Image Servicing and Management tool\n\nDriver packages listing:\n\n'
            + ''.join(f'Published Name : {p}\nOriginal File Name : {p[:-4]}x.inf\nInbox : No\nClass Name : Net\n'
                      f'Provider Name : P\nDate : 1/1/2020\nVersion : 1.0\n\n' for p in pubs)
            + 'The operation completed successfully.\n')


class _Host:
    target_os_path = None
    _si = _nw = None

    def __init__(self, run=None):
        self._cancel_flag = False
        self.cmds, self.events = [], []
        self._answer = run or (lambda cmd: _res())

    def _run(self, cmd, **kw):
        self.cmds.append((cmd, kw))
        return self._answer(cmd)

    def emit(self, event, payload=None):
        self.events.append((event, payload))

    def _safe_thread(self, _name, fn):
        fn()

    def _check_cancel(self):
        return self._cancel_flag

    def logs(self):
        return '\n'.join(str((p or {}).get('log', '')) for _e, p in self.events if isinstance(p, dict))

    def done(self):
        return [p for e, p in self.events if e == 'task_complete'][-1]


class _Drv(_Host, gdrv.GuiDriversMixin):
    def _backup_before_delete(self, names, target=None):
        return 'C:\\mentes'


class DeleteVerdictTest(unittest.TestCase):
    def setUp(self):
        quiet()
        for p in (mock.patch.object(gdrv.time, 'sleep'), mock.patch('app.audiofx_core.clean_dangling_effects'),
                  mock.patch('app.filters_core.clean_dead_filters', return_value={'failed': []}),
                  mock.patch('app.filters_core.clean_offline_dead_filters', return_value={'failed': []})):
            p.start()
            self.addCleanup(p.stop)

    def host(self, codes, listing='', scan=0):
        """codes: {oemNN.inf: kilépési kód vagy kódok listája}."""
        left = {k: list(v) if isinstance(v, list) else [v] for k, v in codes.items()}

        def run(cmd):
            if '/Get-Drivers' in cmd:
                return _res(0, listing) if listing else _res(1726)
            if '/scan-devices' in cmd:
                return _res(scan)
            for pub, seq in left.items():
                if pub in cmd or f'/Driver:{pub}' in cmd:
                    return _res(seq.pop(0) if len(seq) > 1 else seq[0])
            return _res()
        return _Drv(run)

    def test_clean_delete_has_no_failure_word(self):
        h = self.host({'oem1.inf': 0, 'oem2.inf': 0})
        h.delete_drivers(['oem1.inf', 'oem2.inf'])
        st = h.done()['status']
        self.assertTrue(st.startswith('✅ Kész - törölve: 2'), st)
        self.assertNotIn('ikertelen', st + h.logs())

    def test_failure_is_never_ready(self):
        h = self.host({'oem1.inf': 5})
        h.delete_drivers(['oem1.inf'])
        self.assertTrue(h.done()['status'].startswith('❌ Nem sikerült'), h.done()['status'])
        h = self.host({'oem1.inf': 0, 'oem2.inf': 5})
        h.delete_drivers(['oem1.inf', 'oem2.inf'])
        self.assertTrue(h.done()['status'].startswith('⚠️ Részben kész - törölve: 1, nem sikerült: 1'), h.done()['status'])

    def test_success_that_left_the_package_is_read_back(self):
        with mock.patch.object(drivers_core, 'published_inf_left', return_value=True):
            h = self.host({'oem1.inf': 0, 'oem2.inf': 0}, listing=dism('oem2.inf', 'oem7.inf'))
            h.delete_drivers(['oem1.inf', 'oem2.inf'])
        self.assertEqual((h.done()['success'], h.done()['fail']), (1, 1))
        self.assertIn('oem2.inf: a Windows sikert jelentett, de a csomag még mindig fent van', h.logs())

    def test_unreadable_readback_is_said_not_judged(self):
        with mock.patch.object(drivers_core, 'published_inf_left', return_value=True):
            h = self.host({'oem1.inf': 0})
            h.delete_drivers(['oem1.inf'], list_target='D:\\')
        self.assertEqual(h.done()['success'], 1)
        self.assertIn('nem ellenőrizhető', h.logs())
        self.assertTrue(any('/Image:D:\\' in c and '/Get-Drivers' in c for c, _k in h.cmds), 'a CÉL lemezt kérdezi')

    def test_3010_needs_restart(self):
        with mock.patch.object(drivers_core, 'published_inf_left', return_value=True):
            h = self.host({'oem1.inf': 3010, 'oem2.inf': [IN_USE, 3010]}, listing=dism('oem1.inf', 'oem2.inf'))
            h.delete_drivers(['oem1.inf', 'oem2.inf'])
        self.assertIn('2 csomag törlése a gép újraindításakor fejeződik be', h.logs())
        self.assertIn('újraindítás kell', h.done()['status'])
        self.assertEqual(h.done()['fail'], 0)

    def test_cancel_names_what_was_not_reached(self):
        h = self.host({'oem1.inf': IN_USE})
        real = h._answer

        def run(cmd):
            h._cancel_flag = h._cancel_flag or 'oem2.inf' in cmd
            return real(cmd)
        h._answer = run
        h.delete_drivers([f'oem{i}.inf' for i in range(1, 6)])
        st = h.done()['status']
        self.assertTrue(st.startswith('❗ Megszakítva - törölve: 1, használatban maradt: 1, nem került sorra: 3'), st)
        self.assertFalse(any('Spooler' in str(c) for c, _k in h.cmds), 'megszakítás után a nyomtatósorhoz nem nyúl')

    def test_no_new_process_stops_the_loop(self):
        h = self.host({'oem1.inf': 0, 'oem2.inf': NO_SPAWN})
        h.delete_drivers(['oem1.inf', 'oem2.inf', 'oem3.inf'])
        self.assertFalse(any('oem3.inf' in c for c, _k in h.cmds))
        self.assertIn('indítsd újra a gépet', h.logs())
        self.assertIn('nem került sorra: 2', h.done()['status'])

    def test_stalls_do_not_stop_deletion_but_are_said_once(self):
        names = [f'oem{i}.inf' for i in range(1, 7)]
        h = self.host({n: CMD_TIMEOUT_RETURNCODE for n in names})
        h.delete_drivers(names)
        for n in names:
            self.assertTrue(any(n in c for c, _k in h.cmds), f'{n}: minden csomagra megy a törlés')
        self.assertEqual(h.logs().count('egymás után beragadt'), 1)

    def test_rescan_failure_is_not_a_tick(self):
        h = self.host({'oem1.inf': 0}, scan=CMD_TIMEOUT_RETURNCODE)
        h.delete_drivers(['oem1.inf'])
        self.assertNotIn('Hardverek frissítve', h.logs())
        self.assertTrue(all(k.get('timeout') for c, k in h.cmds if '/scan-devices' in c), 'időkorláttal')


class BackupBeforeDeleteTest(unittest.TestCase):
    def setUp(self):
        quiet()
        self.root = tempfile.mkdtemp(prefix='dv_kezi_')
        self.addCleanup(shutil.rmtree, self.root, True)
        for i in range(5):
            d = os.path.join(self.root, f'2026-12-0{i + 1}')
            os.makedirs(d)
            os.utime(d, (1000 + i, 1000 + i))

    def go(self, ok, cancel=False):
        class H(_Host, gdrv.GuiDriversMixin):
            points = 0

            def _create_restore_point_sync(self, **_k):
                H.points += 1
        h = H()

        def export(_run, _drivers, dest=None, **_k):
            h._cancel_flag = cancel
            if ok:
                os.makedirs(dest)
            return ok, 10, 1
        with mock.patch.object(backup_core, 'manual_backup_root', return_value=self.root), \
                mock.patch.object(gdrv, 'export_drivers_backup', side_effect=export), \
                mock.patch.object(win32, 'driver_store_folders', return_value={}):
            folder = h._backup_before_delete(['oem1.inf'])
        return h, folder, sorted(os.listdir(self.root)), H.points

    def test_failed_backup_keeps_every_old_one(self):
        _h, folder, dirs, points = self.go(0)
        self.assertIsNone(folder)
        self.assertEqual(len(dirs), 5, 'egy bukott mentés miatt nem vész el régi mentés')
        self.assertEqual(points, 1)

    def test_success_keeps_the_newest_five(self):
        _h, folder, dirs, _p = self.go(1)
        self.assertEqual(len(dirs), 5)
        self.assertIn(os.path.basename(folder), dirs)
        self.assertNotIn('2026-12-01', dirs)

    def test_cancel_makes_no_restore_point(self):
        h, _f, _d, points = self.go(0, cancel=True)
        self.assertEqual(points, 0)
        self.assertNotIn('a törlés ettől még lefut', h.logs())


class ListTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def test_list_has_time_limit_and_says_so(self):
        seen = []

        def run(cmd, **kw):
            seen.append(kw.get('timeout'))
            return _res(CMD_TIMEOUT_RETURNCODE)
        why, why2 = [], []
        self.assertEqual(drivers_core.get_third_party_drivers(run, why), [])
        self.assertEqual(drivers_core.get_offline_drivers(run, 'D:\\', why2), [])
        self.assertTrue(all(seen), seen)
        self.assertIn('nem válaszolt', why[0])
        self.assertIn('nem válaszolt', why2[0])

    def test_partial_list_is_logged(self):
        logging.disable(logging.NOTSET)
        self.addCleanup(quiet)
        with self.assertLogs(level='WARNING') as cm:
            got = drivers_core.get_third_party_drivers(lambda *a, **k: _res(1726, dism('oem1.inf')))
        self.assertEqual(len(got), 1)
        self.assertIn('hiányos lehet', '\n'.join(cm.output))

    def test_export_does_not_make_the_list_stale(self):
        self.assertFalse(drivers_core.mutates_driver_store(['pnputil', '/export-driver', 'oem1.inf', 'D:\\x']))
        self.assertTrue(drivers_core.mutates_driver_store(['pnputil', '/delete-driver', 'oem1.inf']))

    def test_published_inf_left(self):
        d = tempfile.mkdtemp(prefix='dv_inf_')
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(real_inf_left('oem1.inf', d))
        os.makedirs(os.path.join(d, 'Windows', 'INF'))
        open(os.path.join(d, 'Windows', 'INF', 'oem1.inf'), 'w').close()
        self.assertTrue(real_inf_left('oem1.inf', d))
        self.assertFalse(real_inf_left('oem2.inf', d))


class OfflinePrinterTest(unittest.TestCase):
    """Másik Windows listája: az `oemNN.inf` ott más driver, mint a futó gépen."""
    PRN = '[Version]\nClass=USB\nProvider=%P%\n[Models]\n%D%=I,USBPRINT\\HPLaserJet\n[Strings]\nP="HP"\nD="HP LaserJet printer"\n'
    NIC = '[Version]\nClass=Net\nProvider=%P%\n[Models]\n%D%=I,PCI\\VEN_10EC&DEV_8168\n[Strings]\nP="Realtek"\nD="Realtek NIC"\n'

    def test_other_disk_is_judged_by_its_own_infs(self):
        quiet()
        d = tempfile.mkdtemp(prefix='dv_off_')
        self.addCleanup(shutil.rmtree, d, True)
        inf = os.path.join(d, 'Windows', 'INF')
        os.makedirs(inf)
        for name, text in (('oem4.inf', self.PRN), ('oem5.inf', self.NIC)):
            with open(os.path.join(inf, name), 'w') as f:
                f.write(text)
        drivers = [{'published': 'oem4.inf', 'original': 'hpx.inf', 'provider': 'HP', 'class': 'USB'},
                   {'published': 'oem5.inf', 'original': 'rt.inf', 'provider': 'Realtek', 'class': 'Net'},
                   {'published': 'oem6.inf', 'original': 'p.inf', 'provider': 'X', 'class': 'Printer'}]

        class H(_Host, gdrv.GuiDriversMixin):
            pass
        h = H()
        with mock.patch.object(wu_core, '_collect_printer_protection',
                               side_effect=AssertionError('a FUTÓ gép nyomtatóit kérdezte')):
            r = h.get_printer_driver_infs(drivers, d)
        self.assertEqual((sorted(r['published']), r.get('error')), (['oem4.inf', 'oem6.inf'], None))
        self.assertEqual(h.cmds, [])
        self.assertIn('error', h.get_printer_driver_infs(drivers, os.path.join(d, 'nincs')))


class _Ghost(_Host, gghost.GuiGhostMixin):
    _dv_store_gen = 0

    def invalidate_driver_cache(self):
        self._dv_store_gen += 1


class GhostTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def go(self, lines, h=None):
        h = h or _Ghost()
        proc = SimpleNamespace(stdout=iter(x + '\n' for x in lines), wait=lambda: 0, returncode=0, pid=4321)
        with mock.patch.object(gghost.subprocess, 'Popen', return_value=proc):
            h.delete_ghost_devices()
        return h

    def test_failures_are_not_ready(self):
        h = self.go(['TOTAL: 3', 'RM: A', 'OK: A', 'RM: B', 'FAIL: B', 'RM: C', 'TIMEOUT: C', 'DONE: Törölve: 1 / 3'])
        self.assertTrue(h.done()['status'].startswith('⚠️ Törölve: 1 / 3, 2 bent maradt'), h.done())
        self.assertNotIn('befejeződött', h.logs())
        self.assertEqual(h._dv_store_gen, 1, 'a driver-lista használat-oszlopa elavult')

    def test_all_gone_and_nothing_to_do(self):
        self.assertTrue(self.go(['TOTAL: 1', 'RM: A', 'OK: A', 'DONE: x']).done()['status'].startswith('✅ Kész! Törölve: 1 / 1'))
        h = self.go(['DONE: Nincs szellemeszköz a rendszerben.'])
        self.assertEqual(h.done()['status'], '✅ Nincs szellemeszköz a gépen')
        self.assertEqual(h._dv_store_gen, 0)

    def test_cancel_kills_a_silent_script(self):
        """Egy beragadt eszköznél a szkript 60 mp-ig egy sort sem ír: a Mégse addig sem várhat."""
        killed = threading.Event()
        h = _Ghost(lambda cmd: (killed.set(), _res())[1] if cmd[0] == 'taskkill' else _res())

        def lines():
            yield 'TOTAL: 2\n'
            yield 'RM: A\n'
            h._cancel_flag = True
            killed.wait(5)
        proc = SimpleNamespace(stdout=lines(), wait=lambda: 1, returncode=1, pid=4321)
        t = time.monotonic()
        with mock.patch.object(gghost.subprocess, 'Popen', return_value=proc):
            h.delete_ghost_devices()
        self.assertTrue(killed.is_set())
        self.assertLess(time.monotonic() - t, 4)
        self.assertTrue(h.done()['status'].startswith('❗ Megszakítva'), h.done())

    def test_single_device_verdict_is_the_device_tree(self):
        h = _Ghost(lambda cmd: _res(1, 'Failed to remove device'))
        other = {'id': 'USB\\MAS', 'present': True}
        with mock.patch.object(win32, 'enumerate_device_nodes', return_value=[other]):
            self.assertTrue(h.remove_ghost_device('USB\\VID_1&PID_2\\5', 'X')['ok'])
        with mock.patch.object(win32, 'enumerate_device_nodes', return_value=[other, {'id': 'usb\\vid_1&pid_2\\5'}]):
            self.assertFalse(h.remove_ghost_device('USB\\VID_1&PID_2\\5', 'X')['ok'])
        with mock.patch.object(win32, 'enumerate_device_nodes', side_effect=OSError('x')):
            self.assertFalse(h.remove_ghost_device('USB\\VID_1&PID_2\\5', 'X')['ok'], 'olvashatatlan fa nem siker')


class RebindTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def go(self, sweep, cancel_at=None, shutdown=0):
        class R(_Host, grb.GuiRebindMixin):
            def _rebind_sweep(self, _task):
                return sweep
        h = R(lambda cmd: _res(shutdown if cmd[0] == 'shutdown' else 0))
        n = []

        def sleep(_s):
            n.append(1)
            if cancel_at and len(n) >= cancel_at:
                h._cancel_flag = True
        with mock.patch.object(grb.time, 'sleep', side_effect=sleep):
            h.rescan_and_rebind_drivers(True)
        return h, [i for i, (e, _p) in enumerate(h.events) if e == 'task_complete'], \
            [c for c, _k in h.cmds if c[0] == 'shutdown']

    def test_countdown_runs_while_the_task_is_open(self):
        h, done, down = self.go((0, [], ['Tapipad']))
        texts = [str((p or {}).get('log', '')) for _e, p in h.events[:done[0]]]
        self.assertTrue(any('10' in t and 'másodperc' in t.lower() or 'újraindul' in t.lower() for t in texts), texts)
        self.assertEqual(done, [len(h.events) - 1], 'a lezárás a visszaszámlálás UTÁN jön')
        self.assertTrue(h.done()['reboot'])
        self.assertEqual(len(down), 1)

    def test_cancelled_countdown_does_not_restart_and_says_it(self):
        h, _done, down = self.go((0, [], ['Tapipad']), cancel_at=3)
        self.assertEqual(down, [])
        self.assertFalse(h.done()['reboot'])
        self.assertTrue(h.done()['status'].startswith('❗ ÚJRAINDÍTÁS KELL'), h.done())

    def test_only_failures_is_a_failure(self):
        h, _done, down = self.go((0, ['A', 'B'], []))
        self.assertTrue(h.done()['status'].startswith('❌ Nem sikerült'), h.done())
        self.assertEqual(down, [])

    def test_refused_restart_is_shouted(self):
        h, _done, _down = self.go((0, [], ['Tapipad']), shutdown=5)
        self.assertIn('NEM indult újra', h.logs())

    def test_disable_enable_fallback_is_read_back(self):
        """Régi Windows: a letiltás/engedélyezés 0 kóddal ért véget akkor is, ha az eszköz letiltva maradt."""
        for out, want in (('DVOK', True), ('DVFAIL', False), ('DVOFF', False), ('', False)):
            class R(_Host, grb.GuiRebindMixin):
                def _device_on_vendor_driver(self, _pnp):
                    return False
            h = R(lambda cmd: _res(1) if '/remove-device' in cmd else _res(0, out if cmd[0] == 'powershell' else ''))
            state = h._rebind_device('USB\\X', None, 'X', 'HIDClass', 'rebind', verify=False)
            self.assertEqual(state == 'removed', want, (out, state))
            self.assertEqual('LETILTVA maradt' in h.logs(), out == 'DVOFF')


GROUPS = [{'original': 'net.inf', 'provider': 'P', 'class': 'Net',
           'keep': {'published': 'oem9.inf', 'version': '3', 'date': '2024-01-01'},
           'dups': [{'published': 'oem7.inf', 'version': '2', 'date': '2023-01-01', 'provider': 'P', 'class': 'Net', 'active': False},
                    {'published': 'oem8.inf', 'version': '1', 'date': '2022-01-01', 'provider': 'P', 'class': 'Net', 'active': True}]}]


class DuplicateTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def cli(self, data):
        said, labels, deleted = [], [], []
        api = SimpleNamespace(list_duplicate_drivers=lambda: None, _cli_take=lambda *_a: data,
                              delete_duplicate_drivers=deleted.append)
        say = {n: mock.patch.object(menu.ui, n, side_effect=lambda t, *a, **k: said.append(t)) for n in ('ok', 'warn', 'err', 'info', 'dim')}

        def pick(_q, n, labels=None):
            labels_out.extend(labels)
            return list(range(n))
        labels_out = labels
        for p in list(say.values()) + [mock.patch.object(menu, '_sync', side_effect=lambda _a, fn: fn()),
                                       mock.patch.object(menu.ui, 'pick_indices', side_effect=pick),
                                       mock.patch.object(menu.ui, 'confirm', return_value=True)]:
            p.start()
            self.addCleanup(p.stop)
        menu._dupdrivers_flow(api)
        return ' '.join(said), labels, deleted

    def test_cli_offers_what_the_core_found(self):
        """A CLI nem létező kulcsokat olvasott: soha egyetlen régi verziót sem ajánlott fel."""
        said, labels, deleted = self.cli({'groups': GROUPS, 'deletable': 1})
        self.assertEqual(deleted, [['oem7.inf']], said)
        self.assertIn('marad: 3', labels[0])

    def test_cli_unknown_active_list(self):
        said, _l, deleted = self.cli({'groups': GROUPS, 'deletable': 0, 'active_unknown': True})
        self.assertIn('Nem állapítható meg', said)
        self.assertEqual(deleted, [])

    def test_gui_statuses(self):
        class D(_Host, gdup.GuiDupDriversMixin):
            def list_duplicate_drivers(self):
                pass
        for ret, cancel, want in (((2, 0, 0), False, '✅ Kész - törölve: 2'), ((1, 1, 0), False, '⚠️ Nem ment minden - törölve: 1, 1 sikertelen'),
                                  ((1, 0, 0), True, '❗ Megszakítva - törölve: 1, 1 nem került sorra')):
            h = D()
            h._cancel_flag = cancel
            with mock.patch.object(gdup.dupdrivers_core, 'get_active_published_infs', return_value={'x'}), \
                    mock.patch.object(gdup.dupdrivers_core, 'delete_duplicate_packages', return_value=ret):
                h.delete_duplicate_drivers(['oem1.inf', 'oem2.inf'])
            self.assertEqual(h.done()['status'], want)

    def test_only_the_last_search_reaches_the_screen(self):
        first = threading.Event()
        calls = []

        class D(_Host, gdup.GuiDupDriversMixin):
            def _get_third_party_drivers(self, _why=None):
                calls.append(1)
                if len(calls) == 1:
                    first.wait(5)
                    return [{'published': 'oem1.inf', 'original': 'regi.inf'}]
                return []
        h = D()
        with mock.patch.object(gdup.dupdrivers_core, 'get_active_published_infs', return_value=None), \
                mock.patch.object(gdup.dupdrivers_core, 'build_duplicate_groups',
                                  side_effect=lambda d, _a: ([{'original': d[0]['original']}] if d else [], 0)):
            before = set(threading.enumerate())
            h.list_duplicate_drivers()
            t1 = [t for t in threading.enumerate() if t not in before]
            while not calls:
                time.sleep(0.01)
            h.list_duplicate_drivers()
            t2 = [t for t in threading.enumerate() if t not in before and t not in t1]
            for t in t2:
                t.join(5)
            first.set()
            for t in t1:
                t.join(5)
        out = [p for e, p in h.events if e == 'dup_drivers_loaded']
        self.assertEqual([p['groups'] for p in out], [[]])
        self.assertTrue(out[0]['active_unknown'])


class CliTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def test_status_colour(self):
        """„Sikertelen: 0” nem hiba; a jel dönt, ha van."""
        got = []
        for n in ('ok', 'warn', 'err'):
            p = mock.patch.object(bridge.ui, n, side_effect=lambda t, n=n, **_k: got.append((n, t)))
            p.start()
            self.addCleanup(p.stop)
        for n in ('write', 'progress_done'):
            p = mock.patch.object(bridge.ui, n)
            p.start()
            self.addCleanup(p.stop)
        b = bridge.CliBridgeMixin.__new__(bridge.CliBridgeMixin)
        for status, want in (('Kész! Sikeres: 3, Sikertelen: 0', 'ok'), ('Kész! Sikeres: 1, Sikertelen: 2', 'err'),
                             ('✅ Kész - törölve: 3 · mentés', 'ok'), ('⚠️ Nem ment minden - törölve: 1, 1 sikertelen', 'warn'),
                             ('❌ Nem sikerült - törölve: 0', 'err'), ('🛑 Leállítva', 'err'), ('❗ Megszakítva', 'warn'),
                             ('Hiba történt', 'err'), ('Kész', 'ok')):
            got.clear()
            b._render_event('task_complete', {'task': 'x', 'status': status})
            self.assertEqual([k for k, _t in got], [want], status)
            self.assertNotRegex(got[0][1], '^[✅❌⚠❗🛑]')

    def test_ghost_deletion_asks_first(self):
        api = SimpleNamespace(delete_ghost_devices=lambda: self.fail('kérdés nélkül indult'))
        with mock.patch.object(menu, '_header'), mock.patch.object(menu.ui, 'menu', side_effect=['4', '0']), \
                mock.patch.object(menu, '_run_screen', side_effect=lambda _a, _t, fn: fn()), \
                mock.patch.object(menu.ui, 'confirm', return_value=False) as c:
            menu._menu_drivers(api)
        self.assertEqual(c.call_count, 1)


class MapProblemTest(unittest.TestCase):
    def test_ninth_device_problem_counts(self):
        """A hibás eszköz nem tűnhet el azért, mert egy alkatrésznek nyolcnál több eszköze van."""
        quiet()
        nodes = [dict(node(f'BTHENUM\\DEV_{i}\\{i}', 'Net', f'Hálókártya {i}', 'netrtl.inf', parent='PCI\\GYOKER',
                           hwids=[f'PCI\\VEN_10EC&DEV_81{i:02d}&CC_0200'], compat=['PCI\\CC_0200']), problem=28 if i == 11 else 0)
                 for i in range(12)]
        m = machinemap_core.build_machine_map(nodes, [], {})
        slots = [s for s in m['slots'] if s['problems']]
        self.assertEqual(sum(s['problems'] for s in slots), 1, [(s['key'], s['problems']) for s in m['slots']])
        self.assertTrue(slots[0]['devices'][0]['problem'], 'a hibás eszköz áll elöl')


class ViewTest(unittest.TestCase):
    def test_view_logic(self):
        """A nézet valódi JS-e DOM-csonkkal (drivers_view_harness.js)."""
        node = shutil.which('node')
        if not node:
            self.skipTest('nincs node')
        r = subprocess.run([node, os.path.join(HERE, 'drivers_view_harness.js'), UI], capture_output=True,
                           text=True, encoding='utf-8', timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_greyed_out_box_exists(self):
        """A betöltés / másik Windows alatt kiszürkülő elemek osztálya létezzen a lapon (a `.mm-map` már nem volt meg)."""
        with open(UI, encoding='utf-8') as f:
            t = f.read()
        self.assertNotIn('.mm-map{', t)
        self.assertIn('.drv-busy .mm-mapcol', t)
        self.assertIn('class="mm-mapcol"', t)
        self.assertNotIn('setTimeout(loadDrivers', t, 'törlés után egyetlen újratöltés van (refreshDriversIfStale)')


if __name__ == '__main__':
    unittest.main()
