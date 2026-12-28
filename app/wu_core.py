"""WU DRIVER KERESÉS / TELEPÍTÉS - KÖZÖS MAG. Az eszköz-szűrés, a WU-találat<->eszköz
párosítás és a telepítő PowerShell script EGYETLEN példánya - a GUI manuális telepítés,
a GUI AutoFix és a CLI AutoFix is EZT hívja. NE másold vissza osztályba (lásd CLAUDE.md)!"""

# === AUTO-IMPORTS ===
import os
import re
from collections import Counter
import json
import time
import queue
import shutil
import logging
import threading
from app.common import _ps_quote
from app.common import CMD_TIMEOUT_RETURNCODE
from app.common import _app_data_dir
# === /AUTO-IMPORTS ===




# AutoFix-nál opcionálisan kihagyható driver-osztályok (nyomtató + szkenner/multifunkciós) -
# ezek gyakran csak gyári driverrel működnek jól, a WU nem mindig telepíti vissza automatikusan.
AUTOFIX_PRINTER_SKIP_CLASSES = {'Printer', 'PrintQueue', 'Image'}


# Ennyi EGYMÁST KÖVETŐ telepítési hiba után megszakítjuk a kört (lásd a
# _install_abort_reason docstringjét: a "mérgezett session" tünete).
WU_MAX_CONSECUTIVE_FAILURES = 3


# ============================================================================
# A "BERAGADT-E VAGY CSAK LASSÚ?" KÉRDÉS ELDÖNTÉSE (2026-09-07)
# ============================================================================
# A watchdog eddig pusztán a némaságból ítélt, és terepen (Dell Latitude 5520, Build 301)
# ezzel kilőtte az Intel Display driver ÉPP FUTÓ telepítését 1800 mp után - a kör 22. és
# 23. csomagja kimaradt, miközben a következő körben ugyanaz a csomag 68 mp alatt felment.
# A némaság ugyanis nem hiba jele: a WU-script a csomagok KÖZÖTT ír sort, a telepítés
# alatt semmit.
#
# A független tanú a Windows SAJÁT driver-telepítési naplója. Minden bind-lépésnél ír bele
# (ezt a CLAUDE.md már használja utólagos bizonyítékként), tehát ha a mérete vagy az
# mtime-ja változik, a PnP-alrendszer DOLGOZIK. Csak fájl-stat, nincs subprocess, nincs
# külön jogosultság - a watchdog-ciklusban is olcsó.
SETUPAPI_DEV_LOG = os.path.join(os.environ.get('WinDir', r'C:\Windows'), 'INF', 'setupapi.dev.log')

# Ilyen sűrűn nézzük a jelet, MIUTÁN a némaság elérte az inactivity_timeout-ot (előtte
# nincs értelme). A watchdog-ciklus 0,5 mp-enként pörög - fájl-statot nem csinálunk
# annyiszor.
PROGRESS_PROBE_INTERVAL = 60

# Ennyi néma másodperc után akkor is ölünk, ha a napló változik. Egy driver-telepítés
# reálisan sem tart tovább ennél; ez a védőháló arra, hogy egy "örökké haladó" folyamat
# ne tartsa fel a láncot a végtelenségig (az elfogadási feltétel 20-60 perc/gép).
WU_HANG_HARD_TIMEOUT = 5400   # 90 perc


# ============================================================================
# A WU-KERESÉS HIBAKÓDJA - kimondva, nem elnyelve (2026-09-07)
# ============================================================================
# Terepen (Dell Latitude 5520) a WU-keresés 11,8 mp alatt elbukott, és a program ennyit
# mondott: "időtúllépés vagy WUA hiba". A stderr-ben viszont ott állt a pontos ok:
# `A kivétel HRESULT-értéke: 0x80240438`. Egy hexa kód önmagában is kereshető, tehát
# MINDIG ki kell írni - ez a legfontosabb része ennek a javításnak.
#
# A TÁBLA SZÁNDÉKOSAN RÖVID, és csak azt tartalmazza, amit a gépen MEG IS MÉRTÜNK
# (certutil -error): a WinHTTP-tartomány (0x80072xxx) feloldható, a WU-specifikus
# 0x8024xxxx kódokat viszont sem a certutil, sem a .NET nem oldja fel ezen a gépen.
# Ezekre ezért NEM találunk ki jelentést - a kód + az általános teendő megy ki, mert egy
# magabiztosan hangzó, de kitalált magyarázat rosszabb, mint a hiánya (a projekt egyik
# alapszabálya: a mért adatot írjuk le, ne a következtetést).
WU_SEARCH_ERROR_HINTS = {
    '0x80072EE2': 'a WU-kiszolgáló nem válaszolt időben (hálózat vagy proxy)',
    '0x80072EFD': 'nem sikerült csatlakozni a WU-kiszolgálóhoz',
    '0x80072F8F': 'a rendszeróra/tanúsítvány hibás - ellenőrizd a dátumot és az időzónát',
}

# A `0x8024....` a Windows Update ügynökének SAJÁT hibatartománya. Amit ilyenkor
# biztosan tudunk (és a naplóból is látszik): a hiba nem a hálózaté, hanem a WU
# ügynöké/konfigurációjáé - a katalógus-ág ugyanabban a futásban működött.
WU_AGENT_ERROR_PREFIX = '0X8024'


def wu_search_error_text(stderr):
    """A WU-keresés stderr-jéből (hexa kód, emberi magyarázat). Tiszta függvény.

    A szkript `WUERROR|0x…|üzenet` alakban adja vissza a hibát; ha az nincs meg (régebbi
    kliens vagy váratlan kimenet), a nyers szövegből is kihalásszuk az első 0x… kódot."""
    text = (stderr or '').strip()
    if not text:
        return '', ''
    code, msg = '', ''
    for line in text.splitlines():
        if line.startswith('WUERROR|'):
            parts = line.split('|', 2)
            code = (parts[1] if len(parts) > 1 else '').strip()
            msg = (parts[2] if len(parts) > 2 else '').strip()
            break
    if not code:
        m = re.search(r'0x[0-9A-Fa-f]{8}', text)
        code = m.group(0) if m else ''
    if not code:
        return '', ''
    # A NORMALIZÁLÁS NEM SZŐRSZÁLHASOGATÁS: a sima `.upper()` a `0x` előtagot is `0X`-re
    # alakítja, amivel a tábla kulcsai (`0x80072EE2`) SOSEM találnának - az offline teszt
    # pontosan ezt kapta el, mielőtt kiment volna.
    upper = ('0x' + code[2:].upper()) if code[:2].lower() == '0x' else code.upper()
    hint = WU_SEARCH_ERROR_HINTS.get(upper, '')
    if not hint and upper.upper().startswith(WU_AGENT_ERROR_PREFIX):
        hint = ('a Windows Update ügynöke utasította el a keresést (nem hálózati hiba) - '
                'sérült WU-összetevők vagy csoportházirend/WSUS-beállítás')
    # A NORMALIZÁLT alakot adjuk vissza: a kód a naplóba és a képernyőre is kimegy, és egy
    # kereshető hibakód akkor ér valamit, ha mindig ugyanúgy néz ki.
    return upper, (hint or msg)


def setupapi_progress_signature():
    """A Windows driver-telepítési naplójának (méret, mtime) párja - vagy None.

    Összehasonlítható "ujjlenyomat": ha két mérés között változik, a driver-telepítés
    halad. None, ha a fájl nem olvasható - olyankor a watchdog a régi, pusztán némaság
    alapú viselkedésre esik vissza (sosem lesz rosszabb a korábbinál)."""
    try:
        st = os.stat(SETUPAPI_DEV_LOG)
        return (st.st_size, st.st_mtime)
    except OSError as e:
        logging.debug(f"[WU-WATCHDOG] A setupapi.dev.log nem olvasható ({e}) - "
                      f"a haladás-ellenőrzés kimarad.")
        return None


_SETUPAPI_NOISE = re.compile(r'^\s*(flq|cpy|pol|sig|cmd|ump|bak)\s*:', re.IGNORECASE)


def setupapi_sections_for(text, dev, last=3, max_lines=70):
    """A Windows eszköztelepítési naplójából az utolsó `last` szakasz, ami erről az eszközről szól
    (példány-azonosító vagy `VEN&DEV` a fejlécben vagy a törzsben), a fájlmásolás zaja nélkül. TISZTA
    függvény. Hosszú szakasznál a `!`-lel jelölt (hibás) sorok és a szakasz két vége marad."""
    ids = [str(h) for h in ((dev or {}).get('all_hwids') or []) if h]
    keys = {k for k in [((dev or {}).get('pnp_id') or '').lower()]
            + [(base_vendor_hwid(h) or '').lower() for h in ids] if len(k) > 8}
    if not keys:
        return []
    out = []
    for sec in reversed(re.split(r'(?m)^(?=>>>  \[)', text or '')):
        low = sec.lower()
        if not sec.startswith('>>>') or not any(k in low for k in keys):
            continue
        lines = [s.rstrip()[:240] for s in sec.splitlines() if s.strip() and not _SETUPAPI_NOISE.match(s)]
        if len(lines) > max_lines:
            fel = max_lines // 3
            bad = [s for s in lines[fel:-fel] if s.startswith('!')][-fel:]
            lines = lines[:fel] + ['     […]'] + bad + ['     […]'] + lines[-fel:]
        out.append('\n'.join(lines))
        if len(out) >= last:
            break
    return out[::-1]


def log_setupapi_evidence(devices, max_bytes=4 * 1024 * 1024):
    """„A Windows Update sikert mondott, az eszköz nem kapta meg”: a Windows saját naplójának idevágó
    szakaszai a mi naplónkba, hogy az OK a következő terepi naplóból kiolvasható legyen (2026-12-23,
    Dell G15 5530: az Intel Display rc=2/hr=0 mellett sem került a gépre, és nem tudtuk meg, miért)."""
    try:
        with open(SETUPAPI_DEV_LOG, 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - max_bytes))
            text = f.read().decode('utf-8', 'replace').replace('\r\n', '\n')
    except OSError as e:
        logging.warning(f"[SETUPAPI] A Windows eszköztelepítési naplója nem olvasható: {e}")
        return
    for dev in devices or []:
        secs = setupapi_sections_for(text, dev)
        logging.warning(f"[SETUPAPI] {dev.get('name')} ({dev.get('pnp_id')}): {len(secs)} szakasz szól róla"
                        + (':\n' + '\n'.join(secs) if secs else ' - a Windows nem próbálta rá telepíteni.'))


class WuProcessAborted(Exception):
    """A WU telepítő PowerShell folyamat idő előtt leállítva. reason='cancel' (felhasználói
    megszakítás), 'hang' (a watchdog ölte meg, mert túl sokáig nem jött kimenet),
    'reboot' (pending-reboot miatt értelmetlen tovább telepíteni) vagy 'failstreak'
    (sorozatos telepítési hiba - a session mérgezett)."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _iter_process_lines(process, run_fn, cancel_check=None, inactivity_timeout=1800,
                        abort_check=None, progress_probe=setupapi_progress_signature,
                        hard_timeout=WU_HANG_HARD_TIMEOUT, on_notice=None):
    """A telepítő PowerShell stdout-jának CANCEL-KÉPES, WATCHDOG-OS olvasása - mindhárom
    fogyasztó (GUI manuális, GUI AutoFix, CLI AutoFix) ezen keresztül olvassa a sorokat.

    progress_probe: callback, ami egy összehasonlítható "haladás-ujjlenyomatot" ad vissza
    (vagy None-t, ha nem tudja megállapítani). Ha a némaság eléri az inactivity_timeout-ot,
    a watchdog CSAK akkor öl, ha ez az ujjlenyomat sem változik - egy lassan, de dolgozó
    telepítőt nem szabad kilőni (lásd a ciklusban a magyarázatot). Az ALAPÉRTELMEZÉS
    szándékosan maga a `setupapi_progress_signature`, nem None: így mind a három fogyasztó
    (GUI manuális, GUI AutoFix, CLI AutoFix) automatikusan megkapja, és nem fordulhat elő,
    hogy egy hívási hely lemarad róla - ez a projekt legrégebbi visszatérő hibája.
    Kikapcsolni `progress_probe=None`-nal lehet (a teszt ezt használja).

    hard_timeout: ennyi néma másodperc után akkor is ölünk, ha a jel változik - így egy
    örökké "haladó", de sosem végző folyamat sem tartja fel a láncot a végtelenségig.

    on_notice: opcionális callback a felhasználónak szóló üzenethez (a hívó emit-je) -
    a hosszabbítás ne néma legyen, a technikus lássa, hogy a program vár, nem fagyott le.

    A régi, közvetlen `for line in process.stdout` minta két terepi hibát hordozott:
    (1) a megszakítás-ellenőrzés csak új sor érkezésekor futott le, így ha a scripten
    belüli $Searcher.Search() végleg beragadt (arra ott nincs timeout, csak a külön
    _search_wu_api-nak van), a Mégse gomb halott volt; (2) a beragadt folyamatot semmi
    nem ölte meg, a feladat örökre "futott". Itt a tényleges olvasás egy háttérszálon
    történik queue-ba, a fogyasztó 0,5 mp-enként ellenőrzi a cancel-t, és ha
    inactivity_timeout másodpercig egyetlen sor sem érkezik, taskkill-lel leállítja a
    folyamatot. A timeout szándékosan hosszú (alapból 30 perc): egyetlen nagy driver
    letöltése lassú neten percekig ad nulla kimenetet - inkább későn ölünk, mint egy
    élő letöltést.

    abort_check: opcionális callback, amely MINDEN feldolgozott sor UTÁN lefut, és egy
    okot (string) ad vissza, ha a hívó le akarja állítani a telepítőt - a folyamatot
    itt öljük le, és WuProcessAborted(ok) száll. Ezen keresztül lép közbe a
    pending-reboot felismerés ('reboot') és a sorozatos-hiba megszakító ('failstreak'):
    a hívónak nem kell PID-et kezelnie, és a leállítás mindhárom fogyasztónál azonos.

    Kivétel: WuProcessAborted('cancel' | 'hang' | abort_check oka) - a folyamat ilyenkor
    már le van ölve."""
    q = queue.Queue()

    def _reader():
        try:
            for raw in process.stdout:
                q.put(raw)
        except Exception as e:
            logging.debug(f"[WU-READER] stdout olvasási hiba: {e}")
        finally:
            q.put(None)

    threading.Thread(target=_reader, daemon=True, name="wu-reader").start()

    def _kill(why):
        logging.warning(f"[WU-WATCHDOG] Telepítő folyamat leállítása (PID={process.pid}, ok={why})")
        try:
            run_fn(['taskkill', '/F', '/T', '/PID', str(process.pid)])
        except Exception as e:
            logging.error(f"[WU-WATCHDOG] taskkill hiba: {e}")
        try:
            process.wait(timeout=10)
        except Exception as e:
            logging.debug(f"[WU-WATCHDOG] process.wait a taskkill után sem tért vissza: {e}")

    # MINDEN IDŐMÉRÉS time.monotonic() - SOHA time.time() (2026-07-28, terepen bizonyított).
    # A time.time() a FALI ÓRÁT olvassa, amit a Windows óraszinkron ugraszthat. Terepi log
    # (friss gép, teszt SSD, első hálózati szinkron a lánc közben): a rendszeróra menet közben
    # +4 óra 51 percet ugrott. Ott épp egy 10 másodperces sleep-be esett, ezért "csak" a napló
    # és a mérések látszottak abszurdnak (`_scan_and_install_wu_sync -> 12 (17742.34s)`).
    # HA UGYANEZ EBBE A CIKLUSBA ESIK, a figyelő azonnal `inactivity_timeout`-nyi némaságot
    # lát, TASKKILL-eli a FUTÓ WUA-telepítőt és `WuProcessAborted('hang')`-et dob - vagyis egy
    # tökéletesen működő driver-telepítést lő ki a semmiért. A terepi futásban ez 2 perccel a
    # telepítési fázis előtt történt: színtiszta szerencse, hogy nem oda esett.
    # A monotonic órát az óraállítás nem érinti. Ugyanezért lett átállítva az összes többi
    # határidő/eltelt-idő mérés is; time.time() már csak ott maradt, ahol tényleg abszolút
    # időbélyeg kell (egyedi fájlnév, cache-buster URL, fájl mtime-hoz hasonlítás).
    last_output = time.monotonic()
    last_sig = progress_probe() if progress_probe else None
    next_probe = 0.0
    while True:
        if cancel_check and cancel_check():
            _kill('cancel')
            raise WuProcessAborted('cancel')
        try:
            item = q.get(timeout=0.5)
        except queue.Empty:
            silent = time.monotonic() - last_output
            if silent <= inactivity_timeout:
                continue
            # A NÉMASÁG ÖNMAGÁBAN NEM BIZONYÍTÉK (2026-09-07, terepi naplóból). A WU-script
            # a csomagok KÖZÖTT ír sort, telepítés közben nem - egy nagy GPU-driver ezért
            # simán tud fél órán át "néma" lenni, miközben dolgozik. Terepen (Dell Latitude
            # 5520) a watchdog pontosan így lőtte ki az Intel Display driver telepítését
            # 1800 mp után, és a kör 22. és 23. csomagja kimaradt - miközben a KÖVETKEZŐ
            # körben ugyanaz a csomag 68 MÁSODPERC alatt felment.
            #
            # Ezért a kilövés előtt megnézzük, halad-e a munka: a Windows SAJÁT
            # driver-telepítési naplója (setupapi.dev.log) minden bind-lépésnél nő, tehát
            # a mérete/mtime-ja független tanú. Ha változik, adunk még egy kört. Ugyanaz a
            # "stillness clock" elv, ami a stressz-automatizálásban már bevált: amíg a
            # képernyő/napló változik, a program dolgozik - csak a VALÓDI mozdulatlanság
            # számít hangnak.
            now = time.monotonic()
            if now < next_probe:
                continue
            next_probe = now + PROGRESS_PROBE_INTERVAL
            sig = progress_probe() if progress_probe else None
            if sig is not None and sig != last_sig and silent < hard_timeout:
                last_sig = sig
                logging.warning(
                    f"[WU-WATCHDOG] {silent:.0f}s óta nincs kimenet, DE a Windows "
                    f"driver-naplója közben változott - a telepítés HALAD, nem lövünk ki "
                    f"semmit (türelmi keret: {hard_timeout}s).")
                if on_notice:
                    try:
                        on_notice(f'⏳ A telepítés régóta fut ({silent / 60:.0f} perce), de HALAD '
                                  f'(a Windows driver-naplója változik) - várunk rá tovább...')
                    except Exception as e:
                        logging.debug(f"[WU-WATCHDOG] on_notice hiba: {e}")
                continue
            why = ('a türelmi keret is lejárt' if silent >= hard_timeout
                   else 'a Windows driver-naplója sem változik')
            logging.error(f"[WU-WATCHDOG] {silent:.0f}s óta nincs kimenet és {why} - "
                          f"a WU folyamat beragadt.")
            _kill('hang')
            raise WuProcessAborted('hang')
        if item is None:
            break
        last_output = time.monotonic()
        line = item.strip()
        if line:
            yield line
            # A hívó MÁR feldolgozta a sort (a yield visszatért) - itt kérdezzük meg,
            # akar-e leállni. Így a hívó számlálói/állapota naprakészek a döntéskor.
            if abort_check:
                reason = abort_check()
                if reason:
                    logging.warning(f"[WU-WATCHDOG] A hívó megszakítást kért: {reason}")
                    _kill(reason)
                    raise WuProcessAborted(reason)
    process.wait()



# ============================================================================
# WU DRIVER KERESÉS / TELEPÍTÉS - KÖZÖS MAG
# A temp-cleanup mintájára: az eszköz-szűrés, a WU-találat<->eszköz párosítás és
# a telepítő PowerShell script EGYETLEN példányban itt él, és a manuális
# telepítés (DriverToolApi._install_wu_api + start_hw_scan), a GUI AutoFix
# (_scan_and_install_wu_sync) és a CLI AutoFix (CliApi) is EZEKET hívja.
# Ha itt javítasz valamit, mindhárom út egyszerre javul - NE másold vissza a
# logikát egyik osztályba se, mert pont az szülte a korábbi "az autofix
# működik, a manuális eltört" hibát!
# ============================================================================

# WU driver-kereséskor figyelmen kívül hagyott PnP eszközosztályok (mindhárom út közös szűrője).
# A DRIVER-KERESÉSBŐL TELJESEN KIHAGYOTT eszközosztályok. FIGYELEM: ez a szűrő a
# `_filter_wu_scan_devices`-ben fut, tehát MINDKÉT forrásra hat - a WU Agent SEM lát
# ilyen eszközt, nem csak a katalógus. Ami ide kerül, arra a program soha, semmilyen
# úton nem ad drivert; ezért csak olyan osztály lehet itt, amihez gyári driver NEM
# LÉTEZIK (tisztán szoftveres/absztrakt objektumok) vagy amit külön kapcsoló véd.
#
# 2026-07-27 (explicit user decision, "driverezzük fel normálisan a gépet"): a Monitor,
# a Battery és a Processor KIKERÜLT innen. Egyik sem absztrakt objektum és egyikhez sem
# tartozik boot-kockázat:
#  - Monitor: a monitor-INF nem "csak metaadat" - EDID-felülbírálást ÉS a gyári ICC
#    színprofilt hozza magával, tehát pont az a csomag, ami a színkezelést helyre teszi
#    (a Kijelző nézet gyári visszaállítása - app/colormgmt_core.py - a színkezelést
#    alapra teszi, a monitor gyári profilja viszont a monitor INF-jéből jön). Rossz monitor-driver a képen kívül semmit
#    nem tud elrontani, és a Windows alap-monitordrivere sosem tűnik el mögüle;
#  - Processor: az AMD/Intel chipset-csomagok processzor-energiakezelő drivert is
#    szállítanak (a WU is ad rá csomagot);
#  - Battery: a gyártói akku-/töltésvezérlő driverek ide tartoznak (laptopoknál valós).
# 2026-07-27, MÁSODIK KÖR (explicit user decision, "MINDEN kapjon drivert, semmi ne
# legyen kizárva, kivéve amit checkboxszal nem engedek"): innen kikerült a Printer, a
# CDROM, a WPD és a DiskDrive is.
#  - Printer: a FIZIKAI nyomtató mostantól kap drivert. Eddig itt volt, és ez egy csúnya
#    aszimmetriát okozott: a nyomtató-checkbox csak a TÖRLÉSTŐL védte, a keresésből
#    viszont eleve ki volt zárva - vagyis kipipálatlan checkboxnál az AutoFix letörölte a
#    nyomtató driverét, és soha nem is kereshetett helyette újat. A checkbox jelentése
#    változatlan (= ne töröljük a meglévőt), de ha mégis törlődik, a WU most már tud
#    helyette telepíteni;
#  - CDROM / WPD: optikai meghajtó és hordozható eszköz (telefon). Ritkán van rájuk gyári
#    csomag, de ha van, semmi nem indokolja a kizárást - a keresés úgyis csak akkor talál,
#    ha tényleg létezik csomag;
#  - DiskDrive: NEM kikerült, hanem ÁTKERÜLT a checkbox-vezérelt körbe: benne van a
#    STORAGE_RISK_CLASSES-ben, tehát a tároló-kapcsoló dönt róla (mint a vezérlőkről).
#    Így az SSD-firmware / gyártói lemez-csomagok is elérhetők, de csak tudatosan.
#
# AMI MARAD, és miért - kizárólag olyan osztályok, amikhez driver FOGALMILAG nem tartozik
# (mind `SWD\`/`ROOT\` szoftver-objektum, nem hardver), plusz a HAL:
#  - Volume, VolumeSnapshot: a kötet (C:, D:) és az árnyékmásolat mint PnP-objektum. Nem
#    hardver; a mögöttes LEMEZT és VEZÉRLŐT külön driverezzük (DiskDrive/SCSIAdapter/HDC);
#  - Endpoint, AudioEndpoint: a `SWD\MMDEVAPI\...` hang-VÉGPONTOK ("Hangszórók (Realtek)",
#    "Mikrofon"). Ezek a hangkártya KIMENETEI, nem a hangkártya - azt a MEDIA osztályban
#    driverezzük;
#  - PrintQueue: a `SWD\PRINTENUM\...` nyomtatási SOR, nem a nyomtató (az már Printer);
#  - LegacyDriver: nem-PnP, régi driver-bejegyzés; nincs mögötte eszköz, amire telepíteni
#    lehetne;
#  - Computer: a HAL ("ACPI x64-based PC"). Ezt kicserélni azt jelenti, hogy a gép nem
#    indul el - és a WU/katalógus amúgy sem szállít hozzá csomagot.
# (AutoFix: soha; manuális szken: igen, piros figyelmeztetéssel).
WU_SCAN_IGNORED_CLASSES = ['Volume', 'VolumeSnapshot', 'Computer',
                           'LegacyDriver', 'Endpoint', 'AudioEndpoint', 'PrintQueue']

# Az összehasonlítás NAGYBETŰSÍTVE megy. A Win32_PnPEntity.PNPClass írásmódja eszközönként
# eltér - a hangkártyák pl. csupa nagybetűs "MEDIA"-t jelentenek -, és ezt a projekt már
# egyszer megtanulta: a kategorizálás (lentebb, `pclass_l`) pont emiatt kisbetűsít, mert a
# kis-nagybetű érzékeny hasonlítás minden hangeszközt a "🔧 Egyéb" gyűjtőbe dobott. Ez a
# lista viszont ugyanabban a függvényben, néhány sorral feljebb, NYERSEN hasonlított: egy
# "VOLUME"-ot vagy "COMPUTER"-t jelentő gépen a kötet-objektum/HAL némán átcsúszott volna a
# driver-keresésbe. A lista maga olvasható (canonical) alakban marad.
_WU_SCAN_IGNORED_UPPER = {c.upper() for c in WU_SCAN_IGNORED_CLASSES}

# VIRTUÁLIS (hypervisor-vendég) eszközök neve. Régen ez egy nyers `"virtual" in név`
# részszöveg-vizsgálat volt, ami VALÓDI hardvert is kizárt: az "Intel(R) Virtual Buttons"
# (a hangerő/bekapcsoló gombok sok üzleti laptopon és 2-in-1-en) csak azért esett ki, mert
# a nevében szerepel a "Virtual" szó - és erről semmilyen napló nem szólt. A minta ezért
# konkrét hypervisor-nevekre szűkült, szóhatárral; a valóban virtuális Microsoft-eszközöket
# (Basic Render, RDPBUS, NDIS Virtual Bus) amúgy is a `ROOT\`/osztály-szabály fogja.
_VIRTUAL_DEVICE_NAME_RE = re.compile(
    r'\b(vmware|virtualbox|vbox|qemu|parallels|hyper-?v|xen|virtio)\b', re.IGNORECASE)

# A jelenlévő PnP eszközök lekérdezése (a kimenetet a _filter_wu_scan_devices dolgozza fel).
# A ConfigManagerErrorCode is jön: a hibakódos eszközök (28 = nincs driver, 10 = nem indul,
# stb.) a manuális szken "Problémás eszközök" szekciójához és a hibrid katalógus-
# kiegészítéshez kellenek.
WU_PNP_QUERY_PS = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                   "Get-WmiObject Win32_PnPEntity | Where-Object { $_.Present -eq $true -and $_.ConfigManagerErrorCode -ne 45 } | "
                   "Select-Object Name, PNPClass, PNPDeviceID, HardwareID, CompatibleID, ConfigManagerErrorCode | ConvertTo-Json -Compress")


def query_pnp_devices(run):
    """A WU_PNP_QUERY_PS nyers eszközlistája, vagy None, ha két próbára sem jött
    értelmezhető válasz. Egy élő Windowson MINDIG vannak eszközök: az üres válasz a
    lekérdezés bukása, nem "nincs eszköz" (3. elv). EGY példány: a lánc, a kézi szken és
    az újrakötés is ezt hívja (2026-10-12 előtt öt saját másolat értelmezte a kimenetet,
    és bukásra "✅ 0 eszköz / Minden telepítve / Nem maradt hibakódos eszköz" lett)."""
    for probe in range(2):
        res = run(["powershell", "-NoProfile", "-Command", WU_PNP_QUERY_PS], encoding='utf-8')
        out = (res.stdout or '').strip()
        try:
            data = json.loads(out) if out else None
        except ValueError as e:
            logging.warning(f"[PNP] Az eszközlista JSON-ja nem értelmezhető ({probe + 1}/2): {e}")
            data = None
        if isinstance(data, dict):
            data = [data]
        if data:
            return data
        logging.warning(f"[PNP] Az eszköz-lekérdezés üres választ adott ({probe + 1}/2, "
                        f"kód={res.returncode}).")
    logging.error("[PNP] Az eszköz-lekérdezés két próbára sem adott eszközlistát - ez a "
                  "lekérdezés BUKÁSA, nem 'nincs eszköz'.")
    return None


def pnp_id_signature(pnp_data):
    """A jelenlévő eszközök MINDEN azonosítója (példány, hardver-, kompatibilis), nagybetűsen.
    Ebből látszik, jelent-e meg új eszköz (vagy új azonosító) két WU-keresés között."""
    sig = set()
    for d in (pnp_data if isinstance(pnp_data, list) else [pnp_data] if pnp_data else []):
        if not isinstance(d, dict):
            continue
        for key in ('PNPDeviceID', 'HardwareID', 'CompatibleID'):
            v = d.get(key)
            for x in (v if isinstance(v, list) else [v]):
                if x:
                    sig.add(str(x).upper())
    return sig


def wu_cache_search_ok(online_sig, pnp_data):
    """Szabad-e a WU-t a HELYI gyorsítótárából kérdezni (2026-12-15, explicit user decision).

    Igen, ha ugyanebben a lábban (újraindítás nélkül) már volt SIKERES online keresés, és
    azóta egyetlen új azonosító sem jelent meg: a WU a szerveren az eszközök azonosítóira
    párosít, tehát ugyanarra az azonosító-halmazra a gyorsítótár ugyanazokat a csomagokat
    ismeri. Új eszköz (pl. egy busz-driver után felbukkanó gyerek-eszköz) -> online.
    `online_sig` None (még nem volt online keresés) / elbukott eszközlista -> online."""
    if online_sig is None or not pnp_data:
        return False
    return pnp_id_signature(pnp_data) <= online_sig


def _filter_wu_scan_devices(pnp_data):
    """A WU_PNP_QUERY_PS JSON kimenetéből kiszűri a driver-kereséshez érdemi eszközöket
    (virtuális/ROOT/ignorált osztályok nélkül, HWID szerint deduplikálva) és kategorizálja őket."""
    if not isinstance(pnp_data, list):
        pnp_data = [pnp_data] if pnp_data else []
    # HWID -> a már felvett eszköz dict-je. A deduplikálás azért kell, hogy két AZONOS
    # eszközre (2 db ugyanolyan NIC, 4 db azonos USB-vezérlő) ne fusson le kétszer
    # ugyanaz a WU-/katalógus-lekérdezés. A duplikátum viszont NEM veszhet el nyomtalanul:
    # ha a második példány hibakódos és az elsőnek nincs hibája, a hibakód (és a
    # példányszám) felkerül a megtartott eszközre - különben egy döglött második
    # hangkártya/hálókártya sosem jelent meg a "Problémás eszközök" listán.
    seen_hwids = {}
    devices = []
    # MIT DOBTUNK EL, ÉS MIÉRT - okonként. A CLAUDE.md szabálya szerint minden
    # listaszűkítő döntésnek meg kell neveznie, mit ejtett; ez a függvény viszont sokáig
    # NÉGY okból dobott el eszközöket úgy, hogy egyikről sem szólt egy sort sem. Emiatt a
    # "miért nem kapott az X eszköz drivert?" kérdésre a terepi logból nem lehetett
    # válaszolni - csak a forráskódból, és ott is csak ha az ember tudta, hol keresse.
    dropped = {'nincs PNPDeviceID': [], 'virtuális gép eszköze': [], 'osztály': []}
    for d in pnp_data:
        n = d.get("Name") or "Ismeretlen Eszköz"
        pid = d.get("PNPDeviceID") or ""
        pclass = d.get("PNPClass") or ""
        hwids_list = d.get("HardwareID") or []
        if isinstance(hwids_list, str):
            hwids_list = [hwids_list]

        if not pid:
            dropped['nincs PNPDeviceID'].append(n)
            continue
        if _VIRTUAL_DEVICE_NAME_RE.search(n):
            dropped['virtuális gép eszköze'].append(n)
            continue
        # A `ROOT\` szűrő 2026-07-27-én MEGSZŰNT (explicit user decision): a ROOT-ból
        # enumerált eszközök többsége Microsoft szoftver-eszköz (Basic Render, RDPBUS,
        # volmgr) - azokra úgysincs csomag, tehát a felvételük csak pár fölösleges
        # összehasonlítás -, DE ide kerülnek az alkalmazások által telepített driverek is
        # (ViGEmBus, VPN TAP-adapterek). Azokat eddig NÉMÁN kizártuk a keresésből ÉS a
        # "Problémás eszközök" listáról is, vagyis egy hibás VPN-adapter sosem tűnt fel.
        # A katalógus-oldal amúgy is kiszűri őket (a `ROOT\...` nem gyártó-kódos HWID).
        if pclass.strip().upper() in _WU_SCAN_IGNORED_UPPER:
            dropped['osztály'].append(f"{n} [{pclass}]")
            continue

        if not hwids_list and '\\' in pid:
            # ÜRES HardwareID-LISTA (2026-09-26): az azonosító eddig a PÉLDÁNY-útvonal lett
            # (`PCI\VEN_..&DEV_..&SUBSYS_..&REV_..\3&11583659&0&A0`), és ez ment a katalógusba
            # keresőkulcsnak - a példányszámos farokra a katalógus soha nem ad sort, az
            # INF-vizsgálat és a letöltés előtti szűrő pedig üres azonosító-listával dolgozott.
            # A példány-útvonal első két eleme maga az eszköz hardver-azonosítója (a Windows
            # ebből képzi a legspecifikusabb HardwareID-t), tehát azt használjuk.
            hwids_list = ['\\'.join(pid.split('\\')[:2])]
            logging.debug(f"[PNP] Üres HardwareID-lista, a példány-útvonalból pótolva: {n} -> {hwids_list[0]}")
        hwid_clean = hwids_list[0] if hwids_list else pid
        if not hwid_clean:
            continue
        try:
            err_code = int(d.get("ConfigManagerErrorCode") or 0)
        except (TypeError, ValueError):
            err_code = 0
        prev = seen_hwids.get(hwid_clean)
        if prev is not None:
            # Azonos hardver másodpéldánya: nem külön eszközként visszük tovább (fölösleges
            # duplikált keresés lenne), de a hibakódját és a példányszámot megőrizzük.
            prev['dup_count'] = prev.get('dup_count', 1) + 1
            prev.setdefault('dup_pnp_ids', []).append(pid)
            if err_code and not prev.get('err_code'):
                prev['err_code'] = err_code
                prev['err_from_dup'] = True
                logging.info(f"[PNP] Azonos HWID másodpéldánya hibakódos ({err_code}): {n} - "
                             f"a hibakód átvéve a megtartott példányra ({hwid_clean}).")
            continue

        # A Win32_PnPEntity.PNPClass írásmódja eszközönként eltér (a hangkártyáknál pl.
        # "MEDIA" csupa nagybetűvel), ezért a besorolás KISBETŰSÍTVE hasonlít - a régi,
        # kis-nagybetű érzékeny összehasonlítás miatt minden hangeszköz a
        # "🔧 Egyéb (MEDIA)" gyűjtőbe esett a "🎵 Hangkártya (Audio)" helyett.
        pclass_l = pclass.strip().lower()
        if pclass_l == "display": cat = "🎮 Videókártya (VGA)"
        elif pclass_l == "media": cat = "🎵 Hangkártya (Audio)"
        elif pclass_l == "net": cat = "🌐 Hálózat (LAN/Wi-Fi)"
        elif pclass_l == "bluetooth": cat = "🔵 Bluetooth"
        elif pclass_l == "system": cat = "⚙️ Rendszereszköz"
        elif pclass_l == "usb": cat = "🔌 USB Vezérlő"
        elif pclass_l in ("camera", "image"): cat = "📷 Webkamera"
        elif pclass_l in ("mouse", "keyboard", "hidclass"): cat = "🖱️ Periféria"
        elif pclass_l == "biometric": cat = "🔒 Ujjlenyomat / Biometria"
        else: cat = f"🔧 Egyéb ({pclass})"

        # pclass: a nyers PNPClass megőrzése - erre épül a "gyári driver a generikus
        # helyett" osztály-szűrése (is_generic_replace_candidate); a 'cat' emberi
        # felirat, azzal szűrni törékeny lenne.
        # compat_ids: CSAK a WU-párosításhoz (_match_wu_updates_to_devices), az all_hwids-be
        # nem kerül - a katalógus a típuskódos kompatibilis azonosítókra bármit adna.
        compat = d.get("CompatibleID") or []
        dev = {"cat": cat, "name": n, "id": hwid_clean, "pnp_id": pid,
               "all_hwids": hwids_list, "err_code": err_code, "pclass": pclass,
               "compat_ids": [compat] if isinstance(compat, str) else list(compat)}
        seen_hwids[hwid_clean] = dev
        devices.append(dev)
    # A deduplikálás LISTÁT SZŰKÍT, tehát meg kell mondania, mit vont össze - különben egy
    # "eltűnt az egyik hálókártyám" bejelentés visszakövethetetlen (lásd CLAUDE.md).
    merged = [(d['name'], d['dup_count']) for d in devices if d.get('dup_count')]
    if merged:
        logging.info(f"[PNP] {len(devices)} eszköz a szűrés után; azonos HWID-ű példányok "
                     f"összevonva: {merged}")
    else:
        logging.info(f"[PNP] {len(devices)} eszköz a szűrés után (nincs többpéldányos eszköz).")
    # A KIZÁRÁSOK okonként: összesítő INFO-n, a nevek DEBUG-on. Ez a sor a válasz arra,
    # hogy "mit NEM néztünk meg egyáltalán" - eddig ez a terepi logból hiányzott.
    total_dropped = sum(len(v) for v in dropped.values())
    if total_dropped:
        logging.info(f"[PNP] {total_dropped} eszköz kizárva a driver-keresésből "
                     f"({', '.join(f'{k}={len(v)}' for k, v in dropped.items() if v)}).")
        for reason, names in dropped.items():
            if names:
                logging.debug(f"[PNP] Kizárva ({reason}): {names}")
    return devices


def _hwid_tokens(hwid):
    """('PCI', {'VEN_1002','DEV_6811','REV_00'}) alakra bontás, vagy None, ha az azonosítónak
    nincs busz-előtagja (pl. a csupasz 'usbmmidd')."""
    s = str(hwid or '').strip().upper()
    bus, sep, rest = s.partition('\\')
    if not sep or not bus:
        return None
    toks = frozenset(t for t in rest.split('&') if t)
    return (bus, toks) if toks else None


def _hwid_matches(wu_hwid, dev_hwid):
    """Ugyanarra az eszközre vonatkozik-e a WU-csomag hardver-azonosítója és az eszközé?

    Két szabály, ÖSSZEVONVA (a token-alapú csak bővíti a találatokat, a régit nem rontja):

    1. prefix-egyezés bármelyik irányban - a `usb\\vid_046d&pid_c52b` (kompozit eszköz) és a
       `usb\\vid_046d&pid_c52b&mi_00` (interfész) egymásra illesztésére;
    2. TOKEN-RÉSZHALMAZ azonos buszon: a WU-azonosító minden tagja szerepel az eszközében.

    A 2. szabály nélkül a Windows által generált azonosítók tagsorrendje kizár valódi
    egyezéseket. Terepen bizonyított (2026-07, Win10 + Radeon R9 200): a WU
    `pci\\ven_1002&dev_6811&rev_00`-t ad, az eszköz azonosítói viszont
    `PCI\\VEN_1002&DEV_6811&SUBSYS_30001682&REV_00` / `...&CC_030000` alakúak - a SUBSYS a REV
    ELÉ ékelődik, így egyik sem prefixe a másiknak. A videokártya-driver ezért mindhárom
    körben "nem párosítható" maradt: az AutoFix TÖRÖLTE a gyári AMD drivert, majd sosem
    telepítette vissza, és a gép a Microsoft alap videokártya-driverén maradt - hibakód
    nélkül, tehát az összefoglaló is tisztának látta. Ugyanez érinti a `&cc_` osztály-szintű
    csomagokat is (előző terepi gép: `pci\\ven_1002&cc_040300`, amdafd.inf).

    Busz-előtag NÉLKÜLI azonosítónál (pl. 'usbmmidd') CSAK a pontos egyezés számít: ezek
    olyan rövidek, hogy bármilyen lazább szabály hamis találatot adna."""
    w = str(wu_hwid or '').strip().upper()
    d = str(dev_hwid or '').strip().upper()
    if not w or not d:
        return False
    if w == d:
        return True
    wt = _hwid_tokens(w)
    dt = _hwid_tokens(d)
    # Busz-előtag NÉLKÜLI azonosító (pl. 'usbmmidd'): csak a fenti pontos egyezés számít.
    # A korábbi kód itt még egy nyers string-prefixet is elfogadott, ami pont az ellen
    # hatott, amit a docstring ígér: az 'USB' így illeszkedett az 'USBMMIDD'-re.
    if not wt or not dt or wt[0] != dt[0]:
        return False
    # ALSÓ KORLÁT: a szűkebb azonosítónak legalább 2 tokenesnek kell lennie. Egyetlen
    # tokenes azonosító (pl. 'PCI\VEN_8086') különben a gép ÖSSZES Intel PCI-eszközére
    # illeszkedne - részhalmazként ÉS prefixként is -, és a csomag egy tetszőleges
    # eszközhöz rendelődne. Rossz telepítést ez nem okoz (a pnputil úgyis ellenőrzi az
    # alkalmazhatóságot), viszont a downgrade-védelem és a "telepítve: X" kijelzés a
    # ROSSZ eszköz adatait nézné. A terepen bizonyított esetek mind 2+ tokenesek:
    # ven+dev+rev (R9 200), ven+cc (amdafd), vid+pid (USB kompozit).
    if min(len(wt[1]), len(dt[1])) < 2:
        return False
    # Részhalmaz MINDKÉT irányban: a WU-azonosító lehet általánosabb (ven+dev vs.
    # ven+dev+subsys+rev), de lehet specifikusabb is (a kompozit USB-eszköz szülője
    # A HID-KOLLEKCIÓ LÁNCA (&COL..) NEM RÉSZHALMAZ-SZERŰEN VISELKEDIK, ÉS EZ HALMAZKÉNT
    # LÁTHATATLAN (2026-09-03, terepen bizonyítva, HP EliteDesk + Alps UltraNav):
    #
    #   INF:    HID\VID_044E&PID_1212&COL02          tokenek: {VID_044E, PID_1212, COL02}
    #   eszköz: HID\VID_044E&PID_1212&COL02&COL02    tokenek: {VID_044E, PID_1212, COL02}
    #
    # A halmaz KIEJTI az ismétlődő COL02-t, tehát a kettő AZONOSNAK látszott - pedig két
    # KÜLÖN eszköz-csomópont: az első a touchpad-kollekció, a második a billentyűzet-
    # gyereke. A program emiatt egy "ThinkPad UltraNav driver" nevű touchpad-csomagot
    # ajánlott a billentyűzetre, minden szken után újra; a telepítés "sikerült" is (a
    # csomag felment), az eszköz viszont sosem vette át - a Windows helyesen a
    # keyboard.inf-en hagyta. A technikus ezt úgy élte meg, hogy "sose lesz minden
    # naprakész".
    #
    # A COL-lánc SORREND és DARABSZÁM szerint azonosít egy kollekciót, tehát rá csak a
    # PONTOS egyezés jó. A többi tokenre a részhalmaz-szabály változatlan - az a
    # terepen bizonyított R9-200 esetet oldja meg, azt nem szabad elrontani.
    wcol = [t for t in _hwid_token_seq(w) if t.startswith('COL')]
    dcol = [t for t in _hwid_token_seq(d) if t.startswith('COL')]
    if wcol != dcol:
        return False
    return wt[1] <= dt[1] or dt[1] <= wt[1]


def _hwid_token_seq(hwid):
    """Egy hardver-azonosító tokenjei SORRENDBEN, ismétlődésekkel együtt.

    A `_hwid_tokens` halmazt ad (a részhalmaz-szabályhoz az kell), de a HID-kollekciók
    láncát (`&COL02&COL02`) csak sorrendhelyes, ismétlődéseket megőrző lista tudja
    megkülönböztetni - lásd a `_hwid_matches` COL-szabályát."""
    s = str(hwid or '').strip().upper()
    if '\\' not in s:
        return []
    return [t for t in s.split('\\', 1)[1].split('&') if t]


def _supported_id_covers(sup_id, dev_id):
    """Lefedi-e a csomag egy (részletlap/INF) azonosítója az eszköz egy azonosítóját?

    EGYIRÁNYÚ: a csomag azonosítójának tagjai az eszközé RÉSZHALMAZÁT adják (azonos vagy
    általánosabb), azonos buszon, legalább 2 taggal (egy csupasz `PCI\\VEN_8086` minden
    Intel-eszközre illene), és a HID-kollekció lánca (`&COL..`) pontosan egyezik
    (halmazként láthatatlan - lásd `_hwid_matches`). Tiszta függvény."""
    if (sup_id or '').strip().upper() == (dev_id or '').strip().upper():
        return True          # pontos egyezés (pl. az egytagú `ACPI\AMDIF030`) mindig jó
    a, b = _hwid_tokens(sup_id), _hwid_tokens(dev_id)
    if not a or not b or a[0] != b[0] or len(a[1]) < 2:
        return False
    if ([t for t in _hwid_token_seq(sup_id) if t.startswith('COL')]
            != [t for t in _hwid_token_seq(dev_id) if t.startswith('COL')]
            and any(t.startswith('COL') for t in a[1])):
        return False
    return a[1] <= b[1]


# A CHIP SAJÁT GYÁRTÓJA: a PCI gyártókód és a katalógus-cím eleje (a kiadó neve). Csak az SMBus-szabály nézi.
_CHIP_MAKERS = {
    '8086': 'intel', '1022': 'advanced micro devices|amd', '1002': 'advanced micro devices|amd|ati technologies',
    '10de': 'nvidia', '10ec': 'realtek', '14e4': 'broadcom', '168c': 'qualcomm|atheros', '1969': 'qualcomm|atheros',
    '17cb': 'qualcomm', '14c3': 'mediatek', '1b21': 'asmedia', '1106': 'via'}


def published_by_chip_maker(title, hwid):
    """A csomagot (katalógus-cím) a `hwid`-ben megnevezett chip saját gyártója adta-e ki? Az azonosítónak
    a konkrét chipet is meg kell neveznie (`DEV_`). Ismeretlen gyártó vagy cím nélkül: nem."""
    m = re.match(r'pci\\ven_([0-9a-f]{4})&dev_[0-9a-f]{4}(?:&|$)', (hwid or '').strip().lower())
    maker = _CHIP_MAKERS.get(m.group(1)) if m else None
    return bool(maker and re.match(rf'\s*(?:{maker})\b', (title or '').lower()))


def catalog_supports_device(dev_ids, supported_ids, title=''):
    """TÁMOGATJA-E a katalógus-csomag (a részletlap azonosító-listája szerint) az ESZKÖZT?

    Visszatérés: `(igen, csak_osztalykod_azonosito)` - a második tag akkor nem üres, ha a
    csomag AZÉRT esik ki, mert az eszközre KIZÁRÓLAG osztálykódos (`&CC_`) azonosítón
    illeszkedik (a 2026-09-21-i AlpsAlpine-eset, terepi bizonyíték:
    docs/terep/kereso-katalogus-wu.md; a korábbi külön `class_code_only_match` 2026-10-11-én
    törölve, mert senki nem hívta - a szabály itt, a függvény végén él).

    UGYANAZ AZ ILLESZTÉSI SZABÁLY, MINT A WINDOWSÉ ÉS A SAJÁT INF-VIZSGÁLATUNKÉ (2026-09-26).
    A letöltés előtti szűrő eddig PONTOS SZÖVEG-egyezést nézett (`dev_ids & supported`) - a
    gyártók viszont a csomagban gyakran a csupasz `PCI\\VEN_xxxx&DEV_yyyy` alakot deklarálják,
    ami az eszköznek KOMPATIBILIS azonosítója (a `Win32_PnPEntity.HardwareID` listában nincs
    benne), és amire a Windows a drivert KÖTI is. A szűrő így szigorúbb volt a Windowsnál, és
    JÓ drivereket zárt ki letöltés előtt. Élőben mérve (ASRock B450M Pro4), mind ugyanaz:
        AMD SMBUS    2.0.0.26 fent  <- 'System Driver Update (2.0.0.29)' [2026-07-07]  KIZÁRVA
        AMD PSP 11.0 5.44 [03-16]   <- 'SecurityDevices Driver Update' [2026-06-03]    KIZÁRVA
        AMD PCI (x2)                <- '... (1.0.0.90)'                                 KIZÁRVA
    mind `pci\\ven_1022&dev_XXXX` alakú listával, amit a `_hwid_matches` (és a telepítés utáni
    `inf_package_applies`) rendben illeszkedőnek talál. A két vizsgálat ELLENTMONDOTT egymásnak.

    A részhalmaz-szabály itt a LAZÁBB irányba téved (egy más revíziós, szűkebb azonosító is
    illeszkedhet), és ez a helyes irány: egy téves MEGTARTÁS egy letöltés, amit az INF-vizsgálat
    elkap; egy téves KIZÁRÁS egy csendben elveszett driver. A COL-lánc és a 2-tokenes alsó
    korlát a `_hwid_matches`-ben marad érvényben.

    AZ SMBUS-SZABÁLY (2026-09-21, kétszer szűkítve 2026-12-23). Az SMBus-vezérlő egy BUSZ: ha egy csomag
    csak a vezérlő fajtáján (`&CC_0C05`) illik rá, az a buszra szól, nem arra, ami rajta lóg. A tapipad-
    gyártók ide adják ki az SMBus-os tapipad-csomagjukat (Synaptics, Alps, ELAN), és ebből nem derül ki,
    kinek a tapipadja van a gépben: terepen egy asztali HP és egy ThinkPad is idegen tapipad-drivert kapott.
    Ezért itt a csomag kiesik, KIVÉVE ha a chip saját gyártója adta ki (`title`). A tapipadot a saját ACPI-
    azonosítóján keressük, az SMBus-os driverét a WU a géphez célozva adja.
    MINDEN MÁS ESZKÖZNÉL A KIADÓ NEVE NEM SZÁMÍT: 404 chipen mérve idegen kiadású, csak osztálykódon illő
    csomag kizárólag az SMBus-on van. (Kiesik még, ami a chipet meg sem nevezi: `PCI\\VEN_8086&CC_0403`,
    `DEV_` nélkül - az minden ilyen fajta eszközre illene.) A szabály eredetileg minden osztálykódra vonatkozott, és ezzel az Intel
    hangbusz-driverét is kidobta (docs/terep/kereso-katalogus-wu.md, grep: `hangbusz`, `két garancia`)."""
    sup = [str(s).strip().lower() for s in (supported_ids or ()) if s]
    devs = [str(d).strip().lower() for d in (dev_ids or ()) if d]
    if not sup or not devs:
        return False, ''
    # >>> AZ ILLESZTÉS EGYIRÁNYÚ (2026-09-27, a repó tesztkészlete fogta meg). <<<
    # A 2026-09-26-i változat a `_hwid_matches`-t hívta, ami a részhalmazt MINDKÉT
    # irányban elfogadja - így az eszköz csupasz KOMPATIBILIS azonosítója
    # (`hdaudio\func_01&ven_10ec&dev_0221`) részhalmaza lett egy MÁS gépgyártónak szóló
    # `...&dev_0221&subsys_1558xxxx` azonosítónak, és a szűrő "támogatott"-nak látta a
    # Clevo/Acer-változatot - pontosan azt az esetet, AMIÉRT A SZŰRŐ ÍRÓDOTT (2026-09-03,
    # HP ALC221: a generikus csomag 149 azonosítója mind más SUBSYS). A Windows egy INF-
    # azonosítót akkor köt, ha az AZONOS az eszköz egyik azonosítójával - a csomag
    # azonosítója tehát lehet ÁLTALÁNOSABB (a csupasz VEN&DEV, a 2026-09-26-i AMD-eset -
    # ez az eszköz kompatibilis azonosítója), de SZŰKEBB és eltérő nem.
    illo = [s for s in sup if any(_supported_id_covers(s, d) for d in devs)]
    if not illo:
        return False, ''
    if (all('&cc_0c05' in s or ('&cc_' in s and '&dev_' not in s) for s in illo)
            and not any(published_by_chip_maker(title, s) for s in illo)):
        return False, sorted(illo)[0]
    return True, ''


# INF-ből kiolvasható hardver-azonosító: BUSZ\TOKEN&TOKEN... alak. A `_` megkövetelése
# zárja ki a registry-utakat (SYSTEM\CurrentControlSet\...), amikben nincs VEN_/DEV_-szerű tag.
_INF_HWID_RE = re.compile(r'\b([A-Z0-9]{2,12}\\[A-Z0-9_&\.\-]{4,})', re.IGNORECASE)


def extract_inf_hardware_ids(text):
    """Egy INF fájl szövegéből a benne felsorolt hardver-azonosítók halmaza."""
    out = set()
    for m in _INF_HWID_RE.finditer(text or ''):
        cand = m.group(1).strip().upper().rstrip('.,;')
        if '_' in cand:
            out.add(cand)
            continue
        # AZ ACPI RÖVID ALAKJA (`ACPI\AMDIF030`, `ACPI\LEN009B`) ALÁHÚZÁS NÉLKÜLI - és a fenti
        # `_` követelmény miatt eddig SOSEM jött ki az INF-ből (2026-09-26, élőben mérve az
        # 'AMD System Driver Update (3.0.5.0)' csomagon: `amdgpio3.inf` -> 0 azonosító,
        # holott a sora `%GPIO.DeviceDesc% = GPIO_Inst,ACPI\AMDIF030`). Három néma
        # következménye volt minden ACPI-eszközön (AMD GPIO/I2C, tapipadok, Intel ISH):
        # az INF-vizsgálat "nem eldönthető"-t adott, az INF-szűkítés nem működött, és az
        # újrakötés-kör a gépen lévő gyári csomagot nem párosította az eszközhöz (a
        # CLAUDE.md a T580 tapipadjánál ezt már leírta, csak javítás nélkül). A registry-
        # útvonalak (`SYSTEM\CurrentControlSet`) ettől nem jönnek be: csak az `ACPI\`
        # busz, csak a gyártókód+hexa modellkód alak.
        bus, _sep, rest = cand.partition('\\')
        if bus == 'ACPI' and _HWID_ACPI_ID_RE.match(rest):
            out.add(cand)
    return out


def _read_text_best_effort(path):
    """INF beolvasása: a fájlok hol UTF-16 LE (BOM-mal), hol BOM NÉLKÜLI UTF-16 LE/BE-ben,
    hol ANSI, hol UTF-8 kódolásúak.

    A BOM NÉLKÜLI UTF-16 ág nem elméleti: a `latin-1` fallback SOHA nem dob kivételt,
    tehát egy ilyen fájlt is "sikeresen" beolvasunk - csak épp `P\\x00C\\x00I\\x00...`
    alakban, amiben a hardver-azonosító minta nem illeszkedik, így a fájl NULLA
    azonosítót ad. Terepen (2026-07-27, RTX 3060) pont ez történt: az NVIDIA
    katalógus-csomag display-INF-je nem adott egyetlen azonosítót sem, csak a
    (sima ANSI) nvhda.inf 158 HDAUDIO-s ID-je jött át - a csomagot ezért
    "nem erre a gépre való"-ként vetettük el, és 1,1 GB letöltés ment a kukába
    (kétszer, két külön lábon). A BOM nélküli UTF-16-ot ezért felismerjük."""
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except Exception as e:
        logging.debug(f"[INF] Nem olvasható ({path}): {e}")
        return ''
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
        try:
            return raw.decode('utf-16')
        except Exception:
            pass
    # BOM nélküli UTF-16 felismerése: az INF-ek ASCII-tartalmúak, ezért UTF-16-ban minden
    # második bájt 0x00. A minta-vizsgálat az első ~4 KB páros/páratlan pozícióin fut
    # (a teljes fájl végigszámolása nagy display-INF-eknél felesleges munka lenne).
    probe = raw[:4096]
    if len(probe) >= 16:
        even_nul = probe[0::2].count(0)
        odd_nul = probe[1::2].count(0)
        half = len(probe) // 2
        for enc, nul in (('utf-16-le', odd_nul), ('utf-16-be', even_nul)):
            if half and nul >= half * 0.8:
                try:
                    return raw.decode(enc, errors='replace')
                except Exception:
                    break
    for enc in ('utf-8', 'cp1252', 'latin-1'):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return ''


def inf_package_applies(ext_dir, dev_hwids):
    """Vonatkozik-e a kicsomagolt driver-csomag EGYÁLTALÁN erre az eszközre?

    Miért kell: a katalógus a gyártó+eszköz TÖRZS-azonosítójára (SUBSYS nélkül) az adott
    chip ÖSSZES gépgyártó-specifikus változatát visszaadja, és a legfrissebb dátumú nyer -
    ami könnyen egy másik gyártó gépére szabott csomag. Terepen mérve (2026-07-25, ASRock
    B450M + Realtek ALC892): a katalógus a `HDXClevo.inf` / `HDXWHITE.inf` (Clevo-laptop)
    változatot adta 6.0.9992.1 verzióval. A pnputil ezt szó nélkül a DriverStore-ba tette
    ("Added driver packages: 4"), de a SUBSYS_18496893-as ASRock hangchipre SOHA nem
    kötötte rá - se telepítéskor, se újraindítás után. Eredmény: hamis "✅ telepítve",
    az eszköz marad a hdaudio.inf-en, és a következő láb újra letölti ugyanazt.

    Ez a függvény azt csinálja, amit a PnP is: megnézi, hogy a csomag INF-jeiben szerepel-e
    az eszköz valamelyik VALÓDI hardver-azonosítója. (Szándékosan a nyers `all_hwids`
    listával hasonlítunk, nem a keresésnél szintetizált törzs-azonosítóval - a Windows is
    az igazi ID-kre illeszt.)

    Visszatérés: True (illeszkedik), False (biztosan nem), None (nem eldönthető - nem
    találtunk értelmezhető azonosítót az INF-ekben, ilyenkor NEM blokkolunk)."""
    dev_hwids = [h for h in (dev_hwids or []) if h]
    if not dev_hwids:
        return None
    inf_ids = set()
    per_file = []          # (fájlnév, hány azonosítót adott) - a döntés bizonyítéka a logban
    for root, _dirs, files in os.walk(ext_dir):
        for fn in files:
            if fn.lower().endswith('.inf'):
                ids = extract_inf_hardware_ids(_read_text_best_effort(os.path.join(root, fn)))
                per_file.append((fn, len(ids)))
                inf_ids |= ids
    if not inf_ids:
        logging.info(f"[INF] A csomag {len(per_file)} INF-jéből egyetlen hardver-azonosítót sem "
                     f"sikerült kiolvasni - nem döntünk, a pnputil-ra bízzuk. Fájlok: {per_file[:8]}")
        return None
    for inf_id in inf_ids:
        for dh in dev_hwids:
            if _hwid_matches(inf_id, dh):
                return True

    # VÉTÓ ELŐTTI JÓZANSÁGI PRÓBA: csak akkor mondjuk ki, hogy "ez a csomag nem ennek az
    # eszköznek szól", ha egyáltalán a MEGFELELŐ INF-et olvastuk. Ha a kicsomagolt fából
    # egyetlen azonosító sem esik az eszköz saját BUSZÁRA (pl. az eszköz PCI\..., a
    # kiolvasott ID-k viszont mind HDAUDIO\...), akkor bizonyíthatóan nem a készülékhez
    # tartozó INF-et néztük - jellemzően mert a fő INF-et nem sikerült dekódolni.
    # Ilyenkor NEM vétózunk (None = eldönthetetlen): a pnputil úgyis ellenőrzi az
    # alkalmazhatóságot, a telepítés utáni kötés-ellenőrzés pedig elkapja, ha mégsem
    # kötött rá. Terepen (2026-07-27) a régi, feltétel nélküli False dobta el a
    # jogosan újabb NVIDIA display-csomagot (32.0.15.9595 > telepített 32.0.15.9186).
    # A valódi terepi rossz-csomag esetet (Clevo-változatú Realtek audio) ez NEM
    # gyengíti: ott a device is HDAUDIO\, az INF-ek is HDAUDIO\-sak - azonos busz,
    # tehát a vétó ott továbbra is életbe lép.
    dev_buses = {b for b in ((_hwid_tokens(d) or (None,))[0] for d in dev_hwids) if b}
    inf_buses = {b for b in ((_hwid_tokens(i) or (None,))[0] for i in inf_ids) if b}
    if dev_buses and not (dev_buses & inf_buses):
        logging.warning(f"[INF] A csomag INF-jei NEM az eszköz buszáról valók "
                        f"(eszköz: {sorted(dev_buses)}, INF-ekben: {sorted(inf_buses)[:6]}) - "
                        f"valószínűleg a fő INF-et nem sikerült beolvasni, ezért NEM vétózunk. "
                        f"Fájlok: {per_file[:8]}")
        return None

    logging.info(f"[INF] A csomag egyik INF-je sem illeszkedik az eszközre. "
                 f"Eszköz-ID-k: {dev_hwids[:3]} | INF-ben {len(inf_ids)} azonosító, minta: {sorted(inf_ids)[:4]} "
                 f"| INF-enként: {per_file[:8]}")
    return False


# ============================================================================
# AZ INF CÉLZOTT WINDOWS-VERZIÓJA (TargetOSVersion) - 2026-09-28
# ============================================================================
# A katalógus a "Products" oszlopban megmondja, milyen Windowsra szól egy sor, és a
# `_catalog_row_score` ebből pontoz. Csakhogy ez a címke NEM megbízható, és ezt mérés
# bizonyítja (2026-09-28, ASRock B450M Pro4, Win10 19045, a lánc terepi naplója után
# a csomagokat letöltve):
#
#   AMD SMBus 2.0.0.29 / 2.0.0.26   címke: "Windows 11 client..."   INF: NTamd64.10.0...22000  -> Win11-only
#   AMD GPIO  3.0.5.0               címke: "Windows - Client, 21H2" INF: NTamd64.10.0...22000  -> Win11-only
#   AMD GPIO  3.0.3.0               címke: "Windows 11 client..."   INF: NTamd64 (dekoráció nélkül) -> Win10-en IS jó
#
# Vagyis a címke hol átenged egy Win11-only csomagot (a "Windows - Client, version
# 21H2" a Win11 terméknév, a pontozó ezt "ismeretlennek" veszi), hol kizár egy Win10-en
# is működőt. Az egyetlen hiteles forrás maga az INF: a [Manufacturer] szekció
# dekorációja mondja meg, melyik Windows-buildre van egyáltalán driver-szekció.
#
# A terepi kár (Build 344): a lánc a WU helyes, Win10-es AMD csomagjait a katalógus
# "újabb" Win11-es csomagja javára elhalasztotta; a pnputil a Win11-es INF-et csendben
# nem rakta az eszközre (kód 259, "up-to-date on device"), a képernyőn pedig az állt,
# hogy "már naprakész" - miközben az eszköznek abban a pillanatban NEM VOLT drivere.
# Egy teljes láb múlva a WU pótolta. Ez a függvény ezt a letöltés UTÁN, a telepítés
# ELŐTT kimondja, így a telepítő a következő jelöltre léphet.

def host_os_signature():
    """A futó Windows adatai a dekoráció-összevetéshez: major, minor, build, arch, termék."""
    import sys
    import platform
    try:
        v = sys.getwindowsversion()
        major, minor, build = v.major, v.minor, v.build
        product_type = int(getattr(v, 'product_type', 1) or 1)
    except Exception:
        major, minor, build, product_type = 10, 0, 0, 1
    mach = (os.environ.get('PROCESSOR_ARCHITEW6432') or platform.machine()
            or os.environ.get('PROCESSOR_ARCHITECTURE') or '').lower()
    arch = {'amd64': 'amd64', 'x86_64': 'amd64', 'arm64': 'arm64', 'aarch64': 'arm64',
            'x86': 'x86', 'i386': 'x86', 'i686': 'x86'}.get(mach, mach)
    return {'major': major, 'minor': minor, 'build': build, 'arch': arch,
            'product_type': product_type}


def _inf_int(s):
    """Egy dekoráció-mező egész értéke (a ProductType hexában is állhat), vagy None."""
    s = (s or '').strip()
    if not s:
        return None
    try:
        return int(s, 0)
    except ValueError:
        try:
            return int(s, 16)
        except ValueError:
            return None


def inf_decoration_applies(dec, host):
    """Illik-e egy [Manufacturer] dekoráció a futó Windowsra?

    Alak: NT[Architektúra][.[OSMajor][.[OSMinor][.[ProductType][.[SuiteMask][.[BuildNumber]]]]]]
    pl. `NTamd64`, `NTamd64.10.0...22000`, `NTx86.6.1`. True / False / None (nem NT-alakú,
    nem értelmezhető - ilyenkor NEM vétózunk)."""
    d = (dec or '').strip().lower()
    if not d.startswith('nt'):
        return None
    parts = d[2:].split('.')
    arch = parts[0]
    if arch and host.get('arch') and arch != host['arch']:
        return False
    major = _inf_int(parts[1]) if len(parts) > 1 else None
    minor = _inf_int(parts[2]) if len(parts) > 2 else None
    ptype = _inf_int(parts[3]) if len(parts) > 3 else None
    build = _inf_int(parts[5]) if len(parts) > 5 else None
    if major is not None:
        if (major, minor or 0) > (host.get('major', 0), host.get('minor', 0)):
            return False
    if ptype is not None and host.get('product_type') and ptype != host['product_type']:
        # 1 = munkaállomás, 2/3 = szerver: egy szerver-szekció kliensen nem érvényes.
        return False
    if build is not None and build > host.get('build', 0):
        return False
    return True


def _inf_sections(text):
    """Egy INF szekciói: {kisbetűs név: szekció-szöveg}."""
    out, cur, buf = {}, None, []
    for line in (text or '').splitlines():
        m = re.match(r'\s*\[([^\]]+)\]', line)
        if m:
            if cur is not None:
                out[cur] = '\n'.join(buf)
            cur, buf = m.group(1).strip().lower(), []
            continue
        if cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = '\n'.join(buf)
    return out


def inf_os_applicable(ext_dir, dev_hwids, host=None):
    """Van-e a kicsomagolt csomagban ERRE A WINDOWS-VERZIÓRA szóló driver-szekció az
    eszközhöz? (Lásd a blokk-kommentet: a katalógus OS-címkéje nem megbízható.)

    Visszatérés: (verdikt, indoklás)
      True  - az eszköz azonosítója egy erre a Windowsra érvényes models-szekcióban áll;
      False - az eszköz azonosítója CSAK olyan szekciókban áll, amelyek dekorációja más
              (újabb) Windowsra szól - a pnputil erre sosem fog rákötni;
      None  - nem eldönthető (az eszköz nem szerepel, nincs [Manufacturer], vagy van
              dekoráció nélküli szekció is): ilyenkor NEM vétózunk, ugyanaz az elv, mint az
              `inf_package_applies` None-jánál."""
    dev_hwids = [h for h in (dev_hwids or []) if h]
    if not dev_hwids or not ext_dir:
        return None, 'nincs eszköz-azonosító'
    host = host or host_os_signature()
    applicable, inapplicable, unknown = [], [], []
    for root, _dirs, files in os.walk(ext_dir):
        for fn in files:
            if not fn.lower().endswith('.inf'):
                continue
            secs = _inf_sections(_read_text_best_effort(os.path.join(root, fn)))
            mf = secs.get('manufacturer')
            if not mf:
                continue
            for line in mf.splitlines():
                line = line.split(';', 1)[0].strip()
                if '=' not in line:
                    continue
                parts = [p.strip() for p in line.split('=', 1)[1].split(',') if p.strip()]
                if not parts:
                    continue
                models, decs = parts[0].lower(), parts[1:]
                targets = [(models + '.' + d.lower(), d) for d in decs] if decs else [(models, None)]
                for sec_name, dec in targets:
                    ids = extract_inf_hardware_ids(secs.get(sec_name, ''))
                    if not any(_hwid_matches(i, dh) for i in ids for dh in dev_hwids):
                        continue
                    verdict = inf_decoration_applies(dec, host) if dec else None
                    label = f"{fn}: [{sec_name}]"
                    if verdict is True:
                        applicable.append(label)
                    elif verdict is False:
                        inapplicable.append(f"{fn}: {dec}")
                    else:
                        unknown.append(label)
    host_txt = f"Windows {host.get('major')}.{host.get('minor')} build {host.get('build')} {host.get('arch')}"
    if applicable:
        return True, f"{host_txt} - illeszkedő szekció: {applicable[:3]}"
    if unknown:
        return None, f"dekoráció nélküli / nem értelmezhető szekció: {unknown[:3]}"
    if inapplicable:
        return False, f"az eszköz csak más Windowsra szóló szekcióban áll ({host_txt}): {inapplicable[:4]}"
    return None, 'az eszköz egyik models-szekcióban sem szerepel'


def _pnp_prefix_match(wu_hwid, dev_pnp):
    """A WU-azonosító az eszköz PÉLDÁNY-azonosítójának eleje-e - TAG-HATÁRON, legalább 2 taggal.

    Ez a tartalék-egyezés azokra az eszközökre kell, amiknek üres a HardwareID-listája (a
    példány-azonosító viszont tartalmazza a hardver-azonosítót). A régi alak egy NYERS
    `startswith` volt, mindkét irányban - vagyis pont azt a hibát hozta vissza, amit a
    `_hwid_matches` 2026-07-ben kijavított: egy `PCI\\VEN_8086` a gép ÖSSZES Intel
    PCI-eszközére illeszkedett volna, a `PCI\\VEN_8086&DEV_A1` pedig a `DEV_A123`-ra is (a
    tag KÖZEPÉN vágva). A csomag így egy tetszőleges eszközhöz rendelődhetett, és a
    "telepítve: X" kijelzés meg a downgrade-védelem a ROSSZ eszköz adatait nézte.
    A fordított irány (`wu_hwid.startswith(dev_pnp)`) sosem lehetett valódi egyezés: a
    példány-azonosító mindig HOSSZABB a hardver-azonosítónál."""
    w = str(wu_hwid or '').strip().upper()
    d = str(dev_pnp or '').strip().upper()
    if not w or not d or not d.startswith(w):
        return False
    if len(d) > len(w) and d[len(w)] not in ('\\', '&'):
        return False
    wt = _hwid_tokens(w)
    return bool(wt) and len(wt[1]) >= 2


def wu_hardware_ids(wu):
    """A WU-ajánlat ÖSSZES hardver-azonosítója, a „fő” elöl (2026-12-23, Lenovo 20Q1, Build 470).

    A WUA `DriverHardwareID`-je csak EGY a csomaghoz illő eszközök közül, és keresésenként más lehet
    (terep: ugyanaz az UpdateID 9d84 / 9dbc / 9dbf). A lista jelen nem lévő eszközt is tartalmaz: vándorló
    SSD-n a „fő” azonosító egy MÁSIK gépé, és az ajánlat némán kiesett. A teljes lista a
    `WindowsDriverUpdateEntries`-ből jön (`HardwareIDs`)."""
    out = []
    for v in ((wu or {}).get('HardwareID'), (wu or {}).get('HardwareIDs')):
        for h in ([v] if isinstance(v, str) else v or []):
            if h and str(h).upper() not in [o.upper() for o in out]:
                out.append(str(h))
    return out


def _wu_ids_on_device(ids, dev):
    """Az `ids` közül azok, amelyek a HWID-szabály szerint erre az eszközre illenek."""
    dev_ids = [str(h).upper() for h in dev.get('all_hwids') or []]
    pnp = (dev.get('pnp_id') or '').upper()
    return [h for h in ids if any(_hwid_matches(h.upper(), d) for d in dev_ids) or _pnp_prefix_match(h, pnp)]


def _match_wu_updates_to_devices(wu_results, devices, exclude_uids=None):
    """WU-találatok párosítása a jelenlévő eszközökhöz. A "legjobb mindkettőből" logika:
    - elsődlegesen HWID-egyezés (`_hwid_matches`: prefix VAGY azonos buszon token-részhalmaz;
      a substring-egyezés rövid HWID-knél - pl. "usbmmidd" - hamis találatot adhat),
    - utána az eszköz kompatibilis azonosítója, CSAK pontos egyezéssel (`compat_ids`),
    - tartalékként cím<->eszköznév egyezés (az AutoFix módszere - e nélkül a SoftwareComponent
      típusú csomagok, pl. Realtek szolgáltatások, sosem párosulnak, mert nincs a jelenlévő
      eszközökhöz köthető HWID-jük).
    Egy WU-csomag legfeljebb egyszer szerepel (UpdateID szerint deduplikálva), de egy eszközhöz
    több csomag is tartozhat. A párosítatlan (ghost) találatok kimaradnak.
    A `candidates` MINDEN eszköz, amelyre a csomag a legerősebb egyezési szinten illik (2026-12-22):
    korábban csak az első maradt meg, és ha azon már fent volt a driver, a csomag "már telepítve"
    címkével kiesett, miközben a másik, driver nélküli eszköznek is kellett volna. Hogy melyiküknek
    kell, azt a telepített driverek ismeretében a `wu_match_target_device` dönti el.
    Visszatérés: [{'uid', 'title', 'device', 'candidates'}] lista."""
    exclude_uids = exclude_uids or set()
    matches = []
    seen_uids = set()
    unmatched = []
    for wu in wu_results:
        uid = wu.get('UpdateID')
        if not uid or uid in exclude_uids or uid in seen_uids:
            continue
        hwids = wu_hardware_ids(wu)
        hwids_upper = [h.upper() for h in hwids]
        title = wu.get('Title', '') or ''

        found = [dev for dev in devices if _wu_ids_on_device(hwids, dev)]
        if found and len(hwids) > 1 and not any(_wu_ids_on_device(hwids[:1], dev) for dev in found):
            logging.info(f"[WU-MATCH] '{title}': a WU által kiemelt azonosító ({hwids[0]}) nincs a gépben, a csomag "
                         f"másik bejegyzése viszont igen: {found[0].get('name')} {_wu_ids_on_device(hwids, found[0])}")

        if not found:
            # KOMPATIBILIS AZONOSÍTÓ, PONTOS egyezéssel (2026-11-24, Dell G15 5530): a WU a
            # "HID PCI Minidriver for ISS"-t `{dea5…436}\ish_miniport`-ra ajánlotta, ami az
            # Intel_Sensor_00 (`{…436}\Vid_8087&Pid_0AC2`, kód 28) kompatibilis azonosítója -
            # HardwareID-ként nincs meg, így 2 láncon át minden körben némán kiesett. A Windows
            # is pontos egyezéssel köt kompatibilis azonosítóra, ezért itt nincs token-szabály.
            for dev in devices:
                if any(str(c).upper() in hwids_upper for c in dev.get('compat_ids') or []):
                    found.append(dev)

        if not found:
            w_title = title.lower()
            for dev in devices:
                n_lower = (dev.get('name') or '').lower()
                if n_lower and n_lower != "ismeretlen eszköz" and len(n_lower) > 3 and \
                   (n_lower in w_title or w_title in n_lower):
                    found.append(dev)

        if found:
            seen_uids.add(uid)
            matches.append({'uid': uid, 'title': title, 'candidates': found,
                            'device': next((d for d in found if d.get('err_code')), found[0])})
        else:
            unmatched.append(f"{title} {hwids[:4]}{f' (+{len(hwids) - 4})' if len(hwids) > 4 else ''}")
    if unmatched:
        # Rule 0: a kiesett ajánlatot is meg kell nevezni (enélkül derült ki csak a
        # forrásból, hogy a szenzor drivere minden körben felajánlva volt).
        logging.info(f"[WU-MATCH] {len(unmatched)} WU-ajánlat nem párosítható jelenlévő eszközhöz, "
                     f"kimarad: {unmatched}")
    return matches


_ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _iso_date_or_none(s):
    """'yyyy-MM-dd' formátumú dátum-string vagy None. Az ilyen stringek sima
    string-összehasonlítással helyesen rendeződnek, nem kell datetime."""
    s = (s or '').strip()[:10]
    return s if _ISO_DATE_RE.match(s) else None


def _is_inbox_driver(inst):
    """Windows-beépített (inbox) generikus driver-e a MOST telepített driver? A
    _get_installed_driver_info egy elemét kapja ({'version','date','provider','inf'}).

    Két, egymást erősítő jel alapján döntünk:
    - a published INF NEM oemXX.inf: a third-party (DriverStore-ba publikált) csomagok
      mindig oemNN.inf néven futnak, a beépítettek a saját nevükön (hdaudio.inf, pci.inf);
    - a szolgáltató a Microsoft.

    Ha egyik adat sincs meg (régi/hibás lekérdezés), False-t adunk: inkább maradjon a
    korábbi, dátum-alapú viselkedés, mint hogy egy valódi downgrade átcsússzon."""
    inf = (inst.get('inf') or '').strip().lower()
    provider = (inst.get('provider') or '').strip().lower()
    if inf:
        return not re.match(r'^oem\d+\.inf$', inf)
    if provider:
        return provider.startswith('microsoft')
    return False


# ============================================================================
# "GYÁRI DRIVER A GENERIKUS HELYETT" - eszköz-kiválasztás
#
# Kiindulás (terepen mért, 2026-07-24): egy hibátlanul lefutott AutoFix után az
# alaplapi hang a Microsoft generikus `hdaudio.inf`-jén, a LAN pedig az inbox
# `rtcx21x64.inf`-en (provider: Microsoft) futott - miközben a Microsoft Update
# Catalogban ott volt hozzájuk a chipgyártó saját csomagja (Realtek MEDIA 6.0.9992.1
# és Realtek Net 10.79.50.1003). A WU Agent ezeket nem ajánlja fel, mert szerinte a
# jelenlegi driver megfelelő - a katalógusban viszont elérhetők.
#
# Ezt a kiválasztást a MANUÁLIS SZKEN és az AUTOFIX is ezen az egy függvényen
# keresztül végzi (mark_generic_replace_candidates), hogy a két út garantáltan
# ugyanazokat az eszközöket találja meg - a különbség csak az, hogy a manuális
# szken listázza és a szerelő dönt, az AutoFix pedig magától telepíti.
# ============================================================================

# OSZTÁLY-SZŰRÉS: 2026-07-28-tól NINCS (explicit user decision - "ITT IS MINDENT
# KERESSEN, kivéve amit checkboxszal nem engedek").
#
# Ez a kör korábban KÉT osztálylistával dolgozott: egy szűk engedélyező whitelisttel
# (16 osztály) és egy tiltólistával. Mindkettő megszűnt, mert a termék szabálya közben
# egységes lett: a gép MINDEN hardvere kapjon drivert, és pontosan KÉT kivétel legyen -
# a tároló és a firmware (2026-09-02 óta a program RÖGZÍTETT szabálya, korábban két,
# alapból kikapcsolt jelölőnégyzet), illetve ami fogalmilag
# nem hardver (WU_SCAN_IGNORED_CLASSES, a lánc legelején). A whitelist ezt bontotta meg:
# egy gyári driveren futó NYOMTATÓ, billentyűzet vagy USB-vezérlő hiába volt a
# Windows generikus driverén, ez a kör meg sem kérdezte rá a katalógust - miközben
# ugyanez az eszköz a 4. körben (mély szken) már bekerült volna, ha épp gyári driveren
# futott volna. Ugyanaz az eszköz tehát AZÉRT nem kapott jobb drivert, mert ROSSZABB
# driveren futott. Ez volt a régi felállás legnehezebben védhető pontja.
#
# AMI MARADT, és miért NEM osztályszűrés:
#  - a tároló és a firmware: ugyanaz a KÉT JELÖLŐNÉGYZET vezérli, mint a WU-utat és a
#    mély szkent (STORAGE_RISK_CLASSES / FIRMWARE_RISK_CLASSES, lentebb). A szerelő EGY
#    döntést hoz a tárolódriverekről, nem forrásonként külön - ez már 2026-07-27-én is
#    explicit döntés volt, csak ez a kör maradt ki belőle;
#  - a busz-enumerátor INF-ek (GENERIC_REPLACE_BLOCKED_INFS) és a gyártó-kódos HWID
#    követelménye: ezek nem azt mondják meg, hogy MILYEN hardvert nem szabad
#    driverezni, hanem azt, hogy hol NINCS MIT KERESNI (PCI-híd, ACPI-csomópont: ezekhez
#    gyári csomag nem létezik, a lekérdezés csak hálózati kör). Ugyanez a két szűrő él a
#    4. körben is.
#
# FIGYELEM a tárolóra, ha a felhasználó ENGEDÉLYEZI: ezen a körön SZÁNDÉKOSAN nincs
# verzió-összehasonlítás (lásd _catalog_find_driver), vagyis bejelölt tároló-checkbox
# mellett ez az ág a Microsoft beépített NVMe/AHCI driverét cserélheti gyárira. A
# rollback-háló (_verify_generic_replacements) ezt NEM tudja megfogni, mert a hiba a
# KÖVETKEZŐ bootnál jelentkezik (INACCESSIBLE_BOOT_DEVICE). Pontosan ezért van a
# checkbox alapból KI, és pontosan ezt mondja ki a RISKY_CLASS_WARNING szövege is
# (helyreállító média kell hozzá) - a felhasználó tájékozottan vállalja.

# CSAK A ZÁRÓ JELENTÉSHEZ (_emit_driver_health) - SOHA NEM A KERESÉSHEZ.
#
# Windows-beépített busz-, enumerátor-, beviteli- és szoftvereszköz-INF-ek. Az ezeken futó
# eszközökre a katalógust TOVÁBBRA IS megkérdezzük (a keresésnek nincs INF-szűrője), de a
# záró "gyári driver jobb lenne" listára nem kerülnek fel, mert nincs mögöttük teendő:
# PCI-hídhoz, DMA-vezérlőhöz, WAN Miniporthoz vagy HID-egérhez gyári csomag nem létezik.
#
# Miért van rá szükség: 2026-07-28-án a keresésből kikerültek az osztály- és INF-szűrők, és
# a jelentés - ami ugyanazt a feltételt használta - terepi futásban 87 sort írt ki
# "gyári driver jobb lenne" címmel (PCI-hidak, rendszeridőzítő, WAN Miniportok), miközben
# az "ez így helyes" rovatba 5 eszköz került. A szerelő ebből nem tudja kiszedni azt a
# 1-2 sort, ami tényleg teendő. Ugyanezt egy korábbi mérés is megmutatta (42-ből 40 zaj).
#
# NEM szerepel a listán a hdaudio.inf és a monitor.inf: a generikus driveren maradt
# hangchip és a "Generic PnP Monitor" a két LEGFONTOSABB teendő - előbbihez az alaplapgyártó
# ad drivert, utóbbihoz a gyári monitor-INF (és vele a gyári ICC színprofil).
HEALTH_REPORT_SKIP_INFS = {
    # busz- és rendszer-enumerátorok
    'pci.inf', 'machine.inf', 'acpi.inf', 'hal.inf', 'msisadrv.inf', 'isapnp.inf',
    'swenum.inf', 'umbus.inf', 'compositebus.inf', 'vdrvroot.inf', 'msports.inf',
    'hdaudbus.inf', 'ksfilter.inf', 'audioendpoint.inf', 'usbhub3.inf', 'usbxhci.inf',
    'usb.inf', 'kdnic.inf', 'ndisvirtualbus.inf', 'spaceport.inf', 'volmgr.inf',
    'volume.inf', 'volsnap.inf', 'disk.inf', 'mshdc.inf', 'uaspstor.inf',
    'mssmbios.inf', 'wmiacpi.inf', 'uefi.inf', 'c_firmware.inf', 'cpu.inf',
    'chargearbitration.inf', 'rdpbus.inf', 'tpm.inf', 'acpipagr.inf', 'umpass.inf',
    'sdbus.inf', 'battery.inf', 'cmbatt.inf',
    # beviteli eszközök: a gyártók ide SZOFTVERT adnak (Synapse, Logi Options), nem drivert
    'input.inf', 'msmouse.inf', 'keyboard.inf', 'hidserv.inf', 'hidclass.inf',
    'hidusb.inf', 'hidi2c.inf', 'hidbth.inf',
    # USB-s headset HID-fele (hangerő/némítás gombok). Mérve a dev gépen: a Creative
    # headset `hidtelephonydriver.inf`-en fut, és e nélkül egyedüli HID-eszközként bent
    # maradt a záró jelentésben - pedig ez a HELYES driver, gyári alternatíva nincs.
    'hidtelephonydriver.inf',
    # Microsoft osztály-driverek, amikhez gyári alternatíva nem létezik
    'usbstor.inf', 'cdrom.inf', 'wpdfs.inf', 'wpdmtp.inf',
    # Precíziós érintőpárna/érintőképernyő beállító-kollekciója („Microsoft Input Configuration Device”):
    # a Windows része, gyári driver nincs hozzá (2026-12-23, Lenovo 20Q1: hibátlan gépen egyetlen teendőként).
    'mtconfig.inf',
    # HID-érzékelőgyűjtemény (a szenzorhub szabványos HID-felülete) és az Intel energiaellátási beépülő modul
    # (ACPI\INT33A1): mindkettő a Windows része, a gyári csomag a szenzorhubé, ill. nincs (2026-12-23, Dell
    # G15 5530: hibátlan gépen teendőként; a katalógusban egyik azonosítójukra sincs sor, élőben is mérve).
    'sensorshidclassdriver.inf', 'intelpep.inf',
    # Intel Platform Monitoring (PCI\VEN_8086&DEV_9A0D): az egyetlen gyári csomag az 1968-ra dátumozott
    # elnevező chipset-INF, ami a Windows driverével szemben mindig veszít (2026-12-23, HP 830 G8).
    'intelpmt.inf',
    # USB-C UCSI (ACPI\USBC000): a firmware-ben megvalósított UCSI-hoz a Microsoft drivere
    # A driver. Terepen (2026-11-10, HP ProDesk 600 G5): egyetlen sorként állt a "gyári
    # driver jobb lenne" listán, a katalógus az ACPI\USBC000-ra 3 lábon sem adott semmit.
    'ucmucsiacpiclient.inf',
    # szoftver-eszközök és WAN miniportok: nincs mögöttük fizikai hardver
    'c_swdevice.inf', 'netrasa.inf', 'netavpna.inf', 'netsstpa.inf', 'netloop.inf',
    'vwifibus.inf', 'netvwifibus.inf', 'basicrender.inf', 'printqueue.inf',
}


def no_source_is_actionable(entry):
    """VALÓDI TEENDŐ-e a "erre az eszközre nincs való katalógus-csomag" kimenetel?

    A katalógus-telepítő `no_source` tételeire hívjuk (mezők: `inbox_now`, `hwid`,
    `installed_inf`). Tiszta függvény, hogy offline tesztelhető legyen.

    KÉT SZŰRÉS, ÉS MINDKETTŐT EGY-EGY KONKRÉT, KÉPERNYŐN LÁTHATÓ ELLENTMONDÁS
    KÉNYSZERÍTETTE KI (2026-09-08, terepi napló, ASRock B450M Pro4 / Build 304):

      1) MÁR GYÁRI DRIVEREN FUT (`inbox_now` hamis). Terepen ugyanaz a lánc 23:05:38-kor
         felrakta a Realtek 6.0.9136.1-et ("gyári driver működik"), majd a KÖVETKEZŐ lábon
         ugyanarra az eszközre kiírta, hogy "NINCS megfelelő csomag ... a gyártó saját
         driver-oldaláról kell". A kereső naplója meg is mondja, miért: "a gép saját
         kulcsán nincs újabb (6.0.9136.1 <= telepített 6.0.9136.1)". A program tehát a
         SAJÁT, SIKERES MUNKÁJÁT jelentette hiányosságként.

      2) A ZÁRÓ EGÉSZSÉGJELENTÉS UGYANEZT AZ ESZKÖZT SZÁNDÉKOSAN NEM SOROLJA FEL.
         Terepen a `PCI standard ISA bridge` a `machine.inf`-en fut (rajta van a
         HEALTH_REPORT_SKIP_INFS listán), így a katalógus-kör "menj a gyártó oldalára"
         teendőt írt ki rá, a lánc végi jelentés viszont - helyesen - meg sem említette.
         Ugyanaz a "két lista ellentmond egymásnak ugyanarról a gépről" hiba, amit az
         AOC-monitor esete után a CLAUDE.md már rögzít. A feltételek szándékosan
         megegyeznek a `_health_report_worth_listing`-ével (típuskódos azonosító +
         Windows busz-/beviteli INF), hogy a két képernyő ne mondhasson mást.

    AMIT EZ NEM CSINÁL: nem rejt el semmit. A ki nem írt tételek a naplóba nevesítve,
    okkal mennek ki, és a tételes mérleg ("🚫 Nincs hozzá való csomag") a képernyőn is
    felsorolja őket - csak a "TEENDŐ" figyelmeztetésbe nem kerülnek bele.

    DRIVER NÉLKÜLI ESZKÖZ (`no_driver`, 2026-09-28): az mindig valódi teendő - eddig a
    telepítő az ilyet "már gyári driveren fut"-ként (`inbox_now` hamis) adta át, és így
    kiesett a figyelmeztetésből.
    """
    entry = entry or {}
    if entry.get('no_driver'):
        return is_specific_hwid(entry.get('hwid') or entry.get('pnp_id') or '')
    if not entry.get('inbox_now'):
        return False
    if not is_specific_hwid(entry.get('hwid') or entry.get('pnp_id') or ''):
        return False
    return (entry.get('installed_inf') or '').strip().lower() not in HEALTH_REPORT_SKIP_INFS


# ===== ALAPLAPI PORT, AMIBE NINCS BEDUGVA SEMMI: EZ NEM HIBA =====================
#
# Terepen mérve (2026-09-21, HP EliteDesk 800 G2 SFF). A gép minden szken után két
# "hibás eszközt" jelentett, minden újraindítás után újra:
#
#     ACPI\PNP0F13\4&1EA8F989&0   PS/2-kompatibilis egér        Code 24  [msmouse.inf]
#     ACPI\HPQ8001\4&1EA8F989&0   Szabványos PS/2 billentyűzet  Code 24  [keyboard.inf]
#
# Élőben mérve mindkettőre: `enumerator = ACPI`, a szülő a `PCI\VEN_8086&DEV_A146` LPC
# vezérlő, a szolgáltatás `i8042prt`. Vagyis az ALAPLAP FIRMWARE-E deklarálja a két PS/2
# portot, és a Windows MINDEN RENDSZERINDÍTÁSKOR újra létrehozza hozzájuk a csomópontot.
# A gépen USB billentyűzet/egér van, a portokba nincs bedugva semmi, ezért az `i8042prt`
# nem tudja elindítani őket -> Code 24, örökre. EZ NEM HIBA, ÉS NEM IS TEENDŐ: nincs
# olyan mozdulat a program keretein belül, ami megszüntetné.
#
# UGYANAZON A GÉPEN MÉRVE: 97 eszközből PONTOSAN 2 volt hibakódos, és MINDKETTŐ ez -
# vagyis a gép valójában hibátlan volt, a program mégis két teendőt írt ki, minden egyes
# szken után. A felhasználó szavaival: *"ott van a teendőmben ez a szar, holott ez nyilván
# nem egy teendő"*.
#
# >>> EZ A KORÁBBI (UGYANAZNAPI) MEGOLDÁS VISSZAVONÁSA. <<< Az első válaszom az volt, hogy
# a sor MARAD a hibás eszközök közt, csak más szöveget és egy "🔌 alaplapi port" jelzést
# kap, a "Szellem törlése" gomb pedig eltűnik róla. Az a javítás igaz dolgot mondott, de a
# ROSSZ KÉRDÉSRE válaszolt: a technikusnak nem magyarázat kellett arról, miért nem lehet
# megjavítani valamit, hanem az, hogy ne is kerüljön a teendői közé. Egy piros sor, ami
# mellé oda van írva, hogy "hagyd figyelmen kívül", továbbra is elolvasandó sor.
#
# A HATÁR SZÁNDÉKOSAN SZŰK, és mindkét fele kell:
#   - CSAK a Code 24 (CM_PROB_DEVICE_NOT_THERE = a készülék nincs a gépben). Minden más
#     hibakód valódi hiba, akkor is, ha ACPI-eszközön van.
#   - CSAK az `ACPI\` enumerátor, mert a firmware deklarálja újra minden bootkor. Egy
#     kihúzott USB/HID/PCI eszköz maradványa (`USB\`, `HID\`, `PCI\`) TÉNYLEG törölhető és
#     tényleg eltűnik tőle - az marad a hibás eszközök közt, a "👻 Szellem törlése"
#     gombbal együtt.
#
# AMIT EZ NEM CSINÁL: NEM zárja ki az eszközt a driver-keresésből. A `problem_devs` ág
# (katalógus-kör) és a szken eszközlistája érintetlen - lásd a CLAUDE.md "MINDEN ESZKÖZ
# KAPJON DRIVERT" szabályát -, itt kizárólag a HIBA-JELENTÉS szűkül. És a naplóban minden
# ilyen eszköz nevesítve marad (Rule 0), tehát egy terepi kérdés utólag is megválaszolható.
def firmware_declared_port(pnp_id, code):
    """Firmware (ACPI) által deklarált, ÜRES port-e - vagyis NEM hiba és nem teendő?

    Tiszta függvény (offline tesztelhető). Három fogyasztó hívja, szándékosan ugyanezt:
    a kézi szken hiba-listája (`app/gui/hwscan.py`), az 1 kattintásos fix záró jelentése
    (`app/gui/autofix.py`) és a gép-térkép hibaszámlálója (`app/machinemap_core.py`).
    Ha a három külön döntene, ugyanarról a gépről mondanának mást - ez a projekt
    legrégebbi visszatérő hibája.
    """
    return int(code or 0) == 24 and str(pnp_id or '').upper().startswith('ACPI\\')


# TÖRÖLT SZŰRŐK (2026-07-28) - ne kerüljenek vissza eszköz-szűrőként.
#
# Itt állt két konstans, amit MINDKÉT katalógus-kör (generikus csere és mély szken)
# használt eszközök kizárására:
#   _VENDOR_HWID_RE            - csak gyártó-kódos HWID-jű eszközre kerestünk;
#   GENERIC_REPLACE_BLOCKED_INFS - Windows busz-enumerátor INF-en futó eszköz kimaradt
#                                  (pci.inf, machine.inf, cpu.inf, usbxhci.inf, ...).
# Az indoklásuk az volt, hogy "ezekhez úgysem létezik gyári driver". MÉRÉSSEL megdőlt:
# amint a generikus-csere kör szűrők nélkül futott, a machine.inf-en ülő "Alaplap
# erőforrásai" csomópontra megjött az Intel System 11.7.0.1019, a HD Audio VEZÉRLŐRE
# pedig az Intel System 9.21 - két valódi, addig elrejtett chipset-driver.
#
# Amitől ténylegesen védtek (más gyártó csomagja egy általános azonosítón át), azt most
# a keresőKULCS szintjén oldjuk meg: lásd is_specific_hwid alább. Az a helyes hely -
# az eszközt nem kizárni kell, hanem nem szabad TÍPUSKÓDDAL kérdezni rá.
#
# A MONITOR\ ág, ami a _VENDOR_HWID_RE-ben külön kivétel volt (MONITOR\ACI27FA: nincs
# benne VEN_/VID_, mégis pontosan egy gyártót+típust azonosít), az is_specific_hwid-ben
# él tovább.


# ÁLTALÁNOS (típus-szintű) hardver-azonosítók felismerése. Ezek nem EGY eszközt
# azonosítanak, hanem egy eszköz-FAJTÁT, és a Microsoft Update Catalog ilyen kulcsra
# BÁRMELYIK gyártó arra a fajtára szánt csomagját visszaadja.
#
# Terepen mérve (2026-07-28, Intel Q170 alapú HP gép), miután a 3. körből kikerült az
# eszköz-szintű szűrés:
#   Kommunikációs port (COM2)   ACPI\PNP0501       -> "LG Electronics - Ports" csomag
#   USB-gyökérhub (USB 3.0)     USB\ROOT_HUB30     -> "AMD - USB" csomag EGY INTEL GÉPRE
#   PCI Express-gyökér komplex  ACPI\PNP0A08       -> "AMD - System" csomag, szintén
# Az USB-hub esete a legtanulságosabb: az eszköznek VAN Intel-specifikus azonosítója is
# (USB\ROOT_HUB30&VID8086&PIDA12F), csak épp az általános kulcsról behozott AMD-csomag
# dátuma frissebb volt, és a sorválasztás azt hozta ki győztesnek.
#
# A megoldás NEM az eszköz kizárása (minden eszközre keresünk, ez a termék szabálya),
# hanem az, hogy TÍPUSKÓDDAL nem kérdezünk. Amelyik eszköznek csak ilyen azonosítója van,
# arra egyszerűen nem lesz találat - ami az őszinte eredmény, hiszen a típuskódos találat
# eleve más gyártó másik eszközére szólt volna.
# A gyártókód HOSSZA 3 VAGY 4 KARAKTER - a 4-re szűkítés némán elrejtette a legfontosabb
# terepi eszközt (2026-08-25). A PCI/USB azonosítók valóban 4 hexát adnak (VEN_8086,
# VID_046D), az ACPI-s eszközök viszont a 3 karakteres PnP-gyártókódot viselik:
#     ACPI\VEN_LEN&DEV_009B   <- A ThinkPad T580 tapipadja, amiért ez az egész funkció van
#     ACPI\VEN_INT&DEV_34BF
# Ez a `{4}` miatt NEM SZÁMÍTOTT konkrét azonosítónak, aminek három következménye volt,
# mind néma: (1) a katalógust sosem kérdeztük meg róla, (2) a záró egészség-jelentésből
# kimaradt - miközben a CLAUDE.md épp azt írja, hogy a "gyártó-kódos beviteli eszköz"
# kivétel őt hivatott láthatóvá tenni -, és (3) az újrakötő kör jelöltjei közé sem került
# be, tehát a tapipadot pont az a funkció hagyta ki, ami miatt megírtuk.
# A hátsó lezárás `(?![0-9A-Z])` azért kell, hogy a 3-as hossz ne harapjon bele egy 4
# karakteres kódba (VEN_8086 -> "808" + "6" nem lehet találat két külön tokenként).
_HWID_VENDOR_TOKEN_RE = re.compile(r'(?:VEN|VID)_?[0-9A-Z]{3,4}(?![0-9A-Z])', re.IGNORECASE)
# ÁLTALÁNOS (nem gyártót jelölő) ACPI/PnP "gyártókódok". A PNP a Plug and Play típuskód, az
# ACPI az ACPI-specifikáció saját eszközei (ACPI0003 = hálózati adapter, ACPI000C = processzor-
# aggregátor), az MSFT pedig a Microsoft által definiált ÁLTALÁNOS eszközfajták (MSFT0101 = TPM
# 2.0, MSFT0001 = HID-billentyűzet I2C-n) - egyik sem egy konkrét gyártó konkrét eszköze. A
# `VEN_xxx&DEV_` alakjukat is ide soroljuk: a `VEN_` minta különben gyártókódnak nézné őket.
# MÉRVE (2026-09-26, élő katalógus): `ACPI\VEN_MSFT&DEV_0101` és `ACPI\MSFT0101` -> 0 sor, tehát
# a kizárás nem veszít találatot, viszont egy TPM-re sosem jöhet be más gyártó TPM-FIRMWARE
# csomagja egy típuskódon át.
_HWID_GENERIC_VENDORS = ('PNP', 'ACPI', 'MSFT')
_HWID_GENERIC_PNP_RE = re.compile(r'^(?:VEN_(?:PNP|ACPI|MSFT)&DEV_[0-9A-F]{3,4}|PNP[0-9A-F]{3,4})(?:&.*)?$',
                                  re.IGNORECASE)
# ACPI-AZONOSÍTÓ RÖVID ALAKBAN: 3 betűs PnP-gyártókód VAGY 4 karakteres ACPI-gyártókód +
# 4 hexa modellkód (ACPI\HPQ6001, ACPI\INTC1043, ACPI\AMDIF030, ACPI\ELAN0501, ACPI\WCOM508E).
#
# A RÉGI MINTA (`^[A-Z]{3}[0-9A-F]{3,4}`) CSAK A 3 BETŰS KÓDOT ISMERTE - és ez egy VALÓDI, ÉLŐBEN
# MÉRT DRIVER-VESZTESÉG VOLT (2026-09-26, ASRock B450M Pro4). Az AMD GPIO-vezérlő két azonosítója:
#     ACPI\VEN_AMDI&DEV_F030   -> a program EZT kérdezte (gyártó-kódos),  katalógus: 0 sor
#     ACPI\AMDIF030            -> "típuskódnak" nézte, SOHA nem kérdezte, katalógus: 1000 sor
# A gépen 2.0.1.0 [2017-08-29] futott, a katalógusban 'AMD System Driver Update (3.0.5.0)'
# [2025-11-09] várt rá. Az Intel kód (INTC1043) csak VÉLETLENÜL ment át (a 'C' hexa betű, így
# "INT"+"C104" illeszkedett), az AMD (AMDI), ELAN, Wacom (WCOM), Surface (MSHW), FocalTech (FTSC)
# ACPI-eszközök viszont mind kiestek. A katalógus a RÖVID alakot indexeli - a VEN_/DEV_ alakra
# ugyanott 0 sort ad -, tehát a rövid alak kihagyása ezekre az eszközökre a TELJES katalógust
# elzárta.
# A lusta `{2,3}?` előbb a 3 betűs kódot próbálja (HPQ6001 = "HPQ"+"6001"), és csak ha az nem
# illik, a 4 karakterest (AMDIF030 = "AMDI"+"F030"); a hátsó lezárás miatt az INTC1043 sem
# esik szét "INT"+"C104"+"3"-ra.
_HWID_ACPI_ID_RE = re.compile(r'^([A-Z][A-Z0-9]{2,3}?)([0-9A-F]{4})(?![0-9A-Z])', re.IGNORECASE)
# A BLUETOOTH-AZONOSÍTÓK (`BTHENUM\{szolgáltatás-GUID}_VID&0002054C_PID&0E46`) SZÁNDÉKOSAN NEM
# SPECIFIKUSAK, és ez MÉRT döntés, nem mulasztás (2026-09-26, élő katalógus, ezen a gépen egy
# Sony kontroller): a `{...}`-t tartalmazó keresést a katalógus NEM TUDJA VÉGREHAJTANI - a
# válaszlapon se találati sor, se "nincs találat" szöveg nincs, csak az üres fejléc -, a
# zárójelek nélküli `VID&0002054c_PID&0e46` alakra pedig 0 sort ad. Egy ilyen kulccsal
# kérdezni tehát csak kérés-pazarlás, és a hibaoldal-felismerés szempontjából zaj. (Az első
# változatom felvette őket, az élő futás mutatta meg, hogy semmit nem hoznak.) A BT-eszköz
# ettől nem marad ki: a kontroller USB-n (`USB\VID_054C&PID_0CE6`) rendesen kereshető.


def is_specific_hwid(hwid):
    """Konkrét eszközt (gyártó+modell) azonosít-e a HWID, vagy csak egy eszköz-FAJTÁT?

    Csak az előbbivel érdemes a katalógust kérdezni - lásd a fenti blokk méréseit."""
    h = (hwid or '').strip().upper()
    if not h or h.startswith('*'):
        # A csillagos azonosítók (*PNP0501) mindig kompatibilitási típuskódok.
        return False
    bus, sep, rest = h.partition('\\')
    if not sep:
        bus, rest = '', h
    if _HWID_GENERIC_PNP_RE.match(rest):
        return False
    if _HWID_VENDOR_TOKEN_RE.search(rest):
        return True
    if bus == 'MONITOR' and re.match(r'^[A-Z0-9]{5,}', rest):
        return True
    if bus == 'ACPI':
        m = _HWID_ACPI_ID_RE.match(rest)
        if m and m.group(1).upper() not in _HWID_GENERIC_VENDORS:
            return True
    return False


_GUID_BUS_RE = re.compile(r'^\{[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}\}\\([A-Z][A-Z0-9_]{5,})$', re.IGNORECASE)
# A Windows saját GUID-buszos típusnevei: a katalógus szövegként keres, így a `ScFilter` minden
# intelligenskártya-csomagot hoz (2026-12-23, Lenovo 20Q1: 300 idegen sor, ~90 mp, 0 jó csomag).
_WINDOWS_GUID_IDS = {'SCFILTER', 'VWIFIMP', 'VWIFIMP_WFD'}
_NAMED_ID_RE = re.compile(r'^(?:SWC\\(?!GENERIC)|USBPRINT\\|WSDPRINT\\)\S{5,}', re.IGNORECASE)


def catalog_query_key(hwid):
    """A katalógus keresőkulcsa egy azonosítóhoz, vagy '' (típuskódra nem kérdezünk).

    A gyártókódos alakokon (`is_specific_hwid`) túl három olyan, amire a katalógus élőben mérve (2026-12-23)
    sort ad, azonosítónként egyetlen kiadótól: szoftverkomponens (`SWC\\PROVIDER_INTEL_COMPONENT_…`), nyomtató
    (`USBPRINT\\…`, `WSDPRINT\\…`), és a GUID-buszos eszköz (`{…8436}\\ISH_MINIPORT`, Dell G15 szenzor) - az
    utóbbit csak a puszta nevén találja meg (kapcsos zárójellel 0 sor, nélküle 50).
    Külön függvény, mert az `is_specific_hwid` a záró jelentést és az újrakötést is vezérli."""
    h = str(hwid or '').strip()
    if is_specific_hwid(h) or _NAMED_ID_RE.match(h):
        return h
    m = _GUID_BUS_RE.match(h)
    return m.group(1) if m and m.group(1).upper() not in _WINDOWS_GUID_IDS else ''


def specific_compat_ids(item):
    """Az eszköz kompatibilis azonosítói közül azok, amik egy konkrét eszközt neveznek meg: gyártó ÉS modell
    (osztálykód és a puszta `PCI\\VEN_8086` nem). A Windows ezeken is köt, egy csomag ezeken is az eszközé."""
    return [str(c) for c in item.get('compat_ids') or []
            if catalog_query_key(c) and '&CC_' not in str(c).upper()
            and not re.fullmatch(r'[^\\]+\\(?:VEN|VID)_[0-9A-Z]+', str(c), re.IGNORECASE)]


_HWID_SUFFIX_RE = re.compile(r'&(SUBSYS|REV|CC)_[0-9A-F]+', re.IGNORECASE)


def base_vendor_hwid(hwid):
    """A HWID gyártó+eszköz törzse, az alrendszer-/revízió-/osztálykód-utótagok nélkül:
        HDAUDIO\\FUNC_01&VEN_10EC&DEV_0892&SUBSYS_18496893&REV_1003
            -> HDAUDIO\\FUNC_01&VEN_10EC&DEV_0892
        PCI\\VEN_10EC&DEV_8168&SUBSYS_81681849&REV_15  ->  PCI\\VEN_10EC&DEV_8168

    Miért kell: az eszköz HWID-listája (Win32_PnPEntity.HardwareID) sokszor CSAK
    alrendszer-kötött azonosítókat tartalmaz - a gépen mérve (Realtek ALC892) pontosan
    kettőt, mindkettő &SUBSYS_18496893-mal. A Microsoft Update Catalogban viszont az
    alrendszeres kulcson egy 2021-es csomag ül (6.0.9136.1), a gyártó FRISS csomagja
    (6.0.9992.1, 2026-05-18) pedig csak az alrendszer nélküli törzsön található meg.
    E nélkül a kiegészítés nélkül tehát pont az 5 évvel újabb drivert nem találnánk meg.
    Üres sztringet ad, ha nincs mit levágni (a HWID már törzsalakú)."""
    if not hwid or '\\' not in hwid:
        return ''
    bus, _sep, rest = hwid.partition('\\')
    stripped = _HWID_SUFFIX_RE.sub('', rest).strip('&')
    if not stripped or stripped.lower() == rest.strip('&').lower():
        return ''
    return f'{bus}\\{stripped}'


def is_generic_replace_candidate(dev, inst, allow_storage=False, allow_firmware=False):
    """Cserélhető-e ezen az eszközön a Windows generikus drivere gyárira?

    dev: a _filter_wu_scan_devices egy eleme, inst: a _get_installed_driver_info
    hozzá tartozó rekordja ({'version','date','provider','inf'}).

    Feltételek:
      (1) a jelenlegi driver beépített (inbox) - erre a _is_inbox_driver válaszol.
          Ez nem szűrés, hanem a kör DEFINÍCIÓJA: ha az eszköz már gyári driveren fut,
          nem "generikus csere", hanem frissítés kérdése (azt a 4. kör intézi);
      (2) az osztálya nincs a kockázati körben (tároló / firmware). FIGYELEM: ez
          2026-09-02 óta a program RÖGZÍTETT szabálya, NEM felhasználói döntés - a két
          jelölőnégyzet mindkét felületről eltűnt, az allow_* paraméterek megmaradtak,
          de a hívók fixen False-t adnak (lásd CLAUDE.md "Tároló és firmware");
    TÖBB FELTÉTEL NINCS (2026-07-28, explicit user decision: "menjen ki minden driver,
    mindenre keressen, maximum nem talál"). Ez a kör korábban HÁROM további szűrőt
    használt, és mind a három kikerült:
      - osztály-whitelist és osztály-tiltólista: lásd a fenti blokk indoklását;
      - busz-enumerátor INF-ek (pci.inf, machine.inf, cpu.inf, ...);
      - gyártó-kódos HWID követelménye.
    Az utóbbi kettő nem hibás szabály volt - mérve tényleg nincs gyári csomag PCI-hídra
    vagy ACPI-csomópontra (a processzor ACPI-azonosítójára a katalógus 0 sort ad, ugyanazon
    a gépen a PCI chipset-eszközre 25-öt) -, de a termék szabálya az lett, hogy a
    tiltólista PONTOSAN két tételből álljon: amit a felhasználó kipipál, és ami nem
    hardver (WU_SCAN_IGNORED_CLASSES). Egy eredménytelen katalógus-lekérdezés ára néhány
    másodperc; egy néma szűrő ára az, hogy senki nem tudja, mit nem kerestünk meg.
    Ha ez a kör valaha érezhetően lassú lesz, a helyes válasz NEM egy új eszköz-szűrő,
    hanem a lekérdezések gyorsítása (több szál / találat-gyorsítótár).

    A biztonsági hálót ez nem gyengíti: a telepítés előtt az inf_package_applies
    ellenőrzi, hogy a csomag INF-je erre az eszközre való-e, utána a kötés-ellenőrzés
    látja, ha az eszköz nem vette át, a _verify_generic_replacements pedig visszaáll,
    ha az eszköz hibás lett. Vagyis egy oda nem való találat legrosszabb esetben is
    kidobott letöltés, nem elrontott gép.

    Hibakódos eszközre False-t adunk: azokat a hívó a saját (teljes körű) hibás-eszköz
    ágán kezeli, különben kétszer kerülnének a keresésbe."""
    if not dev or dev.get('err_code'):
        return False
    if not inst or not _is_inbox_driver(inst):
        return False
    # COMPOSITE USB SZÜLŐ: nem "generikus driveren szenvedő" eszköz - az usbccgp épp a
    # helyes driver rajta, a gyári driver a gyerek-interfészekre való (lásd
    # is_composite_parent). Ez NEM keresés-szűrő: az eszköz a mély szkenben ugyanúgy
    # benne marad, csak nem állítjuk róla, hogy a Windows alapdrivere cserére szorul -
    # különben minden szken felajánl rá egy csomagot, ami a szülőn definíció szerint
    # sosem "látszik" telepítettnek (terep, 2026-08-05: Razer + Creative).
    if is_composite_parent(dev, inst):
        return False
    pclass = (dev.get('pclass') or '').strip().upper()
    if pclass in STORAGE_RISK_CLASSES and not allow_storage:
        return False
    if pclass in FIRMWARE_RISK_CLASSES and not allow_firmware:
        return False
    return True


# A MÉLY KATALÓGUS-SZKENBŐL kizárt osztályok. 2026-07-28 óta a generikus-csere körrel
# AZONOS a szabály (ott is megszűnt az osztály-whitelist/tiltólista): mindkét kör csak a
# két, jelölőnégyzettel vezérelt kockázati csoportot zárja ki. Korábban ez a lista volt a
# szűkebb - azzal az indokkal, hogy itt csak egy MEGLÉVŐ gyári drivert frissítünk a saját
# újabb verziójára, míg ott a Microsoft generikusát cserélnénk gyárira -, de ez a
# különbségtétel azt eredményezte, hogy ugyanaz az eszköz AZÉRT nem kapott jobb drivert,
# mert ROSSZABB (generikus) driveren futott. A termék szabálya egységes lett: minden
# hardver kapjon drivert, kivéve amit a felhasználó kipipál, illetve ami nem hardver.
#
# Ami viszont NEM engedhető, mert a hiba VISSZAFORDÍTHATATLAN:
#  - tárolóvezérlő + lemez: egy rossz csere INACCESSIBLE_BOOT_DEVICE-szal jelentkezik a
#    KÖVETKEZŐ bootnál, amikor már semmilyen visszaállításunk nem fut le. Ez a projekt
#    egyik legerősebb szabálya (lásd CLAUDE.md), és a mély szken nem kerülheti meg:
#    élő mérésen a kör be is hozta a "Standard NVM Express Controller"-t és a "Standard
#    SATA AHCI Controller"-t, mielőtt ez a lista elkészült.
# 2026-07-27 (explicit user decision, "ott is csak a tárolóvezérlőnek kéne kint lennie"):
# a lista LESZŰKÜLT a tároló-osztályokra. Ami korábban itt állt - USB, FIRMWARE, COMPUTER,
# PROCESSOR, VOLUME, VOLUMESNAPSHOT, FLOPPYDISK -, azt MÉRÉSSEL ellenőrizve mind kidobja
# már a másik két szűrő is, tehát a felsorolásuk itt semmit nem védett, csak azt a
# látszatot keltette, hogy védjük őket:
#   System Firmware   UEFI\RES_{...}        -> elhasal a gyártói-HWID teszten
#   AMD Ryzen 5 5600  ACPI\AUTHENTICAMD_... -> elhasal a gyártói-HWID teszten
#   Computer          COMPUTER\{GUID}       -> elhasal a gyártói-HWID teszten
#   USB xHCI / hub / composite              -> busz-INF (usbxhci.inf/usbhub3.inf/usb.inf)
# Az EGYETLEN eset, amit az USB-tiltás ténylegesen fogott, egy VALÓDI gyári USB-vezérlő-
# driveren futó vezérlő volt - vagyis pont az, amit frissíteni KELL (ugyanaz, amit a WU is
# tenne). A MONITOR ugyanezen a napon került ki, más okból: a gyártói monitor-INF
# EDID-felülbírálást ÉS a gyári ICC színprofilt hozza, vagyis pont az a csomag, ami a
# színkezelést gyári alapra teszi (párja: app/colormgmt_core.py).
#
# A tároló marad az egyetlen valódi határvonal, mert ott a hiba VISSZAFORDÍTHATATLAN
# (INACCESSIBLE_BOOT_DEVICE a következő bootnál) - és azt is a felhasználó oldhatja fel a
# fix indító dialógusán (include_risky, lásd deep_catalog_candidates).
# A TÁROLÓ-osztályok: az egyetlen eszközcsoport, ahol egy rossz driver a KÖVETKEZŐ
# bootnál INACCESSIBLE_BOOT_DEVICE-t okoz, vagyis olyan állapotot, amiből már semmilyen
# visszaállításunk (a visszaállítási pontot is beleértve) nem tud kikapaszkodni - csak
# helyreállító média. Ezért ez a halmaz több helyen is határvonal:
#  - katalógus mély szken: alapból kizárva; `include_risky=True`-val bekérhető, `risky`
#    jelzővel. A MANUÁLIS szken mindig így hívja (pirosan, előre be nem jelölve, ember
#    dönt), az AutoFix pedig akkor, ha a felhasználó a fix indító dialógusán engedte;
#  - AutoFix WU-út: `filter_autofix_risky_devices` - ugyanaz a kapcsoló vezérli (a firmware külön kapcsolón).
# Vagyis a fix indító dialógusának tároló-checkboxa MINDKÉT AutoFix-forrásra hat.
STORAGE_RISK_CLASSES = {'SCSIADAPTER', 'HDC', 'DISKDRIVE'}

# FIRMWARE: a másik, külön kapcsolóval védett csoport (explicit user decision, 2026-07-27).
# Miért nem elég ide a "tároló" kategória: a firmware-frissítés NEM drivert cserél, hanem
# NEM FELEJTŐ MEMÓRIÁT ÍR ÚJRA (UEFI/BIOS, SSD-vezérlő, TPM, dokkoló). Következmények,
# amik semmilyen más művelettel nem hasonlíthatók össze:
#  - VISSZAFORDÍTHATATLAN: nincs az a visszaállítási pont, driver-rollback vagy
#    Windows-újratelepítés, ami egy felírt firmware-t visszahozna;
#  - egy megszakadt írás (áramszünet a flash közben) HARDVERESEN teszi tönkre az eszközt -
#    a gép nem "nem indul el", hanem nincs többé;
#  - a TPM firmware-frissítése bizonyos esetekben ÉRVÉNYTELENÍTI a BitLocker-kulcsokat.
# Ezért a firmware SOHA nem megy fel: 2026-09-02 óta ez a program rögzített szabálya,
# nincs hozzá kapcsoló sehol (korábban a fix dialógusán egy alapból kikapcsolt
# jelölőnégyzet engedte volna be). Aki ezt visszahozná: [Tároló és firmware] szekció.
FIRMWARE_RISK_CLASSES = {'FIRMWARE'}

# A `risky` jelölt találatokhoz tartozó, FELÜLETRE kiírandó figyelmeztetések (a manuális
# szken pirosan mutatja őket, előre be nem jelölve).
RISKY_CLASS_WARNING = ('Tárolóvezérlő/lemez: egy rossz driver esetén a Windows a KÖVETKEZŐ '
                       'indításnál nem biztos, hogy elindul (INACCESSIBLE_BOOT_DEVICE). '
                       'A telepítés előtt a program készít visszaállítási pontot, DE ha a gép '
                       'nem bootol, azt már csak helyreállító környezetből (WinRE / telepítő '
                       'USB) lehet visszatölteni - a program onnan nem tud segíteni. '
                       'Csak akkor telepítsd, ha van kéznél helyreállító média!')

FIRMWARE_CLASS_WARNING = ('FIRMWARE-frissítés: ez nem drivert cserél, hanem újraírja az eszköz '
                          'nem felejtő memóriáját (UEFI/BIOS, SSD, TPM). VISSZAFORDÍTHATATLAN - '
                          'sem visszaállítási pont, sem Windows-újratelepítés nem hozza vissza a '
                          'régit. Írás közbeni áramszünet HARDVERESEN teheti tönkre az eszközt, '
                          'TPM-nél pedig érvénytelenítheti a BitLocker-kulcsokat. Csak stabil '
                          'tápellátás mellett és mentett BitLocker-kulccsal telepítsd!')

# A fenti két figyelmeztetés RÖVID, listába való párja (a hosszú szöveg a tooltipbe megy).
# Azért Pythonból jön és nem a ui.html-be van beégetve, mert a felület sokáig EGYETLEN,
# tárolóvezérlőre szabott feliratot írt ki minden `risky` találatra - egy firmware-csomag
# mellé is azt, hogy "a Windows nem indul el", ami se nem igaz, se nem a valódi kockázat.
RISKY_CLASS_LABEL = '⛔ KOCKÁZATOS: tárolóvezérlő/lemez - rossz driver esetén a Windows nem indul el!'
FIRMWARE_CLASS_LABEL = '⛔ KOCKÁZATOS: FIRMWARE - visszafordíthatatlan, megszakadt írásnál az eszköz tönkremehet!'


def device_risk_marker(dev):
    """Az eszköz KOCKÁZATI besorolása: (risky, rövid felirat, hosszú indoklás).

    Egyetlen helyen mondja meg, mi számít kockázatosnak - eddig ez a szabály a
    deep_catalog_candidates belsejében élt, ezért a katalógus MÁSIK két belépési pontján
    (hibakódos eszközök, WU-találatok) ugyanaz az NVMe-vezérlő jelöletlenül, a manuális
    szkenben ELŐRE BEJELÖLVE jelent meg. Nem osztályonként külön szabály: a hívónak elég
    ezt meghívnia, és a jelölés mindenhol ugyanaz lesz.

    Nem kockázatos eszközre (False, '', '')."""
    pclass = (dev.get('pclass') or '').strip().upper()
    if pclass in FIRMWARE_RISK_CLASSES:
        return True, FIRMWARE_CLASS_LABEL, FIRMWARE_CLASS_WARNING
    if pclass in STORAGE_RISK_CLASSES:
        return True, RISKY_CLASS_LABEL, RISKY_CLASS_WARNING
    return False, '', ''


def mark_device_risk(dev):
    """A device_risk_marker jelzőit ráteszi az eszköz-dict MÁSOLATÁRA (ha kockázatos).

    Másolat, mert ugyanaz a dict több listában is szerepelhet (leftover / generic / deep),
    és a jelölés nem szivároghat át olyan ágra, ahol nem szánjuk oda."""
    risky, label, reason = device_risk_marker(dev)
    if not risky:
        return dev
    out = dict(dev)
    out['risky'] = True
    out['risk_label'] = label
    out['risk_reason'] = reason
    return out

# WU-csomag firmware-nek minősítése. Elsődlegesen a DriverClass dönt (ez a WUA saját
# kategóriája), a cím-minta pedig azokra a csomagokra való, amiket a szerver más
# kategóriába sorol, de a nevük szerint mégis flashelnek valamit. SZÁNDÉKOSAN
# megengedő: ha egy csomag firmware-nek nevezi magát, akkor firmware - és minden
# kiszűrt csomag NÉV SZERINT a logba kerül, hogy a túlszűrés is látható legyen.
_FIRMWARE_TITLE_RE = re.compile(r'\bfirmware\b', re.IGNORECASE)


def is_firmware_update(wu):
    """Igaz, ha a WU-találat firmware-csomag (nem sima driver)."""
    if (wu.get('DriverClass') or '').strip().upper() == 'FIRMWARE':
        return True
    return bool(_FIRMWARE_TITLE_RE.search((wu.get('Title') or '') + ' ' + (wu.get('DriverModel') or '')))


def filter_firmware_updates(matches, wu_by_uid, allow_firmware):
    """A párosított WU-találatokból kiszűri a firmware-csomagokat, ha nincs engedélyezve.

    Miért kell az ESZKÖZ-szintű szűrés MELLETT is: egy firmware-csomag nem feltétlenül a
    `Firmware` osztályú eszközhöz párosul (egy SSD-firmware a tárolóvezérlőhöz, egy
    dokkoló-firmware egy USB-eszközhöz is köthető), ezért a csomag oldalán is meg kell
    fogni. Visszatérés: (megtartott matches, kiszűrt [{'title','reason'}] lista)."""
    if allow_firmware:
        return list(matches or []), []
    kept, skipped = [], []
    for m in matches or []:
        wu = (wu_by_uid or {}).get(m.get('uid')) or {}
        if is_firmware_update(wu):
            skipped.append({'title': m.get('title', ''),
                            'reason': f"firmware-csomag (osztály: {wu.get('DriverClass') or '?'}) - "
                                      f"a fix indításakor nem volt engedélyezve"})
        else:
            kept.append(m)
    if skipped:
        logging.warning("[AUTOFIX-WU] Firmware-csomagok kihagyva (nem volt engedélyezve): "
                        f"{[s['title'] for s in skipped]}")
    return kept, skipped


# A mély katalógus-szkenből ALAPBÓL kizárt osztályok: a tároló és a firmware. Mindkettőt
# a felhasználó oldhatja fel a fix indító dialógusán (külön-külön). Semmi más nincs itt -
# lásd fent, miért lett volna no-op.
DEEP_CATALOG_BLOCKED_CLASSES = STORAGE_RISK_CLASSES | FIRMWARE_RISK_CLASSES


def filter_autofix_risky_devices(devices, allow_storage=False, allow_firmware=False,
                                 log_tag='AUTOFIX-WU', context='a WU-egyeztetésből'):
    """Az AutoFix eszközlistájáról kiszűri a KOCKÁZATOS osztályokat. Két, egymástól
    FÜGGETLEN szabály:
      - tároló (STORAGE_RISK_CLASSES): rossz driver -> a gép nem bootol;
      - firmware (FIRMWARE_RISK_CLASSES): visszafordíthatatlan, akár hardveres kár.

    >>> EZ 2026-09-02 ÓTA A PROGRAM RÖGZÍTETT SZABÁLYA, NEM A FELHASZNÁLÓ KAPCSOLÓJA. <<<
    A két `allow_*` paraméter megmaradt (a hívók közös kapuja mindig `False`-ot ad, lásd
    `run_autofix` / `start_hw_scan`), de jelölőnégyzet SEHOL nincs hozzá - sem az AutoFix
    dialógusán, sem a kézi szkenben, sem a CLI-ben. A szövegek ezért nem hivatkozhatnak
    "engedélyezésre": terepen mérve (Dell Latitude 5480, Build 326) a napló még mindig
    azt írta, hogy *"(a fix indításakor nem volt engedélyezve)"*, vagyis egy meg nem
    hozott döntést magyarázott. Ez ugyanannak a szövegnek a HATODIK példánya volt (a
    záró jelentés, a kézi szken magyarázó doboza, a WU-kör és a katalógus-kör
    képernyő-sorai után) - a tanulság változatlanul az, hogy egy megszűnt felületi
    elemre a TELJES szövegkészletben rá kell keresni, a naplósorokat is beleértve.

    MINDKÉT AutoFix-forrás ezen megy át (WU-egyeztetés és katalógus-zárókör), ezért a
    naplócímke és a szövegkörnyezet paraméter: a `[AUTOFIX-WU] ... a WU-egyeztetésből`
    sor grep-elhető marad, a katalógus-kör pedig a saját nevén nevezi, mit ejtett -
    különben a terepi logban a két kör kizárásai megkülönböztethetetlenek lennének.

    Visszatérés: (megtartott, {'tároló': [...], 'firmware': [...]})."""
    kept = []
    dropped = {'tároló': [], 'firmware': []}
    for d in devices or []:
        pclass = (d.get('pclass') or '').strip().upper()
        if pclass in STORAGE_RISK_CLASSES and not allow_storage:
            dropped['tároló'].append(d)
        elif pclass in FIRMWARE_RISK_CLASSES and not allow_firmware:
            dropped['firmware'].append(d)
        else:
            kept.append(d)
    for label, items in dropped.items():
        if items:
            # Nevesítve: a "miért nem kapott a gépem X drivert?" kérdésre ez a válasz.
            names = ['{0} [{1}]'.format(d.get('name') or '?', d.get('pclass') or '?') for d in items]
            logging.info(f"[{log_tag}] {len(items)} {label}-eszköz kihagyva {context} "
                         f"(a program rögzített szabálya, nincs hozzá kapcsoló): {names}")
    if allow_storage or allow_firmware:
        # IDE MA CSAK HÍVÁSI HIBÁVAL LEHET ELJUTNI: a felületen nincs kapcsoló, és a
        # hívók közös kapuja `False`-ot ad (ott már WARNING szól, ha nem az érkezett).
        # Ezért NEM azt írjuk ki, hogy "a felhasználó engedélyezte" - az valótlan lenne,
        # és épp a hívási hibát fedné el.
        enabled = [n for n, on in (('tároló', allow_storage), ('firmware', allow_firmware)) if on]
        risky_now = [d.get('name') for d in kept
                     if (d.get('pclass') or '').strip().upper() in (STORAGE_RISK_CLASSES | FIRMWARE_RISK_CLASSES)]
        if risky_now:
            logging.warning(f"[{log_tag}] FIGYELEM: a kockázatos osztály ÁTENGEDVE "
                            f"({', '.join(enabled)}) - ehhez a felületen nincs kapcsoló, "
                            f"tehát ez hívási hiba: {risky_now}")
    return kept, dropped


def deep_catalog_candidates(devices, installed_info, include_risky=False, include_firmware=False):
    """MÉLY KATALÓGUS-SZKEN eszközhalmaza: azok az eszközök, amikre egyáltalán ÉRTELMES
    megkérdezni a Microsoft Update Catalogot.

    A mély szken célja, hogy egy RÉGI, de hibátlanul működő gyári driver is frissülhessen -
    a WU Agent ilyet nem ajánl fel (szerinte az eszköz rendben van), a szűk katalógus-
    kiegészítés pedig csak a hibakódos és az inbox-driveres eszközöket nézte. Ezért itt
    NINCS osztály-whitelist és nincs inbox-feltétel.

    EGYETLEN szűrő maradt: a kockázati osztályok (DEEP_CATALOG_BLOCKED_CLASSES = tároló
    + firmware). 2026-09-02 óta ez rögzített programszabály, nem felhasználói döntés:
    a két jelölőnégyzet eltűnt, az include_risky/include_firmware paraméter megmaradt,
    de a hívók fixen False-t adnak (lásd CLAUDE.md "Tároló és firmware").

    2026-07-28 (explicit user decision): a másik kettő - a gyártó-kódos HWID követelménye
    és a busz-enumerátor INF-ek tiltása - KIKERÜLT, ugyanazon a napon, mint a 3. körből.
    A termék szabálya az, hogy a tiltólista PONTOSAN két tételből álljon: amit a
    felhasználó kipipál, és ami nem hardver (WU_SCAN_IGNORED_CLASSES). Ami emellett szólt:
    - a két szűrő itt nagyrészt NO-OP lett: a busz-INF-ek (pci.inf, machine.inf, cpu.inf)
      mind Windows-BEÉPÍTETT driverek, tehát az ezeken futó eszköz `_is_inbox_driver`
      szerint amúgy is a 3. kör (generikus->gyári) jelöltje, ahol már nincs szűrés;
    - a "nincs rá gyári csomag" hiedelem MÉRÉSSEL megdőlt: a 3. kör szűrő nélküli
      futása egy machine.inf-en ülő "Alaplap erőforrásai" csomópontra megtalálta az
      Intel System 11.7.0.1019 csomagot, a HD Audio VEZÉRLŐRE pedig az Intel System
      9.21-et - két valódi driver, amit ezek a szűrők addig elrejtettek;
    - a rossz gyártójú találat ellen (AMD-csomag Intel gépre) NEM ez a két szűrő véd,
      hanem a keresőKULCS szintjén az is_specific_hwid: típuskódos azonosítóval
      (ACPI\\PNP0501, USB\\ROOT_HUB30) nem kérdezünk, mert arra bármely gyártó csomagja
      illeszkedik. Az eszköz maga akkor is bekerül, csak a saját azonosítóival keressük.
    Ha ez a kör valaha érezhetően lassú lesz, a helyes válasz több szál vagy találat-
    gyorsítótár, NEM egy új eszköz-szűrő.

    A csomag-szintű döntés (mi számít újabbnak) VÁLTOZATLANUL a _catalog_find_driver
    kiadás-kapuja - ez a függvény csak azt mondja meg, kit érdemes megkérdezni. Ez a kapu
    az, ami a megnövelt kört is ártalmatlanná teszi: csak SZIGORÚAN újabb kiadás mehet fel,
    tehát a plusz eszközök legrosszabb esetben is csak eredménytelen lekérdezések.

    Két KÜLÖN feloldó kapcsoló van, mert két külön kockázat:
      include_risky=True   -> a TÁROLÓ-osztályok (STORAGE_RISK_CLASSES) is bekerülnek,
      include_firmware=True-> a FIRMWARE-osztály (FIRMWARE_RISK_CLASSES) is bekerül.
    Az így bevont eszközök `risky=True` + `risk_reason` jelzőt kapnak. A MANUÁLIS szken
    mindkettőt True-val hívja (a találat pirosan, ELŐRE BE NEM JELÖLVE jelenik meg, és
    ember indítja a telepítést), az AutoFix pedig annyit enged, amennyit a felhasználó a
    fix indító dialógusán bejelölt - alapértelmezésben egyiket sem."""
    out = []
    dropped = {'osztály': []}
    risky_added = []
    for dev in devices or []:
        name = dev.get('name') or '?'
        pclass = (dev.get('pclass') or '').strip().upper()
        if pclass in DEEP_CATALOG_BLOCKED_CLASSES:
            # Tároló és firmware: KÜLÖN kapcsolóval kérhetők be, de akkor is megjelölve.
            allowed = ((pclass in STORAGE_RISK_CLASSES and include_risky) or
                       (pclass in FIRMWARE_RISK_CLASSES and include_firmware))
            if allowed:
                # A jelölés a KÖZÖS mark_device_risk-ből jön, hogy a manuális szken másik
                # két katalógus-belépési pontja (hibakódos, WU) ugyanazt a feliratot kapja.
                dev = mark_device_risk(dev)
                risky_added.append(f"{name} [{dev.get('pclass')}]")
            else:
                dropped['osztály'].append(f"{name} [{dev.get('pclass')}]")
                continue
        out.append(dev)
    # A terepi kérdés MINDIG az, hogy "miért nem kapott az X eszköz drivert?" - és az első
    # lépés annak eldöntése, hogy egyáltalán MEGKÉRDEZTÜK-e rá a katalógust. E nélkül a
    # szűrő némán ejtene eszközöket (lásd CLAUDE.md: a listaszűkítő döntéseknek meg kell
    # nevezniük, mit dobtak el). Egy összegző sor + kategóriánként a nevek, DEBUG-on -
    # nem hot loop (szkennenként egyszer fut), de a nevek sokan lehetnek.
    logging.info(f"[CATALOG] Mély szken köre: {len(out)}/{len(devices or [])} eszköz "
                 f"(kizárva: {', '.join(f'{k}={len(v)}' for k, v in dropped.items() if v) or 'semmi'})")
    for reason, names in dropped.items():
        if names:
            logging.debug(f"[CATALOG] Mély szkenből kizárva ({reason}): {names}")
    if risky_added:
        # Destruktív-kockázatú eszköz bevonása: NEVESÍTVE a logba (CLAUDE.md Rule 0) -
        # ha egy gép a szken után nem indul, ez a sor mondja meg, mit ajánlottunk fel rá.
        logging.warning(f"[CATALOG] KOCKÁZATOS (tároló/firmware) eszközök bevonva a keresésbe, "
                        f"piros figyelmeztetéssel és előre BE NEM jelölve: {risky_added}")
    return out


def mark_generic_replace_candidates(devices, installed_info,
                                    allow_storage=False, allow_firmware=False):
    """A jelöltekre ráteszi a 'generic_ok' jelzőt, és visszaadja őket listaként.

    A jelző azért kell, mert a katalógus-kereső (_catalog_find_driver) CSAK a
    megjelölt eszközöknél hagyja ki a verzió-összehasonlítást: az inbox driver
    verziószáma a Windows buildje (10.0.26100.8457), tehát számszerűen mindig
    magasabb, mint a gyári csomagé (Realtek 6.0.9992.1) - a verzió itt értelmetlen
    mérce. Máshol (pl. a teljes katalógus-fallbacknél) marad a régi, verzió-alapú
    szűrés, hogy ez a szabály ne szivárogjon ki minden eszközre.

    A két kockázati kapcsoló ugyanaz, mint a másik három körben: a MANUÁLIS szken
    mindkettőt True-val hívja (a találat pirosan, előre be nem jelölve jelenik meg),
    az AutoFix annyit enged, amennyit a felhasználó a fix indító dialógusán bejelölt.
    Az így bevont kockázatos eszköz `risky` jelölést is kap - a felületnek látnia kell,
    hogy egy tároló-/firmware-csere emberi döntés, nem rutinfeladat."""
    out = []
    risky_added = []
    for dev in devices or []:
        inst = (installed_info or {}).get((dev.get('pnp_id') or '').upper()) or {}
        if is_generic_replace_candidate(dev, inst, allow_storage=allow_storage,
                                        allow_firmware=allow_firmware):
            dev['generic_ok'] = True
            dev = mark_device_risk(dev)
            if dev.get('risky'):
                risky_added.append(f"{dev.get('name') or '?'} [{dev.get('pclass') or '?'}]")
            out.append(dev)
    if risky_added:
        # CLAUDE.md Rule 0: destruktív kockázatú eszköz bevonása NEVESÍTVE a logba. Ezen a
        # körön nincs verzió-összehasonlítás, tehát egy tároló-jelölt a Microsoft beépített
        # NVMe/AHCI driverének gyárira cserélését jelenti - ha egy gép a fix után nem
        # indul, ez a sor mondja meg, mit tettünk fel rá.
        logging.warning(f"[GENERIC] KOCKÁZATOS (tároló/firmware) generikus->gyári jelöltek "
                        f"(a felhasználó engedélyezte): {risky_added}")
    return out


EXTENSION_CLASS_GUID = 'e2f84ce7-8efa-411c-aa69-97454ca4cb57'


def is_extension_update(wu, title=''):
    """Kiegészítő (Extension) INF-e a WU-ajánlat? A WUA `DriverClass`-a terepen mindig 'Extension' (186/186)."""
    cls = str((wu or {}).get('DriverClass') or '').strip().lower()
    return cls == 'extension' or (not cls and bool(re.search(r'-\s*Extension\s*-|\bExtension Driver Update\b',
                                                             title or (wu or {}).get('Title') or '', re.IGNORECASE)))


def installed_extensions(inf_dir=None):
    """A gépen lévő kiegészítő (Extension) csomagok a Windows INF-mappájából:
    [{'inf','provider','descriptions','hwids','date','version'}]. Tiszta fájlolvasás, DISM nélkül."""
    from app.driverusage_core import _inf_dir, parse_inf_models
    folder = inf_dir or _inf_dir()
    try:
        names = [n for n in os.listdir(folder) if re.match(r'^oem\d+\.inf$', n, re.IGNORECASE)]
    except OSError as e:
        logging.warning(f"[WU-EXT] A(z) {folder} mappa nem listázható, a kiegészítők régebbi kiadásait nem "
                        f"tudjuk felismerni: {e}")
        return []
    out = []
    for n in names:
        text = _read_text_best_effort(os.path.join(folder, n))
        if EXTENSION_CLASS_GUID not in text.lower():
            continue
        try:
            m = parse_inf_models(text)
        except Exception as e:
            logging.warning(f"[WU-EXT] {n} nem értelmezhető: {e}")
            continue
        d, _sep, ver = (m['version'].get('driverver') or '').partition(',')
        dm = re.match(r'^\s*(\d{1,2})[/-](\d{1,2})[/-](\d{4})', d)
        out.append({'inf': n.lower(), 'provider': m['version'].get('provider') or '', 'descriptions': m['descriptions'],
                    'hwids': m['hwids'], 'version': ver.strip(),
                    'date': f"{dm.group(3)}-{int(dm.group(1)):02d}-{int(dm.group(2)):02d}" if dm else ''})
    logging.info(f"[WU-EXT] {len(out)} kiegészítő (Extension) csomag van a gépen ({len(names)} INF-ből): "
                 f"{[(e['inf'], e['provider'], e['version'], e['date']) for e in out]}")
    return out


def _newer_installed_extension(title, wu, dev, extensions):
    """Az a gépen lévő kiegészítő, ami UGYANENNEK a kiegészítőnek BIZONYÍTOTTAN ÚJABB kiadása, vagy None.
    Ugyanaz: azonos gyártó, azonos eszköznév az INF-ben (a WUA `DriverModel`-je onnan jön), és az eszközre illik.
    Egyforma kiadásnál nem döntünk (egy hangkártyának több, azonos verziójú kiegészítője is van)."""
    from app.driverusage_core import extension_nodes

    def _n(s):
        return re.sub(r'[^a-z0-9]+', '', str(s or '').lower())
    prov, model = _n((wu or {}).get('DriverProvider')), _n((wu or {}).get('DriverModel'))
    if not (prov and model):
        return None
    offered = wu_hardware_ids(wu)
    ids = [h for h in [*(_wu_ids_on_device(offered, dev) or offered[:1]), dev.get('id'), *(dev.get('all_hwids') or [])] if h]
    rank = release_rank(wu.get('DriverVerDate'), title or wu.get('Title'))
    for e in extensions or []:
        if _n(e['provider']) == prov and model in {_n(d) for d in e['descriptions']} \
                and release_rank(e['date'], e['version']) > rank \
                and ({str(h).upper() for h in ids} & {str(h).upper() for h in e['hwids']}
                     or extension_nodes(e['hwids'], [{'hwids': ids}])):
            return e
    return None


def extension_from_offer(wu, dev, title=''):
    """Egy SIKERESEN felment WU-kiegészítő az `installed_extensions` alakjában, a WU saját adataiból. A lánc
    ezzel akkor is felismeri a régebbi kiadásait, ha az INF-ben másképp állna az eszköznév."""
    ver = _parse_driver_version(title or wu.get('Title')) or ()
    return {'inf': 'ebben a láncban ment fel', 'provider': wu.get('DriverProvider') or '',
            'descriptions': [wu.get('DriverModel') or ''], 'date': _iso_date_or_none(wu.get('DriverVerDate')) or '',
            'version': '.'.join(str(p) for p in ver),
            'hwids': [h for h in [*wu_hardware_ids(wu), *(dev.get('all_hwids') or [])] if h]}


def wu_is_older_than_installed(title, wu, dev, inst, extensions=None):
    """A kézi szken „régebbi” jelzése: a felajánlott csomag régebbi-e annál, amit leváltana."""
    if is_extension_update(wu, title):
        return _newer_installed_extension(title, wu, dev, extensions) is not None
    wu_date, inst_date = _iso_date_or_none((wu or {}).get('DriverVerDate')), _iso_date_or_none(inst.get('date'))
    return bool(wu_date and inst_date and wu_date < inst_date and not dev.get('err_code') and not _is_inbox_driver(inst))


def _wu_skip_reason(title, wu, dev, inst, extensions=None):
    """Kihagyható-e a WU-csomag EZEN az eszközön? None = nem (fel kell tenni), különben a kihagyás
    {'title','reason'[,'label']} leírása. A szabályok indoklása: `_filter_wu_downgrades`."""
    if is_extension_update(wu, title):
        ext = _newer_installed_extension(title, wu, dev, extensions)
        return ext and {'title': title or '', 'label': 'Már telepítve',
                        'reason': f"ennek a kiegészítőnek újabb kiadása van fent ({ext['version']}, {ext['date']}, {ext['inf']})"}
    if dev.get('err_code') or _is_inbox_driver(inst):
        return None
    wu_ver = _parse_driver_version(title or wu.get('Title'))
    inst_ver = _parse_driver_version(inst.get('version'))
    if wu_ver and inst_ver and wu_ver == inst_ver:
        return {'title': title or '', 'label': 'Már telepítve',
                'reason': f"azonos kiadás fut az eszközön ({inst.get('version')})"}
    wu_date, inst_date = _iso_date_or_none(wu.get('DriverVerDate')), _iso_date_or_none(inst.get('date'))
    if wu_date and inst_date and wu_date < inst_date:
        return {'title': title or '',
                'reason': f"WU driver dátuma ({wu_date}) régebbi a telepítettnél ({inst_date})"}
    return None


def wu_match_target_device(match, wu, installed_info, extensions=None):
    """A csomaghoz illő eszközök (`candidates`) közül az, amelyiknek a LEGINKÁBB kell (2026-12-22,
    "minden eszköz kapjon drivert"): hibakódos, aztán amelyiknek nincs gyári drivere (semmi vagy
    Windows-alapdriver), aztán amelyiken a csomag nem felesleges; ha mindegyiken az, az első.
    A lánc és a kézi szken közös döntése."""
    devs = match.get('candidates') or [match.get('device') or {}]

    def _need(dev):
        inst = (installed_info or {}).get((dev.get('pnp_id') or '').upper()) or {}
        if dev.get('err_code'):
            return 0
        if not inst or _is_inbox_driver(inst):
            return 1
        return 2 if _wu_skip_reason(match.get('title'), wu or {}, dev, inst, extensions) is None else 3
    best = min(devs, key=_need)
    if len(devs) > 1 and best is not match.get('device'):
        logging.info(f"[WU-MATCH] '{match.get('title')}' {len(devs)} eszközre illik - ennek kell: "
                     f"{best.get('name')} [{best.get('pnp_id')}] (nem ennek: {(match.get('device') or {}).get('name')})")
    return best


def wu_ok_not_taken(updates, devices, installed_info):
    """A láncban már SIKERESNEK jelentett, mégis újra felajánlott WU-csomagok közül azok, amelyeknek az
    eszköze bizonyítottan NEM kapta meg: {UpdateID: eszköz} (hibakódos, vagy most sincs gyári drivere).

    Terep (2026-12-23, Dell G15 5530, Build 471): a WUA az Intel Display 31.0.101.5382-re sikert adott, a
    csomag mégsem volt a gépen, az UHD Graphics a `display.inf`-en maradt. A kiegészítő (Extension) csomag
    kimarad: az az alapdriver mellé töltődik, az alapdriverből nem látszik, hogy felment-e. Üres
    `installed_info` = a lekérdezés bukott el, abból semmi nem következik."""
    if not installed_info:
        return {}
    by_uid = {w.get('UpdateID'): w for w in updates or [] if w.get('UpdateID') and not is_extension_update(w)}
    out = {}
    for m in _match_wu_updates_to_devices(list(by_uid.values()), devices or []):
        dev = wu_match_target_device(m, by_uid.get(m.get('uid')), installed_info)
        inst = installed_info.get((dev.get('pnp_id') or '').upper()) or {}
        if dev.get('err_code') or not inst or _is_inbox_driver(inst):
            out[m.get('uid')] = dev
    return out


def _filter_wu_downgrades(matches, wu_by_uid, installed_info, extensions=None):
    """DOWNGRADE-VÉDELEM (AutoFix): kiszűri azokat a párosított WU-találatokat, amelyek
    bizonyíthatóan RÉGEBBIEK az eszköz éppen telepített driverénél. Terepi kockázat:
    gyári (pl. NVIDIA) driver telepítése után a WU IsInstalled=0-val felajánl egy
    hónapokkal korábbi csomagot, és az AutoFix gondolkodás nélkül visszabutítaná.

    Szabályok (szándékosan konzervatív, csak BIZONYÍTOTT downgrade esik ki):
    - hibakódos eszközt SOSEM szűrünk - egy driver nélküli/hibás eszköznek egy régebbi
      driver is jobb, mint a semmi;
    - INBOX (Windows-beépített generikus) drivert SOSEM védünk downgrade-ként: az AutoFix
      törli a gyári csomagot, a Windows azonnal ráteszi a saját generikusát, aminek a
      dátuma mindig frissebb (a rendszerrel együtt szállítják), és ettől a gyári driver
      SOHA többé nem tudna visszakerülni. Terepen bizonyított (2026-07, X670 gép): az
      atihdwt6.inf (AMD HDMI hang, 2021-07-13) törlés után véglegesen kiesett, mert a
      helyére került inbox hdaudio.inf 2026-05-16-os dátumot visel, és a védelem mindhárom
      körben kiszűrte a gyári csomagot. Lásd _is_inbox_driver;
    - csak akkor szűrünk, ha a WU DriverVerDate ÉS a telepített driver dátuma is
      értelmezhető, és a WU-é szigorúan korábbi;
    - AZONOS VERZIÓ = UGYANAZ A KIADÁS, dátumtól függetlenül (a katalógus-kapu szabálya,
      2026-11-24 óta itt is): a címből olvasott verzió-tuple egyezik a telepítettel ->
      "már telepítve" (terep, Dell G15 5530: a katalógus feltette az Intel Display
      31.0.101.5382-t, a WU minden körben ugyanazt ajánlotta, és minden körben "SIKERES"-en
      újra felment);
    - egyenlő vagy újabb dátum, hiányzó adat -> marad a találat;
    - KIEGÉSZÍTŐ (Extension) CSOMAGOT az eszköz ALAP-driveréhez nem mérünk (2026-12-23, Lenovo 20Q1: a 2018-as
      PROSet-kiegészítő a 2025-ös Wi-Fi-driver mellett minden körben "downgrade" volt; terepi naplókban a Realtek
      és az Intel SST hangkiegészítői is így estek ki): nem cseréli le, mellé töltődik be. Csak akkor marad ki, ha
      UGYANENNEK a kiegészítőnek újabb kiadása már fent van (`extensions` = `installed_extensions()`) - a WU
      ugyanis a csomag teljes történetét ajánlja, és a régiek körönként egyesével felmennének.

    matches: a _match_wu_updates_to_devices kimenete; wu_by_uid: UpdateID -> nyers
    WU-találat dict (DriverVerDate mezővel); installed_info: UPPER(pnp instance id) ->
    {'version','date'} map (GUI: _get_installed_driver_info). Visszatérés:
    (megtartott matches, kiszűrt [{'title','reason'}] lista - a hívó logolja)."""
    kept = []
    skipped = []
    for m in matches:
        wu = wu_by_uid.get(m.get('uid')) or {}
        dev = wu_match_target_device(m, wu, installed_info, extensions)
        if dev is not m.get('device'):
            m = dict(m, device=dev)
        inst = installed_info.get((dev.get('pnp_id') or '').upper()) or {}
        why = _wu_skip_reason(m.get('title'), wu, dev, inst, extensions)
        if why:
            skipped.append(why)
        else:
            kept.append(m)
    return kept, skipped


def _parse_driver_version(text):
    """Verzió-sorozat kinyerése egy katalógus-/WU-címből ("Realtek - Net - 1153.21.1009.2025")
    vagy egy telepített driver-verzióból ("10.50.511.2021"), összehasonlítható int-tuple-ként.
    Csak a legalább 3 tagú szám-sorozat számít verziónak - a "2.5GbE"-féle terméknevekben lévő
    "2.5" különben hamis verzióként viselkedne. Több jelölt esetén a legtöbb tagút választjuk.
    Nincs találat -> None. (Közös mag: a hwscan katalógus-logikája és az AutoFix
    duplikátum-/utóellenőrző szűrői is ezt használják.)"""
    best = None
    for m in re.findall(r'\d+(?:\.\d+){2,}', text or ''):
        parts = tuple(int(p) for p in m.split('.'))
        if best is None or len(parts) > len(best):
            best = parts
    return best


def release_rank(date_str, version_text):
    """Egy driver-kiadás rendezési kulcsa: (ISO dátum, verzió-tuple).

    DÁTUM AZ ELSŐDLEGES, a verzió csak azonos dátumnál dönt (explicit user decision,
    2026-07-27: "kit érdekel milyen verziót adnak neki, ha dátum szerint újabb, az mehet
    fel"). Ugyanaz a gyártó ugyanarra az eszközre egymással ÖSSZEHASONLÍTHATATLAN
    verziósémákat használ, és a szám-alapú összevetés ilyenkor bizonyítottan a rossz
    csomagot választja:
      - AMD SMBus (terep, 2026-07-27): telepítve 5.12.0.38 / 2017-08-30, a katalógusban
        'System Driver Update (2.0.0.26)' / 2025-12-03. Verzió szerint az 5.12 "nyer",
        így a gép egy 2017-es driveren maradt egy 2025-ös helyett;
      - Realtek NIC: 'Realtek - Net - 1168.19.704.2024' (2024-07-03) vs
        'Realtek Net Driver Update (10.79.50.1003)' (2025-10-02) - verzió szerint az
        előbbi három nagyságrenddel "nagyobb", holott több mint egy évvel régebbi.
    A katalógus SOR-választása (`_catalog_find_driver`) már régóta így dönt; ez a
    függvény ugyanezt a szabályt teszi elérhetővé a többi döntési pontnak is, hogy a
    projektben egyetlen "melyik az újabb kiadás?" definíció legyen."""
    return (_iso_date_or_none(date_str) or '', _parse_driver_version(version_text) or ())


def is_newer_release(cand_date, cand_version, cur_date, cur_version):
    """Újabb-e a jelölt kiadás a jelenleginél? DÁTUM dönt, verzió csak holtversenynél.

    Visszatérés:
      True  - a jelölt bizonyítottan újabb (telepíthető),
      False - a jelölt bizonyítottan NEM újabb (kihagyandó),
      None  - nem eldönthető (nincs használható dátum SEM verzió mindkét oldalon).
              A hívók a None-t SOSEM kezelik kizárásként: inkább felajánlunk egy
              esetleg fölösleges csomagot, mint hogy némán kihagyjunk egy szükségeset
              (a pnputil úgyis ellenőrzi az alkalmazhatóságot, a telepítés utáni
              kötés-ellenőrzés pedig elkapja, ha az eszköz mégsem vette át).

    Ha csak az egyik oldalon van dátum, a dátumokat nem lehet összevetni - ilyenkor
    esünk vissza a verzió-összehasonlításra (ez a régi viselkedés)."""
    cd, cur_d = _iso_date_or_none(cand_date), _iso_date_or_none(cur_date)
    cv, cur_v = _parse_driver_version(cand_version), _parse_driver_version(cur_version)
    # AZONOS VERZIÓSZÁM = UGYANAZ A KIADÁS, a dátumtól függetlenül (2026-09-26).
    # A dátum-elsőbbség az ÖSSZEHASONLÍTHATATLAN verziósémák miatt született (AMD SMBus
    # 5.12 vs 2.0, Realtek 1168.x vs 10.79.x) - két SZÓ SZERINT azonos verziónál viszont
    # nincs mit összehasonlítani. A katalógus "Last Updated" dátuma ugyanis a KÖZZÉTÉTEL
    # dátuma, és egy csomag újra-közzététele (új OS-ág, új bejegyzés) frissebb dátumot ad
    # UGYANANNAK a drivernek. A dátum-szabály ezt "újabbnak" látta, a telepítő a
    # "már a rendszerben van" no-op-ot kihagyottnak könyvelte, és a következő szken ugyanazt
    # megint felajánlotta - a "felrakom, mégis újra felajánlja" kör egyik forrása. Az
    # egyezés a TELJES tuple-re vonatkozik (legalább 3 tag, lásd `_parse_driver_version`),
    # tehát egy "2.2.0.121" nem esik egybe a "2.2.0.137"-tel.
    if cv is not None and cur_v is not None and cv == cur_v:
        return False
    if cd and cur_d:
        if cd != cur_d:
            return cd > cur_d
        # Azonos dátum: a verzió a holtverseny-döntő (pl. ugyanaznap kiadott javítás).
        if cv is not None and cur_v is not None:
            return cv > cur_v
        return False
    if cv is not None and cur_v is not None:
        return cv > cur_v
    return None


# ============================================================================
# HOLTVERSENY-DÖNTÉS A KATALÓGUSBAN: "Driver Model" (támogatott eszköznevek)
# ============================================================================

def _norm_model_name(s):
    """Eszköz-/modellnév normalizálása összevetéshez: kisbetű, csak betű-szám-szóköz,
    összevont szóközök. (A katalógus 'NVIDIA GeForce RTX 3060', a WMI
    'NVIDIA GeForce RTX 3060' - de zárójeles/R-jeles változatok is előfordulnak.)"""
    s = re.sub(r'\((?:r|tm|c)\)', ' ', (s or '').lower())
    return ' '.join(re.sub(r'[^a-z0-9 ]+', ' ', s).split())


def driver_model_rank(device_name, model_text):
    """Mennyire vall a katalógus-tétel "Driver Model" mezője ERRE az eszközre?

    2 - a felsorolásban PONTOSAN ez az eszköznév szerepel,
    1 - valamelyik tétel tartalmazza az eszköznevet (vagy fordítva),
    0 - nem mond semmit (nincs adat, vagy nem illik).

    CSAK RANGSOROLÁSRA való, vétóra SOHA: a mező sok csomagnál üres vagy pongyola
    ('Realtek High Definition Audio' vs. a Windows-beli 'High Definition Audio Device'),
    és egy hibás vétó itt pont azt a drivert dobná el, amiért az egész kör fut. A
    holtversenyt viszont eldönti: a 2026-08-05-i futásban a videokártyára 10 azonos
    című, azonos dátumú sor közül vaktában választottunk, 1,2 GB letöltés után derült
    ki, hogy nem ehhez a kártyához való."""
    dev = _norm_model_name(device_name)
    if not dev or len(dev) < 5 or dev == 'ismeretlen eszkoz':
        return 0
    entries = [_norm_model_name(p) for p in (model_text or '').split(',')]
    entries = [e for e in entries if e]
    if not entries:
        return 0
    if any(e == dev for e in entries):
        return 2
    dev_tokens = set(dev.split())
    for e in entries:
        # A rövid nevek (pl. "audio") túl könnyen illeszkednének, ezért van alsó hossz.
        if len(e) >= 6 and len(dev) >= 6 and (e in dev or dev in e):
            return 1
        # Részleges egyezés SZAVANKÉNT is: a katalógus és a Windows ugyanazt az eszközt
        # gyakran más szórenddel/előtaggal nevezi meg, és egyik sem részszövege a másiknak.
        # Mérve: 'Realtek High Definition Audio' (katalógus) vs 'High Definition Audio
        # Device' (Windows) - 4-ből 3 közös szó, de részszöveg-egyezés nincs.
        #
        # DE: ha van TÍPUSSZÁM a nevekben, annak is egyeznie kell. A márkaszavak
        # ('nvidia geforce rtx') a lista MINDEN tételében ott vannak, tehát önmagukban
        # egy RTX 4070-et is "illeszkedőnek" mondanának egy RTX 30-as listára - pont a
        # holtverseny-döntést rontanák el, amiért az egész mező kell. (Az offline teszt
        # ezt kapta el.)
        e_tokens = set(e.split())
        common = dev_tokens & e_tokens
        if len(common) >= 3 and len(common) >= 0.6 * min(len(dev_tokens), len(e_tokens)):
            has_num = any(any(c.isdigit() for c in t) for t in (dev_tokens | e_tokens))
            if not has_num or any(any(c.isdigit() for c in t) for t in common):
                return 1
    return 0


def catalog_title_family(title):
    """A katalógus-cím "családja": a záró (verziószám) és az "MS Katalógus:" előtag nélkül.

    Ezzel ismerhető fel, hogy két találat UGYANANNAK a csomagnak két kiadása-e:
        'MS Katalógus: Realtek Semiconductor Corp. MEDIA Driver Update (6.0.10007.1)'
        'MS Katalógus: Realtek Semiconductor Corp. MEDIA Driver Update (6.0.9992.1)'
    -> azonos család. A no-bind emlékezet ezt használja, hogy egy már bizonyítottan nem
    ide való csomag RÉGEBBI kiadását ne töltsük le még egyszer (2026-08-05, terep)."""
    t = re.sub(r'^\s*MS Katal[oó]gus:\s*', '', (title or ''), flags=re.IGNORECASE)
    t = re.sub(r'\s*\(\s*v?\d[\d.]*\s*\)\s*$', '', t)
    return ' '.join(t.lower().split())


def package_family(title):
    """Egy WU-/katalógus-cím csomagcsaládja a VERZIÓSZÁM HELYÉTŐL FÜGGETLENÜL.

    A `catalog_title_family` csak a zárójeles, cím végi verziót vágja le ("... (6.0.10007.1)"),
    a WU viszont a verziót gyakran kötőjel után írja ("Realtek Semiconductor Corp. -
    Extension - 10.0.22621.31255"). A kézi szken WU<->katalógus egyeztetésénél
    (`_reconcile_wu_catalog`) mindkét alakot össze kell tudni vetni, ezért itt MINDEN
    legalább 3 tagú verziószám kiesik, az írásjelek pedig szóközzé válnak. Konzervatív:
    két eltérő írásmódú cím ("Realtek - MEDIA - ..." vs "... MEDIA Driver Update (...)")
    NEM lesz azonos családú - olyankor a hívó a driver-osztályt nézi, és ha az sem dönt,
    mindkét ajánlat megmarad (egy fölösleges ajánlat jobb egy elhallgatottnál)."""
    t = re.sub(r'^\s*MS Katal[oó]gus:\s*', '', (title or ''), flags=re.IGNORECASE)
    t = re.sub(r'\bv?\d+(?:\.\d+){2,}\b', ' ', t)
    t = re.sub(r'[^0-9a-záéíóöőúüű]+', ' ', t.lower())
    return ' '.join(t.split())


# ============================================================================
# COMPOSITE USB SZÜLŐ: a gyerek-interfészeken van a gyári driver
# ============================================================================

# Ezeken az INF-eken a Windows COMPOSITE/generikus USB szülőt futtat (usbccgp). Ez nem
# "hiányzó gyári driver", hanem a helyes driver: egy több funkciós USB-eszköznél
# (billentyűzet+egér+hangkártya egy tokban) a szülő dolga csak annyi, hogy szétossza a
# funkciókat &MI_00, &MI_01... gyerek-interfészekre - a GYÁRI driver ezekre a
# gyerekekre kerül, amiket a Windows külön eszközként sorol fel (és amiket a program
# külön is megkeres).
COMPOSITE_PARENT_INFS = {'usb.inf', 'usbccgp.inf'}


def is_composite_parent(dev, inst):
    """Composite USB SZÜLŐ eszköz-e (usbccgp), aminek a gyerek-interfészein van a driver?

    Miért kell külön kezelni (terepi log + képernyőkép, 2026-08-05):
    a Razer egér `USB\\VID_1532&PID_00B9` és a Creative hangkártya `USB\\VID_041E&PID_3274`
    szülő-csomópontja `usb.inf`-en fut, amit a program "Windows alapdriver"-nek látott,
    és gyári cserére jelölt. Az eredmény mindkét esetben félrevezető volt:
      - a Razer katalógus-csomag felment (és 200 fel nem használt INF-et hagyott a
        DriverStore-ban, amit külön ki kellett vezetni), majd a program azt írta ki,
        hogy "az eszköz a Windows driverén maradt (usb.inf) - nem valódi csere" -
        holott a szülő SOSEM fog usb.inf-ről elmozdulni, mert az a dolga;
      - a Creative csomag már fent volt a gyerek-interfészen, a pnputil ezt "up-to-date
        on device USB\\VID_041E&PID_3274&MI_00" néven vissza is írta, mégis minden
        szken újra felajánlotta, előre bejelölve.
    Az eszköz ettől még benne marad MINDEN keresésben (a mély szken kérdezi a
    katalógust); csak azt nem állítjuk róla, hogy generikus driveren szenved."""
    if not inst:
        return False
    if (inst.get('inf') or '').strip().lower() not in COMPOSITE_PARENT_INFS:
        return False
    ids = [(dev.get('id') or '')] + list((dev or {}).get('all_hwids') or [])
    ids.append((dev or {}).get('pnp_id') or '')
    return any(re.match(r'USB\\VID_[0-9A-F]{4}&PID_[0-9A-F]{4}', (i or '').upper()) for i in ids)


def _hwid_family_stems(dev):
    """Az eszköz "családtörzsei": a VID/PID ill. VEN/DEV párosig levágott azonosítók.
    Ezekkel ismerhető fel, hogy egy pnputil által jelentett eszköz-példány (pl. egy
    &MI_00 gyerek-interfész) UGYANAHHOZ a fizikai eszközhöz tartozik-e."""
    stems = set()
    for raw in [(dev or {}).get('id') or '', (dev or {}).get('pnp_id') or ''] + \
               list((dev or {}).get('all_hwids') or []):
        s = (raw or '').upper()
        m = re.match(r'(USB\\VID_[0-9A-F]{4}&PID_[0-9A-F]{4})', s) or \
            re.match(r'((?:PCI|HDAUDIO)\\(?:FUNC_\d+&)?VEN_[0-9A-F]{4}&DEV_[0-9A-F]{4})', s)
        if m:
            stems.add(m.group(1))
    return stems


def pnputil_bound_devices(stdout):
    """A pnputil kimenetéből az ESZKÖZ-PÉLDÁNYOK, amikre a csomag ténylegesen rákötött.

    A `pnputil /add-driver ... /install` a telepített INF-ek után kiírja, melyik eszközre
    került rá vagy melyiken naprakész:
        Driver package installed on device:  USB\\VID_041E&PID_3274&MI_00\\7&887c350&0&0000
        Driver package is up-to-date on device: USB\\VID_...
    Ez az EGYETLEN olyan adat, amiből látszik, hogy egy composite USB szülőre szánt
    csomag a GYEREK-interfészre ment fel - a szülő INF-je ilyenkor jogosan marad usb.inf,
    és a régi kötés-ellenőrzés emiatt hamisan "nem vette át"-ot jelentett."""
    return [inst for _, inst in _pnputil_device_lines(stdout)]


def _pnputil_device_lines(stdout):
    """(állapot, példány) párok a pnputil kimenetéből; állapot: 'installed' / 'up-to-date'."""
    return [(m.group(1).lower(), m.group(2).strip().upper())
            for m in re.finditer(r'(installed|up-to-date)\s+on\s+device\s*:?\s*(\S+)',
                                 stdout or '', re.IGNORECASE)]


def _subsys_tokens(ids):
    return {m.group(1) for s in ids
            for m in [re.search(r'&(SUBSYS_[0-9A-F]{8})', (s or '').upper())] if m}


def inf_is_placeholder(text):
    """Az INF dátuma (`DriverVer`) régebbi-e a Windows saját drivereinek egységes 2006-06-21-i dátumánál?
    Az Intel elnevező chipset-INF-jei ilyenek (1968-07-18): azonos egyezésnél szándékosan mindig veszítenek.
    Olvashatatlan vagy hiányzó dátumra False (nem tudjuk)."""
    m = re.search(r'^\s*DriverVer\s*=\s*(\d{1,2})/(\d{1,2})/(\d{4})', text or '', re.IGNORECASE | re.MULTILINE)
    return bool(m) and (int(m.group(3)), int(m.group(1)), int(m.group(2))) < (2006, 6, 21)


def package_bound_to_device_family(stdout, dev, own_uptodate_counts=True):
    """Rákötött-e a csomag az eszköz SAJÁT családjának valamelyik példányára (akár egy
    gyerek-interfészre)? A kötés-ellenőrzés ezt fogadja el sikerként akkor is, ha maga
    a lekérdezett (szülő) eszköz INF-je nem változott.

    `own_uptodate_counts=False`: a SAJÁT példányra írt "up-to-date" nem bizonyíték. Akkor
    kell, ha tudjuk, hogy az eszköz INF-je nem változott, és nem a mi csomagunk: ilyenkor
    az "up-to-date" azt jelenti, hogy a Windows a MEGLÉVŐ (jobb rangú) driverét tartotta
    meg, és a mi csomagunkat nem vette át (2026-10-12, Lenovo 20KG: Intel I219-LM és DPTF)."""
    stems = _hwid_family_stems(dev)
    # MÁS ALAPLAP UGYANOLYAN CHIPJE NEM A CSALÁD (2026-10-12): a vándorló teszt-SSD-n
    # ugyanazon a PCI-helyen (`3&11583659&0&FE`) ott állnak a korábbi gépek (Dell, HP,
    # másik Lenovo) szellemeszközei, más SUBSYS-szel. A pnputil ezekre "installed"-et ír,
    # és a VEN&DEV-törzs illesztése ebből hamis "✅ telepítve"-t csinált, miközben a
    # valódi eszköz "up-to-date" maradt a régi driverén. Ha mindkét oldal közöl SUBSYS-t,
    # és nincs közös, az egy másik gép eszköze.
    own_subsys = _subsys_tokens([(dev or {}).get('pnp_id') or '', (dev or {}).get('id') or '']
                                + list((dev or {}).get('all_hwids') or []))
    # MAGA AZ ESZKÖZ IS ELÉG BIZONYÍTÉK, nem csak a családja (2026-09-26). A családtörzs
    # csak USB/PCI/HDAUDIO alakot ismer, tehát egy ACPI- vagy HID-eszköznél (tapipad,
    # AMD GPIO/I2C, Wacom) a függvény MINDIG hamisat adott - akkor is, ha a pnputil szó
    # szerint kiírta, hogy a csomag épp erre a példányra ment fel. Két következménye volt:
    # a szűkített INF-telepítés ezeknél MINDIG "nem volt elég"-nek látszott és a teljes
    # csomag is felment (pont az a 212 INF-es kerülő, amit a szűkítés megspórolna), a
    # kötés-ellenőrzés pedig a gyerek-interfész esetén hamis "nem vette át"-ot adhatott.
    # A példány-azonosító (vagy egy saját hardver-azonosító + `\\` + példányszám) egyezése
    # nem következtetés, hanem maga a tény.
    own = {(dev or {}).get('pnp_id', '').strip().upper()} - {''}
    own_hw = [str(h).strip().upper() for h in ((dev or {}).get('all_hwids') or []) if h]
    for state, inst in _pnputil_device_lines(stdout):
        if inst in own or any(inst.startswith(h + '\\') for h in own_hw):
            if state == 'up-to-date' and not own_uptodate_counts:
                continue
            return True
        inst_subsys = _subsys_tokens([inst])
        if own_subsys and inst_subsys and not (own_subsys & inst_subsys):
            continue
        for stem in stems:
            if inst.startswith(stem + '&') or inst.startswith(stem + '\\') or inst == stem:
                return True
    return False


# ============================================================================
# PENDING-REBOOT FELISMERÉS (AutoFix: mikor értelmetlen tovább telepíteni)
# ============================================================================

# A négy klasszikus "újraindítás függőben" jelző. Bármelyik elég.
PENDING_REBOOT_PS = r"""
$p = $false
if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') { $p = $true }
if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') { $p = $true }
if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootInProgress') { $p = $true }
try {
    $v = Get-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager' -Name PendingFileRenameOperations -ErrorAction Stop
    if ($v.PendingFileRenameOperations) { $p = $true }
} catch {}
if ($p) { Write-Output 'PENDING' } else { Write-Output 'CLEAN' }
"""


def is_reboot_pending(run):
    """Igaz, ha a rendszer "újraindítás függőben" állapotban van.

    MIÉRT KELL: terepen bizonyított (Build 214 és 218, Dell OptiPlex 7060, kétszer
    egyformán) - amint egy tárolóvezérlő-driver (Intel RST, iaAHCIC/iastorhsa) települ,
    a gép pending-reboot állapotba kerül, és onnantól a WUA a session ÖSSZES további
    telepítésére orcFailed(4)-et ad, DARABONKÉNT ~143 MP VÁRAKOZÁS UTÁN. A 8 maradék
    csomag így ~20 percet evett meg feleslegesen, ráadásul a driverek a DriverStore-ba
    valójában felkerültek (a "hiba" hamis negatív volt). Ilyenkor az egyetlen értelmes
    lépés: kör vége, reboot, és a maradék a következő lábon települ tisztán.

    Hiba esetén False (óvatos alapértelmezés: inkább menjen tovább, mint hogy egy
    registry-olvasási hiba miatt fölöslegesen újraindítsuk a gépet)."""
    try:
        res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", PENDING_REBOOT_PS],
                  timeout=60)
        return 'PENDING' in (res.stdout or '')
    except Exception as e:
        logging.warning(f"[WU] Pending-reboot ellenőrzés sikertelen (folytatjuk): {e}")
        return False


def _install_abort_reason(consecutive_failures, reboot_pending):
    """A telepítő kör megszakításának oka (vagy None) - az _iter_process_lines
    abort_check callbackjének közös döntési logikája, mindkét AutoFix ág ezt hívja.

    - 'reboot': pending-reboot állapot; a maradék csomag ebben a session-ben úgysem
      tud rendesen települni (lásd is_reboot_pending).
    - 'failstreak': WU_MAX_CONSECUTIVE_FAILURES egymást követő telepítési hiba. Ez a
      védőháló arra az esetre, ha a session más okból mérgeződik meg, és a
      pending-reboot jelzők mégsem állnak - darabonként 2,5 perc a tovább-őrlés ára."""
    if reboot_pending:
        return 'reboot'
    if consecutive_failures >= WU_MAX_CONSECUTIVE_FAILURES:
        return 'failstreak'
    return None


def pending_reboot_victim(round_failed, aborted_reason):
    """Az a bukott csomag, amelyik NEM a saját hibájából bukott - ezt nem szabad
    véglegesen kizárni a lánc további lábaiból. Nincs ilyen -> None.

    MIÉRT: a kör a 'reboot' okot csak úgy kaphatja meg, hogy egy telepítési hiba UTÁN
    lekérdezett `is_reboot_pending` PENDING-et adott (lásd _install_abort_reason) - és
    az első ilyen válasznál azonnal megszakítunk. Vagyis pontosan a LEGUTOLSÓ bukott
    csomag az, amelyik már a megmérgezett sessionben kapta a [kód=4]-et; a korábbi
    bukások ugyanabban a körben még PENDING=False mellett történtek, azok valódiak.
    A 'failstreak' megszakítás szintén valódi hibasorozat, ott nincs kegyelem.

    TEREPEN (2026-08-05, Dell Latitude 7400): az "Intel Corporation Bluetooth Driver
    Update (24.40.0.3)" volt a 16/20. csomag; [kód=4] + PENDING -> kör vége, majd a
    régi kód VÉGLEGESEN kizárta. Így a lánc további 2 lába meg sem próbálta újra, és a
    gép a 3 hónappal régebbi 24.20.0.3-mal zárt - pedig a gyógyír pont az az újraindítás
    volt, ami közvetlenül utána amúgy is megtörtént. (Az AutoFix attempt_counts-nál álló
    komment ugyanezt már ki is mondja: "Lábak közt viszont pont az újraindítás a
    gyógyír".) Ez nem tud végtelen kört okozni: egy friss booton, pending-reboot nélkül
    ugyanez a csomag már nem kap 'reboot' megszakítást, tehát ott bukásnál rendesen
    tiltólistára kerül - a láb-plafon (AUTOFIX_MAX_INSTALL_LEGS) pedig a végső korlát."""
    if aborted_reason != 'reboot' or not round_failed:
        return None
    return round_failed[-1]


def _filter_wu_older_duplicates(matches, wu_by_uid):
    """UGYANANNAK AZ ILLESZTŐPROGRAM-CSALÁDNAK csak a LEGÚJABB verzióját tartja meg.

    A WU ugyanarra az eszközre a csomag teljes történetét felajánlja: terepen egyetlen
    Intel UHD 630-ra 10 db iigd_ext Extension csomag jött 2018-tól (24.20.100.6287,
    26.20.100.6952, 26.20.100.7262 kétszer, 27.20.100.8190, ...), és az AutoFix mindet
    feltelepítette egymás után. Feleslegesen: csak a legújabb marad érvényben, a többi
    holt súlyként ül a DriverStore-ban (és a következő futás mindet törli-telepíti újra).

    Csoportosítás: (a csomag eszközre illő azonosítója, DriverClass, DriverProvider, DriverModel) -
    ez azonosít egy csomag-családot (nem a WU „fő” azonosítója: az kiadásonként más lehet, lásd
    `wu_hardware_ids`). A kulcs SZÁNDÉKOSAN szűk (a DriverModel is benne van): ha két
    valóban különböző csomagot vonnánk össze, az egyik SOHA nem települne fel - egy
    kimaradó dedup viszont csak annyit jelent, hogy a régi viselkedés marad. A győztes a
    legnagyobb verzió (a címből parse-olva); verzió híján a DriverVerDate dönt; ha egyik
    sincs, az első találat marad. Visszatérés:
    (megtartott matches, kiszűrt [{'title','reason'}] lista - a hívó logolja)."""
    groups = {}
    order = []
    for m in matches:
        wu = wu_by_uid.get(m.get('uid')) or {}
        ids = wu_hardware_ids(wu)
        key = (max(_wu_ids_on_device(ids, m.get('device') or {}) or ids[:1] or [''], key=len).lower(),
               (wu.get('DriverClass') or '').lower(),
               (wu.get('DriverProvider') or '').lower(),
               (wu.get('DriverModel') or '').lower())
        if not any(key):
            # Nincs mire csoportosítani - a találat érintetlenül marad.
            key = ('__egyedi__', m.get('uid'), '', '')
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append((m, wu))

    kept = []
    skipped = []
    for key in order:
        items = groups[key]
        if len(items) == 1:
            kept.append(items[0][0])
            continue

        def _rank(item):
            # DÁTUM az elsődleges, a verzió csak azonos dátumnál dönt (közös szabály:
            # release_rank). Korábban fordítva volt, és egy gyártói verziósémaváltás
            # ilyenkor a RÉGEBBI csomagot tartotta meg a családból - pont az a hiba,
            # ami miatt a katalógus sor-választása is dátum-elsődlegű.
            m, wu = item
            return release_rank(wu.get('DriverVerDate'),
                                m.get('title', '') or wu.get('Title', ''))

        best = max(items, key=_rank)
        for m, _wu in items:
            if m is best[0]:
                kept.append(m)
            else:
                skipped.append({'title': m.get('title', ''),
                                'reason': f"ugyanazon driver újabb kiadása is elérhető: {best[0].get('title', '')}"})
    return kept, skipped


class WuInstallLog:
    """A telepítő szkript sorai -> melyik KÉRT csomaggal mi lett. A lánc és a kézi telepítés közös
    könyvelése (2026-12-23).

    A cím nem azonosít: a WU ugyanazt a címet több UpdateID-val is adja (terep: iigd_ext
    26.20.100.7262 kétszer), ezért minden csomagot a kulcsa (UpdateID, annak híján a címe) jelöl.
    A szkript `UID:` sora mondja meg, kiről szólnak a következő sorok; ha ismeretlen azonosító vagy
    nincs ilyen sor (HWID-szűrésű tétel), a cím szerinti első, még el nem dőlt csomag számít."""

    def __init__(self, requested):
        self.titles = dict(requested)          # kulcs -> cím, a kérés sorrendjében
        self.found, self.ok, self.failed, self.dl_failed = [], [], [], []
        self._uid = None

    def start(self, uid):
        self._uid = uid

    def _key(self, title, decided):
        if self._uid in self.titles:
            return self._uid
        return next((k for k, t in self.titles.items() if t == title and k not in decided), title)

    def add(self, kind, title):
        """`kind`: found / ok / failed / dl_failed. Visszaadja a csomag kulcsát."""
        lista = getattr(self, kind)
        key = self._key(title, self.found if kind == 'found' else self.ok + self.failed + self.dl_failed)
        self.titles.setdefault(key, title)
        lista.append(key)
        return key

    def unoffered(self):
        """A KÉRT csomagok közül azok, amelyek a szkript telepítési listájába be sem kerültek.

        A szkript a saját WUA-keresésének MINDEN találatán végigmegy, és amit nem kértünk, arra `SKIP:`
        sort ír - a SKIP-ek többsége tehát normális. A valódi jel az, ha egy KÉRT csomagra nem jön
        `FOUND:`: eddig NÉMÁN eltűnt (terep, Build 224: 3 kért csomag, TOTAL 2, a harmadikról egy szó sem).
        Jellemzően azért, mert az előző kör után a szerver már telepítettként látja."""
        return [k for k in self.titles if k not in self.found and k not in self.ok + self.failed + self.dl_failed]

    def confirm_failed(self, pkgs_before, pkgs_after):
        """A "bukott" csomagok közül azok, amelyeket a DriverStore igazol (verify_failed_installs);
        átkerülnek a sikeresek közé. Visszatérés: a kulcsaik."""
        t = self.titles
        jo = verify_failed_installs([t[k] for k in self.failed], pkgs_before, pkgs_after, [t[k] for k in self.ok])
        keys = [k for k in self.failed if t[k] in jo]
        self.failed = [k for k in self.failed if k not in keys]
        self.ok += keys
        return keys


def verify_failed_installs(failed_titles, pkgs_before, pkgs_after, ok_titles=()):
    """A "sikertelen" telepítések UTÓELLENŐRZÉSE a DriverStore alapján.

    MIÉRT: a WUA orcFailed(4)-et ad vissza olyan csomagokra is, amelyeket a PnP közben
    rendben letett a DriverStore-ba (terepen bizonyított: a 8 "bukott" driver mindegyike
    - iastorhsa_ext 17.11.3.1010, e1d 12.19.2.57, heci 2433.6.3.0, Dell firmware
    0.1.32.0, unifying_receiver 2.0.998.0 stb. - ott volt a következő DISM listában).
    Ezek hamis negatívok: nem szabad se hibaként jelenteni, se a további körökből
    véglegesen kizárni őket.

    Módszer: a kör ELŐTTI és UTÁNI third-party csomaglista különbsége adja az újonnan
    felkerült csomagokat; ha egy bukott cím verziója (a cím tartalmazza, pl.
    "Intel - Net - 12.19.2.57") szerepel az újak verziói közt, a telepítés valójában
    sikerült. Visszatérés: azon címek halmaza, amelyek igazoltan felkerültek.

    DARABRA számol (2026-12-23): több csomagnak is lehet ugyanaz a verziója (Intel chipset
    10.1.x), ezért egy testvér sikere nem igazolja a bukottat. Annyi új csomag kell az adott
    verzióból, ahány ilyen verziójú cím a körben sikerült (`ok_titles`) ÉS bukott; ha kevesebb
    van, nem tudjuk, melyik ment fel, és egyiket sem állítjuk."""
    before_pub = {(p.get('published') or '').lower() for p in (pkgs_before or [])}
    new_versions = Counter()
    for p in (pkgs_after or []):
        if (p.get('published') or '').lower() in before_pub:
            continue
        ver = _parse_driver_version(p.get('version'))
        if ver:
            new_versions[ver] += 1
    needed = Counter(_parse_driver_version(t) for t in list(failed_titles) + list(ok_titles or ()))
    verified = set()
    for title in failed_titles:
        ver = _parse_driver_version(title)
        if ver and new_versions[ver] >= needed[ver]:
            verified.add(title)
        elif ver and new_versions[ver]:
            logging.info(f"[WU] Utóellenőrzés: a(z) {title} verziójából {new_versions[ver]} új csomag van, de "
                         f"{needed[ver]} ilyen telepítés futott - nem igazolható, hogy ez felment.")
    return verified


def log_wu_result_line(line):
    """A telepítő szkript `RESULT:` sora (WUA eredménykód, HResult) a NAPLÓBA; True, ha az volt.
    A 3-as kód („sikerült, hibákkal”) a képernyőn siker: enélkül a naplóból nem látszott, melyik volt az
    (2026-12-23, Dell G15: a WUA sikert adott egy fel nem került grafikus driverre)."""
    if not line.startswith('RESULT:'):
        return False
    tiszta = re.search(r'\brc=2 hr=0x[0-7]', line)     # a 0x0… HResult siker (pl. „újraindítás kell”)
    logging.log(logging.INFO if tiszta else logging.WARNING, f"[WU_INSTALL] {line}")
    return True


def _build_wu_install_ps(target_uids=(), target_hwids=(), match_system_devices=False):
    """A WUA (Microsoft.Update.Session) telepítő PowerShell script EGYETLEN forrása.
    Szűrési módok (vagylagosak egy csomagra, de kombinálhatók egy híváson belül):
    - target_uids: pontos UpdateID egyezés (manuális telepítés + GUI AutoFix),
    - target_hwids: HWID prefix-egyezés, tartalék UpdateID nélküli pool-elemekhez,
    - match_system_devices: a gép ÖSSZES jelenlévő eszközéhez párosítás a scripten belül
      (CLI AutoFix - ott nincs Python-oldali előszűrés).
    Ha egyik szűrő sincs megadva, SEMMIT nem telepít (EMPTY) - nincs "mindent telepít" mód!
    A letöltés SZINKRON $DL.Download() - SOHA ne cseréld BeginDownload($null,...)-ra, az
    null callbackekkel azonnal NullReferenceException-nel elhal (Build ~192 regresszió).
    Kimeneti protokoll (a hívók ezt parse-olják): INIT/SEARCH/UID/FOUND/SKIP/TOTAL/DLONE/
    INSTONE/OK/OKRB/FAIL/EMPTY/DONE/ERROR prefixű sorok. Az `UID:` sor azt a csomagot nevezi
    meg, amelyikről a KÖVETKEZŐ sorok szólnak: a cím nem azonosít (2026-12-23), a WU ugyanazt
    a címet több UpdateID-val is adja. Az OKRB ugyanaz mint az OK,
    de a WUA jelezte, hogy a driver csak ÚJRAINDÍTÁS után él ($IR.RebootRequired) -
    a sikeres számlálóba beleszámít, a hívó dönt a reboot-jelzés megjelenítéséről."""
    uid_list_ps = ','.join(f"'{_ps_quote(u)}'" for u in target_uids)
    hwid_list_ps = ','.join(f"'{_ps_quote(str(h).upper())}'" for h in target_hwids)
    match_sys_ps = '$true' if match_system_devices else '$false'
    return ('$TargetUIDs = @(' + uid_list_ps + ')\n'
            '$TargetHWIDs = @(' + hwid_list_ps + ')\n'
            '$MatchSystemDevices = ' + match_sys_ps + '\n') + r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {
    Write-Output "INIT: Windows Update Session létrehozása..."
    $Session = New-Object -ComObject Microsoft.Update.Session
    $Searcher = $Session.CreateUpdateSearcher()
    try { $SM = New-Object -ComObject Microsoft.Update.ServiceManager; $SM.AddService2("7971f918-a847-4430-9279-4a52d1efe18d", 7, "") | Out-Null } catch {}
    $Searcher.ServerSelection = 3
    $Searcher.ServiceID = "7971f918-a847-4430-9279-4a52d1efe18d"
    $WantUIDs = @($TargetUIDs | Select-Object -Unique)
    $UidOnly = ($WantUIDs.Count -gt 0 -and $TargetHWIDs.Count -eq 0 -and -not $MatchSystemDevices)
    # OPCIONÁLIS (BrowseOnly=1) driverek KIFEJEZETT keresése is (2026-09-27): így a
    # kijelölt opcionális driver akkor is megvan, ha az alap-feltétel kihagyná - az
    # UpdateID-szerinti összevonás miatt kétszer semmi nem kerül be. Lásd _search_wu_api.
    # Csak UpdateID-szűrésnél: ha az alap-keresés már MINDEN kért azonosítót hozott, a
    # második keresés semmit nem adhatna hozzá - kimarad (2026-10-21).
    function Find-Drivers([bool]$online) {
        $Searcher.Online = $online
        $all = New-Object System.Collections.ArrayList
        $seen = @{}
        foreach ($U in $Searcher.Search("IsInstalled=0 and Type='Driver'").Updates) { $seen[$U.Identity.UpdateID] = $true; [void]$all.Add($U) }
        $missing = @($WantUIDs | Where-Object { -not $seen.ContainsKey($_) })
        if (-not $UidOnly -or $missing.Count -gt 0) {
            try {
                foreach ($U in $Searcher.Search("IsInstalled=0 and Type='Driver' and BrowseOnly=1").Updates) { if (-not $seen.ContainsKey($U.Identity.UpdateID)) { $seen[$U.Identity.UpdateID] = $true; [void]$all.Add($U) } }
            } catch {}
        }
        return ,$all
    }
    # ELŐBB A HELYI GYORSÍTÓTÁR (2026-10-21, explicit user decision: a kézi telepítés ne
    # keressen újra mindent). A szken épp most töltötte le a WU-adatokat; a kért UpdateID-k
    # ugyanazok. Mérve: online 12,8 mp / a T440s-en 68 mp, gyorsítótárból 1,1 mp, azonos
    # találatokkal. Ha bármelyik kért azonosító nincs meg, vagy a letöltés bukik, az eddigi
    # online keresés jön - tehát legfeljebb ugyanott tartunk, ahol eddig.
    $AllUpdates = $null
    $FromCache = $false
    if ($UidOnly) {
        try {
            $c = Find-Drivers $false
            $hit = @($c | Where-Object { $WantUIDs -contains $_.Identity.UpdateID })
            if ($hit.Count -ge $WantUIDs.Count) {
                $AllUpdates = $c; $FromCache = $true
                Write-Output "SEARCH: A kért driverek a Windows Update helyi gyorsítótárában megvannak - nincs új keresés."
            } else {
                Write-Output "SEARCH: A gyorsítótárban $($hit.Count)/$($WantUIDs.Count) kért driver van - online keresés..."
            }
        } catch { Write-Output "SEARCH: A gyorsítótár nem olvasható ($($_.Exception.Message)) - online keresés..." }
    }
    if ($null -eq $AllUpdates) {
        Write-Output "SEARCH: Driver frissítések keresése..."
        $AllUpdates = Find-Drivers $true
    }
    $OnlineByUid = $null
    if ($AllUpdates.Count -eq 0) { Write-Output "EMPTY: Nem található elérhető driver frissítés."; return }

    $systemHWIDs = @()
    if ($MatchSystemDevices) {
        $pnpDevs = Get-WmiObject Win32_PnPEntity | Where-Object { $_.Present -eq $true -and $_.ConfigManagerErrorCode -ne 45 }
        foreach ($dev in $pnpDevs) {
            if ($dev.HardwareID) {
                foreach ($hid in $dev.HardwareID) { $systemHWIDs += "$hid".ToUpper() }
            }
            if ($dev.PNPDeviceID) { $systemHWIDs += "$($dev.PNPDeviceID)".ToUpper() }
        }
    }

    $ToInstall = New-Object -ComObject Microsoft.Update.UpdateColl
    foreach ($U in $AllUpdates) {
        $matchFound = $false
        if ($TargetUIDs.Count -gt 0 -and $TargetUIDs -contains $U.Identity.UpdateID) { $matchFound = $true }
        if (-not $matchFound -and $TargetHWIDs.Count -gt 0) {
            foreach ($hwid in $U.DriverHardwareID) {
                if (-not $hwid) { continue }
                $hUpper = "$hwid".ToUpper()
                foreach ($tgt in $TargetHWIDs) {
                    if ($tgt.StartsWith($hUpper) -or $hUpper.StartsWith($tgt)) {
                        $matchFound = $true; break
                    }
                }
                if ($matchFound) { break }
            }
        }
        if (-not $matchFound -and $MatchSystemDevices) {
            foreach ($hwid in $U.DriverHardwareID) {
                if (-not $hwid) { continue }
                $hUpper = "$hwid".ToUpper()
                foreach ($sys_hid in $systemHWIDs) {
                    if ($sys_hid.StartsWith($hUpper) -or $hUpper.StartsWith($sys_hid)) {
                        $matchFound = $true; break
                    }
                }
                if ($matchFound) { break }
            }
        }
        if (-not $matchFound) { Write-Output "SKIP: $($U.Title)"; continue }
        if (-not $U.EulaAccepted) { $U.AcceptEula() }
        $ToInstall.Add($U) | Out-Null
        Write-Output "UID: $($U.Identity.UpdateID)"
        Write-Output "FOUND: $($U.Title)"
    }
    if ($ToInstall.Count -eq 0) { Write-Output "EMPTY: Nem található egyező driver. (Lehet, hogy időközben települt vagy lekerült a szerverről - futtass új szkennelést!)"; return }
    $total = $ToInstall.Count; Write-Output "TOTAL: $total"
    $s = 0; $f = 0
    for ($i = 0; $i -lt $total; $i++) {
        $U = $ToInstall.Item($i); $t = $U.Title; $idx = $i + 1
        Write-Output "UID: $($U.Identity.UpdateID)"
        Write-Output "DLONE: $idx/$total $t"
        $SC = New-Object -ComObject Microsoft.Update.UpdateColl; $SC.Add($U) | Out-Null
        $DL = $Session.CreateUpdateDownloader(); $DL.Updates = $SC
        $DR = $null; $dlErr = ''
        try { $DR = $DL.Download() } catch { $dlErr = $_.Exception.Message }
        if ($FromCache -and (-not $DR -or ($DR.ResultCode -ne 2 -and $DR.ResultCode -ne 3))) {
            # A gyorsítótárból vett objektummal nem jött le: ugyanaz a csomag friss, online
            # keresésből (egyszer, az összes hátralévőhöz).
            Write-Output "SEARCH: A gyorsítótárból vett csomag nem töltődött le ($t) - online újrakeresés..."
            if ($null -eq $OnlineByUid) { $OnlineByUid = @{}; foreach ($X in (Find-Drivers $true)) { $OnlineByUid[$X.Identity.UpdateID] = $X } }
            $X = $OnlineByUid[$U.Identity.UpdateID]
            if ($X) {
                if (-not $X.EulaAccepted) { $X.AcceptEula() }
                $U = $X; $SC = New-Object -ComObject Microsoft.Update.UpdateColl; $SC.Add($U) | Out-Null
                $DL.Updates = $SC; $DR = $null; $dlErr = ''
                try { $DR = $DL.Download() } catch { $dlErr = $_.Exception.Message }
            }
        }
        if ($dlErr) { Write-Output "FAIL: [LETÖLTÉS HIBA] $t - $dlErr"; $f++; continue }
        if (-not $DR -or ($DR.ResultCode -ne 2 -and $DR.ResultCode -ne 3)) { Write-Output "FAIL: [LETÖLTÉS HIBA kód=$($DR.ResultCode)] $t"; $f++; continue }
        Write-Output "INSTONE: $idx/$total $t"
        $Inst = $Session.CreateUpdateInstaller(); $Inst.Updates = $SC
        try { $IR = $Inst.Install() } catch { Write-Output "FAIL: [TELEPÍTÉS HIBA] $t"; $f++; continue }
        $rc = $IR.GetUpdateResult(0).ResultCode
        $rb = $false; try { $rb = [bool]$IR.RebootRequired } catch {}
        $hr = '?'; try { $hr = '0x{0:X8}' -f $IR.GetUpdateResult(0).HResult } catch {}
        Write-Output "RESULT: rc=$rc hr=$hr reboot=$rb $t"
        if ($rc -eq 2 -or $rc -eq 3) {
            if ($rb) { Write-Output "OKRB: $t" } else { Write-Output "OK: $t" }
            $s++
        } else { Write-Output "FAIL: [kód=$rc] $t"; $f++ }
    }
    Write-Output "DONE: Sikeres=$s, Sikertelen=$f"
} catch { Write-Output "ERROR: $($_.Exception.Message)" }
"""


# ============================================================================
# NYOMTATÓ-VÉDELEM 2.0 - KÖZÖS MAG (GUI AutoFix + CLI AutoFix)
# Terepi igény: az ügyfélgépeken a nyomtatónak a driver-fix UTÁN is működnie
# kell. A puszta osztály-alapú kihagyás (Printer/PrintQueue/Image) NEM elég:
# egy multifunkciós HP/Canon csomag segéd-driverei USB/Ports/SYSTEM osztályba
# esnek (pl. mvusbews.inf, hppscnd.inf, hpbuio70l.inf - valós gépről), amiket a
# régi szűrő törölt, és a WU nem feltétlenül rakja vissza a gyári csomagot.
# ============================================================================

# Nyomtató-gyártó kulcsszavak: ha egy jelenlévő nyomtatási/szkennelési komponens
# szolgáltatója (provider) ezek egyikére illik, akkor a gépen lévő ÖSSZES ilyen
# szolgáltatójú third-party csomag védetté válik. Szándékosan túl-védő: pl. HP
# laptopon HP nyomtatóval a HP rendszer-driverek is megmaradnak - ezeket a WU
# úgyis visszarakná, a nyomtató működése viszont pótolhatatlan.
PRINTER_VENDOR_KEYWORDS = [
    'hewlett', 'hp inc', 'canon', 'epson', 'seiko', 'brother', 'samsung',
    'lexmark', 'kyocera', 'ricoh', 'xerox', 'oki ', 'okidata', 'zebra',
    'pantum', 'konica', 'minolta', 'dymo', 'star micronics', 'citizen',
    'bixolon', 'godex', 'tsc ', 'sagem', 'olivetti', 'toshiba tec', 'sharp',
]

# ============================================================================
# "EZ A CSOMAG NYOMTATÓ-DRIVER?" - A BEDUGOTTSÁGTÓL FÜGGETLENÜL (2026-09-17)
# ============================================================================
# EXPLICIT USER DECISION, és a hozzá tartozó forgatókönyv: *"elhozza a gépet az ember
# szervizre, de mivel nincs bedugva a laptopja a nyomtatójába, én meg újradriverezem,
# aztán letörli a nyomtató driverét, mert nem rejtette el, mert nem volt épp bedugva"*.
# A szervizben lévő laptop mellett SOHA nincs ott az ügyfél nyomtatója - a "jelenlévő
# nyomtató használja" jel tehát alapesetben hiányzik, és nem szabad rá támaszkodni.
#
# A KÉRDÉS EZÉRT MAGÁRÓL A CSOMAGRÓL DŐL EL, három jelből (mind mérve a fejlesztői gép
# 144 csomagján, 2026-09-17):
#   1) OSZTÁLY (27 db): az INF saját `Class=` sora nyomtató/szkenner osztály. A `Dot4`
#      és `Dot4Print` (IEEE 1284.4) is ide tartozik - azok nélkül a multifunkciós
#      nyomtatók fele kimaradna.
#   2) KULCSSZÓ AZ INF-BEN (10 db): `printer`, `laserjet`, `deskjet`, `dot4`, `scanner`…
#      Ez fogja meg a `dot4.inf`, `hpbuio160f.inf`, `hppscnd.inf`, `hpippstub.inf`
#      csomagokat, amik USB/System osztályban ülnek, de nyomtatót szolgálnak ki.
#      A **`fax` SZÁNDÉKOSAN NINCS A LISTÁN**: 14 Samsung MODEM INF-je tartalmazza
#      (egy modem tud faxolni), tehát hamis pozitívot adna.
#   3) AZONOS FIZIKAI ESZKÖZ (2 db): a csomag ugyanarra a `VID_xxxx&PID_yyyy` párra
#      hivatkozik, mint egy már nyomtatónak minősített INF. Ez a legerősebb jel, mert
#      eszköz-azonosság: a `mvusbews.inf`-ben egyetlen "printer" szó sincs, de a
#      `USB\VID_03F0&PID_002A&MI_01` ugyanaz a HP LaserJet P1100, amit a `hp1100.inf`
#      kiszolgál (csak a másik interfésze). Az `&MI_xx` interfész-szám ezért NEM része
#      az összehasonlításnak.
#
# MIÉRT NEM ELÉG A GYÁRTÓNÉV (a `_is_printer_protected` 3. ága): a gépen mérve az
# 102 védett csomagból 84 csak a gyártónév miatt volt az, és abból **70 SAMSUNG
# TELEFON-driver** (ADB, modem, COM-port, hálózati kártya) - pusztán azért, mert van egy
# Samsung nyomtató is a gépen. A fenti három jellel a 72 Samsung csomagból pontosan 2
# minősül nyomtatónak (`ssa6m.inf`, `prnsacl1.inf` - mindkettő `Class=Printer`), és
# NULLA telefon-driver csúszik be.
PRINTER_INF_CLASSES = {'printer', 'printqueue', 'image', 'dot4', 'dot4print', 'printerupgrade'}
_PRINTER_INF_KW_RE = re.compile(
    r'\b(printer|printers|printing|nyomtat|scanner|dot4|deskjet|laserjet|officejet|'
    r'pixma|imageclass|wsdprint|mopria|printqueue)\b', re.IGNORECASE)
_INF_CLASS_RE = re.compile(r'^\s*Class\s*=\s*"?(\w+)', re.IGNORECASE | re.MULTILINE)
# A KULCSSZÓ-ÁG CSAK EZEKBEN AZ OSZTÁLYOKBAN ÉRVÉNYES. MIÉRT (2026-09-17, a saját
# ellenőrzésem fogta meg, mielőtt kiment volna): az ESET vírusirtó `eamonm.inf`-je
# `Class=AntiVirus`, és a szövegében ott a "scanner" szó - a VÍRUS-scanner miatt.
# Kulcsszó-alapon tehát a gép védelmi drivere tűnt volna el a listáról "nyomtatóként".
# Nyomtató-kiszolgáló komponens a gyakorlatban USB/System/Ports osztályban ül (mérve:
# dot4.inf, hpbuio*.inf = USB; hppscnd.inf = SYSTEM); egy AntiVirus/Net/Modem/Display
# osztályú csomag sosem az. Az OSZTÁLY- és az ESZKÖZ-ág ettől függetlenül fut - azok
# nem szövegre, hanem a csomag deklarált tulajdonságaira épülnek.
_PRINTER_KW_ALLOWED_CLASSES = {'usb', 'usbdevice', 'system', 'ports', ''}
# A FIZIKAI eszköz azonosítója: VID+PID, az interfész-szám (&MI_xx) NÉLKÜL.
_INF_VIDPID_RE = re.compile(r'VID_([0-9A-F]{4})&PID_([0-9A-F]{4})', re.IGNORECASE)


def _printer_inf_facts(published, inf_dir, reader):
    """Egy published INF-ből: (osztály kisbetűvel, van-e nyomtató-kulcsszó, VID:PID halmaz)."""
    text = reader(os.path.join(inf_dir, published))
    if not text:
        return '', False, set()
    m = _INF_CLASS_RE.search(text)
    cls = (m.group(1).lower() if m else '')
    ids = {f'{a.upper()}:{b.upper()}' for a, b in _INF_VIDPID_RE.findall(text)}
    return cls, bool(_PRINTER_INF_KW_RE.search(text)), ids


def identify_printer_packages(drivers, protected_infs=None, inf_dir=None, reader=None):
    """MELYIK CSOMAG NYOMTATÓ-DRIVER? -> {published_kisbetűvel: ok}

    Az ok: 'osztaly' | 'kulcsszo' | 'hasznalja' | 'eszkoz'. A teljes indoklás és a mért
    számok fentebb. A `protected_infs` (a jelenlévő nyomtatók által használt INF-ek)
    opcionális kiegészítés - ha van, azt is elfogadjuk bizonyítéknak, de a felismerés
    NEM támaszkodik rá: a szervizben a nyomtató nincs a gép mellett.

    Két körben dolgozik: előbb a magától bizonyítható csomagok, majd azok FIZIKAI
    eszközei (VID:PID) alapján a hozzájuk tartozó további komponensek."""
    if reader is None:
        reader = _read_text_best_effort
    inf_dir = inf_dir or os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'INF')
    protected_infs = protected_infs or set()

    facts = {}
    for d in drivers or []:
        pub = (d.get('published') or '').strip().lower()
        if pub:
            facts[pub] = _printer_inf_facts(pub, inf_dir, reader)

    found = {}
    for d in drivers or []:
        pub = (d.get('published') or '').strip().lower()
        orig = (d.get('original') or '').strip().lower()
        if not pub:
            continue
        cls, has_kw, _ids = facts.get(pub, ('', False, set()))
        if cls in PRINTER_INF_CLASSES:
            found[pub] = 'osztaly'
        elif pub in protected_infs or orig in protected_infs:
            found[pub] = 'hasznalja'
        elif has_kw and cls in _PRINTER_KW_ALLOWED_CLASSES:
            found[pub] = 'kulcsszo'

    # 2. kör: ugyanaz a FIZIKAI eszköz (VID:PID), mint egy már felismert nyomtatóé.
    printer_devices = set()
    for pub in found:
        printer_devices |= facts.get(pub, ('', False, set()))[2]
    if printer_devices:
        for d in drivers or []:
            pub = (d.get('published') or '').strip().lower()
            if not pub or pub in found:
                continue
            if facts.get(pub, ('', False, set()))[2] & printer_devices:
                found[pub] = 'eszkoz'

    counts = {}
    for ok in found.values():
        counts[ok] = counts.get(ok, 0) + 1
    logging.info(f"[PRINTER-ID] {len(found)} nyomtató-csomag a(z) {len(drivers or [])} "
                 f"csomagból (okok: {counts}).")
    return found


_PRINTER_PROTECT_PS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out = @{ Infs = @(); Providers = @() }
try {
    Get-PrinterDriver -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.InfPath) { $out.Infs += [System.IO.Path]::GetFileName("$($_.InfPath)") }
        if ($_.Manufacturer) { $out.Providers += "$($_.Manufacturer)" }
    }
} catch {}
$out | ConvertTo-Json -Compress
"""

# A jelenlévő nyomtató/szkenner eszközök osztályai (az eszközfából olvasva).
_PRINTER_NODE_CLASSES = {'printer', 'printqueue', 'image'}


def _collect_printer_protection(run_fn, drivers=None, node_fn=None):
    """Összegyűjti, hogy a gépen JELENLÉVŐ nyomtatási/szkennelési komponensek ténylegesen
    melyik driver-csomagokat használják. Visszatérés: (védett INF-nevek halmaza kisbetűvel,
    pl. {'oem113.inf'}, érintett nyomtató-gyártó kulcsszavak halmaza). Forrás: minden felvett
    nyomtató drivere (Get-PrinterDriver InfPath) + minden jelenlévő Printer/PrintQueue/Image
    eszköz aktív INF-je (az eszközfából; `node_fn` teszteléshez cserélhető). Hiba esetén üres halmazok - olyankor csak a
    hagyományos osztály-alapú védelem él.

    `drivers`: ha a hívó átadja a csomaglistát, a védett halmazba bekerül minden csomag,
    amit az `identify_printer_packages` NYOMTATÓNAK ismer fel (INF-osztály, nyomtató-jel
    az INF-ben, azonos fizikai eszköz). MIÉRT KELL EZ (2026-09-17): e nélkül a
    törlés-védelem SZŰKEBB lehetne, mint a Driverek nézet lista-szűrője - vagyis a
    technikus nem látná a csomagot (mert a lista elrejti), a fix viszont kitörölné.
    Mérve pontosan ez állt elő a `Dot4`/`Dot4Print` osztályú csomagokkal: az INF-jük
    nyomtató-osztályú, de a dism által jelentett osztálynevük nem szerepel az
    `AUTOFIX_PRINTER_SKIP_CLASSES`-ben. A védelem így SOSEM lehet szűkebb a listánál."""
    protected_infs = set()
    printing_vendors = set()
    try:
        res = run_fn(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _PRINTER_PROTECT_PS],
                     encoding='utf-8', timeout=120)
        data = json.loads(res.stdout) if res and (res.stdout or '').strip() else {}
        infs = data.get('Infs') or []
        provs = data.get('Providers') or []
        if isinstance(infs, str):
            infs = [infs]
        if isinstance(provs, str):
            provs = [provs]
        for inf in infs:
            base = os.path.basename(str(inf)).strip().lower()
            if base.endswith('.inf'):
                protected_infs.add(base)
        for p in provs:
            pl = str(p).lower()
            for kw in PRINTER_VENDOR_KEYWORDS:
                if kw in pl:
                    printing_vendors.add(kw)
    except Exception as e:
        logging.warning(f"[PRINTER-PROTECT] Védett lista gyűjtése sikertelen (marad az osztály-alapú védelem): {e}")
    # A jelenlévő Printer/PrintQueue/Image eszközök INF-je AZ ESZKÖZFÁBÓL (2026-12-16):
    # ugyanaz a `DEVPKEY_Device_DriverInfPath`, amit korábban a PowerShell eszközönként
    # `Get-PnpDeviceProperty`-vel kérdezett le - egy Dell Latitude 7490-en a lekérdezés
    # 54-57 mp volt (kétszer, párhuzamosan), az eszközfa 0,2-0,4 mp.
    try:
        if node_fn is None:
            from app.win32 import enumerate_device_nodes as node_fn
        for n in node_fn() or []:
            if n.get('present') and (n.get('cls') or '').strip().lower() in _PRINTER_NODE_CLASSES:
                base = os.path.basename(str(n.get('inf') or '')).strip().lower()
                if base.endswith('.inf'):
                    protected_infs.add(base)
    except Exception as e:
        logging.warning(f"[PRINTER-PROTECT] Az eszközfa olvasása sikertelen (a jelenlévő nyomtatók "
                        f"INF-je kimarad, a driverből felismerés fut): {e}", exc_info=True)
    logging.info(f"[PRINTER-PROTECT] Védett INF-ek: {sorted(protected_infs)}, nyomtató-gyártók: {sorted(printing_vendors)}")
    # A CSOMAGBÓL FELISMERT nyomtatók (bedugott nyomtató nélkül is) - lásd a docstringet.
    if drivers:
        try:
            found = identify_printer_packages(drivers, protected_infs)
            uj = {p for p in found if p not in protected_infs}
            if uj:
                protected_infs |= uj
                logging.info(f"[PRINTER-PROTECT] +{len(uj)} csomag a driverből felismerve "
                             f"nyomtatóként (osztály/kulcsszó/fizikai eszköz): {sorted(uj)}")
        except Exception as e:
            logging.warning(f"[PRINTER-PROTECT] A csomag-alapú felismerés sikertelen: {e}")
    return protected_infs, printing_vendors


def collect_printer_packages(run_fn, drivers, target_os_path=None):
    """MELYIK CSOMAG NYOMTATÓ-DRIVER EZEN A GÉPEN -> a published nevek kisbetűs halmaza.

    EZ AZ EGYETLEN FORRÁS, ÉS EZ A LÉNYEGE (2026-09-17, explicit user decision: *"az 1
    katt fix is használja ugyanazt a core-t, mint a sima driver kezelő"*). Ugyanezt hívja
    a Driverek nézet lista-szűrője (`get_printer_driver_infs`) és az AutoFix
    törlés-védelme (mindkét út, plusz a törlési előnézet) - így a két képernyő
    SZERKEZETILEG nem mondhat mást ugyanarról a csomagról, és a "38 vs 100" típusú
    ellentmondás nem tud újra előállni.

    Három jelből dolgozik, és egyik sem függ attól, hogy be van-e dugva a nyomtató:
      - a dism által jelentett OSZTÁLY (`AUTOFIX_PRINTER_SKIP_CLASSES`),
      - `identify_printer_packages`: az INF-ből (osztály, nyomtató-jel, azonos fizikai
        eszköz) - ezt a `_collect_printer_protection` teszi a védett halmazba,
      - a jelenlévő nyomtatók által ténylegesen használt INF-ek (ha épp van bedugva
        nyomtató, az is bizonyíték - de nem feltétel).

    A GYÁRTÓNÉV-ÁG KIKERÜLT A DÖNTÉSBŐL (2026-09-17). A `PRINTER_VENDOR_KEYWORDS`
    megmarad, de már csak naplóz: azon az alapon védeni, hogy a csomag GYÁRTÓJÁNAK van
    nyomtatója a gépen, mérve 70 fölösleges csomagot hozott (a teljes Samsung
    telefon-driver készlet: modemek, ADB, hálókártyák, COM-portok, kamera, MTP), és
    NULLA valódi nyomtató-komponenst - azokat mind a fenti három jel fogta meg.

    ÖSSZEVONT HÍVÁS (2026-12-16): a Driverek nézet szűrője és a fix törlési előnézete
    ugyanabban a pillanatban, ugyanarra a csomaglistára kérdezi (terep, Dell Latitude 7490:
    két párhuzamos, egyenként 55-67 mp-es felderítés). Az azonos futtatóval és azonos
    csomaglistával érkező hívás megvárja az elsőt, és PRINTER_MEMO_TTL mp-ig annak
    eredményét kapja. A fix törlő lába külön folyamat, mindig frissen kérdez.

    `target_os_path` (2026-12-28): egy MÁSIK, nem futó Windows lemeze. Az `oemNN.inf` szám
    lemezenként mást jelent, ezért ott annak a Windowsnak az INF-jeit olvassuk, és a futó gép
    nyomtatói nem számítanak (addig a futó gép INF-jeiből dőlt el, mi tűnik el a másik lemez
    listájáról - akár az a driver is, amit épp törölni kellett volna)."""
    key = (run_fn, (target_os_path or '').lower(), tuple(sorted(((d.get('published') or '').strip().lower(),
                                 (d.get('original') or '').strip().lower(), d.get('class', ''))
                                for d in drivers or [])))
    with _PRINTER_MEMO_LOCK:
        hit = _PRINTER_MEMO.get(key)
        if hit and time.monotonic() - hit[0] < PRINTER_MEMO_TTL:
            logging.info(f"[PRINTER] {len(hit[1])} nyomtató-csomag (az előző, {time.monotonic() - hit[0]:.0f} mp-es "
                         f"felderítés eredménye, ugyanarra a {len(drivers or [])} csomagra).")
            return set(hit[1])
        out = (_offline_printer_packages(drivers, target_os_path) if target_os_path
               else _collect_printer_packages_uncached(run_fn, drivers))
        _PRINTER_MEMO.clear()
        _PRINTER_MEMO[key] = (time.monotonic(), frozenset(out))
        return out


PRINTER_MEMO_TTL = 120
_PRINTER_MEMO = {}
_PRINTER_MEMO_LOCK = threading.Lock()


def _offline_printer_packages(drivers, target_os_path):
    """Egy másik lemezen lévő Windows nyomtató-csomagjai: a DISM osztálya + a SAJÁT INF-jei."""
    inf_dir = os.path.join(target_os_path, 'Windows', 'INF')
    if not os.path.isdir(inf_dir):
        raise OSError(f'a(z) {inf_dir} mappa nem olvasható')
    out = {(d.get('published') or '').strip().lower() for d in drivers or []
           if d.get('class', '') in AUTOFIX_PRINTER_SKIP_CLASSES}
    out |= set(identify_printer_packages(drivers, inf_dir=inf_dir))
    out.discard('')
    logging.info(f"[PRINTER] {len(out)} nyomtató-csomag a(z) {len(drivers or [])} csomagból ({target_os_path}).")
    return out


def _collect_printer_packages_uncached(run_fn, drivers):
    protected_infs, _printing_vendors = _collect_printer_protection(run_fn, drivers)
    out = set()
    for d in drivers or []:
        pub = (d.get('published') or '').strip().lower()
        orig = (d.get('original') or '').strip().lower()
        if not pub:
            continue
        if d.get('class', '') in AUTOFIX_PRINTER_SKIP_CLASSES:
            out.add(pub)
        elif pub in protected_infs or orig in protected_infs:
            out.add(pub)
    logging.info(f"[PRINTER] {len(out)} nyomtató-csomag a(z) {len(drivers or [])} csomagból.")
    return out


# ============================================================================
# BOOT-PATH (RENDSZERLEMEZ-ÚTVONAL) VÉDELEM - KÖZÖS MAG (GUI + CLI AutoFix)
#
# MIÉRT: az AutoFix törlési fázisának SZÁNDÉKOSAN nincs osztályszűrése (a "mindent
# letörlünk, a WU tegyen fel tisztát" a termék lényege, explicit user decision), és a
# pnputil hívás /force-szal megy - vagyis a HASZNÁLATBAN LÉVŐ tárolóvezérlő-drivert is
# leszedi. Amíg a rendszerlemez sima AHCI/NVMe módban van, ez ártalmatlan: a Microsoft
# inbox storahci/stornvme átveszi. DE ha a lemez Intel VMD vagy RST RAID vezérlő mögött
# ül (11. gen+ Intel gépeken gyári alapbeállítás, és sok üzleti desktopon is), akkor az
# inbox verem nem feltétlenül fedi le a vezérlőt -> a KÖVETKEZŐ bootnál
# INACCESSIBLE_BOOT_DEVICE, és onnantól SEMMILYEN visszaállításunk nem fut le. A
# visszaállítási pont sem ér semmit, mert nem lehet elindulni hozzá.
#
# A megoldás NEM osztály-alapú tiltás (az túl széles lenne, és pont a fix lényegét venné
# el), hanem célzott: megkeressük, milyen eszközlánc hordozza a RENDSZERLEMEZT, és ha
# ezen a láncon third-party (oemNN.inf) driver van, AZT AZ EGY-KÉT CSOMAGOT védjük -
# pontosan úgy, ahogy a nyomtatóknál már bevált.
#
# FAIL-SAFE: ha a lánc felderítése bármiért nem sikerül, NEM a régi (védtelen)
# viselkedésre esünk vissza, hanem a tárolóvezérlő-osztályokat védjük le összesen. Egy
# feleslegesen bent maradt tárolódriver a legrosszabb esetben elavult marad; egy tévesen
# letörölt boot-driver viszont nem bootoló gép.
# ============================================================================

# A tárolóvezérlő-osztályok - CSAK a fail-safe ágon (ha a boot-lánc felderítése elbukott).
BOOT_FALLBACK_PROTECT_CLASSES = {'scsiadapter', 'hdc', 'diskdrive'}

_BOOT_PATH_PS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out = @{ DiskIds = @() }
$diskIds = @()
$sysDrive = "$env:SystemDrive"
# 1) Elsődleges út: WMI asszociációk C: -> partíció -> fizikai lemez PNPDeviceID.
try {
    $l2p = @(Get-CimInstance Win32_LogicalDiskToPartition -ErrorAction SilentlyContinue)
    $d2p = @(Get-CimInstance Win32_DiskDriveToDiskPartition -ErrorAction SilentlyContinue)
    $disks = @(Get-CimInstance Win32_DiskDrive -ErrorAction SilentlyContinue)
    $partIds = @($l2p | Where-Object { $_.Dependent.DeviceID -eq $sysDrive } | ForEach-Object { $_.Antecedent.DeviceID })
    foreach ($rel in $d2p) {
        if ($partIds -contains $rel.Dependent.DeviceID) {
            foreach ($dk in $disks) {
                if ($dk.DeviceID -eq $rel.Antecedent.DeviceID -and $dk.PNPDeviceID) { $diskIds += "$($dk.PNPDeviceID)" }
            }
        }
    }
} catch {}
# 2) Tartalék út: Storage modul (Get-Partition/Get-Disk). A Path alakja
#    \\?\scsi#disk&ven...#4&abc&0&000000#{guid} -> ebből instance ID-t képezünk.
if ($diskIds.Count -eq 0) {
    try {
        $p = Get-Partition -DriveLetter ($sysDrive.TrimEnd(':')) -ErrorAction Stop
        $d = Get-Disk -Number $p.DiskNumber -ErrorAction Stop
        if ($d.Path) {
            $raw = "$($d.Path)" -replace '^\\\\\?\\', ''
            $raw = $raw -replace '#\{[0-9a-fA-F\-]+\}$', ''
            $diskIds += ($raw -replace '#', '\')
        }
    } catch {}
}
# 3) A lánc bejárása (eszköz -> szülő -> ... -> gyökér) PYTHONBAN megy, az eszközfa-olvasóból
#    (`boot_chain_from_nodes`). Itt korábban eszközönként 4 Get-PnpDevice(Property) hívás volt:
#    mérve 54-133 mp egy 7 elemű láncra (Lenovo 20KGS4032P, 2026-10-12), a 180 mp-es korlát közelében.
$out.DiskIds = @($diskIds | Select-Object -Unique)
$out | ConvertTo-Json -Compress -Depth 4
"""


def boot_chain_from_nodes(disk_ids, nodes):
    """A rendszerlemez eszközlánca (lemez -> szülő -> ... -> gyökér) az eszközfából. TISZTA.

    `nodes`: `win32.enumerate_device_nodes()`. Visszatérés: [{'Id', 'Name', 'Class', 'Inf',
    'Service'}] - ugyanaz az alak, amit a régi PowerShell-bejárás adott. Egy lemez-azonosító,
    ami nincs a fában, kimarad (a hívó ilyenkor üres láncot kap -> fail-safe)."""
    by_id = {(n.get('id') or '').upper(): n for n in nodes or []}
    chain, seen = [], set()
    for disk in disk_ids or []:
        cur = str(disk or '').strip().upper()
        for _ in range(12):
            n = by_id.get(cur)
            if not cur or cur in seen or n is None:
                break
            seen.add(cur)
            name = n.get('friendly') or n.get('desc') or ''
            if name.startswith('@') and ';' in name:
                name = name.split(';', 1)[1].strip()
            chain.append({'Id': n.get('id') or cur, 'Name': name, 'Class': n.get('cls') or '',
                          'Inf': n.get('inf') or '', 'Service': n.get('service') or '',
                          'Ids': [str(x) for x in (n.get('hwids') or []) + (n.get('compat') or [])]})
            cur = (n.get('parent') or '').strip().upper()
            if cur.startswith('HTREE'):
                break
    return chain


# ---------------------------------------------------------------------------------------
# SZŰKÍTETT BOOT-VÉDELEM (2026-11-04, explicit user decision: *„ha nem intel raidesek hanem
# AHCI-re van állítva a gép akkor nyugodtan ki lehet törölni minden drivert a boot
# drivereket is, mert ott nincs kockázat”*). A terepi naplók szerint a régi, a lánc MINDEN
# third-party csomagját védő változat két dolgot tartott meg: egy Intel chipset-INF-et egy
# PCIe-porton (csak elnevezi az eszközt, a drivere a Windows `pci`-je), és az ASUS E1504FA
# Micron NVMe driverét (`oem116.inf` = `mtinvme.inf`) - pont azt, amit gyanúsítottunk.
#
# A döntés a vezérlő PCI-OSZTÁLYKÓDJA (a hardver-/kompatibilis azonosítók `CC_xxxxxx` tagja):
#   CC_0104   RAID-vezérlő (Intel VMD / RST RAID, AMD RAIDXpert) -> VÉDVE: a Windowsnak
#             ehhez nincs saját drivere (a Windows telepítője sem látja a lemezt az Intel
#             RST/VMD driver betöltése nélkül), tehát nélküle a gép nem indul.
#   CC_010802 NVMe, CC_010601 AHCI (SATA), CC_0C0330 USB 3 (xHCI), USB-háttértár, GenDisk
#             -> törölhető: a Windows saját drivere (stornvme / storahci / usbxhci / uaspstor
#             / disk) viszi - a Windows telepítője is így látja a lemezt, külön driver nélkül.
#   csak elnevező INF (a csomag nem telepít szolgáltatást, az eszköz a Windows saját
#             szolgáltatásán fut, pl. `pci`) -> törölhető.
#   minden más (ismeretlen vezérlő, olvashatatlan INF) -> VÉDVE (bizonytalanságban az óvatos ág).
# ---------------------------------------------------------------------------------------
_BOOT_RAID_CC = 'CC_0104'
_BOOT_INBOX_COVERS = (
    ('CC_010802', 'nvme', 'NVMe', 'stornvme'),
    ('CC_010601', 'ahci', 'AHCI (SATA)', 'storahci'),
    ('CC_0C0330', 'usb', 'USB 3 (xHCI)', 'usbxhci'),
    ('USB\\CLASS_08', 'usb', 'USB-háttértár', 'uaspstor / usbstor'),
    ('GENDISK', 'disk', 'lemez', 'disk'),
)
BOOT_MODE_TEXT = {
    'raid': 'RAID / Intel VMD (RST) módban megy - a Windowsnak ehhez NINCS saját drivere',
    'nvme': 'NVMe módban megy - a Windows saját drivere (stornvme) viszi',
    'ahci': 'AHCI (SATA) módban megy - a Windows saját drivere (storahci) viszi',
    'usb': 'USB-n van (pl. teszt-SSD) - a Windows saját USB-driverei viszik',
    'unknown': 'a vezérlő fajtája nem ismerhető fel - biztonságból védve',
}


def _ids_have(ids, token):
    """Egy azonosító-listában szerepel-e a tag (`PCI\\CC_0104`, `...&CC_010400`, `GenDisk`)."""
    t = token.upper()
    for i in ids or []:
        u = str(i).upper()
        if '\\' in t:
            if u.startswith(t):
                return True
        elif u == t or ('\\' + t) in u or ('&' + t) in u:
            return True
    return False


def boot_storage_mode(chain):
    """A rendszerlemez vezérlőjének fajtája a láncból: 'raid' | 'nvme' | 'ahci' | 'usb' |
    'unknown'. A RAID bárhol a láncon nyer (az NVMe-lemez a VMD-vezérlő MÖGÖTT ül)."""
    if any(_ids_have(c.get('Ids'), _BOOT_RAID_CC) for c in chain or []):
        return 'raid'
    for c in chain or []:
        for token, mode, _label, _drv in _BOOT_INBOX_COVERS:
            if mode != 'disk' and _ids_have(c.get('Ids'), token):
                return mode
    return 'unknown'


def _default_inf_services(inf_name):
    """Egy publikált INF (`%WinDir%\\INF\\oemNN.inf`) által telepített szolgáltatások, vagy
    None, ha az INF nem olvasható (akkor a hívó biztonságból véd)."""
    from app.driverusage_core import parse_inf_facts
    text = _read_text_best_effort(os.path.join(os.environ.get('SystemRoot') or r'C:\Windows', 'INF', inf_name))
    return parse_inf_facts(text)['services'] if text else None


def classify_boot_chain(chain, inf_services=None):
    """A lánc third-party (`oemNN.inf`) csomagjaira: kell-e védeni. TISZTA (az INF-olvasó
    cserélhető). Visszatérés: {inf_kisbetűvel: {'protect': bool, 'why': str, 'device': név}}."""
    inf_services = inf_services or _default_inf_services
    raid = boot_storage_mode(chain) == 'raid'
    out = {}
    for c in chain or []:
        inf = os.path.basename(str(c.get('Inf') or '')).strip().lower()
        if not re.match(r'^oem\d+\.inf$', inf):
            continue
        ids, svc = c.get('Ids') or [], (c.get('Service') or '').strip().lower()
        cover = next(((label, drv) for token, _m, label, drv in _BOOT_INBOX_COVERS if _ids_have(ids, token)), None)
        if raid:
            v = (True, 'a rendszerlemez RAID / Intel VMD (RST) vezérlő mögött van: a Windowsnak ehhez nincs '
                       'saját drivere, nélküle a gép NEM indul el')
        elif cover:
            v = (False, f'szabványos {cover[0]} vezérlő: a törlése után a Windows saját drivere ({cover[1]}) '
                        f'viszi tovább - a Windows telepítője is így látja a lemezt, külön driver nélkül')
        else:
            try:
                services = inf_services(inf)
            except Exception as e:
                logging.warning(f"[BOOT-PROTECT] {inf} szolgáltatásai nem olvashatók: {e}")
                services = None
            if services is not None and svc and svc not in services:
                v = (False, f'csak elnevezi az eszközt: a drivere a Windows saját „{svc}” szolgáltatása, '
                            f'ami a törlés után is megmarad')
            else:
                v = (True, 'ismeretlen fajtájú vezérlő a rendszerlemez útján - biztonságból védve')
        out[inf] = {'protect': v[0], 'why': v[1], 'device': c.get('Name') or ''}
    return out


def _collect_boot_path_protection(run_fn, node_fn=None, inf_services=None):
    """Felderíti, milyen eszközlánc hordozza a RENDSZERLEMEZT, és a rajta lévő third-party
    csomagok közül melyiket kell védeni (`classify_boot_chain`, 2026-11-04 óta szűkítve).

    Visszatérés: (protected_infs, chain, detected)
      - protected_infs: a VÉDENDŐ third-party INF-nevek halmaza kisbetűvel (pl. {'oem7.inf'});
        a lánc minden eleme megkapja a 'Verdict' kulcsot (ha third-party), a teljes lánc a
        'Mode' kulcsot (`boot_storage_mode`);
      - chain: a lánc eszközei (név/osztály/INF/szolgáltatás) - CSAK naplózásra, de a
        terepi kérdésre ("miért maradt bent ez a driver?") ez az egyetlen válasz;
      - detected: sikerült-e egyáltalán felderíteni a láncot. HAMIS esetén a hívónak a
        fail-safe ágra kell mennie (BOOT_FALLBACK_PROTECT_CLASSES) - lásd a fenti blokk
        magyarázatát: egy nem bootoló gép visszafordíthatatlan, egy bent maradt elavult
        tárolódriver nem."""
    protected_infs = set()
    chain = []
    detected = False
    try:
        res = run_fn(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _BOOT_PATH_PS],
                     encoding='utf-8', timeout=180)
        data = json.loads(res.stdout) if res and (res.stdout or '').strip() else {}
        disk_ids = data.get('DiskIds') or []
        if isinstance(disk_ids, str):
            disk_ids = [disk_ids]
        if not disk_ids:
            logging.warning("[BOOT-PROTECT] A rendszerlemez fizikai lemeze nem azonosítható (WMI és Storage út is üres).")
        else:
            if node_fn is None:
                from app import win32
                node_fn = win32.enumerate_device_nodes
            chain = boot_chain_from_nodes(disk_ids, node_fn())
            if not chain:
                logging.warning(f"[BOOT-PROTECT] A rendszerlemez ({disk_ids}) nincs az eszközfában.")
        detected = bool(chain)
        if detected:
            verdicts = classify_boot_chain(chain, inf_services)
            mode = boot_storage_mode(chain)
            for c in chain:
                c['Mode'] = mode
                v = verdicts.get(os.path.basename(str(c.get('Inf') or '')).strip().lower())
                if v:
                    c['Verdict'] = v
            protected_infs = {inf for inf, v in verdicts.items() if v['protect']}
    except Exception as e:
        logging.warning(f"[BOOT-PROTECT] A rendszerlemez eszközláncának felderítése sikertelen: {e}")
        detected = False
    if detected:
        for c in chain:
            cc = sorted({m.group(0) for i in c.get('Ids') or [] for m in [re.search(r'CC_[0-9A-F]+', str(i).upper())] if m})
            logging.info(f"[BOOT-PROTECT] Boot-lánc: {c.get('Name') or '?'} [{c.get('Class') or '?'}] "
                         f"INF={c.get('Inf') or '-'} szolgáltatás={c.get('Service') or '-'} "
                         f"osztálykód={','.join(cc) or '-'}"
                         + (f" -> {'VÉDVE' if c['Verdict']['protect'] else 'törölhető'}: {c['Verdict']['why']}"
                            if c.get('Verdict') else ''))
        logging.info(f"[BOOT-PROTECT] A rendszerlemez: {BOOT_MODE_TEXT.get(chain[0].get('Mode'), '?')}. "
                     f"Védett third-party INF-ek: {sorted(protected_infs) or 'nincs'}")
    else:
        logging.warning("[BOOT-PROTECT] A rendszerlemez eszközlánca NEM azonosítható - "
                        "fail-safe: a tárolóvezérlő-osztályok csomagjait védjük.")
    return protected_infs, chain, detected


def _is_boot_path_protected(drv, protected_infs, detected):
    """Egy third-party driver-bejegyzésről eldönti, hogy a rendszerlemez útvonalához
    tartozik-e, tehát tilos törölni.

    Sikeres felderítés esetén az INF-név dönt (a publikált oemNN.inf ÉS az eredeti név
    is - ugyanaz a kettősség, mint a nyomtatóvédelemnél). Sikertelen felderítés esetén
    az osztály dönt (fail-safe)."""
    if not detected:
        return (drv.get('class', '') or '').strip().lower() in BOOT_FALLBACK_PROTECT_CLASSES
    if (drv.get('published', '') or '').lower() in protected_infs:
        return True
    return (drv.get('original', '') or '').lower() in protected_infs


# ============================================================================
# HÁLÓZATI DRIVER MENTŐÖV - KÖZÖS MAG (GUI AutoFix + CLI AutoFix)
# Terepen látott kockázat: az AutoFix a LAN/Wi-Fi drivert is törli, és ha sem a
# beépített, sem a WU-s driver nem fedi le az adott kártyát (valós eset: friss
# AM5-ös gép Realtek 2.5GbE-vel), a gép internet nélkül ragad - miközben a lánc
# folytatása pont internetből dolgozna. Ezért törlés ELŐTT a Net-osztályú
# drivereket pnputil /export-driver-rel elmentjük, és ha a folytatásnál nincs
# net, visszatöltjük őket.
# ============================================================================

def _net_backup_dir():
    return os.path.join(_app_data_dir(), 'netdrv_backup')


def _driver_backup_dir():
    """A törlés előtti teljes driver-mentés helye: `C:\\DriverVarazslo\\driver_backup`."""
    return os.path.join(_app_data_dir(), 'driver_backup')


# Ennyi szabad helyet követelünk meg a mentéshez. A mérés szerint a teljes DriverStore
# 2,5 GB (807 mappa), egy grafikus csomag önmagában 1,2 GB - a 8 GB tehát bőven fedez egy
# átlagos gépet, de egy majdnem tele lemezen inkább kihagyjuk a mentést, mint hogy a
# fixet buktassuk el helyhiánnyal.
DRIVER_BACKUP_MIN_FREE_GB = 8

# Egy csomag exportja mérve legfeljebb ~5 mp (1212 MB-os grafikus csomag). A 120 mp ennek
# a 23-szorosa. TEREPI ESET (2026-10-15, Lenovo 20LE, Build 382): MINDEN export 300 mp-ig
# lógott, és időtúllépéssel bukott. 162 export × 300 mp ≈ 13,5 óra lett volna, a technikus
# 2 óra után lőtte le. Ha EGY export beragad, a többi is be fog (ugyanaz a driver-tár), ezért
# az első időtúllépés után a lábon egyetlen további export sem indul (`guard`).
EXPORT_DRIVER_TIMEOUT = 120


def _export_one(run_fn, pub, dest, guard, tag):
    """Egy `pnputil /export-driver`, közös megszakítóval. A `guard` (dict) a hívó lábon
    MINDEN export-hívásnak ugyanaz: ha egyszer beragadt (`guard['hung']`), az összes
    további export kihagyva (None). Visszatérés: a CommandResult, vagy None, ha kihagytuk."""
    if guard is not None and guard.get('hung'):
        logging.warning(f"[{tag}] {pub} exportja kihagyva: egy korábbi export beragadt "
                        f"({guard['hung']}).")
        return None
    res = run_fn(['pnputil', '/export-driver', pub, dest], timeout=EXPORT_DRIVER_TIMEOUT)
    if getattr(res, 'returncode', None) == CMD_TIMEOUT_RETURNCODE and guard is not None:
        guard['hung'] = pub
        logging.error(f"[{tag}] A(z) {pub} exportja {EXPORT_DRIVER_TIMEOUT} mp alatt sem ért "
                      f"véget: a Windows driver-tára nem válaszol. A többi export kimarad.")
    return res


def export_drivers_backup(run_fn, drivers, log=None, guard=None, dest=None, purpose=None,
                          min_free_gb=DRIVER_BACKUP_MIN_FREE_GB):
    """A TÖRLENDŐ csomagok biztonsági mentése, a törlés ELŐTT.

    Két hívó, EGY függvény (2026-11-04): az 1 kattintásos fix (`dest` nélkül: a
    `driver_backup` mappa; 2026-11-29 óta az előzőt nem írja felül, hanem a
    `driver_backup_elozo` alá teszi) és a Driverek kezelése nézet kézi
    törlése (`dest` = egy dátumozott mappa a `driver_backup_kezi` alatt, `purpose` a
    leírásba, `min_free_gb` a kijelölt csomagok méretéből számolva).

    EZ NEM A TILTOTT "MENTSD EL ÉS RAKD VISSZA" MINTA (CLAUDE.md: "re-driver from ZERO").
    A lánc SOHA nem állítja vissza ezt automatikusan, és nem is épít rá: a fix ugyanúgy
    nulláról driverezi újra a gépet. Ez kizárólag egy KÉZI mentsvár a technikusnak, ha
    utólag kiderül, hogy egy csomagra mégis szükség volt (explicit user decision,
    2026-09-17). Ha valaha automatikus visszaállítást írna rá valaki, az már a tiltott
    minta - ne tedd.

    MIÉRT FÉR BELE (mérve 2026-09-17): a `pnputil /export-driver` ~233 MB/s (egy 1212 MB-os
    grafikus csomag 5,2 mp), a teljes DriverStore 2,5 GB - vagyis MINDEN driver mentése
    nagyságrendileg negyed perc, nem óra. A fix 20-60 perces keretéhez képest elhanyagolható.

    Visszatérés: (sikeres_db, összes_MB, eltelt_mp). Hibánál (0, 0, 0) - a mentés
    SOHA nem akaszthatja meg a fixet."""
    if not drivers:
        return 0, 0, 0
    fix_default = not dest
    dest = dest or _driver_backup_dir()
    t0 = time.monotonic()
    if fix_default:
        # AZ ELŐZŐ FIX-MENTÉS NEM ÍRÓDIK FELÜL (2026-11-29, lásd backup_core.FIX_BACKUP_PREV_DIRNAME):
        # félrekerül, a legfrissebb néhány marad. A helyellenőrzés UTÁNA jön (a félretétel
        # átnevezés, helyet nem foglal; a ritkítás felszabadít).
        from app import backup_core
        elozo = backup_core.keep_previous_fix_backup(dest)
        if elozo and log:
            log(f'   ℹ️ Az előző fix driver-mentése megmarad: {elozo}')
    try:
        free_gb = shutil.disk_usage(os.path.splitdrive(dest)[0] + '\\').free / (1024 ** 3)
        if free_gb < min_free_gb:
            msg = (f"Kevés a szabad hely ({free_gb:.1f} GB), a driver-mentés kimarad "
                   f"(legalább {min_free_gb:.1f} GB kellene).")
            logging.warning(f"[DRV-BACKUP] {msg}")
            if log:
                log(f'   ⚠️ {msg}')
            return 0, 0, 0
        # A fix-mentésnél az előző mentés már félrekerült (fent); ami itt még törlődik, az
        # csak akkor van, ha a félretétel nem sikerült (naplózva) - a 2026-11-29 előtti régi
        # viselkedés, hogy a fix ne akadjon el rajta.
        shutil.rmtree(dest, ignore_errors=True)
        os.makedirs(dest, exist_ok=True)
    except Exception as e:
        logging.warning(f"[DRV-BACKUP] A mentési mappa előkészítése sikertelen: {e}")
        return 0, 0, 0

    ok, total_bytes = 0, 0
    not_saved = [d['published'].strip() for d in drivers if (d.get('published') or '').strip()]
    for d in drivers:
        pub = (d.get('published') or '').strip()
        if not pub:
            continue
        sub = os.path.join(dest, os.path.splitext(pub)[0])
        try:
            if guard is not None and guard.get('hung'):
                logging.warning(f"[DRV-BACKUP] A mentés megszakítva: egy export beragadt "
                                f"({guard['hung']}), a maradék csomag nem mentődik.")
                break
            os.makedirs(sub, exist_ok=True)
            res = _export_one(run_fn, pub, sub, guard, 'DRV-BACKUP')
            if res and getattr(res, 'returncode', 1) == 0:
                ok += 1
                if pub in not_saved:
                    not_saved.remove(pub)
                for root, _dirs, files in os.walk(sub):
                    for f in files:
                        try:
                            total_bytes += os.path.getsize(os.path.join(root, f))
                        except Exception:
                            pass
            else:
                logging.warning(f"[DRV-BACKUP] {pub} mentése sikertelen "
                                f"(rc={getattr(res, 'returncode', '?')}).")
        except Exception as e:
            logging.warning(f"[DRV-BACKUP] {pub} mentése kivétellel elszállt: {e}")
    elapsed = time.monotonic() - t0
    mb = round(total_bytes / (1024 * 1024), 1)
    # A mentés mellé egy emberi olvasmány: mikor és miből készült. E nélkül egy fél év
    # múlva talált mappáról senki nem tudja, melyik gép melyik fixéhez tartozott.
    try:
        with open(os.path.join(dest, 'INFO.txt'), 'w', encoding='utf-8') as f:
            f.write(f"DriverVarázsló - driver-mentés {purpose or 'az 1 kattintásos fix TÖRLÉSI fázisa előtt'}\n")
            f.write(f"Készült: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"Mentett csomagok: {ok} db, {mb} MB\n")
            if not_saved:
                # Ezt a sort a visszaállítás is olvassa (backup_core.backup_warning).
                f.write(f"Nem sikerült menteni: {', '.join(not_saved)}\n")
            f.write("\n")
            f.write("A program ezt AUTOMATIKUSAN SOHA nem állítja vissza - ez kézi mentsvár.\n")
            f.write("Visszaállítás: Mentés és Visszaállítás -> Driverek visszaállítása -> ez a mappa\n")
            f.write("(erre a gépre vagy egy nem induló Windowsra is), vagy rendszergazda parancssorból:\n")
            f.write("   pnputil /add-driver \"<ide_az_inf_utvonala>\" /install\n\n")
            for d in drivers:
                pub = d.get('published', '?')
                orig = d.get('original')
                if not orig:
                    # A kézi törlés csak a neveket kapja: az exportált mappában ott az eredeti INF.
                    sub = os.path.join(dest, os.path.splitext(pub)[0])
                    orig = next((x for x in (os.listdir(sub) if os.path.isdir(sub) else [])
                                 if x.lower().endswith('.inf')), '?')
                f.write(f"{pub}\t{orig}\t{d.get('provider', '?')}\t{d.get('class', '?')}\n")
    except Exception as e:
        logging.debug(f"[DRV-BACKUP] Az INFO.txt nem írható: {e}")
    logging.info(f"[DRV-BACKUP] {ok}/{len(drivers)} csomag mentve ide: {dest} "
                 f"({mb} MB, {elapsed:.1f} mp).")
    return ok, mb, elapsed


def _export_net_driver_backup(run_fn, drivers, guard=None):
    """A törlésre váró listából a Net-osztályú driver-csomagokat exportálja a
    _net_backup_dir()-be (előtte üríti, hogy ne keveredjen régi mentéssel).
    Visszaadja a sikeresen exportált csomagok számát."""
    net_drivers = [d for d in drivers if (d.get('class', '') or '').lower() == 'net' and d.get('published')]
    if not net_drivers:
        return 0
    dest = _net_backup_dir()
    try:
        shutil.rmtree(dest, ignore_errors=True)
        os.makedirs(dest, exist_ok=True)
    except Exception as e:
        logging.warning(f"[NET-BACKUP] Mentési mappa előkészítése sikertelen: {e}")
        return 0
    exported = 0
    for d in net_drivers:
        res = _export_one(run_fn, d['published'], dest, guard, 'NET-BACKUP')
        if res and res.returncode == 0:
            exported += 1
        else:
            logging.warning(f"[NET-BACKUP] Export sikertelen: {d.get('published')} ({d.get('original')})")
    logging.info(f"[NET-BACKUP] {exported}/{len(net_drivers)} hálózati driver elmentve ide: {dest}")
    return exported


def _restore_net_driver_backup(run_fn):
    """A korábban elmentett Net-driverek visszatelepítése (pnputil /add-driver /install).
    Visszaadja, hogy volt-e egyáltalán mit visszatölteni (bool)."""
    src = _net_backup_dir()
    if not os.path.isdir(src):
        logging.info("[NET-BACKUP] Nincs mentett hálózati driver, visszaállítás kihagyva.")
        return False
    has_inf = False
    for _root, _dirs, files in os.walk(src):
        if any(f.lower().endswith('.inf') for f in files):
            has_inf = True
            break
    if not has_inf:
        logging.info("[NET-BACKUP] A mentési mappa üres, visszaállítás kihagyva.")
        return False
    res = run_fn(['pnputil', '/add-driver', os.path.join(src, '*.inf'), '/subdirs', '/install'], timeout=600)
    ok = bool(res) and ('successfully' in (res.stdout or '').lower() or res.returncode in (0, 259, 3010))
    logging.info(f"[NET-BACKUP] Visszaállítás {'sikeres' if ok else 'részben/nem sikerült'} innen: {src}")
    return True


# ============================================================================
# WI-FI-S TELEPÍTÉS - KÖZÖS MAG (a "Wi-Fi-s telepítés" checkbox mögötti logika)
#
# MIÉRT KELL: az AutoFix eddig csak vezetékes hálózaton volt megbízható, és a
# terepi tapasztalat ("wifivel nem megy") három, egymástól független ok együttese:
#
#  1. A kapcsolat-ellenőrzés EGYSZERI, 3 mp-es TCP-próba volt, és a lánc közvetlenül
#     a bejelentkezés után futtatta. Kábelnél a link már bootkor él; Wi-Finél a WLAN
#     szolgáltatás indulása + asszociáció + hitelesítés + DHCP együtt 15-45 mp - vagyis
#     a fix "nincs internet"-et látott olyankor is, amikor 20 mp múlva lett volna.
#     Erre a hívó oldali _wait_for_internet a válasz (app/gui/base.py).
#  2. A törlési fázis a Wi-Fi kártya driverét is törölte. Ethernetnél ez általában
#     ártalmatlan (a Windows beépített LAN-drivere átveszi), Wi-Finél viszont sok
#     Intel/Realtek/Qualcomm kártyához nincs használható inbox driver -> a gép
#     driver nélkül marad, és nincs miről visszajönnie.
#  3. Ha a driver mégis visszakerül, a mentett hálózat elveszhet: a WLAN-profilok az
#     interfész GUID-ja alá vannak kötve (Wlansvc\Profiles\Interfaces\{GUID}), és egy
#     driver törlés+újratelepítés új GUID-ot adhat -> a profilok árván maradnak, nincs
#     automatikus újracsatlakozás.
#
# A megoldás (explicit user decision, 2026-08-05): bekapcsolt checkboxnál a CSATLAKOZOTT
# Wi-Fi adapter driverét MEGTARTJUK - ugyanaz az elv, mint a nyomtató-védelemnél, és a
# "mindent törlünk" alapszabály alóli kivételt itt is a felhasználó adja meg. A kapcsolat
# így egy pillanatra sem szakad meg; a telepítési fázis ettől még ráfrissíthet újabb
# verziót, tehát a driver nem "fagy be". A WLAN-profil-mentés a másodlagos háló arra az
# esetre, ha a kapcsolat mégis elveszne.
# ============================================================================

# A csatlakozott Wi-Fi adapter azonosítása. Szándékosan Get-NetAdapter/Get-NetConnectionProfile
# (strukturált objektumok), NEM `netsh wlan show interfaces` szövegparse: a netsh kimenete
# LOKALIZÁLT, magyar Windowson más címkékkel jön, és ezen a projekten már van sebhely a
# lokalizált konzolkimenet parse-olásából (lásd delete_succeeded magyar pnputil-stemjei).
_WIFI_DETECT_PS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out = @{ WifiUp = $false; WiredUp = $false; WifiPresent = $false; Adapter = ''; Alias = ''; Inf = ''; Ssid = ''; PnpId = '' }
try {
    # MINDEN fizikai adaptert végignézünk, nem csak a felcsatlakozottakat (Status -eq 'Up').
    # Miért: a technikus akkor is bekapcsolhatja a Wi-Fi-s módot, ha a gép ÉPP kábelen lóg
    # (a fix alatt vált Wi-Fire) - ilyenkor a Wi-Fi adapter Status-a 'Disconnected', a régi
    # szűrő pedig meg sem találta, tehát a driverét nem volt mit megvédeni, és a törlési
    # előnézetben sem tudott 'wifi' csoportba kerülni egyetlen sor sem (terepen: a kapcsoló
    # ki-be tologatása semmit nem változtatott a listán). A KAPCSOLAT ténye külön mező
    # marad (WifiUp), a jelenlét külön (WifiPresent) - a kettőt nem szabad összemosni.
    $wifiPick = $null
    foreach ($a in (Get-NetAdapter -Physical -ErrorAction SilentlyContinue)) {
        # 9 = NdisPhysicalMediumNative802_11; a PhysicalMediaType szöveg a tartalék.
        if (($a.NdisPhysicalMedium -eq 9) -or ("$($a.PhysicalMediaType)" -like '*802.11*')) {
            $out.WifiPresent = $true
            if ($a.Status -eq 'Up') { $out.WifiUp = $true }
            # Az AKTÍV adapter mindig nyer; egyébként az első megtalált (letiltottat csak
            # végszükségből), hogy egy kikapcsolt kártya ne szorítsa ki a használhatót.
            if (($null -eq $wifiPick) -or (($a.Status -eq 'Up') -and ($wifiPick.Status -ne 'Up'))) {
                $wifiPick = $a
            }
        } elseif ($a.Status -eq 'Up') {
            $out.WiredUp = $true
        }
    }
    if ($wifiPick) {
        $out.Alias = "$($wifiPick.Name)"
        $out.Adapter = "$($wifiPick.InterfaceDescription)"
        $out.PnpId = "$($wifiPick.PnPDeviceID)"
    }
} catch {}
try {
    if ($out.PnpId) {
        $inf = (Get-PnpDeviceProperty -InstanceId $out.PnpId -KeyName 'DEVPKEY_Device_DriverInfPath' -ErrorAction SilentlyContinue).Data
        if ($inf) { $out.Inf = "$inf" }
    }
} catch {}
try {
    if ($out.Alias) {
        $p = @(Get-NetConnectionProfile -InterfaceAlias $out.Alias -ErrorAction SilentlyContinue)
        if ($p.Count -gt 0) { $out.Ssid = "$($p[0].Name)" }
    }
} catch {}
$out | ConvertTo-Json -Compress
"""


def detect_wifi_state(run_fn):
    """A gép aktuális hálózati képe a Wi-Fi-s telepítéshez.

    Visszatérés (dict): `wifi` (van-e AKTÍV vezeték nélküli kapcsolat), `wired` (van-e
    aktív vezetékes), `present` (van-e egyáltalán Wi-Fi kártya a gépben, akár
    csatlakozás nélkül), `adapter` (a Wi-Fi kártya neve), `alias` (interfész-alias, pl.
    'Wi-Fi'), `inf` (a Wi-Fi driver PUBLIKÁLT inf-neve, pl. 'oem24.inf'), `ssid`.
    Hiba esetén minden mező üres/False - olyankor a hívó úgy viselkedik, mintha nem
    lenne Wi-Fi (a checkbox nem jelölődik be előre, védelem nincs).

    A `wifi` és a `present` KÜLÖN mező, és nem cserélhetők fel: az előbbi dönti el, hogy
    a felület magától bejelölje-e a Wi-Fi-s módot, az utóbbi azt, hogy VAN-E MIT védeni,
    ha a technikus kézzel bekapcsolja (kábelen lógó laptop, ami a fix alatt vált Wi-Fire)."""
    state = {'wifi': False, 'wired': False, 'present': False,
             'adapter': '', 'alias': '', 'inf': '', 'ssid': ''}
    try:
        res = run_fn(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _WIFI_DETECT_PS],
                     encoding='utf-8', timeout=90)
        data = json.loads(res.stdout) if res and (res.stdout or '').strip() else {}
        state['wifi'] = bool(data.get('WifiUp'))
        state['wired'] = bool(data.get('WiredUp'))
        state['present'] = bool(data.get('WifiPresent'))
        state['adapter'] = str(data.get('Adapter') or '')
        state['alias'] = str(data.get('Alias') or '')
        state['ssid'] = str(data.get('Ssid') or '')
        inf = str(data.get('Inf') or '')
        state['inf'] = os.path.basename(inf).strip().lower() if inf else ''
        logging.info(f"[WIFI] Hálózati állapot: wifi={state['wifi']} vezetékes={state['wired']} "
                     f"kártya jelen={state['present']} adapter='{state['adapter']}' "
                     f"alias='{state['alias']}' inf='{state['inf']}' ssid='{state['ssid']}'")
    except Exception as e:
        logging.warning(f"[WIFI] A hálózati állapot lekérdezése sikertelen (Wi-Fi mód nélkül folytatjuk): {e}")
    return state


def collect_wifi_protection(run_fn):
    """A törlésből kihagyandó Wi-Fi INF-nevek halmaza (kisbetűvel) + a felismert állapot.

    A gép Wi-Fi kártyájának SAJÁT driverét védi - se a gyártó összes csomagját (az a
    nyomtatóknál indokolt, itt a vezetékes drivert is bevonná), se a PROSet-féle
    kiegészítő Extension/SoftwareComponent csomagokat (azok a kezelőfelületet adják, nem
    a kapcsolatot). Visszatérés: (védett INF-ek halmaza, állapot-dict).

    A hívó DÖNTI EL, hogy egyáltalán kell-e védelem: a törlési fázis csak Wi-Fi módban
    hívja, az előnézet mindig (ott a felület kapcsolója dönt a zárolásról). Ezért a
    kártyát akkor is felismerjük, ha éppen NINCS csatlakozva - egy kábelen lógó laptopnál
    korábban semmit nem védett és az előnézetben egyetlen sor sem került 'wifi' csoportba,
    így a Wi-Fi-s kapcsoló ki-be tologatása láthatóan nem csinált semmit (terep, 2026-08-07)."""
    state = detect_wifi_state(run_fn)
    protected = {state['inf']} if state.get('inf') else set()
    if not state.get('present'):
        logging.info("[WIFI-PROTECT] Nincs Wi-Fi kártya a gépben - nincs mit védeni.")
    elif not protected:
        logging.warning("[WIFI-PROTECT] Van Wi-Fi kártya, de a driver INF-je nem olvasható ki "
                        f"(adapter: {state.get('adapter')!r}) - a Wi-Fi driver NEM lesz védve "
                        "a törléstől, és az előnézetben sem lesz zárolható sor!")
    else:
        logging.info(f"[WIFI-PROTECT] Védett Wi-Fi INF: {sorted(protected)} "
                     f"(adapter: {state.get('adapter')}, csatlakozva: {state.get('wifi')})")
    return protected, state


def is_wifi_protected(drv, protected_infs):
    """Egy dism-listás csomagról eldönti, hogy a Wi-Fi-védelem alá esik-e. A publikált
    (oemNN.inf) ÉS az eredeti INF-nevet is nézi: a DEVPKEY a publikáltat adja, de a
    csomag újratelepítés után átszámozódhat - ugyanaz a kettős egyeztetés, mint a
    nyomtató-védelemnél (_is_printer_protected)."""
    if not protected_infs:
        return False
    return ((drv.get('published', '') or '').lower() in protected_infs
            or (drv.get('original', '') or '').lower() in protected_infs)


def _wifi_backup_dir():
    """A Wi-Fi csomag KÜLÖN mentési helye - szándékosan nem a netdrv_backup gyökere.

    A netdrv_backup a gép ÖSSZES Net-driverét tartalmazza (köztük a vezetékesét, amit a
    lánc törölt és a WU fog visszarakni). Ha a Wi-Fi újraépítéskor onnan telepítenénk
    vissza, a vezetékes régi csomagját is visszaraknánk - épp azt, aminek frissen kell
    visszajönnie. Ezért a Wi-Fi csomag saját, egyértelmű mappát kap."""
    return os.path.join(_net_backup_dir(), 'wifi')


def export_wifi_driver_backup(run_fn, wifi_pkgs, guard=None):
    """A Wi-Fi csomag(ok) exportálása a saját mentési mappába (a teljes újraépítéshez).
    Visszatérés: a sikeresen exportált csomagok száma."""
    pkgs = [p for p in (wifi_pkgs or []) if p.get('published')]
    if not pkgs:
        return 0
    dest = _wifi_backup_dir()
    try:
        shutil.rmtree(dest, ignore_errors=True)
        os.makedirs(dest, exist_ok=True)
    except Exception as e:
        logging.warning(f"[WIFI-REBUILD] A mentési mappa előkészítése sikertelen: {e}")
        return 0
    exported = 0
    for p in pkgs:
        res = _export_one(run_fn, p['published'], dest, guard, 'WIFI-REBUILD')
        if res and res.returncode == 0:
            exported += 1
            logging.info(f"[WIFI-REBUILD] Mentve az újraépítéshez: {p['published']} ({p.get('original')})")
        else:
            logging.warning(f"[WIFI-REBUILD] Export SIKERTELEN: {p.get('published')} - "
                            f"enélkül nem építjük újra a drivert.")
    return exported


def wifi_backup_has_inf():
    """Van-e egyáltalán visszatelepíthető INF a Wi-Fi mentésben? Az újraépítés CSAK
    akkor indulhat el, ha van mit visszarakni - enélkül a törlés egyirányú utca lenne."""
    src = _wifi_backup_dir()
    if not os.path.isdir(src):
        return False
    for _root, _dirs, files in os.walk(src):
        if any(f.lower().endswith('.inf') for f in files):
            return True
    return False


def rebuild_wifi_driver(run_fn, wifi_pkgs):
    """A Wi-Fi driver TELJES újraépítése: eltávolítás az eszközről, majd visszatelepítés
    a mentett példányból.

    MIÉRT KELL (explicit user decision, 2026-08-06): a Wi-Fi mód a törlésből hagyja ki az
    adapter driverét, hogy a kapcsolat a lánc alatt ne szakadjon meg. Ennek viszont ára
    van: a csomag csak akkor cserélődik, ha van NÁLA ÚJABB kiadás, és még olyankor is
    csak HELYBEN frissül. Az adapter beállítás-kulcsa (Speciális fül: energiatakarékos
    üzemmód, 802.11 mód, roaming) ilyenkor MEGMARAD - pedig a terepi panaszok egy része
    (pl. "a hálózati nyomtatót folyton eldobja") pont egy elrontott beállításból jön, nem
    a driverfájlokból. A `/uninstall` az, ami leválasztja a drivert az ESZKÖZRŐL, és
    ettől épül újra a beállítás-kulcs alapértelmezettre - ugyanaz, amit a többi driver a
    lánc alatt amúgy is megkap.

    A sorrend (töröl -> visszarak ugyanabból a mentésből) alatt a gépnek pár percre
    nincs Wi-Fije. Ezért fut ez a lépés a TÖRLÉSI fázis végén, közvetlenül az újraindítás
    előtt: ha bármi félremegy, a reboot utáni lábon a MÁR MEGLÉVŐ mentőág
    (_wait_for_internet -> _autofix_recover_wifi -> _restore_net_driver_backup)
    magától helyreállítja a kapcsolatot.

    Visszatérés: (sikerült-e a visszatelepítés, üzenet)."""
    pkgs = [p for p in (wifi_pkgs or []) if p.get('published')]
    if not pkgs:
        return False, 'nincs azonosított Wi-Fi csomag'
    if not wifi_backup_has_inf():
        logging.warning("[WIFI-REBUILD] Nincs mentett példány - az újraépítés KIMARAD "
                        "(törölni csak akkor szabad, ha van mit visszarakni).")
        return False, 'nincs mentett példány, ezért nem nyúlunk hozzá'

    removed = []
    for p in pkgs:
        res = run_fn(['pnputil', '/delete-driver', p['published'], '/uninstall', '/force'],
                     timeout=300, ok_codes=(0, 3010))
        ok = bool(res) and res.returncode in (0, 3010)
        logging.warning(f"[WIFI-REBUILD] Eltávolítás az eszközről: {p['published']} "
                        f"({p.get('original')}) rc={getattr(res, 'returncode', '?')} "
                        f"-> {'OK' if ok else 'NEM SIKERÜLT'}")
        if ok:
            removed.append(p)
    if not removed:
        # Semmit nem sikerült leszedni: a driver a régi maradt, de a gép hálózata ép.
        return False, 'az eltávolítás nem sikerült, a régi driver maradt'

    src = _wifi_backup_dir()
    res = run_fn(['pnputil', '/add-driver', os.path.join(src, '*.inf'), '/subdirs', '/install'],
                 timeout=600, ok_codes=(0, 259, 3010))
    ok = bool(res) and (res.returncode in (0, 259, 3010)
                        or 'successfully' in (res.stdout or '').lower())
    logging.info(f"[WIFI-REBUILD] Visszatelepítés innen: {src} rc={getattr(res, 'returncode', '?')} "
                 f"-> {'OK' if ok else 'NEM SIKERÜLT'}")
    run_fn(['pnputil', '/scan-devices'], timeout=180)
    reboot = bool(res) and res.returncode == 3010
    if not ok:
        return False, 'a visszatelepítés nem sikerült'
    return True, ('újraindítás után áll össze' if reboot else 'kész')


def _wlan_backup_dir():
    return os.path.join(_app_data_dir(), 'wlan_backup')


def export_wlan_profiles(run_fn):
    """A mentett Wi-Fi hálózatok exportja a lánc idejére.

    A `key=clear` kapcsolót SZÁNDÉKOSAN NEM adjuk meg: azzal a Wi-Fi jelszó NYÍLT
    SZÖVEGGEL kerülne egy XML-be az ügyfél gépén. Kulcs nélkül a keyMaterial titkosítva
    marad, ami ugyanazon a gépen és ugyanazzal a felhasználóval (a resume lábak pontosan
    ilyenek: a feladat -UserId $env:USERNAME alatt fut) simán visszaimportálható.
    A mappát a lánc végén töröljük (_clear_wlan_backup).

    Visszatérés: a mentett hálózatok SSID-listája (a naplóba is ez megy, kulcs soha)."""
    dest = _wlan_backup_dir()
    try:
        shutil.rmtree(dest, ignore_errors=True)
        os.makedirs(dest, exist_ok=True)
    except Exception as e:
        logging.warning(f"[WLAN-BACKUP] A mentési mappa előkészítése sikertelen: {e}")
        return []
    try:
        run_fn(['netsh', 'wlan', 'export', 'profile', f'folder={dest}'], timeout=120)
    except Exception as e:
        logging.warning(f"[WLAN-BACKUP] A netsh export elhasalt: {e}")
        return []
    return _wlan_backup_ssids()


def _wlan_backup_ssids():
    """A mentett profil-XML-ekből kiolvasott SSID-k. Az XML `<name>` elemét olvassuk,
    NEM a fájlnevet: a fájlnév ékezetes/különleges karaktereknél torzulhat, és a netsh
    kimenete lokalizált - az XML viszont nyelvfüggetlen."""
    out = []
    src = _wlan_backup_dir()
    if not os.path.isdir(src):
        return out
    for fn in sorted(os.listdir(src)):
        if not fn.lower().endswith('.xml'):
            continue
        path = os.path.join(src, fn)
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                m = re.search(r'<name>(.*?)</name>', f.read(), re.IGNORECASE | re.DOTALL)
            out.append({'ssid': (m.group(1).strip() if m else ''), 'file': path})
        except Exception as e:
            logging.debug(f"[WLAN-BACKUP] {fn} nem olvasható: {e}")
    return out


def collect_driver_usage(run_fn, packages=None, full=False):
    """Melyik driver-csomagot MELYIK JELEN LÉVŐ eszköz használja.

    MIÉRT KELL: a törlési előnézetben a puszta INF-név (`oem37.inf`, `nvvad.inf`)
    semmit nem mond a technikusnak. Terepen valós eset (2026-08-05): egy távoli
    asztali program ("ninja...") drivere törlődött, és utólag nem lehetett kideríteni,
    mihez tartozott - se a névből, se a naplóból. Ez a leképezés adja meg a választ:
    a publikált INF-hez tartozó eszközök NEVÉT mutatjuk, nem a fájlnevet.

    EZ MA CSAK EGY VÉKONY RÉTEG a `app/driverusage_core.py` közös magja fölött
    (2026-09-17, explicit user decision: a Driverek nézet és a fix törlési előnézete
    UGYANAZT a felderítést használja, két implementáció nélkül). A régi, saját
    `Win32_PnPSignedDriver`-lekérdezés ELTÁVOLÍTVA - nem azért, mert rossz volt, hanem
    mert a magban lévő registry-alapú út bizonyítottan ugyanazt adja a jelenlévő
    eszközökre (mérve: pontosan ugyanaz a 64 INF, 0 eltéréssel mindkét irányban),
    csak gyorsabban, ÉS emellett a nem jelenlévő eszközöket meg a futó
    kernel-szolgáltatásokat is látja - amiket a `Win32_PnPSignedDriver` elvből nem tud.

    Visszatérés: {publikált_inf_kisbetűvel: [eszköznevek]} - változatlan alak, mert a
    lánc három hívója (törlés előtti pillanatkép, "nem jött vissza" jelentés, törlési
    előnézet) szemantikailag is a JELENLÉVŐ eszközökre kérdez. Hibánál üres dict.
    `full=True`: a teljes csomagonkénti besorolás (a `program` mezővel is) - a törlés előtti
    pillanatkép ebből jegyzi fel, melyik csomag programé (2026-12-05)."""
    from app.driverusage_core import collect_package_usage, present_device_map
    try:
        usage = collect_package_usage(run_fn, packages)
        return usage if full else present_device_map(usage)
    except Exception as e:
        logging.warning(f"[USAGE] A driver-eszköz leképezés lekérdezése sikertelen: {e}")
        return {}


def driverstore_package_inf(original_inf):
    """A DriverStore-ban STAGE-ELT csomag INF-jének teljes útvonala az EREDETI INF-név
    alapján, vagy None.

    MIRE KELL: ha egy eszköz megkapta a gyári drivert, de nem indult el rajta
    (`CM_PROB_FAILED_START` - futó rendszeren telepítve ez előfordul), a csomag ettől még
    OTT VAN a DriverStore-ban. Egy friss boot után újra rá lehet kötni. Ez NEM a tiltott
    "mentsük el a régi drivert és rakjuk vissza" minta (lásd CLAUDE.md): itt a lánc által
    MOST telepített, aktuális csomag telepítésének befejezéséről van szó, nem a gép fix
    előtti állapotának megőrzéséről.

    A mappanév alakja `<eredeti>.inf_<arch>_<hash>` (mérve). Több példány esetén a
    legfrissebb kell."""
    orig = (original_inf or '').strip().lower()
    if not orig.endswith('.inf'):
        return None
    root = os.path.join(os.environ.get('WINDIR', r'C:\Windows'),
                        'System32', 'DriverStore', 'FileRepository')
    best, best_mtime = None, -1
    try:
        for name in os.listdir(root):
            if not name.lower().startswith(orig + '_'):
                continue
            cand = os.path.join(root, name, original_inf)
            if not os.path.isfile(cand):
                # A fájlnév kis/nagybetűje eltérhet a mappanévétől.
                try:
                    for f in os.listdir(os.path.join(root, name)):
                        if f.lower() == orig:
                            cand = os.path.join(root, name, f)
                            break
                    else:
                        continue
                except Exception:
                    continue
            try:
                mt = os.path.getmtime(cand)
            except Exception:
                mt = 0
            if mt > best_mtime:
                best, best_mtime = cand, mt
    except Exception as e:
        logging.debug(f"[DRIVERSTORE] A FileRepository nem olvasható: {e}")
        return None
    return best


def wlan_connect(run_fn, ssid):
    """Csatlakozási kísérlet egy MÁR MEGLÉVŐ profillal. Ez a gyors út: ha a Windows
    csak nem kapcsolódott vissza magától (de a profil megvan és a jelszó a helyén),
    ehhez semmit nem kell importálni. A teljes profil-visszatöltés csak akkor jön,
    ha ez nem elég."""
    if not ssid:
        return False
    res = run_fn(['netsh', 'wlan', 'connect', f'name={ssid}'], timeout=60)
    ok = bool(res) and res.returncode == 0
    logging.info(f"[WLAN] Csatlakozás a megjegyzett hálózathoz: '{ssid}' -> "
                 f"{'parancs elfogadva' if ok else 'elutasítva'} (rc={getattr(res, 'returncode', '?')})")
    return ok


def wlan_set_autoconnect(run_fn, ssid):
    """A megjegyzett hálózat AUTOMATIKUS csatlakozásra állítása.

    MIÉRT KELL: az AutoFix 3-4 újraindítást csinál felügyelet nélkül. Ha az ügyfél
    profilja kézi ("manual") csatlakozásra van állítva, a gép minden boot után
    hálózat NÉLKÜL jön fel, és a lánc megáll - hiába van meg a jelszó. Ez a kapcsoló
    a láncot teszi működőképessé; naplózzuk, mert az ügyfél beállítását módosítja."""
    if not ssid:
        return False
    res = run_fn(['netsh', 'wlan', 'set', 'profileparameter', f'name={ssid}',
                  'connectionmode=auto'], timeout=60)
    ok = bool(res) and res.returncode == 0
    logging.info(f"[WLAN] '{ssid}' automatikus csatlakozásra állítva (a lánc újraindításaihoz): "
                 f"{'OK' if ok else 'nem sikerült'} (rc={getattr(res, 'returncode', '?')})")
    return ok


def restore_wlan_profiles(run_fn, prefer_ssid=''):
    """A mentett WLAN-profilok visszaimportálása és csatlakozási kísérlet.

    `user=current`: a kulcs DPAPI-val az AKTUÁLIS felhasználóhoz titkosítva lett
    exportálva (lásd export_wlan_profiles), tehát `user=all`-lal nem is menne.
    Először a lánc indulásakor aktív SSID-t próbáljuk, utána a többit.
    Visszatérés: megpróbáltunk-e egyáltalán csatlakozni (bool)."""
    profiles = _wlan_backup_ssids()
    if not profiles:
        logging.info("[WLAN-BACKUP] Nincs mentett WLAN-profil, a visszaállítás kimarad.")
        return False
    for p in profiles:
        res = run_fn(['netsh', 'wlan', 'add', 'profile', f'filename={p["file"]}', 'user=current'], timeout=60)
        logging.info(f"[WLAN-BACKUP] Profil import: '{p['ssid']}' rc={getattr(res, 'returncode', '?')}")
    order = [p for p in profiles if p['ssid'] and p['ssid'] == prefer_ssid]
    order += [p for p in profiles if p['ssid'] and p['ssid'] != prefer_ssid]
    tried = False
    for p in order:
        tried = True
        res = run_fn(['netsh', 'wlan', 'connect', f'name={p["ssid"]}'], timeout=60)
        logging.info(f"[WLAN-BACKUP] Csatlakozási kísérlet: '{p['ssid']}' rc={getattr(res, 'returncode', '?')}")
        if res and res.returncode == 0:
            break
    return tried


def clear_wlan_backup():
    """A WLAN-mentés törlése a lánc végén - ügyfélgépen nem hagyunk hátra hálózati
    profil-fájlokat. Naplózza, mit törölt (destruktív lépés, még ha sajátunk is)."""
    dest = _wlan_backup_dir()
    if not os.path.isdir(dest):
        return
    try:
        count = len([f for f in os.listdir(dest) if f.lower().endswith('.xml')])
        shutil.rmtree(dest, ignore_errors=True)
        logging.info(f"[WLAN-BACKUP] A lánc végén törölve: {count} mentett WLAN-profil ({dest}).")
    except Exception as e:
        logging.warning(f"[WLAN-BACKUP] A mentés törlése sikertelen: {e}")


# ============================================================================
# CSAK AZ ILLESZKEDŐ INF-EK TELEPÍTÉSE (2026-08-31, terepi mérésre)
# ----------------------------------------------------------------------------
# MIÉRT: a `pnputil /add-driver <mappa>\*.inf /subdirs /install` a csomag MINDEN INF-jét
# felstage-eli, akkor is, ha egyetlen eszköz sem használja őket. Terepen (ThinkPad T14
# Gen 1) a katalógus egy Realtek hangdriver-csomagot adott **212 INF-fel** - ebből a gépnek
# EGY kellett. Két baj lett belőle, mindkettő mérve:
#   - a telepítés 31 percig futott (egy másik csomagnál 15,5 percig),
#   - utána a takarítás 211 csomagot törölt egyenként, és az egyik törlés BERAGADT
#     (42 perc, a gép újraindításáig).
#
# A megoldás nem új ötlet, csak a MEGLÉVŐ döntés előrehozása: a telepítés utáni takarítás
# (`_cleanup_unused_staged_infs`) pontosan ugyanazt a kérdést teszi fel - "használja-e ezt
# az INF-et bármelyik jelen lévő eszköz?" -, csak utólag. Ha előre válaszoljuk meg, a
# végállapot ugyanaz, viszont nincs 212 felesleges stage + 211 törlés.
#
# BIZTONSÁG: ez a függvény SOSEM ad vissza üres listát találat nélkül - `None`-t ad, ami
# azt jelenti: "nem tudom eldönteni, telepítsd az egészet" (a mai viselkedés). A hívó
# ezen felül vissza is esik a teljes telepítésre, ha a szűkített után az eszköz nem kötött
# rá - így a végeredmény soha nem lehet rosszabb a mainál.
# ============================================================================

# E fölött nincs értelme szűkíteni: a nyereség elolvad, a sok külön pnputil-hívás viszont
# lassít. Ilyenkor marad a csillagos, egy hívásos telepítés.
INF_SELECT_MAX = 20


def select_applicable_infs(ext_dir, hwid_sets):
    """A csomagból azok az INF-ek, amiket a gép valamelyik JELENLÉVŐ eszköze használhat.

    `hwid_sets`: hardver-azonosító listák (a cél-eszközé és a gép többi eszközéé).

    Visszatérés: (kiválasztott_útvonalak, összes_INF, indok) - vagy (None, összes, indok),
    ha nem dönthető el, és a teljes csomagot kell telepíteni."""
    dev_hwids = [h for hs in (hwid_sets or []) for h in (hs or []) if h]
    if not dev_hwids:
        return None, 0, 'nincs eszköz-azonosító'

    infs, parsed_any = [], False
    for root, _dirs, files in os.walk(ext_dir):
        for fn in files:
            if not fn.lower().endswith('.inf'):
                continue
            path = os.path.join(root, fn)
            ids = extract_inf_hardware_ids(_read_text_best_effort(path))
            if ids:
                parsed_any = True
            infs.append((path, fn, ids))

    if not infs:
        return None, 0, 'nincs INF a csomagban'
    if not parsed_any:
        # Egyetlen INF-ből sem sikerült azonosítót kiolvasni (kódolási gond) - a
        # pnputil-ra bízzuk, ahogy az `inf_package_applies` is teszi.
        return None, len(infs), 'egyetlen INF-ből sem sikerült azonosítót kiolvasni'

    selected = []
    for path, fn, ids in infs:
        if not ids:
            # Azonosító nélküli INF (pl. csak másolandó fájlokat definiál): NEM hagyjuk ki,
            # mert lehet a fő INF társa. Egy fölösleges INF ára egy DriverStore-bejegyzés;
            # egy hiányzóé egy nem működő eszköz.
            selected.append(path)
            continue
        if any(_hwid_matches(i, d) for i in ids for d in dev_hwids):
            selected.append(path)

    if not selected:
        return None, len(infs), 'egyetlen INF sem illeszkedik (a teljes csomag megy fel)'
    if len(selected) >= len(infs):
        return None, len(infs), 'a csomag minden INF-je illeszkedik'
    if len(selected) > INF_SELECT_MAX:
        return None, len(infs), f'{len(selected)} INF illeszkedik (a szűkítés nem érné meg)'
    return selected, len(infs), f'{len(selected)}/{len(infs)} INF illeszkedik erre a gépre'
