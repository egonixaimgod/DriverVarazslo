"""Rendszer karbantartás (2026-12-28, újraépítve): mit töröl, mit nem, mit ír ki.

A legfontosabb szabály, explicit user decision: *„a chrome jelszavakat meg ezeket meg veletlen se tudjam
törölni … alapbol sose legyne bepipalva"*. Minden törlés eldobható mappában fut; a `tests/__init__.py`
védőhálója a valódi gépre mutató célt hibával állítja meg."""
import _winapi
import html as _html
import logging
import os
import re
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest import mock

import tests
from app import sysrepair_core as sr
from app import tempclean_core as tc
from app.common import CMD_TIMEOUT_RETURNCODE
from app.gui.sysrepair import GuiSysRepairMixin
from app.gui.tempclean import GuiTempCleanMixin

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(HERE, '..', 'ui.html')
SECRETS = ('Login Data', 'Login Data For Account', 'Web Data', 'History', 'Bookmarks', 'Preferences', 'Favicons')
FF_SECRETS = ('logins.json', 'key4.db', 'places.sqlite', 'formhistory.sqlite')


def _res(out='', rc=0):
    return types.SimpleNamespace(returncode=rc, stdout=out, stderr='')


class Api(GuiTempCleanMixin, GuiSysRepairMixin):
    """A valódi GUI-mixinek, csonkolt futtatóval és szinkron „háttérszállal"."""

    def __init__(self, root, run=None):
        self.sys_drive, self.target_os_path, self._task_busy, self._cancel_flag = root, None, None, False
        self.events, self.cmds = [], []
        self._answer = run or (lambda cmd: _res('ASKED'))

    def emit(self, name, data):
        self.events.append((name, data))

    def _run(self, cmd, **k):
        self.cmds.append(cmd)
        return self._answer(cmd)

    _run_stoppable = _run

    def _check_cancel(self):
        return self._cancel_flag

    def _safe_thread(self, _name, fn):
        fn()

    def log(self):
        return '\n'.join(d['log'] for n, d in self.events if n == 'task_progress' and d.get('log'))

    def done(self):
        return [d for n, d in self.events if n == 'task_complete'][-1]


class Base(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.root = tempfile.mkdtemp(prefix='dv_tc_')
        self.addCleanup(shutil.rmtree, self.root, True)
        prof = os.path.join(self.root, 'Users', 'teszt')
        self.local, self.roam = os.path.join(prof, 'AppData', 'Local'), os.path.join(prof, 'AppData', 'Roaming')
        self.temp = os.path.join(self.local, 'Temp')
        env = {'USERPROFILE': prof, 'LOCALAPPDATA': self.local, 'APPDATA': self.roam, 'TEMP': self.temp, 'TMP': self.temp,
               'SystemRoot': os.path.join(self.root, 'Windows'), 'ProgramData': os.path.join(self.root, 'ProgramData'),
               'OneDrive': ''}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.bin = {'freed': 0, 'items': 0, 'state': 'already'}
        for name, new in (('empty_recycle_bin', lambda: self.bin), ('_recycle_bin_info', lambda: (0, 0))):
            q = mock.patch.object(tc, name, new)
            q.start()
            self.addCleanup(q.stop)
        self.put(self.temp, 'szemet.tmp')

    def put(self, *parts, data='x' * 10):
        p = os.path.join(*parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write(data)
        return p

    def clean(self, *keys, run=None, **kw):
        """A megadott kategóriák takarítása; minden más kikapcsolva."""
        a = Api(self.root, run)
        for k, v in kw.items():
            setattr(a, k, v)
        a.clean_temp_files({c['key']: c['key'] in keys for c in tc.categories(self.root)})
        return a


class BrowserTest(Base):
    def setUp(self):
        super().setUp()
        self.secrets, self.cookies, self.caches = [], [], []
        for rel in (r'Google\Chrome\User Data\Default', r'Google\Chrome\User Data\Profile 2', r'Microsoft\Edge\User Data\Default'):
            p = os.path.join(self.local, rel)
            self.secrets += [self.put(p, n) for n in SECRETS] + [self.put(p, 'Local Storage', 'leveldb', '1.ldb')]
            self.cookies += [self.put(p, 'Network', 'Cookies'), self.put(p, 'Network', 'Cookies-journal')]
            self.caches += [self.put(p, 'Cache', 'Cache_Data', 'f_1'), self.put(p, 'Code Cache', 'js', 'a')]
        self.secrets.append(self.put(self.local, r'Google\Chrome\User Data', 'Local State'))
        ff = os.path.join(self.roam, r'Mozilla\Firefox\Profiles\abc.default')
        self.secrets += [self.put(ff, n) for n in FF_SECRETS]
        self.cookies += [self.put(ff, 'cookies.sqlite'), self.put(ff, 'cookies.sqlite-wal')]
        self.caches.append(self.put(self.local, r'Mozilla\Firefox\Profiles\abc.default\cache2\entries', 'E1'))

    def left(self, files):
        return [os.path.exists(f) for f in files]

    def test_alapbol_a_bongeszohoz_nem_nyul(self):
        for opts in (None, {}, {'user_temp': True}):
            self.put(self.temp, 'szemet.tmp')
            a = Api(self.root)
            a.clean_temp_files(opts)
            self.assertFalse(os.path.exists(os.path.join(self.temp, 'szemet.tmp')))
            self.assertTrue(all(self.left(self.secrets + self.cookies + self.caches)))

    def test_a_gyorsitotar_nem_jelentkeztet_ki(self):
        self.clean('browser_cache')
        self.assertFalse(any(self.left(self.caches)))
        self.assertTrue(all(self.left(self.secrets + self.cookies)))

    def test_a_suti_torles_sem_viszi_a_jelszavakat(self):
        a = self.clean('browser_cookies')
        self.assertFalse(any(self.left(self.cookies)))
        self.assertTrue(all(self.left(self.secrets + self.caches)))
        self.assertTrue(a.done()['status'].startswith('✅'))

    def test_minden_kategoria_egyutt_is_meghagyja_a_jelszavakat(self):
        self.clean(*[c['key'] for c in tc.categories(self.root) if not c['special']])
        self.assertTrue(all(self.left(self.secrets)))

    def test_futo_bongeszo_kimondva_es_nem_marad_felben(self):
        with open(self.cookies[0]):       # a böngésző fogja: a naplófájlja sem mehet el alóla
            a = self.clean('browser_cookies')
        self.assertTrue(os.path.exists(self.cookies[0]) and os.path.exists(self.cookies[1]))
        self.assertIn('zárd be', a.log())
        self.assertTrue(a.done()['status'].startswith('⚠️'))

    def test_a_figyelmeztetes_kimondja_a_kijelentkezest(self):
        c = {x['key']: x for x in tc.categories(self.root)}
        self.assertIn('ÚJRA BE KELL JELENTKEZNI', c['browser_cookies']['warn'])
        self.assertFalse(c['browser_cookies']['default'] or c['browser_cache']['default'])


class TargetTest(Base):
    def test_veszelyes_celt_elutasit(self):
        prof = os.environ['USERPROFILE']
        for p in ('', '  ', None, 'Temp', '\\Temp', 'C:\\', 'C:', os.environ['SystemRoot'], prof, os.path.dirname(prof),
                  self.local, os.path.join(prof, 'Desktop'), os.path.join(os.environ['SystemRoot'], 'System32')):
            self.assertTrue(tc.refuse_reason(p), p)
        for p in (self.temp, os.path.join(self.root, 'Windows', 'Temp'), os.path.join(self.root, 'Windows.old')):
            self.assertEqual(tc.refuse_reason(p), '', p)

    def test_elallitott_temp_valtozo_nem_viszi_el_a_profilt(self):
        doc = self.put(os.environ['USERPROFILE'], 'Documents', 'szakdolgozat.docx')
        with mock.patch.dict(os.environ, {'TEMP': os.environ['USERPROFILE'], 'TMP': os.environ['USERPROFILE']}):
            a = self.clean('user_temp')
        self.assertTrue(os.path.exists(doc))
        self.assertIn('Nem törlöm', a.log())
        self.assertTrue(a.done()['status'].startswith('⚠️'))

    def test_ures_temp_valtozo_nem_a_munkamappa(self):
        with mock.patch.dict(os.environ, {'TEMP': '', 'TMP': '', 'LOCALAPPDATA': ''}):
            self.assertEqual(tc._temp_folders(), [])

    def test_link_celja_ep_zarolt_fajl_kimarad_a_tobbi_megy(self):
        doc = self.put(self.root, 'kulso', 'fontos.docx')
        _winapi.CreateJunction(os.path.dirname(doc), os.path.join(self.temp, 'link'))
        ro = self.put(self.temp, 'mappa', 'irasvedett.txt')
        os.chmod(ro, 0o444)
        lock = self.put(self.temp, 'mappa', 'zarolt.txt')
        with open(lock):
            a = self.clean('user_temp')
        self.assertTrue(os.path.exists(doc))
        self.assertEqual(os.listdir(self.temp), ['mappa'])
        self.assertEqual(os.listdir(os.path.join(self.temp, 'mappa')), ['zarolt.txt'])
        self.assertIn('1 fájl kimaradt', a.log())
        self.assertTrue(a.done()['status'].startswith('✅'))     # a zárolt temp-fájl normális, nem hiba

    def test_elozo_windows_a_mappa_is_megy_a_tobbi_marad(self):
        self.put(self.root, 'Windows.old', 'Users', 'regi.txt')
        self.put(self.root, '$WINDOWS.~BT', 'Sources', 'install.esd')
        self.put(self.root, 'Windows.older', 'sajat.txt')
        a = self.clean('windows_old')
        self.assertEqual({'Windows.old', '$WINDOWS.~BT', 'Windows.older'} & set(os.listdir(self.root)), {'Windows.older'})
        self.assertEqual([c for c in a.cmds if isinstance(c, list) and c[0] in ('takeown', 'icacls')], [])

    def test_jogatvetel_csak_link_nelkul(self):
        """A `takeown /R` és az `icacls /T` a linken át az élő rendszer jogait írná át (mérve)."""
        for link, want in ((False, ['takeown', 'icacls']), (True, [])):
            old = os.path.join(self.root, 'Windows.old')
            lock = self.put(old, 'a', 'zarolt.txt')
            cmds = []
            real = tc._remove_dir
            if link:
                os.makedirs(os.path.join(self.root, 'elo'), exist_ok=True)
                _winapi.CreateJunction(os.path.join(self.root, 'elo'), os.path.join(old, 'link'))
            with open(lock), mock.patch.object(tc, '_remove_dir', lambda p: False if p.endswith('link') else real(p)):
                r = tc.remove_tree(lambda cmd, **k: cmds.append(cmd[0]), old)
            self.assertEqual(cmds, want)
            self.assertGreaterEqual(r['failed'], 1)


class RunTest(Base):
    def test_a_felhasznaloi_temp_az_utolso(self):
        self.put(self.root, 'Windows', 'Temp', 'a')
        a = Api(self.root)
        a.clean_temp_files({c['key']: c['key'] != 'component_cleanup' for c in tc.categories(self.root)})
        steps = [ln for ln in a.log().split('\n') if ln and ln[0] in '🧹🗑🧩']
        self.assertIn('(felhasználó)', steps[-1])
        self.assertGreater(len(steps), 10)

    def _svc(self, asked=True, back=True):
        def run(cmd):
            s = cmd[-1]
            if 'Start-Service' in s:
                return _res('ASKED' if back else 'NOTRUNNING:bits\nASKED')
            if 'Stop-Service' in s:
                return _res()
            return _res('RUNNING:bits\nASKED' if asked else '')
        return run

    def test_szolgaltatas_visszaindul_hibanal_es_megszakitasnal_is(self):
        f = self.put(self.root, 'Windows', 'SoftwareDistribution', 'Download', 'a.cab')
        a = self.clean('wu_cache', run=self._svc())
        self.assertFalse(os.path.exists(f))
        self.assertIn('Start-Service', a.cmds[-1][-1])
        with mock.patch.object(tc, 'clean_target', side_effect=OSError('baj')):
            a = self.clean('wu_cache', run=self._svc())
        self.assertIn('Start-Service', a.cmds[-1][-1])
        self.assertTrue(a.done()['status'].startswith('⚠️'))

    def test_ismeretlen_szolgaltatas_allapotnal_nem_allit_le(self):
        self.put(self.root, 'Windows', 'SoftwareDistribution', 'Download', 'a.cab')
        a = self.clean('wu_cache', run=self._svc(asked=False))
        self.assertFalse([c for c in a.cmds if 'Stop-Service' in c[-1]])
        self.assertIn('nem kérdezhető le', a.log())

    def test_nem_indult_vissza_kimondva(self):
        a = self.clean('wu_cache', run=self._svc(back=False))
        self.assertIn('NEM indult vissza: bits', a.log())
        self.assertTrue(a.done()['status'].startswith('⚠️'))

    def test_lomtar_nemtudas_nem_ures(self):
        for state, text, icon in (('already', 'Üres volt', '✅'), ('unknown', 'nem mondja meg', '⚠️'), ('partial', 'sem üres', '⚠️')):
            self.bin = {'freed': 0, 'items': 3, 'state': state}
            a = self.clean('recycle_bin')
            self.assertIn(text, a.log())
            self.assertTrue(a.done()['status'].startswith(icon), state)

    def test_lomtar_visszaolvasas(self):
        for infos, want in (([(0, 0)], 'already'), ([(9, 2), (0, 0)], 'ok'), ([(9, 2), (4, 1)], 'partial'),
                            ([(None, None)] * 2, 'unknown')):
            it = iter(infos)
            with mock.patch.object(tc, '_recycle_bin_info', lambda: next(it)), mock.patch.object(tc, 'ctypes'):
                self.assertEqual(tests.REAL_EMPTY_RECYCLE_BIN()['state'], want)

    def test_megszakitas_nem_siker(self):
        a = self.clean('user_temp', 'wer', _cancel_flag=True)
        self.assertTrue(a.done()['status'].startswith('❗'))
        self.assertNotIn('✅', a.log())
        self.assertTrue(os.path.exists(os.path.join(self.temp, 'szemet.tmp')))

    def test_a_program_sajat_fajljait_is_viszi_de_ujraindul(self):
        """Nincs kivétel (1. elv): a futó exe kicsomagolt fájljai is mennek, a program ezt kimondja."""
        own = self.put(self.temp, '_MEI123', 'base_library.zip')
        with mock.patch.object(tc, 'own_runtime_files', lambda: {own}):
            a = self.clean('user_temp')
        self.assertFalse(os.path.exists(own))
        self.assertTrue(a.done()['restart'] and a._tempclean_restart)
        self.assertIn('újraindul', a.log())
        self.assertFalse(self.clean('wer').done()['restart'])

    def test_nem_letezo_es_ures_mas_szoveg(self):
        self.assertIn('nincs ilyen', self.clean('crash_dumps').log())
        os.makedirs(os.path.join(self.root, 'Windows', 'Temp'))
        self.assertIn('Üres volt', self.clean('windows_temp').log())

    def test_haladas_szazalek_es_nem_megy_100_fole(self):
        for i in range(50):
            self.put(self.temp, f'f{i}')
        with mock.patch.object(tc, 'PROGRESS_EVERY', 0):
            a = self.clean('user_temp')
        pct = [d for n, d in a.events if n == 'task_progress' and 'current' in d]
        self.assertTrue(pct and all(d['unit'] == 'percent' and 0 <= d['current'] <= 99 for d in pct))
        self.assertEqual([d['current'] for d in pct], sorted(d['current'] for d in pct))

    def test_felmeres_takaritas_kozben_nem_indul_es_hibanal_szol(self):
        a = Api(self.root)
        a._task_busy = 'tempclean'
        self.assertFalse(a.scan_temp_sizes())
        a._task_busy = None
        with mock.patch('app.gui.tempclean.threading.Thread', lambda target, **k: types.SimpleNamespace(start=target)), \
                mock.patch.object(tc, 'measure_categories', side_effect=ValueError('baj')):
            a.scan_temp_sizes()
        self.assertEqual(a.events[-1][1]['error'], 'baj')
        self.assertFalse(a._tc_scanning)

    def test_meret_nincs_ures_es_olvashatatlan_kulon(self):
        self.put(self.root, 'Windows', 'Temp', 'a', data='12345')
        s = tc.measure_categories(self.root)['sizes']
        self.assertEqual((s['windows_temp']['bytes'], s['windows_temp']['missing']), (5, False))
        self.assertTrue(s['crash_dumps']['missing'])
        with mock.patch.object(tc, 'folder_size', lambda p: (None, None, True)):
            self.assertIsNone(tc.measure_categories(self.root)['sizes']['windows_temp']['bytes'])


class RepairTest(Base):
    OK = ('The type of the file system is NTFS.\r\nStage 1: ...\r\nProgress: 5 of 10 done; Stage: 50%\r\n\r\n'
          'Windows has scanned the file system and found no problems.\r\nNo further action is required.\r\n\r\n'
          ' 249444351 KB total disk space.\r\n')

    def test_chkdsk_verdikt(self):
        self.assertEqual(sr.chkdsk_verdict_text(self.OK),
                         'Windows has scanned the file system and found no problems. No further action is required.')
        for rc, out, icon, text in ((0, self.OK, '✅', 'nincs fájlrendszer-hiba'), (1, self.OK, '✅', 'kijavította'),
                                    (3, 'Access Denied as you do not have sufficient privileges', '⚠️', 'maradt hiba'),
                                    (0, '', '⚠️', 'Nem eldönthető'), (2, self.OK, '⚠️', 'Nem eldönthető'),
                                    (CMD_TIMEOUT_RETURNCODE, '', '⚠️', 'egy óra')):
            a = Api(self.root, lambda cmd: _res(out, rc))
            a.check_system_disk()
            self.assertEqual(a.cmds[0][0::2], ['chkdsk', '/scan'])
            st = a.done()['status']
            self.assertTrue(st.startswith(icon) and text in st, st)

    def test_optimalizalas_csak_a_veget_jelzo_sorral_siker(self):
        """Élőben mérve: a hiba után is 0 a kilépési kód."""
        for out, icon in (('VERBOSE: ok\nDONE', '✅'), ('ERR:Access denied', '⚠️'), ('', '⚠️')):
            a = Api('C:', lambda cmd: _res(out))
            a.optimize_system_disk()
            self.assertTrue(a.done()['status'].startswith(icon), out)
        self.assertIn('-ErrorAction Stop', a.cmds[0][-1])
        self.assertFalse(sr.optimize_volume(None, '')[0])

    def test_rendszerfajl_javitas_bukasa_nem_siker(self):
        from app import wusettings_core as wc
        for probs, icon in (([], '✅'), (['a DISM nem sikerült'], '⚠️')):
            with mock.patch.object(wc, 'dism_restore_health', lambda run, log: list(probs)), \
                    mock.patch.object(wc, 'run_sfc', lambda run, log: []):
                a = Api(self.root)
                a.repair_system_files()
            self.assertTrue(a.done()['status'].startswith(icon))

    def test_masik_lemezen_nem_fut(self):
        a = Api(self.root)
        a.target_os_path = 'D:\\'
        for f in (a.check_system_disk, a.optimize_system_disk, a.repair_system_files, a.clean_temp_files):
            f()
        self.assertEqual(a.cmds, [])
        self.assertTrue(all(n == 'toast' for n, _ in a.events))


class CliTest(Base):
    def flow(self, picked, confirm):
        from app.cli import menu
        said, seen, api = [], {}, mock.Mock(sys_drive=self.root)

        def pick(_p, _n, labels=None, defaults=None):
            seen.update(labels=labels, defaults=defaults)
            return defaults if picked is None else picked
        with mock.patch.multiple(menu.ui, pick_indices=pick, confirm=lambda *a, **k: (said.append('KÉRDÉS'), confirm)[1],
                                 warn=said.append, info=said.append, dim=said.append, write=said.append):
            menu._tempclean_flow(api)
        return api, said, seen

    def test_kerdez_torles_elott_es_a_nem_az_nem(self):
        api, said, _ = self.flow(None, False)
        api.clean_temp_files.assert_not_called()
        self.assertIn('Lomtár', said[said.index('KÉRDÉS') - 1])
        api, _, _ = self.flow(None, True)
        opts = api.clean_temp_files.call_args[0][0]
        self.assertEqual({k for k, v in opts.items() if v}, {'user_temp', 'windows_temp', 'wu_cache', 'recycle_bin'})

    def test_a_suti_figyelmeztetese_itt_is_megjelenik(self):
        i = [c['key'] for c in tc.categories(self.root)].index('browser_cookies')
        _, said, seen = self.flow([i], False)
        self.assertNotIn(i, seen['defaults'])
        self.assertIn('ÚJRA BE KELL JELENTKEZNI', '\n'.join(said[:said.index('KÉRDÉS')]))


class PageTest(unittest.TestCase):
    """A lap sorai a Python kategória-listájából valók: a kettő nem csúszhat szét."""

    def setUp(self):
        with open(UI, encoding='utf-8') as f:
            self.html = f.read()
        i = self.html.index('id="view-tempclean"')
        self.page = self.html[i:self.html.index('class="view"', i + 30)]
        self.cats = tc.categories('C:\\')

    def test_sorok_szovege_alaperteke_es_figyelmeztetese(self):
        self.assertEqual(re.findall(r'id="tci-(\w+)"', self.page), [c['key'] for c in self.cats])
        for c in self.cats:
            k = c['key']
            row = self.page[self.page.index(f'id="tci-{k}"'):]
            row = row[:row.index('</label>')]
            self.assertEqual(' checked' in row, c['default'], k)
            text = _html.unescape(row)
            for part in (c['label'], c['desc'], c['warn']):
                self.assertIn(part, text)
            self.assertEqual(f'id="tcw-{k}"' in row, bool(c['warn']), k)

    def test_js_kulcsok(self):
        def keys(name):
            m = re.search(r'const ' + name + r' = \[([^\]]*)\]', self.html)
            return re.findall(r"'(\w+)'", m.group(1))
        self.assertEqual(keys('TC_KEYS'), [c['key'] for c in self.cats])
        risky = keys('TC_RISKY')
        self.assertEqual(set(risky), {c['key'] for c in self.cats if c['warn'] or c['group'] == 'bongeszo'})
        self.assertFalse([c['key'] for c in self.cats if c['key'] in risky and c['default']])

    def test_a_felulet_harness(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('nincs node')
        r = subprocess.run([node, os.path.join(HERE, 'tempclean_view_harness.js'), UI], capture_output=True, text=True,
                           encoding='utf-8', timeout=60)
        self.assertIn('MINDEN OK', r.stdout, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
