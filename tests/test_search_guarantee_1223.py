"""A driver-keresés két garanciája (2026-12-23, explicit user decision: *„mindig minden esetben
kapjon drivert az eszköz ha az kaphat és van hozzá … elfogadhatatlan, hogy … vagy nem talál hozzá
drivert, vagy rossz drivert rak fel hozzá”*):

  1. RÁSZORULÓ eszköz (nincs drivere / hibakódos / a Windows alapdriverén fut) mindig kap csomagot,
     ha a lehozott sorok között van letölthető, hozzá való és korábban meg nem bukott;
  2. BIZONYÍTOTTAN nem hozzá való csomag soha nem jelölt - se nyertes, se tartalék.

A forgatókönyveket a `catalog_stub.gen_scenario` gyártja; a „hozzá való”-t itt a döntéstől
függetlenül, a teljes sorhalmazon számoljuk ki."""

import unittest

from app.catalogpick_core import DRIVER_FIXABLE_ERROR_CODES
from app.gui.hwscan import _device_stem
from app.wu_core import _is_inbox_driver, catalog_supports_device, is_specific_hwid
from tests.catalog_stub import CatalogStub, device, gen_scenario, quiet, row

ESETEK = 4000


def raszorulo(item, inst):
    return (not (inst.get('inf') or inst.get('version'))
            or int(item.get('err_code') or 0) in DRIVER_FIXABLE_ERROR_CODES
            or (bool(item.get('generic_ok')) and _is_inbox_driver(inst)))


def jo_csomagok(item, inst, stub, no_bind, sup):
    """Minden lehozott sor, ami letölthető, nem bizonyítottan más eszközé, nem bukott meg, és nem ARM-os."""
    kulcsok = [k.lower() for k in stub._catalog_query_keys(item)[0]]
    rossz = {r['guid'] for r in no_bind.get(_device_stem(item['pnp_id']), [])}
    dev = {h.lower() for h in item['all_hwids']}
    csere = bool(item.get('generic_ok')) and _is_inbox_driver(inst)
    jo = set()
    for k in kulcsok:
        v = stub.rows.get(k, stub.rows.get('__base__', []))
        for g, t, szoveg, _d in ([] if v == 'ERR' else v):
            if (g in rossz or g in stub.no_url or 'arm64' in szoveg
                    or (csere and t.lower().startswith('microsoft'))):
                continue
            if sup.get(g) is None or catalog_supports_device(dev, sup[g], t)[0]:
                jo.add(g)
    return jo


class GuaranteeTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def test_raszorulo_eszkoz_mindig_kap_ha_van(self):
        ures, db = [], 0
        for seed in range(ESETEK):
            item, installed, stub, no_bind, sup = gen_scenario(seed)
            inst = installed.get(item['pnp_id'].upper()) or {}
            if not raszorulo(item, inst) or not jo_csomagok(item, inst, stub, no_bind, sup):
                continue
            db += 1
            if stub.find(item, installed, no_bind) is None:
                ures.append(seed)
        self.assertGreater(db, 500)
        self.assertEqual(ures[:20], [], f'{len(ures)} / {db} rászoruló eszköz üres kézzel maradt')

    def test_bizonyitottan_rossz_csomag_soha_nem_jelolt(self):
        for seed in range(ESETEK):
            item, installed, stub, no_bind, sup = gen_scenario(seed)
            hit = stub.find(item, installed, no_bind)
            if not hit:
                continue
            dev = {h.lower() for h in item['all_hwids']}
            for g, t in ([(hit['cat_guid'], hit['wu_title'].replace('MS Katalógus: ', ''))]
                         + [(a[0], a[1]) for a in hit['alt_candidates']]):
                if sup.get(g):
                    self.assertTrue(catalog_supports_device(dev, sup[g], t)[0], (seed, g, t))


INBOX = {'version': '10.0.19041.1', 'date': '2006-06-21', 'provider': 'Microsoft', 'inf': 'machine.inf'}
USB3 = [r'PCI\VEN_8086&DEV_9D2F&SUBSYS_505117AA&REV_21', r'PCI\VEN_8086&DEV_9D2F&SUBSYS_505117AA',
        r'PCI\VEN_8086&DEV_9D2F&CC_0C0330']


def allapot(item, inst):
    return {item['pnp_id'].upper(): inst}


class RulesTest(unittest.TestCase):
    """Egy-egy szabály, a terepi esetével."""

    def setUp(self):
        quiet()

    def test_osztalykodos_egyezes_csak_az_smbuson_zar_ki(self):
        # 404 chipen mérve az idegen kiadású, csak osztálykódon illő csomag MIND SMBus-os tapipadé:
        # ott a chip a busz, nem a tapipad. Bármely más eszköznél a kiadó neve nem számít.
        kartya = 'pci\\ven_10ec&dev_522a&cc_ff00'
        self.assertTrue(catalog_supports_device([kartya], [kartya], 'Lenovo - System - 1.0')[0])
        self.assertTrue(catalog_supports_device([kartya], [kartya])[0])
        smbus = 'pci\\ven_8086&dev_9d23&cc_0c05'
        self.assertFalse(catalog_supports_device([smbus], [smbus], 'Synaptics - System - 19.5')[0])
        self.assertTrue(catalog_supports_device([smbus], [smbus], 'INTEL - System - 10.1')[0])

    def test_az_apple_csomagja_csak_apple_gepre_vagy_apple_eszkozre(self):
        # Négy ThinkPad-láncban (2026-08) az Intel USB-vezérlőre minden körben az Apple Boot Camp
        # csomagja nyert, és a Windows egyszer sem fogadta el.
        d = device(USB3, [r'PCI\VEN_8086&DEV_9D2F'], 'USB 3.0', generic_ok=True)
        stub = CatalogStub(rows={'__base__': [row('ap', 'Apple - USB - 6.0.0.1', '2024-01-01'),
                                              row('in', 'INTEL - USB - 10.1.1.44', '2018-01-01')]},
                           supported={'ap': ['pci\\ven_8086&dev_9d2f'], 'in': ['pci\\ven_8086&dev_9d2f']})
        stub._catalog_machine_maker = lambda: 'LENOVO'
        hit = stub.find(d, allapot(d, INBOX))
        self.assertEqual((hit['cat_guid'], hit['alt_candidates']), ('in', []))
        stub._catalog_machine_maker = lambda: 'Apple Inc.'
        self.assertEqual(stub.find(d, allapot(d, INBOX))['cat_guid'], 'ap')
        tel = device([r'USB\VID_05AC&PID_12A8'], [], 'iPhone', err=28)
        stub = CatalogStub(rows={'__base__': [row('ap', 'Apple - USB - 6.0.0.1', '2024-01-01')]})
        stub._catalog_machine_maker = lambda: 'LENOVO'
        self.assertIsNotNone(stub.find(tel))

    def test_link_nelkul_a_kovetkezo_jelolt_jon(self):
        d = device(USB3, [], 'USB 3.0', err=28)
        rows = {'__base__': [row('a', 'INTEL - USB - 3.0', '2024-01-01'), row('b', 'INTEL - USB - 2.0', '2022-01-01')]}
        hit = CatalogStub(rows=rows, no_url=['a']).find(d)
        self.assertEqual((hit['cat_guid'], hit['alt_candidates']), ('b', []))
        # Ha egyik link sem jön le, az nem „nincs hozzá csomag”, hanem „nem tudtuk megkérdezni”.
        stub = CatalogStub(rows=rows, no_url=['a', 'b'])
        self.assertIsNone(stub.find(d))
        self.assertTrue(stub._catalog_query_failed[0]['total'])

    def test_exe_telepito_helyett_a_kovetkezo_jelolt(self):
        d = device(USB3, [], 'USB 3.0', err=28)
        stub = CatalogStub(rows={'__base__': [row('a', 'INTEL - USB - 3.0', '2024-01-01'),
                                              row('b', 'INTEL - USB - 2.0', '2022-01-01')]})
        stub._catalog_download_url = lambda g, c, n='': f'https://stub/{g}.exe' if g == 'a' else f'https://stub/{g}.cab'
        self.assertEqual(stub.find(d)['cat_guid'], 'b')
        stub._catalog_download_url = lambda g, c, n='': f'https://stub/{g}.exe'
        self.assertEqual(stub.find(d)['cat_guid'], 'a')      # a telepítő néven nevezi, miért nem megy fel

    def test_csak_mas_windowsra_cimkezett_sorok_utan_melyebbre_nezunk(self):
        # Az első három lap a legfrissebbeké: ha mind Win11-es, egy Win10-es gép drivere mélyebben van.
        d = device(USB3, [], 'USB 3.0', err=28)
        uj = [row('w11', 'INTEL - USB - 9.0', '2026-01-01', 'windows 11 client, version 24h2')]
        regi = uj + [row('w10', 'INTEL - USB - 2.0', '2019-01-01')]

        class Stub(CatalogStub):
            def _catalog_fetch_rows(s, hwid, ssl_ctx, max_pages=3, deep=False, **kw):
                return list(regi if max_pages > 3 else uj)

            def _catalog_key_truncated(s, hwid, max_pages=3, deep=False):
                return max_pages <= 3

            def _catalog_row_score(s, szoveg):
                return None if 'windows 11' in szoveg else 3
        hit = Stub().find(d)
        self.assertEqual(hit['cat_guid'], 'w10')
        self.assertEqual([a[0] for a in hit['alt_candidates']], ['w11'])

    def test_kiegeszito_csomag_csak_az_alapdriver_utan(self):
        # 2026-08-31: a hangeszközre a „Huawei - Extension” nyert az alapdriver előtt.
        d = device([r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA2292'], [], 'Realtek Audio', err=28)
        stub = CatalogStub(rows={'__base__': [row('ext', 'Huawei - Extension - 27.0.2.18', '2026-01-01'),
                                              row('alap', 'Realtek - MEDIA - 6.0.9000.1', '2021-01-01')]})
        hit = stub.find(d)
        self.assertEqual([hit['cat_guid']] + [a[0] for a in hit['alt_candidates']], ['alap', 'ext'])

    def test_kompozit_szulore_marad_a_verzio_kapu(self):
        # 2026-08-05 (Razer, Creative): a szülő helyes drivere az usb.inf, nem cserejelölt.
        d = device([r'USB\VID_1532&PID_0084'], [], 'USB összetett eszköz')
        inst = dict(INBOX, inf='usb.inf')
        stub = CatalogStub(rows={'__base__': [row('rz', 'Razer - HIDClass - 6.2.9200.16545', '2025-01-01')]})
        self.assertIsNone(stub.find(d, allapot(d, inst)))

    def _hangvezerlo(self, jo=()):
        """A fejlesztői gép (HP 8054, A170) élő esete: 256 sor, mind a `CC_0401`/`CC_040380` vezérlőé, a gépé
        `CC_040300`. A 120-as keret után a 121. sor „nem tudjuk"-ként nyert, hat fölösleges letöltéssel."""
        d = device([r'PCI\VEN_8086&DEV_A170&SUBSYS_8054103C&REV_31', r'PCI\VEN_8086&DEV_A170&CC_040300'],
                   [r'PCI\VEN_8086&DEV_A170'], 'High Definition Audio hangvezérlő', generic_ok=True)
        rows = [row(f'g{i}', f'Intel(R) Corporation - System - 9.21.0.{5000 - i}', f'{2022 - i // 60}-{12 - i // 5 % 12:02d}-01')
                for i in range(256)]
        idegen = ['pci\\ven_8086&dev_a170&cc_0401', 'pci\\ven_8086&dev_a170&cc_040380']
        sup = {f'g{i}': ['pci\\ven_8086&dev_a170'] if i in jo else idegen for i in range(256)}
        return d, CatalogStub(rows={'__base__': rows}, supported=sup)

    def test_sok_rossz_sor_utan_sem_talalgatunk(self):
        d, stub = self._hangvezerlo()
        self.assertIsNone(stub.find(d, allapot(d, INBOX)))

    def test_a_ketszazotvenedik_sorban_levo_jo_csomagot_is_megtalaljuk(self):
        d, stub = self._hangvezerlo(jo=(250,))
        hit = stub.find(d, allapot(d, INBOX))
        self.assertEqual((hit['cat_guid'], hit['proven_guids']), ('g250', ['g250']))

    def test_jol_mukodo_eszkoznek_nem_ajanlunk_ellenorizetlent(self):
        d, stub = self._hangvezerlo()
        d['generic_ok'] = False
        gyari = {'inf': 'oem7.inf', 'version': '9.0.0.1', 'date': '2010-01-01', 'provider': 'Intel'}
        self.assertIsNone(stub.find(d, allapot(d, gyari)))

    def test_naprakesz_gyari_driverre_egyetlen_reszletlap_sem_kell(self):
        d = device(USB3, [], 'USB 3.0')
        stub = CatalogStub(rows={'__base__': [row('a', 'INTEL - USB - 1.0', '2018-01-01')]})
        stub._catalog_supported_hwids = lambda g, c: self.fail('fölösleges részletlap-kérés')
        inst = {'version': '2.0', 'date': '2020-01-01', 'provider': 'INTEL', 'inf': 'oem3.inf'}
        self.assertIsNone(stub.find(d, allapot(d, inst)))


class DetailPageTest(unittest.TestCase):
    """A részletlap helyett kapott hibaoldal nem adat (élőben: 302 -> `Thanks.aspx?id=190`, 200-as válasz)."""

    HIBA = '<html><title>Microsoft Update Catalog</title><div id="errorPageDisplayedError">[Error number: 8DDD0010]</div></html>'
    JO = ('<html><div id="scopedViewInline"><div id="driverhwIDs"><div>pci\\ven_8086&amp;dev_a170</div></div></div></html>')

    def lap(self, *valaszok):
        quiet()
        import io
        from unittest import mock
        from app.gui.hwscan import GuiHwScanMixin
        h = GuiHwScanMixin()
        with mock.patch('urllib.request.urlopen', side_effect=[io.BytesIO(v.encode()) for v in valaszok]), \
                mock.patch('time.sleep'):
            elso = h._catalog_supported_hwids('g1', None)
            masodik = h._catalog_supported_hwids('g1', None) if len(valaszok) > 2 else None
        return elso, masodik

    def test_hibaoldal_utan_ujraprobaljuk(self):
        self.assertEqual(self.lap(self.HIBA, self.JO)[0], ['pci\\ven_8086&dev_a170'])

    def test_a_hibaoldalt_nem_jegyezzuk_meg(self):
        self.assertEqual(self.lap(self.HIBA, self.HIBA, self.HIBA, self.JO), (None, ['pci\\ven_8086&dev_a170']))


class QueryKeyTest(unittest.TestCase):
    """A katalógus élőben mérve ezekre az alakokra is ad sort, és mindegyikre egyetlen kiadótól."""

    def kulcsok(self, *ids, compat=()):
        d = device(list(ids))
        d['compat_ids'] = list(compat)
        return CatalogStub()._catalog_query_keys(d)[0]

    def test_szoftverkomponens_es_nyomtato(self):
        self.assertEqual(self.kulcsok(r'SWC\PROVIDER_INTEL_COMPONENT_ICLSCLIENT'),
                         [r'SWC\PROVIDER_INTEL_COMPONENT_ICLSCLIENT'])
        self.assertEqual(self.kulcsok(r'USBPRINT\Hewlett-PackardHP_La6B56'), [r'USBPRINT\Hewlett-PackardHP_La6B56'])
        self.assertEqual(self.kulcsok(r'SWC\GENERICCOMPONENT'), [])

    def test_guid_buszos_azonositora_a_neve_a_kulcs(self):
        # Dell G15 szenzor (2026-11-24): `{GUID}\ISH_MINIPORT` 0 sor, `ISH_MINIPORT` 50 sor.
        self.assertEqual(self.kulcsok(r'{33D3-436}\X', r'{A5DA6E30-D1FD-438A-A091-BB66A6158436}\ish_miniport'),
                         ['ish_miniport'])

    def test_kompatibilis_azonosito_ha_mas_kulcs_nincs(self):
        self.assertEqual(self.kulcsok(r'ACPI\PNP0501', compat=[r'PCI\VEN_8086', r'PCI\VEN_8086&CC_0C05',
                                                               r'USB\VID_0BDA&PID_5411']), [r'USB\VID_0BDA&PID_5411'])
        self.assertNotIn(r'USB\VID_0BDA&PID_5411',
                         self.kulcsok(r'USB\VID_1111&PID_2222', compat=[r'USB\VID_0BDA&PID_5411']))

    def test_az_uj_alakok_nem_szamitanak_teendonek_a_zaro_jelentesben(self):
        self.assertFalse(is_specific_hwid(r'SWC\PROVIDER_INTEL_COMPONENT_ICLSCLIENT'))


if __name__ == '__main__':
    unittest.main()
