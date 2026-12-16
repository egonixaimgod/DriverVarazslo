"""2026-12-16, explicit user decision (*„ezt nyomjuk”*): a fix ablakának / a Driverek nézet
betöltésének gyorsítása. Terep (Dell Latitude 7490, Build 457, 2087 kötött eszköz-példány a
vándorló teszt-SSD szellemeivel): a használat-besorolás ~4 perc, a gép-térkép ~3,5 perc, a
nyomtató-felismerés kétszer párhuzamosan, egyenként 55-67 mp.

1. KIEGÉSZÍTŐ-INF PÁROSÍTÓ INDEXSZEL (`driverusage_core.extension_nodes`): ugyanazt adja,
   mint a régi "minden INF-azonosító x minden eszköz-azonosító" ciklus (Dell-méretű adaton
   112 mp -> 0,4 mp a fejlesztő gépén).
2. NYOMTATÓ-FELISMERÉS: a jelenlévő nyomtató-eszközök INF-je az eszközfából (nem
   eszközönkénti `Get-PnpDeviceProperty`), és az egyidejű azonos hívás egyszer fut."""

import random
import threading
import time
import unittest

import tests  # noqa: F401
from app import wu_core
from app import driverusage_core as duc
from app.common import CommandResult
from app.wu_core import _hwid_matches


def _old_extension_nodes(inf_hwids, nodes):
    """A 2026-12-16 előtti párosító, szó szerint - a referencia."""
    ids = [h for h in (inf_hwids or []) if '&CC_' not in str(h).upper()]
    if not ids:
        return []
    out = []
    for n in nodes or []:
        dev_ids = list(n.get('hwids') or []) + list(n.get('compat') or [])
        if dev_ids and any(_hwid_matches(i, x) for i in ids for x in dev_ids):
            out.append(n)
    return out


# Terepi alakok (a CLAUDE.md / szabályfájl eseteiből): R9-200 (SUBSYS a REV előtt),
# HID-kollekció lánc, csupasz azonosító, USB kompozit + interfész, ACPI, HDAUDIO, SWC.
_FIELD_IDS = [
    r'PCI\VEN_1002&DEV_6811&SUBSYS_30001682&REV_00', r'PCI\VEN_1002&DEV_6811&REV_00',
    r'PCI\VEN_1002&DEV_6811', r'PCI\VEN_1002&CC_040300', r'PCI\VEN_8086',
    r'PCI\VEN_8086&DEV_9D71&SUBSYS_081C1028&REV_21', r'PCI\VEN_8086&DEV_9D71&CC_0403',
    r'HID\VID_044E&PID_1212&COL02', r'HID\VID_044E&PID_1212&COL02&COL02',
    r'HID\VID_044E&PID_1212', 'usbmmidd', ' usb\\vid_046d&pid_c52b ',
    r'USB\VID_046D&PID_C52B&MI_00', r'USB\VID_046D&PID_C52B&REV_1203',
    r'ACPI\VEN_INT&DEV_33A0', r'ACPI\INT33A0', r'ACPI\PNP0C0A',
    r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0256&SUBSYS_1028081C&REV_1000',
    r'HDAUDIO\FUNC_01&VEN_10EC&DEV_0256', r'INTELAUDIO\FUNC_01&VEN_10EC&DEV_0256',
    r'SWC\VEN_10EC&AID_0001', r'SWC\VEN_10EC&AID_0001&SUBSYS_1028081C', 'ROOT\\X', '',
]


def _mutate(rnd, h):
    s = str(h)
    bus, sep, rest = s.partition('\\')
    if not sep:
        return s
    t = rest.split('&')
    r = rnd.random()
    if r < .3 and len(t) > 1:
        t = t[:rnd.randrange(1, len(t))]
    elif r < .5:
        rnd.shuffle(t)
    elif r < .6:
        t = t + ['REV_%02X' % rnd.randrange(256)]
    elif r < .7:
        return s.lower()
    return bus + '\\' + '&'.join(t)


class ExtensionIndexTest(unittest.TestCase):
    def test_ugyanaz_mint_a_regi(self):
        rnd = random.Random(1216)
        nodes = []
        for i in range(300):
            k = rnd.randrange(0, 5)
            nodes.append({'id': f'N{i}', 'hwids': [_mutate(rnd, rnd.choice(_FIELD_IDS)) for _ in range(k)],
                          'compat': [_mutate(rnd, rnd.choice(_FIELD_IDS)) for _ in range(rnd.randrange(0, 3))]})
        hits = 0
        for _ in range(600):
            ids = [_mutate(rnd, rnd.choice(_FIELD_IDS)) for _ in range(rnd.randrange(0, 12))]
            old = [n['id'] for n in _old_extension_nodes(ids, nodes)]
            new = [n['id'] for n in duc.extension_nodes(ids, nodes)]
            self.assertEqual(old, new, ids)
            hits += bool(old)
        self.assertGreater(hits, 100)  # a teszt valódi találatokon is összevet

    def test_terepi_esetek(self):
        nodes = [{'id': 'gpu', 'hwids': [r'PCI\VEN_1002&DEV_6811&SUBSYS_30001682&REV_00'], 'compat': []},
                 {'id': 'kbd', 'hwids': [r'HID\VID_044E&PID_1212&COL02&COL02'], 'compat': []}]
        self.assertEqual([n['id'] for n in duc.extension_nodes([r'PCI\VEN_1002&DEV_6811&REV_00'], nodes)], ['gpu'])
        self.assertEqual(duc.extension_nodes([r'HID\VID_044E&PID_1212&COL02'], nodes), [])
        self.assertEqual(duc.extension_nodes([r'PCI\VEN_1002&CC_030000'], nodes), [])

    def test_dell_meretu_adat_masodpercek_alatt(self):
        rnd = random.Random(7490)
        nodes = [{'id': f'N{i}', 'hwids': [f'PCI\\VEN_8086&DEV_{rnd.randrange(0x9d00, 0xa3ff):04X}'
                                           f'&SUBSYS_{rnd.randrange(1 << 32):08X}&REV_21'],
                  'compat': [r'PCI\VEN_8086&CC_0C0330']} for i in range(2200)]
        ids = [f'PCI\\VEN_8086&DEV_{rnd.randrange(0x9d00, 0xa3ff):04X}&SUBSYS_{rnd.randrange(1 << 32):08X}'
               for _ in range(300)]
        t = time.monotonic()
        for _ in range(15):
            duc.extension_nodes(ids, nodes)
        self.assertLess(time.monotonic() - t, 10)  # a régi párosítóval ~1 perc fölött


_PS_OUT = '{"Infs":["prnms009.inf"],"Providers":["Microsoft"]}'
_NODES = [{'present': True, 'cls': 'PrintQueue', 'inf': 'printqueue.inf'},
          {'present': True, 'cls': 'Printer', 'inf': 'oem7.inf'},
          {'present': False, 'cls': 'Printer', 'inf': 'oem8.inf'},   # szellem: nem bizonyíték
          {'present': True, 'cls': 'Net', 'inf': 'oem9.inf'}]


class PrinterNodeTest(unittest.TestCase):
    def test_jelenlevo_nyomtato_inf_az_eszkozfabol(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[-1])
            return CommandResult(0, _PS_OUT)
        infs, _v = wu_core._collect_printer_protection(run, None, node_fn=lambda: _NODES)
        self.assertEqual(infs, {'prnms009.inf', 'printqueue.inf', 'oem7.inf'})
        self.assertNotIn('Get-PnpDeviceProperty', calls[0])

    def test_eszkozfa_hiba_nem_viszi_el_a_tobbit(self):
        def bad():
            raise OSError('cfgmgr32')
        infs, _v = wu_core._collect_printer_protection(
            lambda cmd, **kw: CommandResult(0, _PS_OUT), None, node_fn=bad)
        self.assertEqual(infs, {'prnms009.inf'})


class PrinterCoalesceTest(unittest.TestCase):
    def setUp(self):
        wu_core._PRINTER_MEMO.clear()
        self.addCleanup(wu_core._PRINTER_MEMO.clear)

    def test_ket_egyideju_hivas_egy_felderites(self):
        n = []
        orig = wu_core._collect_printer_protection

        def slow(run_fn, drivers=None, node_fn=None):
            n.append(1)
            time.sleep(0.3)
            return {'oem1.inf'}, set()
        wu_core._collect_printer_protection = slow
        self.addCleanup(setattr, wu_core, '_collect_printer_protection', orig)
        run = lambda cmd, **kw: None  # noqa: E731
        drv = [{'published': 'oem1.inf', 'original': 'x.inf', 'class': 'Printer'},
               {'published': 'oem2.inf', 'original': 'y.inf', 'class': 'Net'}]
        res = []
        ts = [threading.Thread(target=lambda: res.append(wu_core.collect_printer_packages(run, drv)))
              for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(n), 1)
        self.assertEqual(res, [{'oem1.inf'}, {'oem1.inf'}])
        # lejárt eredmény: újra felderít
        for k in list(wu_core._PRINTER_MEMO):
            wu_core._PRINTER_MEMO[k] = (time.monotonic() - wu_core.PRINTER_MEMO_TTL - 1,
                                        wu_core._PRINTER_MEMO[k][1])
        wu_core.collect_printer_packages(run, drv)
        self.assertEqual(len(n), 2)
        # más csomaglista vagy más futtató: újra felderít
        wu_core.collect_printer_packages(run, drv[:1])
        wu_core.collect_printer_packages(lambda cmd, **kw: None, drv[:1])
        self.assertEqual(len(n), 4)


if __name__ == '__main__':
    unittest.main()
