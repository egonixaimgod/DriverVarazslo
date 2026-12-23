r"""2026-12-23: a Lenovo 20Q1 hangdriverét a program nem találta meg, csak a Vantage tette fel.

Az ok a saját szabályunk volt: a „csak az osztálykódon illeszkedik = kizárás” (2026-09-21, Alps) az Intel
hangbusz-driverét (Smart Sound Technology) minden laptop-generáción kidobta, mert az Intel ezt a csomagot
eleve `PCI\VEN_8086&DEV_xxxx&CC_040380` alakú azonosítóra adja ki. A Realtek csomagja viszont az új
hangbuszon (`INTELAUDIO\`) megjelenő kodekre szól, tehát a busz drivere nélkül az sem jött.

A csomagok címe, dátuma és azonosító-listája az élő katalógusból, szó szerint (2026-12-23). Az Intel-csomag
INF-jei (IntcAudioBus/IntcOED/IntcDMic/IntcSDW/IntcSST/DetectionVerificationDrv) egy valóban letöltött
cab-ból. A laptop vezérlőjének azonosítója (`DEV_9DC8`) a processzorból (i5-8365U) következik, a napló
nem írja ki. A kodekek azonosítója (`VEN_10EC&DEV_0257&SUBSYS_17AA2288`) a naplóból való.
"""
import io
import os
import shutil
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

from tests.catalog_stub import CatalogStub, device, row, quiet
from tests import test_chain_1222 as chain
from app import audiobus_core as ab
from app import dupdrivers_core
from app import win32
from app.common import CommandResult
from app.gui.hwscan import GuiHwScanMixin
from app.wu_core import catalog_supports_device

SST_TITLE = 'Intel(R) Corporation - System - 10.23.0.4880'
SST_IDS = [r'pci\ven_8086&dev_02c8&cc_0401', r'pci\ven_8086&dev_02c8&cc_040380',
           r'pci\ven_8086&dev_06c8&cc_0401', r'pci\ven_8086&dev_06c8&cc_040380',
           r'pci\ven_8086&dev_9dc8&cc_0401', r'pci\ven_8086&dev_9dc8&cc_040380',
           r'pci\ven_8086&dev_a348&cc_0401', r'pci\ven_8086&dev_a348&cc_040380']


def ctrl_ids(dev='9DC8', cc='040380'):
    p = rf'PCI\VEN_8086&DEV_{dev}'
    return [p + '&SUBSYS_228617AA&REV_30', p + '&SUBSYS_228617AA', f'{p}&CC_{cc}', f'{p}&CC_{cc[:4]}']


CTRL = ctrl_ids()[0] + r'\3&11583659&0&FB'
RTK_HW = r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA2288'
HDMI_HW = r'HDAUDIO\FUNC_01&VEN_8086&DEV_280B&SUBSYS_80860101'
RTK = RTK_HW + r'&REV_1000\4&1D8A9EF6&0&0001'
HDMI = HDMI_HW + r'&REV_1000\4&1D8A9EF6&0&0201'


def node(dev_id, parent='', hw=(), name='', inf='', present=True, problem=0):
    return {'id': dev_id, 'parent': parent, 'present': present, 'problem': problem, 'hwids': list(hw),
            'compat': [], 'inf': inf, 'cls': 'MEDIA', 'friendly': name, 'desc': name}


def lenovo_nodes():
    return [node(CTRL, r'ACPI\PNP0A08\0', ctrl_ids(), 'High Definition Audio Controller', 'hdaudbus.inf'),
            node(RTK, CTRL, [RTK_HW + '&REV_1000', RTK_HW], 'Realtek Audio', 'hdaudio.inf'),
            node(HDMI, CTRL, [HDMI_HW + '&REV_1000', HDMI_HW], 'Intel(R) Display Audio', 'hdaudio.inf'),
            # egy korábbi gép szellem-kodekje ugyanitt: nem számít
            node(r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0236&SUBSYS_10280968&REV_1000\4&1D8A9EF6&0&0001', CTRL,
                 present=False)]


class MakerRuleTest(unittest.TestCase):
    """Az osztálykódos egyezés jó, kivéve az SMBus-on: ott csak a chip SAJÁT gyártójától."""

    def ok(self, dev_ids, sup, title):
        return catalog_supports_device([d.lower() for d in dev_ids], sup, title)[0]

    def test_intel_hangbusz_minden_generacion_illik(self):
        for dev in ('9D71', '9DC8', '02C8', 'A0C8', '51C8', '51CA', '7E28'):
            sup = [rf'pci\ven_8086&dev_{dev.lower()}&cc_0401', rf'pci\ven_8086&dev_{dev.lower()}&cc_040380']
            self.assertTrue(self.ok(ctrl_ids(dev), sup, SST_TITLE), dev)

    def test_realtek_sajat_kartyaolvasoja_illik(self):
        dev = [r'PCI\VEN_10EC&DEV_522A&SUBSYS_228617AA&REV_01', r'PCI\VEN_10EC&DEV_522A&SUBSYS_228617AA',
               r'PCI\VEN_10EC&DEV_522A&CC_FF0000', r'PCI\VEN_10EC&DEV_522A&CC_FF00']
        self.assertTrue(self.ok(dev, [r'pci\ven_10ec&dev_522a&cc_ff00'],
                                'Realtek Semiconductor Corp. - MTD - 10.0.19042.21339'))

    def test_idegen_ceg_csomagja_tovabbra_is_kizarva(self):
        smbus = [r'PCI\VEN_8086&DEV_A123&SUBSYS_8054103C&REV_31', r'PCI\VEN_8086&DEV_A123&SUBSYS_8054103C',
                 r'PCI\VEN_8086&DEV_A123&CC_0C0500', r'PCI\VEN_8086&DEV_A123&CC_0C05']
        sup = [r'acpi\len001c', r'pci\ven_8086&dev_a123&cc_0c05']
        for title in ('AlpsAlpine - System - 10.4200.1616.141', 'Synaptics - System - 19.5.35.1',
                      'ELAN - System - 21.12.4.1', 'System Driver Update (2.0.0.29)', ''):
            ok, cc = catalog_supports_device([d.lower() for d in smbus], sup, title)
            self.assertFalse(ok, title)
            self.assertEqual(cc, r'pci\ven_8086&dev_a123&cc_0c05', title)

    def test_a_gyarto_neve_csak_a_cim_elejen_szamit(self):
        smbus = r'pci\ven_8086&dev_9d23&cc_0c05'
        self.assertTrue(self.ok([smbus], [smbus], 'INTEL - System - 10.1.1.44'))
        self.assertFalse(self.ok([smbus], [smbus], 'Synaptics - System - for Intel boards 1.0'))
        self.assertFalse(self.ok([smbus], [smbus], 'Intelligent Devices - System - 1.0'))
        # a hangbuszon a kiadó neve nem számít
        self.assertTrue(self.ok(ctrl_ids(), SST_IDS, 'Lenovo - System - 10.23.0.4880'))

    def test_barmely_ilyen_fajta_eszkozre_szolo_azonosito_nem_eleg(self):
        # nincs benne DEV_: nem a chipet nevezi meg, csak a fajtát
        self.assertFalse(self.ok(ctrl_ids(), [r'pci\ven_8086&cc_0403'], SST_TITLE))

    def test_asztali_gep_dsp_nelkul_nem_illik(self):
        sup = [r'pci\ven_8086&dev_a2f0&cc_0401', r'pci\ven_8086&dev_a2f0&cc_040380']
        self.assertFalse(self.ok(ctrl_ids('A2F0', '040300'), sup, SST_TITLE))

    def test_a_kereso_megtalalja_a_hangbuszt(self):
        quiet()
        stub = CatalogStub(rows={'__base__': [row('s1', SST_TITLE, '2020-12-03')]}, supported={'s1': SST_IDS})
        d = dict(device(ctrl_ids(), generic_ok=True), pnp_id=CTRL)
        hit = stub.find(d, {CTRL.upper(): {'version': '10.0.19041.1', 'date': '2006-06-21',
                                           'provider': 'Microsoft', 'inf': 'hdaudbus.inf'}})
        self.assertIsNotNone(hit)
        self.assertIn('10.23.0.4880', hit['wu_title'])


class CoreTest(unittest.TestCase):
    def test_dsp_vezerlo(self):
        self.assertTrue(ab.is_dsp_controller(ctrl_ids()))
        self.assertTrue(ab.is_dsp_controller(ctrl_ids(cc='040100')))
        self.assertFalse(ab.is_dsp_controller(ctrl_ids('A2F0', '040300')))
        self.assertFalse(ab.is_dsp_controller([r'PCI\VEN_1022&DEV_1457&CC_040380']))
        self.assertFalse(ab.is_dsp_controller([]))

    def test_csak_a_vezerlo_jelenlevo_kodekjei(self):
        self.assertEqual([n['id'] for n in ab.hda_codecs(lenovo_nodes(), CTRL.lower())], [RTK, HDMI])

    def test_ismeretlen_vezerlo_nem_ures_lista(self):
        self.assertIsNone(ab.hda_codecs(lenovo_nodes(), r'PCI\VEN_8086&DEV_0000\1'))
        self.assertIsNone(ab.hda_codecs([], CTRL))

    def test_iker(self):
        it = ab.twin_item(lenovo_nodes()[1], CTRL)
        self.assertEqual(it['all_hwids'], [RTK_HW.replace('HDAUDIO', 'INTELAUDIO') + '&REV_1000',
                                           RTK_HW.replace('HDAUDIO', 'INTELAUDIO')])
        self.assertEqual(it['pnp_id'], RTK.replace('HDAUDIO', 'INTELAUDIO'))
        self.assertIn('Realtek Audio', it['name'])

    def test_atkerult_kodek(self):
        uj = RTK_HW.replace('HDAUDIO', 'INTELAUDIO') + r'&REV_1000\5&1A2B3C4D&0&0001'
        self.assertEqual(ab.moved_codec(RTK, [CTRL, uj]), uj)
        self.assertIsNone(ab.moved_codec(HDMI, [CTRL, uj]))
        self.assertIsNone(ab.moved_codec(CTRL, [uj]))

    def test_par_szures(self):
        busz = {'name': 'busz', 'needs_codecs': ['A', 'B']}
        a, b, mas = ({'name': n, 'pnp_id': n, 'prestage': True} for n in ('A', 'B', 'C'))
        x = {'name': 'x', 'pnp_id': 'X'}
        # a busz marad: a kodekjei is visszajönnek, akkor is, ha „már próbáltuk” őket
        f, k = ab.pair_filter([busz, x, b], [a])
        self.assertEqual([d['name'] for d in f], ['busz', 'x', 'B', 'A'])
        self.assertEqual(k, [])
        # a busz kiesett: a kodekek önmagukban fölöslegesek
        f, k = ab.pair_filter([a, x, mas], [busz])
        self.assertEqual([d['name'] for d in f], ['x'])


class _Round(GuiHwScanMixin):
    target_os_path = None

    def __init__(self, twins, failed=()):
        self.twins, self.failed, self.asked = twins, set(failed), []

    def emit(self, *a, **k):
        pass

    def _no_bind_load(self):
        return []

    def _catalog_rows_flush(self):
        pass

    def _catalog_hwids_flush(self):
        pass

    def _catalog_find_driver(self, dev, installed_info, ssl_ctx, known_no_bind=None, _melyites=False):
        self.asked.append(dev['id'])
        if dev['id'].startswith('INTELAUDIO'):
            kulcs = 'rtk' if 'VEN_10EC' in dev['id'] else 'hdmi'
            if kulcs in self.failed:
                self._catalog_query_failed.append({'dev': dev, 'keys': ['K'], 'total': True})
                return None
            if not self.twins.get(kulcs):
                return None
            return {'name': dev['name'], 'hwid': dev['id'], 'pnp_id': dev['pnp_id'], 'url': 'http://x/' + kulcs,
                    'all_hwids': dev['all_hwids'], 'wu_title': 'MS Katalógus: ' + kulcs, 'err_code': 28,
                    'no_driver': True}
        return {'name': dev['name'], 'hwid': dev['id'], 'pnp_id': dev['pnp_id'], 'url': 'http://x/' + dev['name'],
                'all_hwids': dev['all_hwids'], 'wu_title': dev.get('title') or 'MS Katalógus: ' + SST_TITLE,
                'err_code': int(dev.get('err_code') or 0), 'generic_replace': True}


class GateTest(unittest.TestCase):
    """A hangbusz drivere csak a hangkártya driverével együtt mehet fel, különben néma lenne a gép."""

    def collect(self, twins, failed=(), nodes=None, dev=None):
        quiet()
        r = _Round(twins, failed)
        d = dict({'name': 'busz', 'id': ctrl_ids()[0], 'pnp_id': CTRL, 'all_hwids': ctrl_ids(), 'cat': 'System'},
                 **(dev or {}))
        fn = mock.Mock(side_effect=nodes) if isinstance(nodes, Exception) else \
            mock.Mock(return_value=lenovo_nodes() if nodes is None else nodes)
        with mock.patch.object(win32, 'enumerate_device_nodes', fn), mock.patch.object(time, 'sleep'):
            out = r._catalog_search_collect([d], installed_info={'x': {}})
        return r, out

    def test_minden_kodekre_van_driver_a_busz_es_a_kodekek_is_mennek(self):
        r, out = self.collect({'rtk': 1, 'hdmi': 1})
        busz = [h for h in out if h.get('needs_codecs')]
        kodek = [h for h in out if h.get('prestage')]
        self.assertEqual(len(busz), 1)
        self.assertEqual(len(kodek), 2)
        self.assertEqual(sorted(busz[0]['needs_codecs']), sorted(h['pnp_id'].upper() for h in kodek))
        # nem hibás/driver nélküli eszköz: a hangkártya most is működik a Windows buszán
        self.assertTrue(all(not h['err_code'] and not h['no_driver'] for h in kodek))
        self.assertEqual(r._catalog_unreached, [])

    def test_hianyzo_kodek_driver_a_busz_marad(self):
        for twins in ({'rtk': 1}, {'hdmi': 1}, {}):
            r, out = self.collect(twins)
            self.assertEqual(out, [], twins)
            self.assertEqual(r._catalog_unreached, [], twins)

    def test_nem_valaszolo_katalogus_nem_nincs(self):
        r, out = self.collect({'hdmi': 1}, failed=('rtk',))
        self.assertEqual(out, [])
        self.assertEqual([d['name'] for d in r._catalog_unreached], ['busz'])

    def test_olvashatatlan_eszkozfa_nem_enged_at(self):
        for nodes in (OSError('CR=13'), []):
            r, out = self.collect({'rtk': 1, 'hdmi': 1}, nodes=nodes)
            self.assertEqual(out, [])
            self.assertEqual([d['name'] for d in r._catalog_unreached], ['busz'])

    def test_kodek_nelkuli_vezerlonel_nincs_mit_elveszteni(self):
        _r, out = self.collect({}, nodes=lenovo_nodes()[:1])
        self.assertEqual([h['name'] for h in out], ['busz'])

    def test_hibas_vezerlonel_nincs_kapu(self):
        r, out = self.collect({}, dev={'err_code': 28})
        self.assertEqual([h['name'] for h in out], ['busz'])
        self.assertEqual(len(r.asked), 1)

    def test_mas_eszkozt_es_kiegeszito_csomagot_nem_erint(self):
        r, out = self.collect({}, dev={'all_hwids': ctrl_ids('A2F0', '040300')})
        self.assertEqual(len(out), 1)
        r, out = self.collect({}, dev={'title': 'MS Katalógus: Intel(R) Corporation - Extension - 10.23.0.1'})
        self.assertEqual(len(out), 1)
        self.assertEqual(len(r.asked), 1)

    def test_az_ikerkereses_csak_valodi_hangdrivert_fogad_el(self):
        """Egy kiegészítő (Extension) csomag nem ad hangot: a kodekhez MEDIA-osztályú kell."""
        quiet()
        rtk_ids = [RTK_HW.replace('HDAUDIO', 'INTELAUDIO').lower()]
        ext = row('e1', 'Realtek Semiconductor Corp. - Extension - 6.0.9999.1', '2026-01-01')
        media = row('m1', 'Realtek Semiconductor Corp. - MEDIA - 6.0.9430.1', '2022-10-24')
        it = ab.twin_item(lenovo_nodes()[1], CTRL)
        hit = CatalogStub(rows={'__base__': [ext, media]}, supported={'e1': rtk_ids, 'm1': rtk_ids}).find(it)
        self.assertEqual(hit['cat_guid'], 'm1')
        self.assertNotIn('e1', [a[0] for a in hit['alt_candidates']])
        self.assertIsNone(CatalogStub(rows={'__base__': [ext]}, supported={'e1': rtk_ids}).find(it))


INF = ('[Version]\nClass={cls}\n[Manufacturer]\n%M%=M,NTamd64\n[M.NTamd64]\n%D%=I,{hwid}\n'
       '[Strings]\nM="X"\nD="Y"\n')
RTK_SST = RTK.replace('HDAUDIO', 'INTELAUDIO')
HDMI_SST = HDMI.replace('HDAUDIO', 'INTELAUDIO')


class _Resp(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Install(GuiHwScanMixin):
    """Valódi INF-vizsgálat ideiglenes mappában; letöltés, expand és pnputil csonkolva."""
    target_os_path = None

    def __init__(self, infs, bad_urls=(), rc=None):
        self.infs, self.bad_urls, self.rc = infs, set(bad_urls), rc or {}
        self.log, self.added, self.cleanup = [], [], []

    def emit(self, ev, data=None):
        if isinstance(data, dict) and data.get('log'):
            self.log.append(data['log'])

    def _check_cancel(self):
        return False

    def _check_internet(self, *a, **k):
        return True

    def _no_bind_load(self):
        return []

    def _no_bind_record(self, *a, **k):
        pass

    def _present_hwid_sets(self, drv):
        return [list(drv.get('all_hwids') or [])]

    def _cleanup_unused_staged_infs(self, out, name, task_id, defer=False, selected_infs=None):
        self.cleanup.append((name, defer))

    def _get_installed_driver_info(self):
        return {CTRL.upper(): {'inf': 'oem90.inf', 'provider': 'Intel(R) Corporation'}}

    def _verify_generic_replacements(self, items, *a, **k):
        return 0

    def _run_add_driver(self, cmds):
        nev = os.path.basename(os.path.dirname(cmds[0][2]))
        self.added.append((self.cur[nev], [os.path.basename(c[2]) for c in cmds]))
        rc = self.rc.get(self.cur[nev], 0)
        if rc not in (0, 259, 3010):
            return CommandResult(rc, 'Failed to add driver package: Access is denied.', '')
        return CommandResult(rc, 'Driver package added successfully.\nPublished Name: oem90.inf\n'
                                 'Added driver packages: 1', '')

    cur = {}

    def _run(self, cmd, **kw):
        if cmd[0] == 'expand' and str(cmd[1]).endswith('.cab'):
            with open(cmd[1], 'rb') as f:
                url = f.read().decode()
            self.cur[os.path.basename(cmd[3])] = url.rsplit('/', 1)[-1]
            for fn, txt in self.infs[url].items():
                with open(os.path.join(cmd[3], fn), 'w', encoding='utf-8') as f:
                    f.write(txt)
        return CommandResult(0, '', '')


class InstallTest(unittest.TestCase):
    """Sorrend: előbb a hangkártya drivere a DriverStore-ba, utána a hangbuszé."""

    def setUp(self):
        quiet()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {'SystemDrive': self.tmp})
        p.start()
        self.addCleanup(p.stop)
        self.infs = {
            'https://x/busz.cab': {
                'IntcAudioBus.inf': INF.format(cls='System', hwid=r'PCI\VEN_8086&DEV_9DC8&CC_040380'),
                'IntcOED.inf': INF.format(cls='System', hwid=r'INTELAUDIO\DSP_CTLR_DEV_9DC8&VEN_8086&DEV_0222'),
                'IntcDMic.inf': INF.format(cls='MEDIA', hwid=r'INTELAUDIO\CTLR_DEV_9DC8&LINKTYPE_02&DEVTYPE_00'
                                                             r'&VEN_8086&DEV_AE20')},
            'https://x/rtk.cab': {'hdxlvst.inf': INF.format(cls='MEDIA', hwid=RTK_SST.rsplit('\\', 1)[0]
                                                            .replace('&REV_1000', ''))},
            'https://x/hdmi.cab': {'IntcDAud.inf': INF.format(cls='MEDIA', hwid=r'INTELAUDIO\FUNC_01&VEN_8086&DEV_280B')}}

    def pool(self):
        def d(name, pnp, url, **k):
            hw = pnp.rsplit('\\', 1)[0]
            return dict({'name': name, 'hwid': hw, 'pnp_id': pnp, 'url': url, 'cat_guid': name, 'wu_title': name,
                         'wu_date': '2022-01-01', 'alt_candidates': [], 'all_hwids': [hw, hw.replace('&REV_1000', '')],
                         'installed_inf': ''}, **k)
        busz = d('busz', CTRL, 'https://x/busz.cab', all_hwids=ctrl_ids(), installed_inf='hdaudbus.inf',
                 generic_replace=True, needs_codecs=[RTK_SST.upper(), HDMI_SST.upper()])
        # a busz SZÁNDÉKOSAN elöl áll a listában: a sorrendet a telepítő tartja, nem a hívó
        return [busz, d('rtk', RTK_SST, 'https://x/rtk.cab', prestage=True),
                d('hdmi', HDMI_SST, 'https://x/hdmi.cab', prestage=True)]

    def go(self, pool, bad_urls=(), rc=None):
        s = _Install(self.infs, bad_urls, rc)

        def fake(req, context=None, timeout=None):
            if req.full_url in s.bad_urls:
                raise IOError('HTTP 404')
            return _Resp(req.full_url.encode())
        with mock.patch.object(urllib.request, 'urlopen', side_effect=fake), mock.patch.object(time, 'sleep'):
            res = s._install_catalog_sync(pool, task_id='t')
        return s, res

    def test_elobb_a_kodekek_utoljara_a_busz(self):
        s, res = self.go(self.pool())
        self.assertEqual([a[0] for a in s.added][-1], 'busz.cab')
        self.assertEqual(sorted(a[0] for a in s.added), ['busz.cab', 'hdmi.cab', 'rtk.cab'])
        self.assertEqual(res[1], 0, s.log)

    def test_az_elokeszitett_csomag_nem_hiba_es_nem_takaritjuk_ki(self):
        # A pnputil 259-et ad, ha a csomag eszköze (még) nincs a gépben.
        s, res = self.go(self.pool(), rc={'rtk.cab': 259, 'hdmi.cab': 259})
        szoveg = '\n'.join(s.log)
        self.assertNotIn('DRIVER NÉLKÜL', szoveg)
        self.assertNotIn('a szűkített telepítés nem volt elég', szoveg)
        self.assertEqual(s._catalog_no_bind, [])
        self.assertEqual([a[0] for a in s.added].count('busz.cab'), 1)
        self.assertNotIn('rtk', [c[0] for c in s.cleanup])
        self.assertEqual(s._catalog_item_states and len(s._catalog_item_states), 3)

    def test_a_busz_teljes_csomagja_megy_fel_a_takaritas_a_kovetkezo_inditasra_marad(self):
        # A mikrofon (IntcDMic) és a DSP (IntcOED) eszköze csak a busz után jön létre.
        s, _res = self.go(self.pool())
        busz = [a for a in s.added if a[0] == 'busz.cab'][0]
        self.assertEqual(busz[1], ['*.inf'])
        self.assertIn(('busz', True), s.cleanup)

    def test_ha_egy_kodek_drivere_nem_kerul_a_gepre_a_busz_sem(self):
        for bad, rc in ((('https://x/rtk.cab',), None), ((), {'rtk.cab': 5})):
            s, res = self.go(self.pool(), bad, rc)
            self.assertNotIn('busz.cab', [a[0] for a in s.added])
            self.assertIn('hangbusz', '\n'.join(s.log))
        # letöltési hiba után a busz jelölése is visszavonható legyen (a következő láb újra próbálja)
        s, _res = self.go(self.pool(), ('https://x/rtk.cab',))
        self.assertIn('busz', [d['name'] for d in s._catalog_dl_failed])
        s, _res = self.go(self.pool(), rc={'rtk.cab': 5})
        self.assertNotIn('busz', [d['name'] for d in s._catalog_dl_failed])

    def test_ha_a_technikus_kiveszi_a_kodeket_a_busz_nem_megy_fel(self):
        s, _res = self.go(self.pool()[:1])
        self.assertEqual(s.added, [])

    def test_ujrainditasra_varo_busz_utan_nincs_duplikatum_takaritas(self):
        """Az IntcDAud.inf a régi és az új buszon ugyanaz a név: a még nem használt, régebbi, most
        előkészített példányt a takarítás kivenné, és az újraindítás után nem lenne hang."""
        s, _res = self.go(self.pool(), rc={'busz.cab': 3010})
        self.assertTrue(s._catalog_bus_reboot_pending)
        s, _res = self.go(self.pool())
        self.assertFalse(s._catalog_bus_reboot_pending)


class ManualCleanupTest(unittest.TestCase):
    """A kézi telepítés végi duplikátum-takarítás megvárja a hangbusz újraindítását."""

    def takaritott(self, reboot):
        quiet()

        class M(GuiHwScanMixin):
            target_os_path = None
            hw_updates_pool = [{'name': 'busz', 'url': 'x'}]
            log = []

            def emit(self, ev, data=None):
                self.log.append(str(data))

            def _safe_thread(self, _name, fn):
                fn()

            def _install_catalog_sync(self, pool, task_id='wu_install'):
                self._catalog_bus_reboot_pending = reboot
                return 1, 0, False

            def _check_cancel(self):
                return False

            _create_restore_point_sync = upload_run_log = _report_hw_install_items = _sync_driver_store_apps = \
                _get_third_party_drivers = _run = lambda self, *a, **k: None
        with mock.patch.object(dupdrivers_core, 'auto_cleanup_duplicates') as m:
            M().install_selected_wu([0])
        return m.called, '\n'.join(M.log)

    def test_csak_ujrainditas_elott_marad_ki(self):
        self.assertFalse(self.takaritott(True)[0])
        self.assertIn('újraindításra vár', self.takaritott(True)[1])
        self.assertTrue(self.takaritott(False)[0])


class ChainPairTest(chain._ScanCase):
    """A lánc „ezt már próbáltuk” szűrése nem választhatja szét a hangbuszt és a hangkártyát."""

    def telepitett(self, done):
        kapott = []
        c = self.scan(found=[
            {'name': 'busz', 'pnp_id': CTRL, 'wu_title': 'B', 'needs_codecs': [RTK_SST.upper()]},
            {'name': 'rtk', 'pnp_id': RTK_SST, 'wu_title': 'R', 'prestage': True}])
        eredeti = c._install_catalog_sync
        c._install_catalog_sync = lambda f, task_id=None: (kapott.extend(d['name'] for d in f),
                                                           eredeti(f, task_id))[1]
        c._autofix_stats_set('catalog_done', done)
        self.leg(c)
        return sorted(kapott)

    def test_a_busz_ujraprobalasakor_a_hangkartya_is_megy(self):
        self.assertEqual(self.telepitett([{'pnp': RTK_SST, 'title': 'R'}]), ['busz', 'rtk'])

    def test_ha_a_busz_mar_volt_a_hangkartya_sem_megy_ujra(self):
        self.assertEqual(self.telepitett([{'pnp': CTRL, 'title': 'B'}]), [])


class VerifyTest(unittest.TestCase):
    """A csere utáni ellenőrzés: az átkerült kodek nem kihúzott eszköz, a néma gép nem siker."""

    def verify(self, codes, items, reboot=False):
        quiet()
        import json
        log, cmds = [], []

        class V(GuiHwScanMixin):
            target_os_path = None

            def emit(self, ev, data=None):
                if isinstance(data, dict) and data.get('log'):
                    log.append(data['log'])

            def _run(self, cmd, **k):
                if cmd[0] == 'powershell':
                    return CommandResult(0, json.dumps([{'PNPDeviceID': i, 'ConfigManagerErrorCode': c,
                                                         'HardwareID': []} for i, c in codes.items()]), '')
                cmds.append(cmd)
                return CommandResult(0, '', '')

            def _get_installed_driver_info(self):
                return {i.upper(): {'inf': 'oem91.inf', 'provider': 'X'} for i in codes}
        with mock.patch.object(time, 'sleep'), mock.patch.object(win32, 'wait_pnp_idle', return_value='idle'), \
                mock.patch('app.wu_core.is_reboot_pending', return_value=reboot):
            n = V()._verify_generic_replacements(items, 't')
        return n, '\n'.join(log), [c for c in cmds if '/delete-driver' in c]

    BUSZ = {'name': 'busz', 'pnp_id': CTRL, 'hwid': ctrl_ids()[0], 'needs_codecs': [RTK_SST.upper()]}
    UJ = RTK_SST.rsplit('\\', 1)[0] + r'\5&1A2B3C4D&0&0001'

    def test_atkerult_kodek_nem_kihuzott(self):
        rtk = {'name': 'Realtek Audio', 'pnp_id': RTK, 'hwid': RTK_HW}
        n, log, dele = self.verify({CTRL: 0, self.UJ: 0}, [(rtk, ['oem50.inf']), (self.BUSZ, ['oem90.inf'])])
        self.assertEqual((n, dele), (0, []))
        self.assertNotIn('kihúzták', log)

    def test_nema_hangkartya_a_busz_visszaallitva(self):
        n, log, dele = self.verify({CTRL: 0, self.UJ: 28}, [(self.BUSZ, ['oem90.inf', 'oem92.inf'])])
        self.assertEqual(n, 1)
        self.assertEqual([c[2] for c in dele], ['oem90.inf', 'oem92.inf'])

    def test_ujrainditas_elott_nem_iteljuk_el(self):
        n, _log, dele = self.verify({CTRL: 0, self.UJ: 28}, [(self.BUSZ, ['oem90.inf'])], reboot=True)
        self.assertEqual((n, dele), (0, []))

    def test_a_regi_kodek_csomagjat_nem_toroljuk_az_uj_hibaja_miatt(self):
        rtk = {'name': 'Realtek Audio', 'pnp_id': RTK, 'hwid': RTK_HW}
        _n, _log, dele = self.verify({CTRL: 0, self.UJ: 28}, [(rtk, ['oem50.inf'])])
        self.assertEqual(dele, [])


if __name__ == '__main__':
    unittest.main()
