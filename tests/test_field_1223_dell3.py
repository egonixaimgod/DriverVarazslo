"""Dell G15 5530, Build 472 (2026-12-23): a 25 „hangdriver” és a bent ragadt 2018-as `intcdaud.inf`.

1. A Driverek nézetben a kiegészítő (Extension) csomag a fő eszköz nevén állt, ezért duplikátumnak látszott.
   Most a gyártója nevén, a fő driverek alatt, és a darabszám külön mondja a kettőt.
2. A záró takarítás a régi verziót „használatban” okkal otthagyta, pedig csak egy szellemeszköz tartotta.
   Most a szellemeszköz lemegy, ha az újabb verzió is ismeri az eszközt.
A csomagnevek és eszközök a gép naplójából valók; a kiegészítők azonosítója rövidített."""
import os
import shutil
import subprocess
import unittest
from unittest import mock

import tests  # noqa: F401
from tests.catalog_stub import quiet
from tests.test_delete_truth import _res
from tests.test_machinemap_field_1113 import node
from app import drivers_core, dupdrivers_core as dd, machinemap_core as mm, win32
from app.cli import menu

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RTK = ['INTELAUDIO\\FUNC_01&VEN_10EC&DEV_0274&SUBSYS_10280BF7&REV_1000',
       'INTELAUDIO\\FUNC_01&VEN_10EC&DEV_0274&SUBSYS_10280BF7']
NODES = [node('INTELAUDIO\\FUNC_01&VEN_10EC&DEV_0274\\5&1', 'MEDIA', 'Realtek(R) Audio', 'oem47.inf', hwids=RTK),
         node('SWC\\VEN_DOLBY&PID_DAX3APO\\6&1', 'SoftwareComponent', 'DolbyAPO SWC Device', 'oem57.inf',
              parent='INTELAUDIO\\FUNC_01&VEN_10EC&DEV_0274\\5&1')]
PKGS = [{'published': p, 'original': o, 'provider': v, 'class': c, 'version': '1.0'} for p, o, v, c in (
    ('oem39.inf', 'dax3_ext_rtk.inf', 'Dolby', 'Extension'),
    ('oem46.inf', 'hdx_dellext_dolby_wrap_intgo.inf', 'Realtek Semiconductor Corp.', 'Extension'),
    ('oem47.inf', 'hdxsstdell.inf', 'Realtek Semiconductor Corp.', 'MEDIA'),
    ('oem57.inf', 'dax3_swc_aposvc.inf', 'Dolby', 'SoftwareComponent'),
    ('oem90.inf', 'wireguard.inf', 'WireGuard LLC', 'SoftwareComponent'))]
FACTS = {p['published']: {'inf_class': p['class'], 'hwids': RTK[1:] if p['class'] == 'Extension' else [],
                          'hwid_count': 1, 'descriptions': ['Realtek(R) Audio']} for p in PKGS}
FACTS['oem90.inf'].update(hwids=[], hwid_count=0, descriptions=['WireGuard Tunnel'])


class NamesTest(unittest.TestCase):
    def setUp(self):
        quiet()
        self.pk = mm.build_machine_map(NODES, PKGS, FACTS, {})['packages']

    def test_kiegeszito_a_sajat_gyartoja_neven(self):
        self.assertEqual(self.pk['oem39.inf']['what'], 'Dolby kiegészítő ehhez: Realtek(R) Audio')
        self.assertEqual(self.pk['oem46.inf']['what'], 'Realtek kiegészítő ehhez: Realtek(R) Audio')
        self.assertEqual(self.pk['oem47.inf']['what'], 'Realtek(R) Audio')

    def test_melyik_a_fo_driver(self):
        self.assertEqual({p: i['extra'] for p, i in self.pk.items()},
                         {'oem39.inf': True, 'oem46.inf': True, 'oem47.inf': False, 'oem57.inf': True,
                          'oem90.inf': False})      # alkalmazás drivere: magában áll, nem kiegészítő
        self.assertEqual(self.pk['oem90.inf']['slot'], 'software')

    def test_gyartonevek(self):
        for full, short in (('Realtek Semiconductor Corp.', 'Realtek'), ('Intel(R) Corporation', 'Intel'),
                            ('HP Development Company, L.P.', 'HP'), ('Sound Research Corp.', 'Sound Research'),
                            ('Fortemedia', 'Fortemedia'), ('Advanced Micro Devices, Inc.', 'AMD'), ('', '')):
            self.assertEqual(mm.short_vendor(full), short)

    def test_cli_ugyanigy_csoportosit(self):
        out = []
        m = mm.build_machine_map(NODES, PKGS, FACTS, {})
        with mock.patch.object(menu.ui, 'panel', side_effect=lambda t, lines, **k: out.append((t, lines))), \
                mock.patch.object(menu.ui, 'write'):
            menu._machine_screen(m, PKGS, {})
        title, lines = next((t, x) for t, x in out if any('oem47.inf' in ln for ln in x))
        self.assertIn('[1 driver + 3 kiegészítő]', title)
        self.assertIn('oem47.inf', lines[0])
        self.assertTrue(all(ln.startswith('   ') for ln in lines[1:]), lines)


class UiTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'nincs node a gépen')
    def test_felulet(self):
        r = subprocess.run(['node', os.path.join(ROOT, 'tests', 'driver_groups_harness.js'), os.path.join(ROOT, 'ui.html')],
                           capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('MIND RENDBEN', r.stdout)


SST = 'INTELAUDIO\\FUNC_01&VEN_8086&DEV_2815&SUBSYS_80860101&REV_1000'
HDA = 'HDAUDIO\\FUNC_01&VEN_8086&DEV_2815&SUBSYS_80860101&REV_1000'
IN_USE = ('Microsoft PnP Utility\n\nFailed to delete driver package: Legalább egy olyan eszköz van telepítve '
          'jelenleg, amely a megadott INF fájlt használja.')


def ghost(hid, inst, present=False, cls='MEDIA'):
    return node(hid + inst, cls, 'Intel(R) megjelenítő hang', 'oem65.inf', present=present,
                hwids=[hid, hid.rsplit('&REV', 1)[0]])


class _Machine:
    """pnputil + eszközfa: a csomag addig „használatban”, amíg bármelyik eszköze a fában van."""
    def __init__(self, nodes, stuck=False, extra_user=False):
        self.nodes, self.stuck, self.extra_user = list(nodes), stuck, extra_user
        self.removed, self.deleted = [], []

    def run(self, cmd, **k):
        if cmd[1] == '/remove-device':
            assert k.get('timeout'), 'időkorlát nélkül'
            self.removed.append(cmd[2])
            if not self.stuck:
                self.nodes = [n for n in self.nodes if n['id'] != cmd[2]]
            return _res('', 0)
        assert cmd[1] == '/delete-driver', cmd
        if self.extra_user or any(n['inf'] == cmd[2] for n in self.nodes):
            return _res(IN_USE, drivers_core.DELETE_IN_USE_RETURNCODE)
        self.deleted.append(cmd[2])
        return _res('Driver package deleted successfully.', 0)


class GhostHeldVersionTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def go(self, m, new_ids=(SST, HDA), nodes_fn=None, keeps=True):
        logs = []
        inf = ('[Version]\nClass=MEDIA\n[Manufacturer]\n%I%=Intel,NTamd64\n[Intel.NTamd64]\n'
               + ''.join(f'%D%=X, {i}\n' for i in new_ids) + '[Strings]\nI="Intel"\nD="Intel(R) Display Audio"\n')
        with mock.patch.object(win32, 'enumerate_device_nodes', side_effect=nodes_fn or (lambda: list(m.nodes))), \
                mock.patch.object(dd, '_read_text_best_effort', side_effect=lambda p: inf if p.endswith('oem72.inf') else ''):
            r = dd.delete_duplicate_packages(m.run, logs.append, ['oem65.inf'], set(),
                                             keeps={'oem65.inf': 'oem72.inf'} if keeps else None)
        return r, '\n'.join(logs)

    def test_a_dell_esete(self):
        m = _Machine([ghost(SST, '\\5&35dced7&0&0201'), ghost(HDA, '\\4&10cde56e&2&0201')])
        r, logs = self.go(m)
        self.assertEqual(r, (1, 0, 0))
        self.assertEqual(len(m.removed), 2)
        self.assertEqual(m.deleted, ['oem65.inf'])
        self.assertIn('szellemeszköz', logs)                 # a képernyőn is látszik, mi tűnt el
        self.assertIn('Intel(R) megjelenítő hang', logs)

    def test_jelenlevo_eszkozhoz_nem_nyul(self):
        m = _Machine([ghost(SST, '\\1', present=True), ghost(HDA, '\\2')])
        r, _ = self.go(m)
        self.assertEqual((r, m.removed), ((0, 0, 1), []))

    def test_ha_az_ujabb_verzio_nem_ismeri_az_eszkozt_marad(self):
        """Különben az eszköz a visszatérésekor driver nélkül maradna (2. elv)."""
        m = _Machine([ghost(SST, '\\1'), ghost(HDA, '\\2')])
        r, logs = self.go(m, new_ids=(HDA,))
        self.assertEqual((r, m.removed), ((0, 0, 1), []))
        self.assertIn('az újabb verzió nem ismeri', logs)

    def test_nyomtato_marad(self):
        m = _Machine([ghost(SST, '\\1', cls='Image')])
        r, logs = self.go(m)
        self.assertEqual((r, m.removed), ((0, 0, 1), []))
        self.assertIn('nyomtató', logs)

    def test_nem_tudjuk_nem_nyulunk_hozza(self):
        def broken():
            raise OSError('CR=13')
        for kw in ({'nodes_fn': broken}, {'keeps': False}, {'new_ids': ()}):
            m = _Machine([ghost(SST, '\\1')])
            self.assertEqual((self.go(m, **kw)[0], m.removed), ((0, 0, 1), []), kw)
        m = _Machine([], extra_user=True)                     # nincs eszköz a fában: más tartja
        self.assertEqual((self.go(m)[0], m.removed), ((0, 0, 1), []))

    def test_ami_nem_ment_el_arra_nem_mond_sikert(self):
        m = _Machine([ghost(SST, '\\1')], stuck=True)
        r, logs = self.go(m)
        self.assertEqual((r, m.deleted), ((0, 0, 1), []))
        self.assertNotIn('✅', logs)

    def test_a_hivok_atadjak_a_megmarado_verziot(self):
        drivers = [{'published': 'oem65.inf', 'original': 'intcdaud.inf', 'version': '10.26.0.4', 'date': '2018-11-20'},
                   {'published': 'oem72.inf', 'original': 'intcdaud.inf', 'version': '11.2.0.12', 'date': '2023-05-18'}]
        with mock.patch.object(dd, 'get_active_published_infs', return_value={'usbport.inf'}), \
                mock.patch.object(dd, 'delete_duplicate_packages', return_value=(0, 0, 0)) as d:
            dd._cleanup_duplicate_groups(None, lambda m: None, lambda why=None: drivers)
        self.assertEqual(d.call_args.kwargs['keeps'], {'oem65.inf': 'oem72.inf'})
        with open(os.path.join(ROOT, 'app', 'gui', 'dupdrivers.py'), encoding='utf-8') as f:
            self.assertIn('keeps=dupdrivers_core.duplicate_keeps(', f.read())


if __name__ == '__main__':
    unittest.main()
