"""2026-12-16, explicit user decision (*„ha tényleg felesleges és semmilyen vesztés nem lesz …
csinaljuk”*): ugyanazt ne kérdezze le feleslegesen. Terep (Dell G15 5530, Build 422): a lánc
36 DISM- és 85 WMI-lekérdezést futtatott; két esetben ugyanazt, közben semmilyen változás nélkül.

1. A katalógus-zárókör az utolsó WU-kör eszközlistáját és telepített-driver állapotát használja,
   HA az a kör semmit nem telepített („nincs több” kilépés) - telepítés után mindig friss.
2. Két egyidejű csomaglista-kérés (a Driverek nézet és a fix ablaka) egy DISM-et futtat."""

import threading
import time
import unittest
from unittest import mock

import tests  # noqa: F401
from app import drivers_core
from app.gui import drivers as gdrv
from tests.test_speedup_1215 import DEV, _Proc
from tests.test_clock import _ChainCase
from tests.test_field_1129 import quiet
from app.common import CommandResult


class ClosingRoundReuseTest(_ChainCase):
    def _count(self, devices_per_round, results_per_call):
        n = {'pnp': 0, 'inst': 0}
        c = self.chain(('ok', 0.0))
        c._autofix_use_catalog = True
        c._si, c._nw = None, 0
        rounds = iter(devices_per_round)
        res = iter(results_per_call)

        def _pnp():
            n['pnp'] += 1
            return next(rounds)

        def _inst():
            n['inst'] += 1
            return {'P': {'inf': 'x.inf', 'version': '1', 'date': '', 'provider': 'Microsoft'}}

        c._query_pnp_devices = _pnp
        c._search_wu_api = lambda online=True: next(res)
        c._get_installed_driver_info = _inst
        c._defer_wu_to_newer_catalog = lambda m, *a: (m, [])
        c._driver_list_checked = lambda *a, **k: ([], '')
        c._catalog_search_collect = lambda *a, **k: []
        pending = []

        def _match(results, devs, exclude_uids=None):
            m = [{'uid': r['UpdateID'], 'title': r['Title'], 'device': {'name': 'x', 'pnp_id': 'p'}}
                 for r in results if r['UpdateID'] not in (exclude_uids or ())]
            pending[:] = [{'Title': x['title']} for x in m]
            return m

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
        from app.gui import autofix as af
        with quiet(), mock.patch.object(af, '_match_wu_updates_to_devices', side_effect=_match), \
                mock.patch.object(af, '_iter_process_lines', side_effect=_lines), \
                mock.patch.object(af.subprocess, 'Popen', side_effect=_popen), \
                mock.patch.object(af, 'verify_failed_installs', return_value=[], create=True), \
                mock.patch.object(af.time, 'sleep'):
            c._scan_and_install_wu_sync()
        return n, c

    def test_semmit_nem_telepito_utolso_kor_utan_nincs_ujra_lekerdezes(self):
        u1 = {'UpdateID': 'u1', 'Title': 'Intel - System - 1.0'}
        # 1. kör: telepít; 2. kör (gyorsítótárból): semmi -> online megerősítés; 3. kör: semmi
        n, _c = self._count([[DEV]] * 3, [[u1], [], []])
        self.assertEqual(n['pnp'], 3)          # csak a 3 WU-kör, a zárókör nem kérdez újra
        self.assertEqual(n['inst'], 3)

    def test_telepites_utan_a_zarokor_friss_adatot_ker(self):
        us = [[{'UpdateID': f'u{i}', 'Title': f'Intel - System - {i}.0'}] for i in range(1, 5)]
        n, _c = self._count([[DEV]] * 5, us)    # mind a 4 kör telepít, a kilépés nem "nincs több"
        self.assertEqual(n['pnp'], 5)          # 4 WU-kör + a zárókör friss lekérdezése
        self.assertEqual(n['inst'], 5)


class ConcurrentDriverListTest(unittest.TestCase):
    def test_ket_egyideju_keres_egy_dism(self):
        class H(gdrv.GuiDriversMixin):
            target_os_path = None
            _run = staticmethod(lambda *a, **k: CommandResult(0, '', ''))
        h = H()
        calls = []

        def slow(run, why):
            calls.append(1)
            time.sleep(0.3)
            return [{'published': 'oem1.inf'}]
        out = []
        with mock.patch.object(drivers_core, 'get_third_party_drivers', side_effect=slow), quiet():
            ts = [threading.Thread(target=lambda: out.append(h._get_third_party_drivers())) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(len(calls), 1)
            self.assertEqual(out[0], out[1])
            h.invalidate_driver_cache()                     # egy módosítás után újra lekérdez
            h._get_third_party_drivers()
            self.assertEqual(len(calls), 2)


if __name__ == '__main__':
    unittest.main()
