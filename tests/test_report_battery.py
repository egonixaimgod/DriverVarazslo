"""A riport akku-szekciója: MINDEN akku megjelenik (2026-10-21, ThinkPad T440s: belső +
cserélhető akku, a riport csak az elsőt mutatta)."""
import unittest

from app import report_core
from app.report_core import parse_batteries, battery_section_html


class BatteryReportTest(unittest.TestCase):
    def test_two_batteries_both_rendered(self):
        out = ('[{"Name":"45N1111","Manufacturer":"SANYO","Design":"23200","Full":"18000"},'
               '{"Name":"45N1127","Manufacturer":"LGC","Design":"23480","Full":"9000"}]')
        bats = parse_batteries(out)
        self.assertEqual(len(bats), 2)
        html = battery_section_html(bats)
        for s in ('(2 db)', '1. akku', '2. akku', 'SANYO 45N1111', 'LGC 45N1127',
                  '23200 mWh', '9000 mWh', '78%', '38%'):
            self.assertIn(s, html)

    def test_single_dict_and_empty(self):
        bats = parse_batteries('{"Name":"X","Manufacturer":"","Design":50000,"Full":45000}')
        self.assertEqual(len(bats), 1)
        html = battery_section_html(bats)
        self.assertIn('90%', html)
        self.assertNotIn('akku</b>', html)
        self.assertEqual(parse_batteries('[]'), [])
        self.assertEqual(parse_batteries(''), [])
        self.assertEqual(battery_section_html([]), '')

    def test_unreadable_capacity_is_not_zero(self):
        bats = parse_batteries('[{"Name":"A","Design":"","Full":"1000"}]')
        self.assertIsNone(bats[0]['design'])
        self.assertIn('nem olvasható', battery_section_html(bats))

    def test_garbage_output(self):
        self.assertEqual(parse_batteries('nem json'), [])


class UnmeasuredBatteryTest(unittest.TestCase):
    """2026-12-08, Dell Latitude 7490, Build 456, gyári akku: a batteryreport Full=0 és
    Cycles=0 értéket adott, a lapra „0 mWh”, „0%” egészség és „0 (vagy a firmware nem
    számolja)” került. Explicit user decision: hamis adat nem mehet a lapra; ha nincs akku,
    azt is ki kell írni."""

    # a terepi napló [CMD] stdout sora, szó szerint
    TEREP = '[{"Manufacturer":"LGC-LGC7.78","Name":"DELL 2X39G","Cycles":"0","Design":"53280","Full":"0"}]'

    def test_terep_dell_7490_nincs_hamis_nulla(self):
        bats = parse_batteries(self.TEREP)
        self.assertIsNone(bats[0]['full'])
        self.assertIsNone(bats[0]['cycles'])
        html = battery_section_html(bats, laptop=True)
        self.assertIn('53280 mWh', html)
        self.assertIn('nem mérhető', html)
        for bad in ('<td>0 mWh', '>0%<', 'Töltési ciklusok', 'firmware nem számolja'):
            self.assertNotIn(bad, html)
        self.assertEqual(len(report_core.battery_notes(bats, True, False)), 1)

    def test_wmi_tanu_potolja_a_nullat(self):
        out = self.TEREP.replace('"Full":"0"', '"Full":"0","WmiFull":41000,"WmiCycles":212')
        b = parse_batteries(out)[0]
        self.assertEqual((b['full'], b['cycles']), (41000, 212))
        html = battery_section_html([b])
        self.assertIn('77%', html)
        self.assertIn('212', html)
        self.assertEqual(report_core.battery_notes([b], True, False), [])

    def test_ok_a_toltesbol(self):
        van = parse_batteries(self.TEREP.replace('"Full":"0"', '"Full":"0","Remaining":30500'))
        self.assertIn('van töltése (30500 mWh)', battery_section_html(van))
        ures = parse_batteries(self.TEREP.replace('"Full":"0"', '"Full":"0","Remaining":0'))
        self.assertIn('lemerült vagy hibás', battery_section_html(ures))
        self.assertIn('lemerült vagy hibás', report_core.battery_notes(ures, True, False)[0])

    def test_valodi_ciklus_kiirva_tobb_akkunal_kotojel(self):
        bats = parse_batteries('[{"Name":"A","Design":"50000","Full":"41000","Cycles":"312"},'
                               '{"Name":"B","Design":"23000","Full":"20000","Cycles":"0"}]')
        html = battery_section_html(bats)
        self.assertIn('<td>312</td><td>-</td>', html)

    def test_laptop_akku_nelkul_kiirja(self):
        html = battery_section_html([], laptop=True)
        self.assertIn('Nincs akkumulátor', html)
        self.assertTrue(report_core.battery_notes([], True, False))
        # asztali gépen marad a régi: nincs akku-szekció, nincs figyelmeztetés
        self.assertEqual(battery_section_html([], laptop=False), '')
        self.assertEqual(report_core.battery_notes([], False, False), [])

    def test_elbukott_lekerdezes_nem_nincs_akku(self):
        html = battery_section_html([], laptop=True, failed=True)
        self.assertIn('nem olvashatók', html)
        self.assertNotIn('Nincs akkumulátor', html)
        self.assertIn('nem olvashatók', report_core.battery_notes([], False, True)[0])


if __name__ == '__main__':
    unittest.main()
