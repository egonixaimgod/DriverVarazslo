"""Szervizprogramok: a telepített állapot felismerése a Program Files mappából
(nyilvántartás nélkül is) és a kijelöltek törlése (mappa + parancsikon, visszaolvasva)."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from app.gui.toolsinstall import GuiToolsInstallMixin


class F(GuiToolsInstallMixin):
    def __init__(self, tmp):
        self.tmp = tmp
        self.events = []

    def emit(self, ev, data):
        self.events.append((ev, data))

    def _tool_install_record_path(self):
        return os.path.join(self.tmp, 'installed_tools.json')

    def _check_cancel(self):
        return False

    vendor = None       # (név, parancs) - a teszt állítja; alapból a mi másolatunk
    stopped = ()

    def _tool_vendor_uninstaller(self, folder):
        return self.vendor

    def _stop_processes_in(self, folder):
        self.events.append(('stop', folder))
        return list(self.stopped)

    def _run(self, cmd, **k):
        self.events.append(('run', cmd))
        if callable(getattr(self, 'on_run', None)):
            self.on_run(cmd)


class ToolsInstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.pf86 = os.path.join(self.tmp, 'pf86')
        self.pf = os.path.join(self.tmp, 'pf')
        self.pub = os.path.join(self.tmp, 'pub')
        for d in (self.pf86, self.pf, os.path.join(self.pub, 'Desktop')):
            os.makedirs(d)
        env = {'ProgramFiles(x86)': self.pf86, 'ProgramFiles': self.pf, 'PUBLIC': self.pub}
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        self.api = F(self.tmp)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _touch(self, *parts):
        p = os.path.join(*parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, 'w').close()
        return p

    def test_detects_folder_without_record(self):
        self._touch(self.pf86, 'FurMark', 'FurMark.exe')
        self._touch(self.pf, 'CPUID', 'CPU-Z', 'cpuz_x64.exe')
        self._touch(self.pf, 'Deep', 'a', 'b', 'prime95.exe')  # túl mély: nem számít
        st = self.api.get_service_tools_status()
        self.assertTrue(st['furmark']['installed'])
        self.assertEqual(st['cpuz']['path'], os.path.join(self.pf, 'CPUID', 'CPU-Z'))
        self.assertFalse(st['prime95']['installed'])

    def test_uninstall_removes_folder_and_shortcut_only(self):
        exe = self._touch(self.pf, 'CPUID', 'CPU-Z', 'cpuz_x64.exe')
        other = self._touch(self.pf, 'CPUID', 'HWMonitor', 'hwmonitor.exe')
        lnk = self._touch(self.pub, 'Desktop', 'CPU-Z.lnk')
        found = self.api._scan_installed_tools(['cpuz', 'aida64'])
        ok, fail, skip = self.api._uninstall_tools_sync(['cpuz', 'aida64'], found, {})
        self.assertEqual((ok, fail, skip), (1, 0, 1))
        self.assertFalse(os.path.exists(exe))
        self.assertFalse(os.path.exists(lnk))
        self.assertTrue(os.path.exists(other))
        self.assertTrue(os.path.isdir(self.pf))

    def test_gyartoi_telepitesnel_a_sajat_eltavolitoja_indul(self):
        # 2026-12-05: a gyártói TeamViewer mappáját a gomb kivágta, a futó szolgáltatás bent maradt.
        exe = self._touch(self.pf, 'TeamViewer', 'TeamViewer.exe')
        svc = self._touch(self.pf, 'TeamViewer', 'TeamViewer_Service.exe')
        self.api.vendor = ('TeamViewer', '"%s" /S' % os.path.join(self.pf, 'TeamViewer', 'uninstall.exe'))
        self.api.on_run = lambda cmd: shutil.rmtree(os.path.join(self.pf, 'TeamViewer'))
        ok, fail, _ = self.api._uninstall_tools_sync(['furmark'], {'furmark': (exe, os.path.dirname(exe))}, {})
        self.assertEqual((ok, fail), (1, 0))
        self.assertIn(('run', self.api.vendor[1]), self.api.events)
        self.assertNotIn('stop', [e[0] for e in self.api.events])      # a mappát nem mi vágtuk ki
        self.assertFalse(os.path.exists(svc))

    def test_megszakitott_gyartoi_eltavolito_nem_siker(self):
        exe = self._touch(self.pf, 'TeamViewer', 'TeamViewer.exe')
        self.api.vendor = ('TeamViewer', 'uninstall.exe')
        ok, fail, _ = self.api._uninstall_tools_sync(['furmark'], {'furmark': (exe, os.path.dirname(exe))}, {})
        self.assertEqual((ok, fail), (0, 1))
        self.assertTrue(os.path.exists(exe))

    def test_bent_maradt_fajl_nem_torolve(self):
        exe = self._touch(self.pf86, 'FurMark', 'FurMark.exe')
        with mock.patch('app.gui.toolsinstall.shutil.rmtree',
                        side_effect=lambda p, onerror: (os.remove(exe), onerror(None, p + '\\x.lock', (None, OSError('zárolva'), None)))):
            ok, fail, _ = self.api._uninstall_tools_sync(['furmark'], {'furmark': (exe, os.path.dirname(exe))}, {})
        self.assertEqual((ok, fail), (0, 1))                         # az exe ugyan eltűnt, a mappa nem
        self.assertTrue(any('❌' in (d or {}).get('log', '') for e, d in self.api.events if e == 'task_progress'))

    def _real_stop(self, folder, procs):
        class G(F):
            _stop_processes_in = GuiToolsInstallMixin._stop_processes_in

            def _run(self, cmd, **k):
                self.events.append(('run', cmd))
                return mock.Mock(stdout='\n'.join(procs), returncode=0)
        g = G(self.tmp)
        names = g._stop_processes_in(folder)
        return names, [e[1] for e in g.events if e[0] == 'run' and e[1][0] == 'taskkill']

    def test_csak_a_programmappa_folyamatait_allitja_le(self):
        # 2026-12-05: idézőjel nélküli útvonal -> üres szűrő -> a gép MINDEN folyamata leállt.
        tc = os.path.join(self.pf86, 'Total Commander')
        procs = [r'4|C:\Windows\System32\csrss.exe', r'612|C:\Windows\explorer.exe',
                 r'777|%s\TOTALCMD64.EXE' % tc, r'778|%s Plus\other.exe' % tc,
                 r'900|%s\RustDesk\rustdesk.exe' % self.pf86]
        names, kills = self._real_stop(tc, procs)
        self.assertEqual(names, ['TOTALCMD64.EXE'])
        self.assertEqual(kills, [['taskkill', '/F', '/PID', '777']])

    def test_program_files_gyokerre_es_idegen_mappara_semmit(self):
        procs = [r'4|C:\Windows\System32\csrss.exe', r'777|%s\X\a.exe' % self.pf86]
        for bad in (self.pf86, self.pf86 + '\\', os.path.join(self.tmp, 'elsewhere'), ''):
            names, kills = self._real_stop(bad, procs)
            self.assertEqual((names, kills), ([], []), bad)

    def test_refuses_folder_outside_program_files(self):
        exe = self._touch(self.tmp, 'elsewhere', 'furmark.exe')
        ok, fail, _ = self.api._uninstall_tools_sync(['furmark'], {'furmark': (exe, os.path.dirname(exe))}, {})
        self.assertEqual((ok, fail), (0, 1))
        self.assertTrue(os.path.exists(exe))


if __name__ == '__main__':
    unittest.main()
