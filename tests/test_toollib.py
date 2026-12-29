"""Szervizprogramok könyvtára (2026-10-30): programonkénti csomagok, GitHub / Drive forrás,
a licences programok soha nem a nyilvános GitHubról, és a letöltő csak a kért csomagot hozza."""
import os
import re
import shutil
import tempfile
import threading
import unittest
import zipfile
import zlib
from unittest import mock

import tests  # noqa: F401
from app import toollib_core as tl
from app.benchmark_defs import BENCH_TOOLS
from app.gui import stress as stress_mod
from app.gui.stress import GuiStressMixin
from app.ramtest_core import RAMTEST_TOOLS
from app.stress_defs import STRESS_TOOLS

# A Sergei-csomagokból jött, licenckulcsos (vagy nem bizonyítottan ingyenes) programok:
# ezek NEM kerülhetnek a nyilvános GitHub-kiadásba.
LICENSED = {'aida64', 'hdsentinel', 'treesize', 'teracopy', 'totalcmd', 'wlu',
            'macrium', 'partitionwizard', 'occt', 'thaiphoon'}
INTERNAL = ['smartctl', 'sumatrapdf', 'hpdriver']


class Catalog(unittest.TestCase):
    def test_minden_programnak_van_csomagja(self):
        for k in list(STRESS_TOOLS) + list(BENCH_TOOLS) + list(RAMTEST_TOOLS) + INTERNAL:
            self.assertIsNotNone(tl.package_for(k), k)

    def test_licences_programok_csak_drive_rol(self):
        drive = {p for p, (src, _) in tl.PACKAGES.items() if src == tl.SOURCE_DRIVE}
        self.assertEqual(drive, LICENSED)

    def test_felulet_drive_jelolese_egyezik(self):
        with open(os.path.join(os.path.dirname(__file__), '..', 'ui.html'), encoding='utf-8') as f:
            ui = f.read()
        block = ui[ui.index('const SERVICE_TOOLS = ['):]
        block = block[:block.index('];')]
        keys = re.findall(r"\{key:'(\w+)'", block)
        drive_ui = set(re.findall(r"\{key:'(\w+)'[^\n]*drive:true", block))
        self.assertEqual(set(keys), set(STRESS_TOOLS))
        self.assertEqual(drive_ui, {k for k in keys if tl.package_source(tl.package_for(k)) == tl.SOURCE_DRIVE})

    def test_bluescreenview_a_konyvtarban(self):
        """2026-12-21 (explicit user decision): BlueScreenView (NirSoft) a könyvtárban. Ingyenes,
        a GitHub `programok` kiadásból jön, a hivatalos zip VÁLTOZATLANUL (a licence csak így
        engedi a terjesztést), és a felületen is van kártyája egy csoportban."""
        self.assertEqual(tl.package_source(tl.package_for('bluescreenview')), tl.SOURCE_GITHUB)
        self.assertEqual(STRESS_TOOLS['bluescreenview'], ('BlueScreenView', ['bluescreenview.exe']))
        with open(os.path.join(os.path.dirname(__file__), '..', 'ui.html'), encoding='utf-8') as f:
            ui = f.read()
        groups = ui[ui.index('const TOOL_GROUPS = ['):]
        groups = groups[:groups.index('];')]
        self.assertIn("'bluescreenview'", groups)
        self.assertIn('bluescreenview:', ui[ui.index('const TOOL_ICON_IMG = {'):])

    def test_thaiphoon_burner_a_konyvtarban(self):
        """2026-12-23 (explicit user decision): a Thaiphoon Burner vissza a könyvtárba. A letölthető
        példány DEMO (a teljes változat fizetős), terjesztési engedély nincs a csomagban, ezért a
        Drive-ról jön. A benchmark előtt és a „Minden teszt bezárása” gombnál a többi
        szervizprogrammal együtt be kell zárni."""
        from app.benchmark_defs import BENCH_PRE_KILL_IMAGES
        from app.stress_defs import STRESS_KILL_IMAGES
        self.assertEqual(tl.package_source(tl.package_for('thaiphoon')), tl.SOURCE_DRIVE)
        self.assertEqual(STRESS_TOOLS['thaiphoon'], ('Thaiphoon Burner', ['thaiphoon.exe']))
        self.assertIn('thaiphoon.exe', [i.lower() for i in STRESS_KILL_IMAGES])
        self.assertIn('thaiphoon', [i.lower() for i in BENCH_PRE_KILL_IMAGES])
        with open(os.path.join(os.path.dirname(__file__), '..', 'ui.html'), encoding='utf-8') as f:
            ui = f.read()
        self.assertIn('thaiphoon:', ui[ui.index('const TOOL_ICON_IMG = {'):])

    def test_minden_kartya_egy_csoportban(self):
        """Egy csoportba nem sorolt program kártyája nem jelenne meg a nézetben."""
        with open(os.path.join(os.path.dirname(__file__), '..', 'ui.html'), encoding='utf-8') as f:
            ui = f.read()
        groups = ui[ui.index('const TOOL_GROUPS = ['):]
        groups = groups[:groups.index('];')]
        grouped = re.findall(r"'(\w+)'", groups[groups.index('['):])
        self.assertEqual(sorted(grouped), sorted(STRESS_TOOLS))

    def test_felulet_automatikus_jelolese_egyezik(self):
        """2026-11-26: a kártyák „⚙️ automatikus beállítás” jele pontosan az egyenként is a
        tömeges beállításokkal induló programokon (STRESS_SINGLE_AS_BULK) van."""
        from app.stress_defs import STRESS_SINGLE_AS_BULK
        with open(os.path.join(os.path.dirname(__file__), '..', 'ui.html'), encoding='utf-8') as f:
            ui = f.read()
        block = ui[ui.index('const SERVICE_TOOLS = ['):]
        block = block[:block.index('];')]
        self.assertEqual(set(re.findall(r"\{key:'(\w+)'[^\n]*auto:true", block)), set(STRESS_SINGLE_AS_BULK))

    def test_kijeloles_szamlalo_es_gombok(self):
        """2026-11-26: a kijelölés-sáv darabszáma és a Telepítés/Törlés gomb állapota a
        pipákból jön (a ui.html VALÓDI `toolPickChanged`-je, DOM-csonkkal)."""
        import json
        import subprocess
        with open(os.path.join(os.path.dirname(__file__), '..', 'ui.html'), encoding='utf-8') as f:
            ui = f.read()
        i = ui.index('function toolPickChanged(')
        fn = ui[i:ui.index('\n}\n', i) + 2]
        js = """
const els = {}, cls = {};
const el = id => els[id] || (els[id] = {id, checked: false, disabled: false, textContent: '',
  classList: {toggle: (c, on) => { cls[id] = on; }}});
const document = {getElementById: el};
const SERVICE_TOOLS = [{key: 'a'}, {key: 'b'}, {key: 'c'}];
%s
const out = [];
toolPickChanged();
out.push([el('tool-pick-count').textContent, el('btn-tools-install').disabled, el('btn-tools-uninstall').disabled]);
el('ti-a').checked = true; el('ti-c').checked = true; toolPickChanged();
out.push([el('tool-pick-count').textContent, el('btn-tools-install').disabled, !!cls['tool-card-a'], !!cls['tool-card-b']]);
console.log(JSON.stringify(out));
""" % fn
        r = subprocess.run(['node', '-e', js], capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [['Nincs kijelölt program.', True, True],
                                                ['2 program kijelölve', False, True, False]])

    def test_packages_for_sorrend_es_ismetles(self):
        self.assertEqual(tl.packages_for(['tm5', 'testmem5', 'furmark', 'nincsilyen']), ['testmem5', 'furmark'])


class F(GuiStressMixin):
    def __init__(self):
        self._stresstools_download_lock = threading.Lock()
        self._run = None


def _fake_zip(path, files):
    with zipfile.ZipFile(path, 'w') as z:
        for name in files:
            z.writestr(name, 'x')


class Downloader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, tl.CACHE_DIRNAME)
        self.urls = []
        p1 = mock.patch.object(tl, 'cache_root', lambda temp_dir=None: self.root)
        p2 = mock.patch.object(stress_mod, 'download_with_cert_fallback', self._fake_dl)
        for p in (p1, p2):
            p.start()
            self.addCleanup(p.stop)
        self.api = F()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_dl(self, run, url, dest, **kw):
        self.urls.append(url)
        _fake_zip(dest, ['furmark.exe'] if 'furmark' in url else ['aida64.exe', 'pkey.txt'])

    def test_csak_a_kert_csomag_jon_le_es_cachelodik(self):
        root = self.api._download_stresstools(keys=['furmark'])
        self.assertEqual(root, self.root)
        self.assertEqual(self.urls, [tl.GITHUB_BASE_URL + 'furmark.zip'])
        self.assertTrue(os.path.exists(os.path.join(self.root, 'FurMark', 'furmark.exe')))
        self.assertEqual(self.api._find_stress_tool_exes(root, ['furmark'])['furmark'],
                         os.path.join(self.root, 'FurMark', 'furmark.exe'))
        self.api._download_stresstools(keys=['furmark'])
        self.assertEqual(len(self.urls), 1)          # másodszor nincs letöltés
        self.assertFalse(any(f.endswith('.zip') for f in os.listdir(self.tmp)))   # a zip törölve

    def test_drive_jelszo_nelkul_nem_tolt_le(self):
        # A VALÓDI Hitelesítőadat-kezelőt nem olvashatja: a fejlesztői gépen megjegyzett
        # jelszóval a teszt az éles Drive-végpontot hívta, és ingadozva elbukott (2026-11-10).
        p = mock.patch.object(tl, 'load_password', lambda: '')
        p.start()
        self.addCleanup(p.stop)
        self.assertIsNone(self.api._download_stresstools(keys=['aida64']))
        self.assertIn('jelszó', self.api._toollib_last_error)
        self.assertEqual(self.urls, [])

    def test_drive_jelszoval_a_fajl_azonositojaval(self):
        sent = []

        def post(run, url, payload, http=None):
            sent.append(payload)
            return {'ok': True, 'id': 'ABC123'}, ''
        with mock.patch.object(stress_mod.logupload_core, '_post', post):
            root = self.api._download_stresstools(keys=['aida64'], password='titok')
        self.assertEqual(root, self.root)
        self.assertEqual(sent, [{'action': 'toolfile', 'pw': 'titok', 'name': 'aida64.zip'}])
        self.assertEqual(self.urls, [tl.drive_url('ABC123')])
        self.assertTrue(tl.package_ready(self.root, 'aida64'))

    def _chunk_post(self, blob, calls, serve=True):
        import base64

        def post(run, url, payload, http=None):
            calls.append((payload['action'], payload.get('offset')))
            if payload['action'] == 'toolfile':
                return {'ok': True, 'id': 'FLAGGED'}, ''
            if not serve:
                return {'ok': True}, ''            # a régi szkript nem ismeri a toolchunk-ot
            part = blob[payload['offset']:payload['offset'] + payload['length']]
            return {'ok': True, 'size': len(blob), 'data': base64.b64encode(part).decode()}, ''
        return post

    def _flagged(self, run, url, dest, **kw):
        raise Exception('HTTP Error 404: Not Found')

    def test_megjelolt_drive_fajl_darabokban_jon_le(self):
        """2026-11-10, hdsentinel.zip: a Google megjelölte, a nyilvános letöltés 404 ->
        a szkripten át, darabokban, és a csomag kész."""
        import io
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('HDSentinel.exe', 'x' * 5000)
        calls = []
        with mock.patch.object(stress_mod, 'download_with_cert_fallback', self._flagged), \
                mock.patch.object(tl, 'DRIVE_CHUNK_BYTES', 64), \
                mock.patch.object(stress_mod.logupload_core, '_post', self._chunk_post(buf.getvalue(), calls)):
            root = self.api._download_stresstools(keys=['hdsentinel'], password='titok')
        self.assertEqual(root, self.root)
        self.assertTrue(os.path.exists(os.path.join(self.root, 'HD Sentinel', 'HDSentinel.exe')))
        offsets = [o for a, o in calls if a == 'toolchunk']
        self.assertGreater(len(offsets), 1)
        self.assertEqual(offsets, list(range(0, len(buf.getvalue()), 64)))

    def test_megjelolt_fajl_regi_szkripttel_oszinte_hiba(self):
        calls = []
        with mock.patch.object(stress_mod, 'download_with_cert_fallback', self._flagged), \
                mock.patch.object(stress_mod.logupload_core, '_post', self._chunk_post(b'', calls, serve=False)):
            self.assertIsNone(self.api._download_stresstools(keys=['hdsentinel'], password='titok'))
        self.assertIn('toolchunk', self.api._toollib_last_error)
        self.assertFalse(tl.package_ready(self.root, 'hdsentinel'))
        self.assertFalse(any(f.endswith('.zip') for f in os.listdir(self.tmp)))

    def test_nem_zip_valasz_hiba_es_nincs_jelzo(self):
        def html(run, url, dest, **kw):
            with open(dest, 'w') as f:
                f.write('<html>Sign in</html>')
        with mock.patch.object(stress_mod, 'download_with_cert_fallback', html):
            self.assertIsNone(self.api._download_stresstools(keys=['furmark']))
        self.assertFalse(tl.package_ready(self.root, 'furmark'))
        self.assertIn('nem zip', self.api._toollib_last_error)

    def _post_ok(self, sent):
        def post(run, url, payload, http=None):
            sent.append(payload['pw'])
            return ({'ok': True, 'id': 'ID'}, '') if payload['pw'] == 'jo' else ({}, 'hibás jelszó')
        return post

    def _fake_store(self):
        """A Windows Hitelesítőadat-kezelő csonkja (a teszt ne írjon a valódi tárba)."""
        store = {}
        return store, [mock.patch.object(tl, 'load_password', lambda: store.get('pw', '')),
                       mock.patch.object(tl, 'save_password', lambda p: store.__setitem__('pw', p)),
                       mock.patch.object(tl, 'forget_password', lambda: store.pop('pw', None) or True)]

    def test_jelszo_megjegyzese_es_hasznalata(self):
        sent = []
        store, patches = self._fake_store()
        for p in patches + [mock.patch.object(stress_mod.logupload_core, '_post', self._post_ok(sent))]:
            p.start()
            self.addCleanup(p.stop)
        self.assertIsNone(self.api._download_stresstools(keys=['aida64'], password='rossz'))
        self.assertEqual(store, {})                          # rossz jelszót nem jegyez meg
        self.assertTrue(self.api._download_stresstools(keys=['aida64'], password='jo'))
        self.assertEqual(store, {'pw': 'jo'})
        shutil.rmtree(tl.package_dir(self.root, 'aida64'))
        self.assertTrue(self.api._download_stresstools(keys=['aida64']))   # beírás nélkül
        self.assertEqual(sent[-1], 'jo')
        self.assertTrue(tl.CRED_TARGET)
        self.assertNotIn('DriverVarazslo\\', tl.CRED_TARGET)   # nem fájl a programmappában

    def test_mikor_kell_jelszo(self):
        from app.gui.toolsinstall import GuiToolsInstallMixin

        inst_exe = os.path.join(self.tmp, 'pf', 'Total Commander', 'tcrun64.exe')
        os.makedirs(os.path.dirname(inst_exe))
        with open(inst_exe, 'wb') as f:
            f.write(b'MZ')
        records = os.path.join(self.tmp, 'installed_tools.json')

        class T(GuiToolsInstallMixin):
            def _scan_installed_tools(self, keys):
                return {'totalcmd': (inst_exe, os.path.dirname(inst_exe))}

            def _tool_install_record_path(self):
                return records
        store, patches = self._fake_store()
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        d = tl.package_dir(self.root, 'treesize')               # már letöltve, ép: nem kell
        os.makedirs(d)
        with open(os.path.join(d, 'TreeSize.exe'), 'wb') as f:
            f.write(b'MZ')
        tl.write_manifest(d, {'TreeSize.exe': (2, zlib.crc32(b'MZ'))})
        tl.mark_package_ready(self.root, 'treesize')
        api = T()
        api._toollib_check_password = lambda pw, key: ((True, '') if pw == 'jo' else (False, 'hibás jelszó'))
        keys = ['cpuz', 'aida64', 'treesize', 'totalcmd']
        self.assertEqual(api.toollib_password_needed(keys), ['AIDA64', 'Total Commander'])
        self.assertEqual(api.toollib_password_needed(keys, launch=True), ['AIDA64'])   # telepített indul
        self.assertEqual(api.toollib_password_needed(['cpuz']), [])                    # ingyenes
        store['pw'] = 'jo'
        self.assertEqual(api.toollib_password_needed(keys), [])                        # jó, megjegyezve
        # Build 400: a megjegyzett jelszó azóta megváltozott -> elfelejti és kérdez
        store['pw'] = 'regi'
        self.assertEqual(api.toollib_password_needed(keys), ['AIDA64', 'Total Commander'])
        self.assertEqual(store, {})
        # a beírt jelszó: rossz -> nem menti; jó -> menti
        self.assertFalse(api.toollib_verify_password('rossz', keys)['ok'])
        self.assertEqual(store, {})
        self.assertTrue(api.toollib_verify_password('jo', keys)['ok'])
        self.assertEqual(store, {'pw': 'jo'})
        # hálózati hibánál nem kérünk új jelszót (az nem segítene)
        api._toollib_check_password = lambda pw, key: (False, 'a szerver válasza nem JSON')
        self.assertEqual(api.toollib_password_needed(keys), [])

    def test_regi_cache_torlodik(self):
        legacy = os.path.join(self.tmp, tl.LEGACY_CACHE_DIRNAME, 'stresstools', 'FurMark')
        os.makedirs(legacy)
        self.api._download_stresstools(keys=['furmark'])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, tl.LEGACY_CACHE_DIRNAME)))


# --- Sérült csomag / telepített példány (2026-12-21, terep: Gigabyte Z690 AORUS MASTER, Build 463) ---
# A tömeges stresszteszt közben a gép lefagyott, kényszerből kikapcsolták. Utána a Linpack és a
# HWiNFO minden indítása `[WinError 1392] A fájl vagy a könyvtár sérült vagy nem olvasható`-val
# bukott: a csomag "kész" jelzője megmaradt, a fájlok tartalma nem. A letöltő 0,00 mp alatt
# "kész"-t mondott (nem töltött le), a telepítés a sérült fájlokat másolta, és "✅ telepítve"-t írt.
WINERR_1392 = 'A fájl vagy a könyvtár sérült vagy nem olvasható'

PKG_FILES = {
    'hwinfo': {'HWiNFO64.exe': b'MZ' + b'h' * 4000, 'HWiNFO64.txt': b'leiras'},
    'furmark': {'furmark.exe': b'MZ' + b'f' * 4000, 'furmark.cfg': b'beallitas'},
}


def _corrupt_keep_mtime(path):
    """Ahogy egy kemény leállás hagyja: a méret és az időbélyeg marad, a tartalom nullák."""
    st = os.stat(path)
    with open(path, 'r+b') as f:
        f.write(b'\0' * st.st_size)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def _read(path):
    with open(path, 'rb') as f:
        return f.read()


def _unreadable(*bad_paths):
    """A toollib_core `open`-je a megadott fájlokra WinError 1392-t dob (ahogy a terepen)."""
    real_open = open
    bad = {os.path.normcase(p) for p in bad_paths}

    def fake(path, *a, **k):
        if os.path.normcase(str(path)) in bad:
            raise OSError(22, WINERR_1392, str(path), 1392)
        return real_open(path, *a, **k)
    return mock.patch.object(tl, 'open', fake, create=True)


def _make_api(install_root, records_path):
    from app.gui.toolsinstall import GuiToolsInstallMixin

    class Api(GuiToolsInstallMixin, GuiStressMixin):
        def __init__(self):
            self._stresstools_download_lock = threading.Lock()
            self._run = lambda *a, **k: mock.Mock(stdout='', returncode=0)   # a futó folyamatok listája: üres
            self.events, self.launches, self._stress_pids = [], [], {}

        def _check_cancel(self):
            return False

        def emit(self, ev, data):
            self.events.append((ev, data))

        def _safe_thread(self, task, target):
            target()

        def _tools_install_root(self):
            return install_root

        def _tools_scan_roots(self):
            return [install_root]

        def _tool_install_record_path(self):
            return records_path

        def _create_desktop_shortcut(self, name, exe):
            return os.path.join(install_root, name + '.lnk')

        def _lock_power_for_stress(self):
            pass

        def _launch_stress_exe(self, exe, name, **kw):
            self.launches.append((exe, _read(exe)))   # a valódi indítás is végigolvassa
            return 4321
    return Api()


class SerultCsomag(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, tl.CACHE_DIRNAME)
        self.pf = os.path.join(self.tmp, 'pf')
        os.makedirs(self.pf)
        self.urls = []
        for p in (mock.patch.object(tl, 'cache_root', lambda temp_dir=None: self.root),
                  mock.patch.object(stress_mod, 'download_with_cert_fallback', self._fake_dl)):
            p.start()
            self.addCleanup(p.stop)
        self.api = _make_api(self.pf, os.path.join(self.tmp, 'installed_tools.json'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_dl(self, run, url, dest, **kw):
        self.urls.append(url)
        pkg = next(p for p in PKG_FILES if url.endswith('/' + tl.zip_name(p)))
        with zipfile.ZipFile(dest, 'w') as z:
            for name, data in PKG_FILES[pkg].items():
                z.writestr(name, data)

    def _cache(self, pkg, name):
        return os.path.join(tl.package_dir(self.root, pkg), name)

    def _start(self, name):
        with mock.patch('threading.Thread') as T:
            self.api.start_stress_tool(name)
            T.call_args.kwargs['target']()   # a worker szinkron

    def _statuses(self):
        return [d.get('status', '') for ev, d in self.api.events if ev == 'task_complete']

    def test_serult_letoltott_csomagot_ujra_letolti(self):
        self.assertTrue(self.api._download_stresstools(keys=['furmark']))
        _corrupt_keep_mtime(self._cache('furmark', 'furmark.exe'))
        self.assertTrue(self.api._download_stresstools(keys=['furmark']))
        self.assertEqual(len(self.urls), 2)
        self.assertEqual(_read(self._cache('furmark', 'furmark.exe')), PKG_FILES['furmark']['furmark.exe'])
        self.api._download_stresstools(keys=['furmark'])
        self.assertEqual(len(self.urls), 2)          # a friss példány ép: nincs harmadik letöltés

    def test_exe_serulese_idobelyeg_valtozassal_is_kiderul(self):
        self.api._download_stresstools(keys=['furmark'])
        exe = self._cache('furmark', 'furmark.exe')
        _corrupt_keep_mtime(exe)
        os.utime(exe, ns=(os.stat(exe).st_atime_ns, os.stat(exe).st_mtime_ns + 5_000_000_000))
        self.api._download_stresstools(keys=['furmark'])
        self.assertEqual(len(self.urls), 2)

    def test_olvashatatlan_fajl_1392_ujra_letolti(self):
        self.api._download_stresstools(keys=['furmark'])
        exe = self._cache('furmark', 'furmark.exe')
        real_open, real_discard, bad = open, tl.discard_dir, {'on': True}

        def fake_open(path, *a, **k):   # amíg a sérült fájl a helyén van, 1392
            if bad['on'] and os.path.normcase(str(path)) == os.path.normcase(exe):
                raise OSError(22, WINERR_1392, str(path), 1392)
            return real_open(path, *a, **k)

        def discard(path):              # a régi mappa törlésével a sérült fájl is eltűnik
            bad['on'] = False
            return real_discard(path)
        with mock.patch.object(tl, 'open', fake_open, create=True), \
                mock.patch.object(tl, 'discard_dir', discard):
            self.assertTrue(self.api._download_stresstools(keys=['furmark']))
        self.assertEqual(len(self.urls), 2)
        self.assertEqual(_read(exe), PKG_FILES['furmark']['furmark.exe'])

    def test_program_altal_atirt_beallitas_nem_serules(self):
        self.api._download_stresstools(keys=['furmark'])
        cfg = self._cache('furmark', 'furmark.cfg')
        with open(cfg, 'wb') as f:
            f.write(b'a program a sajat beallitasat irta at')
        os.utime(cfg, ns=(os.stat(cfg).st_atime_ns, os.stat(cfg).st_mtime_ns + 5_000_000_000))
        self.api._download_stresstools(keys=['furmark'])
        self.assertEqual(len(self.urls), 1)

    def test_regi_build_letoltese_ellenorzo_lista_nelkul_egyszer_ujratoltodik(self):
        # A Build 463 így hagyta: jelző van, ellenőrző lista nincs, az exe sérült.
        d = tl.package_dir(self.root, 'furmark')
        os.makedirs(d)
        with open(os.path.join(d, 'furmark.exe'), 'wb') as f:
            f.write(b'\0' * 4002)
        tl.mark_package_ready(self.root, 'furmark')
        self.assertTrue(self.api._download_stresstools(keys=['furmark']))
        self.assertEqual(len(self.urls), 1)
        self.assertEqual(_read(self._cache('furmark', 'furmark.exe')), PKG_FILES['furmark']['furmark.exe'])
        self.api._download_stresstools(keys=['furmark'])
        self.assertEqual(len(self.urls), 1)

    def test_torolhetetlen_serult_mappa_felrekerul_a_kereso_nem_latja(self):
        self.api._download_stresstools(keys=['furmark'])
        _corrupt_keep_mtime(self._cache('furmark', 'furmark.exe'))
        real_rmtree = shutil.rmtree
        dest = os.path.normcase(tl.package_dir(self.root, 'furmark'))

        def stubborn(path, *a, **k):
            if os.path.normcase(str(path)) == dest:
                err = OSError(22, WINERR_1392, str(path), 1392)
                if k.get('onexc'):
                    k['onexc'](os.remove, str(path), err)
                elif k.get('onerror'):
                    k['onerror'](os.remove, str(path), (OSError, err, None))
                return None
            return real_rmtree(path, *a, **k)
        with mock.patch('shutil.rmtree', stubborn):
            self.assertTrue(self.api._download_stresstools(keys=['furmark']))
        self.assertEqual(len(self.urls), 2)
        found = self.api._find_stress_tool_exes(self.root, ['furmark'])['furmark']
        self.assertEqual(os.path.normcase(found), os.path.normcase(self._cache('furmark', 'furmark.exe')))
        self.assertEqual(_read(found), PKG_FILES['furmark']['furmark.exe'])

    def test_telepites_serult_cachebol_friss_peldanyt_rak(self):
        # A terepi eset: a "Kijelöltek telepítése" tízszer is a sérült fájlokat másolta volna.
        self.api._download_stresstools(keys=['hwinfo'])
        _corrupt_keep_mtime(self._cache('hwinfo', 'HWiNFO64.exe'))
        self.api.install_service_tools(['hwinfo'])
        self.assertEqual(len(self.urls), 2)
        self.assertEqual(_read(os.path.join(self.pf, 'HWiNFO', 'HWiNFO64.exe')), PKG_FILES['hwinfo']['HWiNFO64.exe'])
        self.assertTrue(self._statuses()[-1].startswith('✅'), self._statuses())

    def test_telepites_hibas_masolat_nem_zold(self):
        real_copytree = shutil.copytree

        def bad_copy(src, dst, *a, **k):
            out = real_copytree(src, dst, *a, **k)
            _corrupt_keep_mtime(os.path.join(dst, 'HWiNFO64.exe'))
            return out
        with mock.patch('shutil.copytree', bad_copy):
            self.api.install_service_tools(['hwinfo'])
        self.assertTrue(self._statuses()[-1].startswith('❌'), self._statuses())
        logs = [d.get('log', '') for ev, d in self.api.events if ev == 'task_progress']
        self.assertFalse(any(l.startswith('✅') for l in logs), logs)

    def test_inditas_serult_telepitett_peldanyt_javit(self):
        self.api.install_service_tools(['hwinfo'])
        inst = os.path.join(self.pf, 'HWiNFO', 'HWiNFO64.exe')
        _corrupt_keep_mtime(inst)
        self._start('hwinfo')
        self.assertEqual(len(self.api.launches), 1, self.api.events)
        exe, data = self.api.launches[0]
        self.assertEqual(os.path.normcase(exe), os.path.normcase(inst))
        self.assertEqual(data, PKG_FILES['hwinfo']['HWiNFO64.exe'])

    def test_inditas_serult_gyartoi_telepites_helyett_a_letoltott_indul(self):
        # Nem a mi másolatunk (nincs jelző/ellenőrző lista): nem írjuk felül, a portable indul.
        vendor = os.path.join(self.pf, 'HWiNFO', 'HWiNFO64.exe')
        os.makedirs(os.path.dirname(vendor))
        with open(vendor, 'wb') as f:
            f.write(b'MZ gyartoi')
        with _unreadable(vendor):
            self._start('hwinfo')
        self.assertEqual(len(self.api.launches), 1, self.api.events)
        exe, data = self.api.launches[0]
        self.assertEqual(os.path.normcase(exe), os.path.normcase(self._cache('hwinfo', 'HWiNFO64.exe')))
        self.assertEqual(_read(vendor), b'MZ gyartoi')

    def test_serult_telepitett_drive_programhoz_jelszo_kell(self):
        exe = os.path.join(self.pf, 'Total Commander', 'tcrun64.exe')
        os.makedirs(os.path.dirname(exe))
        with open(exe, 'wb') as f:
            f.write(b'MZ')
        self.assertEqual(self.api.toollib_password_needed(['totalcmd'], launch=True), [])
        with _unreadable(exe):
            self.assertEqual(self.api.toollib_password_needed(['totalcmd'], launch=True), ['Total Commander'])


class CallLogRedaction(unittest.TestCase):
    """A hívásnaplóba soha nem kerül jelszó (a napló felmegy a Drive-ra)."""

    def test_jelszo_nem_kerul_a_naplora(self):
        from app import common

        class A:
            def letolt(self, keys, password=''):
                return 'ok'
        f = common._make_logged('A', A.letolt)
        # más tesztek globálisan letiltják a naplózást - erre a tesztre visszakapcsoljuk
        import logging
        prev = logging.root.manager.disable
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, prev)
        with self.assertLogs(level='INFO') as cm:
            f(A(), ['aida64'], 'titok123')
            f(A(), ['cpuz'], password='titok456')
        txt = '\n'.join(cm.output)
        self.assertNotIn('titok', txt)
        self.assertIn("['aida64'], ***", txt)


if __name__ == '__main__':
    unittest.main()
