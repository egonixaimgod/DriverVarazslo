"""A Mentés és Visszaállítás nézet átnézése (2026-12-28, explicit user decision: *„nézz át mindent
sorról sorra … csináld meg hogy minden működjön hibátlanul”*). Minden eset egy megtalált hiba:

* a boot-javítás `diskpart`-ja soha nem futott le (`input=` + `stdin=DEVNULL` = ValueError), a
  tartalék `bcdboot` pedig `/s` nélkül a SZERELŐ gépének boot-partícióját írta át;
* a visszaállítás verdiktje a kilépési kód volt, nem a visszaolvasott driver-tár;
* az első bejelentkezéskori szkript nem emelt jogon futott: semmit nem csinált, és örökre ottmaradt;
* egy pendrive gyökerét választva a mentések összeömlöttek, köztük a Windows saját driverei;
* egy félbemaradt mentés teljesnek látszott; az időtúllépéses visszaállítási pont „✅” lett.

Valódi lemezhez, folyamathoz semmi nem nyúl (lásd tests/__init__.py)."""
import io
import json
import os
import shutil
import struct
import subprocess
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

from tests.catalog_stub import quiet
from tests.test_backup_truth import INF_MICRON, _Tmp, _res, _w
from app import backup_core, bcd_core, common, win32, wu_core
from app.gui import backup as gbackup
from app.gui.base import GuiBaseMixin

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(HERE, '..', 'ui.html')


class RunInputTest(unittest.TestCase):
    def test_run_accepts_input(self):
        """A közös `_run` az `input=` mellé `stdin=DEVNULL`-t is adott: a Python erre ValueError-t dob."""
        quiet()
        host = GuiBaseMixin.__new__(GuiBaseMixin)      # az induló karbantartás nélkül
        host._si, host._nw = None, 0
        with mock.patch('app.gui.base.subprocess.run', wraps=subprocess.run) as run:
            r = host._run(['cmd', '/c', 'findstr', 'szia'], input='szia\n')
        self.assertEqual(r.returncode, 0)
        self.assertNotIn('stdin', run.call_args.kwargs)
        with mock.patch('app.gui.base.subprocess.run', return_value=_res()) as run:
            host._run(['cmd', '/c', 'ver'])
        self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)


class DriveLayoutTest(unittest.TestCase):
    """A `IOCTL_DISK_GET_DRIVE_LAYOUT_EX` nyers bájtjai: a boot-partíciót ebből ismerjük fel."""
    EFI = bytes.fromhex('28732ac11ff8d211ba4b00a0c93ec93b')

    def _gpt(self, *types):
        head = struct.pack('<II', 1, len(types)) + b'\0' * 40
        return head + b''.join(
            struct.pack('<IIqqI', 1, 0, (i + 1) << 20, 100 << 20, i + 1) + b'\0' * 4 + t + b'\0' * (144 - 48)
            for i, t in enumerate(types))

    def test_gpt_efi_partition(self):
        lay = win32.parse_drive_layout(self._gpt(b'\x01' * 16, self.EFI))
        self.assertEqual(lay['style'], 'GPT')
        self.assertEqual([(p['number'], p['efi'], p['offset']) for p in lay['partitions']],
                         [(1, False, 1 << 20), (2, True, 2 << 20)])

    def test_mbr_active_partition(self):
        head = struct.pack('<II', 0, 4) + b'\0' * 40
        parts = b''.join(struct.pack('<IIqqI', 0, 0, (i + 1) << 20, size, num) + b'\0' * 4
                         + bytes([typ, active]) + b'\0' * (144 - 34)
                         for i, (typ, active, size, num) in enumerate(
                             [(7, 1, 100 << 20, 1), (7, 0, 500 << 20, 2), (0, 0, 0, 0), (0, 0, 0, 0)]))
        lay = win32.parse_drive_layout(head + parts)
        self.assertEqual(lay['style'], 'MBR')
        self.assertEqual([(p['number'], p['active']) for p in lay['partitions'] if p['length']], [(1, True), (2, False)])


class BootRepairTest(_Tmp):
    """`D:\\` = a javítandó Windows az 1. lemezen, `C:` = a szerelő gépe a 0. lemezen."""
    HOST_ESP = {'path': '\\\\?\\Volume{host}\\', 'mounts': [], 'disk': 0, 'offset': 1, 'length': 9, 'fixed': True}
    HOST_WIN = {'path': '\\\\?\\Volume{c}\\', 'mounts': ['C:\\'], 'disk': 0, 'offset': 2, 'length': 9, 'fixed': True}
    ESP = {'path': '\\\\?\\Volume{esp}\\', 'mounts': [], 'disk': 1, 'offset': 1, 'length': 9, 'fixed': True}
    WIN = {'path': '\\\\?\\Volume{d}\\', 'mounts': ['D:\\'], 'disk': 1, 'offset': 2, 'length': 9, 'fixed': True}

    @staticmethod
    def _part(num, efi=False, active=False):
        return {'number': num, 'offset': num, 'length': 9, 'efi': efi, 'active': active}

    def _repair(self, target_parts, rc=0, files=True, style='GPT', mount_ok=True, sysdrv='C:'):
        vols = [dict(v, mounts=list(v['mounts'])) for v in (self.HOST_ESP, self.HOST_WIN, self.ESP, self.WIN)]
        esp = vols[2]
        layouts = {0: {'style': 'GPT', 'partitions': [self._part(1, efi=True), self._part(2)]},
                   1: {'style': style, 'partitions': target_parts}}
        cmds, logs = [], []

        def mount(path, root):
            if mount_ok:
                next(v for v in vols if v['path'] == path)['mounts'].append(root)
            return mount_ok

        def unmount(root):
            for v in vols:
                v['mounts'] = [m for m in v['mounts'] if m != root]
            return True

        def run(cmd, **k):
            cmds.append((cmd, k.get('input'), [list(v['mounts']) for v in vols]))
            return _res('', rc)
        real_isdir = os.path.isdir
        with mock.patch.object(win32, 'list_volumes', side_effect=lambda: [dict(v, mounts=list(v['mounts'])) for v in vols]), \
                mock.patch.object(win32, 'disk_layout', side_effect=layouts.__getitem__), \
                mock.patch.object(win32, 'mount_volume', side_effect=mount), \
                mock.patch.object(win32, 'unmount_volume', side_effect=unmount), \
                mock.patch.object(bcd_core, '_has_files', return_value=files), \
                mock.patch.object(bcd_core.os.path, 'isdir',
                                  side_effect=lambda p: True if p == 'D:\\Windows' else real_isdir(p)), \
                mock.patch.dict(os.environ, {'SystemDrive': sysdrv}):
            ok = bcd_core.repair_bcd(run, logs.append, 'D:\\')
        return ok, cmds, '\n'.join(logs), esp

    def test_writes_only_the_targets_own_boot_partition(self):
        ok, cmds, log, esp = self._repair([self._part(1, efi=True), self._part(2)])
        self.assertTrue(ok)
        self.assertEqual(len(cmds), 1)
        cmd, _inp, mounts = cmds[0]
        letter = mounts[2][0]                                     # a cél EFI-partíciója kapta a betűjelet
        self.assertEqual(cmd, ['bcdboot', 'D:\\Windows', '/s', letter.rstrip('\\'), '/f', 'UEFI'])
        self.assertEqual(mounts[0], [])                           # a szerelő gépéé nem
        self.assertEqual(esp['mounts'], [])                       # a végén levéve
        self.assertIn('boot-sorrendjét is átírja', log)

    def test_no_boot_partition_on_the_disk_means_hands_off(self):
        for parts, style in (([self._part(2)], 'GPT'), ([self._part(2)], 'MBR')):
            ok, cmds, log, _ = self._repair(parts, style=style)
            self.assertFalse(ok)
            self.assertEqual(cmds, [])
            self.assertIn('BootFixer', log)

    def test_winpe_may_use_the_only_other_internal_boot_partition(self):
        ok, cmds, _log, _ = self._repair([self._part(2)], sysdrv='X:')
        self.assertTrue(ok)
        self.assertEqual(cmds[0][0][:2], ['bcdboot', 'D:\\Windows'])
        self.assertIn('/s', cmds[0][0])

    def test_legacy_disk_uses_bios(self):
        ok, cmds, _log, _ = self._repair([self._part(1, active=True), self._part(2)], style='MBR')
        self.assertTrue(ok)
        self.assertEqual(cmds[0][0][-2:], ['/f', 'BIOS'])

    def test_success_needs_the_code_and_the_files(self):
        esp = [self._part(1, efi=True), self._part(2)]
        self.assertFalse(self._repair(esp, rc=0, files=False)[0])
        ok, cmds, _log, part = self._repair(esp, rc=1)
        self.assertFalse(ok)
        self.assertTrue(all('/s' in c[0] for c in cmds))          # soha nem fut cél nélkül
        self.assertEqual(part['mounts'], [])

    def test_no_letter_means_no_bcdboot(self):
        ok, cmds, _log, _ = self._repair([self._part(1, efi=True), self._part(2)], mount_ok=False)
        self.assertFalse(ok)
        self.assertFalse([c for c in cmds if 'bcdboot' in c[0][0]])
        self.assertTrue(any('select disk 1\nselect partition 1\nassign letter=' in (c[1] or '') for c in cmds))


class NestedBackupsTest(_Tmp):
    def _backup(self, rel, n=1, windows=False, state='kesz'):
        root = os.path.join(self.tmp, 'pendrive', rel)
        for i in range(n):
            _w(os.path.join(root, 'ThirdParty', f'p{i}.inf_amd64_{i}', f'p{i}.inf'), INF_MICRON + f';{rel}{i}')
        if windows:
            _w(os.path.join(root, 'Windows', 'FileRepository', 'usbstor.inf_amd64_b', 'usbstor.inf'), 'x')
        backup_core._write_manifest(root, 'all' if windows else 'thirdparty', 'teszt', n, None, state=state, build=19041)
        return root

    def test_a_folder_of_backups_offers_a_choice(self):
        """A régi kód összeöntötte őket, és a Windows saját drivereit third-party csomagnak vette."""
        a = self._backup('Mentesek\\egy', n=2, windows=True)
        b = self._backup('ketto', state='megszakitva')
        info = backup_core.inspect_backup(os.path.join(self.tmp, 'pendrive'))
        self.assertFalse(info['ok'])
        self.assertEqual(info['packages'], [])
        got = {c['path']: c for c in info['choices']}
        self.assertEqual(set(got), {a, b})
        self.assertEqual((got[a]['count'], got[a]['win_count'], got[a]['warning']), (2, 1, ''))
        self.assertIn('FÉLBEMARADT', got[b]['warning'])

    def test_a_single_backup_below_opens_by_itself(self):
        a = self._backup('Mentesek\\egy')
        info = backup_core.inspect_backup(os.path.join(self.tmp, 'pendrive'))
        self.assertTrue(info['ok'])
        self.assertEqual(info['path'], a)

    def test_the_live_driver_store_is_not_a_backup(self):
        root = self.make_windows('lemez')
        self.assertEqual(backup_core.find_backups(root), [])

    def test_incomplete_backup_is_marked(self):
        info = backup_core.inspect_backup(self._backup('felbe', state='folyamatban'))
        self.assertTrue(info['ok'])
        self.assertIn('FÉLBEMARADT', info['warning'])
        self.assertEqual(info['win_label'], 'Windows 10 · 2004–22H2')

    def test_the_fixs_own_backup_names_what_it_missed(self):
        """A fix és a kézi törlés mentése (`export_drivers_backup`) is kimondja, mi hiányzik belőle."""
        dest = os.path.join(self.tmp, 'driver_backup')

        def run(cmd, **k):
            if 'oem2.inf' in cmd:
                return _res('hiba', 1)
            _w(os.path.join(cmd[-1], 'a.inf'), INF_MICRON)
            return _res('', 0)
        with mock.patch.object(wu_core.shutil, 'disk_usage', return_value=SimpleNamespace(free=10 ** 12)):
            wu_core.export_drivers_backup(run, [{'published': 'oem1.inf'}, {'published': 'oem2.inf'}],
                                          lambda m: None, dest=dest)
        self.assertIn('oem2.inf', backup_core.backup_warning(dest))
        self.assertNotIn('oem1.inf', backup_core.backup_warning(dest))


class InterruptedBackupTest(_Tmp):
    def test_state_is_written_first_and_updated(self):
        root = self.make_windows()
        states = []

        def stream(cmd, *a, **k):
            folder = os.path.dirname(cmd[-1].split(':', 1)[1])
            with open(os.path.join(folder, 'mentes.json'), encoding='utf-8') as f:
                states.append(json.load(f)['allapot'])
            return 0, True                                        # Mégse az export alatt
        with mock.patch.object(backup_core, '_stream_cmd', side_effect=stream):
            r = backup_core.backup_drivers(lambda *a, **k: _res(), lambda m: None, None,
                                           os.path.join(self.tmp, 'cel'), root, 'thirdparty')
        self.assertEqual((r['status'], states), ('cancelled', ['folyamatban']))
        self.assertIn('megszakították', backup_core.backup_warning(r['folder']))

    def test_nothing_to_save_makes_no_folder(self):
        root = self.make_windows()
        for n in ('oem5.inf', 'oem9.inf'):
            os.remove(os.path.join(root, 'Windows', 'INF', n))
        r = backup_core.backup_drivers(lambda *a, **k: _res(), lambda m: None, None,
                                       os.path.join(self.tmp, 'cel'), root, 'thirdparty')
        self.assertEqual((r['status'], r['folder']), ('nothing', None))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'cel')))

    def test_winpe_itself_is_never_backed_up_or_restored(self):
        with mock.patch.dict(os.environ, {'SystemDrive': 'X:'}):
            r = backup_core.backup_drivers(None, lambda m: None, None, self.tmp, None, 'all')
            self.assertEqual(r['status'], 'fail')
            _w(os.path.join(self.tmp, 'm', 'oem1', 'a.inf'), INF_MICRON)
            r = backup_core.restore_drivers(None, lambda m: None, None, None, None, os.path.join(self.tmp, 'm'))
            self.assertEqual(r['status'], 'fail')
            with mock.patch.object(backup_core.os.path, 'isdir', return_value=True):
                self.assertIn('maga a WinPE', backup_core.offline_target_problem('X:\\'))


class RestoreCancelTest(_Tmp):
    def test_cancel_reports_what_is_done_and_cleans_up(self):
        src = os.path.join(self.tmp, 'mentes')
        for i in range(3):
            _w(os.path.join(src, 'ThirdParty', f'p{i}.inf_amd64_{i}', f'p{i}.inf'), INF_MICRON + f';{i}')
        _w(os.path.join(src, 'Windows', 'FileRepository', 'u.inf_amd64_b', 'u.inf'), 'x')
        target = self.make_windows('halott')
        pkgs = [os.path.join(src, 'ThirdParty', f'p{i}.inf_amd64_{i}') for i in range(2)]
        streams, runs = [], []

        def stream(cmd, *a, **k):
            streams.append(cmd)
            folder = next(c.split(':', 1)[1] for c in cmd if c.startswith('/Driver:'))
            shutil.copy(os.path.join(folder, os.listdir(folder)[0]), os.path.join(target, 'Windows', 'INF', 'oem70.inf'))
            return 0, True                                        # az első csomag alatt jött a Mégse
        with mock.patch.object(backup_core, '_stream_cmd', side_effect=stream), \
                mock.patch.object(backup_core.bcd_core, 'repair_bcd') as boot:
            r = backup_core.restore_drivers(lambda c, **k: runs.append(c) or _res(), lambda m: None, None, None, None,
                                            src, target, package_dirs=pkgs)
        self.assertEqual((r['status'], r['tp_done'], r['tp_total'], r['tp_failed']), ('cancelled', 1, 2, []))
        self.assertEqual(len(streams), 1)
        self.assertEqual(runs, [])                                # a Windows-rész már nem indul el
        boot.assert_not_called()
        self.assertFalse(os.path.exists(os.path.join(target, 'DV_Temp')))
        # Ami már felment, azt az első bejelentkezéskor fel kell ismerni.
        self.assertTrue(os.path.isfile(os.path.join(target, 'ProgramData', 'Microsoft', 'Windows', 'Start Menu',
                                                    'Programs', 'Startup', 'auto_pnputil_scan.bat')))
        status, _log = gbackup.GuiBackupMixin._restore_summary(r, True)
        self.assertIn('1/2', status)

    def test_a_dead_windows_stops_the_loop(self):
        """0xC0000142: a Windows nem tud folyamatot indítani - ne próbáljuk végig mind az ötvenet."""
        src = os.path.join(self.tmp, 'mentes')
        for i in range(4):
            _w(os.path.join(src, 'ThirdParty', f'p{i}.inf_amd64_{i}', f'p{i}.inf'), INF_MICRON + f';{i}')
        live = self.make_windows('elo')
        with mock.patch.object(backup_core, '_stream_cmd', return_value=(common.STATUS_DLL_INIT_FAILED, False)) as s, \
                mock.patch.dict(os.environ, {'SystemRoot': os.path.join(live, 'Windows')}):
            r = backup_core.restore_drivers(lambda c, **k: _res(), lambda m: None, None, None, None, src)
        self.assertEqual(s.call_count, 1)
        self.assertEqual((r['status'], len(r['tp_failed'])), ('errors', 4))


class RescanScriptTest(_Tmp):
    @unittest.skipUnless(os.name == 'nt', 'Windows')
    def test_asks_for_elevation_then_deletes_itself(self):
        """Mérve 2026-12-28: nem emelt jogon a `pnputil /scan-devices` „hozzáférés megtagadva” (5)."""
        backup_core._write_rescan_script(self.tmp + '\\', lambda m: None)
        bat = os.path.join(self.tmp, 'ProgramData', 'Microsoft', 'Windows', 'Start Menu', 'Programs', 'Startup',
                           'auto_pnputil_scan.bat')
        with open(bat, 'rb') as f:
            raw = f.read()
        self.assertTrue(raw.isascii())
        self.assertEqual(raw.count(b'\n'), raw.count(b'\r\n'))
        self.assertIn(b'-Verb RunAs', raw)
        # A két ág valódi cmd-vel, ártalmatlan parancsokkal: emelt jogon fut és törli magát, különben nem.
        test = os.path.join(self.tmp, 'proba mappa', 'x.bat')
        os.makedirs(os.path.dirname(test))
        env = dict(os.environ, PUBLIC=os.path.dirname(test))
        for admin in (False, True):
            body = raw.replace(b'fltmc >nul', b'ver >nul' if admin else b'cmd /c exit 1 >nul') \
                .replace(b'pnputil /scan-devices', b'echo LEFUTOTT')
            lines = [b'echo ENGEDELY >> "%LOGFILE%"' if ln.startswith(b'powershell') else ln for ln in body.split(b'\r\n')]
            with open(test, 'wb') as f:
                f.write(b'\r\n'.join(lines))
            subprocess.run(['cmd', '/c', test], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            with open(os.path.join(env['PUBLIC'], 'driver_startup_log.txt'), encoding='mbcs') as f:
                log = f.read()
            self.assertEqual(('LEFUTOTT' in log, os.path.exists(test)), (admin, not admin), log)


class RestorePointTest(unittest.TestCase):
    def test_timeout_is_not_success(self):
        """Az időtúllépés kimenete üres: a régi „nincs benne RPFAIL” feltétel ezt sikernek vette."""
        quiet()

        def run(cmd, **k):
            if 'Checkpoint-Computer' in cmd[-1]:
                self.assertTrue(k.get('timeout'))
                return _res('', common.CMD_TIMEOUT_RETURNCODE)
            return _res('RPOK')
        logs = []
        self.assertEqual(backup_core.create_restore_point(run, logs.append, 'x')[0], 'fail')
        self.assertIn('nem válaszolt', logs[-1])
        self.assertFalse(backup_core.create_restore_point_quick(run, 'x'))

    def test_not_from_winpe(self):
        h = gbackup.GuiBackupMixin()
        h.target_os_path, h.emit, h._safe_thread = None, mock.Mock(), mock.Mock()
        with mock.patch.dict(os.environ, {'SystemDrive': 'X:'}):
            h.create_restore_point()
        h._safe_thread.assert_not_called()
        self.assertIn('WinPE', h.emit.call_args[0][1]['message'])


class ImageExtractTest(_Tmp):
    def test_a_stuck_mount_is_left_alone_and_reported(self):
        """Egy csatolva maradt lemezkép mappáját a régi kód `rmtree`-vel törölte."""
        image = os.path.join(self.tmp, 'install.wim')
        _w(image, 'WIM')

        def stream(cmd, *a, **k):
            mount = next(c for c in cmd if c.startswith('/MountDir:')).split(':', 1)[1]
            _w(os.path.join(mount, 'Windows', 'System32', 'DriverStore', 'FileRepository', 'u.inf_amd64_b', 'u.inf'), 'x')
            _w(os.path.join(mount, 'Windows', 'INF', 'u.inf'), 'x')
            return 0, False
        unmounts, logs = [], []

        def run(cmd, **k):
            if '/Unmount-Image' in cmd:
                unmounts.append(cmd)
                return _res('', 5)
            return _res()
        with mock.patch.dict(os.environ, {'SystemDrive': 'X:'}), \
                mock.patch.object(backup_core, '_stream_cmd', side_effect=stream), \
                mock.patch.object(backup_core.time, 'sleep'):
            r = backup_core.extract_windows_drivers(run, logs.append, None, image, os.path.join(self.tmp, 'ki'), self.tmp)
        self.assertEqual(r['status'], 'ok')
        self.assertEqual(len(unmounts), 3)
        self.assertTrue(any(os.scandir(os.path.join(self.tmp, 'DV_Temp'))))
        self.assertTrue(any('csatolva maradt' in m for m in logs))
        self.assertTrue(os.path.basename(r['folder']).endswith('_Windows_ISO'))


class CompareTest(_Tmp):
    def test_present_and_missing_and_other_windows(self):
        win = self.make_windows('cel')
        src = os.path.join(self.tmp, 'mentes')
        _w(os.path.join(src, 'ThirdParty', 'mtinvme.inf_amd64_aaa', 'mtinvme.inf'), INF_MICRON)
        _w(os.path.join(src, 'ThirdParty', 'mas.inf_amd64_b', 'mas.inf'), INF_MICRON + ';mas')
        _w(os.path.join(src, 'Windows', 'FileRepository', 'u.inf_amd64_b', 'u.inf'), 'x')
        backup_core._write_manifest(src, 'all', 'teszt', 2, 1, build=22621)
        info = backup_core.inspect_backup(src)
        with mock.patch.object(backup_core, 'kernel_build', return_value=19041):
            cmp = backup_core.compare_with_target(info, win)
        self.assertEqual({os.path.basename(k): v for k, v in cmp['present'].items()},
                         {'mtinvme.inf_amd64_aaa': True, 'mas.inf_amd64_b': False})
        self.assertIn('Windows 11 · 22H2–23H2', cmp['version_warning'])
        with mock.patch.object(backup_core, 'kernel_build', return_value=22621):
            self.assertEqual(backup_core.compare_with_target(info, win)['version_warning'], '')
        self.assertIsNone(backup_core.mark_present(info, os.path.join(self.tmp, 'nincs')))   # nem tudjuk

    def test_unreadable_auto_backups_are_not_none_found(self):
        h = gbackup.GuiBackupMixin()
        with mock.patch.object(backup_core, 'list_auto_backups', side_effect=OSError('hozzáférés megtagadva')):
            self.assertIsNone(h.list_auto_backups('D:\\'))


class ProgressTest(unittest.TestCase):
    def test_only_leading_counters_count(self):
        for line, want in (('🧩 [3/58] oem.inf (HP)', (2, 58)), ('💾 1/2 oem5.inf', (0, 2)),
                           ('   50/663 Windows-csomag másolva', (50, 663)),
                           ('Installing 3 of 58 - D:\\a.inf: ok', (3, 58)),
                           ('Visszaolvasva: 3/4 csomag', None), ('Dátum: 07/18/1968', None), ('9/3 x', None)):
            self.assertEqual(backup_core.progress_count(line), want, line)


class CliTest(_Tmp):
    """A CLI a GUI sorrendjével: hova, melyikből, mit."""
    def _api(self, info, auto=()):
        api = mock.Mock()
        api.target_os_path = None
        api.list_auto_backups.return_value = list(auto)
        api.select_directory.return_value = 'P:\\mentesek'
        api.inspect_backup_folder.side_effect = info
        api.check_restore_target.return_value = {'ok': True, 'root': 'D:\\', 'label': 'Windows 10'}
        return api

    def test_offline_restore_takes_the_choice_and_asks_for_boot(self):
        from app.cli import menu
        good = {'ok': True, 'path': 'P:\\mentesek\\egy', 'kind': 'Teljes', 'created': '2026', 'warning': 'HIÁNYOS MENTÉS',
                'win_label': '', 'packages': [{'dir': 'a', 'inf': 'a.inf', 'provider': '', 'version': '', 'name': '',
                                               'cls': '', 'date': ''}], 'windows': None, 'choices': []}
        many = {'ok': False, 'error': 'Ebben a mappában 2 külön mentés van', 'choices': [
            {'path': 'P:\\mentesek\\egy', 'kind': 'Teljes', 'created': 'x', 'count': 1, 'win_count': 0, 'warning': ''},
            {'path': 'P:\\mentesek\\ket', 'kind': 'Teljes', 'created': 'y', 'count': 1, 'win_count': 0, 'warning': ''}]}
        api = self._api([many, good])
        api.compare_backup.return_value = {'present': {'a': True}, 'version_warning': ''}
        asked = []
        with mock.patch.object(menu.ui, 'menu', return_value='2'), mock.patch.object(menu.ui, 'ask', return_value='D:\\'), \
                mock.patch.object(menu.ui, 'pick_indices', side_effect=lambda t, n, **k: asked.append((t, k['labels'])) or [0]), \
                mock.patch.object(menu.ui, 'confirm', side_effect=lambda t, d=None: asked.append((t, d)) or True), \
                mock.patch.object(menu, '_run_screen', side_effect=lambda a, t, fn: fn()), \
                mock.patch.object(menu, '_header'), redirect_stdout(io.StringIO()):
            menu._cli_restore(api)
        api.list_auto_backups.assert_called_once_with('D:\\')     # a CÉL lemezének mentései
        self.assertTrue(any('már fent van' in str(a) for a in asked))
        self.assertIn(False, [d for t, d in asked if 'BCD' in str(t)])   # élő Windowsból alapból nem
        args = api.restore_drivers.call_args[0]
        self.assertEqual(args[0], 'P:\\mentesek\\egy')
        self.assertIn('D:\\', args)

    def test_closing_details_reach_the_console(self):
        from app.cli import bridge
        b = bridge.CliBridgeMixin()
        lines = []
        with mock.patch.object(bridge.ui, 'write', side_effect=lambda t='': lines.append(t)), \
                mock.patch.object(bridge.ui, 'warn', side_effect=lines.append), \
                mock.patch.object(bridge.ui, 'err', side_effect=lines.append), \
                mock.patch.object(bridge.ui, 'ok', side_effect=lines.append):
            b._render_event('task_complete', {'task': 'restore', 'status': '⚠️ kész',
                                              'log': '\n❌ a.inf (nincs a driver-tárban)\n➡️ INDÍTSD ÚJRA a gépet'})
        text = '\n'.join(str(x) for x in lines)
        self.assertIn('a.inf', text)
        self.assertIn('INDÍTSD ÚJRA', text)


class ViewTest(unittest.TestCase):
    def test_view_logic(self):
        """A nézet valódi JS-e DOM-csonkkal: sorrend, késő válaszok, „csak ami hiányzik”, kimenő hívások."""
        node = shutil.which('node')
        if not node:
            self.skipTest('nincs node')
        r = subprocess.run([node, os.path.join(HERE, 'backup_view_harness.js'), UI], capture_output=True,
                           text=True, encoding='utf-8', timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
