"""Ami egyszer nem sikerült, az nem örök ítélet (2026-12-23).

A felhasználó esete (Dóra_PC): az első fix feltette a hangdrivert, a második már „nem találta meg”. Annak
az oka (katalógus-gyorsítótár) megszűnt, de két hasonló út még nyitva volt:
  - a tartós no-bind tár a csak AKKORI állapotból jött bukást („felment, de az eszköz nem vette át”) ugyanúgy
    végleges kizárásnak vette, mint a bizonyítottan nem ide való INF-et, és ezt a következő fix is örökölte;
  - a láncban hibával leálló telepítést (pnputil-hiba) „már próbáltuk”-ként jegyeztük, így az újraindítás
    után nem próbáltuk újra, a záró üzenet pedig „minden driver fent van” maradt."""

import json
import os
import unittest
from unittest import mock

from app.gui import hwscan as hs
from tests.catalog_stub import CatalogStub, device, quiet, row
from tests import test_catalog_install as tci
from tests.test_chain_1222 import CAT_SMB, SMB_PNP, _ScanCase

NIC = r'PCI\VEN_10EC&DEV_8168&SUBSYS_81681849&REV_15'
TORZS = hs._device_stem(NIC + r'\3&1')
ALLAPOT = 'felment, de az eszköz nem vette át'
TENY = 'nem alkalmazható (más gépre szabott INF)'


def bejegyzes(ok, guid='a', title='Realtek - Net - 2.0', url='', date='2024-01-01'):
    return {'pnp': TORZS, 'guid': guid, 'title': title, 'reason': ok, 'url': url, 'date': date}


class SearchTest(unittest.TestCase):
    def setUp(self):
        quiet()
        self.d = device([NIC], [], 'Realtek NIC', err=28)
        self.d['pnp_id'] = NIC + r'\3&1'
        self.rows = [row('a', 'Realtek - Net - 2.0', '2024-01-01'), row('b', 'Realtek - Net - 1.0', '2020-01-01')]

    def nyertes(self, rows, rec, lancban=False):
        s = CatalogStub(rows={'__base__': rows})
        s._catalog_chain_mode = lambda: lancban
        h = s.find(self.d, no_bind={TORZS: [rec]})
        return [h['cat_guid']] + [a[0] for a in h['alt_candidates']] if h else None

    def test_az_akkori_allapotbol_jott_bukas_nem_zar_ki(self):
        self.assertEqual(self.nyertes(self.rows[:1], bejegyzes(ALLAPOT)), ['a'])
        self.assertEqual(self.nyertes(self.rows, bejegyzes(ALLAPOT)), ['b', 'a'])       # de csak utolsóként

    def test_a_bizonyitottan_rossz_kizarva_marad(self):
        self.assertIsNone(self.nyertes(self.rows[:1], bejegyzes(TENY)))
        self.assertIsNone(self.nyertes(self.rows[:1], bejegyzes(hs.NO_BIND_REASON_OS)))

    def test_ugyanabban_a_lancban_nem_probaljuk_ujra(self):
        self.assertIsNone(self.nyertes(self.rows[:1], bejegyzes(ALLAPOT), lancban=True))


class SearchExceptionTest(unittest.TestCase):
    """Egy eszköz keresése kivétellel szállt el: ez nem „nincs hozzá csomag”."""

    def kor(self, bukasok):
        quiet()
        d = device([NIC], [], 'Realtek NIC', err=28)
        d['pnp_id'] = NIC + r'\3&1'
        s = CatalogStub()
        hivasok = []

        def keres(dev, *a, **k):
            hivasok.append(1)
            if len(hivasok) <= bukasok:
                raise KeyError('teszt')
            return {'name': 'Realtek NIC', 'pnp_id': dev['pnp_id'], 'hwid': NIC, 'wu_title': 'x', 'url': 'u',
                    'all_hwids': [NIC], 'cat_guid': 'g'}
        s._catalog_find_driver = keres
        with mock.patch.object(hs.time, 'sleep'):
            talalat = s._catalog_search_collect([d], {'X': {'inf': 'a.inf'}})
        return [h['name'] for h in talalat], [u['name'] for u in s._catalog_unreached]

    def test_masodszorra_ujraprobaljuk(self):
        self.assertEqual(self.kor(1), (['Realtek NIC'], []))

    def test_ha_ujra_elszall_nem_ellenorizhetonek_mondjuk(self):
        self.assertEqual(self.kor(9), ([], ['Realtek NIC']))


class StoreTest(unittest.TestCase):
    def setUp(self):
        quiet()
        self.s = CatalogStub()
        self.p = self.s._no_bind_store_path()
        self.addCleanup(lambda: os.path.exists(self.p) and os.remove(self.p))

    def test_uj_lanc_elfelejti_az_allapotfuggo_bukasokat(self):
        with open(self.p, 'w', encoding='utf-8') as f:
            json.dump([bejegyzes(ALLAPOT, 'a'), bejegyzes(TENY, 'b'), bejegyzes('', 'c')], f)
        self.s._no_bind_forget_state()
        self.assertEqual([r['guid'] for r in self.s._no_bind_load()], ['b'])

    def test_azonos_cimu_testver_kulon_bejegyzes(self):
        d = {'pnp_id': NIC + r'\3&1', 'wu_title': 'MS Katalógus: Realtek - Net - 2.0', 'no_bind_reason': TENY}
        self.s._no_bind_record([dict(d, cat_guid='a'), dict(d, cat_guid='b'), dict(d, cat_guid='a')])
        self.assertEqual([r['guid'] for r in self.s._no_bind_load()], ['a', 'b'])


class InstallerTest(unittest.TestCase):
    """A letöltés előtti „ezt már kipróbáltuk” kapu."""

    def letoltotte(self, rec, proven=(), lancban=False):
        class Stub(tci.InstallStub):
            def _no_bind_load(s):
                return [rec]

            def _catalog_chain_mode(s):
                return lancban

            def _install_catalog_sync(s, pool, **k):
                return super()._install_catalog_sync([dict(p, proven_guids=list(proven)) for p in pool], **k)
        h = tci.CatalogInstall()
        h.setUp()
        try:
            with mock.patch.object(tci, 'InstallStub', Stub):
                _res, stub = h.run_pool('https://x/win.cab', [], {'https://x/win.cab': tci.GOOD_INF}, {})
            return stub.cur_url is not None
        finally:
            h.tearDown()

    def test_kezi_telepitesnel_az_allapotfuggo_bukas_ujraprobalhato(self):
        rec = bejegyzes(ALLAPOT, 'w', url='https://x/win.cab')
        self.assertTrue(self.letoltotte(rec))
        self.assertFalse(self.letoltotte(rec, lancban=True))
        self.assertFalse(self.letoltotte(bejegyzes(TENY, 'w', url='https://x/win.cab')))

    def test_a_csalad_bukasa_nem_szall_at_arra_aminek_a_listajaban_ott_az_eszkoz(self):
        rec = bejegyzes(TENY, 'masik', title='Realtek - Net - 1 (9.0)', date='2026-06-01')
        self.assertFalse(self.letoltotte(rec))
        self.assertTrue(self.letoltotte(rec, proven=['w']))


class ChainRetryTest(_ScanCase):
    def lanc(self, sikerul_masodszorra):
        c = self.scan(found=[dict(CAT_SMB)])
        self.assertEqual(CAT_SMB['pnp_id'], SMB_PNP)
        self.proba = []

        def telepit(found, task_id=None):
            self.proba.append([f['name'] for f in found])
            jo = sikerul_masodszorra and len(self.proba) > 1
            c._catalog_dl_failed, c._catalog_no_bind = [], []
            c._catalog_item_states = {id(f): 'ok' for f in found} if jo else {}
            c._catalog_install_failed = [] if jo else list(found)
            return (len(found), 0, False) if jo else (0, len(found), False)
        c._install_catalog_sync = telepit
        return c

    def test_hibaval_leallt_telepitest_az_ujrainditas_utan_ujraprobaljuk(self):
        c = self.leg(self.lanc(True))
        self.assertNotIn('Minden driver fent van', c.text())
        self.assertFalse(c._autofix_stats_get('settle_search_complete'))     # a záró láb újra keres
        self.leg(c)
        self.assertEqual(self.proba, [['AMD SMBus'], ['AMD SMBus']])

    def test_masodszorra_sikerult_telepites_nem_marad_hibas(self):
        """A gyerek-eszközre kötő csomagot (AMD-eset) a katalógus siker után is újra felajánlja."""
        c = self.leg(self.lanc(True))
        self.leg(c)
        c.emitted.clear()
        self.leg(c, closing=True)
        self.assertEqual(len(self.proba), 2)
        self.assertNotIn('kétszer is hibával', c.text())
        self.assertIn('SIKERESEN BEFEJEZŐDÖTT', c.text())

    def test_uj_lanc_indulasakor_felejtunk_a_folytato_labon_nem(self):
        c = self.chain(('ok', 3.0))
        c.run_autofix()
        self.assertEqual(c.cmds.count('no-bind felejtés'), 1)
        self.assertNotIn('no-bind felejtés', self.leg(self.scan()).cmds)

    def test_ketszer_hibazo_telepites_nem_siker_es_nem_vegtelen(self):
        # A hibázó mellett minden lábon felmegy más is, tehát a lánc tovább fut: a harmadik lábon már nem
        # próbáljuk, de a lezárás kimondja.
        c = self.lanc(False)
        masik = [dict(CAT_SMB, name='Kamera', pnp_id='USB\\VID_1&PID_2\\3', wu_title='MS Katalógus: Cam 1.0')]
        telepit = c._install_catalog_sync

        def vegyes(found, task_id=None):
            telepit([f for f in found if f['name'] != 'Kamera'])
            c._catalog_item_states = {id(f): 'ok' for f in found if f['name'] == 'Kamera'}
            return len(c._catalog_item_states), 1, False
        c._install_catalog_sync = vegyes
        c.found = c.found + masik
        self.leg(c)
        c.found = c.found[:1]
        c._install_catalog_sync = telepit
        self.leg(c)
        c.emitted.clear()
        self.leg(c, closing=True)
        self.assertEqual(len(self.proba), 2)
        self.assertNotIn('SIKERESEN BEFEJEZŐDÖTT', c.text())
        self.assertIn('kétszer is hibával állt le (AMD SMBus)', c.text())


if __name__ == '__main__':
    unittest.main()
