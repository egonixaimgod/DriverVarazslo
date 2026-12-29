"""Szervizprogramok könyvtára - KÖZÖS mag: melyik program melyik csomagban van, a csomag
honnan jön (GitHub-kiadás vagy a bolt Google Drive-ja), és a letöltött csomagok helye.

MIÉRT CSOMAGONKÉNT (2026-10-30, explicit user decision): a régi `stresstools.zip` 621 MB
volt (kicsomagolva 1,3 GB), és egyetlen program kedvéért is az egészet le kellett tölteni.
Most minden programnak saját zipje van, és minden funkció (stressz-teszt, RAM TEST,
benchmark, riport, bolti nyomtatás, a könyvtár) csak azt tölti le, ami neki kell.

KÉT FORRÁS, A LICENC SZERINT (explicit user decision, 2026-10-30): a repó NYILVÁNOS, és a
Sergei-csomagokból jött fizetős programokban licenckulcs van (AIDA64 `pkey.txt`, HD
Sentinel `reg.dat`, TreeSize Pro licenckezelő...). Ezek NEM kerülhetnek nyilvános GitHub-
kiadásba: a bolt Google Drive-járól jönnek, a naplók letöltésével azonos jelszóval (a
jelszó SOSEM kerül az exébe). Az ingyenesek a GitHub `programok` kiadásából jönnek. Egy
privát repó sem megoldás: a letöltéshez kellő token az exéből kiolvasható lenne.

A régi `stresstools.zip` kiadás SZÁNDÉKOSAN megmarad a GitHubon: a régebbi buildek
(amíg nem frissülnek) azt töltik le.

A DRIVE-ÚT: az Apps Script `toolfile` akciója jelszóval megkeresi a fájlt a Drive
`DRIVE_FOLDER` mappájában, "link birtokában bárki" olvashatóra állítja, és a fájl
azonosítóját adja vissza; a letöltés a `drive.usercontent.google.com` címről megy (a
`confirm=t` a nagy fájlok vírusellenőrzési közbeiktatott oldalát ugorja át). A szkript
kódja a CLAUDE.md 17. fejezetében hivatkozott terep-fájlban van."""

# === AUTO-IMPORTS ===
import os
import json
import shutil
import time
import zlib
import logging
import tempfile
# === /AUTO-IMPORTS ===


SOURCE_GITHUB, SOURCE_DRIVE = 'github', 'drive'

GITHUB_RELEASE_TAG = 'programok'
GITHUB_BASE_URL = ('https://github.com/egonixaimgod/DriverVarazslo/releases/download/'
                   + GITHUB_RELEASE_TAG + '/')
# A Drive-mappa neve, amiben az Apps Script a licences csomagokat keresi.
DRIVE_FOLDER = 'DriverVarazslo_programok'
DRIVE_DOWNLOAD_URL = 'https://drive.usercontent.google.com/download?id={id}&export=download&confirm=t'

# csomag -> (forrás, mappanév a gyökér alatt). A zip TARTALMA közvetlenül a program fájljai
# (nincs benne gyökérmappa), a mappát mi adjuk: így a telepítés is ezt a nevet kapja a
# Program Files alatt. Ha egy csomag tartalma változik, a zip NEVÉT kell változtatni (pl.
# `furmark-2`), mert a letöltött példányt a jelző-fájlban lévő név alapján tartjuk frissnek.
PACKAGES = {
    # A régi stresstools.zip-ből (ingyenesek):
    'furmark': (SOURCE_GITHUB, 'FurMark'),
    'prime95': (SOURCE_GITHUB, 'Prime95'),
    'linpack': (SOURCE_GITHUB, 'Linpack'),
    'hwinfo': (SOURCE_GITHUB, 'HWiNFO'),
    'testmem5': (SOURCE_GITHUB, 'TestMem5'),
    'ycruncher': (SOURCE_GITHUB, 'y-cruncher'),
    'hcimemtest': (SOURCE_GITHUB, 'HCI MemTest'),
    'cinebench': (SOURCE_GITHUB, 'CinebenchR20'),
    'heaven': (SOURCE_GITHUB, 'Heaven'),
    'smartctl': (SOURCE_GITHUB, 'smartctl'),
    'sumatrapdf': (SOURCE_GITHUB, 'SumatraPDF'),
    'hpdriver': (SOURCE_GITHUB, 'HPDriver'),
    # A Sergei-csomagokból, ingyenesek:
    'cpuz': (SOURCE_GITHUB, 'CPU-Z'),
    'dismpp': (SOURCE_GITHUB, 'Dism++'),
    'ismylcdok': (SOURCE_GITHUB, 'IsMyLcdOK'),
    # A régi stresstools.zip-ből visszavéve (2026-10-30, explicit user decision), ingyenesek:
    'gpuz': (SOURCE_GITHUB, 'GPU-Z'),
    'zentimings': (SOURCE_GITHUB, 'ZenTimings'),
    # 2026-12-05 (explicit user decision): a TeamViewer helyett. Nyílt forrású (AGPL), a hivatalos
    # 1.5.3-as aláírt `rustdesk-1.5.3-x86_64.exe` (SHA256 523ba0ef…ed249) egymagában a zipben.
    'rustdesk': (SOURCE_GITHUB, 'RustDesk'),
    # 2026-12-21 (explicit user decision): NirSoft BlueScreenView 1.55 x64, a hivatalos
    # `bluescreenview-x64.zip` VÁLTOZATLANUL (a licence csak így, ingyen és minden fájllal engedi a
    # terjesztést; az exe Nir Sofer aláírásával, SHA256 df57d4c9…5c821479 a zipre).
    'bluescreenview': (SOURCE_GITHUB, 'BlueScreenView'),
    # A Sergei-csomagokból, licenccel vagy nem bizonyítottan ingyenes kiadásban:
    'aida64': (SOURCE_DRIVE, 'AIDA64'),
    'hdsentinel': (SOURCE_DRIVE, 'HD Sentinel'),
    'treesize': (SOURCE_DRIVE, 'TreeSize'),
    'teracopy': (SOURCE_DRIVE, 'TeraCopy'),
    'totalcmd': (SOURCE_DRIVE, 'Total Commander'),
    'wlu': (SOURCE_DRIVE, 'Windows Login Unlocker'),
    'macrium': (SOURCE_DRIVE, 'Macrium Reflect'),
    'partitionwizard': (SOURCE_DRIVE, 'MiniTool Partition Wizard'),
    'occt': (SOURCE_DRIVE, 'OCCT'),
    # 2026-12-23 (explicit user decision): vissza a könyvtárba. 17.4.1.2, a régi stresstools.zip-ből
    # változatlanul. A példány DEMO, a teljes változat fizetős, és a csomagban nincs terjesztési
    # engedély, ezért Drive.
    'thaiphoon': (SOURCE_DRIVE, 'Thaiphoon Burner'),
}

# Program-kulcs (STRESS_TOOLS / BENCH_TOOLS / RAMTEST_TOOLS, ill. a belső segédek) -> csomag.
# Ahol a kettő azonos, nem kell ide írni.
KEY_PACKAGE = {
    'tm5': 'testmem5',
}

# A csomagok mérete MB-ban (mérve 2026-12-29), csak a kártya „első indításkor letöltődik (~x MB)” sorához.
# Új csomagnál ide is kell egy sor (a `test_home_tools_1229` szól, ha kimarad).
PACKAGE_MB = {
    'furmark': 17.4, 'prime95': 9.1, 'linpack': 8.9, 'hwinfo': 20.9, 'testmem5': 0.1, 'ycruncher': 48.2, 'hcimemtest': 0.1,
    'cpuz': 2.9, 'gpuz': 12.8, 'zentimings': 3.8, 'thaiphoon': 4.6, 'bluescreenview': 0.1, 'ismylcdok': 0.3, 'dismpp': 2.2,
    'rustdesk': 25.8, 'occt': 82, 'macrium': 52.8, 'partitionwizard': 46.7, 'aida64': 35, 'treesize': 32.2, 'hdsentinel': 30.8,
    'totalcmd': 16, 'teracopy': 7.2, 'wlu': 0.9,
}

# A letöltött csomagok gyökere. CSUPA ASCII (a TestMem5 ANSI fájl-API-kkal dolgozik, lásd
# GuiStressMixin._ascii_tool_copy), és MÁS, mint a régi `DriverVarázsló_Stress`: abban a
# régi zip `stresstools\` almappája van, amiből a fájlkeresők régi exéket is találnának.
CACHE_DIRNAME = 'DriverVarazslo_Programok'
LEGACY_CACHE_DIRNAME = 'DriverVarázsló_Stress'
MARKER_NAME = '.dv_csomag_kesz'


def package_for(key):
    """Egy program-kulcs csomagja, vagy None, ha ismeretlen."""
    pkg = KEY_PACKAGE.get(key, key)
    return pkg if pkg in PACKAGES else None


def packages_for(keys):
    """A kulcsokhoz kellő csomagok, sorrendtartóan, ismétlés nélkül. Ismeretlen kulcsnál
    WARNING (egy elgépelt kulcs különben némán semmit nem töltene le)."""
    out = []
    for k in keys or []:
        pkg = package_for(k)
        if not pkg:
            logging.warning(f"[TOOLLIB] Ismeretlen program-kulcs, nincs hozzá csomag: {k!r}")
        elif pkg not in out:
            out.append(pkg)
    return out


def package_source(pkg):
    return PACKAGES[pkg][0]


def zip_name(pkg):
    return f'{pkg}.zip'


def cache_root(temp_dir=None):
    """A letöltött csomagok gyökere. WinPE-ben a %TEMP% az X: RAM-diskre mutat - ott a
    valódi C: meghajtóra tesszük (ugyanaz a szabály, mint a régi stresstools-nál)."""
    if temp_dir is None:
        if os.environ.get('SystemDrive', 'C:') == 'X:':
            temp_dir = r'C:\DV_Temp'
        else:
            temp_dir = tempfile.gettempdir()
    return os.path.join(temp_dir, CACHE_DIRNAME)


def package_dir(root, pkg):
    return os.path.join(root, PACKAGES[pkg][1])


def package_ready(root, pkg):
    """Kész-e a csomag: a jelző-fájl megvan, és ennek a zipnek a nevét tartalmazza (egy
    félbemaradt kicsomagolásnak nincs jelzője)."""
    try:
        with open(os.path.join(package_dir(root, pkg), MARKER_NAME), encoding='utf-8') as f:
            return f.read().strip() == zip_name(pkg)
    except OSError:
        return False


def mark_package_ready(root, pkg):
    with open(os.path.join(package_dir(root, pkg), MARKER_NAME), 'w', encoding='utf-8') as f:
        f.write(zip_name(pkg))


# SÉRÜLT PÉLDÁNY (2026-12-21, terep: Gigabyte Z690 AORUS MASTER, Build 463, explicit user
# decision: *„inditas vagy letoltes gombra ellenorizze a program h megvan e a cucc nem e serult
# … es ha serult telepitse ujra … automatikusan”*). A gép a tömeges stresszteszt közben
# lefagyott, kényszerből kikapcsolták; utána a Linpack és a HWiNFO minden indítása `[WinError
# 1392] A fájl vagy a könyvtár sérült vagy nem olvasható`-val bukott. A "kész" jelző túlélte a
# leállást, a fájlok tartalma nem: a letöltő 0,00 mp alatt "kész"-t mondott, a telepítés a sérült
# fájlokat másolta a Program Files alá, és "✅ telepítve"-t írt. Ezért a kicsomagoláskor a ZIP
# saját adataiból (méret + CRC32 = az EREDETI tartalom) ellenőrző lista készül, és minden
# használat előtt végigolvassuk a fájlokat. A lista a telepítéskor a programmal együtt a
# Program Files alá is átmegy, így a telepített példány is ellenőrizhető.
MANIFEST_NAME = '.dv_csomag_lista.json'
# Futtatható kód: ezt a program soha nem írja át, a tartalmát MINDIG összevetjük (akkor is, ha
# a kemény leállás az időbélyegét is elrontotta).
CODE_EXTS = ('.exe', '.dll', '.sys', '.ocx', '.cpl', '.drv', '.com')
# Beállítás-jellegű fájlok: a program (vagy a mi automatizálásunk, pl. a HWiNFO64.INI) maga
# írja át vagy törli, ezért a hiányuk nem sérülés. A tartalmuk csak akkor számít, ha az
# időbélyegük a kicsomagoláskori (vagyis senki nem írta át őket, mégis mást tartalmaznak).
SETTINGS_EXTS = ('.ini', '.cfg', '.conf', '.txt', '.log', '.xml', '.json')
# Ide kerül egy nem törölhető régi/sérült csomag-mappa: a gyökéren KÍVÜL, mert a fájlkeresők
# (`_find_stress_tool_exes`) a teljes gyökeret bejárják, és ott a régi exét is megtalálnák.
DAMAGED_DIRNAME = CACHE_DIRNAME + '_serult'
_READ_CHUNK = 1 << 20


def file_crc(path):
    """A fájl CRC32-je, végigolvasva (egy sérült fájl itt `OSError`-t dob, pl. WinError 1392)."""
    crc = 0
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(_READ_CHUNK)
            if not chunk:
                return crc
            crc = zlib.crc32(chunk, crc)


def file_unreadable(path):
    """'' ha a fájl végig olvasható, különben a hiba szövege. Ellenőrző lista nélküli
    példányhoz (gyártói telepítés, régebbi build másolata): ennél többet nem tudunk róla."""
    try:
        file_crc(path)
        return ''
    except OSError as e:
        return f'olvashatatlan: {os.path.basename(path)} ({e})'


def write_manifest(base, entries):
    """Ellenőrző lista a kicsomagolt mappába. `entries`: {relatív út: (méret, CRC32)} a ZIP
    saját adataiból, a kicsomagolt fájl időbélyegével kiegészítve."""
    files = {rel: [size, crc, os.stat(os.path.join(base, rel)).st_mtime_ns]
             for rel, (size, crc) in entries.items()}
    with open(os.path.join(base, MANIFEST_NAME), 'w', encoding='utf-8') as f:
        json.dump({'v': 1, 'files': files}, f, ensure_ascii=False)


def check_dir(base):
    """A mappa összevetése a benne lévő ellenőrző listával. None: nincs lista (régebbi build
    töltötte le / gyártói telepítés), különben a talált hibák listája (üres = ép).
    A lista minden fájlját végigolvassuk; a tartalmat akkor vetjük össze, ha futtatható kód,
    vagy ha az időbélyege a kicsomagoláskori (egy beállítást a program legálisan átírhat)."""
    manifest = os.path.join(base, MANIFEST_NAME)
    if not os.path.exists(manifest):
        return None
    try:
        with open(manifest, encoding='utf-8') as f:
            files = json.load(f)['files']
        items = [(rel, int(size), int(crc), int(mtime)) for rel, (size, crc, mtime) in files.items()]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        return [f'az ellenőrző lista olvashatatlan ({e})']
    problems = []
    for rel, size, crc, mtime in items:
        path = os.path.join(base, rel)
        low = rel.lower()
        try:
            st = os.stat(path)
        except FileNotFoundError:
            if not low.endswith(SETTINGS_EXTS):
                problems.append(f'hiányzik: {rel}')
            continue
        except OSError as e:
            problems.append(f'olvashatatlan: {rel} ({e})')
            continue
        try:
            got = file_crc(path)
        except OSError as e:
            problems.append(f'olvashatatlan: {rel} ({e})')
            continue
        if (low.endswith(CODE_EXTS) or st.st_mtime_ns == mtime) and (st.st_size != size or got != crc):
            problems.append(f'eltér a letöltöttől: {rel}')
    return problems


def summarize(problems, limit=3):
    more = len(problems) - limit
    return '; '.join(problems[:limit]) + (f' (+{more} további)' if more > 0 else '')


def package_intact(root, pkg, log=True):
    """Ép-e a letöltött csomag: kész-jelző + ellenőrző lista + minden fájl végigolvasva és
    összevetve. Visszatér (ép-e, ok). A lista nélküli (régebbi build által letöltött) csomag
    NEM ép: nem tudjuk ellenőrizni, ezért egyszer újra letöltjük."""
    if not package_ready(root, pkg):
        return False, 'nincs letöltve'
    t0 = time.monotonic()
    problems = check_dir(package_dir(root, pkg))
    if problems is None:
        if log:
            logging.warning(f"[TOOLLIB] {pkg}: a letöltött példánynak nincs ellenőrző listája (régebbi "
                            f"build töltötte le) - újra letöltjük, hogy ellenőrizhető legyen.")
        return False, 'régebbi letöltés, ellenőrző lista nélkül'
    if problems:
        reason = summarize(problems)
        if log:
            logging.warning(f"[TOOLLIB] {pkg}: a letöltött példány SÉRÜLT ({len(problems)} hiba): {reason} "
                            f"- újra letöltjük.")
        return False, reason
    if log:
        logging.debug(f"[TOOLLIB] {pkg}: a letöltött példány ép ({time.monotonic() - t0:.2f} mp).")
    return True, ''


def sweep_damaged(root):
    """A korábban félretett (nem törölhető) csomag-mappák újbóli törlési kísérlete."""
    aside_root = os.path.join(os.path.dirname(root), DAMAGED_DIRNAME)
    if not os.path.isdir(aside_root):
        return
    logging.info(f"[TOOLLIB] A félretett sérült csomag-mappák törlése: {aside_root}")
    errors = []
    shutil.rmtree(aside_root, onexc=lambda fn, p, e: errors.append(f'{p}: {e}'))
    if errors:
        logging.warning(f"[TOOLLIB] A félretett sérült csomag-mappák egy része most sem törölhető "
                        f"({len(errors)} hiba): {errors[:3]}")
    else:
        logging.info(f"[TOOLLIB] A félretett sérült csomag-mappák törölve: {aside_root}")


def discard_dir(path):
    """Egy régi/sérült csomag-mappa eltávolítása az új kicsomagolás előtt. Ha nem törölhető
    teljesen, a gyökéren kívülre tesszük (`DAMAGED_DIRNAME`); ha az sem megy, kivétel, érthető
    szöveggel (ilyenkor a fájlrendszer hibás)."""
    if not os.path.exists(path):
        return
    logging.info(f"[TOOLLIB] Régi/félbemaradt/sérült csomag-mappa törlése: {path}")
    errors = []
    shutil.rmtree(path, onexc=lambda fn, p, e: errors.append(f'{p}: {e}'))
    if not os.path.exists(path):
        return
    logging.warning(f"[TOOLLIB] A régi csomag-mappa nem törölhető teljesen ({len(errors)} hiba): "
                    f"{errors[:3]} - félretesszük.")
    aside_root = os.path.join(os.path.dirname(os.path.dirname(path)), DAMAGED_DIRNAME)
    aside = os.path.join(aside_root, f"{os.path.basename(path)}-{time.strftime('%Y%m%d-%H%M%S')}")
    n = 1
    while os.path.exists(aside + (f'-{n}' if n > 1 else '')):
        n += 1
    aside += f'-{n}' if n > 1 else ''
    try:
        os.makedirs(aside_root, exist_ok=True)
        os.rename(path, aside)
    except OSError as e:
        raise OSError(f"a régi, sérült csomag-mappa se nem törölhető, se nem nevezhető át ({path}: {e}) "
                      f"- a lemez fájlrendszere hibás lehet: futtasd a 'chkdsk C: /f' parancsot, "
                      f"és indítsd újra a gépet") from e
    logging.warning(f"[TOOLLIB] A sérült csomag-mappa félretéve: {aside} (a következő letöltéskor "
                    f"újra megpróbáljuk törölni).")


def github_url(pkg):
    return GITHUB_BASE_URL + zip_name(pkg)


def drive_url(file_id):
    return DRIVE_DOWNLOAD_URL.format(id=file_id)


# A JELSZÓ MEGJEGYZÉSE (2026-10-30, explicit user decision): a jelszót csak akkor kérjük,
# amikor egy licences programot tényleg le kell tölteni, és a GÉP jegyezze meg - de NE a
# `C:\DriverVarazslo` mappában (*"ne a c:/drivervarazsloba rakja ... mert az ugy nem jo"*).
# Ezért a Windows Hitelesítőadat-kezelőjébe kerül (Credential Manager, általános
# hitelesítő adat, LOCAL_MACHINE megőrzéssel): a Windows maga titkosítja, a felhasználói
# fiókhoz kötve, és a programmappa törlése/másolása nem viszi. Az exébe SOHA nem kerül.
# Jelszó nélkül nem lehet: a végpont címe a nyilvános exében benne van.
CRED_TARGET = 'DriverVarazslo/Szervizprogramok'
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168


def _cred_api():
    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [('Flags', wintypes.DWORD), ('Type', wintypes.DWORD),
                    ('TargetName', wintypes.LPWSTR), ('Comment', wintypes.LPWSTR),
                    ('LastWritten', wintypes.FILETIME), ('CredentialBlobSize', wintypes.DWORD),
                    ('CredentialBlob', ctypes.POINTER(ctypes.c_char)), ('Persist', wintypes.DWORD),
                    ('AttributeCount', wintypes.DWORD), ('Attributes', ctypes.c_void_p),
                    ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR)]
    adv = ctypes.WinDLL('advapi32', use_last_error=True)
    adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
    adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
    adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    adv.CredFree.argtypes = [ctypes.c_void_p]
    return ctypes, CREDENTIAL, adv


def load_password():
    """A megjegyzett jelszó, vagy '' (nincs elmentve; olvasási hibánál WARNING is)."""
    try:
        ctypes, CREDENTIAL, adv = _cred_api()
        pcred = ctypes.POINTER(CREDENTIAL)()
        if not adv.CredReadW(CRED_TARGET, _CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
            err = ctypes.get_last_error()
            if err != _ERROR_NOT_FOUND:
                logging.warning(f"[TOOLLIB] A megjegyzett jelszó nem olvasható (CredReadW hiba {err}) - újra be kell írni.")
            return ''
        try:
            c = pcred.contents
            return ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode('utf-8')
        finally:
            adv.CredFree(pcred)
    except Exception as e:
        logging.warning(f"[TOOLLIB] A megjegyzett jelszó nem olvasható: {e} - újra be kell írni.")
        return ''


def save_password(password):
    try:
        ctypes, CREDENTIAL, adv = _cred_api()
        data = password.encode('utf-8')
        buf = ctypes.create_string_buffer(data, len(data))
        cred = CREDENTIAL()
        cred.Type = _CRED_TYPE_GENERIC
        cred.TargetName = CRED_TARGET
        cred.Comment = 'DriverVarazslo - a Szervizprogramok konyvtaranak Drive-jelszava'
        cred.CredentialBlobSize = len(data)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
        cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = 'DriverVarazslo'
        if not adv.CredWriteW(ctypes.byref(cred), 0):
            raise OSError(f"CredWriteW hiba {ctypes.get_last_error()}")
        logging.info(f"[TOOLLIB] A Drive-jelszó megjegyezve a Windows Hitelesítőadat-kezelőjében ({CRED_TARGET}).")
    except Exception as e:
        logging.warning(f"[TOOLLIB] A jelszó megjegyzése nem sikerült: {e}")


def forget_password():
    """True, ha nincs (már) elmentett jelszó."""
    try:
        ctypes, _CREDENTIAL, adv = _cred_api()
        logging.info(f"[TOOLLIB] A megjegyzett Drive-jelszó törlése ({CRED_TARGET}).")
        if not adv.CredDeleteW(CRED_TARGET, _CRED_TYPE_GENERIC, 0):
            err = ctypes.get_last_error()
            if err != _ERROR_NOT_FOUND:
                logging.warning(f"[TOOLLIB] A megjegyzett jelszó nem törölhető (CredDeleteW hiba {err}).")
                return False
        return True
    except Exception as e:
        logging.warning(f"[TOOLLIB] A megjegyzett jelszó nem törölhető: {e}")
        return False


# DARABOLT LETÖLTÉS A SZKRIPTEN ÁT (2026-11-10): a Google a `hdsentinel.zip`-et megjelölte
# ("Ez a fájl gyanúsnak tűnik. Csak a tulajdonos láthatja.") - megjelölt fájl nem osztható
# meg, a nyilvános letöltés 404. A szkript viszont a tulajdonos nevében fut: a `toolchunk`
# akció jelszó után darabonként, base64-ben adja le, megosztás nélkül. 4 MB/darab: a válasz
# így ~5,4 MB, messze az Apps Script ~50 MB-os korlátja alatt.
DRIVE_CHUNK_BYTES = 4 * 1024 * 1024
# Felső korlát a darabszámra (egy hibás szerver-válasz ne pörgessen végtelen ciklust).
DRIVE_MAX_CHUNKS = 500


def drive_download_chunks(post, password, pkg, dest, progress_cb=None):
    """A csomag letöltése a szkripten át, darabokban, a `dest` fájlba. Hibánál kivételt
    dob (a hívó törli a csonkot). A verdikt a méret: a leírt bájtok = a szerver `size`-a."""
    import base64
    name = zip_name(pkg)
    logging.info(f"[TOOLLIB] Darabolt letöltés a szkripten át: {name} ({DRIVE_CHUNK_BYTES // 1048576} MB-os darabok)")
    done, size = 0, None
    with open(dest, 'wb') as f:
        for _ in range(DRIVE_MAX_CHUNKS):
            resp, err = post({'action': 'toolchunk', 'pw': password, 'name': name,
                              'offset': done, 'length': DRIVE_CHUNK_BYTES})
            if err:
                raise Exception(f"darabolt letöltés: {err}")
            data = (resp or {}).get('data')
            if not data or not (resp or {}).get('size'):
                raise Exception("darabolt letöltés: a szerver nem adott adatot (az Apps Script "
                                "még nem ismeri a `toolchunk` akciót? - új verziót kell telepíteni)")
            size = int(resp['size'])
            chunk = base64.b64decode(data)
            f.write(chunk)
            done += len(chunk)
            if progress_cb:
                progress_cb(done, size)
            if done >= size:
                break
    if done != size:
        raise Exception(f"darabolt letöltés: csonka ({done} bájt a(z) {size}-ból)")
    logging.info(f"[TOOLLIB] Darabolt letöltés kész: {name}, {done} bájt.")


def drive_file_id(post, password, pkg):
    """A Drive-fájl azonosítója az Apps Scripttől. `post(payload) -> (dict, hiba)` (a
    `logupload_core._post` a végponttal). Visszatérés: (azonosító, hiba-szöveg)."""
    if not password:
        return None, 'a licences programokhoz meg kell adni a Drive-jelszót'
    resp, err = post({'action': 'toolfile', 'pw': password, 'name': zip_name(pkg)})
    if err:
        return None, err
    fid = (resp or {}).get('id')
    if not fid:
        return None, f"a szerver nem adott fájl-azonosítót ({zip_name(pkg)} nincs a Drive '{DRIVE_FOLDER}' mappájában?)"
    return fid, ''
