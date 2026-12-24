r"""2026-12-23: a FurMark-mérés összehasonlíthatósága (felhasználói jelzés: *„elégge össze vissza az eredmény
a gpu részen”*). A sorok formátuma élőben mérve (FurMark 1.39.3.0, Intel HD Graphics 530):

  idő szerint   : [FRAMES=11] - [TIME_MS=10000]   (a TIME_MS a KÉRT idő, tehát csak egész képkocka számolható)
  képkocka szerint: [TIME_MS=10650] - [Frames=12]  (a TIME_MS a VALÓDI eltelt idő)

1. Gyenge kártyán 1 képkocka 9% eltérés volt (a ranglistán két egyforma HD 530: 0,9 és 1,1 FPS).
2. A vándorló teszt-SSD-n az előző gép ablakkerete maradt elmentve: a mérés végig rossz képméreten ment.
3. Az összeomlott futás helyett az előző futás sora újra beolvasódott (5 mp ráhagyás a fájl idején).
4. Rossz GPU, visszavett MSAA, levágott kép, akkumulátor, FPS-korlát: csak a naplóba ment, vagy oda sem.
5. Nem teljes értékű mérés nem tölthető fel (*„ne lehessen csalni sehogy sem”*)."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from tests.catalog_stub import quiet
from app import benchmark_core as bc
from app.gui import benchmark as bg

HD530 = 'Intel HD Graphics 530'
R3060 = 'NVIDIA GeForce RTX 3060'


class FakeFurmark:
    """A FurMark.exe utánzata: a kért parancssorból valódi formátumú sort ír a score-fájlba."""

    def __init__(self, exe_dir, fps, frame=(16, 39), screen=(1920, 1080), renderer=HD530, msaa=None, crash=()):
        self.dir, self.fps, self.frame, self.screen = exe_dir, fps, frame, screen
        self.renderer, self.msaa, self.crash, self.cmds = renderer, msaa, set(crash), []

    def __call__(self, cmd, **kw):
        self.cmds.append(cmd)
        arg = dict(a[1:].split('=', 1) for a in cmd[1:] if '=' in a)
        w = min(int(arg['width']) - self.frame[0], self.screen[0])
        h = min(int(arg['height']) - self.frame[1], self.screen[1] - self.frame[1])
        proc = mock.Mock(pid=4242, returncode=0)
        proc.poll.return_value = 0
        if len(self.cmds) in self.crash:
            proc.returncode = proc.poll.return_value = 0xC0000005
            return proc
        if 'max_frames' in arg:
            n = int(arg['max_frames'])
            meres = f"[TIME_MS={int(n / self.fps * 1000)}] - [Frames={n}]"
        else:
            n = int(self.fps * int(arg['max_time']) / 1000)
            meres = f"[FRAMES={n}] - [TIME_MS={arg['max_time']}]"
        with open(os.path.join(self.dir, 'furmark-scores.txt'), 'ab') as fh:
            fh.write((f"{self.renderer} - {meres} - [Resolution={w}x{h}] - [MSAA={self.msaa or arg['msaa']}X] - "
                      f"[Mode=Windowed] - GPU Temp Max=0.0\xb0C - GPU VDDC Current Max=0.0A - FurMark 1.39.3.0 - "
                      f"[Date=Wed Dec 23 17:39:19 2026 ]\r\n").encode('cp1252'))
        return proc


class Bench(bg.GuiBenchmarkMixin):
    def __init__(self, delta=None):
        self._stress_pids, self._bench_cancel, self.delta, self.events = {}, False, delta, []

    def _furmark_delta_load(self):
        return self.delta

    def _furmark_delta_save(self, dx, dy):
        self.delta = (dx, dy)

    def _run(self, cmd, **kw):
        return None

    def emit(self, ev, data):
        self.events.append((ev, data))


class FurmarkCase(unittest.TestCase):
    def setUp(self):
        quiet()
        self.dir = tempfile.mkdtemp(prefix='dv_fm_')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.exe = os.path.join(self.dir, 'FurMark.exe')

    def meres(self, delta=None, work=(1920, 1040), **kw):
        fm = FakeFurmark(self.dir, **kw)
        b = Bench(delta)
        with mock.patch.object(bg.subprocess, 'Popen', fm), \
                mock.patch.object(bg, 'get_work_area', return_value=work):
            res = b._run_furmark_capture(self.exe)
        return res, fm, b


class PrecisionTest(FurmarkCase):
    """Gyenge kártyán is ugyanannyira pontos legyen a szám, mint egy erősön."""

    def test_gyenge_kartya_nem_egesz_kepkockaban(self):
        for valodi in (0.93, 1.04, 1.127, 1.19, 2.46, 6.3):
            with self.subTest(fps=valodi):
                shutil.rmtree(self.dir), os.mkdir(self.dir)
                res, _fm, _b = self.meres(delta=(16, 39), fps=valodi)
                self.assertLess(abs(res['fps'] / valodi - 1), 0.006, res['fps'])

    def test_eros_kartyan_valtozatlan_a_terheles(self):
        res, fm, _b = self.meres(delta=(16, 39), fps=114.13, renderer=R3060)
        self.assertEqual(res['fps'], 114.1)
        self.assertEqual(len(fm.cmds), 3)
        for cmd in fm.cmds:
            self.assertIn('/max_time=10000', cmd)
            self.assertFalse([a for a in cmd if a.startswith('/max_frames')])

    def test_a_kepkocka_szerinti_futas_terhelese_ugyanaz(self):
        _res, fm, _b = self.meres(delta=(16, 39), fps=1.127)
        kapcs = [sorted(a for a in c[1:] if not a.startswith(('/max_time', '/max_frames'))) for c in fm.cmds]
        self.assertEqual(kapcs[0], kapcs[1])
        self.assertEqual(kapcs[0], kapcs[2])


class RenderSizeTest(FurmarkCase):
    """A renderelt kép minden gépen 1024x768, akkor is, ha a mentett keret egy másik gépé."""

    def test_masik_gep_kerete_maradt_az_ssd_n(self):
        for mentett, valodi in (((22, 56), (16, 39)), ((16, 39), (22, 56)), ((0, 0), (16, 39))):
            with self.subTest(mentett=mentett, valodi=valodi):
                shutil.rmtree(self.dir), os.mkdir(self.dir)
                res, fm, b = self.meres(delta=mentett, frame=valodi, fps=74.2, renderer=R3060)
                self.assertEqual(res['resolution'], '1024x768')
                self.assertEqual(b.delta, valodi)
                self.assertLessEqual(len(fm.cmds), 4)

    def test_uj_gep_elso_merese(self):
        res, fm, b = self.meres(delta=None, fps=74.2, renderer=R3060)
        self.assertEqual((res['resolution'], b.delta, len(fm.cmds)), ('1024x768', (16, 39), 3))

    def test_kis_kijelzo_nem_szalad_el_es_jelzi(self):
        res, fm, _b = self.meres(delta=(16, 39), work=(1366, 728), screen=(1366, 768), fps=1.127)
        self.assertNotEqual(res['resolution'], '1024x768')
        self.assertTrue(all('/height=768' in c for c in fm.cmds))
        self.assertTrue([w for w in bc.benchmark_warnings(res) if res['resolution'].replace('x', '×') in w])


class CrashTest(FurmarkCase):
    def test_osszeomlott_futas_nem_olvassa_be_az_elozot(self):
        fm = FakeFurmark(self.dir, fps=74.2, crash={2})
        b = Bench()
        with mock.patch.object(bg.subprocess, 'Popen', fm):
            self.assertIsNotNone(b._run_furmark_once(self.exe, 1040, 807))
            self.assertIsNone(b._run_furmark_once(self.exe, 1040, 807))
            self.assertIsNotNone(b._run_furmark_once(self.exe, 1040, 807))

    def test_minden_futas_elszall(self):
        res, fm, _b = self.meres(delta=(16, 39), fps=74.2, crash=range(1, 9))
        self.assertIsNone(res)
        self.assertLessEqual(len(fm.cmds), 4)


class WarningTest(unittest.TestCase):
    """Ami miatt a szám nem vethető össze másokéval, azt a technikus lássa a képernyőn."""
    JO = {'fps': 74.2, 'all_fps': [73.6, 74.2, 74.0], 'resolution': '1024x768', 'msaa': 8, 'renderer': R3060}

    def setUp(self):
        quiet()

    def figy(self, gpus=(R3060,), battery=False, hz=(60.0, 143.98), nv=None, **kw):
        return bc.benchmark_warnings({**self.JO, **kw}, list(gpus), battery, list(hz), nv)

    def test_hibatlan_meresnel_nincs(self):
        self.assertEqual(self.figy(), [])
        self.assertEqual(bc.benchmark_warnings(dict(self.JO)), [])

    def test_a_beepitett_grafika_mert(self):
        for renderer, gpus in ((HD530, [R3060, 'Intel(R) HD Graphics 530']),
                               ('Intel(R) UHD Graphics 770', ['AMD Radeon RX 6600', 'Intel(R) UHD Graphics 770']),
                               ('AMD Radeon(TM) Graphics', ['AMD Radeon(TM) Graphics', 'NVIDIA GeForce RTX 5060']),
                               ('AMD Radeon 780M Graphics', ['NVIDIA GeForce RTX 4050 Laptop GPU',
                                                             'AMD Radeon 780M Graphics'])):
            with self.subTest(renderer=renderer):
                w = self.figy(renderer=renderer, gpus=gpus)
                self.assertEqual(len(w), 1)
                self.assertIn(renderer, w[0])

    def test_a_jo_kartya_mert_vagy_nem_tudjuk(self):
        for renderer, gpus in (('NVIDIA GeForce RTX 5060', ['AMD Radeon(TM) Graphics', 'NVIDIA GeForce RTX 5060']),
                               ('Radeon RX 460 Graphics', ['Radeon RX 460 Graphics', 'AMD Radeon R7 Graphics']),
                               ('AMD Radeon RX 560', ['AMD Radeon RX 560', 'Intel(R) HD Graphics 630']),
                               ('Intel(R) Arc(TM) B580 Graphics', ['Intel(R) Arc(TM) B580 Graphics',
                                                                   'Intel(R) UHD Graphics 770']),
                               (HD530, ['Intel(R) HD Graphics 530']),
                               (None, [R3060, 'Intel(R) HD Graphics 530'])):
            with self.subTest(renderer=renderer):
                self.assertEqual(self.figy(renderer=renderer, gpus=gpus), [])

    def test_msaa_akku(self):
        self.assertIn('4×', self.figy(msaa=4)[0])
        self.assertIn('akkumulátor', self.figy(battery=True)[0].lower())
        self.assertEqual(self.figy(battery=None), [])

    def test_fps_korlat(self):
        self.assertIn('60 Hz', self.figy(fps=60.0, all_fps=[59.9, 60.0, 59.9])[0])
        self.assertIn('144 Hz', self.figy(fps=143.9, all_fps=[143.9, 143.8, 143.9])[0])
        # Véletlen egybeesés: a korlátozatlan futások szórnak (terep: ~1%).
        self.assertEqual(self.figy(fps=60.0, all_fps=[59.1, 60.0, 59.6]), [])
        self.assertEqual(self.figy(fps=60.0, all_fps=[60.0]), [])

    def test_lehuzott_teljesitmenykorlat(self):
        nv = bc.parse_nvidia_smi('NVIDIA GeForce RTX 3060, 566.36, P0, 61, 118.9, 119.00, 170.00, 1402, 2130, 7300, 4, 16\r\n')
        w = self.figy(nv=nv)
        self.assertEqual(len(w), 1)
        self.assertIn('119', w[0])
        self.assertIn('170', w[0])
        gyari = bc.parse_nvidia_smi('NVIDIA GeForce RTX 3060, 566.36, P0, 61, 168.9, 170.00, 170.00, 1802, 2130, 7300, 4, 16')
        self.assertEqual(self.figy(nv=gyari), [])
        laptop = bc.parse_nvidia_smi('NVIDIA GeForce RTX 4050 Laptop GPU, 566.36, P0, 61, 80.1, [N/A], [N/A], 1802, 2130, 7300, 4, 8')
        self.assertEqual(self.figy(nv=laptop), [])
        self.assertIsNone(bc.parse_nvidia_smi("Field \"power.limit\" is not a valid field to query.\n"))
        self.assertIsNone(bc.parse_nvidia_smi(''))


class ParserTest(unittest.TestCase):
    REGI = ('AMD Radeon RX 6500 XT - [FRAMES=618] - [TIME_MS=10000] - [Resolution=1898x1024] - [MSAA=0X] - '
            '[Mode=Windowed] - GPU Temp Max=0.0\xb0C - GPU VDDC Current Max=43.0A - FurMark 1.39.3.0 - '
            '[Date=Wed Jul 29 16:07:44 2026 ]')
    KEPK = ('Intel HD Graphics 530 - [TIME_MS=10650] - [Frames=12] - [Resolution=1024x768] - [MSAA=8X] - '
            '[Mode=Windowed] - GPU Temp Max=0.0\xb0C - GPU VDDC Current Max=0.0A - FurMark 1.39.3.0 - '
            '[Date=Wed Dec 23 17:40:01 2026 ]')

    def setUp(self):
        quiet()

    def test_mindket_formatum(self):
        r = bc.parse_furmark_scores(self.REGI)
        self.assertEqual((r['fps'], r['score'], r['renderer'], r['msaa']), (61.8, 618, 'AMD Radeon RX 6500 XT', 0))
        k = bc.parse_furmark_scores(self.REGI + '\r\n' + self.KEPK + '\r\n')
        self.assertEqual((k['fps'], k['renderer'], k['resolution'], k['msaa']), (1.127, HD530, '1024x768', 8))

    def test_az_utolso_sor_mezoi_nem_keverednek_a_regivel(self):
        csonka = R3060 + ' - [FRAMES=742] - [TIME_MS=10000] - [Mode=Windowed]'
        r = bc.parse_furmark_scores(self.REGI + '\n' + csonka)
        self.assertEqual((r['fps'], r['resolution'], r['msaa']), (74.2, None, None))


class SuiteTest(FurmarkCase):
    """A teljes gomb: a figyelmeztetés eljut a nézetig, és a valódi MSAA jelenik meg."""

    def futtat(self, battery=False, work=(1920, 1040), delta=(16, 39), b=None, **kw):
        b = b or Bench(delta=delta)
        b._bench_specs = {'gpu': 'Intel UHD Graphics 770, RTX 3060', 'machine_name': 'x',
                          'gpus': ['Intel(R) UHD Graphics 770', R3060]}
        b._kill_running_bench_tools = lambda: []
        b._ensure_bench_exe = lambda name: self.exe
        b._run_cinebench_capture = lambda exe: 4158.0
        b._lock_power_for_stress = b._restore_power_if_idle = lambda: None
        b._task_busy = None

        class Szal:
            def __init__(self, target=None, **k):
                self.start = target
        with mock.patch.object(bg.subprocess, 'Popen', FakeFurmark(self.dir, **kw)), \
                mock.patch.object(bg, 'get_work_area', return_value=work), \
                mock.patch.object(bg, 'on_battery', return_value=battery), \
                mock.patch.object(bg, 'active_refresh_rates', return_value=[60.0]), \
                mock.patch.object(bg.threading, 'Thread', Szal):
            b.run_benchmark_suite()
        return [d for ev, d in b.events if ev == 'benchmark_auto_result'][-1], b

    def test_hibatlan(self):
        r, _b = self.futtat(fps=34.21, renderer=R3060)
        self.assertEqual((r['ok'], r['furmark'], r['warnings']), (True, 34.2, []))
        self.assertIn('8× MSAA', r['furmark_settings'])

    def test_rossz_kartya_akku_es_visszavett_msaa(self):
        r, _b = self.futtat(fps=74.2, renderer='Intel(R) UHD Graphics 770', msaa=4, battery=True)
        self.assertEqual(len(r['warnings']), 3)
        self.assertIn('4× MSAA', r['furmark_settings'])
        self.assertNotIn('8× MSAA', r['furmark_settings'])

    def test_a_ranglistan_a_mert_kartya_all_elol(self):
        _r, b = self.futtat(fps=34.21, renderer=R3060)
        kuldott = self.feltolt(b)
        self.assertEqual(kuldott[0]['gpu'], 'RTX 3060, Intel UHD Graphics 770')

    def feltolt(self, b):
        kuldott = []

        class Szal:
            def __init__(self, target=None, **k):
                self.start = target
        with mock.patch.object(bg.threading, 'Thread', Szal), \
                mock.patch.object(bg, 'core_upload_result', lambda run, e: kuldott.append(e)), \
                mock.patch.object(bg, 'core_fetch_leaderboard', lambda run: {'entries': []}):
            b.upload_benchmark_result('teszt')
        return kuldott

    # --- Csak teljes értékű mérés mehet a ranglistára (explicit user decision, 2026-12-23) ---

    def tiltva(self, r, b, *szovegek):
        self.assertTrue(r['upload_blocked'])
        for s in szovegek:
            self.assertIn(s, ' '.join(r['warnings']))
        b.events.clear()
        self.assertEqual(self.feltolt(b), [])            # a program maga tagadja meg, nem csak a gomb
        self.assertIn(('benchmark_upload_result', {'ok': False}), b.events)
        self.assertTrue([d for ev, d in b.events if ev == 'toast' and d['type'] == 'error'])

    def test_hibatlan_meres_feltoltheto_es_a_mert_szam_megy(self):
        r, b = self.futtat(fps=34.21, renderer=R3060)
        self.assertFalse(r['upload_blocked'])
        k = self.feltolt(b)[0]
        self.assertEqual((k['cinebench'], k['furmark'], k['heaven']), (4158.0, 34.2, 34.2))

    def test_kis_kijelzo_nem_toltheto_fel(self):
        for work, screen in (((800, 560), (800, 600)), ((1024, 728), (1024, 768)), ((1280, 672), (1280, 720)),
                             ((1366, 728), (1366, 768))):
            for delta in (None, (16, 39)):
                with self.subTest(screen=screen, delta=delta):
                    shutil.rmtree(self.dir), os.mkdir(self.dir)
                    r, b = self.futtat(fps=74.2, renderer=R3060, work=work, screen=screen, delta=delta)
                    elore = [d['message'] for ev, d in b.events if ev == 'toast' and 'Nagyobb felbontás kell' in d['message']]
                    self.assertTrue(elore)
                    self.tiltva(r, b, 'Nagyobb felbontás kell', '1920×1080')

    def test_a_kep_epp_nem_fer_ki_a_kerettel(self):
        r, b = self.futtat(fps=74.2, renderer=R3060, work=(1600, 800), screen=(1600, 860), delta=None)
        self.tiltva(r, b, 'Nagyobb felbontás kell')

    def test_nagyobb_kijelzon_ujramerve_mehet(self):
        _r, b = self.futtat(fps=74.2, renderer=R3060, work=(800, 560), screen=(800, 600))
        r, b = self.futtat(fps=74.2, renderer=R3060, b=b)
        self.assertFalse(r['upload_blocked'])
        self.assertEqual(len(self.feltolt(b)), 1)

    def test_nem_teljes_erteku_meres(self):
        for kw, szoveg in ((dict(msaa=4), '4×'), (dict(renderer='Intel(R) UHD Graphics 770'), 'beépített'),
                           (dict(battery=True), 'akkumulátor'), (dict(fps=60.0), '60 Hz'),
                           (dict(crash={2, 3, 4}), 'mérj újra')):
            with self.subTest(**kw):
                shutil.rmtree(self.dir), os.mkdir(self.dir)
                r, b = self.futtat(**{'fps': 74.2, 'renderer': R3060, **kw})
                self.tiltva(r, b, szoveg)

    def test_mas_okbol_rossz_kepmeret(self):
        """Nagy kijelző, de a keret kitanulása után minden futás elszállt: nem a felbontás a hiba."""
        r, b = self.futtat(fps=74.2, renderer=R3060, delta=None, crash={2, 3, 4})
        self.tiltva(r, b, '1008×729')
        self.assertNotIn('Nagyobb felbontás', ' '.join(r['warnings']))

    def test_meres_nelkul_nincs_feltoltes(self):
        b = Bench()
        b._bench_specs = {'gpu': 'x', 'machine_name': 'x'}
        self.assertEqual(self.feltolt(b), [])

    def test_a_felbeszakadt_meres_utan_a_regi_szam_sem_megy(self):
        _r, b = self.futtat(fps=34.21, renderer=R3060)
        self.futtat(fps=34.21, renderer=R3060, crash=range(1, 9), b=b)
        self.assertEqual(self.feltolt(b), [])


class BlockerTest(unittest.TestCase):
    def test_amit_nem_tudunk_ellenorizni_az_nem_mehet_fel(self):
        jo = {**WarningTest.JO, 'exact_runs': 3}
        self.assertEqual(bc.upload_blockers(jo), [])
        self.assertEqual(len(bc.upload_blockers({**jo, 'resolution': None})), 1)
        self.assertEqual(len(bc.upload_blockers({**jo, 'msaa': None})), 1)

    def test_a_lehuzott_teljesitmenykorlat_csak_figyelmeztet(self):
        nv = bc.parse_nvidia_smi('NVIDIA GeForce RTX 3060, 566.36, P0, 61, 118.9, 119.00, 170.00, 1402, 2130, 7300, 4, 16')
        self.assertEqual(bc.upload_blockers(dict(WarningTest.JO)), [])
        self.assertEqual(len(bc.benchmark_warnings(dict(WarningTest.JO), nv=nv)), 1)


class WorkAreaTest(unittest.TestCase):
    def test_a_nagyitas_nem_torzitja(self):
        """Egy nem DPI-tudatos folyamat (CLI) 150%-on 1707x912-t kapott a valódi 2560x1368 helyett: egy Full HD
        laptop így „nem fér ki” lett volna."""
        import ctypes
        from app.win32 import get_work_area
        u = ctypes.WinDLL('user32')
        u.SetThreadDpiAwarenessContext.argtypes, u.SetThreadDpiAwarenessContext.restype = [ctypes.c_void_p], ctypes.c_void_p
        u.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        elozo = u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-1))     # nem DPI-tudatos szál
        try:
            elotte = u.GetThreadDpiAwarenessContext()
            nem_tudatos = get_work_area()
            self.assertEqual(u.GetThreadDpiAwarenessContext(), elotte)   # a szál módja visszaállt
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
            self.assertEqual(nem_tudatos, get_work_area())
        finally:
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(elozo))


class CliUploadTest(unittest.TestCase):
    def futtat(self, eredmeny):
        from app.cli import menu
        api = mock.Mock()
        api._cli_take.return_value = eredmeny
        with mock.patch.object(menu, 'ui') as ui, mock.patch.object(menu, '_sync'):
            ui.confirm.return_value, ui.ask.return_value = True, 'Teszt gép'
            menu._benchmark_flow(api)
        return api, ui

    def test_tiltott_eredmenynel_nevet_sem_ker(self):
        api, ui = self.futtat({'ok': True, 'cinebench': 1, 'furmark': 2, 'warnings': ['x'], 'upload_blocked': True})
        ui.ask.assert_not_called()
        api.upload_benchmark_result.assert_not_called()

    def test_jo_eredmeny_feltoltheto(self):
        api, _ui = self.futtat({'ok': True, 'cinebench': 1, 'furmark': 2, 'warnings': [], 'upload_blocked': False})
        api.upload_benchmark_result.assert_called_once_with('Teszt gép')


class UploadUiTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'nincs node a gépen')
    def test_felulet(self):
        gyoker = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        r = subprocess.run(['node', os.path.join(gyoker, 'tests', 'bench_upload_harness.js'),
                            os.path.join(gyoker, 'ui.html')], capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('MIND RENDBEN', r.stdout)


class SpecsTest(unittest.TestCase):
    def test_virtualis_kijelzo_nem_videokartya(self):
        """A ranglistán „JZFSDisplayDriver Device, RTX 3080” állt."""
        quiet()
        import json
        ki = json.dumps({'CPU': 'AMD Ryzen 7 5800X3D 8-Core Processor', 'GPUS': [
            {'Name': 'JZFSDisplayDriver Device', 'PNPDeviceID': r'ROOT\DISPLAY\0000', 'ConfigManagerErrorCode': 0},
            {'Name': 'NVIDIA GeForce RTX 3080', 'PNPDeviceID': r'PCI\VEN_10DE&DEV_2206\4&1&0&0019',
             'ConfigManagerErrorCode': 0}]})
        with mock.patch.object(bc, 'get_machine_id', return_value='g'):
            s = bc.gather_machine_specs(lambda *a, **k: mock.Mock(stdout=ki))
        self.assertEqual((s['gpu'], s['gpus']), ('RTX 3080', ['NVIDIA GeForce RTX 3080']))


if __name__ == '__main__':
    unittest.main()
