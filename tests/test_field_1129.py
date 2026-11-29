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
    def tearDown(self):
        # A korlátozás-teszt a KÖZÖS kaput a jövőbe állítja - a többi teszt ne várja ki.
        hwscan_mod._catalog_throttle_until[0] = 0.0

    def _fetch(self, cache, pages, max_pages=12, deep=True):
        cat = _Cat(cache)
        it = iter(pages)
        with mock.patch.object(urllib.request, 'urlopen', side_effect=lambda *a, **k: _Resp(next(it))), \
                mock.patch.object(time, 'sleep'), \
                mock.patch.object(hwscan_mod, '_catalog_throttle_gate'), quiet():
            return cat, cat._catalog_fetch_rows(HWID, None, max_pages=max_pages, deep=deep)

    def test_korlatozott_lap_kivarva_sorokat_hoz(self):
        # A mért hiba: a korlátozott lapot "0 sor"-nak vette.
        cat, rows = self._fetch({}, [THROTTLED_HTML, THROTTLED_HTML, ROW_HTML])
        self.assertEqual(len(rows), 1)

    def test_tartos_korlatozas_hiba_nem_nulla_es_nincs_rendezetlen_kor(self):
        cat = _Cat({})
        hivas = []

        def _open(*a, **k):
            hivas.append(1)
            return _Resp(THROTTLED_HTML)
        with mock.patch.object(urllib.request, 'urlopen', side_effect=_open), \
                mock.patch.object(time, 'sleep'), \
                mock.patch.object(hwscan_mod, '_catalog_throttle_gate'), quiet():
            with self.assertRaises(hwscan_mod.CatalogThrottled):
                cat._catalog_fetch_rows(HWID, None)
        self.assertEqual(len(hivas), len(hwscan_mod.CATALOG_THROTTLE_WAITS) + 1)
        self.assertNotIn(f'{HWID}|3|0', cat._cat_rows)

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

    def test_regi_feladat_atirasa(self):
        xml = '<Task><Actions><Exec><Command>powershell.exe</Command></Exec></Actions></Task>'
        run = mock.Mock(return_value=CommandResult(0, xml, ''))
        with mock.patch.object(colormgmt_core, 'install_guard', return_value=(True, 'ok')) as ig, \
                mock.patch.object(colormgmt_core, 'guard_action', return_value=('conhost.exe', '')), quiet():
            self.assertTrue(colormgmt_core.upgrade_guard_if_windowed(run, colormgmt_core.ACM_GUARD))
        ig.assert_called_once()

    def test_mar_headless_nem_nyul(self):
        xml = '<Command>conhost.exe</Command>'
        run = mock.Mock(return_value=CommandResult(0, xml, ''))
        with mock.patch.object(colormgmt_core, 'install_guard') as ig, quiet():
            self.assertFalse(colormgmt_core.upgrade_guard_if_windowed(run, colormgmt_core.ACM_GUARD))
        ig.assert_not_called()


if __name__ == '__main__':
    unittest.main()
