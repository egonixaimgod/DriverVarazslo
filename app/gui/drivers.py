"""DriverVarázsló GUI - Driverek kezelése nézet: listázás (online/offline) és törlés
(a közös listázó/parzoló/törlő logika: app/drivers_core.py)."""

# === AUTO-IMPORTS ===
import os
import threading
import time
import logging
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from app import backup_core
from app import drivers_core
from app import win32
from app.common import spawn_failed
from app.wu_core import export_drivers_backup
# === /AUTO-IMPORTS ===

# Ennyi egymás utáni beragadt törlés után szólunk, hogy az egész eszközkezelő áll (csomagonként
# DELETE_DRIVER_TIMEOUT mp megy el). A törlés ettől NEM áll le (CLAUDE.md 1. elv).
STALL_ADVICE_AFTER = 3


def _pkg_key(pkgs):
    """Egy csomaglista azonosítója a közös felderítéshez: (published, original) párok."""
    return tuple(sorted(((p.get('published') or '').strip().lower(), (p.get('original') or '').strip().lower())
                        for p in (pkgs or []) if isinstance(p, dict)))


class GuiDriversMixin:
    """Driverek kezelése nézet: listázás (online/offline) és törlés. A DriverToolApi része (összerakás: app/gui/api.py)."""

    def get_printer_driver_infs(self, known_drivers=None, target=None):
        """Melyik listázott csomagok számítanak NYOMTATÓ-drivernek (a lista szűréséhez).

        MIÉRT UGYANAZ A FÜGGVÉNY, AMIT AZ AUTOFIX HASZNÁL (`wu_core._collect_printer_protection`
        + `_is_printer_protected`): ha ez a szűrő saját logikát kapna, a kézi lista és az
        AutoFix védelme előbb-utóbb eltérne, és a technikus itt kitörölne valamit, amit a
        fix megvédett volna. Az OSZTÁLY-alapú egyeztetés önmagában KEVÉS - terepen bizonyított,
        hogy a multifunkciós nyomtatók csomagjai USB/Ports/SYSTEM osztályban szóródnak szét
        (`mvusbews.inf`, `hppscnd.inf`, `hpbuio70l.inf`), ezért kell a jelenlévő nyomtatási
        komponensek tényleges INF-jei + a gyártó-kulcsszavak is.

        `known_drivers`: a felület MÁR BETÖLTÖTT listája - ugyanaz a fogás, mint az AutoFix
        törlés-előnézeténél: egy friss `dism /Get-Drivers` 15-50 mp, és a felületnek pont
        ugyanaz az adat már a kezében van.

        A FELISMERÉS MAGÁRÓL A CSOMAGRÓL DÖNT, NEM ARRÓL, HOGY BE VAN-E DUGVA A NYOMTATÓ
        (2026-09-17, explicit user decision). A szervizben lévő laptop mellett soha nincs
        ott az ügyfél nyomtatója, tehát a "melyik INF-et használja egy jelenlévő nyomtató"
        jel alapesetben hiányzik - erre építeni azt jelentené, hogy a technikus kitörli a
        behozott gép nyomtató-driverét CSAK AZÉRT, mert a nyomtató otthon maradt.
        `wu_core.identify_printer_packages` ezért az INF-ből dolgozik (osztály, kulcsszó,
        azonos fizikai eszköz) - a részletes indoklás és a mért számok ott.

        MIÉRT NEM A `_is_printer_protected` FUT ITT (ami a fix törlés-védelme): annak van
        egy negyedik ága is, a puszta GYÁRTÓNÉV-egyezés, és a gépen mérve abból 70 SAMSUNG
        TELEFON-driver esett a "nyomtató" halmazba (ADB, modem, COM-port, hálókártya) -
        csak mert van egy Samsung nyomtató is a gépen. A TÖRLÉSNÉL ez a túlvédés indokolt
        és marad (egy elvesztett nyomtató-driver a nyomtató nélkül nem telepíthető vissza),
        a LISTÁBAN viszont nem véd semmit, csak elveszi a technikustól a látványt.

        `target`: a lista lemeze (2026-12-28). Másik Windows listájánál ANNAK az INF-jeiből
        döntünk: az `oemNN.inf` szám ott más drivert jelent, mint a futó gépen."""
        target = target or self.target_os_path
        logging.info(f"[API] get_printer_driver_infs({len(known_drivers or [])} csomag, cél: {target or 'élő rendszer'})")
        try:
            from app.wu_core import collect_printer_packages
            drivers = known_drivers or []
            if not drivers:
                logging.info("[PRINTER-FILTER] Nincs betöltött driver-lista, nincs mit szűrni.")
                return {'published': [], 'count': 0}
            # UGYANAZ AZ EGY FÜGGVÉNY, amit az AutoFix törlés-védelme is hív - így a két
            # képernyő szerkezetileg nem mondhat mást ugyanarról a csomagról.
            found = collect_printer_packages(self._run, drivers, target)
            hits = [d for d in drivers if (d.get('published') or '').lower() in found]
            logging.info(f"[PRINTER-FILTER] {len(hits)} nyomtató-driver a(z) {len(drivers)} "
                         f"csomagból elrejtve.")
            logging.debug(f"[PRINTER-FILTER] Tételek: "
                          f"{[d.get('original') or d.get('published') for d in hits]}")
            return {'published': [d.get('published', '') for d in hits], 'count': len(hits)}
        except Exception as e:
            # Fail-safe: hiba esetén NEM rejtünk el semmit. Egy néma szűrő, ami többet rejt
            # el a kelleténél, rosszabb, mint a szűretlen lista.
            logging.warning(f"[PRINTER-FILTER] A nyomtató-driverek felderítése sikertelen: {e}")
            return {'published': [], 'count': 0, 'error': str(e)}

    def get_driver_usage(self, known_drivers=None, target=None):
        """MELYIK CSOMAGOT HASZNÁLJA MOST A GÉP - a Driverek nézet csoportosításához.

        MIÉRT (explicit user decision, 2026-09-17): a technikus eddig VAKON törölt. A
        terepi eset, amiből ez lett: egy távoli asztali program ("ninja...") drivere
        ment el, és ezzel a távoli elérés is - a listából semmi nem árulta el, hogy azt
        a drivert a gép épp használja.

        UGYANAZT A MAGOT hívja, amit az 1 kattintásos fix törlési előnézete
        (`app/driverusage_core.py`) - ez a lényeg benne. Ha a két képernyő külön logikán
        futna, a technikus itt kitörölne valamit, amit ott védettnek látott.

        EZ NEM SZŰRŐ: semmit nem rejt el és nem tilt le, csak besorol és megindokol
        (lásd a CLAUDE.md "MINDEN DRIVERT LEHESSEN TÖRÖLNI" szabályát). A törlés
        változatlanul mindenre megy, amit a technikus kipipál.

        OFFLINE MÓDBAN NEM FUT: a futó gép eszközei és szolgáltatásai semmit nem
        mondanak egy MÁSIK lemezen lévő Windows csomagjairól - az ottani állapotot ide
        kiírni néma hazugság lenne. Ilyenkor 'unknown' marad minden sor.
        `target`: a lista lemeze (a GUI Driverek nézete küldi; None = a CLI globális célja)."""
        logging.info(f"[API] get_driver_usage({len(known_drivers or [])} csomag, cél: {target!r})")
        target = target or self.target_os_path
        if target:
            logging.info("[USAGE] Offline mód - a használat-felderítés kihagyva "
                         f"(célpont: {target}).")
            return {'usage': {}, 'counts': {}, 'offline': True}
        boot_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='bootinfo')
        boot_future = boot_pool.submit(self._boot_driver_info)
        try:
            from app import driverusage_core as duc
            # A csomaglistát a felülettől vesszük át, ha már betöltötte: a dism
            # önmagában 15-77 mp, és pontosan ugyanazt adná, ami a képernyőn van
            # (ugyanaz a fogás, mint a törlési előnézetnél).
            pkgs = [d for d in (known_drivers or []) if isinstance(d, dict) and d.get('published')]
            ctx = self._shared_usage_context(pkgs or None)
            usage = ctx['usage'] if ctx else {}
            counts = duc.summarize_counts(usage)
            if not usage:
                # Megkülönböztetjük az "elbukott felderítést" a "minden használatlan"
                # eredménytől: az előbbi alapján TILOS törlési döntést hozni.
                logging.warning("[USAGE] A felderítés nem adott eredményt - a felület "
                                "'ismeretlen' állapotot mutat, nem 'nem használt'-at.")
                return {'usage': {}, 'counts': {}, 'error': 'A használat-felderítés nem futott le.',
                        'boot': boot_future.result()}
            out = {'usage': usage, 'counts': counts, 'boot': boot_future.result()}
            out.update(self._build_machine_map(ctx, pkgs))
            return out
        except Exception as e:
            logging.warning(f"[USAGE] A használat-felderítés sikertelen: {e}", exc_info=True)
            return {'usage': {}, 'counts': {}, 'error': str(e), 'boot': boot_future.result()}
        finally:
            boot_pool.shutdown(wait=False)

    def _boot_driver_info(self):
        """A rendszerlemez vezérlőjének fajtája (RAID/VMD vagy NVMe/AHCI), és a láncán lévő
        third-party csomagok döntése a Driverek nézetnek (explicit user decision, 2026-11-04:
        *„a driverkezelőben is írja ki … ha intel raid … ha pedig ahci-s … nyugodtan
        törölhető”*). UGYANAZ a döntés, amit az 1 kattintásos fix törlése használ
        (`wu_core._collect_boot_path_protection`). EZ NEM SZŰRŐ: a kézi törlés továbbra is
        mindent töröl, amit a technikus kipipál (1. elv) - csak kimondjuk a kockázatot."""
        from app.wu_core import BOOT_MODE_TEXT
        try:
            _infs, chain, detected = self._shared_boot_protection()
        except Exception as e:
            logging.warning(f"[BOOT-PROTECT] A Driverek nézet boot-felderítése elbukott: {e}", exc_info=True)
            return None
        if not detected or not chain:
            return {'detected': False, 'mode': None, 'packages': {},
                    'text': 'A rendszerlemez vezérlője nem azonosítható - a tároló-driverek törlése kockázatos lehet.'}
        mode = chain[0].get('Mode') or 'unknown'
        packages = {os.path.basename(c.get('Inf') or '').lower(): dict(c['Verdict'])
                    for c in chain if c.get('Verdict')}
        return {'detected': True, 'mode': mode, 'text': BOOT_MODE_TEXT[mode], 'packages': packages}

    def _build_machine_map(self, ctx, pkgs):
        """A GÉP FELÉPÍTÉSE: alkatrészek és a hozzájuk tartozó driverek
        (`app/machinemap_core.py`). UGYANABBÓL az eszközfából és INF-tényekből dolgozik,
        amiből a használat-besorolás készült - egy felderítés, két nézet.

        A térkép hibája SOHA nem viheti el a használat-besorolást: ha itt valami elszáll,
        a táblázat a régi (használat szerinti) csoportosítással működik tovább, és a
        felület kimondja, hogy a térkép nem készült el."""
        # A közös felderítésen (`_shared_usage_context`) a térkép is egyszer készül csomaglistánként.
        mm_cache = (ctx or {}).setdefault('_mm', {}) if isinstance(ctx, dict) else {}
        mm_key = _pkg_key(pkgs)
        if mm_key in mm_cache:
            logging.info("[MACHINEMAP] A gép-térkép a közös felderítésből (már elkészült ugyanerre a csomaglistára).")
            return mm_cache[mm_key]
        out = self._build_machine_map_uncached(ctx, pkgs)
        if out.get('machine') is not None:
            mm_cache[mm_key] = out
        return out

    # A Driverek nézet és a fix ablaka (törlési előnézet) UGYANAZT a felderítést kéri, szinte
    # ugyanabban a pillanatban (2026-12-16, explicit user decision: „a fix ablaka ne számoljon
    # kétszer”; terep, Dell Latitude 7490: a két hívás egymás mellett percekig számolt). Ezért a
    # második hívó megvárja az elsőt, és SHARED_SCAN_TTL mp-ig annak eredményét kapja - de csak
    # ugyanarra a csomaglistára, és csak amíg a DriverStore nem változott (`driver_store_gen`).
    # Bukott felderítést (None) nem őrzünk meg. A fix lábai külön folyamatok: mindig frissek.
    SHARED_SCAN_TTL = 120

    def _shared_scan(self, name, key, compute):
        locks = self.__dict__.setdefault('_shared_scan_locks', {})
        lock = locks.setdefault(name, threading.Lock())
        with lock:
            hit = self.__dict__.setdefault('_shared_scan_vals', {}).get(name)
            if hit and hit[0] == key and time.monotonic() - hit[1] < self.SHARED_SCAN_TTL:
                logging.info(f"[SHARED-SCAN] {name}: a {time.monotonic() - hit[1]:.0f} mp-es közös "
                             f"felderítés eredménye (nem számolunk újra).")
                return hit[2]
            val = compute()
            if val is not None:
                self._shared_scan_vals[name] = (key, time.monotonic(), val)
            return val

    def _shared_usage_context(self, pkgs):
        from app import driverusage_core as duc
        key = (self.driver_store_gen(), _pkg_key(pkgs))
        return self._shared_scan('usage', key, lambda: duc.collect_usage_context(self._run, pkgs))

    def _shared_boot_protection(self):
        from app.wu_core import _collect_boot_path_protection
        return self._shared_scan('boot', (self.driver_store_gen(),),
                                 lambda: _collect_boot_path_protection(self._run))

    def _build_machine_map_uncached(self, ctx, pkgs):
        nodes = (ctx or {}).get('raw', {}).get('nodes')
        if not nodes:
            logging.warning("[MACHINEMAP] Nincs eszközfa (a használat-felderítés a "
                            "PowerShell-tartalékon futott) - a gép-térkép kimarad.")
            return {'machine': None, 'machine_error': 'Az eszközfa nem olvasható, a gép felépítése nem rajzolható ki.'}
        try:
            from app import machinemap_core as mmc
            from app import win32
            from app.wu_core import identify_printer_packages
            printers = set(identify_printer_packages(pkgs)) if pkgs else set()
            identity = win32.read_hardware_identity()
            role = win32.platform_role()
            mm = mmc.build_machine_map(nodes, pkgs, ctx.get('facts') or {}, ctx.get('usage') or {},
                                       identity, role, printers)
            mmc.log_machine_map(mm)
            return {'machine': mm}
        except Exception as e:
            logging.warning(f"[MACHINEMAP] A gép-térkép nem készült el: {e}", exc_info=True)
            return {'machine': None, 'machine_error': f'A gép felépítése nem rajzolható ki: {e}'}

    # ================================================================
    # DRIVER LISTING
    # ================================================================
    def load_drivers(self, target=None):
        # CSAK THIRD-PARTY (2026-10-13, explicit user decision: *"nem akarom véletlenül
        # kitörölni az összes drivert a gépről"*). Az "összes driver" mód (a Windows saját
        # csomagjai, a nem-oem csomagok force-törlése) a GUI-ból 2026-09-18-án, a CLI-ből és
        # innen a backendből 2026-10-13-án kikerült - ne éleszd újra.
        # SORSZÁM + CÉLLEMEZ (2026-10-12, terepi napló, Build 372): az induláskori C:-lista
        # (8 mp) a D:-re váltás UTÁN ért be, és "OFFLINE MÓD (D:\)" alatt jelent meg; a
        # technikus abból törölt a D:\ képen - egy másik Windowsban ugyanaz az oemNN.inf
        # egészen más driver. Csak a LEGUTÓBBI betöltés eredménye mehet ki, és csak akkor,
        # ha a céllemez azóta nem változott.
        # A CÉL A NÉZETÉ (2026-11-05, explicit user decision: a felső „Másik lemez” sáv
        # megszűnt): a GUI Driverek nézete minden kéréssel elküldi, melyik Windows listáját
        # kéri (`target`, None = ez a gép). A CLI nem küld semmit, ott a globális cél dönt.
        self._drv_load_gen = getattr(self, '_drv_load_gen', 0) + 1
        gen, target = self._drv_load_gen, (target or self.target_os_path or None)
        logging.info(f"[API] load_drivers() - #{gen}, cél: {target or 'élő rendszer'}")
        def worker():
            self.emit('drivers_loading', {'target': target or ''})
            start = time.monotonic()
            # A lekérdezés ELŐTT olvasva: ha közben módosul a DriverStore, a lista elavultnak számít.
            store_gen = self.driver_store_gen()
            # A DISM felismert hibái ide gyűlnek. MIÉRT KELL (2026-09-07, terepi naplóból):
            # egy foglalt DISM ("another DISM operation") üres listát ad, amit a felület
            # eddig ugyanúgy `0 driver`-ként mutatott, mint a "tényleg nincs csomag" esetet.
            # A kettő gyökeresen mást jelent a technikusnak, ezért a hibát ki kell mondani.
            problems = []
            def _stale():
                # Minden lemezváltás új betöltést indít, tehát a sorszám elég.
                if gen == self._drv_load_gen:
                    return False
                logging.warning(f"[DRIVERS] A #{gen} betöltés ({target or 'élő rendszer'}) ELAVULT "
                                f"(azóta: #{self._drv_load_gen}) - az eredménye nem jelenik meg.")
                return True
            try:
                if target:
                    logging.info(f"[DRIVERS] Offline mód: {target}")
                    drivers = self._get_offline_drivers(problems, target)
                else:
                    logging.info("[DRIVERS] Third-party driverek lekérdezés")
                    drivers = self._get_third_party_drivers(problems)
                elapsed = time.monotonic() - start
                logging.info(f"[DRIVERS] Betöltve: {len(drivers)} driver ({elapsed:.1f}s)")
                if _stale():
                    return
                payload = {'drivers': drivers, 'elapsed': round(elapsed, 1), 'target': target or '',
                           'store_gen': store_gen}
                if problems and not drivers:
                    payload['error'] = (f"A driver-lista lekérdezése nem sikerült: {problems[0]}. "
                                        f"Ez NEM azt jelenti, hogy nincs driver a gépen - "
                                        f"próbáld újra a Frissítés gombbal.")
                self.emit('drivers_loaded', payload)
            except Exception as e:
                logging.error(f"[DRIVERS] Betöltési hiba: {e}")
                logging.error(traceback.format_exc())
                if not _stale():
                    self.emit('drivers_loaded', {'drivers': [], 'elapsed': 0, 'error': str(e),
                                                 'target': target or ''})
        threading.Thread(target=worker, daemon=True, name=f"drivers-load-{gen}").start()

    def _get_third_party_drivers(self, problems=None):
        """A third-party csomagok listája - RÖVID ÉLETŰ GYORSÍTÓTÁRRAL.

        `problems`: opcionális lista a DISM felismert hibájához (lásd drivers_core).

        MIÉRT (terepi mérés, 2026-08-31, ThinkPad T14 Gen 1): egy AutoFix lánc **19-szer**
        futtatta a `dism /Get-Drivers`-t, hívásonként átlag **90 másodpercig** - összesen
        **28 perc**, a teljes lánc idejének negyede. A hívás azért ilyen lassú, mert a
        katalógus-telepítések felduzzasztják a DriverStore-t (ezt a CLAUDE.md már méri:
        0,6 mp -> 77 mp), és a lánc több lépése is ugyanazt a listát kéri el egymás után,
        közben változatlan rendszerállapot mellett.

        A GYORSÍTÓTÁR HELYESSÉGE AZON ÁLL, HOGY NEM IDŐALAPÚ: minden DriverStore-módosító
        parancs (`pnputil /add-driver`, `/delete-driver`, `dism /Add-Driver` stb.) MAGÁTÓL
        eldobja a `_run`-ban (lásd `drivers_core.mutates_driver_store`). Ez azért fontos,
        mert a lánc több döntése ELŐTTE/UTÁNA összehasonlításon alapul (pl.
        `verify_failed_installs`): ha egy telepítés utáni lekérdezés régi listát kapna, a
        chain néma hamis eredményt hozna - pontosan az a hibaosztály, amit ez a projekt
        mindenhol üldöz. A rövid TTL csak másodlagos védőháló arra az esetre, ha valami
        rajtunk kívül (Windows Update, egy másik program) írná a DriverStore-t.

        EGYIDEJŰ HÍVÁSOK (2026-12-16): a Driverek nézet betöltése és a fix ablaka a fix indításakor
        másodpercen belül ugyanazt kérte (terep, Dell G15: két DISM 7 mp különbséggel). A zár
        miatt a második megvárja az elsőt, és a fenti gyorsítótárból kapja ugyanazt - egy
        közbeni módosítás a gyorsítótárat eldobja, egy bukott lekérdezés nem kerül bele."""
        with self.__dict__.setdefault('_dv_query_lock', threading.Lock()):
            return self._get_third_party_drivers_once(problems)

    def _get_third_party_drivers_once(self, problems=None):
        now = time.monotonic()
        cached = getattr(self, '_dv_cache', None)
        if cached and (now - cached[0]) < drivers_core.DRIVER_LIST_TTL:
            logging.debug(f"[DRIVERS] A csomaglista a gyorsítótárból ({len(cached[1])} db, "
                          f"{now - cached[0]:.0f} mp-e olvasva) - dism megspórolva.")
            return cached[1]
        logging.debug("[DRIVERS] dism /English /Online /Get-Drivers futtatása...")
        why = []
        drivers = drivers_core.get_third_party_drivers(self._run, why)
        if problems is not None:
            problems.extend(why)
        # A lekérdezés ALATT is történhetett módosítás (a lánc több szálon dolgozik):
        # olyankor nem tesszük el, inkább a következő hívó kérdezze le újra. Egy ELBUKOTT
        # lekérdezést sem: a gyorsítótárból a következő hívó a hibajelzés nélkül kapná az üres listát.
        if why:
            logging.debug("[DRIVERS] A lekérdezés elbukott - nem gyorsítótárazunk.")
        elif getattr(self, '_dv_cache_dirty_at', 0) <= now:
            self._dv_cache = (time.monotonic(), drivers)
        else:
            logging.debug("[DRIVERS] A lekérdezés alatt módosult a DriverStore - nem gyorsítótárazunk.")
        return drivers

    def invalidate_driver_cache(self):
        """A csomaglista-gyorsítótár eldobása. A `_run` hívja minden DriverStore-módosító
        parancs után - lásd `_get_third_party_drivers` docstringjét."""
        if getattr(self, '_dv_cache', None) is not None:
            logging.debug("[DRIVERS] A csomaglista-gyorsítótár eldobva (DriverStore módosult).")
        self._dv_cache = None
        self._dv_cache_dirty_at = time.monotonic()
        # A DriverStore "verziója": a képernyőn lévő lista ehhez méri, elavult-e
        # (lásd `driver_store_gen` és a `ui.html` onTaskComplete-je).
        self._dv_store_gen = getattr(self, '_dv_store_gen', 0) + 1

    def driver_store_gen(self):
        """A DriverStore módosításainak számlálója. A felület egy feladat végén ezzel
        dönti el, hogy a betöltött driver-lista elavult-e (2026-10-15, terepi hiba: a fix
        záró takarítása 38 csomagot törölt, a képernyőn mégis a láb elején betöltött
        106-os lista maradt, a törölt sorok „nem ellenőrizhető (az INF nem olvasható)”
        jelzéssel)."""
        return getattr(self, '_dv_store_gen', 0)

    def _get_offline_drivers(self, problems=None, target=None):
        target = target or self.target_os_path
        logging.debug(f"[DRIVERS] _get_offline_drivers({target})")
        drivers = drivers_core.get_offline_drivers(self._run, target, problems)
        logging.debug(f"[DRIVERS] _get_offline_drivers: {len(drivers)} valid driver")
        return drivers

    # ================================================================
    # DRIVER DELETION
    # ================================================================
    def _backup_before_delete(self, published_names, target=None):
        """A kézi törlés előtti MENTÉS és VISSZAÁLLÍTÁSI PONT (explicit user decision,
        2026-11-04: *„amikor törlök barmi drivert akkor … legyen magarol a driverrol mentes
        is illetve visszaallitasi pontot is csinaljon”*). Az eset: egy ASUS-on a gyanús NVMe
        drivert kell törölni, és ha a gép utána nem indul, egy WinPE-ből vissza kell tudni
        rakni (Mentés és Visszaállítás → Driverek visszaállítása → „Kézi törlés előtt”).

        Élő gépen pontosan a kijelölt csomagok mennek, ugyanazzal a függvénnyel, amivel az 1
        kattintásos fix ment (`export_drivers_backup`). Offline célnál a pnputil nem
        használható, ott a cél-Windows ÖSSZES third-party drivere kerül mentésre (DISM), a
        cél lemezére. A mentés hibája NEM állítja meg a törlést (CLAUDE.md 1. elv: a törlés
        elé nem kerül néma feltétel), de kiírjuk. Visszatérés: a mentés mappája vagy None."""
        def emit(msg):
            self.emit('task_progress', {'task': 'delete', 'log': msg})
        root = backup_core.manual_backup_root(target)
        folder = None
        try:
            emit('💾 Mentés a törlendő driverekről, hogy szükség esetén vissza lehessen rakni őket...')
            if target:
                r = backup_core.backup_drivers(self._run, emit, self._check_cancel, root, target,
                                               'thirdparty', self._si, self._nw)
                folder = r['folder'] if r['status'] in ('ok', 'partial') else None
            else:
                dest = os.path.join(root, datetime.now().strftime('%Y-%m-%d_%H-%M-%S'))
                folders = win32.driver_store_folders(published_names)
                repo = os.path.join(backup_core.windows_dir(), 'System32', 'DriverStore', 'FileRepository')
                need = sum(backup_core.dir_size(os.path.join(repo, f)) for f in folders.values())
                logging.info(f"[DELETE] Mentés a törlés előtt ide: {dest} ({len(published_names)} csomag, "
                             f"kb. {need / 2 ** 20:.0f} MB)")
                ok, mb, _sec = export_drivers_backup(
                    self._run, [{'published': p} for p in published_names], log=emit, guard={},
                    dest=dest, purpose='a Driverek kezelése nézet KÉZI törlése előtt',
                    min_free_gb=need / 2 ** 30 + 0.5)
                if ok:
                    folder = dest
                    if ok < len(published_names):
                        emit(f'   ⚠️ {len(published_names) - ok} csomag mentése nem sikerült (a napló nevesíti).')
                    emit(f'   ✅ {ok}/{len(published_names)} csomag elmentve ({mb} MB): {dest}')
        except Exception as e:
            logging.error(f"[DELETE] A törlés előtti mentés kivétellel elszállt: {e}", exc_info=True)
        if folder:
            # Csak a SIKERES mentés után (2026-12-28): előtte egy bukott mentés is elvitte a legrégebbit.
            backup_core.prune_manual_backups(root)
        if getattr(self, '_cancel_flag', False):
            logging.info("[DELETE] Megszakítva a mentés közben - visszaállítási pont nem készül, törlés nem indul.")
            return folder
        if not folder:
            logging.warning("[DELETE] A törlés előtti mentés NEM készült el - a törlés folytatódik.")
            emit('   ⚠️ A mentés NEM készült el - a törlés ettől még lefut. Ha biztosra akarsz menni, '
                 'nyomj Mégsét, és mentsd ki kézzel (Mentés és Visszaállítás).')
        if target:
            emit('ℹ️ Offline módban visszaállítási pont nem készíthető (a cél-Windows most nem fut).')
        else:
            self._create_restore_point_sync(task_id='delete', label='kézi driver-törlés')
        return folder

    def _confirm_deleted(self, suspects, target, say):
        """A „sikeres” törlések visszaolvasása (2026-12-28): ami a Windows csomaglistájában még
        mindig ott van, az nem törlődött. `suspects`: a sikert jelentett, de INF-jüket megtartó
        csomagok (`drivers_core.published_inf_left`). Visszatérés: a megmaradtak listája."""
        if not suspects:
            return []
        logging.warning(f"[DELETE] A törlés sikert jelentett, de az INF még ott van - visszaolvasás: {suspects}")
        why = []
        drivers = (self._get_offline_drivers(why, target) if target else self._get_third_party_drivers(why)) or []
        if why:
            say(f'⚠️ {len(suspects)} csomag törlése nem ellenőrizhető ({why[0]}): {", ".join(suspects)}')
            return []
        names = {(d.get('published') or '').strip().lower() for d in drivers}
        left = [p for p in suspects if p.strip().lower() in names]
        logging.info(f"[DELETE] Visszaolvasva: {len(suspects)} gyanúsból {len(left)} maradt a listában: {left}")
        for p in left:
            say(f'  ❌ {p}: a Windows sikert jelentett, de a csomag még mindig fent van')
        return left

    def delete_drivers(self, published_names, reboot=False, list_target=None):
        logging.info(f"[API] delete_drivers() - {len(published_names)} driver, "
                     f"reboot={reboot}, a lista lemeze: {list_target!r}, a globális cél: {self.target_os_path!r}")
        logging.info(f"[DELETE] Törlendő driverek: {published_names}")
        # A KIJELÖLÉS LEMEZE = A TÖRLÉS LEMEZE (2026-10-12, lásd load_drivers): az oemNN.inf
        # szám lemezenként mást jelent, egy másik lemez listájáról jött névvel SOHA nem törlünk.
        # A GUI a lista lemezét küldi (`list_target`, '' = ez a gép), és a törlés OTT fut; a CLI
        # nem küld semmit, ott a globális cél dönt. Ha mindkettő van, és eltér: megtagadjuk.
        if list_target is not None and self.target_os_path and (list_target or None) != self.target_os_path:
            logging.error(f"[DELETE] MEGTAGADVA: a kijelölt lista a(z) {list_target or 'élő rendszer'} "
                          f"lemezéről jött, a cél viszont {self.target_os_path}.")
            self.emit('toast', {'message': '❌ A kijelölt lista egy MÁSIK lemezről jött - a törlés megtagadva. '
                                           'Frissítsd a listát, és jelöld ki újra!', 'type': 'error'})
            return
        target = self.target_os_path if list_target is None else (list_target or None)
        where = f' – OFFLINE: {target}' if target else ''
        def worker():
            total = len(published_names)
            success = 0
            fail = 0
            pending = 0             # 3010: a törlés az újraindításkor fejeződik be
            stalls = 0              # egymás utáni beragadások
            suspects = []           # sikert jelentett, de az INF-je még ott van
            say = lambda m: self.emit('task_progress', {'task': 'delete', 'log': m})
            # "EGY TELEPÍTETT ESZKÖZ MÉG HASZNÁLJA" (0xE000023D): nem végleges bukás, hanem
            # megszüntethető akadály - a köteg VÉGÉN egyszer leállítjuk a nyomtatósort és
            # újrapróbáljuk (ugyanaz a mag, amit az AutoFix használ). Terepi eset, amiből
            # ez lett (2026-09-18): a technikus 14 nyomtató-csomagot jelölt ki, mind a 14
            # ezzel a hibával bukott, és a képernyőn csak annyi állt, hogy "❌ sikertelen"
            # - se ok, se teendő. A Spooler leállítása CSOMAGONKÉNT pazarlás és fölösleges
            # kockázat lenne, ezért gyűjtjük őket.
            in_use = []
            logging.info(f"[DELETE] Törlés indulása: {total} db driver")
            self.emit('task_start', {'task': 'delete', 'title': f'Törlés folyamatban... ({total} driver{where})'})
            backup_folder = self._backup_before_delete(published_names, target)
            self.emit('task_progress', {'task': 'delete', 'log': f'\nKijelölt driverek törlése indult ({total} db{where})'})

            cancelled = no_spawn = False
            for i, pub in enumerate(published_names):
                if self._cancel_flag:
                    self.emit('task_progress', {'task': 'delete', 'log': '❗ Törlés megszakítva a felhasználó által!'})
                    self.emit('task_progress', {'status': '❗ Megszakítva!', 'counter': f'{i} / {total}'})
                    cancelled = True
                    break

                self.emit('task_progress', {
                    'task': 'delete', 'current': i, 'total': total,
                    'status': f'Törlés: {pub}', 'counter': f'{i+1} / {total}',
                    'log': f'🗑 Törlés: {pub}'
                })
                try:
                    # Időkorlát minden pnputil-törlésre (CLAUDE.md 11.): egy beragadt PnP-veremnél
                    # csomagonként percekig lógna. Offline a DISM töröl, egy lemezképen az lassabb.
                    res = drivers_core.delete_driver_package(
                        self._run, pub, target,
                        timeout=None if target else drivers_core.DELETE_DRIVER_TIMEOUT)

                    if spawn_failed(res):
                        # A Windows nem tud új folyamatot indítani: minden további törlés is azonnal elbukna.
                        logging.error(f"[DELETE] A Windows nem indít új folyamatot (0xC0000142) - megállunk: {pub}")
                        say('❌ A Windows nem tud több programot indítani - indítsd újra a gépet, és folytasd utána a törlést.')
                        no_spawn = True
                        break
                    stalls = stalls + 1 if drivers_core.delete_stalled(res) else 0
                    if drivers_core.delete_stalled(res):
                        fail += 1
                        logging.warning(f"[DELETE] BERAGADT: {pub} (returncode={res.returncode}) - "
                                        f"az eszközverem nem válaszol, újraindítás után törölhető.")
                        self.emit('task_progress', {'task': 'delete', 'log':
                                  f'  ⏱️ {pub}: az eszköz nem válaszol a törlési kérésre - indítsd újra a gépet, és utána töröld újra.'})
                        if stalls == STALL_ADVICE_AFTER:
                            logging.warning(f"[DELETE] {stalls} egymás utáni beragadás - a törlés folytatódik, a technikus dönthet.")
                            say(f'⚠️ {stalls} csomag egymás után beragadt: a Windows eszközkezelője nem válaszol. '
                                'A törlés megy tovább, de gyorsabb, ha megnyomod a Mégsét, újraindítod a gépet, és utána folytatod.')
                    elif drivers_core.delete_succeeded(res):
                        success += 1
                        if res.returncode == 3010:
                            pending += 1
                        elif drivers_core.published_inf_left(pub, target):
                            suspects.append(pub)
                        self.emit('task_progress', {'task': 'delete', 'log': f'  ✅ {pub} törölve'
                                  + (' (az újraindításkor fejeződik be)' if res.returncode == 3010 else '')})
                    elif drivers_core.delete_blocked_in_use(res):
                        # A köteg végén, a nyomtatósor leállítása után újrapróbáljuk.
                        in_use.append({'published': pub})
                        logging.warning(f"[DELETE] HASZNÁLATBAN: {pub} (returncode={res.returncode}) "
                                        f"- a köteg végén újrapróbáljuk.")
                        self.emit('task_progress', {'task': 'delete', 'log':
                                  f'  ⏸️ {pub}: egy telepített eszköz még használja - a végén újrapróbáljuk'})
                    else:
                        why = drivers_core.delete_failure_text(res)
                        fail += 1
                        logging.warning(f"[DELETE] SIKERTELEN: {pub} (returncode={res.returncode}) - {why}")
                        self.emit('task_progress', {'task': 'delete', 'log': f'  ❌ {pub} sikertelen: {why}'})
                except Exception as e:
                    fail += 1
                    logging.error(f"[DELETE] {pub} törlése kivétellel elszállt: {e}", exc_info=True)
                    self.emit('task_progress', {'task': 'delete', 'log': f'  ❌ {pub} hiba: {e}'})

            # MÁSODIK KÖR: amit "egy telepített eszköz használ" - a nyomtatósor átmeneti
            # leállításával. UGYANAZ A MAG, amit az AutoFix törlési fázisa hív.
            blocked = 0
            if in_use and not cancelled and not no_spawn:
                r = drivers_core.retry_in_use_deletes(
                    self._run, in_use,
                    log=lambda m: self.emit('task_progress', {'task': 'delete', 'log': m}),
                    check_cancel=lambda: bool(self._cancel_flag),
                    timeout=drivers_core.DELETE_DRIVER_TIMEOUT,
                    target_os_path=target)
                success += len(r['deleted'])
                fail += len(r['failed'])
                pending += sum(1 for d in r['deleted'] if d.get('pending'))
                suspects += [d['published'] for d in r['deleted'] if not d.get('pending')
                             and drivers_core.published_inf_left(d['published'], target)]
                if r['failed']:
                    self.emit('task_progress', {'task': 'delete', 'log':
                              f'\n❌ {len(r["failed"])} csomagot így sem lehetett eltávolítani:'})
                    for f in r['failed']:
                        self.emit('task_progress', {'task': 'delete', 'log': f'   • {f}'})
                if r['still_in_use']:
                    # A KONKRÉT ok és a valódi teendő - nem elég annyi, hogy "sikertelen".
                    self.emit('task_progress', {'task': 'delete',
                              'log': drivers_core.in_use_explanation(len(r['still_in_use']))})
            elif in_use:
                blocked = len(in_use)
                say(f'⏸️ {blocked} csomagot egy telepített eszköz használt, az újrapróbálásuk elmaradt.')
            cancelled = cancelled or bool(self._cancel_flag)
            kept = self._confirm_deleted(suspects, target, say)
            success -= len(kept)
            fail += len(kept)
            left = max(0, total - success - fail - blocked)

            # Post-delete scan
            is_offline = bool(target)
            is_pe = os.environ.get('SystemDrive', 'C:') == 'X:'
            filters_failed = False
            if success > 0 and (is_offline or not is_pe):
                # A törölt szűrő-driver osztály-/eszköz-bejegyzése (2026-12-05, HidHide a HIDClass-on:
                # újraindítás után nem volt billentyűzet/egér; app/filters_core.py). Másik Windows
                # lemezén annak a registryjében (betöltve), különben a futó gépen.
                flog = lambda m: self.emit('task_progress', {'task': 'delete', 'log': m})
                try:
                    from app import filters_core
                    rep = (filters_core.clean_offline_dead_filters(self._run, target, log=flog) if is_offline
                           else filters_core.clean_dead_filters(log=flog))
                    filters_failed = bool(rep and rep['failed'])
                except Exception as e:
                    logging.warning(f"[FILTERS] A szűrő-bejegyzések ellenőrzése hibára futott: {e}", exc_info=True)
                    flog(f'⚠️ A szűrő-driver bejegyzések ellenőrzése nem futott le ({e}).')
            if not is_offline and not is_pe and success > 0:
                self.emit('task_progress', {'task': 'delete', 'log': 'Hardverek újraszkennelése...', 'status': 'Hardverek újraszkennelése...'})
                scan = self._run(['pnputil', '/scan-devices'], timeout=300)
                time.sleep(10)
                if getattr(scan, 'returncode', 0) in (0, 3010):
                    say('✅ Hardverek frissítve!')
                else:
                    logging.warning(f"[DELETE] A hardver-újraszkennelés {scan.returncode} kóddal ért véget.")
                    say('⚠️ A hardverek újraszkennelése nem futott le - a gép újraindításakor magától megtörténik.')
                # A törölt hangcsomag effektjére mutató hivatkozás a hangkimenet beállításában
                # (2026-12-04, Dóra_PC; app/audiofx_core.py) - a törlés itt fejeződik be.
                try:
                    from app import audiofx_core
                    audiofx_core.clean_dangling_effects(
                        log=lambda m: self.emit('task_progress', {'task': 'delete', 'log': m}))
                except Exception as e:
                    logging.warning(f"[AUDIOFX] A hangeffekt-hivatkozások takarítása hibára futott: {e}", exc_info=True)
                    self.emit('task_progress', {'task': 'delete', 'log':
                              f'⚠️ A hangkimenetek beállításának ellenőrzése nem futott le ({e}).'})

            # A ZÁRÓ SOR csak azt sorolja, ami nem nulla: a „Sikertelen: 0” a CLI-ben hibának látszott,
            # a „Kész!” pedig bukott törlésre is kijött (2026-12-28).
            parts = [f'törölve: {success}'] + [f'{k}: {n}' for n, k in (
                (fail, 'nem sikerült'), (blocked, 'használatban maradt'), (left, 'nem került sorra')) if n]
            head = ('❗ Megszakítva' if cancelled and (left or blocked) else '✅ Kész' if not fail and not left
                    else '❌ Nem sikerült' if not success else '⚠️ Részben kész')
            verdict = f"{head} - {', '.join(parts)}"
            saved = (f'💾 Mentés: {backup_folder}' if backup_folder
                     else '⚠️ mentés NEM készült (lásd fent)')
            logging.info(f"[DELETE] {verdict}; újraindításkor fejeződik be: {pending}; mentés: {backup_folder}")
            note = (f'\n🔄 {pending} csomag törlése a gép újraindításakor fejeződik be.' if pending else '')
            self.emit('task_progress', {'task': 'delete', 'log': f'\n--- {verdict} ---{note}\n{saved}',
                                        'current': success + fail, 'total': total})
            self.emit('task_complete', {'task': 'delete', 'success': success, 'fail': fail,
                                        'counter': f'✅ {success}' + (f' / ❌ {fail}' if fail else ''),
                                        'status': verdict + (' · 🔄 újraindítás kell a befejezéséhez' if pending else '')
                                        + f' · {saved}'})
            if not cancelled:
                # Újraindítás ha kérték
                if reboot and success > 0 and filters_failed:
                    logging.error("[DELETE] Az újraindítás elmarad: halott szűrő-bejegyzés maradt.")
                    self.emit('task_progress', {'task': 'delete', 'log':
                              '\n❗ Az újraindítás ELMARAD: a fenti szűrő-bejegyzés nélkül az eszközök nem indulnának el.'})
                elif reboot and success > 0:
                    self.emit('task_progress', {'task': 'delete', 'log': '\n🔄 Újraindítás 5 másodperc múlva...'})
                    time.sleep(5)
                    self._run(['shutdown', '/r', '/t', '0', '/f'], ok_codes=(0, 1115, 1190))

        self._safe_thread('delete', worker)
