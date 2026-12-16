"""2026-12-16: tiszta lap - a fix által törölt driverű eszközök eltávolítása (app/devclean_core.py).

Az eszközök a fejlesztő ASRock B450M Pro4 gépének élő eszközfájából (`win32.enumerate_device_nodes`,
szó szerint). Az egyetlen kitalált eltérés: a `BOOT_NVME` a rendszerlemez valódi NVMe-vezérlője,
de `oem30.inf`-fel (a fix 2026-11-04 óta egy gyártói NVMe-drivert is törölhet), hogy a rendszerlemez-
kivétel ellenőrizhető legyen."""

import contextlib
import unittest

from tests.catalog_stub import quiet
from app import devclean_core
from app.common import CommandResult

REALTEK = {'id': 'HDAUDIO\\FUNC_01&VEN_10EC&DEV_0892&SUBSYS_18496893&REV_1003\\5&337fef56&1&0001',
           'parent': 'PCI\\VEN_1022&DEV_1487&SUBSYS_68931849&REV_00\\4&1fde7688&0&0441',
           'cls': 'MEDIA', 'inf': 'oem16.inf', 'friendly': None, 'present': True}
ENDPOINT = {'id': 'SWD\\MMDEVAPI\\{0.0.0.00000000}.{36a33e80-f48f-4302-b7eb-d72b06f5c383}',
            'parent': REALTEK['id'], 'cls': 'AudioEndpoint', 'inf': 'audioendpoint.inf',
            'friendly': 'Speakers (Realtek High Definition Audio)', 'present': True}
RAZER = {'id': 'USB\\VID_1532&PID_00B9&MI_02\\7&2d56565&5&0002', 'parent': 'USB\\VID_1532&PID_00B9\\000000000000',
         'cls': 'HIDClass', 'inf': 'oem4.inf', 'friendly': None, 'present': True}
RAZER_KB = {'id': 'HID\\VID_1532&PID_00B9&MI_02\\8&227cc4f6&1&0000', 'parent': RAZER['id'],
            'cls': 'Keyboard', 'inf': 'keyboard.inf', 'friendly': None, 'present': True}
LAN = {'id': 'PCI\\VEN_10EC&DEV_8168&SUBSYS_81681849&REV_15\\CF64CEC28570000000',
       'parent': 'PCI\\VEN_1022&DEV_43C7&SUBSYS_33061B21&REV_01\\5&20ab19aa&1&08020B',
       'cls': 'Net', 'inf': 'oem17.inf', 'friendly': 'Realtek PCIe GbE Family Controller', 'present': True}
NEFARIUS = {'id': 'ROOT\\SYSTEM\\0001', 'parent': 'HTREE\\ROOT\\0', 'cls': 'System', 'inf': 'oem2.inf',
            'friendly': None, 'present': True}
SMBUS = {'id': 'PCI\\VEN_1022&DEV_790B&SUBSYS_FFFF1849&REV_61\\3&11583659&0&A0', 'parent': 'ACPI\\PNP0A08\\0',
         'cls': 'System', 'inf': 'oem14.inf', 'friendly': None, 'present': True}
BOOT_NVME = {'id': 'PCI\\VEN_15B7&DEV_5041&SUBSYS_504115B7&REV_01\\4&2b5fe750&0&0009',
             'parent': 'PCI\\VEN_1022&DEV_1483&SUBSYS_12341022&REV_00\\3&11583659&0&09',
             'cls': 'SCSIAdapter', 'inf': 'oem30.inf', 'friendly': None, 'present': True}
BOOT_DISK = {'id': 'SCSI\\Disk&Ven_NVMe&Prod_WD_Blue_SN580_1T\\5&e033e5b&0&000000', 'parent': BOOT_NVME['id'],
             'cls': 'DiskDrive', 'inf': 'disk.inf', 'friendly': 'WD Blue SN580 1TB', 'present': True}
GHOST = dict(SMBUS, id='PCI\\VEN_1022&DEV_790B&SUBSYS_FFFF1849&REV_61\\3&deadbeef&0&A0', present=False)


def _q():
    quiet()
    return contextlib.nullcontext()


NODES = [REALTEK, ENDPOINT, RAZER, RAZER_KB, LAN, NEFARIUS, SMBUS, BOOT_NVME, BOOT_DISK, GHOST]
DELETED = ['oem16.inf', 'oem4.inf', 'oem17.inf', 'oem2.inf', 'oem14.inf', 'oem30.inf']
# a `wu_core.boot_chain_from_nodes` 'Id'-jai (a lemeztől felfelé)
BOOT_IDS = {BOOT_DISK['id'], BOOT_NVME['id'], 'PCI\\VEN_1022&DEV_1483&SUBSYS_12341022&REV_00\\3&11583659&0&09'}


class SelectTest(unittest.TestCase):
    def test_minden_torolt_driveru_eszkoz_bekerul_csak_a_rendszerlemez_nem(self):
        todo, skipped = devclean_core.select_devices(NODES, DELETED, BOOT_IDS, True)
        ids = {n['id'] for n in todo}
        # hang, egér, LAN, virtuális busz, chipset: MIND (explicit user decision: „MINDENT”)
        self.assertEqual(ids, {REALTEK['id'], RAZER['id'], LAN['id'], NEFARIUS['id'], SMBUS['id']})
        self.assertEqual([(n['id'], why) for n, why in skipped],
                         [(BOOT_NVME['id'], 'a rendszerlemez eszközláncán van')])

    def test_nem_torolt_inf_es_nem_jelen_levo_eszkoz_kimarad(self):
        todo, _ = devclean_core.select_devices(NODES, ['oem14.inf'], BOOT_IDS, True)
        self.assertEqual([n['id'] for n in todo], [SMBUS['id']])   # a GHOST (nincs jelen) nem

    def test_kis_nagybetu_nem_szamit(self):
        todo, _ = devclean_core.select_devices(NODES, ['OEM16.INF'], {i.lower() for i in BOOT_IDS}, True)
        self.assertEqual([n['id'] for n in todo], [REALTEK['id']])

    def test_azonositatlan_lanc_eseten_a_tarolo_es_ose_kimarad(self):
        todo, skipped = devclean_core.select_devices(NODES, DELETED, set(), False)
        self.assertNotIn(BOOT_NVME['id'], {n['id'] for n in todo})
        self.assertIn(BOOT_NVME['id'], {n['id'] for n, _ in skipped})
        self.assertIn(REALTEK['id'], {n['id'] for n in todo})

    def test_a_gyerek_megy_elobb(self):
        kid = dict(RAZER_KB, inf='oem4.inf')
        todo, _ = devclean_core.select_devices([RAZER, kid], ['oem4.inf'], set(), True)
        self.assertEqual([n['id'] for n in todo], [kid['id'], RAZER['id']])


class RemoveTest(unittest.TestCase):
    def _run(self, gone, rc=0):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[1] == '/remove-device' and cmd[2] in gone:
                return CommandResult(rc, 'Device removed successfully.')
            if cmd[1] == '/remove-device':
                return CommandResult(rc, 'Failed to remove device')
            return CommandResult(0, '')
        return run, calls

    def test_verdikt_a_visszaolvasas_es_utana_felderites(self):
        gone = {REALTEK['id'], RAZER['id']}
        run, calls = self._run(gone)
        after = [n for n in NODES if n['id'] not in gone and n['id'] not in (ENDPOINT['id'], RAZER_KB['id'])]
        with _q():
            out = devclean_core.remove_devices(run, NODES, ['oem16.inf', 'oem4.inf', 'oem14.inf'], BOOT_IDS, True,
                                               lambda: after)
        self.assertEqual(sorted(out['removed']), sorted([REALTEK['id'], RAZER['id']]))
        self.assertEqual([f[0] for f in out['failed']], [SMBUS['id']])   # rc=0, de bent maradt: nem siker
        self.assertEqual(calls[-1], ['pnputil', '/scan-devices'])
        self.assertTrue(out['scan_ok'])
        self.assertNotIn(['pnputil', '/remove-device', BOOT_NVME['id']], calls)

    def test_olvashatatlan_eszkozfa_nem_hamis_siker(self):
        run, _ = self._run({REALTEK['id']})

        def broken():
            raise OSError('CR=13')
        with _q():
            out = devclean_core.remove_devices(run, NODES, ['oem16.inf'], BOOT_IDS, True, broken)
        self.assertEqual(out['removed'], [])
        self.assertIn('nem ellenőrizhető', out['failed'][0][1])

    def test_folyamatinditasi_hiba_megallitja(self):
        from app.common import STATUS_DLL_INIT_FAILED
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return CommandResult(STATUS_DLL_INIT_FAILED, '')
        with _q():
            out = devclean_core.remove_devices(run, NODES, DELETED, BOOT_IDS, True, lambda: NODES)
        self.assertEqual(len([c for c in calls if c[1] == '/remove-device']), 1)
        self.assertIn('0xC0000142', out['aborted'])

    def test_megszakitas(self):
        run, calls = self._run(set())
        with _q():
            out = devclean_core.remove_devices(run, NODES, DELETED, BOOT_IDS, True, lambda: NODES,
                                               check_cancel=lambda: True)
        self.assertEqual([c for c in calls if c[1] == '/remove-device'], [])
        self.assertEqual(out['aborted'], 'megszakítva')

    def test_nincs_mit_eltavolitani_nincs_pnputil(self):
        run, calls = self._run(set())
        with _q():
            devclean_core.remove_devices(run, NODES, [], BOOT_IDS, True, lambda: NODES)
        self.assertEqual(calls, [])


class ChainWiringTest(unittest.TestCase):
    """A fix a törlés után (és a beragadt csomagok söprése után) hívja a tiszta lapot."""

    def test_a_torlesi_fazis_es_a_sopres_hivja(self):
        import inspect
        from app.gui.autofix import GuiAutofixMixin
        src = inspect.getsource(GuiAutofixMixin._delete_third_party_sync)
        self.assertLess(src.index('retry_in_use_deletes'), src.index('self._autofix_clean_slate('))
        self.assertLess(src.index('self._autofix_clean_slate('), src.index('Törlési fázis vége'))
        self.assertIn('pre_nodes = enumerate_device_nodes()', src)
        sweep = inspect.getsource(GuiAutofixMixin._finish_pending_deletes)
        self.assertIn('self._autofix_clean_slate(', sweep)


if __name__ == '__main__':
    unittest.main()
