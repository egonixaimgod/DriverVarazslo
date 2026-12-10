"""2026-12-10, terep: Lenovo 83DH (Build 457) - a bolti nyomtatás "A riport 2 oldalas lett"
hibával megállt, pedig a riport böngészőben kifért 1 lapra.

Az ok (helyben mérve a gép naplóban rögzített adataiból): a WebView2 PrintToPdf alapból
LETTER lapra nyomtat (MediaBox 612x792), a CSS @page size: A4-et nem veszi figyelembe; a
riport A4-re (267 mm hasznos magasság) méri magát, így a telerakott riport átcsúszott.
Javítás: A4 + 15 mm margó a WebView2-nek, és ha a kész PDF mégis 1 lapnál több, a program
kisebb hasznos lapmagassággal újragenerálja (a riport kicsinyít), nem dob hibát."""
import os
import re
import tempfile
import unittest

from app import report_core
from app.gui.storeprint import GuiStorePrintMixin

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _pdf(pages, w=595, h=842):
    objs = ''.join(f'{i + 3} 0 obj <</Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}]>> endobj\n'
                   for i in range(pages))
    return (f'%PDF-1.4\n1 0 obj <</Type /Catalog /Pages 2 0 R>> endobj\n'
            f'2 0 obj <</Type /Pages /Count {pages}>> endobj\n{objs}%%EOF').encode()


class P(GuiStorePrintMixin):
    def __init__(self, pages_seq):
        self.pages_seq = list(pages_seq)
        self.sources = []

    def emit(self, *a, **k):
        pass

    def _html_to_pdf(self, src, pdf):
        with open(src, encoding='utf-8') as f:
            self.sources.append((src, f.read()))
        with open(pdf, 'wb') as f:
            f.write(_pdf(self.pages_seq.pop(0)))
        return True


class OnePageTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.report = os.path.join(self.dir, 'Rendszer_Riport_X.html')
        with open(self.report, 'w', encoding='utf-8') as f:
            f.write('<html><head><style></style></head><body>'
                    '<div id="page-ruler" style="height:267mm"></div></body></html>')
        self.pdf = os.path.join(self.dir, 'Rendszer_Riport_X_print.pdf')
        self.fit = os.path.join(self.dir, 'Rendszer_Riport_X_print_fit.html')

    def test_egy_lap_elsore_nincs_masolat(self):
        p = P([1])
        self.assertEqual(p._report_pdf_one_page(self.report, self.pdf), 1)
        self.assertEqual([s for s, _ in p.sources], [self.report])
        self.assertFalse(os.path.exists(self.fit))

    def test_ket_lap_utan_kisebben_ujra_es_nincs_hiba(self):
        p = P([2, 2, 1])
        self.assertEqual(p._report_pdf_one_page(self.report, self.pdf), 1)
        self.assertEqual(len(p.sources), 3)
        self.assertEqual(p.sources[1][0], self.fit)
        self.assertIn('calc(267mm - 6.0mm) !important', p.sources[1][1])
        self.assertIn('calc(267mm - 12.0mm) !important', p.sources[2][1])
        self.assertFalse(os.path.exists(self.fit), 'az ideiglenes másolat törlődik')
        with open(self.report, encoding='utf-8') as f:
            self.assertNotIn('!important', f.read(), 'az eredeti riport változatlan')

    def test_ha_sehogy_sem_fer_akkor_hiba_es_nem_nyomtat(self):
        p = P([2] * len(report_core.PRINT_FIT_SHRINK_MM))
        with self.assertRaises(Exception) as cm:
            p._report_pdf_one_page(self.report, self.pdf)
        self.assertIn('2 oldalas', str(cm.exception))
        self.assertFalse(os.path.exists(self.fit))

    def test_media_box(self):
        with open(self.pdf, 'wb') as f:
            f.write(_pdf(1, 612, 792))
        self.assertEqual(report_core.pdf_media_box(self.pdf), '216x279 mm')  # Letter
        with open(self.pdf, 'wb') as f:
            f.write(_pdf(1))
        self.assertEqual(report_core.pdf_media_box(self.pdf), '210x297 mm')  # A4

    def test_valodi_riport_vonalzoja_szukitheto(self):
        """A generált riport tényleg tartalmazza, amire a szűkítés épít."""
        with open(os.path.join(_ROOT, 'app', 'report_core.py'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn('<div id="page-ruler" style="position:absolute; visibility:hidden; height:267mm;', src)
        self.assertIn("var ruler = document.getElementById('page-ruler');", src)
        self.assertEqual(report_core.PRINT_PAGE_H_MM - 2 * report_core.PRINT_MARGIN_MM, 267)


class WebView2A4Test(unittest.TestCase):
    def test_webview_pdf_a4_es_margo(self):
        with open(os.path.join(_ROOT, 'app', 'gui', 'storeprint.py'), encoding='utf-8') as f:
            src = f.read()
        body = src[src.index('def _webview_html_to_pdf'):src.index('def _find_sumatra_exe')]
        for name in ('PageWidth', 'PageHeight', 'MarginTop', 'MarginBottom', 'MarginLeft', 'MarginRight'):
            self.assertRegex(body, rf'settings\.{name}\s*=', name)
        self.assertIn('PRINT_PAGE_H_MM', body)
        self.assertTrue(re.search(r'_report_pdf_one_page\(report_path, pdf_path\)', src))


if __name__ == '__main__':
    unittest.main()
