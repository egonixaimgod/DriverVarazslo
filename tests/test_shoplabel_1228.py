"""Bolti tábla - a 2026-12-28-i átnézés. Offline: se Word, se nyomtató, se valódi nyomtatási sor.

A sor-adatok a bolt gépén mért értékek (WEBSHOP M775, Microsoft IPP Class Driver: 7 feladat
`Complete` = 0x1000 állapotban, öt napja a sorban; NNG-B1: 0x2012)."""
import json
import os
import shutil
import subprocess
import types
import unittest
from unittest import mock

from app import shoplabel_core as sc
from app.cli import menu
from app.common import CMD_TIMEOUT_RETURNCODE
from app.gui import shoplabel as gui

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(os.path.dirname(HERE), 'ui.html')
WEB = 'WEBSHOP HP LaserJet 700 color MFP M775 [A4F3B7]'
PCT = [('200000', '175000'), ('80000', '70000'), ('140000', '119000'), ('1249990', '999990'), ('40000', '39000'),
       ('100000', '100000'), ('Érdeklődjön', '1000')]
NUM = ['140000', '140 000 Ft', '140.000,-', '140 000.-', '140 000 Ft.-', '140\u00a0000 Ft', 'Érdeklődjön!', '100-200', '-', '']


def job(i, mask=0x1000, age=400000, printer=WEB, doc='Garanciajegy'):
    return {'printer': printer, 'id': i, 'doc': doc, 'mask': mask, 'age': age}


def res(out='', rc=0):
    return types.SimpleNamespace(stdout=out, stderr='', returncode=rc)


class Spooler:
    """A `_run` csonkja: a sor és a nyomtatók; a törlés tényleg kiveszi a feladatot."""

    def __init__(self, jobs=(), stay=(), printers=None, jobs_out=None):
        self.jobs, self.stay, self.printers, self.jobs_out, self.cmds = list(jobs), set(stay), printers, jobs_out, []

    def __call__(self, cmd, **kw):
        ps = cmd[-1]
        self.cmds.append(cmd)
        if 'Remove-PrintJob' in ps:
            self.jobs = [j for j in self.jobs if f"-ID {j['id']} " not in ps or j['id'] in self.stay]
            return res()
        if 'Win32_PrintJob' in ps:
            return res(json.dumps(self.jobs) if self.jobs_out is None else self.jobs_out)
        if 'Win32_Printer' in ps:
            return res(self.printers)
        raise AssertionError(f'váratlan parancs: {cmd}')


class CoreTest(unittest.TestCase):
    def test_a_szazalek_fel_felfele(self):
        self.assertEqual(sc.sale_percent('200000', '175000'), 13)      # 12,5
        self.assertEqual(sc.sale_percent('40000', '39000'), 3)         # 2,5

    def test_arformak(self):
        for s in ('140.000,-', '140 000.-', '140 000 Ft.-', '140 000 Ft', '140\u00a0000 Ft'):
            self.assertEqual(sc.format_price(s), '140 000 Ft', s)
        self.assertEqual(sc.format_price('100-200'), '100-200')

    def test_elbukott_nyomtato_lekerdezes_nem_ures_lista(self):
        self.assertIsNone(sc.list_printers(lambda c, **k: res('ERR|A nyomtatásisor-kezelő nem fut')))
        self.assertIn("catch { 'ERR|'", sc.PRINTERS_PS)
        self.assertEqual(sc.list_printers(lambda c, **k: res('')), [])

    def test_eltavolitas_alatti_nyomtato(self):
        out = json.dumps([{'Name': 'NNG-B1', 'Default': False, 'WorkOffline': False, 'PrinterState': 1030},
                          {'Name': 'BOLT', 'Default': True, 'WorkOffline': False, 'PrinterState': 0}])
        got = {p['name']: p['removing'] for p in sc.list_printers(lambda c, **k: res(out))}
        self.assertEqual(got, {'NNG-B1': True, 'BOLT': False})

    def test_beragadt_feladat(self):
        jobs = [job(21), job(22, age=60), job(23, mask=0x1010), job(24, mask=0x1002), job(75, mask=0x2012, printer='NNG-B1'),
                job(76, mask=0x3000), job(30, mask=0x80, printer='BOLT')]
        self.assertEqual([j['id'] for j in sc.stuck_jobs(jobs)], [21, 30])
        self.assertEqual([j['id'] for j in sc.stuck_jobs(jobs, WEB)], [21])

    def test_sor_lekerdezes(self):
        self.assertEqual(sc.list_jobs(Spooler([job(1)])), [job(1)])
        self.assertEqual(sc.list_jobs(Spooler(jobs_out='')), [])
        self.assertEqual(sc.list_jobs(Spooler(jobs_out=json.dumps(job(5)))), [job(5)])
        self.assertIsNone(sc.list_jobs(Spooler(jobs_out='ERR|nem fut')))
        self.assertIsNone(sc.list_jobs(Spooler(jobs_out='{"id": ')))

    def test_a_torles_verdiktje_a_visszaolvasas(self):
        with mock.patch.object(sc.time, 'sleep'):
            s = Spooler([job(21), job(23), job(40, mask=0x10)], stay={23})
            self.assertEqual(sc.clear_jobs(s, [job(21), job(23)]), (1, 1))
            self.assertEqual([j['id'] for j in s.jobs], [23, 40])
            self.assertEqual(sc.clear_jobs(Spooler(jobs_out='ERR|x'), [job(21)]), (0, None))

    def test_idezojeles_nyomtatonev(self):
        s = Spooler([job(3, printer="Bolt 'elöl'")])
        sc.clear_jobs(s, s.jobs)
        self.assertIn("-PrinterName 'Bolt ''elöl''' -ID 3 ", s.cmds[0][-1])

    def test_word_pid(self):
        p = sc.parse_word_print_output('DEFAULT|A\nWORDPID|4321\nPAGES|2\n')
        self.assertEqual((p['word_pid'], p['pages'], p['ok']), (4321, 2, False))


@unittest.skipUnless(os.name == 'nt', 'Windows kell')
class PowerShellTest(unittest.TestCase):
    def test_a_hosszabb_nevu_masik_nyomtato_nem_jo(self):
        """A generált szkript SAJÁT sorai, kitalált nyomtatólistával (nyomtató nélkül)."""
        ps = sc.build_word_print_ps('C:\\x.docx', 'HP M775')
        i = ps.index('$longer = ')
        body = ps[i:ps.index("$stage = 'print'", i)].replace('return', '')
        cases = [("HP M775 az Ne01:-en", "'HP M775','HP M775 UPD'", False), ("HP M775 UPD az Ne02:-n", "'HP M775','HP M775 UPD'", True),
                 ("HP M775", "'HP M775'", False), ("BOLT on Ne03:", "'HP M775','BOLT'", True)]
        script = "$printer='HP M775'; " + ''.join(f"\n$ap='{ap}'; $names=@({names})\n{body}\n'--'" for ap, names, _b in cases)
        out = subprocess.run(['powershell', '-NoProfile', '-Command', script], capture_output=True, text=True, timeout=60).stdout
        got = ['ERR|printer' in part for part in out.split('--')[:-1]]
        self.assertEqual(got, [b for _a, _n, b in cases], out)

    def test_szintaxis(self):
        for ps in (sc.build_word_print_ps('C:\\x.docx', "Bolt 'elöl'"), sc.JOBS_PS, sc.PRINTERS_PS):
            r = subprocess.run(['powershell', '-NoProfile', '-Command', "$e=$null; [void][System.Management.Automation.PSParser]::Tokenize("
                                "[Console]::In.ReadToEnd(), [ref]$e); $e.Count"], input=ps, capture_output=True, text=True,
                               encoding='oem', errors='replace', timeout=60)
            self.assertEqual(r.stdout.strip(), '0', ps[:80])


class Api(gui.GuiShopLabelMixin):
    def __init__(self, run):
        self._run, self.events = run, []

    def emit(self, name, data=None):
        self.events.append((name, data))

    def _shoplabel_settings(self, update=None):
        return {'printer': WEB}


class MixinTest(unittest.TestCase):
    def test_info_a_beragadt_feladatokkal(self):
        pr = json.dumps([{'Name': WEB, 'Default': False, 'WorkOffline': False, 'PrinterState': 0},
                         {'Name': 'BOLT', 'Default': True, 'WorkOffline': False, 'PrinterState': 0}])
        i = Api(Spooler([job(n) for n in range(7)], printers=pr)).get_shop_label_info()
        self.assertEqual([(p['name'], p['stuck']) for p in i['printers']], [('BOLT', 0), (WEB, 7)])

    def test_elbukott_lista_nem_felejti_el_a_nyomtatot(self):
        i = Api(Spooler(printers='ERR|x')).get_shop_label_info()
        self.assertTrue(i['printers_error'])
        self.assertEqual(i['last_printer'], WEB)

    def test_sor_takaritas(self):
        with mock.patch.object(sc.time, 'sleep'):
            a = Api(Spooler([job(1), job(2), job(3, printer='BOLT')]))
            self.assertEqual(a.clear_print_queue(WEB), {'ok': True, 'left': 0, 'message': '2 kész feladat törölve a sorból'})
            self.assertEqual([j['id'] for j in a._run.jobs], [3])
            self.assertFalse(Api(Spooler(jobs_out='ERR|x')).clear_print_queue(WEB)['ok'])

    def watch(self, *states):
        run, states = Spooler(), list(states)
        a = Api(run)
        clock = [0.0]

        def sleep(sec):
            clock[0] += sec
            run.jobs = states.pop(0) if len(states) > 1 else states[0]
        with mock.patch.object(gui, 'time', types.SimpleNamespace(sleep=sleep, monotonic=lambda: clock[0])):
            a._shoplabel_watch(WEB)
        self.assertFalse([c for c in run.cmds if 'Remove-PrintJob' in c[-1]], 'a követő semmit nem törölhet')
        return a

    def test_a_koveto_kiirja_az_elakadast(self):
        doc = 'Microsoft Word - bolti_tabla_utolso.docx'
        a = self.watch([job(9, 0x10, 5, doc=doc)], [job(9, 0x50, 15, doc=doc)])
        self.assertEqual([e for e, _d in a.events], ['shoplabel_queue'])
        self.assertIn('kifogyott a papír', a.events[0][1]['message'])

    def test_a_koveto_kesz_feladatnal_es_mas_program_hibajanal_csendes(self):
        doc = 'Microsoft Word - bolti_tabla_utolso.docx'
        self.assertEqual(self.watch([]).events, [])
        self.assertEqual(self.watch([job(9, doc=doc)]).events, [])
        self.assertEqual(self.watch([job(1, 0x2, doc='Garanciajegy')]).events, [])
        self.assertEqual(self.watch([job(9, 0x10, doc=doc)]).events, [])       # végig nyomtat: a plafon zárja

    def run_print(self, out, rc=0):
        a = Api(None)
        cmds = []

        def run(cmd, **kw):
            cmds.append(cmd)
            return res(out, rc) if cmd[0] == 'powershell' else res()
        a._run = run
        with mock.patch.object(gui.sc, 'fill_template', return_value=b'x'), mock.patch.object(gui.sc, 'word_installed', return_value=True), \
                mock.patch.object(a, '_shoplabel_dir', return_value=self.tmp, create=True):
            return a._shoplabel_print_sync([{'name': 'A'}, {'name': 'B'}], WEB), cmds

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_idotullepesnel_a_sajat_word_all_le(self):
        r, cmds = self.run_print('DEFAULT|A\nWORDPID|4321\n', CMD_TIMEOUT_RETURNCODE)
        self.assertFalse(r['ok'])
        self.assertEqual([c for c in cmds if c[0] == 'taskkill'],
                         [['taskkill', '/F', '/PID', '4321', '/FI', 'IMAGENAME eq WINWORD.EXE']])
        r, cmds = self.run_print('DEFAULT|A\n', CMD_TIMEOUT_RETURNCODE)
        self.assertFalse([c for c in cmds if c[0] == 'taskkill'], 'ismeretlen PID: semmit nem lövünk le')

    def test_idotullepes_a_kikuldes_utan_nem_bukas(self):
        r, _c = self.run_print('WORDPID|4321\nPAGES|2\nPRINTER|X\nOK\n', CMD_TIMEOUT_RETURNCODE)
        self.assertTrue(r['ok'], r)

    def test_megvaltozott_alapertelmezett_a_kepernyon(self):
        r, _c = self.run_print('DEFAULT|BOLT\nPAGES|2\nOK\nDEFAULT_AFTER|WEBSHOP\n')
        self.assertTrue(r['ok'])
        self.assertIn('alapértelmezett nyomtatója megváltozott: BOLT helyett WEBSHOP', r['message'])
        r, _c = self.run_print('DEFAULT|BOLT\nPAGES|2\nOK\nDEFAULT_AFTER|BOLT\n')
        self.assertNotIn('megváltozott', r['message'])


class CliTest(unittest.TestCase):
    """A CLI menete a valódi `_shoplabel_flow`-val; a kérdésekre előre megadott válaszok jönnek."""

    def flow(self, asks, confirms, results=(), info=None):
        said, printed, results = [], [], list(results)
        asks, confirms = iter(asks), iter(confirms)
        base = {'word_installed': True, 'template_found': True, 'printers_error': False, 'last_printer': '',
                'printers': [{'name': WEB, 'stuck': 0, 'offline': True}]}
        base.update(info or {})

        def ask(prompt, default='', **k):
            said.append(prompt)
            return next(asks)

        def confirm(prompt, default=False):
            said.append(prompt)
            return next(confirms)

        def pick(prompt, n, labels=None, single=False):
            said.append(labels[0])
            return [0]

        def print_labels(machines, printer):
            printed.append(json.loads(json.dumps(machines)))
            return {'started': True}
        api = types.SimpleNamespace(get_shop_label_info=lambda: base, print_shop_labels=print_labels, _cli_reset_events=lambda: None,
                                    _cli_take=lambda e: results.pop(0) if results else None,
                                    clear_print_queue=mock.Mock(return_value={'ok': True, 'left': 0, 'message': 'ok'}))
        names = {n: (lambda t='', *a: said.append(str(t))) for n in ('write', 'title', 'err', 'ok', 'info', 'dim', 'warn')}
        ui = types.SimpleNamespace(ask=ask, confirm=confirm, pick_indices=pick, pause=lambda *a: None, **names)
        with mock.patch.object(menu, 'ui', ui), mock.patch.object(menu, '_header'), \
                mock.patch.object(menu, '_sync', lambda _api, fn, *a: fn(*a)):
            menu._shoplabel_flow(api)
        return said, printed, api

    def machine(self, name='Gép'):
        n = len(sc.fields_for(sc.KIND_DESKTOP))
        return [name] + ['=x'] * n + ['140000']

    def test_kotelezo_mezobol_ki_lehet_lepni(self):
        said, printed, _a = self.flow([''], [False, False])        # asztali; üres név; nem folytatja
        self.assertEqual(printed, [])
        self.assertTrue(any('Megszakítva' in s for s in said), said)

    def test_hosszu_sor_utan_csak_azt_kerdezi_ujra(self):
        asks = self.machine('Nagyon hosszú gépnév') + self.machine() + ['Rövid']
        conf = [False, False, False] * 2 + [True]
        bad = {'ok': False, 'long_fields': [{'machine': 1, 'key': 'name', 'length': 20, 'max': 5}]}
        said, printed, _a = self.flow(asks, conf, [bad, {'ok': True}])
        self.assertEqual([m[0]['name'] for m in printed], ['Nagyon hosszú gépnév', 'Rövid'])
        self.assertEqual(printed[0][1], printed[1][1])
        self.assertTrue(any('(offline)' in s for s in said))

    def test_beragadt_sor_csak_igenre_torlodik(self):
        inf = {'printers': [{'name': WEB, 'stuck': 7}]}
        for yes in (False, True):
            _s, printed, api = self.flow(self.machine() + self.machine(), [False, False, False] * 2 + [yes], [{'ok': True}], inf)
            self.assertEqual(api.clear_print_queue.called, yes)
            self.assertEqual(len(printed), 1)

    def test_elbukott_lista_nem_nincs_nyomtato(self):
        said, _p, _a = self.flow([], [], info={'printers': [], 'printers_error': True})
        self.assertTrue(any('nem sikerült lekérdezni' in s for s in said), said)
        said, _p, _a = self.flow([], [], info={'template_found': False})
        self.assertTrue(any('sablonja hiányzik' in s for s in said), said)

    def test_a_cli_nem_var_a_kovetore(self):
        from app.cli.api import CliApi
        self.assertFalse(CliApi.SHOPLABEL_WATCH)


class ViewTest(unittest.TestCase):
    def test_nezet(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('nincs node')
        shared = json.dumps({'pct': [[o, n, sc.sale_percent(o, n)] for o, n in PCT], 'num': [[s, sc.price_number(s)] for s in NUM]})
        r = subprocess.run([node, os.path.join(HERE, 'shoplabel_view_harness.js'), UI, shared], capture_output=True,
                           text=True, encoding='utf-8', timeout=60)
        self.assertIn('MINDEN OK', r.stdout, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
