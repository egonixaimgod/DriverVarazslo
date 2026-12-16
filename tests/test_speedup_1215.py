"""2026-12-15, explicit user decision (*„az első kettőt csináld meg”*): a fix gyorsítása.
Mérve 11 terepi láncon (Build 415-459): a katalógus-keresés a Build 444 óta láncon­ként
10-25 perc (470-1030 kérés), a WU-keresés körönként 1-2 perc, láncon­ként 4-9 kör.

1. LÁNCON BELÜLI KATALÓGUS-EMLÉK: csak a fix láncában, csak SOROKAT ADÓ teljes válasz;
   nulla / hiba / korlátozott lap SOHA (a Dóra_PC-s hamis nulla ne jöhessen vissza);
   a kézi szken nem használja; 12 óránál régebbi emlék nem él.
2. WU-KERESÉS A HELYI GYORSÍTÓTÁRBÓL a lábon belül, ha nem jelent meg új eszköz; a
   "nincs több" eredményt csak egy online keresés zárhatja le."""

import os
import time
import unittest
import urllib.request
from unittest import mock

import tests  # noqa: F401
from tests.test_clock import _ChainCase
from tests.test_field_1129 import ROW_HTML, REAL_EMPTY_HTML, EMPTY_HTML, THROTTLED_HTML, HWID, _Resp, quiet
from app import wu_core
from app.common import CommandResult
from app.gui import autofix as af
from app.gui import hwscan as hw
from app.gui.hwscan import GuiHwScanMixin


class _Cat(GuiHwScanMixin):
    target_os_path = None

    def __init__(self, busy='autofix'):
        self._task_busy = busy
        self._cat_rows = {}
        self._cat_rows_dirty = False
        self._cat_chain = hw.catalog_chain_mem_load() if self._catalog_chain_mode() else None

    def emit(self, *a, **k):
        pass


class ChainMemTest(unittest.TestCase):
    def setUp(self):
        hw.catalog_pace_reset()
        hw.catalog_chain_mem_clear('teszt')
        self.addCleanup(hw.catalog_chain_mem_clear, 'teszt')

    def _fetch(self, cat, pages):
        calls = []

        def _open(*a, **k):
            calls.append(1)
            return _Resp(pages.pop(0))
        with quiet(), mock.patch.object(urllib.request, 'urlopen', side_effect=_open):
            rows = cat._catalog_fetch_rows(HWID, None)
        return rows, len(calls)

    def test_sorokat_ado_valasz_megmarad_es_a_kovetkezo_kor_nem_kerdez(self):
        cat = _Cat()
        rows, n = self._fetch(cat, [ROW_HTML])
        self.assertEqual((len(rows), n), (1, 1))
        hw.catalog_chain_mem_save(cat._cat_chain)
        cat2 = _Cat()                                    # a következő láb: új folyamat
        rows2, n2 = self._fetch(cat2, [])
        self.assertEqual(n2, 0)                          # nem ment ki kérés
        self.assertEqual(rows2, rows)
        self.assertEqual(cat2._cat_chain_hits, 1)

    def test_bizonytalan_nulla_nem_kerul_az_emlekbe(self):
        # A Dóra_PC-s hiba osztálya: egy eltett hamis "0 sor" vitte el a Realtek-drivert.
        # A csak `searchString`-et mutató üres lap nem kifejezett "nincs találat" -> újrakérdezzük.
        cat = _Cat()
        rows, _ = self._fetch(cat, [EMPTY_HTML])
        self.assertEqual(rows, [])
        self.assertEqual((cat._cat_chain['rows'], cat._cat_chain['empty']), ({}, {}))
        hw.catalog_chain_mem_save(cat._cat_chain)
        _, n = self._fetch(_Cat(), [ROW_HTML])
        self.assertEqual(n, 1)                           # a következő kör újra megkérdezi

    def test_a_korlatozott_lapon_nincs_nincs_talalat_jelolo(self):
        # Erre épül, hogy a korlátozott lap (a Dóra-hiba oka) sosem kerülhet az `empty`-be.
        self.assertNotIn('noResultText', THROTTLED_HTML)
        self.assertIn(hw.CATALOG_THROTTLE_MARK, THROTTLED_HTML)

    def test_kifejezett_nincs_talalat_a_lancon_belul_megmarad(self):
        # 2026-12-16, explicit user decision: a katalógus kimondott "nincs találat"-ját a lánc
        # további körei nem kérdezik újra; új lánc (A láb) tiszta lappal indul.
        cat = _Cat()
        rows, _ = self._fetch(cat, [REAL_EMPTY_HTML])
        self.assertEqual(rows, [])
        self.assertEqual(cat._cat_chain['rows'], {})
        self.assertEqual(len(cat._cat_chain['empty']), 1)
        hw.catalog_chain_mem_save(cat._cat_chain)
        cat2 = _Cat()
        rows2, n2 = self._fetch(cat2, [])
        self.assertEqual((rows2, n2, cat2._cat_chain_empty_hits), ([], 0, 1))
        hw.catalog_chain_mem_clear('új lánc indul')
        _, n3 = self._fetch(_Cat(), [ROW_HTML])
        self.assertEqual(n3, 1)
        _, n4 = self._fetch(_Cat(busy='hwscan'), [ROW_HTML])   # a kézi szken sosem használja
        self.assertEqual(n4, 1)

    def test_kezi_szken_tiszta_lappal(self):
        cat = _Cat()
        self._fetch(cat, [ROW_HTML])
        hw.catalog_chain_mem_save(cat._cat_chain)
        kezi = _Cat(busy='hwscan')
        kezi.resume_mode = True                          # egy lánc után ugyanabban az ablakban
        self.assertIsNone(kezi._cat_chain)
        _, n = self._fetch(kezi, [ROW_HTML])
        self.assertEqual(n, 1)

    def test_elavult_es_serult_emlek_nem_el(self):
        mem = hw.catalog_chain_mem_load()
        mem['rows']['K|3|0'] = {'rows': [['g', 't', 's', '2026-01-01']], 'n': 1}
        mem['created'] = time.time() - hw.CATALOG_CHAIN_MEM_MAX_AGE - 10
        hw.catalog_chain_mem_save(mem)
        with quiet():
            self.assertEqual(hw.catalog_chain_mem_load()['rows'], {})
        with open(hw.catalog_chain_mem_path(), 'w', encoding='utf-8') as f:
            f.write('{csonka')
        with quiet():
            self.assertEqual(hw.catalog_chain_mem_load()['rows'], {})
        hw.catalog_chain_mem_clear('teszt')
        self.assertFalse(os.path.exists(hw.catalog_chain_mem_path()))

    def test_reszletlap_lista_az_emlekbol(self):
        cat = _Cat()
        cat._cat_hwids = {}
        cat._cat_chain['hwids']['g1'] = ['pci\\ven_10ec&dev_8168']
        with mock.patch.object(cat, '_catalog_detail_page', side_effect=AssertionError('nem kérdezhet')):
            self.assertEqual(cat._catalog_supported_hwids('g1', None), ['pci\\ven_10ec&dev_8168'])


DEV = {'PNPDeviceID': r'PCI\VEN_8086&DEV_15BB\3&1', 'HardwareID': [r'PCI\VEN_8086&DEV_15BB'], 'CompatibleID': None}
NEW = {'PNPDeviceID': r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0256\4&1', 'HardwareID': [r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0256']}


class WuCacheRuleTest(unittest.TestCase):
    def test_szabaly(self):
        sig = wu_core.pnp_id_signature([DEV])
        self.assertTrue(wu_core.wu_cache_search_ok(sig, [DEV]))
        self.assertFalse(wu_core.wu_cache_search_ok(sig, [DEV, NEW]))     # új eszköz -> online
        self.assertFalse(wu_core.wu_cache_search_ok(None, [DEV]))         # még nem volt online
        self.assertFalse(wu_core.wu_cache_search_ok(sig, None))           # bukott eszközlista


class _Wu(GuiHwScanMixin):
    def __init__(self):
        self.cmds = []

    def emit(self, *a, **k):
        pass

    def _run(self, cmd, **k):
        self.cmds.append(cmd[-1])
        return CommandResult(0, '[]', '')


class WuSearchScriptTest(unittest.TestCase):
    def test_online_jelzo_a_szkriptben(self):
        w = _Wu()
        with quiet():
            self.assertEqual(w._search_wu_api_inner(online=False), [])
            w._search_wu_api_inner()
        self.assertTrue(w.cmds[0].startswith('$WuOnline = $false'))
        self.assertTrue(w.cmds[1].startswith('$WuOnline = $true'))
        for c in w.cmds:
            self.assertIn('$Searcher.Online = $WuOnline', c)
            # a beállítás az ELSŐ keresés előtt áll
            self.assertLess(c.index('$Searcher.Online'), c.index('$Searcher.Search('))


class _Proc:
    returncode = 0

    def wait(self, *a, **k):
        return 0


class WuLoopCacheTest(_ChainCase):
    """A valódi _scan_and_install_wu_sync: melyik kör keres online / gyorsítótárból."""

    def _run_leg(self, devices_per_round, results_per_call):
        c = self.chain(('ok', 0.0))
        c._autofix_use_catalog = False
        c._si, c._nw = None, 0
        calls = []
        rounds = iter(devices_per_round)
        res = iter(results_per_call)
        c._query_pnp_devices = lambda: next(rounds)
        c._search_wu_api = lambda online=True: (calls.append('online' if online else 'cache'), next(res))[1]
        c._get_installed_driver_info = lambda: {}
        c._defer_wu_to_newer_catalog = lambda m, *a: (m, [])
        c._driver_list_checked = lambda *a, **k: ([], '')

        def _match(results, devs, exclude_uids=None):
            return [{'uid': r['UpdateID'], 'title': r['Title'], 'device': {'name': 'x', 'pnp_id': 'p'}}
                    for r in results if r['UpdateID'] not in (exclude_uids or ())]

        def _lines(proc, run, **k):
            yield 'TOTAL: 1'
            for t in getattr(proc, 'titles', []):
                yield f'FOUND: {t}'
                yield f'OK: {t}'
            yield 'DONE: Sikeres=1, Sikertelen=0'

        def _popen(cmd, **k):
            p = _Proc()
            p.titles = [r['Title'] for r in pending]
            return p
        pending = []
        orig_match = _match

        def _match_and_note(results, devs, exclude_uids=None):
            m = orig_match(results, devs, exclude_uids)
            pending[:] = [{'Title': x['title']} for x in m]
            return m
        with quiet(), mock.patch.object(af, '_match_wu_updates_to_devices', side_effect=_match_and_note), \
                mock.patch.object(af, '_iter_process_lines', side_effect=_lines), \
                mock.patch.object(af.subprocess, 'Popen', side_effect=_popen), \
                mock.patch.object(af, 'verify_failed_installs', return_value=[], create=True), \
                mock.patch.object(af.time, 'sleep'):
            c._scan_and_install_wu_sync()
        return calls, c

    U1 = {'UpdateID': 'u1', 'Title': 'Intel - System - 1.0'}

    def test_valtozatlan_eszkozok_gyorsitotarbol_majd_online_megerosites(self):
        calls, c = self._run_leg([[DEV]] * 4, [[self.U1], [self.U1], [self.U1]])
        self.assertEqual(calls, ['online', 'cache', 'online'])
        self.assertIn('Minden elérhető driver telepítve', c.text())   # csak az online kör zárhat

    def test_uj_eszkoz_utan_online(self):
        calls, _ = self._run_leg([[DEV], [DEV, NEW], [DEV, NEW], [DEV, NEW]],
                                 [[self.U1], [self.U1], [self.U1], [self.U1]])
        self.assertEqual(calls[:2], ['online', 'online'])

    def test_bukott_gyorsitotaras_kereses_utan_online(self):
        calls, _ = self._run_leg([[DEV]] * 4, [[self.U1], None, [self.U1], [self.U1]])
        self.assertEqual(calls[:3], ['online', 'cache', 'online'])
