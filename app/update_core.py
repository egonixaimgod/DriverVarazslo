"""In-app auto-updater - KÖZÖS mag (GUI automatikus/manuális ellenőrzés + CLI menüpont).

A BUILD_NUMBER-ellenőrzés és a frissítés letöltése/előkészítése EGY példányban itt él;
a GUI (app/gui/updater.py) emit-ekkel, a CLI (app/cli/updater.py) printtel csomagolja.

=============================================================================
KÉT FORRÁS, ÉS A SORRENDJÜK A LÉNYEG (2026-09-17, explicit user decision)
=============================================================================

Terepi panasz: *"fel pusholom, nem mindig talalja meg, vagy csak 10 percre ra"*.
A mérés megadta az okot (2026-09-17, curl-lel a két végpontra):

  | forrás                      | Cache-Control | kiszolgáló                         |
  |-----------------------------|---------------|------------------------------------|
  | raw.githubusercontent.com   | **max-age=300** | Fastly CDN (`Via: 1.1 varnish`)  |
  | api.github.com/.../releases | max-age=60    | GitHub API, ETag-alapú             |

A raw tartalmat tehát egy CDN edge **öt percig** kiszolgálhatja a push után is, és a
`?t=<timestamp>` ezen NEM segít (a GitHub raw a query stringet nem veszi a cache
kulcsába) - ezért született annak idején a 3 próbálkozás, ami viszont csak a tünetet
kezelte, az okot nem.

A megoldás ugyanaz, ami a felhasználó YouTube-letöltő projektjében már bevált: a
**GitHub Releases API** az elsődleges forrás. Ott a kiadás `build-N` címkét kap, az exe
pedig melléklet - és az API a kiadás létrehozása után azonnal látja.

**A RAW ÚT VISZONT NEM DOBHATÓ KI, HÁROM OKBÓL:**
 1. **A MÁR KIADOTT exe-k (Build <= 310) CSAK a raw utat ismerik.** Ha a rebuild abbahagyná
    a `driver_tool.py` + `dist/DriverVarazslo.exe` pusholását, azok a példányok soha többé
    nem értesülnének új verzióról. A rebuild ezért mindkettőt csinálja: push ÉS release.
 2. **Az API óránként 60 kérést enged IP-nként** (nem autentikált hívás). Egy szervizben
    több gép ugyanazon a nyilvános IP-n ül, tehát ez elfogyhat; 403 esetén a raw-ra esünk.
 3. Ha egy kiadásnál a `gh release create` kimarad (nincs gh, nincs jog), a raw akkor is
    friss - csak lassabban.

=============================================================================
AZ API VÁLASZA NEM "DEFINITÍV" - A KIADÁS ELMARADHAT (2026-09-18, TEREPEN MÉRVE)
=============================================================================

Terepi panasz: *"egy 313-as buildrol nem tudtam felupdatelni 315-re, nem talalja meg,
nem dobja fel semmi"*. A mérés megadta az okot - és a hiba ÉPP EBBEN A FÁJLBAN volt:

  a GitHub kiadások:  build-311, build-312, build-313   (a 314 és a 315 HIÁNYZIK)
  a raw driver_tool.py BUILD_NUMBER-e:  315

A 2026-09-08-i optimalizálás ugyanis az API válaszát DEFINITÍVNEK vette ("az API nem
CDN-cache-elt, tehát nincs mit frissebbre várni") és azonnal visszatért. Ez az érvelés
hallgatólagosan azt FELTÉTELEZTE, hogy minden build kap kiadást - és amikor a rebuild
[4/4] lépése kimaradt (nincs gh / nincs auth / rate limit / hálózati hiba), az API
build-száma ELMARADT a raw mögött. A program ilyenkor magabiztosan azt mondta, hogy
"nincs újabb verzió", miközben a raw-on két build-nyi frissítés állt. Reprodukálva:

  common.BUILD_NUMBER = 313 -> [UPDATE] Kiadás-szám (API): 313, Helyi: 313
                            -> {'has_update': False}          # a raw-on 315 van!

AZ ÚJ SZABÁLY: **a két forrás közül a NAGYOBB nyer, nem az, amelyik előbb válaszol.**
Az API csak akkor zárja le a kérdést, ha ÚJABB buildet ad (az a gyors, egykérdéses út);
ha nem ad újabbat, a raw-ot AKKOR IS megkérdezzük. A 2026-09-08-i nyereség megmarad: ha
az API válaszolt, a raw-ot csak EGYSZER kérdezzük (a hálózat bizonyítottan él, itt csak
azt nézzük, elmaradt-e a kiadás), nem háromszor.

**ÉS A LETÖLTÉS FORRÁSA A DÖNTÉST KÖVETI.** Ha a raw a frissebb, az exe-t is a raw-ról
kell hozni: a build-313 kiadás melléklete egy 313-as exe, amivel "frissítve" a gép
ugyanott maradna, és a következő indulásnál újra frissítést ajánlana - végtelen kör.
Ezért a raw ág KONKRÉT `exe_url`-t ad vissza, és a `stage_update` `expect_build`
védőhálót kapott: egy régebbi kiadás mellékletét soha nem tölti le.

**A `/releases/latest` SZÁNDÉKOSAN NINCS HASZNÁLVA, és ez eltérés a YouTube-projekttől.**
Ebben a repóban a kiadások egy részé nem build, hanem ASSET-TÁROLÓ (`stresstools.zip`,
`mas.zip`, `block.bat` - mérve 2026-09-17), és a `/releases/latest` ezek közül a
legfrissebbet adná vissza. Ezért a lista kérdezzük le, és abból a legnagyobb `build-N`
címkéjűt választjuk ki.

Frissítés CSAK szigorúan nagyobb build esetén ajánlható (new_build > BUILD_NUMBER). A
letöltés ssl.create_default_context()-tel, teljes tanúsítvány-ellenőrzéssel megy - ezt
SOHA nem szabad kikapcsolni (admin-jogú exe-t töltünk le)."""

# === AUTO-IMPORTS ===
import os
import json
import subprocess
import re
import time
import logging
import winreg
from app import common
from app.common import _app_exe_path
# === /AUTO-IMPORTS ===


# AZ ÚJRAPRÓBÁLKOZÁS A FASTLY CDN ELAVULT PÉLDÁNYA MIATT VAN, ÉS CSAK AKKOR FUT LE, HA
# TÉNYLEG SEGÍTHET (2026-09-08, terepen mérve). A raw.githubusercontent.com mögötti CDN
# egy push után percekig kiszolgálhat régi másolatot, és a `?t=<timestamp>` csak a
# kliens-oldali gyorsítótárat kerüli meg - ezért született a 3 próbálkozás.
#
# A ciklus viszont a SIKERES, egyértelmű válasz után is továbbment. Mérve egy induláson:
#   22:58:23  Letöltött BUILD_NUMBER: 304, Helyi: 304 -> Nincs újabb verzió.
#   22:58:26  ...ugyanaz
#   22:58:29  ...ugyanaz          ->  check_for_updates -> 6.30s
# Vagyis MINDEN kézi indítás 6,3 másodpercet és 3 HTTP-kérést költött egy olyan kérdésre,
# amire az első válasz definitív volt.
#
# AZ ÚJ SZABÁLY (a védőháló megmarad, az ár eltűnik):
#   újabb build      -> azonnal vissza (eddig is így volt)
#   AZONOS build     -> DEFINITÍV válasz, azonnal vissza  <- ez a nyereség
#   KISEBB build     -> gyanús: elavult CDN-példány (vagy helyi bump push előtt) -> újra
#   hiba / nem parse -> újra
UPDATE_CHECK_ATTEMPTS = 3
UPDATE_CHECK_RETRY_SEC = 3
_GITHUB_REPO = "egonixaimgod/DriverVarazslo"
_RAW_BASE = f"https://raw.githubusercontent.com/{_GITHUB_REPO}/main"
_API_RELEASES = f"https://api.github.com/repos/{_GITHUB_REPO}/releases?per_page=30"
# A kiadás címkéje, amit a rebuild szkript ad (`gh release create build-<N>`). Ami nem
# ilyen alakú, az ASSET-TÁROLÓ kiadás (stresstools.zip, mas.zip, block.bat) - azokat itt
# figyelmen kívül kell hagyni, különben a `stresstools.zip` címke "buildnek" látszana.
_BUILD_TAG_RE = re.compile(r'^build-(\d+)$', re.IGNORECASE)
# Az API-nak rövid időkorlát elég (néhány KB JSON), és ha nem felel, ott a raw tartalék.
API_TIMEOUT = 8


def _latest_release():
    """A legfrissebb `build-N` címkéjű kiadás a GitHub Releases API-ról.

    Visszatérés: (build_szam, exe_url) vagy (None, None), ha nincs ilyen kiadás vagy
    az API nem elérhető. SOHA nem dob: a hívónak van tartalék útja (raw), és egy
    elbukott API-hívás nem akaszthatja meg az indulást.

    A legnagyobb `build-N`-t választjuk, nem a listaelsőt: a kiadások sorrendje a
    létrehozás ideje szerint megy, és egy utólag feltöltött asset-tároló kiadás
    (pl. új stresstools.zip) a build-kiadások ELÉ kerülne."""
    import urllib.request
    import urllib.error
    import ssl
    try:
        req = urllib.request.Request(_API_RELEASES, headers={
            'User-Agent': 'DriverVarazslo',
            'Accept': 'application/vnd.github+json',
        })
        try:
            with urllib.request.urlopen(req, context=ssl.create_default_context(),
                                        timeout=API_TIMEOUT) as resp:
                raw = resp.read().decode('utf-8')
        except (urllib.error.URLError, ssl.SSLError) as ssl_err:
            # FRISS WINDOWSON EZ NEM SZÉLSŐ ESET, HANEM A TIPIKUS ESET - terepen mérve
            # (Dell Latitude 5480, Build 326): `api.github.com` ->
            # `CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate`,
            # miközben a `raw.githubusercontent.com` UGYANABBAN a futásban hibátlanul
            # lejött. Ez a CLAUDE.md-ben dokumentált gyök-tanúsítvány-hiány: egy frissen
            # telepített Windows tárolója hiányos, és a github.com/api.github.com lánca
            # (Sectigo/USERTrust) épp nincs benne, a raw-é (DigiCert) igen.
            #
            # A KÖVETKEZMÉNY, AMIÉRT EZ SÚLYOS: a 2026-09-17-i "az API azonnal friss,
            # a raw CDN 5 percig régi" nyereség pont AZOKON a gépeken veszett el, ahol a
            # program dolgozik - a frissen telepített Windowsokon. És ez a fájl saját,
            # kimondott szabályát sértette ("Minden letöltés a közös letöltőn megy, az
            # auto-updater is"): a 09-17-i API-ág csupasz urllib volt, a raw ág viszont
            # már akkor is a fallbackre esett. Ugyanaz a minta: TLS-hibára a közös
            # letöltő PowerShell (schannel) ágára váltunk, teljes ellenőrzéssel.
            if not common._should_try_ps_download(ssl_err):
                raise
            logging.warning(f"[UPDATE] A Releases API Python-oldali TLS-hibát adott "
                            f"({ssl_err}) - áttérés a közös letöltő PowerShell (schannel) "
                            f"ágára...")
            raw = common.fetch_text_with_cert_fallback(
                _API_RELEASES, timeout=API_TIMEOUT, ps_timeout=120, log_tag='UPDATE')
        data = json.loads(raw)
    except Exception as e:
        # A 403 itt jellemzően az óránkénti 60 kérés kimerülése (több gép egy IP-n).
        # Nem hiba, csak annyit jelent, hogy most a raw úton megyünk.
        logging.warning(f"[UPDATE] A Releases API nem elérhető ({e}) - a raw útra váltunk.")
        return None, None
    best_build, best_url, seen = None, None, []
    for rel in (data if isinstance(data, list) else []):
        tag = (rel.get('tag_name') or '').strip()
        seen.append(tag)
        m = _BUILD_TAG_RE.match(tag)
        if not m or rel.get('draft'):
            continue
        build = int(m.group(1))
        if best_build is not None and build <= best_build:
            continue
        exe_url = None
        for asset in (rel.get('assets') or []):
            if (asset.get('name') or '').lower().endswith('.exe'):
                exe_url = asset.get('browser_download_url')
                break
        best_build, best_url = build, exe_url
    if best_build is None:
        logging.info(f"[UPDATE] A Releases API válaszol, de nincs `build-N` címkéjű kiadás "
                     f"(látott címkék: {seen[:8]}) - a raw út dönt.")
        return None, None
    if not best_url:
        # A kiadás megvan, de exe nincs mellékelve: a build-szám így is hiteles, az exe-t
        # a raw útról töltjük le. Ezt ki kell mondani, mert egy elrontott kiadásnál ez az
        # egyetlen nyom.
        logging.warning(f"[UPDATE] A build-{best_build} kiadáshoz NINCS .exe melléklet - "
                        f"a build-szám érvényes, de a letöltés a raw útra esik vissza.")
    logging.info(f"[UPDATE] Releases API: legfrissebb kiadás build-{best_build} "
                 f"(exe melléklet: {'igen' if best_url else 'nincs'})")
    return best_build, best_url


def raw_exe_url():
    """A raw úton lévő exe címe. Külön függvény, mert két helyről kell (a raw ág
    visszatérése és a stage_update tartaléka), és egy elgépelt másolat itt egy
    indíthatatlan exét jelentene."""
    return f"{_RAW_BASE}/dist/DriverVarazslo.exe?t={int(time.time())}"


def check_for_updates():
    """Update-ellenőrzés a GitHub Releases API-ból ÉS a raw.githubusercontent.com-on lévő
    driver_tool.py BUILD_NUMBER-éből - a KETTŐ KÖZÜL A NAGYOBB NYER.

    A részletes indoklás (miért nem elég egyik forrás sem önmagában, és miért nem
    "definitív" az API válasza) a modul tetején van.

    Visszatérés: {'has_update': bool, 'new_version': int, 'exe_url': str|None,
                  'source': 'api'|'raw'}."""
    logging.info("[UPDATE] check_for_updates()")

    # --- 1) ELSŐDLEGES: Releases API ---
    api_build, api_exe = _latest_release()
    if api_build is not None:
        logging.info(f"[UPDATE] Kiadás-szám (API): {api_build}, Helyi: {common.BUILD_NUMBER}")
        if api_build > common.BUILD_NUMBER:
            # Az API ÚJABBAT ad: itt a kérdés le van zárva, a raw legfeljebb ugyanezt
            # vagy egy elavult CDN-példányt adna. Ez a gyors, egykérdéses út.
            return {'has_update': True, 'new_version': api_build,
                    'exe_url': api_exe, 'source': 'api'}

    # --- 2) A RAW UTAT AKKOR IS MEG KELL NÉZNI, HA AZ API NEM ADOTT ÚJABBAT ---
    # Nem tartalék-ág többé, hanem a MÁSODIK FORRÁS: az API build-száma elmaradhat a
    # raw mögött, ha egy kiadás létrehozása kimaradt (terepen mérve, lásd a modul
    # tetején). Ha az API válaszolt, EGY kérdés elég - a hálózat bizonyítottan él, és
    # itt már csak azt nézzük, elmaradt-e a kiadás; ha az API néma volt (rate limit,
    # hálózati hiba), marad a régi, CDN-cache elleni 3 próbálkozás.
    attempts = 1 if api_build is not None else UPDATE_CHECK_ATTEMPTS
    logging.info(f"[UPDATE] Az API nem adott újabb buildet (kiadás: {api_build}) - a raw "
                 f"forrás ellenőrzése következik ({attempts} próbálkozás).")
    raw_build = _raw_build(attempts)
    if raw_build is not None and raw_build > common.BUILD_NUMBER:
        if api_build is not None and raw_build > api_build:
            # EZT KI KELL MONDANI: ez a jele annak, hogy a rebuild [4/4] kiadás-lépése
            # kimaradt. A frissítés így is működik (a raw-ról), de a fejlesztőnek tudnia
            # kell, mert a kiadás nélkül minden gép ezen a lassabb, CDN-cache-elt úton jár.
            logging.warning(
                f"[UPDATE] A raw ÚJABB, mint a legfrissebb kiadás (raw={raw_build} > "
                f"kiadás={api_build}): a build-{raw_build} GitHub-kiadás nem jött létre. "
                f"A frissítés a raw útról megy, az exe is onnan jön.")
        # A LETÖLTÉS IS A RAW-RÓL MEGY: a kiadás melléklete egy RÉGEBBI exe, amivel
        # "frissítve" a gép ugyanott maradna, és a következő indulásnál újra frissítést
        # ajánlana (végtelen kör).
        return {'has_update': True, 'new_version': raw_build,
                'exe_url': raw_exe_url(), 'source': 'raw'}

    logging.info(f"[UPDATE] Nincs újabb verzió (kiadás: {api_build}, raw: {raw_build}, "
                 f"helyi: {common.BUILD_NUMBER}).")
    return {'has_update': False, 'source': 'api' if api_build is not None else 'raw'}


def _raw_build(attempts=UPDATE_CHECK_ATTEMPTS):
    """A raw.githubusercontent.com-on lévő driver_tool.py BUILD_NUMBER-e, vagy None.

    SOHA nem dob: a hívónak van másik forrása, és egy elbukott ellenőrzés nem
    akaszthatja meg az indulást."""
    import urllib.request
    import urllib.error
    import ssl

    ssl_ctx = ssl.create_default_context()
    for attempt in range(1, attempts + 1):
        try:
            # A ?t=<timestamp> a kliens-oldali cache megkerülésére (a CDN-ét nem védi ki)
            url = f"{_RAW_BASE}/driver_tool.py?t={int(time.time())}"
            logging.info(f"[UPDATE] Update ellenőrzése erről a címről ({attempt}/{attempts}. próbálkozás): {url}")
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
            try:
                with urllib.request.urlopen(req, context=ssl_ctx, timeout=10) as resp:
                    content = resp.read().decode('utf-8')
            except (urllib.error.URLError, ssl.SSLError) as ssl_err:
                # RÉGI WINDOWS (7/8/8.1) MIATT KELL: a Python OpenSSL-verme itt olyan
                # TLS-hibába futhat, amibe a rendszer schannel-je nem - terepen mérve
                # (2026-08-13, Win 8.1) pontosan ez buktatta el a WebView2 telepítő
                # letöltését ugyanezen a gépen ([SSL: UNEXPECTED_EOF_WHILE_READING]).
                # Ha ezt itt nem kapjuk el, a régi gép SOHA nem értesül róla, hogy van
                # újabb build - vagyis épp az a javítás nem jut el hozzá, ami a hibát
                # orvosolná. A közös letöltő ilyenkor PowerShellre (schannel) vált,
                # teljes tanúsítvány-ellenőrzéssel.
                if not common._should_try_ps_download(ssl_err):
                    raise
                logging.warning(f"[UPDATE] Python SSL/TLS hiba ({ssl_err}) - áttérés a közös "
                                f"letöltő PowerShell (schannel) ágára...")
                content = common.fetch_text_with_cert_fallback(url, timeout=10, ps_timeout=120,
                                                               log_tag='UPDATE')
            m = re.search(r'^BUILD_NUMBER\s*=\s*(\d+)', content, re.MULTILINE)
            if m:
                new_build = int(m.group(1))
                logging.info(f"[UPDATE] Letöltött BUILD_NUMBER: {new_build}, Helyi: {common.BUILD_NUMBER}")
                if new_build >= common.BUILD_NUMBER:
                    # DEFINITÍV VÁLASZ - nincs mit újrapróbálni (lásd a konstansok
                    # indoklását): sem az újabb, sem az azonos build nem lehet elavult
                    # CDN-példány eredménye.
                    return new_build
                logging.info(f"[UPDATE] A szerver a helyinél RÉGEBBI build-et ad "
                             f"({new_build} < {common.BUILD_NUMBER}) - elavult CDN-példány vagy "
                             f"push előtti helyi verziószám-emelés lehet, újrapróbáljuk.")
            else:
                logging.error("[UPDATE] Nem található BUILD_NUMBER a letöltött fájlban!")
        except Exception:
            logging.error(f"[UPDATE] Ellenőrzési hiba ({attempt}/{attempts}. próbálkozás):", exc_info=True)
        if attempt < attempts:
            time.sleep(UPDATE_CHECK_RETRY_SEC)
    return None


def stage_update(log, exe_url=None, expect_build=None, progress_cb=None):
    """Az új exe letöltése + a cserét végző .bat előkészítése. Visszatérés: a .bat
    útvonala (a futtatás a hívóé: launch_update_and_exit). Hibánál kivételt dob.

    `exe_url`: a letöltendő exe címe, ahogy a check_for_updates visszaadta. Enélkül újra
    lekérdezzük az API-t, és ha ott sincs, a raw útra esünk - így a frissítés akkor is
    működik, ha a hívó nem adott át semmit.

    `expect_build`: a frissítés build-száma (a check_for_updates `new_version`-je).
    VÉDŐHÁLÓ: ha az API kiadása ENNÉL RÉGEBBI, a mellékletét nem használjuk, mert azzal
    "frissítve" a gép ugyanott maradna, és a következő indulásnál újra frissítést
    ajánlana - végtelen kör. Terepen mérve (2026-09-18): a kiadások build-313-nál
    megálltak, miközben a raw-on 315 volt."""
    import tempfile

    if not exe_url:
        api_build, api_exe = _latest_release()
        if api_exe and expect_build is not None and api_build is not None and api_build < expect_build:
            logging.warning(f"[UPDATE] A legfrissebb kiadás (build-{api_build}) RÉGEBBI a "
                            f"kért frissítésnél (build-{expect_build}) - a mellékletét NEM "
                            f"használjuk, az exe a raw útról jön.")
        else:
            exe_url = api_exe
    if exe_url and 'raw.githubusercontent.com' not in exe_url:
        logging.info("[UPDATE] Az exe a GitHub kiadás mellékletéből jön (nem a raw CDN-ről).")
    elif not exe_url:
        exe_url = raw_exe_url()
        logging.info("[UPDATE] Nincs használható kiadás-melléklet - az exe a raw útról jön.")
    else:
        logging.info("[UPDATE] Az exe a raw útról jön (a kiadásnál frissebb build).")
    # WinPE-ben a %TEMP% az X: RAM-diskre mutat - a letöltött exe-t a valódi C: meghajtóra tesszük.
    is_pe = os.environ.get('SystemDrive', 'C:') == 'X:'
    if is_pe:
        temp_dir = r'C:\DV_Temp'
        os.makedirs(temp_dir, exist_ok=True)
    else:
        temp_dir = tempfile.gettempdir()
    new_exe = os.path.join(temp_dir, f"DriverVarazslo_Update_{int(time.time())}.exe")

    logging.info(f"[UPDATE] EXE letöltése innen: {exe_url}")
    logging.info(f"[UPDATE] Cél fájl: {new_exe}")
    log('Új verzió letöltése GitHubról...')

    # A KÖZÖS letöltő (Python -> PowerShell schannel fallback), nem csupasz urllib:
    # ugyanaz az indok, mint a check_for_updates-nél - egy régi Windowson a Python
    # TLS-verme elhasalhat ott, ahol a rendszeré nem, és akkor a frissítés magán a
    # frissítendő gépen válik lehetetlenné. Az exe több MB, ezért bőven nagyobb
    # időkorláttal (a bootstrapperhez képest is), lassú gépet/hálózatot feltételezve.
    common.download_with_cert_fallback(
        common.default_run, exe_url, new_exe,
        timeout=120, ps_timeout=600, log_tag='UPDATE', progress_cb=progress_cb,
        error_msg="A frissítés letöltése nem sikerült (nincs internet, vagy a GitHub nem elérhető).")

    # A LETÖLTÖTT FÁJL VALÓDI PROGRAM-E? EZ NEM FIGYELMEZTETÉS, HANEM KAPU.
    # A régi kód csak WARNING-ot írt egy gyanúsan kicsi fájlra, és utána ugyanúgy
    # lecserélte VELE a futó programot - egy 404-es HTML oldalból így "frissítés" lett,
    # a gép pedig egy indíthatatlan exe-vel maradt. Két olcsó, egyértelmű jel dönt:
    # az `MZ` aláírás (minden Windows-exe ezzel kezdődik) és a minimális méret.
    # Ugyanez a kapu a felhasználó YouTube-letöltő projektjében is ott van.
    downloaded_size = os.path.getsize(new_exe)
    with open(new_exe, 'rb') as f:
        magic = f.read(2)
    logging.info(f"[UPDATE] EXE letöltve. Fájlméret: {downloaded_size} byte, fejléc: {magic!r}")
    if magic != b'MZ' or downloaded_size < 1000000:
        try:
            os.remove(new_exe)
        except Exception:
            pass
        raise RuntimeError(
            f"A letöltött fájl nem futtatható program ({downloaded_size} byte, "
            f"fejléc: {magic!r}). A frissítés megszakadt - a jelenlegi verzió sértetlen marad.")

    # A LETÖLTÖTT EXE BUILD-SZÁMA (2026-10-12): a raw úton a `driver_tool.py` és az exe KÜLÖN
    # kerül a Fastly CDN-be (5 perces cache, a `?t=` nem segít) - a push után a raw már az
    # új BUILD_NUMBER-t mutathatja, miközben az exe még a régi. A régi exe-vel "frissítve" a
    # gép ugyanott maradna, és minden indulás újra frissítést ajánlana. A fájlverzió harmadik
    # tagja a build (version_info.txt, bump_build.py tartja szinkronban).
    ver = common.file_version(new_exe)
    got = _build_from_file_version(ver)
    logging.info(f"[UPDATE] A letöltött exe fájlverziója: {ver} (build: {got}, várt: {expect_build})")
    if expect_build is not None and got is not None and got < int(expect_build):
        try:
            os.remove(new_exe)
        except OSError as e:
            logging.warning(f"[UPDATE] A régi letöltött exe nem törölhető ({new_exe}): {e}")
        raise RuntimeError(
            f"A letöltött program még a RÉGI verzió (build {got}, várt: {expect_build}) - a GitHub "
            f"tárhelye a kiadás után pár percig a régit adja. Próbáld újra 5 perc múlva; a "
            f"jelenlegi verzió sértetlen marad.")

    log('✅ Letöltés kész! A program frissítése és újraindítása következik...')

    current_exe = _app_exe_path()
    logging.info(f"[UPDATE] Jelenlegi futtatható fájl: {current_exe}")

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as key:
            desktop_dir, _ = winreg.QueryValueEx(key, "Desktop")
    except Exception:
        desktop_dir = os.path.join(os.environ.get('USERPROFILE', 'C:\\'), 'Desktop')

    desktop_exe = os.path.join(desktop_dir, "DriverVarazslo.exe")
    logging.info(f"[UPDATE] Asztali elérési út: {desktop_exe}")

    bat_path = os.path.join(temp_dir, f"dv_update_{int(time.time())}.bat")
    log_path = update_report_path()
    # A ".old" biztonsági másolatokat sosem olvassuk vissza (nincs rollback funkció),
    # kizárólag a következő indításkori törlésre szolgálnak - ha viszont a program
    # legközelebb egy MÁSIK elérési útról indul (pl. nem az asztalról), a __init__-beli
    # takarítás sosem találja meg és törli őket, és örökre a lemezen maradnak. Ezért itt,
    # helyben (és csak sikeres másolás esetén) rögtön eltávolítjuk mindkettőt.
    #
    # HÁROM JAVÍTÁS A RÉGI SZKRIPTHEZ KÉPEST (2026-09-17) - mindhárom NÉMA hibát okozott:
    #
    # 1) A `timeout /t 3` FIX VÁRAKOZÁS KEVÉS. Egy PyInstaller onefile exe KÉT folyamat
    #    (a kicsomagoló bootloader és a Python gyerek), és a bootloader még fogja a fájlt,
    #    amikor a gyerek már kilépett. Ilyenkor a `copy` elbukik - a `2>&1` pedig elnyelte,
    #    tehát a régi verzió indult el újra, és a technikus azt hitte, frissült. A valódi
    #    feltétel nem az idő, hanem az, hogy a fájl CSERÉLHETŐ-e: addig próbáljuk.
    # 2) A SZKRIPT NEM HAGYOTT NYOMOT. Ha a csere nem sikerült, arról soha semmi nem szólt
    #    (a Rule 0 megsértése a program egyik legkényesebb pontján). Most minden lépés egy
    #    apró jelentés-fájlba megy, amit a következő indulás beolvas a fő naplóba
    #    (read_update_report) - így a "miért nem frissült?" kérdés utólag is válaszolható.
    # 3) A .bat UTF-8-CAL ÍRÓDOTT, a cmd viszont a RENDSZER KÓDLAPJÁN olvassa. Egy ékezetes
    #    felhasználónévnél (C:\\Users\\Józsi\\AppData\\Local\\Temp\\...) az útvonalak
    #    elromlanak, és a szkript némán nem csinál semmit. Ezért a kódlap + newline=''
    #    (a szövegmód a saját \\r\\n-jeinket \\r\\r\\n-re fordítaná, amitől a cmd nem
    #    találja meg a `goto` címkéket).
    #
    # 4) A 3) VÁLASZA ROSSZ VOLT (2026-12-10, terep: Lenovo 83DH, Build 457 -> 458, a
    #    felhasználó: `C:\Users\Felhasználó`): a cmd a .bat-ot NEM az ANSI (cp1250), hanem az
    #    OEM kódlapon (cp852) olvassa. Az `á` (cp1250: 0xE1) így `ß` lett, a `copy` rossz
    #    útvonalra ment (`SIKERTELEN csere (asztal=0 futo=0)`), és a `start` sem találta a
    #    programot - háromszor egymás után. Helyben mérve ugyanaz a copy cp1250-es .bat-ból
    #    elbukik, OEM-esből sikerül. Ha egy útvonal az OEM kódlapon sem írható le, a rövid
    #    (8.3) alakját írjuk be; ha az sincs, a cserét meg sem kíséreljük (hiba, nem csere).
    write_swap_bat(bat_path, new_exe, current_exe, desktop_exe, log_path)
    return bat_path


def write_swap_bat(bat_path, new_exe, current_exe, desktop_exe, log_path):
    """A csere-.bat kiírása a cmd kódlapján (lásd a stage_update 4. pontját)."""
    enc = bat_encoding()
    cur_b, desk_b, new_b, log_b = (_bat_safe_path(p, enc) for p in (current_exe, desktop_exe, new_exe, log_path))
    bat_content = build_swap_bat(new_b, cur_b, desk_b, log_b)
    logging.info(f"[UPDATE] .bat fájl írása: {bat_path} (kódlap: {enc}; futó: {cur_b}, asztali: {desk_b})")
    with open(bat_path, 'w', encoding=enc, errors='strict', newline='') as f:
        f.write(bat_content)


def bat_encoding():
    """A kódlap, amin a cmd.exe egy .bat-ot olvas: az OEM kódlap (magyar Windowson cp852),
    NEM az ANSI (cp1250). Ha nem kérdezhető le, 'oem' (a Python ugyanezt a kódlapot adja)."""
    try:
        import ctypes
        cp = ctypes.windll.kernel32.GetOEMCP()
        if cp:
            return f'cp{cp}'
    except Exception as e:
        logging.warning(f"[UPDATE] Az OEM kódlap nem kérdezhető le ({e}) - 'oem' kodek.")
    return 'oem'


def _short_path(path):
    """Egy létező fájl/mappa rövid (8.3) útvonala, vagy None."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024)
        return buf.value if 0 < n < 1024 else None
    except Exception:
        return None


def _bat_safe_path(path, enc):
    """Az útvonal úgy, hogy a .bat-ban (az `enc` kódlapon) változatlanul olvasható legyen.
    Ha a kódlapon nem írható le: a rövid alakja (a nem létező fájlnál a mappáé + a név);
    ha az sem: kivétel - egy elrontott útvonallal a csere némán elbukna."""
    if not path:
        return path
    try:
        path.encode(enc)
        return path
    except UnicodeEncodeError:
        pass
    short = _short_path(path)
    if not short:
        folder, name = os.path.split(path)
        sf = _short_path(folder)
        short = os.path.join(sf, name) if sf else None
    try:
        if short:
            short.encode(enc)
            logging.warning(f"[UPDATE] Az útvonal a(z) {enc} kódlapon nem írható le, rövid alakkal: {path} -> {short}")
            return short
    except UnicodeEncodeError:
        pass
    raise Exception(f"A frissítés nem tudja kezelni ezt az útvonalat (a(z) {enc} kódlapon nem írható le, "
                    f"rövid alakja sincs): {path}. Töltsd le kézzel a GitHubról az új exe-t.")


def _build_from_file_version(ver):
    """'1.0.371.0' -> 371, egyébként None (nem olvasható = nem döntünk róla)."""
    parts = (ver or '').split('.')
    try:
        return int(parts[2]) if len(parts) >= 3 and int(parts[2]) > 0 else None
    except ValueError:
        return None


def build_swap_bat(new_exe, current_exe, desktop_exe, log_path):
    """A cserét végző .bat TARTALMA. Tiszta függvény - offline tesztelhető, és épp ezért
    van külön: egy elrontott .bat NÉMÁN nem csinál semmit, a hibája csak egy ügyfél
    gépén derülne ki.

    A `\\r\\n` sorvégek szándékosak (a cmd a `goto` címkéket máskülönben nem találja meg,
    ha a szövegmód `\\r\\r\\n`-re fordítaná őket - ezért ír a hívó `newline=''`-lel)."""
    same_path = (current_exe or '').lower() == (desktop_exe or '').lower()
    lines = [
        "@echo off",
        "setlocal enabledelayedexpansion",
        # A PyInstaller saját jelölései nélkül kell indítanunk az új exe-t, különben a
        # bootloader azt hiszi, ő egy már kicsomagolt gyerekfolyamat, és a régi (addigra
        # törölt) _MEI mappából próbálná betölteni a python DLL-t.
        "set _MEIPASS2=",
        "set _MEIPASS=",
        "set _PYIBoot_Pkg_ID=",
        'set "PID=%~1"',
        f'set "UJ={new_exe}"',
        f'set "ASZTAL={desktop_exe}"',
        f'set "FUTO={current_exe}"',
        f'set "NAPLO={log_path}"',
        '> "%NAPLO%" echo [%date% %time%] frissites indul (pid=%PID%)',
        "",
        "rem --- 1) varjuk meg, amig a regi folyamat kilep (max ~60 mp) ---",
        "set /a n=0",
        ":varakozas",
        'if "%PID%"=="" goto csere',
        'tasklist /fi "pid eq %PID%" /nh 2>nul | find /i "%PID%" >nul',
        "if errorlevel 1 goto csere",
        "ping -n 2 127.0.0.1 >nul",
        "set /a n+=1",
        "if !n! lss 30 goto varakozas",
        '>> "%NAPLO%" echo [%date% %time%] a regi folyamat meg fut, a csere igy is indul',
        "",
        "rem --- 2) csere: addig probaljuk, amig a fajl cserelheto lesz (max ~60 mp) ---",
        ":csere",
        "set /a n=0",
        "set ASZTAL_OK=0",
        "set FUTO_OK=0",
        ":csere_ismet",
        'copy /y "%UJ%" "%ASZTAL%" >nul 2>&1',
        "if not errorlevel 1 set ASZTAL_OK=1",
    ]
    if same_path:
        # A futó példány MAGA az asztali - egy másolás mindkettőt elintézi.
        lines += ['if "!ASZTAL_OK!"=="1" goto kesz']
    else:
        lines += [
            'copy /y "%UJ%" "%FUTO%" >nul 2>&1',
            "if not errorlevel 1 set FUTO_OK=1",
            'if "!ASZTAL_OK!"=="1" if "!FUTO_OK!"=="1" goto kesz',
        ]
    lines += [
        "ping -n 2 127.0.0.1 >nul",
        "set /a n+=1",
        "if !n! lss 30 goto csere_ismet",
        '>> "%NAPLO%" echo [%date% %time%] SIKERTELEN csere (asztal=!ASZTAL_OK! futo=!FUTO_OK!) - a regi verzio marad',
        "goto inditas",
        "",
        ":kesz",
        '>> "%NAPLO%" echo [%date% %time%] csere OK (asztal=!ASZTAL_OK! futo=!FUTO_OK!)',
        'del /f /q "%ASZTAL%.old" >nul 2>&1',
        'del /f /q "%FUTO%.old" >nul 2>&1',
        'del /f /q "%UJ%" >nul 2>&1',
        "",
        ":inditas",
        "ping -n 2 127.0.0.1 >nul",
        'if exist "%ASZTAL%" (start "" "%ASZTAL%") else (start "" "%FUTO%")',
        '>> "%NAPLO%" echo [%date% %time%] program elinditva',
        'del "%~f0"',
    ]
    return "\r\n".join(lines) + "\r\n"


def update_report_path():
    """A csere-szkript jelentés-fájlja. Az app-data mappában van (nem a %TEMP%-ben),
    mert a program saját temp-takarítója a %TEMP%-et üríti."""
    return os.path.join(common._app_data_dir(), 'frissites_jelentes.txt')


def read_update_report():
    """A LEGUTÓBBI EXE-CSERE KIMENETELE A FŐ NAPLÓBA, majd a jelentés-fájl törlése.

    MIÉRT: a csere egy külön .bat-ban, a program kilépése UTÁN történik - tehát a
    legkritikusabb lépésről (lecserélődött-e egyáltalán az exe?) a fő napló eddig
    semmit nem tudott. Ha a felhasználó azt jelenti, hogy "frissítettem, mégis a régi
    van fent", ez a pár sor a válasz. Az indulásból hívjuk, és soha nem dob."""
    path = update_report_path()
    try:
        if not os.path.exists(path):
            return
        # a fájlt a .bat `echo`-ja írja, tehát a cmd OEM kódlapján
        with open(path, 'r', encoding=bat_encoding(), errors='replace') as f:
            lines = [ln.strip() for ln in f if ln.strip()]
        for ln in lines:
            level = logging.warning if 'SIKERTELEN' in ln else logging.info
            level(f"[UPDATE] Az előző frissítés naplója: {ln}")
        os.remove(path)
    except Exception as e:
        logging.debug(f"[UPDATE] A frissítés-jelentés nem olvasható ({path}): {e}")


def launch_update_and_exit(bat_path):
    """A csere-.bat elindítása tiszta (PyInstaller-változóktól mentes) környezetben,
    majd azonnali kilépés - a bat várja meg a folyamat leállását és cseréli az exe-t."""
    env = os.environ.copy()
    keys_to_remove = [k for k in env.keys() if k.startswith('_MEI') or k.startswith('_PYI')]
    for k in keys_to_remove:
        env.pop(k, None)

    # A PID ÁTADÁSA KÖTELEZŐ: a szkript erre vár, mielőtt cserélni próbál. Enélkül a
    # `%~1` üres, és a bat azonnal a cserével kezdene - pont abba a versenyhelyzetbe
    # futva, ami miatt az egész várakozás készült. (A bat erre is felkészült: üres PID
    # esetén rögtön a cserélhetőség-ciklusra ugrik, ami önmagában is véd.)
    logging.info(f"[UPDATE] .bat fájl elindítása (pid={os.getpid()}) és program bezárása...")
    subprocess.Popen(["cmd.exe", "/c", bat_path, str(os.getpid())],
                     creationflags=subprocess.CREATE_NO_WINDOW,
                     close_fds=True, env=env)
    os._exit(0)
