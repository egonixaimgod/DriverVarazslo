"""Letöltések kijelzése (2026-12-23, explicit user decision: *„lássam hogy történik letöltés …
hol tart mennyivel tölt mennyit tölt mit tölt”*, *„ezt mindenhol ahol ilyen van”*): minden letöltés
ugyanazt a mérőt (`dlprogress_core.DownloadMeter`) használja; a felületen a képernyő sarkában álló
kártya mutatja (`onDlProgress`), folyamat közben a folyamatablak."""
import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

import tests  # noqa: F401
from app import common, toollib_core as tl, update_core
from app import dlprogress_core as dp
from app.cli import bridge
from app.common import CommandResult
from app.gui.stress import GuiStressMixin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MB = 1048576


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class MeterTest(unittest.TestCase):
    def setUp(self):
        self.out, self.clock = [], Clock()
        self.m = dp.DownloadMeter('MiniTool', self.out.append, clock=self.clock)

    def _tick(self, sec, done, total=47 * MB):
        self.clock.t += sec
        self.m('download', done, total)

    def test_mit_mennyit_mennyivel_mikorra(self):
        self.m('download', 0, 47 * MB)
        for i in range(1, 5):
            self._tick(1, i * 5 * MB)
        p = self.out[-1]
        self.assertEqual((p['active'], p['name'], p['phase'], p['done'], p['total'], p['percent']),
                         (True, 'MiniTool', 'download', 20 * MB, 47 * MB, 42))
        self.assertAlmostEqual(p['speed'], 5 * MB, delta=MB / 10)
        self.assertAlmostEqual(p['eta'], 27 / 5, delta=0.2)

    def test_a_sebesseg_a_mostani_nem_az_atlag(self):
        """Ha a net közben belassul, a kiírt sebesség is lassuljon (3 mp-es ablak)."""
        self.m('download', 0, 47 * MB)
        for i in range(1, 4):
            self._tick(1, i * 10 * MB)
        for i in range(1, 7):
            self._tick(1, 30 * MB + i * MB // 2)
        self.assertAlmostEqual(self.out[-1]['speed'], MB / 2, delta=MB / 10)

    def test_ritka_nagy_darab(self):
        """A megjelölt Drive-fájl 4 MB-os darabokban, ~8 mp-enként jön: ott is van sebesség."""
        self.m('download', 0, 32 * MB)
        self._tick(8, 4 * MB, 32 * MB)
        self._tick(8, 8 * MB, 32 * MB)
        self.assertAlmostEqual(self.out[-1]['speed'], MB / 2, delta=MB / 20)

    def test_nem_arasztja_el_a_feluletet_de_a_vege_kimegy(self):
        for i in range(1, 101):
            self.clock.t += 0.01
            self.m('download', i * MB, 100 * MB)
        self.assertLessEqual(len(self.out), 5)
        self.assertEqual(self.out[-1]['percent'], 100)

    def test_ismeretlen_meretnel_nincs_szazalek(self):
        self.m('download', 12 * MB, None)
        self.assertIsNone(self.out[-1]['percent'])
        self.assertIsNone(self.out[-1]['eta'])

    def test_uj_csomagnal_a_meres_ujraindul(self):
        m = dp.DownloadMeter('', self.out.append, clock=self.clock)
        m.begin('FurMark', 1, 2)
        m('download', 10 * MB, 10 * MB)
        self.clock.t += 1
        m.begin('Prime95', 2, 2)
        self.clock.t += 1
        m('download', MB, 9 * MB)
        p = self.out[-1]
        self.assertEqual((p['name'], p['idx'], p['count']), ('Prime95', 2, 2))
        self.assertIsNone(p['speed'])

    def test_a_szakaszvaltas_azonnal_kimegy(self):
        self.m('download', MB, 2 * MB)
        self.m.note('verify')
        self.assertEqual(self.out[-1]['phase'], 'verify')
        self.assertIsNone(self.out[-1]['percent'])

    def test_lezaras_a_sajat_kartyajara_szol_es_egyszer(self):
        other = dp.DownloadMeter('Másik', self.out.append)
        self.m('download', MB, 2 * MB)
        self.m.close()
        self.m.close()
        self.assertNotEqual(self.m.id, other.id)
        self.assertEqual([p for p in self.out if not p['active']], [{'active': False, 'id': self.m.id}])

    def test_a_megjelenites_hibaja_nem_allitja_meg_a_letoltest(self):
        def rossz(_p):
            raise RuntimeError('nincs ablak')
        m = dp.DownloadMeter('X', rossz)
        m('download', 1, 2)
        m.note('verify')
        m.close()

    def test_folyamatablak(self):
        ev = []
        m = dp.DownloadMeter('', dp.task_sink(lambda e, d: ev.append((e, d)), 'stress'), clock=self.clock)
        m.begin('FurMark', 2, 4)
        m('download', 4 * MB, 16 * MB)
        self.clock.t += 1
        m('download', 8 * MB, 16 * MB)
        e, d = ev[-1]
        self.assertEqual((e, d['task'], d['current'], d['total'], d['unit']),
                         ('task_progress', 'stress', 8 * MB, 16 * MB, 'bytes'))
        self.assertEqual(d['status'], '⬇️ 2/4 · FurMark letöltése · 4,0 MB/s')
        m.note('verify')
        self.assertTrue(ev[-1][1]['indeterminate'])
        m.close()
        self.assertEqual({x for x, _ in ev}, {'task_progress'})


class F(GuiStressMixin):
    def __init__(self):
        self.ev = []
        self._stresstools_download_lock = threading.Lock()

    def emit(self, e, d=None):
        self.ev.append((e, d))

    def _run(self, *a, **k):
        return CommandResult(0, '', '')


class DownloaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(tl, 'cache_root', return_value=os.path.join(self.tmp, 'csomagok'))
        p.start()
        self.addCleanup(p.stop)

        def dl(run, url, dest, progress_cb=None, **k):
            with zipfile.ZipFile(dest, 'w') as z:
                z.writestr('a.exe', b'MZ' + b'x' * 5000)
            if progress_cb:
                progress_cb(2500, 5000)
                progress_cb(5000, 5000)
            return dest
        p = mock.patch('app.gui.stress.download_with_cert_fallback', side_effect=dl)
        p.start()
        self.addCleanup(p.stop)

    def test_minden_szakasz_latszik(self):
        """A kattintástól az indulásig végig ki van írva, mi történik (terep: a kattintás után 4-5
        mp-ig semmi nem látszott)."""
        f = F()
        dl = dp.card(f.emit, 'FurMark')
        self.assertTrue(f._download_stresstools(progress=dl, keys=['furmark']))
        dl.close()
        phases = []
        for e, d in f.ev:
            if e == 'dl_progress' and d['active'] and d['phase'] not in phases:
                phases.append(d['phase'])
        self.assertEqual(phases, ['check', 'connect', 'download', 'extract', 'verify'])
        self.assertEqual(f.ev[-1], ('dl_progress', {'active': False, 'id': dl.id}))

    def test_tobb_csomagnal_a_program_neve_es_sorszama_is(self):
        f = F()
        f._download_stresstools(progress=f._task_dl_progress('stress'), keys=['furmark', 'prime95'])
        st = [d['status'] for e, d in f.ev if d.get('unit') == 'bytes']
        self.assertTrue(st[0].startswith('⬇️ 1/2 · FurMark letöltése'), st)
        self.assertTrue(st[-1].startswith('⬇️ 2/2 · Prime95 letöltése'), st)

    def test_masik_letoltesre_varas_latszik(self):
        f = F()
        f._stresstools_download_lock.acquire()
        t = threading.Thread(target=f._download_stresstools,
                             kwargs={'progress': dp.card(f.emit, 'FurMark'), 'keys': ['furmark']})
        t.start()
        end = time.monotonic() + 5
        while time.monotonic() < end and not any((d or {}).get('phase') == 'wait' for _, d in f.ev):
            time.sleep(0.01)
        latszik = any((d or {}).get('phase') == 'wait' for _, d in f.ev)
        f._stresstools_download_lock.release()
        t.join(10)
        self.assertTrue(latszik)

    def test_sima_fuggveny_is_jo_folyamatjelzonek(self):
        f, got = F(), []
        self.assertTrue(f._download_stresstools(progress=lambda *a: got.append(a), keys=['furmark']))
        self.assertEqual({a[0] for a in got}, {'download', 'extract'})

    def test_elso_inditasnal_nincs_kulon_ertesites_csak_serultnel(self):
        """A kártya mutatja a letöltést; a 4 mp-es értesítés csak akkor kell, ha oka van (sérült)."""
        f = F()
        f._download_notice('FurMark')({'furmark': 'nincs letöltve'})
        self.assertEqual(f.ev, [])
        f._download_notice('FurMark')({'furmark': 'sérült: a.exe'})
        self.assertEqual(f.ev[0][1]['type'], 'warning')


class SharedDownloaderTest(unittest.TestCase):
    def test_powershell_agon_is_van_haladas(self):
        """Friss Windowson a GitHub-letöltés a PowerShell-ágon megy: ott eddig semmi nem látszott.
        Mérve: a célfájl közben nő a lemezen (48 MB: 9 különböző méret 2,8 mp alatt)."""
        import urllib.error
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        dest, got = os.path.join(tmp, 'x.zip'), []

        def run(cmd, **k):
            with open(dest, 'wb') as fh:
                for _ in range(4):
                    fh.write(b'x' * 100000)
                    fh.flush()
                    time.sleep(0.15)
            return CommandResult(0, 'OK', '')
        with mock.patch('urllib.request.urlopen',
                        side_effect=urllib.error.URLError('CERTIFICATE_VERIFY_FAILED')), \
                mock.patch.object(common, 'DL_WATCH_SECS', 0.05):
            common.download_with_cert_fallback(run, 'https://x/y', dest, progress_cb=lambda d, t: got.append((d, t)))
        self.assertGreaterEqual(len({d for d, _ in got}), 2)
        self.assertEqual({t for _, t in got}, {None})
        self.assertFalse([t for t in threading.enumerate() if t.name == 'dl-watch'])

    def test_copy_stream(self):
        got, out = [], io.BytesIO()
        n = dp.copy_stream(io.BytesIO(b'a' * 600000), out, lambda d, t: got.append((d, t)), 600000)
        self.assertEqual((n, len(out.getvalue()), got[-1]), (600000, 600000, (600000, 600000)))


class EverywhereTest(unittest.TestCase):
    def test_a_programfrissites_is_mutatja(self):
        seen = {}

        def dl(run, url, dest, progress_cb=None, **k):
            seen['cb'] = progress_cb
            raise RuntimeError('elég')
        with mock.patch.object(common, 'download_with_cert_fallback', side_effect=dl):
            cb = lambda d, t: None  # noqa: E731
            with self.assertRaises(RuntimeError):
                update_core.stage_update(lambda m: None, exe_url='https://x/raw/DriverVarazslo.exe',
                                         expect_build=1, progress_cb=cb)
        self.assertIs(seen['cb'], cb)
        self.assertIn('progress_cb=', _src('app/gui/updater.py'))
        self.assertIn('progress_cb=', _src('app/cli/updater.py'))

    def test_nincs_regi_esemeny_es_nezetbe_agyazott_sav(self):
        for rel in ('ui.html', 'app/gui/stress.py', 'app/gui/benchmark.py', 'app/gui/toolsinstall.py',
                    'app/gui/winact.py', 'app/cli/bridge.py'):
            self.assertIsNone(re.search(r'stress_dl_progress|stress-dl', _src(rel)), rel)

    def test_a_katalogus_letoltes_is_mutatja(self):
        src = _src('app/gui/hwscan.py')
        self.assertIn('dlprogress_core.copy_stream(', src)
        self.assertNotIn('shutil.copyfileobj(resp', src)

    def test_a_naplot_nem_arasztja_el(self):
        self.assertIn("'dl_progress'", _src('app/gui/base.py'))

    def test_cli_sav(self):
        calls = []

        class C(bridge.CliBridgeMixin):
            pass
        with mock.patch.object(bridge.ui, 'progress', side_effect=lambda *a, **k: calls.append(a)), \
                mock.patch.object(bridge.ui, 'progress_done', side_effect=lambda: calls.append('vége')):
            C().emit('dl_progress', {'active': True, 'id': 1, 'name': 'FurMark', 'phase': 'download', 'done': 8 * MB,
                                     'total': 16 * MB, 'percent': 50, 'speed': 4 * MB, 'eta': 2, 'idx': 0, 'count': 0})
            C().emit('dl_progress', {'active': False, 'id': 1})
        self.assertEqual(calls[0][:2], (50, 100))
        self.assertIn('FurMark', calls[0][2])
        self.assertIn('4,0 MB/s', calls[0][2])
        self.assertEqual(calls[-1], 'vége')

    @unittest.skipUnless(shutil.which('node'), 'nincs node a gépen')
    def test_kartya_a_feluleten(self):
        r = subprocess.run(['node', os.path.join(ROOT, 'tests', 'dl_card_harness.js'), os.path.join(ROOT, 'ui.html')],
                           capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('MIND RENDBEN', r.stdout)


if __name__ == '__main__':
    unittest.main()
