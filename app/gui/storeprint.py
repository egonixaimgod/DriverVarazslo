"""DriverVarázsló GUI - Bolti nyomtató: a Rendszer Riport 1 kattintásos nyomtatása a Microstore hálózati nyomtatójára."""

# === AUTO-IMPORTS ===
import os
import re
import time
import logging
import socket
import shutil
import tempfile
from app import report_core
from app import storeprint_core as core
# === /AUTO-IMPORTS ===


# "1 kattintás" nyomtatás a Rendszer Riporthoz. A nyomtató felvétele, levétele és a sor figyelése:
# app/storeprint_core.py (ott vannak a nevek és az IP is). A SumatraPDF (néma PDF-nyomtató) és a HP LaserJet
# 1320 PCL6 driver a programkönyvtár két kis csomagja (`sumatrapdf`, `hpdriver`; app/toollib_core.py).
SUMATRA_PDF_FILENAMES = ['sumatrapdf.exe']
HP_DRIVER_INF_FILENAMES = ['hpc1320u.inf']


class GuiStorePrintMixin:
    """Bolti nyomtató: a Rendszer Riport 1 kattintásos nyomtatása a Microstore hálózati nyomtatójára. A DriverToolApi része (összerakás: app/gui/api.py)."""

    def _store_print_log(self, msg, **extra):
        self.emit('task_progress', dict({'task': 'store_print', 'log': msg}, **extra))

    def _find_hp_driver_inf(self, stress_dir):
        """A HP LaserJet 1320 driver INF-je a kicsomagolt `hpdriver` csomagban (egy működő gépről
        `pnputil /export-driver`-rel kimentve)."""
        for root, dirs, files in os.walk(stress_dir):
            for file in files:
                if file.lower() in HP_DRIVER_INF_FILENAMES:
                    return os.path.join(root, file)
        return None

    def _resolve_store_printer_driver(self, state, ours):
        """Melyik driverrel vegyük fel a bolti nyomtatót. Terepen, két gépen bizonyítva: az
        `Add-PrinterDriver -Name` magában NEM tölt le semmit a Windows Update-ről ("The specified driver does
        not exist in the driver store"), ezért:
          1) ha a referencia-nyomtató fel van véve, az ő drivere;
          2) ha a HP-driver már regisztrálva van, az;
          3) különben a becsomagolt HP-csomag a driver-tárba (`core.stage_driver`), majd regisztrálás -
             internet nélkül is megy.
        Amit közben mi tettünk fel, az az `ours`-ba kerül, és a végén lekerül."""
        if state and (state['ref'] or state['driver']):
            name = state['ref'] or core.STORE_PRINTER_HP_DRIVER_NAME
            self._store_print_log(f'✅ A driver már a gépen van: {name}')
            return name
        self._store_print_log('📦 HP nyomtató-driver előkészítése (szükség esetén letöltés, 14 MB)...')
        folder = self._download_stresstools(progress=self._store_print_dl(), keys=['hpdriver'], cancelled=self._check_cancel)
        if self._check_cancel():
            return ''
        inf_path = self._find_hp_driver_inf(folder) if folder else None
        logging.info(f"[STOREPRINT] Becsomagolt HP driver INF: {inf_path or 'NEM TALÁLHATÓ'}")
        if not inf_path:
            raise Exception("A HP nyomtató-driver csomagja nem tölthető le. Ellenőrizd az internetet, és próbáld újra; vagy vedd "
                            f"fel kézzel a nyomtatót (Nyomtatók és szkennerek, IP-cím: {core.STORE_PRINTER_IP}), azt a program már használja.")
        self._store_print_log('⬇️ HP driver telepítése...')
        core.stage_driver(self._run, inf_path, ours)
        core.register_driver(self._run, state, ours)
        self._store_print_log(f'✅ HP driver telepítve: {core.STORE_PRINTER_HP_DRIVER_NAME}')
        return core.STORE_PRINTER_HP_DRIVER_NAME

    def _store_print_dl(self):
        """A csomagletöltés haladása a folyamatablakba (nélküle a letöltés fagyásnak látszik)."""
        return self._report_progress_cb('store_print') if hasattr(self, '_report_progress_cb') else None

    def _find_msedge_exe(self):
        """Megkeresi a telepített Edge böngészőt (msedge.exe) - a riport HTML->PDF
        alakításához kell. FONTOS: ez NEM ugyanaz, mint a WebView2 Runtime, amit az app
        amúgy is megkövetel (check_webview2_runtime) - az egy beágyazható futtatókörnyezet,
        önálló msedge.exe nélkül is jelen lehet, ezért ezt külön, a szokásos telepítési
        útvonalakon keressük."""
        candidates = [
            os.path.join(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'), 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
            os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'), 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
            os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        ]
        for c in candidates:
            if c and os.path.exists(c):
                return c
        return None

    def _find_chrome_exe(self):
        """Megkeresi a Chrome-ot (msedge.exe tartalék) - ugyanaz a Chromium `--print-to-pdf`
        kapcsoló, így ha az Edge headless bármiért nem ír fájlt, ezzel még megvan a PDF."""
        candidates = [
            os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'), 'Google', 'Chrome', 'Application', 'chrome.exe'),
            os.path.join(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'), 'Google', 'Chrome', 'Application', 'chrome.exe'),
            os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Google', 'Chrome', 'Application', 'chrome.exe'),
        ]
        for c in candidates:
            if c and os.path.exists(c):
                return c
        return None

    def _html_to_pdf(self, html_path, pdf_path):
        """A riport HTML -> PDF alakítása headless Chromium (Edge, tartalékként Chrome)
        motorral. Terepen bizonyítva (Build 218 log): a puszta
        `msedge --headless --print-to-pdf=...` 1,8 mp alatt, 0-s kilépési kóddal tért
        vissza ÚGY, hogy a PDF egyáltalán nem jött létre - ilyenkor a headless példány a
        felhasználó MÁR FUTÓ Edge-ének profiljába ütközik (a profilkönyvtár zárolva van),
        és némán azonnal kilép. Ezért:
          - minden próba SAJÁT, eldobható `--user-data-dir`-t kap (nincs profil-ütközés),
          - először a régi (`--headless`), majd az új (`--headless=new`) motort próbáljuk,
            végül ugyanezt Chrome-mal (a két Edge-mód eltérő kódúton nyomtat),
          - minden próba után 15 mp-ig várunk a fájl MEGJELENÉSÉRE ÉS a mérete
            stabilizálódására (a Chromium a gyerekfolyamatban fejezi be az írást),
          - a kilépési kód és a stderr logolva megy, hogy egy következő terepi hibánál
            ne kelljen találgatni.

        AMIT AZ INDÍTOTT FOLYAMAT KILÉPÉSI KÓDJA NEM MOND MEG (mérés, 2026-08-07, ugyanez
        a gép, ugyanez a riport-fájl): mivel a program EMELT JOGON fut, a Chromium az
        elindított példányból AZONNAL kilép (0-s kóddal, üres stderr-rel, ~0,1 mp), és a
        tényleges munkát egy általa újraindított, jogosultság-leadott folyamat végzi -
        amit mi már nem látunk. Nem emelt jogon ugyanez a parancs 1,4-3,4 mp-ig fut és
        maga írja ki a PDF-et. Vagyis a terepi naplóban látott "kód: 0, nincs stderr,
        nincs fájl" hármas NEM a hiba oka, hanem annak a következménye, hogy rossz
        folyamatot néztünk. Ezért kap minden próba `--enable-logging --log-file=...`-ot:
        azt a naplót MÁR a valóban dolgozó folyamat írja, és sikertelenségkor a végét
        beemeljük a debug logba - a következő terepi hibánál ez lesz az egyetlen érdemi
        bizonyíték.
        Visszatérés: True, ha a végén tényleg ott a nem üres PDF."""
        # Egy korábbi futásból ottmaradt PDF-et takarítunk: enélkül egy elhasalt
        # konverzió után a régi (rossz gépről származó) riportot nyomtatnánk ki.
        if os.path.exists(pdf_path):
            try:
                os.remove(pdf_path)
            except Exception as e:
                logging.debug(f"[STOREPRINT] Korábbi PDF törlése sikertelen: {e}")

        file_url = 'file:///' + html_path.replace('\\', '/')
        # 2026-11-28 (terep, Lenovo 20S1, Edge 158, Build 441): az emelt jogú headless Edge
        # mindkét módban 0-s kóddal kilépett, naplót sem írt, PDF nem lett - 2 x 60 mp várás
        # a semmire, kétszer egymás után. Ezért ELSŐ út a program saját WebView2-je.
        if getattr(self, '_window', None) is not None and self._webview_html_to_pdf(file_url, pdf_path):
            return True
        msedge = self._find_msedge_exe()
        chrome = self._find_chrome_exe()
        attempts = []
        if msedge:
            attempts.append(('Edge (headless)', msedge, '--headless'))
            attempts.append(('Edge (headless=new)', msedge, '--headless=new'))
        if chrome:
            attempts.append(('Chrome (headless)', chrome, '--headless'))
            attempts.append(('Chrome (headless=new)', chrome, '--headless=new'))
        if not attempts:
            raise Exception("Nem található az Edge böngésző (msedge.exe) ezen a gépen - a PDF-generáláshoz szükséges.")
        for exe in (msedge, chrome):
            if exe:
                self._log_browser_version(exe)

        for label, exe, headless_flag in attempts:
            profile_dir = tempfile.mkdtemp(prefix='dv_pdf_')
            chromium_log = os.path.join(profile_dir, 'chromium.log')
            try:
                self.emit('task_progress', {'task': 'store_print', 'log': f'🖨️ PDF előállítása: {label}...'})
                res = self._run([
                    exe, headless_flag, '--disable-gpu', '--no-sandbox',
                    f'--user-data-dir={profile_dir}', '--no-first-run', '--no-default-browser-check',
                    '--disable-extensions', '--disable-background-networking',
                    '--enable-logging', f'--log-file={chromium_log}', '--log-level=0',
                    f'--print-to-pdf={pdf_path}', '--no-pdf-header-footer',
                    '--run-all-compositor-stages-before-draw', '--virtual-time-budget=10000',
                    file_url,
                ], timeout=120)
                rc = res.returncode if res else 'nincs eredmény'
                logging.info(f"[STOREPRINT] {label} PDF-generálás visszatérési kód: {rc}")
                if res and (res.stderr or '').strip():
                    logging.info(f"[STOREPRINT] {label} stderr: {(res.stderr or '')[:1000]}")

                # A fájl megjelenésére ÉS a mérete stabilizálódására is várunk: a Chromium
                # a PDF-et egy háttérfolyamatban írja, a puszta os.path.exists() már egy
                # 0 bájtos, még írás alatt álló fájlra is igazat adna. A várakozás
                # szándékosan bőkezű (60 mp): terepen (Build 218, i5-4210M / 4 GB Fujitsu
                # LIFEBOOK) a PDF ténylegesen ELKÉSZÜLT, csak a régi 10 mp-es ablak után -
                # a funkció "sikertelen"-t jelentett egy valójában jó PDF-re. Inkább
                # várjunk sokat, mint hogy hamis hibát adjunk.
                last_size = -1
                for _ in range(120):
                    if os.path.exists(pdf_path):
                        size = os.path.getsize(pdf_path)
                        if size > 0 and size == last_size:
                            logging.info(f"[STOREPRINT] PDF kész: {pdf_path} ({size} bájt, {label})")
                            return True
                        last_size = size
                    time.sleep(0.5)
                logging.warning(f"[STOREPRINT] {label}: a PDF nem jött létre ({pdf_path})")
                # A böngésző SAJÁT naplója - lásd a docstring magyarázatát: emelt jogon az
                # általunk indított folyamat kilépési kódja/stderr-je nem a dolgozó
                # folyamaté, ez viszont igen. Csak sikertelenségkor emeljük be, és csak a
                # végét (a fájl bőbeszédű, a log meg forgó 5 MB-os).
                try:
                    if os.path.exists(chromium_log):
                        with open(chromium_log, 'r', encoding='utf-8', errors='replace') as fh:
                            tail = fh.read()[-3000:]
                        logging.warning(f"[STOREPRINT] {label} böngésző-napló vége:\n{tail}")
                    else:
                        logging.warning(f"[STOREPRINT] {label}: a böngésző még naplófájlt sem írt "
                                        f"({chromium_log}) - a folyamat el sem jutott az indulásig.")
                except Exception as e:
                    logging.debug(f"[STOREPRINT] A böngésző-napló olvasása sikertelen: {e}")
            finally:
                try:
                    shutil.rmtree(profile_dir, ignore_errors=True)
                except Exception as e:
                    logging.debug(f"[STOREPRINT] Ideiglenes profil törlése sikertelen: {e}")

        return False

    def _webview_html_to_pdf(self, file_url, pdf_path):
        """HTML -> PDF a program SAJÁT WebView2-jével (rejtett pywebview-ablak +
        CoreWebView2.PrintToPdfAsync). Ugyanaz a Chromium-motor, mint a headless Edge, de
        a folyamatunkon belül fut: nincs jogosultság-leadó újraindítás, nincs profil-ütközés.
        Mérve a fejlesztői gépen: <1 mp. Hibánál False (a hívó az Edge-re esik vissza)."""
        import webview
        from System import Func, Type
        self.emit('task_progress', {'task': 'store_print', 'log': '🖨️ PDF előállítása (beépített böngészőmotor)...'})
        logging.info(f"[STOREPRINT] PDF a saját WebView2-vel: {file_url} -> {pdf_path}")
        t0 = time.monotonic()
        win = None
        try:
            win = webview.create_window('DriverVarázsló PDF', url=file_url, hidden=True)
            if not win.events.loaded.wait(30):
                logging.warning("[STOREPRINT] WebView2: a riport 30 mp alatt sem töltődött be.")
                return False
            # A riport egyoldalas igazító szkriptje a betöltéskor fut, a végén data-fit-et ír.
            fit = None
            for _ in range(20):
                fit = win.evaluate_js("document.body ? document.body.getAttribute('data-fit') : null")
                if fit:
                    break
                time.sleep(0.25)
            logging.info(f"[STOREPRINT] WebView2: betöltve ({time.monotonic() - t0:.1f}s), igazítás: {fit or 'nincs data-fit'}")
            box = {}

            def start_print():
                core = win.native.webview.CoreWebView2
                settings = core.Environment.CreatePrintSettings()
                settings.ShouldPrintHeaderAndFooter = False
                settings.ShouldPrintBackgrounds = True
                # A4 + a riport @page-margója (2026-12-10, terep: Lenovo 83DH, Build 457): a
                # WebView2 alapból LETTER lapra (8,5x11", MediaBox 612x792) nyomtat, a CSS
                # @page size-ot figyelmen kívül hagyja. A riport viszont A4-re (267 mm hasznos
                # magasság) méri magát, így a telerakott riport a ~18 mm-rel alacsonyabb
                # Letter lapon átcsúszott a 2. oldalra, és a bolti nyomtatás nem indult el.
                settings.PageWidth = report_core.PRINT_PAGE_W_MM / 25.4
                settings.PageHeight = report_core.PRINT_PAGE_H_MM / 25.4
                margin_in = report_core.PRINT_MARGIN_MM / 25.4
                settings.MarginTop = margin_in
                settings.MarginBottom = margin_in
                settings.MarginLeft = margin_in
                settings.MarginRight = margin_in
                settings.ScaleFactor = 1.0
                box['task'] = core.PrintToPdfAsync(pdf_path, settings)

            win.native.Invoke(Func[Type](start_print))
            task = box.get('task')
            if task is None or not task.Wait(60000):
                logging.warning("[STOREPRINT] WebView2: a PrintToPdfAsync 60 mp alatt sem végzett.")
                return False
            size = os.path.getsize(pdf_path) if os.path.exists(pdf_path) else 0
            logging.info(f"[STOREPRINT] WebView2 PrintToPdf: eredmény={task.Result}, {size} bájt, "
                         f"lapméret: {report_core.pdf_media_box(pdf_path) or 'ismeretlen'} ({time.monotonic() - t0:.1f}s)")
            return bool(task.Result) and size > 0
        except Exception as e:
            logging.warning(f"[STOREPRINT] WebView2 PDF-generálás hiba: {e}", exc_info=True)
            return False
        finally:
            if win is not None:
                try:
                    win.destroy()
                except Exception as e:
                    logging.warning(f"[STOREPRINT] A rejtett PDF-ablak bezárása sikertelen: {e}")

    def _find_sumatra_exe(self, stress_dir):
        """A SumatraPDF.exe a kicsomagolt `sumatrapdf` csomagban (néma, dialógus nélküli PDF-nyomtatás)."""
        for root, dirs, files in os.walk(stress_dir):
            for file in files:
                if file.lower() in SUMATRA_PDF_FILENAMES:
                    return os.path.join(root, file)
        return None

    def _log_available_printers(self):
        """A gép nyomtatóinak kilistázása a NAPLÓBA, ha a nyomtatás elhasalt.
        Enélkül a "nem talált nyomtatót" hibára nem lehet megmondani, hogy rossz-e a név,
        vagy tényleg nincs ott a nyomtató - a terepi logból ez az egyetlen válasz."""
        try:
            res = self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command',
                             "Get-Printer | ForEach-Object { \"$($_.Name) | $($_.PortName) | $($_.DriverName)\" }"],
                            timeout=60)
            logging.warning(f"[STOREPRINT] A gépen lévő nyomtatók:\n{((res.stdout or '') if res else '').strip()[:2000]}")
        except Exception as e:
            logging.warning(f"[STOREPRINT] A nyomtatólista lekérdezése sem sikerült: {e}")

    def _log_browser_version(self, exe):
        """A böngésző verziójának naplózása. A PDF-generálás néma hibájánál (0-s kilépési
        kód, nulla stderr, nincs fájl - terepen 2026-08-07) ez az első kérdés, amire
        válaszolni kell, és utólag már nem kideríthető.

        A verziót a FÁJLRENDSZERBŐL olvassuk, nem `--version`-nel: mérve (2026-08-07,
        Edge 151 / Chrome 150) az `msedge.exe --version` NEM írt ki verziót és 30 mp-es
        időtúllépéssel végződött, a Chrome pedig a futó példányba forwardolt
        ("Megnyitás meglévő böngésző-munkamenetben") - vagyis egy diagnosztikai
        segédhívás percekkel nyújtotta volna meg a nyomtatást. A Chromium az exe mellé
        mindig verziószám-nevű alkönyvtárat rak, abból ingyen kiolvasható."""
        try:
            app_dir = os.path.dirname(exe)
            vers = sorted(d for d in os.listdir(app_dir)
                          if re.fullmatch(r'\d+\.\d+\.\d+\.\d+', d)
                          and os.path.isdir(os.path.join(app_dir, d)))
            logging.info(f"[STOREPRINT] Böngésző: {exe} -> verzió: {vers[-1] if vers else 'ismeretlen'}")
        except Exception as e:
            logging.debug(f"[STOREPRINT] A böngésző verziója nem olvasható ki: {e}")

    def _report_pdf_one_page(self, report_path, pdf_path):
        """A riport PDF-je, MINDIG 1 lapon (2026-09-25 és 2026-12-10, explicit user decision:
        *"mindig minden esetben 1 lapra kerüljön minden"*). Visszatérés: az oldalszám (1),
        vagy None, ha nem állapítható meg; ha 1 lapra sehogy sem fér, vagy a PDF nem készül
        el, kivételt dob (4. elv: a verdikt a KÉSZ PDF oldalszáma).

        A riport saját JS-e becsüli a kiférést a képernyős tördeléssel; a nyomtatási tördelés
        ettől pár mm-rel eltérhet (betűkészlet, DPI, böngészőmotor). Ha a kész PDF 1 lapnál
        több, egy ideiglenes másolatban kisebb hasznos lapmagasságot adunk a riport
        igazítójának (report_core.with_fit_shrink), és újra PDF-et készítünk - a riport így
        maga kicsinyít / veszi el a megjegyzés üres sorait, a beírt szöveg megmarad."""
        fit_copy = os.path.splitext(report_path)[0] + '_print_fit.html'
        try:
            for shrink in report_core.PRINT_FIT_SHRINK_MM:
                src = report_path
                if shrink:
                    with open(report_path, encoding='utf-8') as f:
                        html = f.read()
                    with open(fit_copy, 'w', encoding='utf-8') as f:
                        f.write(report_core.with_fit_shrink(html, shrink))
                    src = fit_copy
                    logging.info(f"[STOREPRINT] Újra PDF {shrink} mm-rel kisebb hasznos lapmagassággal: {fit_copy}")
                if not self._html_to_pdf(src, pdf_path):
                    raise Exception(
                        "A riport PDF-be alakítása sikertelen (a böngészőmotor nem hozta létre a PDF-et). "
                        "A riport HTML-je megnyitható és onnan kézzel is nyomtatható: "
                        f"{report_path}")
                pages = report_core.pdf_page_count(pdf_path)
                logging.info(f"[STOREPRINT] A riport PDF oldalszáma: {pages} (szűkítés: {shrink} mm, "
                             f"lapméret: {report_core.pdf_media_box(pdf_path) or 'ismeretlen'})")
                if pages is None or pages <= 1:
                    return pages
                logging.warning(f"[STOREPRINT] A riport {pages} oldalas lett {shrink} mm-es szűkítéssel - újra, kisebben.")
            logging.error(f"[STOREPRINT] A riport a legnagyobb ({report_core.PRINT_FIT_SHRINK_MM[-1]} mm-es) "
                          f"szűkítéssel is {pages} oldalas - NEM nyomtatjuk ({pdf_path})")
            raise Exception(
                f"A riport {pages} oldalas lett 1 helyett, és kicsinyítve sem fért 1 lapra - NEM nyomtattam ki. "
                f"A PDF megnézhető: {pdf_path}")
        finally:
            if os.path.exists(fit_copy):
                try:
                    os.remove(fit_copy)
                except OSError as e:
                    logging.warning(f"[STOREPRINT] Az ideiglenes riport-másolat nem törölhető ({fit_copy}): {e}")

    def print_via_store_printer(self, last=False):
        """A Rendszer Riport kinyomtatása a bolt hálózati nyomtatójára egy kattintással. Alapból az ebben a
        futásban készült riport; `last=True`: a lemezen lévő legutóbbi (a felület kiírja, melyik gépé).
        Ha a nyomtató nincs felvéve, felvesszük, és a végén MINDENT leveszünk, amit mi tettünk fel - egy
        elbukott lépés után is."""
        logging.info(f"[API] print_via_store_printer(last={last})")
        report_path = self._last_report_path
        if last and not (report_path and os.path.exists(report_path)):
            report_path = (report_core.last_report() or {}).get('path')
        if not report_path or not os.path.exists(report_path):
            self.emit('toast', {'message': '⚠️ Nincs kész riport - előbb készítsd el a Rendszer Riportot!', 'type': 'warning'})
            return

        def worker():
            self.emit('task_start', {'task': 'store_print', 'title': 'Nyomtatás a Bolti Nyomtatóra'})
            ours = core.load_added()
            try:
                status = self._store_print_sync(report_path, ours)
            finally:
                # Takarítás sikeres és bukott kilépéskor is; a hibája nem írja felül a nyomtatás eredményét.
                if any(ours.values()):
                    self._store_print_log('🧹 A bolti nyomtató levétele erről a gépről...')
                    try:
                        left = core.cleanup(self._run, ours)
                        self._store_print_log('⚠️ A takarítás után bent maradt: ' + ', '.join(left) + '. A következő bolti nyomtatás újra megpróbálja levenni.'
                                              if left else '✅ A bolti nyomtató levéve erről a gépről.')
                    except Exception as e:
                        logging.error(f"[STOREPRINT] Takarítási hiba: {e}", exc_info=True)
                        self._store_print_log(f'⚠️ A bolti nyomtató levétele nem sikerült: {e}. A következő bolti nyomtatás újra megpróbálja.')
            self.emit('task_complete', {'task': 'store_print', 'status': status})

        self._safe_thread('store_print', worker)

    def _store_print_sync(self, report_path, ours):
        """A nyomtatás a takarítás nélkül. Visszatérés: a záró sor; bukásnál kivétel."""
        stopped = '⚠️ Megszakítva - a riport nem nyomtatódott ki.'
        self._store_print_log(f'📡 Nyomtató keresése a hálózaton ({core.STORE_PRINTER_IP})...', indeterminate=True)
        # A nyers nyomtatási porthoz (JetDirect, 9100/tcp) csatlakozunk: sok nyomtató a pingre nem válaszol.
        t0 = time.monotonic()
        try:
            with socket.create_connection((core.STORE_PRINTER_IP, 9100), timeout=3):
                logging.info(f"[STOREPRINT] A nyomtató elérhető ({time.monotonic() - t0:.1f}s)")
        except OSError as e:
            logging.warning(f"[STOREPRINT] A nyomtató nem válaszol a 9100-as porton ({time.monotonic() - t0:.1f}s): {e}")
            raise Exception(f"A bolti nyomtató ({core.STORE_PRINTER_IP}) nem érhető el a hálózaton - nem a bolt hálózatán vagy, "
                            "vagy a nyomtató ki van kapcsolva.")

        # HTML -> PDF a nyomtató felvétele ELŐTT (2026-11-28): ha ez bukik, ne menjen el 2 perc a nyomtató
        # felvételére és levételére (terep, Build 441).
        pdf_path = os.path.splitext(report_path)[0] + '_print.pdf'
        if self._report_pdf_one_page(report_path, pdf_path) is None:
            logging.warning("[STOREPRINT] A riport PDF oldalszáma nem állapítható meg - nyomtatás ellenőrzés nélkül.")
        if self._check_cancel():
            return stopped

        self._store_print_log('🔎 A Windows nyomtatóinak átnézése...')
        state = core.read_state(self._run)
        if state is None:
            self._store_print_log('⚠️ A Windows nyomtató-listája nem válaszolt (akadozó nyomtatósor) - felvesszük a nyomtatót magunk.')
        if state and state['by_ip']:
            printer = state['by_ip']
            self._store_print_log(f'✅ A nyomtató már fel van véve: {printer}')
        else:
            self._store_print_log('➕ A nyomtató még nincs felvéve - driver előkészítése...')
            driver_name = '' if self._check_cancel() else self._resolve_store_printer_driver(state, ours)
            if self._check_cancel():
                return stopped
            printer = core.STORE_PRINTER_NAME
            logging.info(f"[STOREPRINT] Nyomtató felvétele: '{printer}', {core.STORE_PRINTER_PORT_NAME} -> "
                         f"{core.STORE_PRINTER_IP}, driver='{driver_name}'")
            core.add_printer(self._run, driver_name, state, ours)
            self._store_print_log(f'✅ Nyomtató felvéve: {printer}')

        self._store_print_log('📤 Nyomtatási eszköz (SumatraPDF) előkészítése (szükség esetén letöltés, 10 MB)...')
        folder = self._download_stresstools(progress=self._store_print_dl(), keys=['sumatrapdf'], cancelled=self._check_cancel)
        if self._check_cancel():
            return stopped
        sumatra = self._find_sumatra_exe(folder) if folder else None
        logging.info(f"[STOREPRINT] SumatraPDF: {sumatra or 'NEM TALÁLHATÓ'}")
        if not sumatra:
            raise Exception(f"A SumatraPDF csomagja nem tölthető le (ellenőrizd az internetet). A PDF kézzel is kinyomtatható: {pdf_path}")
        # Terepen (2026-08-07) az OEM-kódlap miatt a név 'Microstore Bolti Nyomtat\ufffd' lett, a SumatraPDF nem
        # talált nyomtatót, a program mégis „Kinyomtatva”-t írt. Sérült névre nem nyomtatunk.
        if '\ufffd' in printer:
            raise Exception(f"A nyomtató neve sérülten érkezett a rendszerből ({printer!r}) - így nem lehet rá nyomtatni. "
                            "Ez program-hiba, kérlek küldd el a debug logot.")
        if self._check_cancel():
            return stopped

        known = core.job_ids(self._run, printer)
        res = self._run([sumatra, '-print-to', printer, '-silent', '-exit-on-print', pdf_path], timeout=60)
        # A Sumatra kódja csak annyit mond, hogy a feladat a sorba került-e (0); hogy ki is jött, azt a sor mondja meg.
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or '').strip()
            logging.error(f"[STOREPRINT] A SumatraPDF nem nyomtatott (kód={res.returncode}): {detail[:600]}")
            self._log_available_printers()
            raise Exception(f"A nyomtatási parancs hibával tért vissza (SumatraPDF kód: {res.returncode}) - a nyomtató valószínűleg nem "
                            f"érhető el ezen a néven: '{printer}'. A PDF itt maradt, kézzel is kinyomtatható: {pdf_path}")
        self._store_print_log('🖨️ A lap a nyomtatási sorba került, várom, hogy kijöjjön...')
        mine = ours['printer']
        what, why = core.watch_job(self._run, printer, known, core.WATCH_SEC if mine else core.WATCH_SEC_OWN,
                                   self._store_print_log, self._check_cancel)
        logging.info(f"[STOREPRINT] A nyomtatás eredménye: {what} {why} (nyomtató: {printer}, a miénk: {mine})")
        if what in ('stuck', 'cancelled') and mine:
            # A nyomtatót levesszük a gépről, a feladat vele együtt törlődik.
            reason = 'megszakítottad' if what == 'cancelled' else f"a nyomtató {why or 'nem vette át a lapot'}"
            raise Exception(f"A riport NEM nyomtatódott ki: {reason}. A PDF itt maradt, kézzel is kinyomtatható: {pdf_path}")
        try:
            os.remove(pdf_path)
        except OSError as e:
            logging.debug(f"[STOREPRINT] Ideiglenes PDF törlése sikertelen: {e}")
        if what == 'printed':
            return f'✅ Riport kinyomtatva a bolti nyomtatóra ({printer})!'
        if what == 'unknown':
            return f'⚠️ A riport a nyomtatási sorba került ({printer}), de a sor nem kérdezhető le - nézd meg a nyomtatónál, hogy kijött-e.'
        return f"⚠️ A riport a nyomtatási sorban áll ({printer}): a nyomtató {why or 'még nem vette át'}. Ha rendbe teszed, magától kijön."
