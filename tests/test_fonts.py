"""Betűtípus (2026-12-22, explicit user decision, képről választva): a szöveg Exo 2, a kódok
JetBrains Mono, és mindkettő a programmal jön (friss gépen nincs net, amikor a felület megnyílik).

Egy hiányzó fájl vagy egy kimaradt .spec-sor NEM ad hibát: a felület némán a tartalék betűre esne."""
import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')


def _read(name):
    with open(os.path.join(ROOT, name), encoding='utf-8') as f:
        return f.read()


class FontsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read('ui.html')
        cls.css = cls.html[cls.html.index('<style>'):cls.html.index('</style>')]

    def test_a_hivatkozott_fajlok_leteznek_es_woff2_k(self):
        urls = re.findall(r"url\('(fonts/[^']+)'\)", self.css)
        self.assertEqual(sorted(urls), ['fonts/Exo2.woff2', 'fonts/JetBrainsMono.woff2'])
        for u in urls + re.findall(r'<link rel="preload" href="([^"]+)"', self.html):
            with open(os.path.join(ROOT, u), 'rb') as f:
                data = f.read()
            self.assertEqual(data[:4], b'wOF2', u)
            self.assertEqual(int.from_bytes(data[8:12], 'big'), len(data), f'{u}: csonka fájl')

    def test_az_exebe_is_bekerul_a_licenccel(self):
        self.assertRegex(_read('DriverVarazslo.spec'), r"datas=\[[^\]]*\('fonts', 'fonts'\)")
        for lic in ('OFL-Exo2.txt', 'OFL-JetBrainsMono.txt'):
            self.assertIn('SIL Open Font License', _read(os.path.join('fonts', lic)))

    def test_a_felulet_az_exo2_t_a_kodok_a_jetbrains_monot_kapjak(self):
        self.assertRegex(self.css, r"--font:'Exo 2',")
        self.assertRegex(self.css, r"--mono:'JetBrains Mono',")

    def test_a_futo_szamlalok_szamjegyei_egyforma_szelesek(self):
        """Az Exo 2 `1`-ese 398, a `4`-ese 615 egység széles: e nélkül az óra másodpercenként ugrál."""
        for cls in ('.mp-stat', '.modal-time', '#mp-pct'):
            self.assertRegex(self.css, re.escape(cls) + r'(,[^{]*)?\{font-variant-numeric:tabular-nums\}')

    def test_nincs_kulon_beegetett_betutipus(self):
        """Kivétel: az árcédula előnézete (`.sl-`), mert az a nyomtatott Word-sablon betűit mutatja."""
        rossz = []
        for line in self.css.splitlines():
            if line.startswith(('.sl-', '@font-face')):
                continue
            rossz += [f'{v}  <-  {line[:70]}' for v in re.findall(r'font-family:([^;}]+)', line)
                      if v.strip() not in ('inherit', 'var(--font)', 'var(--mono)')]
        self.assertEqual(rossz, [])


if __name__ == '__main__':
    unittest.main()
