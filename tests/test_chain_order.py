"""A WU-ajánlat és a katalógus-találat egyeztetése a KÉZI szkenben (`_reconcile_wu_catalog`).

Terepi eset (Build 339, ASRock B450M): a WU 2017-es AMD SMBus 5.12.0.38-at ajánlott, a
katalógusban ugyanabból 2026-os 2.0.0.29 volt. A LÁNC 2026-12-22 óta nem egyeztet: ott a WU
csomagja azonnal felmegy (explicit user decision, tests/test_chain_1222.py: NoWuDeferralTest)."""
import unittest

from tests.catalog_stub import quiet
from app.gui.hwscan import GuiHwScanMixin

HWID = r'PCI\VEN_1022&DEV_790B&SUBSYS_FFFF1849&REV_61'
WU = {'update_id': 'u1', 'hwid': HWID, 'wu_date': '2017-08-30',
      'wu_title': 'Advanced Micro Devices, Inc - System - 8/30/2017 12:00:00 AM - 5.12.0.38'}
# A WUA a DriverClass-t a SAJÁT osztálynevén adja: terepen (Build 343) minden AMD
# chipset-csomagnál 'OtherHardware' volt, nem 'System' - a korábbi teszt 'System'-mel
# futott, ezért nem vette észre, hogy az egyeztetés élesben vak.
WU_BY_UID = {'u1': {'DriverVerDate': '2017-08-30', 'DriverClass': 'OtherHardware'}}
HIT = {'hwid': HWID, 'name': 'AMD SMBus', 'cat_guid': 'g1',
       'wu_title': 'MS Katalógus: Advanced Micro Devices, Inc - System - 2.0.0.29', 'wu_date': '2026-07-08'}


def reconcile(hit):
    """(marad-e a WU-ajánlat, marad-e a katalógusé)"""
    out = GuiHwScanMixin._reconcile_wu_catalog([dict(WU)], [hit], WU_BY_UID)
    return any(p.get('update_id') for p in out), any(p.get('cat_guid') for p in out)


class ManualScanReconcile(unittest.TestCase):
    def setUp(self):
        quiet()

    def test_ujabb_katalogus_kivaltja_a_regi_wu_t(self):
        self.assertEqual(reconcile(HIT), (False, True))

    def test_terepi_katalogus_cim_alakkal_is(self):
        # A Build 339-es napló valódi katalógus-címe más alakú, mint a WU-é.
        real = dict(HIT, wu_title='MS Katalógus: Advanced Micro Devices, Inc System Driver Update (2.0.0.29)')
        self.assertEqual(reconcile(real), (False, True))

    def test_build343_mind_az_ot_amd_eset(self):
        # A Build 343-as napló öt valódi címpárja: mind UGYANOLYAN fajta, a katalógusé újabb.
        pairs = [
            ('Advanced Micro Devices Inc. - SecurityDevices - 5.17.0.0', '2021-06-11',
             'MS Katalógus: Advanced Micro Devices Inc. SecurityDevices Driver Update (5.46.0.0)', '2026-06-03'),
            ('Advanced Micro Devices, Inc - System - 8/30/2017 12:00:00 AM - 5.12.0.38', '2017-08-30',
             'MS Katalógus: Advanced Micro Devices, Inc System Driver Update (2.0.0.29)', '2026-07-07'),
            ('Advanced Micro Devices, Inc. - System - 8/29/2017 12:00:00 AM - 2.0.1.0', '2017-08-29',
             'MS Katalógus: Advanced Micro Devices, Inc. System Driver Update (3.0.5.0)', '2025-11-09'),
            ('Advanced Micro Devices, Inc - System - 2.2.0.121', '2019-09-29',
             'MS Katalógus: Advanced Micro Devices, Inc System Driver Update (2.2.0.137)', '2026-03-21'),
            ('Advanced Micro Devices - System - 1.0.0.83', '2021-05-18',
             'MS Katalógus: Advanced Micro Devices System Driver Update (1.0.0.90)', '2025-09-08'),
        ]
        for i, (wt, wd, ct, cd) in enumerate(pairs):
            pool = [{'update_id': f'u{i}', 'hwid': 'H', 'wu_title': wt, 'wu_date': wd}]
            hits = [{'hwid': 'H', 'name': 'x', 'cat_guid': f'g{i}', 'wu_title': ct, 'wu_date': cd}]
            out = GuiHwScanMixin._reconcile_wu_catalog(
                pool, hits, {f'u{i}': {'DriverClass': 'OtherHardware'}})
            self.assertEqual([p.get('update_id') for p in out if p.get('update_id')], [], wt)

    def test_mas_fajta_csomag_nem_valtja_ki(self):
        # A WU pl. egy Extension-t ad, a katalógus egy más gyártó/fajta csomagot - mindkettő kell.
        other = dict(HIT, wu_title='MS Katalógus: Realtek Semiconductor Corp. - MEDIA - 6.0.9136.1')
        self.assertEqual(reconcile(other), (True, True))

    def test_regebbi_katalogus_nem_valtja_ki(self):
        old = dict(HIT, wu_date='2016-01-01', wu_title='MS Katalógus: Advanced Micro Devices, Inc - System - 5.10.0.1')
        self.assertEqual(reconcile(old), (True, False))


if __name__ == '__main__':
    unittest.main()
