"""2026-11-29: a fejlesztő saját gépe (ASRock B550 Phantom Gaming 4 + RX 6600 + Realtek ALC1220,
MSI G2412F monitor HDMI-hanggal, Build 442), két 1 kattintásos fix 2026-11-28-án.

1. A katalógus a mély (12 lapos) menetben a `HDAUDIO\\FUNC_01&VEN_10EC&DEV_1220` kulcsra 0 sort
   adott összesen-szám nélkül, 43 mp-cel azután, hogy ugyanez a kulcs "25 of 1000"-et adott - a
   program ezt 6 órára eltette (`catalog_rows.json`: `DEV_1220|12|1 sor=0 n=0`).
2. A WU-s AMD-driver a Store-os "AMD Radeon Software"-t kérte, a gépen a klasszikus Adrenalin
   volt -> két "AMD Software: Adrenalin Edition" a jobb klikkes menüben.
3. A RivaTuner (RTSSHooks64.dll a WebView2-dumpban) fehér ablakot okozott a lánc záró lábán.
4. A félbemaradt lánc után indított második fix felülírta a `driver_backup`-ot.
5. (Visszavonva ugyanaznap, nincs teszt: a hangkimenet fix előtti mentése + visszaállítása a
   tiltott "mentsd el és rakd vissza" minta - explicit user decision, CLAUDE.md 18. fejezet.)
6. A hangkártya gyártói kiegészítője (`hdx_asrokext_avo_rtk.inf`, `realtekapo.inf`) csak ℹ️ volt.
7. A színkezelés-zár (`powershell.exe -WindowStyle Hidden`) minden bejelentkezéskor ablakot villantott.
A bemenetek a naplóból / az élő gépről szó szerint."""

import io
import html
import os
import shutil
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

import contextlib
import logging

import tests  # noqa: F401
from app.common import CommandResult
from app.gui.hwscan import GuiHwScanMixin
from app.gui import hwscan as hwscan_mod
from app import storeapps_core, overlay_core, backup_core, colormgmt_core

@contextlib.contextmanager
def quiet():
    logging.disable(logging.CRITICAL)
    try:
        yield
    finally:
        logging.disable(logging.NOTSET)


HWID = 'HDAUDIO\\FUNC_01&VEN_10EC&DEV_1220'
# Élő katalógus-lap egy sora (rövidítve, a parser által olvasott szerkezettel).
ROW_HTML = ("<table><tr><td><a id='0a1b2c3d-0000-0000-0000-000000000001_link' href='#'>"
            "Realtek Semiconductor Corp. MEDIA Driver Update (6.0.10016.1)</a></td>"
            "<td>Windows 10 and later drivers</td><td>7/13/2026</td><td>11.2 MB</td></tr></table>"
            "1 - 25 of 1000")
# A KORLÁTOZOTT lap (élőben mérve, 2026-11-29): keresés-szöveg + a throttle-panel, sor nincs.
THROTTLED_HTML = ("<span id=\"ctl00_catalogBody_searchString\">\"" + HWID + "\"</span>"
                  "<div id=\"ctl00_catalogBody_searchThrottled\" class=\"noResultsSpacing\" role=\"status\">"
                  "<span>Too many search requests. Please wait a few minutes and try again.</span></div>")
# Üres, de NEM korlátozott lap (csak a keresés-szöveg).
EMPTY_HTML = "<span id='ctl00_catalogBody_searchString'>" + HWID + "</span>"
REAL_EMPTY_HTML = "<span id='ctl00_catalogBody_noResultText'>We did not find any results</span>"


class _Resp:
    def __init__(self, html):
        self._b = html.encode('utf-8')

    def read(self):
        return self._b


class _Cat(GuiHwScanMixin):
    target_os_path = None

    def __init__(self, cache):
        self._cat_rows = cache
        self._cat_rows_dirty = False

    def emit(self, *a, **k):
        pass


class CatalogFalseEmptyTest(unittest.TestCase):
    def setUp(self):
        hwscan_mod.catalog_pace_reset()

    def tearDown(self):
        # A korlátozás-teszt a KÖZÖS ütemet lelassítja - a többi teszt ne várja ki.
        hwscan_mod.catalog_pace_reset()

    def _fetch(self, cache, pages, max_pages=12, deep=True):
        cat = _Cat(cache)
        it = iter(pages)
        with mock.patch.object(urllib.request, 'urlopen', side_effect=lambda *a, **k: _Resp(next(it))), fake_clock():
            return cat, cat._catalog_fetch_rows(HWID, None, max_pages=max_pages, deep=deep)

    def test_korlatozott_lap_kivarva_sorokat_hoz(self):
        # A mért hiba: a korlátozott lapot "0 sor"-nak vette.
        cat, rows = self._fetch({}, [THROTTLED_HTML, THROTTLED_HTML, ROW_HTML])
        self.assertEqual(len(rows), 1)

    def test_tartos_korlatozas_hiba_nem_nulla_es_nincs_rendezetlen_kor(self):
        # Csak akkor adja fel, ha a katalógus CATALOG_THROTTLE_STALL ideig SEMMIT nem enged át
        # (álóra: kérésenként 60 mp telik el), és akkor sem kér rendezetlen tartalék-lapot.
        cat = _Cat({})
        hivas = []
        ora = [1000.0]

        def _open(req, *a, **k):
            hivas.append(req.full_url)
            return _Resp(THROTTLED_HTML)

        def _mono():
            ora[0] += 60
            return ora[0]
        with mock.patch.object(urllib.request, 'urlopen', side_effect=_open), \
                mock.patch.object(time, 'sleep'), mock.patch.object(time, 'monotonic', side_effect=_mono), quiet():
            hwscan_mod.catalog_pace_reset()
            with self.assertRaises(hwscan_mod.CatalogThrottled):
                cat._catalog_fetch_rows(HWID, None)
            # A kör többi kulcsa már kérés nélkül "nem ellenőrizhető".
            n = len(hivas)
            with self.assertRaises(hwscan_mod.CatalogThrottled):
                cat._catalog_fetch_rows(HWID + '&X', None)
            self.assertEqual(len(hivas), n)
        self.assertTrue(all('scol=DateComputed' in u for u in hivas))
        self.assertNotIn(f'{HWID}|3|0', cat._cat_rows)

    def test_kulcs_nem_adja_fel_hosszu_korlatozas_utan(self):
        # 2026-11-29-ig 4 várakozás után feladta (ez volt az egyetlen veszteség-forrás).
        cat, rows = self._fetch({}, [THROTTLED_HTML] * 25 + [ROW_HTML])
        self.assertEqual(len(rows), 1)

    def test_ures_nem_korlatozott_lap_elfogadva(self):
        cat, rows = self._fetch({}, [EMPTY_HTML])
        self.assertEqual(rows, [])

    def test_gyanus_ures_ketszer_hiba_es_nem_kerul_a_tarba(self):
        cache = {f'{HWID}|3|0': {'t': time.time(), 'rows': [['g', 't', 'x', '2026-07-13']] * 25, 'n': 1000}}
        cat = _Cat(cache)
        it = iter([REAL_EMPTY_HTML, REAL_EMPTY_HTML])
        with mock.patch.object(urllib.request, 'urlopen', side_effect=lambda *a, **k: _Resp(next(it))), \
                mock.patch.object(time, 'sleep'), quiet():
            with self.assertRaises(IOError):
                cat._catalog_fetch_rows(HWID, None, max_pages=12, deep=True)
        self.assertNotIn(f'{HWID}|12|1', cache)

    def test_valodi_ures_lap_elfogadva(self):
        cat, rows = self._fetch({}, [REAL_EMPTY_HTML])
        self.assertEqual(rows, [])
        self.assertIn(f'{HWID}|12|1', cat._cat_rows)

    def test_eltett_hamis_nulla_nem_hiheto(self):
        now = time.time()
        cache = {f'{HWID}|3|0': {'t': now, 'rows': [], 'n': 1000},
                 f'{HWID}|12|1': {'t': now, 'rows': [], 'n': 0}}
        cat, rows = self._fetch(cache, [ROW_HTML])
        self.assertEqual(len(rows), 1)



@contextlib.contextmanager
def fake_clock(start=500.0):
    """Álóra: a `time.sleep` előreteker, a `time.monotonic` ezt olvassa (a 15 mp-es szünet valós
    várakozás nélkül). Visszatér a [jelenlegi idő] listával."""
    ora = [start]

    def _sleep(s):
        ora[0] += max(s, 0)
    with mock.patch.object(time, 'monotonic', side_effect=lambda: ora[0]),             mock.patch.object(time, 'sleep', side_effect=_sleep), quiet():
        hwscan_mod.catalog_pace_reset()
        yield ora


class CatalogPaceTest(unittest.TestCase):
    """A mért csúszó ablak (~175 keresés / néhány perc): korlátozás után közös szünet, EGY próba,
    utána a mért tartós ütem - se csorda, se előre lefoglalt (elavuló) időpont."""
    P = hwscan_mod.CATALOG_THROTTLE_PACE
    SZ = hwscan_mod.CATALOG_THROTTLE_PAUSE

    def setUp(self):
        hwscan_mod.catalog_pace_reset()

    def tearDown(self):
        hwscan_mod.catalog_pace_reset()

    def test_korlatozas_elott_nincs_utem_utana_szunet_proba_es_egyenletes(self):
        with fake_clock():
            self.assertEqual({hwscan_mod._catalog_throttle_gate() for _ in range(5)}, {500.0})
            self.assertFalse(hwscan_mod._catalog_throttle_hit(HWID, 500.0))
            proba = hwscan_mod._catalog_throttle_gate()
            self.assertEqual(proba, 500.0 + self.SZ)
            hwscan_mod._catalog_throttle_ok()
            utana = [hwscan_mod._catalog_throttle_gate() for _ in range(3)]
        self.assertEqual(utana, [proba, proba + self.P, proba + 2 * self.P])

    def test_proba_kozben_senki_mas_nem_megy_ki(self):
        with fake_clock():
            hwscan_mod._catalog_throttle_hit(HWID, 500.0)
            proba = hwscan_mod._catalog_throttle_gate()
            # A próba válasza még nem jött meg: a következő csak a próba időkorlátja után indulhat.
            kovetkezo = hwscan_mod._catalog_throttle_gate()
        self.assertGreaterEqual(kovetkezo - proba, hwscan_mod.CATALOG_PROBE_TIMEOUT)

    def test_bukott_proba_ujabb_szunet_nem_lassit(self):
        with fake_clock():
            hwscan_mod._catalog_throttle_hit(HWID, 500.0)
            for _ in range(5):
                t = hwscan_mod._catalog_throttle_gate()
                hwscan_mod._catalog_throttle_hit(HWID, t)
            t2 = hwscan_mod._catalog_throttle_gate()
        self.assertEqual(t2, 500.0 + 6 * self.SZ)
        self.assertEqual(hwscan_mod.catalog_pace_snapshot()['interval'], self.P)

    def test_egy_hullam_korlatozasai_nem_lassitanak_tovabb(self):
        # 10 szál egyszerre kapja a korlátozott lapot: ez EGY korlátozás, nem tíz.
        with fake_clock():
            for _ in range(10):
                hwscan_mod._catalog_throttle_hit(HWID, 499.0)
        snap = hwscan_mod.catalog_pace_snapshot()
        self.assertEqual(snap['interval'], self.P)
        self.assertEqual(snap['hits'], 1)

    def test_siker_utani_ujabb_korlatozas_lassit_plafonig_majd_visszagyorsul(self):
        with fake_clock() as ora:
            for _ in range(20):
                hwscan_mod._catalog_throttle_gate()
                ora[0] += 1
                hwscan_mod._catalog_throttle_ok()
                ora[0] += 1
                hwscan_mod._catalog_throttle_hit(HWID, ora[0])
            self.assertEqual(hwscan_mod.catalog_pace_snapshot()['interval'], hwscan_mod.CATALOG_THROTTLE_PACE_MAX)
            for _ in range(200):
                hwscan_mod._catalog_throttle_ok()
        self.assertEqual(hwscan_mod.catalog_pace_snapshot()['interval'], self.P)

    def test_halozati_hiba_a_proban_elengedi(self):
        with fake_clock():
            hwscan_mod._catalog_throttle_hit(HWID, 500.0)
            proba = hwscan_mod._catalog_throttle_gate()
            hwscan_mod._catalog_throttle_ok(success=False)
            kovetkezo = hwscan_mod._catalog_throttle_gate()
        self.assertEqual(kovetkezo, proba)


class _Round(GuiHwScanMixin):
    """A `_catalog_search_collect` meghajtása csonkolt eszköz-döntéssel."""
    target_os_path = None

    def __init__(self, decide):
        self._decide = decide
        self.calls = []

    def emit(self, *a, **k):
        pass

    def _no_bind_load(self):
        return []

    def _catalog_rows_flush(self):
        pass

    def _catalog_hwids_flush(self):
        pass

    def _catalog_find_driver(self, dev, installed_info, ssl_ctx, known_no_bind=None, _melyites=False):
        n = sum(1 for c in self.calls if c == dev['id'])
        self.calls.append(dev['id'])
        hit, failed, total = self._decide(dev, n)
        if failed:
            self._catalog_query_failed.append({'dev': dev, 'keys': ['K'], 'total': total})
        return hit


def _dev(i):
    return {'name': f'Eszköz {i}', 'id': f'PCI\\VEN_1022&DEV_{i:04d}', 'pnp_id': f'PCI\\VEN_1022&DEV_{i:04d}\\0',
            'cat': 'System'}


def _hit(dev, ver):
    return {'name': dev['name'], 'hwid': dev['id'], 'pnp_id': dev['pnp_id'], 'url': f"http://x/{dev['id']}/{ver}",
            'cat': 'System', 'ver': ver}


class SecondPassTest(unittest.TestCase):
    def _run(self, decide, devs):
        r = _Round(decide)
        with mock.patch.object(time, 'sleep'), quiet():
            out = r._catalog_search_collect(devs, installed_info={'x': {}})
        return r, out

    def test_reszben_elhasalt_eszkoz_ujrakerdezve_es_a_teljes_valasz_nyer(self):
        # Az 1. menetben a gép saját kulcsa (pl. SUBSYS) korlátozás miatt nem jött le -> a
        # régebbi találat; a 2. menet teljes, és az újabbat találja.
        devs = [_dev(1), _dev(2)]

        def decide(dev, n):
            if dev['id'] == devs[0]['id']:
                return (_hit(dev, 'regi'), True, False) if n == 0 else (_hit(dev, 'uj'), False, False)
            return _hit(dev, 'ok'), False, False
        r, out = self._run(decide, devs)
        self.assertEqual(r.calls.count(devs[0]['id']), 2)
        self.assertEqual(r.calls.count(devs[1]['id']), 1)
        vers = {h['hwid']: h['ver'] for h in out}
        self.assertEqual(vers[devs[0]['id']], 'uj')
        self.assertEqual(len(out), 2)
        self.assertEqual(r._catalog_unreached, [])

    def test_masodik_menet_hianyos_nincs_talalat_a_regi_marad(self):
        dev = _dev(3)

        def decide(d, n):
            return (_hit(d, 'regi'), True, False) if n == 0 else (None, True, False)
        r, out = self._run(decide, [dev])
        self.assertEqual([h['ver'] for h in out], ['regi'])

    def test_teljesen_elhasalt_marad_nevvel(self):
        dev = _dev(4)
        r, out = self._run(lambda d, n: (None, True, True), [dev])
        self.assertEqual(out, [])
        self.assertEqual([d['name'] for d in r._catalog_unreached], [dev['name']])


class NoCatalogCacheTest(unittest.TestCase):
    """2026-11-29, explicit user decision: *„mindig tiszta lappal keressen”* - nincs 6 órás
    `catalog_rows.json`, nincs 7 napos `catalog_hwids.json`, a régi fájl törlődik."""

    def test_ugyanaz_a_kulcs_ketszer_ketszer_kerdez(self):
        cat = _Cat({})
        calls = []

        def _open(*a, **k):
            calls.append(1)
            return _Resp(ROW_HTML)
        with mock.patch.object(urllib.request, 'urlopen', side_effect=_open), \
                mock.patch.object(time, 'sleep'), quiet():
            cat._catalog_fetch_rows(HWID, None)
            cat._catalog_fetch_rows(HWID, None)
        self.assertEqual(len(calls), 2)

    def test_regi_fajlok_torlodnek_es_nem_irunk(self):
        tmp = tempfile.mkdtemp(prefix='dv_cc_')
        try:
            for n in ('catalog_rows.json', 'catalog_hwids.json'):
                with open(os.path.join(tmp, n), 'w', encoding='utf-8') as f:
                    f.write('{"x": {"t": 0, "rows": [], "n": 0}}')
            cat = _Cat({'k|3|0': {'t': time.time(), 'rows': [], 'n': 0}})
            cat._cat_rows_dirty = True
            with mock.patch('app.gui.hwscan._app_data_dir', return_value=tmp), quiet():
                cat._catalog_rows_flush()
                cat._catalog_hwids_flush()
            self.assertEqual(os.listdir(tmp), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class StoreDesktopEquivalentTest(unittest.TestCase):
    PFN = 'AdvancedMicroDevicesInc-2.AMDRadeonSoftware_0a9344xs7nr4m'

    def test_klasszikus_adrenalin_fent(self):
        r = storeapps_core.desktop_equivalent(self.PFN, exists=lambda p: p.endswith('RadeonSoftware.exe'))
        self.assertIsNotNone(r)

    def test_nincs_asztali(self):
        self.assertIsNone(storeapps_core.desktop_equivalent(self.PFN, exists=lambda p: False))
        self.assertIsNone(storeapps_core.desktop_equivalent('NVIDIACorp.NVIDIAControlPanel_x', exists=lambda p: True))

    def test_szinkron_nem_telepit(self):
        req = {self.PFN.lower(): {'pfn': self.PFN, 'min_version': '10.0', 'infs': ['oem2.inf']}}
        log = []
        with mock.patch.object(storeapps_core, 'collect_required_store_apps', return_value=req), \
                mock.patch.object(storeapps_core, 'installed_store_apps', return_value={}), \
                mock.patch.object(storeapps_core, 'lookup_store_product', return_value=('9NZ1BJQN6BHL', 'AMD Radeon Software')), \
                mock.patch.object(storeapps_core, 'desktop_equivalent', return_value=('AMD Software', 'x')), \
                mock.patch.object(storeapps_core, 'install_via_winget') as winget, quiet():
            rep = storeapps_core.sync_driver_store_apps(lambda *a, **k: None, log.append, ['oem2.inf'], None)
        winget.assert_not_called()
        self.assertEqual(rep['ok'][0]['result'], 'asztali_fent')


class OverlayTest(unittest.TestCase):
    OUT = ("TASK|\\RTSS|Ready|Disabled|C:\\Program Files (x86)\\RivaTuner Statistics Server\\RTSS.exe|\n"
           "KILL|RTSS|5252|\nKILL|RTSSHooksLoader64|3260|\nLEFT|\nDONE\n")

    def test_nincs_telepitve_nincs_powershell(self):
        run = mock.Mock()
        r = overlay_core.disable_overlays(run, exists=lambda p: False)
        self.assertTrue(r['skipped'])
        run.assert_not_called()

    def test_letiltva_es_leallitva(self):
        run = mock.Mock(return_value=CommandResult(0, self.OUT, ''))
        with quiet():
            r = overlay_core.disable_overlays(run, exists=lambda p: 'RivaTuner' in p)
        self.assertTrue(r['ok'])
        self.assertEqual(len(r['changed']), 2)
        self.assertIsNotNone(overlay_core.startup_notice_text(r))

    def test_nem_tilthato_es_fut_meg_problema(self):
        out = ("TASK|\\RTSS|Ready|Ready|RTSS.exe|Access is denied\nKILL|RTSS|1|Access is denied\n"
               "LEFT|RTSS:1\nDONE\n")
        run = mock.Mock(return_value=CommandResult(0, out, ''))
        with quiet():
            r = overlay_core.disable_overlays(run, exists=lambda p: True)
        self.assertFalse(r['ok'])
        self.assertGreaterEqual(len(r['problems']), 2)

    def test_csonka_kimenet_nem_siker(self):
        run = mock.Mock(return_value=CommandResult(1, 'TASK|\\RTSS|Ready|Disabled|RTSS.exe|\n', ''))
        with quiet():
            r = overlay_core.disable_overlays(run, exists=lambda p: True)
        self.assertFalse(r['ok'])


class FixBackupKeepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='dv_bk_')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_elozo_mentes_megmarad(self):
        fix = os.path.join(self.tmp, 'driver_backup')
        os.makedirs(os.path.join(fix, 'oem10'))
        with open(os.path.join(fix, 'INFO.txt'), 'w', encoding='utf-8') as f:
            f.write('Készült: 2026-11-28 20:01:26\n')
        with quiet():
            dst = backup_core.keep_previous_fix_backup(fix)
        self.assertTrue(dst and os.path.isdir(os.path.join(dst, 'oem10')))
        self.assertFalse(os.path.exists(fix))

    def test_ritkitas(self):
        prev = os.path.join(self.tmp, 'driver_backup_elozo')
        fix = os.path.join(self.tmp, 'driver_backup')
        for i in range(5):
            os.makedirs(os.path.join(prev, f'2026-11-2{i}_000000'))
            os.utime(os.path.join(prev, f'2026-11-2{i}_000000'), (1e9 + i, 1e9 + i))
        os.makedirs(os.path.join(fix, 'oem1'))
        with quiet():
            backup_core.keep_previous_fix_backup(fix, keep=3)
        self.assertEqual(len(os.listdir(prev)), 3)

    def test_ures_nem_mozdit(self):
        self.assertIsNone(backup_core.keep_previous_fix_backup(os.path.join(self.tmp, 'nincs')))


class ColorGuardHeadlessTest(unittest.TestCase):
    def test_win11_conhost_headless(self):
        exe, args = colormgmt_core.guard_action(r'C:\DriverVarazslo\color_guard.ps1', build=26100)
        self.assertEqual(exe, 'conhost.exe')
        self.assertTrue(args.startswith('--headless powershell.exe'))

    def test_regi_windows_marad(self):
        exe, _ = colormgmt_core.guard_action(r'C:\x.ps1', build=17763)
        self.assertEqual(exe, 'powershell.exe')

    def refresh(self, exe=None):
        """Ép, mostani szkript a helyén; a feladat `exe`-t indít (None = amit a mostani telepítő írna)."""
        g = colormgmt_core.ACM_GUARD
        path = colormgmt_core.guard_script_path(g)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        with open(path, 'w', encoding='utf-8-sig', newline='\r\n') as fh:
            fh.write(colormgmt_core.guard_script_text(g))
        cmd, args = colormgmt_core.guard_action(path)
        xml = f'<Exec><Command>{exe or cmd}</Command><Arguments>{html.escape(args)}</Arguments></Exec>'
        run = mock.Mock(return_value=CommandResult(0, xml, ''))
        with mock.patch.object(colormgmt_core, 'install_guard', return_value=(True, 'ok')) as ig, quiet():
            return colormgmt_core.refresh_guard(run, g), ig.call_count

    def test_regi_feladat_atirasa(self):
        self.assertEqual(self.refresh('wscript.exe'), (True, 1))

    def test_mar_headless_nem_nyul(self):
        self.assertEqual(self.refresh(), (False, 0))


if __name__ == '__main__':
    unittest.main()
