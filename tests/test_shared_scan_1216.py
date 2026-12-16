"""2026-12-16, explicit user decision (*„a fix ablaka ne számoljon kétszer”*): a Driverek nézet
(`get_driver_usage`) és a fix ablaka (`get_autofix_delete_preview`) ugyanazt a használat-
felderítést, gép-térképet és rendszerlemez-láncot kéri, szinte egyszerre. Most a második hívó
megvárja az elsőt, és annak eredményét kapja - de csak ugyanarra a csomaglistára, csak amíg a
DriverStore nem változott, és csak SHARED_SCAN_TTL mp-ig. Bukott felderítést nem őriz meg."""

import inspect
import threading
import time
import unittest
from unittest import mock

import tests  # noqa: F401
from app import driverusage_core as duc
from app.common import CommandResult
from app.gui import autofix as af
from app.gui import drivers as gdrv
from tests.test_field_1129 import quiet


class H(gdrv.GuiDriversMixin):
    target_os_path = None
    _run = staticmethod(lambda *a, **k: CommandResult(0, '', ''))


PK = [{'published': 'oem1.inf', 'original': 'a.inf'}, {'published': 'oem2.inf', 'original': 'b.inf'}]


class SharedScanTest(unittest.TestCase):
    def _counting(self, result):
        calls = []

        def fake(run, pkgs):
            calls.append(1)
            time.sleep(0.2)
            return result() if callable(result) else result
        return calls, fake

    def test_ket_egyideju_hivas_egy_felderites(self):
        h = H()
        calls, fake = self._counting(lambda: {'usage': {}, 'raw': {}})
        out = []
        with mock.patch.object(duc, 'collect_usage_context', side_effect=fake), quiet():
            ts = [threading.Thread(target=lambda: out.append(h._shared_usage_context(PK))) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(len(calls), 1)
            self.assertIs(out[0], out[1])
            h._shared_usage_context(list(reversed(PK)))          # ugyanaz a lista más sorrendben
            self.assertEqual(len(calls), 1)

    def test_valtozott_tar_mas_lista_lejart_ido_ujraszamol(self):
        h = H()
        calls, fake = self._counting(lambda: {'usage': {}, 'raw': {}})
        with mock.patch.object(duc, 'collect_usage_context', side_effect=fake), quiet():
            h._shared_usage_context(PK)
            h.invalidate_driver_cache()                          # pl. egy törlés után
            h._shared_usage_context(PK)
            self.assertEqual(len(calls), 2)
            h._shared_usage_context(PK[:1])                      # más csomaglista
            self.assertEqual(len(calls), 3)
            k, _t, v = h._shared_scan_vals['usage']
            h._shared_scan_vals['usage'] = (k, time.monotonic() - h.SHARED_SCAN_TTL - 1, v)
            h._shared_usage_context(PK[:1])                      # lejárt
            self.assertEqual(len(calls), 4)

    def test_bukott_felderites_nem_marad_meg(self):
        h = H()
        calls, fake = self._counting(None)
        with mock.patch.object(duc, 'collect_usage_context', side_effect=fake), quiet():
            self.assertIsNone(h._shared_usage_context(PK))
            self.assertIsNone(h._shared_usage_context(PK))
        self.assertEqual(len(calls), 2)

    def test_a_gep_terkep_egyszer_keszul(self):
        h = H()
        ctx = {'usage': {}, 'raw': {'nodes': [{'id': 'x'}]}}
        with mock.patch.object(H, '_build_machine_map_uncached', return_value={'machine': {'m': 1}}) as mm, quiet():
            a = h._build_machine_map(ctx, PK)
            b = h._build_machine_map(ctx, list(reversed(PK)))
        self.assertEqual(mm.call_count, 1)
        self.assertIs(a, b)
        with mock.patch.object(H, '_build_machine_map_uncached', return_value={'machine': None, 'machine_error': 'x'}) as mm2, quiet():
            ctx2 = {'raw': {}}
            h._build_machine_map(ctx2, PK)
            h._build_machine_map(ctx2, PK)
        self.assertEqual(mm2.call_count, 2)                      # a hibás térkép nem marad meg

    def test_rendszerlemez_lanc_kozos(self):
        h = H()
        with mock.patch('app.wu_core._collect_boot_path_protection', return_value=(set(), [], True)) as bp, quiet():
            h._shared_boot_protection()
            h._shared_boot_protection()
        self.assertEqual(bp.call_count, 1)

    def test_a_fix_ablaka_a_kozoset_hasznalja(self):
        src = inspect.getsource(af.GuiAutofixMixin.get_autofix_delete_preview)
        self.assertIn('self._shared_usage_context(drivers)', src)
        self.assertIn('pool.submit(self._shared_boot_protection)', src)
        self.assertNotIn('collect_usage_context(self._run', src)
        self.assertIn('self._shared_usage_context(', inspect.getsource(gdrv.GuiDriversMixin.get_driver_usage))


if __name__ == '__main__':
    unittest.main()
