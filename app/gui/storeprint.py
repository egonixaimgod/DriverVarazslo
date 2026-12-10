"""DriverVarázsló GUI - Bolti nyomtató: a Rendszer Riport 1 kattintásos nyomtatása a Microstore hálózati nyomtatójára."""

# === AUTO-IMPORTS ===
import os
import re
import time
import logging
import socket
import shutil
import tempfile
from app.common import _ps_quote
from app.common import CMD_TIMEOUT_RETURNCODE
from app import report_core
# === /AUTO-IMPORTS ===


# Microstore bolti hálózati nyomtató - "1 kattintás" nyomtatás a Rendszer Riporthoz
# (print_via_store_printer). SUMATRA_PDF_FILENAMES a stresstools.zip-ben keresett néma
# (dialógus nélküli) PDF-nyomtató segédprogram, HP_DRIVER_INF_FILENAMES a szintén a
# ZIP-be csomagolt HP LaserJet 1320 PCL6 driver (pnputil /export-driver-rel exporttal
# kinyerve egy már működő gépről) INF fájlja - mindkettő ugyanabból a ZIP-ből, mint a
# stabilitás-teszt eszközök, hogy ne kelljen külön letöltési URL egy-egy apró fájlért.
STORE_PRINTER_IP = "192.168.35.12"
STORE_PRINTER_PORT_NAME = "IP_192.168.35.12"
STORE_PRINTER_NAME = "Microstore Bolti Nyomtató"
# STORE_PRINTER_REFERENCE_NAME csak ott segít, ahol ÉPPEN ez a nyomtató már fel van véve
# - lásd _resolve_store_printer_driver. Terepen bizonyítva (egy random gépen tesztelve):
# sem ez a nyomtató, sem a hozzá tartozó driver NEM garantált egyetlen más gépen sem, és
# az `Add-PrinterDriver -Name` MAGÁBAN NEM tölt le semmit a Windows Update-ről (az
# interaktív "Nyomtató hozzáadása" varázsló automatikus driver-felismerése egy MÁSIK,
# PowerShell-ből el nem érhető mechanizmust használ) - csak akkor sikerül, ha a driver
# MÁR a driver store-ban van. Emiatt a becsomagolt INF-et `pnputil /add-driver`-rel kell
# előbb odastageelni, utána sikerül csak az Add-PrinterDriver/Add-Printer.
STORE_PRINTER_REFERENCE_NAME = "BOLT hp LaserJet 1320 PCL 6"
STORE_PRINTER_HP_DRIVER_NAME = "hp LaserJet 1320 PCL 6"
SUMATRA_PDF_FILENAMES = ['sumatrapdf.exe']
HP_DRIVER_INF_FILENAMES = ['hpc1320u.inf']


class GuiStorePrintMixin:
    """Bolti nyomtató: a Rendszer Riport 1 kattintásos nyomtatása a Microstore hálózati nyomtatójára. A DriverToolApi része (összerakás: app/gui/api.py)."""

    def _cleanup_store_printer(self, printer_name, staged_driver_published_name):
        """Eltávolítja a bolti nyomtatót (és ha mi stageeltük, a drivert is) erről a
        gépről, miután a nyomtatás megtörtént - ez a program tipikusan idegen (ügyfél-)
        gépeken fut szervizelés közben, nem szabad rajta hagyni a bolti nyomtatót/drivert.
        Csak print_via_store_printer hívja, és csak akkor, ha MI adtuk hozzá ezt a
        nyomtatót ebben a futásban (we_added_printer) - a bolt saját, állandó gépén már
        eleve meglévő nyomtatóhoz ez sosem nyúl. Előbb megvárja, amíg a nyomtatási sor
        kiürül (a SumatraPDF `-exit-on-print`-je csak a nyomtatás API-hívás visszatéréséig
        vár, nem addig, amíg a spooler ténylegesen elküldi a bájtokat a hálózati
        nyomtatónak - ha a nyomtatót a job ténylegesen elküldése előtt távolítanánk el, a
        nyomtatás félbeszakadhatna)."""
        self.emit('task_progress', {'task': 'store_print', 'log': '🧹 Nyomtatási sor ürülésére várakozás...'})
        wait_ps = (
            f"$deadline = (Get-Date).AddSeconds(60); "
            f"while ((Get-Date) -lt $deadline) {{ "
            f"$jobs = Get-PrintJob -PrinterName '{_ps_quote(printer_name)}' -ErrorAction SilentlyContinue; "
            f"if (-not $jobs) {{ break }}; Start-Sleep -Milliseconds 500 }}"
        )
        self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', wait_ps], timeout=70)

        self.emit('task_progress', {'task': 'store_print', 'log': '🧹 Bolti nyomtató eltávolítása erről a gépről...'})
        remove_ps = (
            f"Remove-Printer -Name '{_ps_quote(printer_name)}' -ErrorAction SilentlyContinue; "
            f"Remove-PrinterPort -Name '{_ps_quote(STORE_PRINTER_PORT_NAME)}' -ErrorAction SilentlyContinue"
        )
        if staged_driver_published_name:
            remove_ps += f"; Remove-PrinterDriver -Name '{_ps_quote(STORE_PRINTER_HP_DRIVER_NAME)}' -ErrorAction SilentlyContinue"
        self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', remove_ps], timeout=60)

        # A Remove-PrinterDriver csak a nyomtatási alrendszerből veszi ki a drivert - az
        # INF-csomag maga még ott marad a driver store-ban, amíg pnputil /delete-driver
        # ki nem törli onnan is. Csak akkor tesszük, ha MI stageeltük (staged_driver_
        # published_name) - egy máshonnan (pl. Windows Update-ről korábban) már megvolt
        # driver csomagját nem töröljük, azt nem mi hoztuk létre.
        if staged_driver_published_name:
            self._run(['pnputil', '/delete-driver', staged_driver_published_name, '/uninstall', '/force'], timeout=60, ok_codes=(0, 3010))

        self.emit('task_progress', {'task': 'store_print', 'log': '✅ Bolti nyomtató eltávolítva erről a gépről.'})

    def _find_hp_driver_inf(self, stress_dir):
        """Megkeresi a becsomagolt HP LaserJet 1320 driver INF fájlját (HPDriver mappa a
        stresstools.zip-ben, egy már működő gépről `pnputil /export-driver` exporttal
        kinyerve) - _resolve_store_printer_driver ezzel stageeli a drivert a driver
        store-ba `pnputil /add-driver`-rel, mielőtt Add-PrinterDriver hivatkozna rá."""
        for root, dirs, files in os.walk(stress_dir):
            for file in files:
                if file.lower() in HP_DRIVER_INF_FILENAMES:
                    return os.path.join(root, file)
        return None

    def _resolve_store_printer_driver(self):
        """Eldönti, melyik drivert használja a bolti nyomtató felvételéhez, ha az még nincs
        felvéve. Terepen bizonyított tapasztalat (két különböző random gépen tesztelve):
        NEM garantált, hogy a HP LaserJet 1320 drivere - vagy akár maga a referenciaként
        vett nyomtató - jelen van bármelyik gépen, ahol ez a funkció fut, ÉS az
        `Add-PrinterDriver -Name` ÖNMAGÁBAN NEM tölt le semmit a Windows Update-ről (ezt
        elsőre feltételeztük, de éles hiba - "The specified driver does not exist in the
        driver store" - bizonyította a tévedést: az interaktív "Nyomtató hozzáadása"
        varázsló automatikus driver-felismerése egy MÁS, PowerShell-ből el nem érhető
        mechanizmust használ). Emiatt egyre általánosabb, egyre kevésbé kényelmes (de még
        mindig működő) lehetőségeket próbálunk sorban:
          1) ha VÉLETLENÜL már fel van véve egy nyomtató ezzel a referencia névvel ezen a
             gépen, az ő drivere (legjobb eset - pontosan ez a modell, semmi extra munka)
          2) a stresstools.zip-be csomagolt HP driver (HPDriver mappa) `pnputil
             /add-driver ... /install`-lal a driver store-ba stageelve, majd
             Add-PrinterDriver-rel regisztrálva - ez internet nélkül, BÁRMELYIK gépen
             működik, mert nem külső forrásra (Windows Update), hanem a saját
             becsomagolt fájljainkra támaszkodik
        Ha egyik sem sikerül (a ZIP-ben sincs meg az INF, vagy a pnputil stageelés
        elhasal), Exception-t dob - ez esetben a nyomtatót egyszer manuálisan, kézzel kell
        hozzáadni ezen a gépen.

        Visszatérési érték: (driver_name, staged_published_name). staged_published_name
        None, ha a driver már eleve megvolt (1. eset) - ilyenkor a hívó (print_via_
        store_printer) NEM törölheti a drivert nyomtatás után, hiszen az nem általunk lett
        stageelve, más (pl. a referencia nyomtató) is használhatja. Ha viszont mi
        stageeltük most (2. eset), a "oemXX.inf" publikált nevet adjuk vissza, hogy a hívó
        ezzel pontosan visszatudja vonni (`pnputil /delete-driver`) - lásd a "ne maradjon
        rajta az ügyfél gépén a mi driverünk" elvárást a print_via_store_printer végén."""
        # Időkorlát: ez is a nyomtatósoron megy keresztül, tehát ugyanúgy elakadhat, mint a
        # nyomtató-lista lekérdezése (lásd ott a részletes indoklást).
        ref_ps = f"(Get-Printer -Name '{_ps_quote(STORE_PRINTER_REFERENCE_NAME)}' -ErrorAction Stop).DriverName"
        logging.info(f"[STOREPRINT] 3/6 - referencia-nyomtató drivere: '{STORE_PRINTER_REFERENCE_NAME}' (max 60s)...")
        t0 = time.monotonic()
        res = self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', ref_ps],
                        encoding='utf-8', timeout=60)
        if getattr(res, 'returncode', 0) == CMD_TIMEOUT_RETURNCODE:
            logging.warning("[STOREPRINT] A referencia-nyomtató lekérdezése IDŐTÚLLÉPÉSSEL zárult (60s) - "
                            "a becsomagolt HP driverrel folytatjuk.")
        driver_name = (res.stdout or '').strip() if res else ''
        logging.info(f"[STOREPRINT] 3/6 kész ({time.monotonic() - t0:.1f}s): "
                     f"{'driver=' + driver_name if driver_name else 'nincs referencia-nyomtató ezen a gépen'}")
        if driver_name:
            self.emit('task_progress', {'task': 'store_print', 'log': f'✅ Meglévő HP driver újrahasznosítva: {driver_name}'})
            return driver_name, None

        # ITT IS ~621 MB LEHET: a becsomagolt HP driver a stresstools.zip-ben van. Haladás
        # nélkül ez a lépés is néma percekben telik - lásd a 4) lépés indoklását.
        self.emit('task_progress', {'task': 'store_print', 'log': '📦 HP driver keresése a becsomagolt fájlok között (szükség esetén letöltés)...'})
        logging.info("[STOREPRINT] 4/6 - stresstools ellenőrzése/letöltése (HP driver miatt)...")
        t0 = time.monotonic()
        stress_dir = self._download_stresstools(
            progress=self._report_progress_cb('store_print')
            if hasattr(self, '_report_progress_cb') else None, keys=['hpdriver'])
        logging.info(f"[STOREPRINT] 4/6 kész: mappa={stress_dir!r} ({time.monotonic() - t0:.1f}s)")
        inf_path = self._find_hp_driver_inf(stress_dir) if stress_dir else None
        logging.info(f"[STOREPRINT] Becsomagolt HP driver INF: {inf_path or 'NEM TALÁLHATÓ'}")
        if not inf_path:
            raise Exception(
                f"Nincs meg a becsomagolt HP LaserJet 1320 driver (HPDriver mappa) a "
                f"stresstools.zip-ben, és ezen a gépen sincs máshonnan telepítve. Egyszer, "
                f"ezen a gépen, kézzel kell hozzáadni a nyomtatót (Nyomtatók és szkennerek "
                f"-> Nyomtató hozzáadása -> IP-cím: {STORE_PRINTER_IP}) - utána a program "
                f"már felismeri és újra tudja használni."
            )

        self.emit('task_progress', {'task': 'store_print', 'log': '⬇️ HP driver telepítése a driver store-ba (pnputil)...'})
        logging.info(f"[STOREPRINT] HP driver stageelése: {inf_path}")
        stage_res = self._run(['pnputil', '/add-driver', inf_path, '/install'], timeout=120)
        # A pnputil kilépési kódja NEM megbízható sikerjelzés: élesben tesztelve, ha a
        # driver már staged, "Driver package added successfully. (Already exists in the
        # system)" szöveggel tér vissza, miközben a kilépési kódja 5 (nem 0!) - a szöveges
        # kimenetet kell nézni, nem a returncode-ot.
        stage_out = (stage_res.stdout or '') if stage_res else ''
        if not stage_res or 'successfully' not in stage_out.lower():
            err_detail = (stage_res.stderr or stage_res.stdout or 'ismeretlen hiba') if stage_res else 'ismeretlen hiba'
            raise Exception(f"A HP driver telepítése (pnputil /add-driver) sikertelen: {err_detail}")

        # A "Published Name:  oemXX.inf" sor kell ahhoz, hogy a hívó nyomtatás után
        # pontosan EZT a stageelt csomagot tudja visszavonni (pnputil /delete-driver) -
        # az oemXX szám gépenként/futásonként más lehet, nem lehet előre feltételezni.
        published_match = re.search(r'Published Name\s*:\s*(oem\d+\.inf)', stage_out, re.IGNORECASE)
        staged_published_name = published_match.group(1) if published_match else None

        install_ps = f"Add-PrinterDriver -Name '{_ps_quote(STORE_PRINTER_HP_DRIVER_NAME)}' -ErrorAction Stop"
        ires = self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', install_ps], encoding='utf-8', timeout=60)
        if ires and ires.returncode == 0:
            self.emit('task_progress', {'task': 'store_print', 'log': f'✅ HP driver telepítve: {STORE_PRINTER_HP_DRIVER_NAME}'})
            return STORE_PRINTER_HP_DRIVER_NAME, staged_published_name

        err_detail = (ires.stderr or ires.stdout or 'ismeretlen hiba') if ires else 'ismeretlen hiba'
        raise Exception(
            f"A HP driver a pnputil stageelés után sem regisztrálható nyomtató-driverként: "
            f"{err_detail}\nEgyszer, ezen a gépen, kézzel kell hozzáadni a nyomtatót "
            f"(Nyomtatók és szkennerek -> Nyomtató hozzáadása -> IP-cím: {STORE_PRINTER_IP}) "
            f"- utána a program már felismeri és újra tudja használni."
        )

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
        """Megkeresi a SumatraPDF.exe-t a stresstools.zip kicsomagolt mappájában - a néma
        (dialógus nélküli) PDF-nyomtatáshoz kell (print_via_store_printer). Ugyanabba a
        ZIP-be kerül, mint a stabilitás-teszt eszközök, hogy ne kelljen külön letöltési
        logika/URL egy apró segédprogramért."""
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

    def print_via_store_printer(self):
        """A legutóbb generált Rendszer Riport kinyomtatása a Microstore bolti hálózati
        nyomtatójára, egyetlen kattintással. Ha a nyomtató még nincs felvéve a Windows
        nyomtatói közé, felveszi - a driver kiválasztását lásd _resolve_store_printer_driver
        (terepen bizonyítva: NEM garantált, hogy a HP LaserJet 1320 drivere - vagy akár
        maga a referencia nyomtató - jelen van azon a gépen, ahol ez fut, ezért ott több,
        egyre általánosabb lehetőséget próbálunk sorban, nem csak egyet). A nyomtatás maga
        headless Edge-dzsel PDF-be alakítja a riportot (ugyanaz a motor, ami a report
        egy-oldalas zoom-alapú tördelését is renderelte - a nyomtatott PDF pontosan azt
        adja, amit böngészőben látni), majd a SumatraPDF-fel (stresstools.zip) néma
        nyomtatással a nyomtatóra küldi."""
        logging.info("[API] print_via_store_printer()")
        report_path = self._last_report_path
        if not report_path or not os.path.exists(report_path):
            self.emit('toast', {'message': '⚠️ Nincs elérhető generált riport - előbb generáld le a Rendszer Riportot!', 'type': 'warning'})
            return

        def worker():
            self.emit('task_start', {'task': 'store_print', 'title': 'Nyomtatás a Bolti Nyomtatóra'})
            self.emit('task_progress', {'task': 'store_print', 'log': f'📡 Nyomtató keresése a hálózaton ({STORE_PRINTER_IP})...', 'indeterminate': True})

            # 1) Elérhető-e egyáltalán a nyomtató a hálózaton? A nyers nyomtatási (JetDirect,
            # 9100/tcp) porthoz csatlakozunk - ez megbízhatóbb jel, mint egy ICMP ping, mert
            # sok nyomtató blokkolja/nem válaszol pingre, de a nyomtatási portot figyeli.
            reachable = False
            logging.info(f"[STOREPRINT] 1/6 - elérhetőség vizsgálata: TCP {STORE_PRINTER_IP}:9100 (3s)...")
            t0 = time.monotonic()
            try:
                with socket.create_connection((STORE_PRINTER_IP, 9100), timeout=3):
                    reachable = True
            except OSError as e:
                reachable = False
                logging.warning(f"[STOREPRINT] A nyomtató nem válaszol a 9100-as porton: {e}")
            logging.info(f"[STOREPRINT] 1/6 kész: elérhető={reachable} ({time.monotonic() - t0:.1f}s)")
            if not reachable:
                raise Exception(f"A bolti nyomtató ({STORE_PRINTER_IP}) nem érhető el a hálózaton - lehet, hogy nem a bolt hálózatán vagy, vagy a nyomtató ki van kapcsolva.")

            # 1/b) HTML -> PDF a nyomtató felvétele ELŐTT (2026-11-28): ha ez bukik, ne
            # menjen el 2 perc a nyomtató felvételére és levételére (terep, Build 441).
            pdf_path = os.path.splitext(report_path)[0] + '_print.pdf'
            pages = self._report_pdf_one_page(report_path, pdf_path)
            if pages is None:
                logging.warning("[STOREPRINT] A riport PDF oldalszáma nem állapítható meg - nyomtatás ellenőrzés nélkül.")

            # 2) Már fel van-e véve Windows nyomtatóként ehhez az IP-hez?
            find_ps = (
                f"$port = Get-PrinterPort | Where-Object {{ $_.PrinterHostAddress -eq '{STORE_PRINTER_IP}' }} | Select-Object -First 1; "
                "if ($port) { $p = Get-Printer | Where-Object { $_.PortName -eq $port.Name } | Select-Object -First 1; if ($p) { Write-Output $p.Name } }"
            )
            # IDŐKORLÁT KELL: a `Get-Printer` a nyomtatósorra (spooler) támaszkodik, és ha az
            # elakadt vagy egy másik hálózati nyomtató nem válaszol, PERCEKIG lóghat.
            # Timeout nélkül ilyenkor a képernyőn örökké a "Nyomtató keresése a hálózaton"
            # felirat áll - terepen pontosan ezt jelentették ("5 perce megy a csúszka").
            # A _run az időtúllépést CMD_TIMEOUT_RETURNCODE-dal adja vissza, nem dob.
            self.emit('task_progress', {'task': 'store_print', 'log': '🔎 Windows nyomtatók átvizsgálása (van-e már felvéve ehhez az IP-hez)...'})
            logging.info("[STOREPRINT] 2/6 - meglévő Windows-nyomtató keresése ehhez az IP-hez (max 60s)...")
            t0 = time.monotonic()
            res = self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', find_ps],
                            encoding='utf-8', timeout=60)
            if getattr(res, 'returncode', 0) == CMD_TIMEOUT_RETURNCODE:
                # Nem végzetes: ilyenkor úgy megyünk tovább, mintha nem lenne felvéve -
                # de KI KELL MONDANI, mert innentől mi vesszük fel a nyomtatót.
                logging.warning("[STOREPRINT] A nyomtató-lista lekérdezése IDŐTÚLLÉPÉSSEL zárult (60s) - "
                                "valószínűleg akadozik a nyomtatósor (spooler). Úgy folytatjuk, mintha "
                                "nem lenne felvéve.")
                self.emit('task_progress', {'task': 'store_print', 'log': '⚠️ A Windows nyomtató-listája nem válaszolt 60 mp alatt (akadozó nyomtatósor) - felvesszük a nyomtatót magunk.'})
            existing_name = (res.stdout or '').strip() if res else ''
            logging.info(f"[STOREPRINT] 2/6 kész ({time.monotonic() - t0:.1f}s): "
                         f"{'megvan: ' + existing_name if existing_name else 'nincs felvéve ehhez az IP-hez'}")

            # we_added_printer/staged_driver_published_name: mit hoztunk létre MI EBBEN a
            # futásban, hogy a végén pontosan azt (és csakis azt) takarítsuk el - lásd a
            # "ne maradjon rajta az ügyfél gépén a bolti nyomtató/driver" elvárást lentebb.
            # Ha a nyomtató már eleve ott volt (pl. a bolt saját, állandó gépén), ahhoz
            # NEM nyúlunk hozzá utólag sem.
            we_added_printer = False
            staged_driver_published_name = None
            printer_name = existing_name or None

            # A takarítást (5. lépés) `finally`-ben végezzük, NEM csak a sikeres út végén -
            # terepen bizonyítva: ha a nyomtató/driver hozzáadása után VALAMI MÁS lépés
            # (pl. a PDF-generálás) hasal el, az a régi kód mellett félig hozzáadott
            # állapotban hagyta a gépet (nyomtató+port megvan, de a program hibával leáll)
            # - ez nemcsak az "ügyfél gépén ne maradjon nyoma" elvárást sérti, hanem egy
            # következő próbálkozást is elront (lásd: "Add-PrinterPort: The specified port
            # already exists" - a leftover port miatt). A `finally` biztosítja, hogy amit MI
            # adtunk hozzá, az sikeres ÉS sikertelen kilépéskor is eltakarodjon.
            try:
                if existing_name:
                    self.emit('task_progress', {'task': 'store_print', 'log': f'✅ A nyomtató már fel van véve: {printer_name}'})
                else:
                    self.emit('task_progress', {'task': 'store_print', 'log': '➕ A nyomtató még nincs felvéve - driver előkészítése...'})
                    driver_name, staged_driver_published_name = self._resolve_store_printer_driver()

                    # A porthoz ÉS a nyomtató nevéhez is külön, idempotens ellenőrzés kell:
                    # terepen bizonyítva, hogy a port és a nyomtató objektum egymástól
                    # függetlenül is szinkronon kívülre kerülhet (egy korábbi, félbeszakadt
                    # próbálkozásból a port megmaradt, miközben a nyomtató objektum már nem
                    # volt megtalálható a fenti existing_name lekérdezéssel) - egy sima,
                    # feltétel nélküli `Add-PrinterPort`/`Add-Printer -ErrorAction Stop`
                    # ilyenkor rögtön elhasalna ("already exists"), mielőtt egyáltalán
                    # esélyt kapna az egyébként ártalmatlan újrahasznosításra.
                    add_ps = (
                        f"if (-not (Get-PrinterPort -Name '{_ps_quote(STORE_PRINTER_PORT_NAME)}' -ErrorAction SilentlyContinue)) "
                        f"{{ Add-PrinterPort -Name '{_ps_quote(STORE_PRINTER_PORT_NAME)}' -PrinterHostAddress '{STORE_PRINTER_IP}' -ErrorAction Stop }}; "
                        f"if (-not (Get-Printer -Name '{_ps_quote(STORE_PRINTER_NAME)}' -ErrorAction SilentlyContinue)) "
                        f"{{ Add-Printer -Name '{_ps_quote(STORE_PRINTER_NAME)}' -DriverName '{_ps_quote(driver_name)}' -PortName '{_ps_quote(STORE_PRINTER_PORT_NAME)}' -ErrorAction Stop }}"
                    )
                    # Időkorlát: az `Add-PrinterPort`/`Add-Printer` is a nyomtatósoron megy
                    # keresztül, és egy nem válaszoló hálózati porton percekig lóghat.
                    logging.info(f"[STOREPRINT] 6/6 - nyomtató felvétele: név='{STORE_PRINTER_NAME}', "
                                 f"port={STORE_PRINTER_PORT_NAME} -> {STORE_PRINTER_IP}, driver='{driver_name}' (max 120s)...")
                    t0 = time.monotonic()
                    ares = self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', add_ps],
                                     encoding='utf-8', timeout=120)
                    rc = getattr(ares, 'returncode', None)
                    logging.info(f"[STOREPRINT] 6/6 kész ({time.monotonic() - t0:.1f}s): rc={rc}")
                    if rc == CMD_TIMEOUT_RETURNCODE:
                        raise Exception("A nyomtató felvétele 2 perc alatt sem fejeződött be (akadozó nyomtatósor). "
                                        "Indítsd újra a Nyomtatásisor-kezelő (Spooler) szolgáltatást, majd próbáld újra.")
                    if not ares or rc != 0:
                        err_detail = (ares.stderr or ares.stdout or 'ismeretlen hiba') if ares else 'ismeretlen hiba'
                        logging.error(f"[STOREPRINT] A nyomtató felvétele NEM sikerült (rc={rc}): {err_detail[:400]}")
                        raise Exception(f"Nem sikerült felvenni a nyomtatót: {err_detail}")
                    printer_name = STORE_PRINTER_NAME
                    we_added_printer = True
                    self.emit('task_progress', {'task': 'store_print', 'log': f'✅ Nyomtató felvéve: {printer_name}'})

                # 4) PDF -> néma nyomtatás a bolti nyomtatóra.
                # A SumatraPDF a stresstools.zip-ben van, amit itt SZÜKSÉG ESETÉN LETÖLTÜNK -
                # ~621 MB. Egy frissen újratelepített gépen ez mindig hiányzik, és a letöltés
                # korábban NÉMÁN futott: a képernyőn a "Nyomtatás küldése..." felirat állt
                # percekig, a technikus pedig joggal hitte, hogy a program lefagyott
                # (terepen két gépen pontosan ezt jelentették). Ezért haladás-visszajelzés.
                self.emit('task_progress', {'task': 'store_print', 'log': '📤 Nyomtatási eszköz (SumatraPDF) ellenőrzése...'})
                logging.info("[STOREPRINT] 5/6 - stresstools ellenőrzése/letöltése (SumatraPDF miatt)...")
                t0 = time.monotonic()
                stress_dir = self._download_stresstools(
                    progress=self._report_progress_cb('store_print')
                    if hasattr(self, '_report_progress_cb') else None, keys=['sumatrapdf'])
                logging.info(f"[STOREPRINT] 5/6 kész: mappa={stress_dir!r} ({time.monotonic() - t0:.1f}s)")
                sumatra = self._find_sumatra_exe(stress_dir) if stress_dir else None
                logging.info(f"[STOREPRINT] SumatraPDF: {sumatra or 'NEM TALÁLHATÓ'}")
                if not sumatra:
                    raise Exception("A SumatraPDF nem található (a stresstools.zip-ben kell lennie) - néma nyomtatás nem lehetséges.")

                # A NYOMTATÓ NEVÉT ELLENŐRIZZÜK, MIELŐTT ODAADJUK A SUMATRÁNAK.
                # Terepen bizonyítva (2026-08-07): a PowerShell OEM-kódlapos kimenete miatt
                # a név 'Microstore Bolti Nyomtat�'-ként érkezett vissza, a SumatraPDF
                # ezzel nem talált nyomtatót, 1-es kóddal kilépett - a program viszont
                # "✅ Kinyomtatva"-t jelentett, és a technikus csak a nyomtatónál vette észre,
                # hogy nem jött ki papír. A kódolást a _run azóta kikényszeríti
                # (common.ps_force_utf8), ez a nadrágszíj öv mellé: ha egy nevet valaha
                # mégis sérülten kapnánk, LÁTHATÓ hiba legyen, ne néma nem-nyomtatás.
                if '�' in (printer_name or ''):
                    raise Exception(
                        f"A nyomtató neve sérülten érkezett a rendszerből ({printer_name!r}) - "
                        f"így nem lehet rá nyomtatni. Ez program-hiba, kérlek küldd el a debug logot.")

                res_print = self._run([sumatra, '-print-to', printer_name, '-silent',
                                       '-exit-on-print', pdf_path], timeout=60)
                # A SUMATRA VISSZATÉRÉSI KÓDJÁT KÖTELEZŐ NÉZNI: 0 = elküldve a sorba,
                # bármi más = nem nyomtatott (leggyakrabban "nincs ilyen nevű nyomtató").
                # Enélkül a lépés MINDIG sikert jelentett, akkor is, amikor egy lapot sem
                # nyomtatott - ez a projekt legrosszabb hibaosztálya (néma hamis siker).
                if not res_print or res_print.returncode != 0:
                    rc = res_print.returncode if res_print else 'nincs eredmény'
                    detail = ((res_print.stderr or res_print.stdout or '') if res_print else '').strip()
                    logging.error(f"[STOREPRINT] A SumatraPDF nem nyomtatott (kód={rc}): {detail[:600]}")
                    self._log_available_printers()
                    raise Exception(
                        f"A nyomtatási parancs hibával tért vissza (SumatraPDF kód: {rc}) - "
                        f"a nyomtató valószínűleg nem érhető el ezen a néven: '{printer_name}'. "
                        f"A PDF itt maradt, kézzel is kinyomtatható: {pdf_path}")
                logging.info(f"[STOREPRINT] A nyomtatási feladat elküldve a sorba: {printer_name}")
                try: os.remove(pdf_path)
                except Exception as e: logging.debug(f"[STOREPRINT] Ideiglenes PDF törlése sikertelen: {e}")

                self.emit('task_progress', {'task': 'store_print', 'log': f'✅ Kinyomtatva: {printer_name}'})
                self.emit('task_complete', {'task': 'store_print', 'status': f'✅ Riport kinyomtatva a bolti nyomtatóra ({printer_name})!'})
            finally:
                # 5) Takarítás: az ügyfél gépén ne maradjon rajta a mi bolti nyomtatónk/
                # driverünk - csak azt távolítjuk el, amit MI adtunk hozzá ebben a futásban
                # (we_added_printer/staged_driver_published_name), a bolt saját, állandó
                # gépén már eleve ott lévő nyomtatóhoz/driverhez nem nyúlunk. Egy esetleges
                # takarítási hiba nem írja felül/nyeli el a fenti try-ban ténylegesen
                # történteket (sikert vagy hibát) - csak figyelmeztetésként logolva.
                if we_added_printer:
                    try:
                        self._cleanup_store_printer(printer_name, staged_driver_published_name)
                    except Exception as cleanup_err:
                        logging.warning(f"[STORE_PRINT] Takarítási hiba: {cleanup_err}")
                        self.emit('task_progress', {'task': 'store_print', 'log': f'⚠️ A bolti nyomtató eltávolítása ezen a gépen nem sikerült: {cleanup_err}'})

        self._safe_thread('store_print', worker)
