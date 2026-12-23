"""Azonos CÍMŰ WU-csomagok (2026-12-23).

A telepítő szkript eddig csak a csomag címét írta vissza, a Windows Update viszont ugyanazt a címet több
UpdateID-val is adja (terep: `iigd_ext 26.20.100.7262` kétszer; az Intel chipset-csomagok közös 10.1.x
verziója). Ebből három hiba jött: a kézi listában a bukott sor is „települt" lett, a láncban nem a
bukott csomag került a kizártak közé, és az utóellenőrzés egy testvér sikerét a bukottnak tulajdonította.
A szkript most minden csomag elé kiírja az UpdateID-t (`UID:` sor)."""

import unittest

from app.wu_core import _build_wu_install_ps, verify_failed_installs
from tests.test_chain_1222 import SMB_PNP, WU_SMB, _ScanCase
from tests.test_manual_install_refresh import _S, _install, _res
from tests.catalog_stub import quiet

CIM = 'INTEL - System - 10.1.1.44'
A = {'update_id': 'ua', 'name': 'Intel SMBus', 'wu_title': CIM}
B = {'update_id': 'ub', 'name': 'Intel LPC', 'wu_title': CIM}


def pkg(n, ver):
    return {'published': f'oem{n}.inf', 'version': ver}


class VerifyTest(unittest.TestCase):
    ELOTTE = [pkg(1, '5.0.0.1')]

    def ellenoriz(self, bukott, uj, siker=()):
        utana = self.ELOTTE + [pkg(10 + i, v) for i, v in enumerate(uj)]
        return sorted(verify_failed_installs(bukott, self.ELOTTE, utana, siker))

    def test_a_testver_sikere_nem_igazolja_a_bukottat(self):
        self.assertEqual(self.ellenoriz([CIM], ['10.1.1.44'], [CIM]), [])
        self.assertEqual(self.ellenoriz([CIM], ['10.1.1.44', '10.1.1.44'], [CIM]), [CIM])

    def test_ket_bukott_egy_uj_csomaggal_nem_igazolt(self):
        # Egy új csomag két bukottra: nem tudni, melyiké - egyiket sem állítjuk.
        self.assertEqual(self.ellenoriz([CIM, CIM], ['10.1.1.44']), [])
        self.assertEqual(self.ellenoriz([CIM, CIM], ['10.1.1.44', '10.1.1.44']), [CIM])

    def test_mas_cimu_testver_azonos_verzioval(self):
        # Terep: az Intel chipset-csomagok (ISST, PCI-híd, SMBus) mind ugyanazt a 10.1.x verziót viselik.
        self.assertEqual(self.ellenoriz(['INTEL - System - 10.1.1.44'], ['10.1.1.44'], ['Intel Chipset (10.1.1.44)']), [])

    def test_hamis_kod4_tovabbra_is_siker(self):
        self.assertEqual(self.ellenoriz(['Intel - Net - 12.19.2.57'], ['12.19.2.57']), ['Intel - Net - 12.19.2.57'])


class ScriptTest(unittest.TestCase):
    def test_minden_csomag_elott_ott_az_azonositoja(self):
        ps = _build_wu_install_ps(target_uids=['a'])
        self.assertLess(ps.index('"UID: $($U.Identity.UpdateID)"'), ps.index('"FOUND: $($U.Title)"'))
        self.assertLess(ps.rindex('"UID: $($U.Identity.UpdateID)"'), ps.index('"DLONE: $idx/$total $t"'))
        self.assertEqual(ps.count('"UID: '), 2)


class ManualTest(unittest.TestCase):
    def sorok(self, *kimenet):
        """(uid, sorok) párokból a szkript kimenete."""
        out = []
        for uid, _sor in kimenet:
            out += [f'UID: {uid}\n', f'FOUND: {CIM}\n']
        for uid, sor in kimenet:
            out += [f'UID: {uid}\n', f'DLONE: 1/2 {CIM}\n', f'{sor}\n']
        return out + ['DONE: Sikeres=1, Sikertelen=1\n']

    def test_csak_a_felment_sor_lesz_kesz(self):
        pool = [dict(A), dict(B)]
        s, (ok, fail, _c) = _install(pool, self.sorok(('ua', f'FAIL: [kód=5] {CIM}'), ('ub', f'OK: {CIM}')))
        self.assertEqual((ok, fail), (1, 1))
        s._report_hw_install_items([0, 1], pool)
        self.assertEqual([p.get('install_state') for p in pool], [None, 'ok'])
        self.assertNotIn('UID:', s.logs())

    def test_a_nem_ajanlott_testver_nem_tunik_el_nyom_nelkul(self):
        pool = [dict(A), dict(B)]
        s, _ = _install(pool, self.sorok(('ub', f'OK: {CIM}')))
        s._report_hw_install_items([0, 1], pool)
        self.assertEqual([p.get('install_state') for p in pool], ['already', 'ok'])
        self.assertIn('már telepítettként látja', s.logs())


class ChainTest(_ScanCase):
    def test_a_bukott_csomag_kerul_a_kizartak_koze(self):
        ikrek = [dict(WU_SMB, UpdateID=u) for u in ('rossz', 'jo')]
        c = self.scan(wu=ikrek)
        self.assertTrue(SMB_PNP)
        lefutott = []

        def outcome(title):
            uid = c.requested[-1][sum(1 for k, _u in lefutott if k == len(c.requested))]
            lefutott.append((len(c.requested), uid))
            return [f'UID: {uid}', f'OK: {title}' if uid == 'jo' else f'FAIL: [kód=5] {title}']
        c.outcome = outcome
        # A két csomag két külön eszközé: a szűrők egyiket sem dobják el.
        from unittest import mock
        from app.gui import autofix as af

        def parosit(results, devs, exclude_uids=None):
            return [{'uid': r['UpdateID'], 'title': r['Title'], 'device': {'name': r['UpdateID'], 'pnp_id': r['UpdateID']}}
                    for r in results if r['UpdateID'] not in (exclude_uids or ())]
        with mock.patch.object(af, '_match_wu_updates_to_devices', side_effect=parosit), \
                mock.patch.object(af, '_filter_wu_older_duplicates', side_effect=lambda m, w: (m, [])), \
                mock.patch.object(af, '_filter_wu_downgrades', side_effect=lambda m, w, i, *a, **k: (m, [])):
            self.leg(c)
        self.assertEqual(c._autofix_stats_get('wu_failed_uids'), ['rossz'])
        self.assertEqual(c._autofix_stats_get('wu_ok_uids'), ['jo'])
        self.assertEqual([u for _k, u in lefutott], ['rossz', 'jo'])      # a felmentet nem tesszük fel újra


if __name__ == '__main__':
    unittest.main()
