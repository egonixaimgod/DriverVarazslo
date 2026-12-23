"""2026-12-22, terep: Lenovo 20Q1S1VF00 (Build 467), az 1 kattintásos fix naplója.

1. A gépen lévő Lenovo Vantage a fix KÖZBEN telepített drivert (setupapi:
   C:\\ProgramData\\Lenovo\\Vantage\\AddinData\\LenovoSystemUpdateAddin\\session\\Repository\\n2ia312w\\…).
   Explicit user decision: *„állítsuk le a fix idejére, utána visszakapcsoljuk”* -> app/vendorupd_core.py.
2. A záró jelentés a működő Realtek hangkártyát „nincs meg a gépben”-nek írta: a hangkártya a
   HDAUDIO-buszról az Intel SST-re (INTELAUDIO) került át.
3. A tiszta lap 6 eszközre „a Windows nem távolította el”-t írt, pedig a pnputil sikert jelentett:
   a visszaolvasásig a Windows újra felismerte őket.

A szolgáltatás- és feladatnevek nem a naplóból vannak (ott nem szerepelnek), hanem nyilvános
forrásból: a Lenovo telepítési útmutatója (VantageService mappa) és fórumokra feltöltött
FRST-naplók (LenovoSystemUpdateAddin_WeeklyTask)."""

import contextlib
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from tests.catalog_stub import quiet
from app import devclean_core, overlay_core, vendorupd_core as vu
from app.common import CommandResult
from app.gui import autofix as af


def _q():
    quiet()
    return contextlib.nullcontext()


VS = r'C:\Program Files (x86)\Lenovo\VantageService\4.3.50.0'
QUERY = '\n'.join([
    'SVC|LenovoVantageService|Auto|Running|False|"' + VS + r'\LenovoVantageService.exe"',
    r'SVC|ImControllerService|Auto|Running|False|C:\Windows\Lenovo\ImController\Service\Lenovo.Modern.ImController.exe',
    r'SVC|SUService|Auto|Stopped|True|"C:\Program Files (x86)\Lenovo\System Update\SUService.exe"',
    'TASK|\\Lenovo\\Vantage\\Schedule\\|LenovoSystemUpdateAddin_WeeklyTask|Ready|' + VS + r'\ScheduleEventAction.exe',
    'TASK|\\Lenovo\\Vantage\\Schedule\\|DailyTelemetryTransmission|Disabled|' + VS + r'\ScheduleEventAction.exe',
    'TASK|\\Lenovo\\ImController\\|Lenovo iM Controller Monitor|Ready|C:\\Windows\\system32\\ImController.InfInstaller.exe',
    'PROC|4120|LenovoVantageService.exe|' + VS + r'\LenovoVantageService.exe',
    'PROC|5200|LenovoVantage-(LenovoSystemUpdateAddin).exe|' + VS + r'\LenovoVantage-(LenovoSystemUpdateAddin).exe',
    r'PROC|6300|Setup.exe|C:\ProgramData\Lenovo\Vantage\AddinData\LenovoSystemUpdateAddin\session\Repository\n2ia312w\TMP\Setup.exe',
    r'PROC|7000|Lenovo.Modern.ImController.exe|C:\Windows\Lenovo\ImController\Service\Lenovo.Modern.ImController.exe',
    'DONE'])
DISABLED = '\n'.join([
    'TASK|\\Lenovo\\Vantage\\Schedule\\LenovoSystemUpdateAddin_WeeklyTask|Disabled|',
    'SVC|LenovoVantageService|Disabled|Stopped|',
    'SVC|SUService|Disabled|Stopped|',
    'PROC|4120|LenovoVantageService.exe|0|', 'PROC|5200|LenovoVantage-(LenovoSystemUpdateAddin).exe|0|', 'DONE'])
WEEKLY = '\\Lenovo\\Vantage\\Schedule\\LenovoSystemUpdateAddin_WeeklyTask'


class _StateCase(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(prefix='dv_vu_'), 'allapot.json')

    def tearDown(self):
        if os.path.exists(self.path):
            os.remove(self.path)
        os.rmdir(os.path.dirname(self.path))

    def _run(self, *outs):
        """A hívások szkriptjeit gyűjti; a válaszokat sorban adja."""
        self.scripts = []
        it = iter(outs)

        def run(cmd, **kw):
            self.scripts.append(cmd[-1])
            self.assertIn('timeout', kw)
            return CommandResult(0, next(it), '')
        return run

    def _state(self):
        with open(self.path, encoding='utf-8') as f:
            return json.load(f)

    def _disable(self, *outs):
        with _q():
            return vu.fix_disable(self._run(*(outs or (QUERY, DISABLED))), self.path, exists=lambda p: True)


class SelectTest(unittest.TestCase):
    def test_csak_a_vantage_es_a_system_update(self):
        t = vu.select_targets(vu.parse_query(QUERY))
        self.assertEqual([s['name'] for s in t['services']], ['LenovoVantageService', 'SUService'])
        self.assertEqual([x['full'] for x in t['tasks']], [WEEKLY])          # a már letiltott nem
        self.assertEqual([p['pid'] for p in t['procs']], [4120, 5200])       # ImController nem
        self.assertEqual([p['pid'] for p in t['busy']], [6300])              # futó telepítőt nem lövünk ki

    def test_ures_vagy_idegen_utvonal_soha(self):
        # 2026-12-05: egy üres szűrő a gép MINDEN folyamatát leállította.
        for p in ('', None, ' ', 'C:\\', 'C:\\Windows\\explorer.exe', r'C:\Program Files\Lenovo',
                  r'D:\munka\Lenovo\VantageService\x.exe', r'\Lenovo\VantageService\x.exe',
                  r'C:\Program Files\LenovoX\VantageService\x.exe'):
            self.assertFalse(vu.is_vendor_path(p), p)
        self.assertTrue(vu.is_vendor_path('"' + VS + r'\LenovoVantageService.exe" /x'))

    def test_felbeszakadt_lekerdezes_nem_ures_eredmeny(self):
        self.assertIsNone(vu.parse_query(QUERY.replace('DONE', '')))
        self.assertIsNone(vu.parse_query('ERR|SVC|Access denied\nDONE'))


class FixDisableTest(_StateCase):
    def test_szunetel_es_feljegyzi_az_eredetit(self):
        r = self._disable()
        self.assertEqual(r['problems'], [])
        self.assertTrue(r['changed'])
        st = self._state()
        self.assertEqual(st['services'], [
            {'name': 'LenovoVantageService', 'start': 'Auto', 'delayed': False},
            {'name': 'SUService', 'start': 'Auto', 'delayed': True}])
        self.assertEqual(st['tasks'], [WEEKLY])
        ps = self.scripts[1]
        self.assertIn("-TaskPath '\\Lenovo\\Vantage\\Schedule\\' -TaskName 'LenovoSystemUpdateAddin_WeeklyTask'", ps)
        self.assertNotIn('ImController', ps)
        self.assertNotIn('6300', ps)

    def test_az_allapot_a_tiltas_elott_kerul_lemezre(self):
        seen = []

        def run(cmd, **kw):
            seen.append(os.path.exists(self.path))
            return CommandResult(0, QUERY if len(seen) == 1 else DISABLED, '')
        with _q():
            vu.fix_disable(run, self.path, exists=lambda p: True)
        self.assertEqual(seen, [False, True])

    def test_nem_mentheto_allapotnal_nem_tilt(self):
        with _q():
            r = vu.fix_disable(self._run(QUERY), os.path.join(self.path, 'nincs', 'ilyen.json'), exists=lambda p: True)
        self.assertEqual(len(self.scripts), 1)               # csak a lekérdezés futott le
        self.assertTrue(r['problems'])
        self.assertEqual(r['changed'], [])

    def test_a_visszaolvasas_a_verdikt(self):
        r = self._disable(QUERY, DISABLED.replace('SVC|LenovoVantageService|Disabled|Stopped|',
                                                  'SVC|LenovoVantageService|Auto|Running|Access is denied'))
        self.assertEqual(len(r['problems']), 1)
        self.assertIn('LenovoVantageService', r['problems'][0])

    def test_felbeszakadt_tiltas_problema(self):
        r = self._disable(QUERY, '')
        self.assertTrue(r['problems'])
        self.assertTrue(os.path.exists(self.path))           # a lista megmarad, a végén visszakapcsol

    def test_felbemaradt_elozo_fix_eredetije_nyer(self):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({'services': [{'name': 'LenovoVantageService', 'start': 'Manual', 'delayed': False}],
                       'tasks': ['\\Lenovo\\Vantage\\Schedule\\Regi']}, f)
        self._disable()
        st = self._state()
        self.assertEqual({s['name']: s['start'] for s in st['services']},
                         {'LenovoVantageService': 'Manual', 'SUService': 'Auto'})
        self.assertEqual(st['tasks'], ['\\Lenovo\\Vantage\\Schedule\\Regi', WEEKLY])

    def test_nincs_vantage_nincs_powershell(self):
        run = mock.Mock()
        with _q():
            r = vu.fix_disable(run, self.path, exists=lambda p: False)
        self.assertTrue(r['skipped'])
        run.assert_not_called()

    def test_elbukott_lekerdezes_nem_siker(self):
        r = self._disable('')
        self.assertFalse(r['skipped'])
        self.assertTrue(r['problems'])
        self.assertFalse(os.path.exists(self.path))


class FixRestoreTest(_StateCase):
    OK = '\n'.join(['SVC|LenovoVantageService|Auto|False|', 'SVC|SUService|Auto|True|', 'TASK|' + WEEKLY + '|Ready|', 'DONE'])

    def _restore(self, out):
        self._disable()
        with _q():
            return vu.fix_restore(self._run(out), self.path)

    def test_visszakapcsol_az_eredeti_inditasi_modra(self):
        r = self._restore(self.OK)
        self.assertEqual((len(r['restored']), r['gone'], r['problems']), (3, [], []))
        ps = self.scripts[0]
        self.assertIn("sc.exe config 'LenovoVantageService' start= auto", ps)
        self.assertIn("sc.exe config 'SUService' start= delayed-auto", ps)
        self.assertIn("Enable-ScheduledTask -TaskPath '\\Lenovo\\Vantage\\Schedule\\'", ps)
        self.assertFalse(os.path.exists(self.path))

    def test_letiltva_maradt_nem_siker_a_lista_marad(self):
        r = self._restore(self.OK.replace('SVC|LenovoVantageService|Auto|', 'SVC|LenovoVantageService|Disabled|'))
        self.assertEqual(len(r['problems']), 1)
        self.assertTrue(os.path.exists(self.path))

    def test_nincs_valasz_nem_siker(self):
        r = self._restore('')
        self.assertEqual(len(r['problems']), 3)
        self.assertEqual(r['restored'], [])

    def test_kozben_eltavolitott_program_nem_hiba(self):
        r = self._restore('\n'.join(['SVC|LenovoVantageService|NINCS||', 'SVC|SUService|NINCS||',
                                     'TASK|' + WEEKLY + '|NINCS|', 'DONE']))
        self.assertEqual((r['restored'], len(r['gone']), r['problems']), ([], 3, []))
        self.assertFalse(os.path.exists(self.path))

    def test_nem_tiltott_semmit_nincs_powershell(self):
        run = mock.Mock()
        self.assertEqual(vu.fix_restore(run, self.path)['restored'], [])
        run.assert_not_called()


class UnfinishedChainTest(unittest.TestCase):
    """Ha a lánc félbemaradt (áramszünet, kézi bezárás), a program következő indulása kapcsol vissza."""

    def _start(self, task_out, argv=('exe',), files=('ovl', 'vu')):
        calls = []
        with _q(), mock.patch.object(vu, '_fix_state_path', lambda path=None: 'vu'), \
                mock.patch.object(overlay_core, '_fix_state_path', lambda path=None: 'ovl'), \
                mock.patch.object(vu, 'fix_restore', lambda run, path=None: calls.append('vu')), \
                mock.patch.object(overlay_core, 'fix_restore', lambda run, path=None: calls.append('ovl')):
            run = mock.Mock(return_value=CommandResult(0, task_out, ''))
            vu.restore_unfinished(run, list(argv), exists=lambda p: p in files)
        return calls, run

    def test_nincs_futo_lanc_visszakapcsol(self):
        self.assertEqual(self._start('NINCS')[0], ['ovl', 'vu'])
        self.assertEqual(self._start('NINCS', files=('vu',))[0], ['vu'])

    def test_futo_lancnal_es_bizonytalannal_nem_nyul_hozza(self):
        for out in ('VAN', 'ERR|Access denied', ''):
            self.assertEqual(self._start(out)[0], [], out)

    def test_a_lanc_labain_nem(self):
        calls, run = self._start('NINCS', argv=('exe', '--resume-autofix'))
        self.assertEqual(calls, [])
        run.assert_not_called()

    def test_normal_inditasnal_nincs_powershell(self):
        calls, run = self._start('NINCS', files=())
        self.assertEqual(calls, [])
        run.assert_not_called()

    def test_a_belepesi_pont_mindket_feluleten_hivja(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'driver_tool.py'),
                  encoding='utf-8') as f:
            self.assertEqual(f.read().count('vendorupd_core.restore_unfinished('), 2)


class ChainWiringTest(unittest.TestCase):
    class F(af.GuiAutofixMixin):
        def __init__(self):
            self.logs = []

        def _run(self, *a, **k):
            raise AssertionError('nem futhat')

        def emit(self, ev, d=None):
            self.logs.append((d or {}).get('log', ''))

    def test_a_lanc_ugyanott_szunetelteti_ahol_az_afterburnert(self):
        c = self.F()
        with _q(), mock.patch.object(vu, 'fix_disable', return_value={
                'skipped': False, 'changed': ['x'], 'problems': ['baj'], 'busy': ['Setup.exe']}) as d:
            c._autofix_overlays_off()
        d.assert_called_once()
        t = '\n'.join(c.logs)
        self.assertIn('Lenovo Vantage', t)
        self.assertIn('baj', t)
        self.assertIn('Setup.exe', t)

    def test_a_lanc_vegen_visszakapcsol(self):
        c = self.F()
        with _q(), mock.patch.object(vu, 'fix_restore', return_value={
                'restored': ['LenovoVantageService'], 'gone': [], 'problems': []}) as r:
            c._autofix_overlays_restore()
        r.assert_called_once()
        self.assertIn('Lenovo Vantage visszakapcsolva', '\n'.join(c.logs))

    def test_kivetel_nem_allitja_meg_a_lancot(self):
        c = self.F()
        with _q(), mock.patch.object(vu, 'fix_disable', side_effect=OSError('x')), \
                mock.patch.object(vu, 'fix_restore', side_effect=OSError('y')):
            c._autofix_overlays_off()
            c._autofix_overlays_restore()
        self.assertEqual(sum('⚠️ Lenovo Vantage' in x for x in c.logs), 2)


class GeneratedPowerShellTest(unittest.TestCase):
    def test_ervenyes_powershell(self):
        t = vu.select_targets(vu.parse_query(QUERY))
        state = {'services': [{'name': "O'Neil", 'start': 'Manual', 'delayed': False}], 'tasks': [WEEKLY]}
        scripts = [vu.build_query_ps(), vu.build_disable_ps(t), vu.build_restore_ps(state), vu.RESUME_TASK_PS]
        with tempfile.TemporaryDirectory() as d:
            for i, s in enumerate(scripts):
                with open(os.path.join(d, f'{i}.ps1'), 'w', encoding='utf-8-sig') as f:
                    f.write(s)
            res = subprocess.run(
                ['powershell', '-NoProfile', '-Command',
                 f"foreach ($f in Get-ChildItem '{d}\\*.ps1') {{ $e=$null; "
                 "[void][System.Management.Automation.PSParser]::Tokenize([IO.File]::ReadAllText($f.FullName),[ref]$e); "
                 "$f.Name + '=' + $e.Count }"],
                capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(res.stdout.split(), ['0.ps1=0', '1.ps1=0', '2.ps1=0', '3.ps1=0'], res.stderr)


# ---- 2. A hangkártya buszt váltott, nem tűnt el ----
RTK_HDA = r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA2288&REV_1000\4&213E3EF5&0&0001'
HDMI_HDA = r'HDAUDIO\FUNC_01&VEN_8086&DEV_280B&SUBSYS_80860101&REV_1000\4&213E3EF5&0&0201'
RTK_SST = r'INTELAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA2288&REV_1000\5&1A2B3C4D&0&0001'
PRE = [{'id': RTK_HDA, 'name': 'High Definition Audio hangeszköz'}, {'id': HDMI_HDA, 'name': 'Intel(R) megjelenítő hang'}]


def _node(i, problem=0, present=True):
    return {'id': i, 'present': present, 'problem': problem}


class AudioBusMoveTest(unittest.TestCase):
    def test_az_sst_re_atkerult_hangkartya_nem_eltunt(self):
        gone, bad = af.broken_since(PRE, [_node(RTK_SST)])
        self.assertEqual([d['id'] for d in gone], [HDMI_HDA])     # amit nem látunk, azt továbbra is kiírja
        self.assertEqual(bad, [])

    def test_visszafele_is(self):
        self.assertEqual(af.broken_since([{'id': RTK_SST, 'name': 'Realtek(R) Audio'}], [_node(RTK_HDA)]), ([], []))

    def test_hibakodos_uj_peldany_hibakodos(self):
        gone, bad = af.broken_since(PRE[:1], [_node(RTK_SST, problem=10)])
        self.assertEqual((gone, [(d['id'], c) for d, c in bad]), ([], [(RTK_HDA, 10)]))

    def test_mas_kodek_vagy_mas_gep_nem_ikertestver(self):
        for other in (RTK_SST.replace('DEV_0257', 'DEV_0287'), RTK_SST.replace('17AA2288', '17AA5090'),
                      RTK_SST.replace('FUNC_01', 'DSP_CTLR_DEV_9D71')):
            gone, _ = af.broken_since(PRE[:1], [_node(other)])
            self.assertEqual(len(gone), 1, other)
        self.assertEqual(len(af.broken_since(PRE[:1], [_node(RTK_SST, present=False)])[0]), 1)


# ---- 3. Eltávolított, de a visszaolvasásig újra felismert eszköz ----
CARD = {'id': r'PCI\VEN_10EC&DEV_522A&SUBSYS_228617AA&REV_01\00000001004CE00000', 'parent': 'PCI\\X\\1', 'cls': 'MTD',
        'inf': 'oem30.inf', 'friendly': 'Realtek PCIE CardReader', 'present': True, 'first_install': 133000000000000000}
MEI = dict(CARD, id=r'PCI\VEN_8086&DEV_9DE0&SUBSYS_228617AA&REV_30\3&11583659&0&B0', cls='System', inf='oem56.inf',
           friendly='Intel(R) Management Engine Interface #1')


class RedetectedDeviceTest(unittest.TestCase):
    def _remove(self, after, pre=(CARD, MEI)):
        logs = []
        with _q():
            out = devclean_core.remove_devices(
                lambda cmd, **k: CommandResult(0, 'Device removed successfully.', ''), list(pre),
                ['oem30.inf', 'oem56.inf'], set(), True, lambda: after, log=logs.append)
        return out, '\n'.join(logs)

    def test_uj_peldany_eltavolitva(self):
        # az egyik már új telepítési idővel, a másik még telepítés előtt (nincs ideje)
        out, txt = self._remove([dict(CARD, first_install=134000000000000000), dict(MEI, first_install=None)])
        self.assertEqual(sorted(out['removed']), sorted([CARD['friendly'], MEI['friendly']]))
        self.assertEqual(out['failed'], [])
        self.assertNotIn('nem távolította el', txt)

    def test_ugyanaz_a_peldany_tovabbra_is_sikertelen(self):
        out, txt = self._remove([dict(CARD), dict(MEI, first_install=None)])
        self.assertEqual([f[0] for f in out['failed']], [CARD['friendly']])
        self.assertIn('nem távolította el', txt)

    def test_ismeretlen_elozo_idonel_nem_allit_sikert(self):
        out, _ = self._remove([dict(CARD, first_install=None)], pre=(dict(CARD, first_install=None),))
        self.assertEqual(out['removed'], [])
        self.assertEqual(len(out['failed']), 1)

    def test_az_eszkozfa_olvaso_adja_a_telepitesi_idot(self):
        from app.win32 import _DEVPKEYS
        self.assertEqual(_DEVPKEYS['first_install'], ('83da6326-97a6-4088-9453-a1923f573b29', 101))


if __name__ == '__main__':
    unittest.main()
