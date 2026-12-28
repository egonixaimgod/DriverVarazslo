"""Driver-mentés, -visszaállítás, Windows-alapdriverek kinyerése telepítő-lemezképből,
visszaállítási pont - KÖZÖS mag (GUI + CLI).

2026-11-04-én ÚJRAÍRVA (explicit user decision: *„ez az egész driver mentés visszaállítás
rész … modernizáld … mindent amit le tudsz menteni tudd is visszaállítani”*). A régi
változat három külön mentés-formátumot írt, a visszaállítás egy része élő gépen a Windows
saját drivereit is `pnputil`-lal próbálta felrakni, és egy megszakított DISM-nél holtpontra
futhatott (`_stream_cmd`). A régi formátumokat a visszaállítás továbbra is felismeri.

A MENTÉS FORMÁTUMA (v1):
    DriverVarázsló_Mentés_<ÉÉÉÉ-HH-NN_óó-pp>_<fajta>\\
        mentes.json              gépi leírás (fajta, forrás, darabszámok)
        INFO.txt                 emberi leírás + a kézi visszaállítás parancsai
        ThirdParty\\<csomag>\\    `dism /export-driver` kimenete (csomagonként egy mappa)
        Windows\\FileRepository\\ a Windows SAJÁT driver-csomagjai (a third-partyk nélkül)
        Windows\\INF\\            a Windows saját INF-jei (`oemNN.inf` nélkül)

MI A „THIRD-PARTY” ÉS MI A „WINDOWS” RÉSZ: a Windows minden utólag felrakott csomagot
`%WinDir%\\INF\\oemNN.inf` néven is eltárol, és ennek a tartalma BÁJTRA azonos a
DriverStore-mappájában lévő INF-fel (mérve 2026-11-04, fejlesztői gép: 58/58 egyezés, a
`SetupGetInfDriverStoreLocationW` eredményével összevetve 0 eltérés). Ami a
`FileRepository`-ban így egy oemNN.inf-hez köthető, az third-party, a többi a Windowsé
(`third_party_store_folders`). Ez fájlolvasás, offline lemezen is működik.

Minden hosszú folyamat `log(msg)` callbackkal ír (GUI: task_progress, CLI: konzol), és
opcionális `check_cancel()` callbackkel szakítható meg.
"""

# === AUTO-IMPORTS ===
import hashlib
import json
import os
import re
import subprocess
import time
import logging
import shutil
from datetime import datetime
from app import bcd_core
from app import common
from app import win32
from app.common import _app_data_dir, file_version
from app.tempclean_core import _long_path
# === /AUTO-IMPORTS ===


class RestoreCancelled(Exception):
    """A felhasználó megszakította a folyamatot (Mégse gomb)."""


# A mentés fajtái: kulcs -> (mappanév-utótag, emberi név).
BACKUP_MODES = {
    'thirdparty': ('ThirdParty', 'third-party driverek'),
    'windows': ('Windows', 'a Windows saját driverei'),
    'all': ('Teljes', 'teljes mentés (third-party + a Windows saját driverei)'),
}
# A Driverek nézet „Kijelöltek mentése” gombja (2026-11-25): nem a Mentés nézet választható
# fajtája (ezért nincs a BACKUP_MODES-ban), de a leírás és a felismerés ugyanígy nevezi meg.
MODE_LABELS = dict(BACKUP_MODES, selected=('Kijeloltek', 'kijelölt third-party driverek (Driverek kezelése nézet)'))
MANIFEST_NAME = 'mentes.json'
INFO_NAME = 'INFO.txt'
TP_DIR = 'ThirdParty'
WIN_DIR = 'Windows'
# A Windows-rész felismert elrendezései (FileRepository-mappa, INF-mappa), a mostanival
# kezdve: a régi teljes export (`_Windows_Inbox_*`) és a régi WIM-kinyerés (`FileRepository`).
_WIN_LAYOUTS = ((os.path.join(WIN_DIR, 'FileRepository'), os.path.join(WIN_DIR, 'INF')),
                ('_Windows_Inbox_Drivers', '_Windows_Inbox_INF'),
                ('FileRepository', 'INF'))
# A kézi törlés automatikus mentései (Driverek kezelése nézet, 2026-11-04). Az 1 kattintásos
# fix mentése a `driver_backup` (wu_core._driver_backup_dir), az előzőt a fix a
# `driver_backup_elozo` alá teszi (lásd lent) - a kézi törlésé ezért külön mappa.
MANUAL_BACKUP_DIRNAME = 'driver_backup_kezi'
FIX_BACKUP_DIRNAME = 'driver_backup'
MANUAL_BACKUP_KEEP = 5
# A fix ELŐZŐ mentései (2026-11-29, a fejlesztő gépe, Build 442): a félbemaradt első lánc
# után indított második fix felülírta a `driver_backup`-ot, és ezzel elveszett a gép eredeti
# (ASRock Realtek + Adrenalin) csomagjainak egyetlen mentése - a második mentésben már csak
# az első fix által feltett WU/katalógus-csomagok voltak. Most az előző mentés ide kerül át,
# és a legfrissebb `FIX_BACKUP_PREV_KEEP` marad (egy mentés 1-2,5 GB).
FIX_BACKUP_PREV_DIRNAME = 'driver_backup_elozo'
FIX_BACKUP_PREV_KEEP = 3
# A mentés-mappa bejárásának korlátja: ha valaki egy teljes meghajtót választ ki, ne
# járjuk be percekig - mondjuk ki, hogy pontosabban kell választani.
INSPECT_MAX_DEPTH = 4
INSPECT_MAX_DIRS = 5000
# Ilyen mélyen keresünk mentéseket egy gyűjtőmappa alatt (`E:\\` -> `Mentesek` -> egy mentés).
FIND_BACKUPS_DEPTH = 3
# Ennyi szabad helyet hagyunk a mentés UTÁN is a célmeghajtón.
FREE_SPACE_MARGIN = 512 * 1024 * 1024
_OEM_INF_RE = re.compile(r'^oem\d+\.inf$', re.IGNORECASE)
_STORE_INF_RE = re.compile(r'^(.+?\.inf)_', re.IGNORECASE)
_PROGRESS_RE = re.compile(r'^\[?[=\s]*(\d{1,3}(?:[.,]\d+)?)\s*%')
# Haladás-számlálók a napló-sorokból (lásd `progress_count`).
_COUNT_START_RE = re.compile(r'^\s*[^\w\s\[]+\s+\[?(\d+)/(\d+)\b')
_COUNT_DONE_RE = re.compile(r'^\s*(?:(\d+)/(\d+)\s|(?:Installing|Exporting)\s+(\d+)\s+of\s+(\d+)\b)')
# Visszaállítási pont: a parancsok és az időkorlátjuk (terepen mérve: 22 mp a létrehozás, HP 830 G8).
RP_ENABLE_PS = ('try { Enable-ComputerRestore -Drive "$($env:SystemDrive)\\" -ErrorAction Stop; '
                'Write-Output "RPOK" } catch { Write-Output ("RPFAIL: " + $_.Exception.Message) }')
RP_CREATE_PS = ('try { Checkpoint-Computer -Description "%s" -RestorePointType "MODIFY_SETTINGS" '
                '-ErrorAction Stop; Write-Output "RPOK" } catch { Write-Output ("RPFAIL: " + $_.Exception.Message) }')
RP_ENABLE_TIMEOUT = 120
RP_CREATE_TIMEOUT = 600
# Offline visszaállítás után, a javított Windows első bejelentkezésekor (`_write_rescan_script`).
RESCAN_BAT = '''@echo off
rem DriverVarazslo: egyszeri eszkoz-ujraszkenneles a driver-visszaallitas utan.
set "LOGFILE=%PUBLIC%\\driver_startup_log.txt"
fltmc >nul 2>&1
if not errorlevel 1 goto admin
echo [%DATE% %TIME%] Rendszergazdai engedely kerese... >> "%LOGFILE%"
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
exit /b
:admin
echo [%DATE% %TIME%] Eszkozok ujraszkennelese... >> "%LOGFILE%"
pnputil /scan-devices >> "%LOGFILE%" 2>&1
echo [%DATE% %TIME%] Kesz, kod: %ERRORLEVEL% >> "%LOGFILE%"
(goto) 2>nul & del "%~f0"
'''
# Az egy magra épülő Windows-kiadások (`kernel_build`): ezek saját driver-fájljai közösek.
KERNEL_FAMILIES = {19041: 'Windows 10 · 2004–22H2', 22000: 'Windows 11 · 21H2',
                   22621: 'Windows 11 · 22H2–23H2', 26100: 'Windows 11 · 24H2–25H2'}
# A nem teljes mentés állapotai a `mentes.json`-ban -> amit a visszaállításkor kiírunk.
STATE_WARNINGS = {
    'folyamatban': 'FÉLBEMARADT MENTÉS: a program vagy a gép leállt mentés közben, nem minden driver van benne.',
    'megszakitva': 'FÉLBEMARADT MENTÉS: a mentést megszakították, nem minden driver van benne.',
    'hianyos': 'HIÁNYOS MENTÉS: néhány csomag mentése nem sikerült.'}


# ----------------------------------------------------------------------------- utak
def target_root(path):
    """Egy offline cél gyökere (`D:\\`), akár a lemezt, akár a Windows-mappát adták meg."""
    p = os.path.normpath(path or '')
    if os.path.basename(p).lower() == 'windows':
        p = os.path.dirname(p)
    return p if p.endswith('\\') else p + '\\'


def windows_dir(target_os_path=None):
    """A mentés/visszaállítás Windows-mappája: offline célnál `<cél>\\Windows`, különben a futóé."""
    if target_os_path:
        return os.path.join(target_root(target_os_path), 'Windows')
    return os.environ.get('SystemRoot') or r'C:\Windows'


def _store_dir(win_dir):
    return os.path.join(win_dir, 'System32', 'DriverStore', 'FileRepository')


def _sha1(path):
    h = hashlib.sha1()
    with open(_long_path(path), 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(_long_path(path)):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _mb(n):
    return round(n / (1024 * 1024), 1)


def describe_source(target_os_path=None):
    """Emberi szöveg: honnan ment a program."""
    if target_os_path:
        return f'OFFLINE: a(z) {target_root(target_os_path)} meghajtón lévő Windows'
    return f'ez a gép ({os.environ.get("SystemDrive", "C:")}\\, a most futó Windows)'


def kernel_build(win_dir):
    """Egy Windows magjának build-száma (`19041`) a `ntoskrnl.exe` verziójából, vagy None.

    EZ NEM A `winver` SZÁMA: az egy magra épülő kiadások közösek (mérve 2026-12-28: egy 22H2-es
    gép, `CurrentBuild` = 19045, a magja 19041). A mentés és a cél összevetéséhez pont ez kell: az
    egy magra épülő kiadások saját driver-fájljai ugyanazok."""
    ver = file_version(os.path.join(win_dir, 'System32', 'ntoskrnl.exe'))
    try:
        return int((ver or '').split('.')[2])
    except (IndexError, ValueError):
        return None


def windows_label(build):
    """A mag build-számából olvasható név; ismeretlen magnál a szám, None-ra ''."""
    if not build:
        return ''
    if build in KERNEL_FAMILIES:
        return KERNEL_FAMILIES[build]
    return f'Windows {11 if build >= 22000 else 10} · build {build}' if build >= 10240 else f'Windows · build {build}'


def describe_windows(root):
    """`Windows 10 · 2004–22H2` egy offline cél kerneléből, vagy '' (nem olvasható)."""
    return windows_label(kernel_build(os.path.join(root, 'Windows')))


def in_winpe():
    return os.environ.get('SystemDrive', 'C:').upper() == 'X:'


def resolve_offline_root(path):
    """A kiválasztott mappából a Windows-lemez gyökere. Ha valaki a lemezen belül egy almappát
    választ (`D:\\Users`), a meghajtó gyökere számít, feltéve, hogy ott van a Windows (a futó
    rendszer meghajtójára nem lépünk át)."""
    root = target_root(path)
    drive = os.path.splitdrive(root)[0]
    if (drive and drive.upper() != os.environ.get('SystemDrive', 'C:').upper()
            and not os.path.isdir(os.path.join(root, 'Windows'))
            and os.path.isdir(os.path.join(drive + '\\', 'Windows'))):
        return drive + '\\'
    return root


def offline_target_problem(root):
    """Miért NEM lehet ez egy offline (nem futó) Windows? None = mehet. A visszaállítás
    célja, a mentés forrása és a Driverek nézet „Másik Windows” választója is ezt kérdezi."""
    if not os.path.isdir(root):
        return (f'A(z) {root} nem olvasható: nincs ilyen meghajtó, vagy BitLockerrel zárolt. '
                f'Zárolt lemeznél előbb oldd fel (BitLocker-kulccsal).')
    # A futó rendszer meghajtója: élő Windowsnál a C:, WinPE alatt az X: (maga a WinPE).
    sysdrv = os.environ.get('SystemDrive', 'C:')
    if os.path.normcase(root) == os.path.normcase(sysdrv + '\\'):
        if in_winpe():
            return 'Ez maga a WinPE (X:), nem a javítandó gép. A nem induló Windows meghajtóját válaszd ki.'
        return ('Ez a most futó Windows meghajtója - ehhez az „Ez a gép” / „Erre a gépre” választás való '
                '(egy futó Windowsba a DISM offline módja nem tud írni).')
    if not os.path.isfile(os.path.join(root, 'Windows', 'System32', 'config', 'SYSTEM')):
        return (f'A(z) {root} meghajtón nincs Windows (hiányzik a '
                f'Windows\\System32\\config\\SYSTEM). Annak a Windowsnak a meghajtóját válaszd ki.')
    return None


# ------------------------------------------------- third-party vs. a Windows saját része
def third_party_store_folders(win_dir):
    """{oemNN.inf: a DriverStore-mappa neve} kisbetűvel, vagy None (nem olvasható).

    Az `oemNN.inf` a csomag INF-jének bájtra azonos másolata (mérve, lásd a modul leírását),
    ezért a hash dönt. Előbb a méret szűr, hogy ne kelljen a ~700 Windows-INF mindegyikét
    végigolvasni. Ha több mappának is ugyanaz az INF-je, mindegyik third-party: sorban párba
    állítjuk őket, a fölös mappa kulcsa `oemNN.inf#2` (különben a Windows részének látszana)."""
    inf_dir = os.path.join(win_dir, 'INF')
    repo = _store_dir(win_dir)
    try:
        oem_files = [os.path.join(inf_dir, n) for n in sorted(os.listdir(inf_dir)) if _OEM_INF_RE.match(n)]
        folders = sorted(os.listdir(_long_path(repo)))
    except OSError as e:
        logging.warning(f"[BACKUP] A driver-tár nem olvasható ({repo}): {e}")
        return None
    by_size = {}
    for p in oem_files:
        try:
            by_size.setdefault(os.path.getsize(p), []).append(p)
        except OSError as e:
            logging.warning(f"[BACKUP] {p} nem olvasható: {e}")
    hashes = {}
    groups = {}           # INF-hash -> ([oemNN.inf], [mappa])
    for name in folders:
        m = _STORE_INF_RE.match(name)
        if not m:
            continue
        inf = os.path.join(repo, name, m.group(1))
        try:
            cands = by_size.get(os.path.getsize(_long_path(inf)))
            if not cands:
                continue
            h = _sha1(inf)
        except OSError:
            continue
        for p in cands:
            if p not in hashes:
                try:
                    hashes[p] = _sha1(p)
                except OSError as e:
                    hashes[p] = None
                    logging.warning(f"[BACKUP] {p} nem olvasható: {e}")
        oems = [os.path.basename(p).lower() for p in cands if hashes[p] == h]
        if oems:
            groups.setdefault(h, (oems, []))[1].append(name.lower())
    out = {}
    for oems, dirs in groups.values():
        for i, oem in enumerate(oems):
            out[oem] = dirs[min(i, len(dirs) - 1)]
        for i, extra in enumerate(dirs[len(oems):], 2):
            out[f'{oems[-1]}#{i}'] = extra
    missing = sorted(os.path.basename(p).lower() for p in oem_files if os.path.basename(p).lower() not in out)
    logging.info(f"[BACKUP] {repo}: {len(folders)} csomag-mappa, ebből {len(set(out.values()))} "
                 f"third-party ({len(out)} oemNN.inf). Mappa nélküli oemNN.inf: {missing[:10] or 'nincs'}.")
    return out


def published_infs(win_dir):
    """{INF-tartalom SHA1-e: oemNN.inf} - mi van MOST fent egy Windows driver-tárában. Ebből
    olvassuk vissza a visszaállítást, és ebből tudja a felület, mi hiányzik. None = nem olvasható."""
    inf_dir = os.path.join(win_dir, 'INF')
    try:
        names = [n for n in os.listdir(inf_dir) if _OEM_INF_RE.match(n)]
    except OSError as e:
        logging.warning(f"[RESTORE] {inf_dir} nem olvasható: {e}")
        return None
    out = {}
    for n in names:
        try:
            out[_sha1(os.path.join(inf_dir, n))] = n.lower()
        except OSError as e:
            logging.warning(f"[RESTORE] {n} nem olvasható: {e}")
    return out


def _main_infs(pkg):
    """A csomag saját INF-jei. Egy DriverStore-nevű mappában (`x.inf_amd64_…`) CSAK az `x.inf`: a
    többi a csomag része, a Windows sem tette fel külön. Más mappában (gyártói letöltés) mind."""
    if len(pkg['infs']) > 1 and os.path.basename(pkg['dir']).lower().startswith(pkg['inf'].lower() + '_'):
        return [pkg['inf']]
    return pkg['infs']


def published_names(pkg, published):
    """Milyen `oemNN.inf` néven van fent ez a mentett csomag? [] = nincs fent."""
    out = []
    for f in _main_infs(pkg):
        try:
            name = published.get(_sha1(os.path.join(pkg['dir'], f)))
        except OSError as e:
            logging.warning(f"[RESTORE] {pkg['dir']}\\{f} nem olvasható: {e}")
            continue
        if name:
            out.append(name)
    return out


def store_overview(target_os_path=None):
    """A mentés-fajták mérete a felületnek: {'thirdparty': {count, mb}, 'windows': {...}},
    vagy None, ha a driver-tár nem olvasható."""
    win = windows_dir(target_os_path)
    tp = third_party_store_folders(win)
    if tp is None:
        return None
    tp_set = set(tp.values())
    out = {'thirdparty': {'count': 0, 'bytes': 0}, 'windows': {'count': 0, 'bytes': 0}}
    repo = _store_dir(win)
    for name in os.listdir(_long_path(repo)):
        key = 'thirdparty' if name.lower() in tp_set else 'windows'
        out[key]['count'] += 1
        out[key]['bytes'] += dir_size(os.path.join(repo, name))
    for v in out.values():
        v['mb'] = _mb(v.pop('bytes'))
    return out


# ----------------------------------------------------------------------- folyamatok
def export_drivers_cmd(target_os_path, folder):
    """A `dism /export-driver` parancs (élő vagy offline cél). `/English`: a kimenetből
    a haladást olvassuk (CLAUDE.md 8.)."""
    image = f'/Image:{target_root(target_os_path)}' if target_os_path else '/Online'
    return ['dism', '/English', image, '/Export-Driver', f'/Destination:{folder}']


def _stream_cmd(cmd, on_line, check_cancel, si, nw, kill_on_cancel=False):
    """Parancs futtatása soronkénti kimenet-továbbítással. Megszakításkor NEM lőjük ki a
    folyamatot (egy megszakadt DISM/pnputil sérült Windowst hagyhat), hanem megvárjuk. A
    `kill_on_cancel` csak olyan lépésé, ami a saját ideiglenes fájlunkba ír (ESD-átalakítás).

    A KIMENETET A MEGSZAKÍTÁS UTÁN IS KIOLVASSUK (2026-11-04): a régi változat a `break`
    után `wait()`-elt, a folyamat pedig egy megtelt csőbe írva örökre megállt (holtpont).
    `stdin=DEVNULL`: a stressz-teszt után az örökölt stdin érvénytelen (`WinError 6`, lásd
    GuiBaseMixin._run). Visszatérés: (returncode, cancelled); None kód = el sem indult."""
    logging.info(f"[CMD] Popen: {' '.join(str(c) for c in cmd)}")
    try:
        process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, startupinfo=si,
                                   creationflags=nw or 0, errors='replace')
    except OSError as e:
        logging.error(f"[CMD] {cmd[0]} nem indítható: {e}")
        on_line(f'❌ A(z) {cmd[0]} nem indítható: {e}')
        return None, False
    cancelled = False
    for line in process.stdout:
        if not cancelled and check_cancel and check_cancel():
            cancelled = True
            if kill_on_cancel:
                logging.info(f"[CMD] Megszakítva - {cmd[0]} leállítása (PID {process.pid}).")
                process.kill()
            else:
                on_line('⚠️ Megszakítás kérve - a futó lépést megvárjuk, hogy a Windows ne sérüljön...')
        stripped = line.strip()
        if stripped and not cancelled:
            on_line(stripped)
    process.wait()
    if common.spawn_failed(process):
        logging.error(f"[CMD] {cmd[0]} EL SEM INDULT (0xC0000142): a Windows nem tud új folyamatot indítani.")
        on_line('❌ A Windows most nem tud új folyamatot indítani - indítsd újra a gépet.')
    logging.info(f"[CMD] -> {process.returncode}{' (megszakítás kérve)' if cancelled else ''}")
    return process.returncode, cancelled


def progress_percent(line):
    """A DISM folyamatjelző sorából (`[====  42.0%  ]`) a százalék, vagy None."""
    m = _PROGRESS_RE.match(line or '')
    return float(m.group(1).replace(',', '.')) if m else None


def progress_count(line):
    """Egy napló-sorból (kész, összes), vagy None. Csak a sor ELEJÉN álló számláló az (egy dátum
    vagy útvonal nem). `🧩 [3/58] …` / `💾 3/58 …` = a 3. MOST INDUL, tehát 2 van kész; `50/663
    Windows-csomag másolva` és a DISM `Installing 3 of 58 - …` sora már a kész darab."""
    m = _COUNT_START_RE.match(line or '')
    if m:
        done, total = int(m.group(1)) - 1, int(m.group(2))
    else:
        m = _COUNT_DONE_RE.match(line or '')
        if not m:
            return None
        done, total = int(m.group(1) or m.group(3)), int(m.group(2) or m.group(4))
    return (done, total) if 0 <= done <= total and total else None


def _copy_windows_part(win_dir, folder, skip_folders, log, check_cancel):
    """A Windows saját driverei: a `FileRepository` csomag-mappái (a `skip_folders`, vagyis
    a third-partyk nélkül) + a nem-oem INF-ek -> `<folder>\\Windows\\...`.

    Fájlmásolás, nem DISM: a Windows saját csomagjait a DISM nem exportálja. Olvasni
    rendszergazdaként szabad, a `\\\\?\\` előtag a 260 karakteres korlát ellen kell.
    Visszatérés: (másolt csomagok, [sikertelen nevek])."""
    src_repo = _store_dir(win_dir)
    dst_repo = os.path.join(folder, WIN_DIR, 'FileRepository')
    names = sorted(n for n in os.listdir(_long_path(src_repo)) if n.lower() not in skip_folders)
    log(f'🧱 A Windows saját drivereinek másolása: {len(names)} csomag...')
    failed = []
    for i, name in enumerate(names, 1):
        if check_cancel and check_cancel():
            raise RestoreCancelled()
        try:
            shutil.copytree(_long_path(os.path.join(src_repo, name)),
                            _long_path(os.path.join(dst_repo, name)), dirs_exist_ok=True)
        except (OSError, shutil.Error) as e:
            failed.append(name)
            logging.warning(f"[BACKUP] {name} másolása sikertelen: {str(e)[:300]}")
        if i % 50 == 0 or i == len(names):
            log(f'   {i}/{len(names)} Windows-csomag másolva')
    src_inf = os.path.join(win_dir, 'INF')
    dst_inf = os.path.join(folder, WIN_DIR, 'INF')
    os.makedirs(dst_inf, exist_ok=True)
    for f in os.listdir(src_inf):
        if f.lower().endswith('.inf') and not _OEM_INF_RE.match(f):
            try:
                shutil.copy2(os.path.join(src_inf, f), os.path.join(dst_inf, f))
            except OSError as e:
                failed.append(f)
                logging.warning(f"[BACKUP] {f} másolása sikertelen: {e}")
    return len(names) - sum(1 for n in failed if n in names), failed


def _write_manifest(folder, mode, source, tp_count, win_count, extra='', state='kesz', build=None, problems=()):
    """A mentés leírása. `state`: 'folyamatban' (a mentés ELEJÉN íródik, hogy egy áramszünet után
    is látsszon, hogy félbemaradt), 'kesz', 'hianyos', 'megszakitva'. `build`: a forrás-Windows
    magja (`kernel_build`) - visszaállításkor ebből látszik, ha a cél más Windows."""
    created = datetime.now().strftime('%Y-%m-%d %H:%M')
    data = {'formatum': 1, 'fajta': mode, 'keszult': created, 'forras': source, 'allapot': state,
            'windows_mag': build, 'problemak': list(problems),
            'third_party_csomagok': tp_count, 'windows_csomagok': win_count, 'build': common.BUILD_NUMBER}
    try:
        with open(os.path.join(folder, MANIFEST_NAME), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        lines = ['DriverVarázsló - driver-mentés']
        if state != 'kesz':
            lines += [f'⚠️ {STATE_WARNINGS[state]}'] + [f'   {p}' for p in problems]
        lines += [
            f'Készült: {created} (Build {common.BUILD_NUMBER})',
            f'Forrás: {source}' + (f' - {windows_label(build)}' if build else ''),
            f'Tartalom: {MODE_LABELS[mode][1]}',
        ]
        if tp_count is not None:
            lines.append(f'   third-party csomagok: {tp_count} db  ->  {TP_DIR}\\')
        if win_count is not None:
            lines.append(f'   a Windows saját csomagjai: {win_count} db  ->  {WIN_DIR}\\')
        if extra:
            lines.append(extra)
        lines += [
            '',
            'VISSZAÁLLÍTÁS A PROGRAMMAL: Mentés és Visszaállítás -> Driverek visszaállítása ->',
            'válaszd ki EZT a mappát. Erre a gépre és egy nem induló Windowsra is megy, és',
            'kiválaszthatod, melyik drivereket rakja vissza.',
            '',
            'KÉZI VISSZAÁLLÍTÁS (rendszergazdai parancssor; D:\\ = a nem induló Windows meghajtója,',
            'WinPE/Sergei alatt más betű is lehet!):',
        ]
        if tp_count is not None:
            lines += [
                f'   third-party, futó Windowsra:       pnputil /add-driver "{folder}\\{TP_DIR}\\*.inf" /subdirs /install',
                f'   third-party, nem induló Windowsra: dism /Image:D:\\ /Add-Driver /Driver:"{folder}\\{TP_DIR}" /Recurse',
            ]
        if win_count is not None:
            lines += [
                '   a Windows saját része (csak a hiányzó fájlok, a meglévőket nem írja felül):',
                f'      robocopy "{folder}\\{WIN_DIR}\\FileRepository" D:\\Windows\\System32\\DriverStore\\FileRepository /E /ZB /XC /XN /XO',
                f'      robocopy "{folder}\\{WIN_DIR}\\INF" D:\\Windows\\INF *.inf /ZB /XC /XN /XO',
            ]
        with open(os.path.join(folder, INFO_NAME), 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
    except OSError as e:
        logging.warning(f"[BACKUP] A mentés leírása nem írható ({folder}): {e}")


def _new_backup_folder(dest_root, need, mode, res, log, suffix=None):
    """Hely-ellenőrzés, utána egy új, dátumozott mentés-mappa a `dest_root` alatt.
    None = nem jött létre (az ok a `res`-ben). Ha a név már foglalt (két mentés ugyanabban a
    másodpercben), sorszámot kap: egy meglévő mentésbe soha nem írunk bele."""
    try:
        os.makedirs(dest_root, exist_ok=True)
        free = shutil.disk_usage(dest_root).free
    except OSError as e:
        res['problems'].append(f'A cél nem írható ({dest_root}): {e}')
        log(f'❌ {res["problems"][-1]}')
        return None
    log(f'Becsült méret: {_mb(need)} MB, szabad hely a célon: {_mb(free)} MB')
    if need + FREE_SPACE_MARGIN > free:
        res['status'] = 'no_space'
        res['problems'].append(f'Nincs elég hely: kb. {_mb(need)} MB kellene, {_mb(free)} MB szabad.')
        log(f'❌ {res["problems"][-1]}')
        return None
    stamp = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    folder = base = os.path.join(dest_root, f'DriverVarázsló_Mentés_{stamp}_{suffix or MODE_LABELS[mode][0]}')
    n = 1
    while os.path.exists(folder):
        n += 1
        folder = f'{base}_{n}'
    try:
        os.makedirs(folder)
    except OSError as e:
        res['problems'].append(f'A cél nem írható ({dest_root}): {e}')
        log(f'❌ {res["problems"][-1]}')
        return None
    res['folder'] = folder
    log(f'Célmappa: {folder}')
    return folder


def _export_third_party(log, check_cancel, target_os_path, win, folder, tp_set, si, nw):
    """A third-party csomagok a `<folder>\\ThirdParty` alá: DISM-export, és ami abból kimaradt, az a
    csomag DriverStore-mappájának másolata (ugyanazok a fájlok; a DISM egyetlen hibás csomagnál,
    vagy egy szegényes WinPE-ben az egész exportot elbukhatja). Visszatérés: (mentve, [ami nem ment])."""
    tp_dir = os.path.join(folder, TP_DIR)
    os.makedirs(tp_dir, exist_ok=True)

    def saved():
        out = {}
        for d in os.listdir(tp_dir):
            path = _long_path(os.path.join(tp_dir, d))
            if os.path.isdir(path) and any(f.lower().endswith('.inf') for f in os.listdir(path)):
                out[d.lower()] = d
        return out
    rc, cancelled = _stream_cmd(export_drivers_cmd(target_os_path, tp_dir), log, check_cancel, si, nw)
    if cancelled:
        raise RestoreCancelled()
    got = saved()
    if rc == 0 and len(got) >= len(tp_set):
        return len(got), []
    logging.warning(f"[BACKUP] DISM-export: kód {rc}, {len(got)}/{len(tp_set)} csomag.")
    missing = sorted(tp_set - set(got))
    log(f'⚠️ A DISM {len(got)}/{len(tp_set)} csomagot exportált (kód: {rc}) - a hiányzó {len(missing)} '
        f'másolása közvetlenül a driver-tárból...')
    repo, failed = _store_dir(win), []
    for name in missing:
        if check_cancel and check_cancel():
            raise RestoreCancelled()
        dst = os.path.join(tp_dir, name)
        try:
            shutil.copytree(_long_path(os.path.join(repo, name)), _long_path(dst), dirs_exist_ok=True)
        except (OSError, shutil.Error) as e:
            failed.append(name)
            logging.warning(f"[BACKUP] {name} másolása sikertelen, a félkész mappája törölve: {str(e)[:300]}")
            shutil.rmtree(_long_path(dst), ignore_errors=True)
    return len(saved()), failed


def backup_drivers(run, log, check_cancel, dest_root, target_os_path, mode, si=None, nw=None):
    """Driver-mentés egy új, dátumozott mappába a `dest_root` alatt.

    `mode`: 'thirdparty' (dism /export-driver) | 'windows' (a Windows saját csomagjai,
    fájlmásolással) | 'all' (mindkettő). Visszatérés: dict - status: 'ok' | 'partial' |
    'fail' | 'no_space' | 'nothing' (nincs mit menteni) | 'cancelled'; folder; size_mb; tp_count;
    win_count; problems."""
    if mode not in BACKUP_MODES:
        raise ValueError(f'Ismeretlen mentés-fajta: {mode!r}')
    win = windows_dir(target_os_path)
    source = describe_source(target_os_path)
    res = {'status': 'fail', 'folder': None, 'size_mb': 0, 'tp_count': None, 'win_count': None,
           'problems': []}
    if not target_os_path and in_winpe():
        res['problems'].append('WinPE alatt a futó rendszer maga a WinPE - válaszd ki, melyik lemezen '
                               'lévő Windows drivereit mentsem.')
        log(f'❌ {res["problems"][-1]}')
        return res
    log(f'Forrás: {source}')
    tp = third_party_store_folders(win)
    if tp is None:
        res['problems'].append(f'A driver-tár nem olvasható: {_store_dir(win)}')
        log(f'❌ {res["problems"][-1]}')
        return res
    tp_set = set(tp.values())
    want_tp, want_win = mode in ('thirdparty', 'all'), mode in ('windows', 'all')
    if mode == 'thirdparty' and not tp_set:
        res.update(status='nothing', tp_count=0)
        logging.info(f"[BACKUP] {source}: nincs third-party driver, mentés nem készült.")
        log('ℹ️ Ezen a Windowson nincs third-party driver - nincs mit menteni.')
        return res
    repo = _store_dir(win)
    need = sum(dir_size(os.path.join(repo, n)) for n in os.listdir(_long_path(repo))
               if (n.lower() in tp_set and want_tp) or (n.lower() not in tp_set and want_win))
    folder = _new_backup_folder(dest_root, need, mode, res, log)
    if not folder:
        return res
    build = kernel_build(win)
    logging.info(f"[BACKUP] Mentés ({mode}) ide: {folder} - forrás: {source}, mag: {build}")
    _write_manifest(folder, mode, source, None, None, state='folyamatban', build=build)
    try:
        if want_tp:
            if not tp_set:
                log('ℹ️ Ezen a Windowson nincs third-party driver - nincs mit menteni ebből a részből.')
                res['tp_count'] = 0
            else:
                log(f'🧩 Third-party driverek exportálása ({len(tp_set)} csomag, DISM)...')
                done, failed = _export_third_party(log, check_cancel, target_os_path, win, folder,
                                                   tp_set, si, nw)
                res['tp_count'] = done
                if failed:
                    res['problems'].append(f'{len(failed)}/{len(tp_set)} third-party csomag mentése nem '
                                           f'sikerült: {", ".join(failed[:6])}')
                    log(f'⚠️ {res["problems"][-1]}')
                else:
                    log(f'✅ {done} third-party csomag elmentve.')
        if want_win:
            done, failed = _copy_windows_part(win, folder, tp_set, log, check_cancel)
            res['win_count'] = done
            if failed:
                res['problems'].append(f'{len(failed)} Windows-elem másolása nem sikerült: '
                                       f'{", ".join(failed[:6])}')
                log(f'⚠️ {res["problems"][-1]}')
            else:
                log(f'✅ A Windows saját drivereiből {done} csomag elmentve.')
    except RestoreCancelled:
        res['status'] = 'cancelled'
        _write_manifest(folder, mode, source, res['tp_count'], res['win_count'], state='megszakitva', build=build)
        logging.info(f"[BACKUP] Megszakítva, a félkész mentés megjelölve: {folder}")
        log('❗ Megszakítva - a félkész mentés-mappa megmaradt (félbemaradtként megjelölve), nyugodtan törölheted.')
        return res
    res['status'] = 'partial' if res['problems'] else 'ok'
    _write_manifest(folder, mode, source, res['tp_count'], res['win_count'], build=build,
                    state='hianyos' if res['problems'] else 'kesz', problems=res['problems'])
    res['size_mb'] = _mb(dir_size(folder))
    logging.info(f"[BACKUP] Kész: {res}")
    return res


def backup_selected_drivers(run, log, check_cancel, dest_root, target_os_path, published_names):
    """A Driverek kezelése nézet KIJELÖLT third-party csomagjainak mentése (2026-11-25, explicit
    user decision: *„1 et mentek egyet akarok visszarakni”*) egy új, dátumozott mappába a
    `dest_root` alatt, a v1 formátumban (`ThirdParty\\<DriverStore-mappa>\\`): a Mentés nézet
    visszaállítása ugyanúgy felismeri, és csomagonként visszarakja.

    Élő gépen `pnputil /export-driver` (ugyanaz a hívás a beragadás-őrrel, amivel a fix és a
    kézi törlés ment); offline célnál a csomag DriverStore-mappájának másolata, mert a pnputil
    offline nem megy, a DISM pedig csak az ÖSSZES csomagot tudja exportálni.
    Visszatérés: mint a `backup_drivers`-é."""
    from app.wu_core import _export_one
    names = list(dict.fromkeys(n.strip() for n in (published_names or []) if n and n.strip()))
    win = windows_dir(target_os_path)
    source = describe_source(target_os_path)
    res = {'status': 'fail', 'folder': None, 'size_mb': 0, 'tp_count': None, 'win_count': None,
           'problems': []}
    log(f'Forrás: {source}')
    folders = third_party_store_folders(win) if names else None
    if folders is None:
        res['problems'].append(f'A driver-tár nem olvasható: {_store_dir(win)}' if names
                               else 'Nincs kijelölt driver.')
        log(f'❌ {res["problems"][-1]}')
        return res
    repo = _store_dir(win)
    need = sum(dir_size(os.path.join(repo, folders[n.lower()])) for n in names if n.lower() in folders)
    folder = _new_backup_folder(dest_root, need, 'selected', res, log)
    if not folder:
        return res
    logging.info(f"[BACKUP] Kijelölt csomagok mentése ({len(names)} db: {names}) ide: {folder} - "
                 f"forrás: {source}")
    build = kernel_build(win)
    _write_manifest(folder, 'selected', source, None, None, state='folyamatban', build=build)
    guard, saved, failed = {}, [], []
    for i, pub in enumerate(names, 1):
        if check_cancel and check_cancel():
            res['status'] = 'cancelled'
            _write_manifest(folder, 'selected', source, len(saved), None, state='megszakitva', build=build)
            log('❗ Megszakítva - a félkész mentés-mappa megmaradt (félbemaradtként megjelölve), nyugodtan törölheted.')
            return res
        store = folders.get(pub.lower())
        sub = os.path.join(folder, TP_DIR, store or os.path.splitext(pub)[0])
        log(f'💾 {i}/{len(names)} {pub}' + (f' ({store})' if store else ''))
        try:
            if target_os_path:
                if not store:
                    raise OSError('a csomag mappája nem található a cél Windows driver-tárában')
                shutil.copytree(_long_path(os.path.join(repo, store)), _long_path(sub))
                ok = True
            else:
                os.makedirs(sub, exist_ok=True)
                r = _export_one(run, pub, sub, guard, 'BACKUP')
                ok = r is not None and r.returncode == 0
                if not ok:
                    logging.warning(f"[BACKUP] {pub} exportja sikertelen "
                                    f"(rc={getattr(r, 'returncode', 'kihagyva')}).")
        except (OSError, shutil.Error) as e:
            ok = False
            logging.warning(f"[BACKUP] {pub} mentése sikertelen: {str(e)[:300]}")
        if ok:
            saved.append((pub, store or '?'))
            continue
        failed.append(pub)
        log(f'   ❌ {pub} mentése nem sikerült (a napló tartalmazza az okát).')
        # Egy félbemaradt csomag-mappát a visszaállítás csomagnak hinne: a saját, most
        # létrehozott almappánkat töröljük.
        logging.info(f"[BACKUP] A félbemaradt csomag-mappa törlése: {sub}")
        shutil.rmtree(_long_path(sub), ignore_errors=True)
    res['tp_count'] = len(saved)
    if failed:
        res['problems'].append(f'{len(failed)}/{len(names)} csomag mentése nem sikerült: '
                               f'{", ".join(failed[:6])}')
    if not saved:
        logging.info(f"[BACKUP] Egy csomag sem mentődött - az üres mentés-mappa törlése: {folder}")
        shutil.rmtree(_long_path(folder), ignore_errors=True)
        res['folder'] = None
        logging.info(f"[BACKUP] Kész: {res}")
        return res
    _write_manifest(folder, 'selected', source, len(saved), None,
                    'Mentett csomagok (a mentéskori oemNN-név -> DriverStore-mappa):\n'
                    + '\n'.join(f'   {p} -> {s}' for p, s in saved),
                    state='hianyos' if failed else 'kesz', build=build, problems=res['problems'])
    res['size_mb'] = _mb(dir_size(folder))
    res['status'] = 'partial' if failed else 'ok'
    logging.info(f"[BACKUP] Kész: {res}")
    return res


# ------------------------------------------------------------- mentés felismerése
def _read_info_created(folder):
    for name in (MANIFEST_NAME, INFO_NAME):
        p = os.path.join(folder, name)
        try:
            with open(p, encoding='utf-8', errors='replace') as f:
                text = f.read()
        except OSError:
            continue
        if name == MANIFEST_NAME:
            try:
                created = json.loads(text).get('keszult')
            except (ValueError, AttributeError):
                continue
            if created:
                return created
            continue
        m = re.search(r'Készült:\s*([0-9][0-9:\- .]+)', text)
        if m:
            return m.group(1).strip()
    try:
        return datetime.fromtimestamp(os.path.getmtime(folder)).strftime('%Y-%m-%d %H:%M')
    except OSError:
        return ''


def _read_manifest(folder):
    """A `mentes.json`, vagy {} (nincs, vagy nem olvasható)."""
    try:
        with open(os.path.join(folder, MANIFEST_NAME), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def backup_warning(folder):
    """Miért nem teljes ez a mentés? '' = teljesnek látszik. A programunk mentéseinél a leírás
    `allapot`-ából, a fix és a kézi törlés automatikus mentéseinél az INFO.txt soraiból."""
    data = _read_manifest(folder)
    if data:
        text = STATE_WARNINGS.get(data.get('allapot') or '', '')
        probs = data.get('problemak') or []
        return text + (f' {probs[0]}' if text and probs else '')
    try:
        with open(os.path.join(folder, INFO_NAME), encoding='utf-8', errors='replace') as f:
            m = re.search(r'^Nem sikerült menteni:\s*(.+)$', f.read(), re.M)
    except OSError:
        return ''
    return f'HIÁNYOS MENTÉS: ezek mentése nem sikerült: {m.group(1).strip()[:300]}' if m else ''


def _inf_date(us_date):
    """Az INF `DriverVer` dátuma (`07/18/1968`, hó/nap/év) -> `1968-07-18`; más alak változatlan."""
    m = re.match(r'^\s*(\d{1,2})[/-](\d{1,2})[/-](\d{4})\s*$', us_date or '')
    return f'{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}' if m else (us_date or '').strip()


def _package_entry(path, infs, root):
    """Egy csomag-mappa adatai a felületnek, a fő INF [Version] szekciójából."""
    from app.wu_core import _read_text_best_effort
    from app.driverusage_core import parse_inf_models
    base = os.path.basename(path).lower()
    main = next((f for f in infs if base.startswith(f.lower())), infs[0])
    entry = {'dir': path, 'rel': os.path.relpath(path, root), 'inf': main, 'infs': infs,
             'name': '', 'provider': '', 'cls': '', 'version': '', 'date': ''}
    try:
        models = parse_inf_models(_read_text_best_effort(os.path.join(path, main)) or '')
        ver = models.get('version') or {}
        entry['provider'] = ver.get('provider', '')
        entry['cls'] = ver.get('class', '')
        dv = [p.strip() for p in (ver.get('driverver') or '').split(',')]
        entry['date'] = _inf_date(dv[0]) if dv else ''
        entry['version'] = dv[1] if len(dv) > 1 else ''
        entry['name'] = (models.get('descriptions') or [''])[0]
    except Exception as e:
        logging.debug(f"[RESTORE] {path}\\{main} [Version] nem olvasható: {e}")
    return entry


def _is_backup_folder(path, subdirs):
    """Ez a mappa a programunk EGY mentése? (Leírás, vagy a mentés-formátumok valamelyik mappája.)"""
    low = {d.lower() for d in subdirs}
    if TP_DIR.lower() in low or '_windows_inbox_drivers' in low or os.path.isfile(os.path.join(path, MANIFEST_NAME)):
        return True
    # Egy lemez gyökerét választva a Windows ÉLŐ driver-tára (`System32\\DriverStore`) nem mentés.
    if (os.path.basename(path).lower() != 'driverstore'
            and any(os.path.isdir(os.path.join(path, repo)) for repo, _inf in _WIN_LAYOUTS)):
        return True
    try:
        with open(os.path.join(path, INFO_NAME), encoding='utf-8', errors='replace') as f:
            return f.read(40).startswith('DriverVarázsló')
    except OSError:
        return False


def find_backups(root):
    """A `root` ALATT lévő mentések útvonalai (egy pendrive vagy egy gyűjtőmappa több mentéssel).
    [], ha maga a `root` egy mentés, vagy nincs alatta egy sem."""
    out, visited = [], 0
    base = root.rstrip('\\').count('\\')
    for cur, dirs, _files in os.walk(root):
        visited += 1
        if visited > INSPECT_MAX_DIRS:
            logging.warning(f"[RESTORE] {root}: túl sok almappa, a mentések keresése {len(out)} találatnál megállt.")
            break
        if _is_backup_folder(cur, dirs):
            if cur == root:
                return []
            out.append(cur)
            dirs[:] = []
        elif cur.rstrip('\\').count('\\') - base >= FIND_BACKUPS_DEPTH:
            dirs[:] = []
    return out


def _backup_kind(root, manifest, windows=None):
    """Egy mentés fajtája emberi szöveggel."""
    mode = manifest.get('fajta')
    parent = os.path.basename(os.path.dirname(root)).lower()
    if mode in MODE_LABELS:
        return MODE_LABELS[mode][1][0].upper() + MODE_LABELS[mode][1][1:]
    if windows and windows['repo'].lower().endswith('_windows_inbox_drivers'):
        return 'Régi DriverVarázsló teljes mentés'
    if windows:
        return 'A Windows saját driverei (régi ISO/WIM-kinyerés)'
    if os.path.basename(root).lower() == FIX_BACKUP_DIRNAME:
        return 'Automatikus mentés az 1 kattintásos fix törlése előtt'
    if parent == MANUAL_BACKUP_DIRNAME:
        return 'Automatikus mentés egy kézi törlés előtt'
    if parent == FIX_BACKUP_PREV_DIRNAME:
        return 'Automatikus mentés egy korábbi 1 kattintásos fix törlése előtt'
    return 'Driver-mappa'


def _windows_part(root):
    """A mentés „Windows saját driverei” része: ({'repo','inf','count'} | None, kihagyandó mappanevek)."""
    for repo_rel, inf_rel in _WIN_LAYOUTS:
        repo = os.path.join(root, repo_rel)
        if os.path.isdir(repo):
            inf = os.path.join(root, inf_rel)
            try:
                count = sum(1 for d in os.listdir(_long_path(repo)) if os.path.isdir(os.path.join(repo, d)))
            except OSError as e:
                logging.warning(f"[RESTORE] {repo} nem olvasható: {e}")
                count = 0
            return ({'repo': repo, 'inf': inf if os.path.isdir(inf) else None, 'count': count},
                    {repo_rel.split(os.sep)[0].lower(), inf_rel.split(os.sep)[0].lower()})
    return None, set()


def _backup_summary(path):
    """Egy mentés rövid leírása a választó-listákhoz (automatikus mentések, több mentés egy mappában)."""
    windows, skip = _windows_part(path)
    tp = os.path.join(path, TP_DIR)
    pkg_root = tp if os.path.isdir(tp) else path
    try:
        count = sum(1 for d in os.listdir(pkg_root) if os.path.isdir(os.path.join(pkg_root, d))
                    and (pkg_root == tp or d.lower() not in skip))
    except OSError as e:
        logging.warning(f"[RESTORE] {pkg_root} nem olvasható: {e}")
        count = 0
    return {'path': path, 'kind': _backup_kind(path, _read_manifest(path), windows),
            'created': _read_info_created(path), 'count': count,
            'win_count': windows['count'] if windows else 0, 'warning': backup_warning(path)}


def inspect_backup(path):
    """Mi van egy mentés-mappában? A visszaállítás ÉS a felület előnézete ebből dolgozik.

    Felismeri a v1 formátumot, a régi teljes exportot, a régi WIM-kinyerést, a fix és a
    kézi törlés automatikus mentéseit, és bármilyen mappát, amiben .inf van. Egy csomag
    BELSEJÉBEN lévő további INF a csomag része (nem külön csomag), ezért oda nem lépünk be.
    Visszatérés: {'ok', 'error', 'path', 'kind', 'created', 'source', 'warning', 'packages': [...],
    'tp_root', 'tp_root_clean', 'windows': {'repo', 'inf', 'count'} | None, 'win_build', 'win_label',
    'choices': [...]}.

    TÖBB MENTÉS EGY MAPPÁBAN (2026-12-28): ha a kiválasztott mappa nem egy mentés, hanem több
    mentést tartalmaz (pendrive gyökere, `C:\\DriverVarazslo`), azokat a `choices` sorolja fel, és
    `ok` hamis. A régi változat összeöntötte őket, és egy alattuk lévő mentés
    `Windows\\FileRepository`-ját third-party csomagoknak vette: a Windows saját driverei a
    pnputilba/DISM-be mentek volna. Ha csak egy mentés van alatta, az nyílik meg."""
    root = os.path.normpath(path or '')
    out = {'ok': False, 'error': None, 'path': root, 'kind': '', 'created': '', 'source': '', 'warning': '',
           'packages': [], 'tp_root': root, 'tp_root_clean': True, 'windows': None,
           'win_build': None, 'win_label': '', 'choices': []}
    if not path or not os.path.isdir(root):
        out['error'] = f'A mappa nem létezik: {path}'
        return out
    nested = find_backups(root)
    if len(nested) == 1:
        logging.info(f"[RESTORE] {root} alatt egyetlen mentés van, az nyílik meg: {nested[0]}")
        return inspect_backup(nested[0])
    if nested:
        out['choices'] = sorted((_backup_summary(p) for p in nested), key=lambda b: b['created'], reverse=True)
        out['error'] = f'Ebben a mappában {len(nested)} külön mentés van - válaszd ki, melyikből.'
        return out
    manifest = _read_manifest(root)
    out['windows'], skip = _windows_part(root)
    tp_root = os.path.join(root, TP_DIR)
    if not os.path.isdir(tp_root):
        tp_root = root
        out['tp_root_clean'] = not skip
    out['tp_root'] = tp_root
    base_depth = tp_root.rstrip('\\').count('\\')
    visited = 0
    for cur, dirs, files in os.walk(tp_root):
        visited += 1
        if visited > INSPECT_MAX_DIRS:
            out['error'] = ('Ez a mappa túl nagy egy driver-mentéshez (több ezer almappa) - '
                            'válaszd ki pontosabban a mentés mappáját.')
            return out
        if os.path.normcase(cur) == os.path.normcase(root) and skip:
            dirs[:] = [d for d in dirs if d.lower() not in skip]
        infs = sorted(f for f in files if f.lower().endswith('.inf'))
        if infs:
            out['packages'].append(_package_entry(cur, infs, root))
            dirs[:] = []
            continue
        if cur.rstrip('\\').count('\\') - base_depth >= INSPECT_MAX_DEPTH:
            dirs[:] = []
    out['packages'].sort(key=lambda p: (p['cls'].lower(), (p['name'] or p['inf']).lower()))
    if not out['packages'] and not out['windows']:
        out['error'] = 'Ebben a mappában nincs driver-mentés (egyetlen .inf fájl sincs benne).'
        return out
    build = manifest.get('windows_mag')
    build = build if isinstance(build, int) else None
    out.update({'ok': True, 'kind': _backup_kind(root, manifest, out['windows']),
                'created': _read_info_created(root), 'source': manifest.get('forras', ''),
                'warning': backup_warning(root), 'win_build': build, 'win_label': windows_label(build)})
    return out


def compare_with_target(info, target_os_path=None):
    """A kiválasztott mentés és a cél viszonya a felületnek: {'present': `mark_present`,
    'version_warning': '' vagy a kiírandó szöveg}. A verzió-eltérés CSAK figyelmeztet: a
    visszamásolás úgyis csak a hiányzó fájlokhoz nyúl."""
    have = kernel_build(windows_dir(target_os_path))
    text = ''
    if info['windows'] and info['win_build'] and have and info['win_build'] != have:
        text = (f'A mentés más Windowsról készült ({info["win_label"]}), mint a cél ({windows_label(have)}). '
                f'A Windows saját fájljait csak azonos verziónál érdemes visszatenni, ezért ez alapból ki van kapcsolva.')
    return {'present': mark_present(info, target_os_path), 'version_warning': text}


def mark_present(info, target_os_path=None):
    """Mi van MOST is fent a mentés csomagjaiból a célon? {csomag-mappa: True/False}, vagy None
    (a cél nem olvasható). A felület ebből jelöli, mi hiányzik."""
    published = published_infs(windows_dir(target_os_path))
    if published is None:
        return None
    return {p['dir']: bool(published_names(p, published)) for p in info['packages']}


def list_auto_backups(target_os_path=None):
    """A program automatikus mentései ezen a lemezen (a fix és a kézi törlés előtti),
    a legfrissebb elöl. Offline célnál a cél-lemez `DriverVarazslo` mappáját nézzük.
    Hiba (nem olvasható mappa): OSError - az nem „nincs mentés”."""
    base = (os.path.join(target_root(target_os_path), 'DriverVarazslo') if target_os_path
            else _app_data_dir())
    cands = []
    for sub, kind in ((MANUAL_BACKUP_DIRNAME, 'Kézi törlés előtt'),
                      (FIX_BACKUP_PREV_DIRNAME, 'Egy korábbi 1 kattintásos fix előtt')):
        folder = os.path.join(base, sub)
        if os.path.isdir(folder):
            cands += [(os.path.join(folder, d), kind) for d in os.listdir(folder)]
    cands.append((os.path.join(base, FIX_BACKUP_DIRNAME), '1 kattintásos fix előtt'))
    out = []
    for path, kind in cands:
        if not os.path.isdir(path):
            continue
        s = _backup_summary(path)
        if s['count']:
            out.append(dict(s, kind=kind))
        else:
            logging.info(f"[BACKUP] Üres automatikus mentés, nem ajánljuk fel: {path}")
    out.sort(key=lambda b: b['created'], reverse=True)
    return out


def manual_backup_root(target_os_path=None):
    """A kézi törlés mentéseinek gyökere: `<SystemDrive>\\DriverVarazslo\\driver_backup_kezi`,
    offline célnál a CÉL lemezén (WinPE-ben a SystemDrive az X: RAM-lemez)."""
    base = (os.path.join(target_root(target_os_path), 'DriverVarazslo') if target_os_path
            else _app_data_dir())
    return os.path.join(base, MANUAL_BACKUP_DIRNAME)


def keep_previous_fix_backup(fix_dir, keep=FIX_BACKUP_PREV_KEEP):
    """A fix ELŐZŐ mentését (`fix_dir`, ha van benne valami) félreteszi a
    `driver_backup_elozo\\<időbélyeg>` alá, a legfrissebb `keep` marad. A fix ezután egy
    üres `fix_dir`-be ment. Visszatérés: a félretett mappa útvonala, vagy None (nem volt mit,
    vagy nem sikerült - ilyenkor a hívó a régi viselkedéssel folytat, és ezt naplózzuk)."""
    try:
        if not os.path.isdir(fix_dir) or not os.listdir(fix_dir):
            return None
    except OSError:
        return None
    prev_root = os.path.join(os.path.dirname(fix_dir), FIX_BACKUP_PREV_DIRNAME)
    stamp = time.strftime('%Y-%m-%d_%H%M%S', time.localtime(os.path.getmtime(fix_dir)))
    dst = os.path.join(prev_root, stamp)
    n = 2
    while os.path.exists(dst):
        dst = os.path.join(prev_root, f"{stamp}_{n}")
        n += 1
    try:
        os.makedirs(prev_root, exist_ok=True)
        logging.info(f"[DRV-BACKUP] Az előző fix-mentés félretéve (nem írjuk felül): {fix_dir} -> {dst}")
        os.replace(fix_dir, dst)
    except OSError as e:
        logging.warning(f"[DRV-BACKUP] Az előző fix-mentés nem tehető félre ({fix_dir} -> {dst}): {e}")
        return None
    prune_manual_backups(prev_root, keep=keep)
    return dst


def prune_manual_backups(root, keep=MANUAL_BACKUP_KEEP):
    """A kézi törlés mentései közül csak a legfrissebb `keep` marad (a mappanév dátummal
    kezdődik vagy tartalmazza, ezért a mtime dönt). Egy teljes törlés mentése 1-2,5 GB:
    korlát nélkül egy ügyfélgép lemezét töltené meg."""
    try:
        dirs = [os.path.join(root, d) for d in os.listdir(root) if os.path.isdir(os.path.join(root, d))]
    except OSError:
        return []
    dirs.sort(key=os.path.getmtime, reverse=True)
    removed = []
    for d in dirs[keep:]:
        logging.info(f"[BACKUP] Régi automatikus mentés törlése (csak a legfrissebb {keep} marad): {d}")
        shutil.rmtree(_long_path(d), ignore_errors=True)
        removed.append(d)
    return removed


# --------------------------------------------------------------------- visszaállítás
def _robocopy_missing(run, src, dst, files=None):
    """Csak a HIÁNYZÓ fájlok másolása (`/XC /XN /XO`: a meglévőt semmilyen irányban nem
    írja felül), backup-módban (`/ZB`: a DriverStore-ba a rendszergazda sem írhat másképp).
    Visszatérés: 'copied' | 'nothing' | 'failed' (a robocopy 8+ kódja hiba; ami nem robocopy-kód -
    időtúllépés, el sem indult -, az is)."""
    cmd = ['robocopy', src, dst] + (files or []) + (['/XF', 'oem*.inf', 'oem*.pnf'] if files else ['/E']) + [
        '/ZB', '/XC', '/XN', '/XO', '/R:0', '/W:0', '/NFL', '/NDL', '/NJH', '/NJS', '/NC', '/NS', '/NP']
    try:
        rc = run(cmd).returncode
    except OSError as e:
        logging.error(f"[RESTORE] A robocopy nem futtatható: {e}")
        return 'failed'
    if not 0 <= rc < 8:
        logging.error(f"[RESTORE] robocopy {src} -> {dst}: {rc} kód.")
        return 'failed'
    return 'copied' if rc & 1 else 'nothing'


def _write_rescan_script(root, log):
    """Az offline visszaállítás után az első bejelentkezéskor egy `pnputil /scan-devices`
    (az eszközök felismerik az új drivereket), utána a szkript törli magát.

    RENDSZERGAZDAI JOGOT KÉR (2026-12-28): az Indítópultból induló szkript nem emelt jogon fut,
    és ott a `pnputil /scan-devices` „A hozzáférés megtagadva” (mérve: kód 5), a közös Indítópult
    mappából pedig a felhasználó törölni sem tud. A régi szkript így semmit nem csinált, és minden
    bejelentkezéskor újra lefutott."""
    startup_dir = os.path.join(root, 'ProgramData', 'Microsoft', 'Windows', 'Start Menu', 'Programs', 'Startup')
    bat_path = os.path.join(startup_dir, 'auto_pnputil_scan.bat')
    try:
        os.makedirs(startup_dir, exist_ok=True)
        with open(bat_path, 'w', encoding='ascii', newline='') as f:
            f.write(RESCAN_BAT.replace('\n', '\r\n'))
        logging.info(f"[RESTORE] Első-bejelentkezési eszköz-újraszkennelés: {bat_path}")
        log('ℹ️ A javított Windows első bejelentkezésekor egy engedélykérő ablak jön (Windows parancsfeldolgozó): '
            'nyomj Igent - ettől ismeri fel az eszközöket az új driverekkel. Egyszer fut, utána törli magát.')
    except OSError as e:
        logging.warning(f"[RESTORE] A rescan-szkript nem írható ({bat_path}): {e}")
        log(f'⚠️ Az első-bejelentkezési szkript nem írható: {e}')


def _pkg_label(p):
    return p['inf'] + (f' ({p["provider"]})' if p['provider'] else '')


def _in_driver_store(pkg, win):
    """Benne van-e a csomag a driver-tárban `oemNN.inf` nélkül? Egy másik Windows-kiadáson ugyanaz a
    csomag a Windows sajátja lehet: ott a pnputil „már fent van”-t mond, új oemNN.inf nem keletkezik."""
    repo = _store_dir(win)
    for inf in _main_infs(pkg):
        try:
            want = _sha1(os.path.join(pkg['dir'], inf))
            for name in os.listdir(_long_path(repo)):
                if name.lower().startswith(inf.lower() + '_') and _sha1(os.path.join(repo, name, inf)) == want:
                    return True
        except OSError as e:
            logging.debug(f"[RESTORE] {inf} a driver-tárban nem ellenőrizhető: {e}")
    return False


def _restore_windows_part(run, log, info, win):
    """A Windows saját driverei közül a hiányzó fájlok vissza. 'copied' | 'nothing' | 'failed'."""
    log('\n🧱 A Windows saját drivereiből a hiányzó fájlok visszamásolása...')
    have = kernel_build(win)
    if info['win_build'] and have and info['win_build'] != have:
        logging.warning(f"[RESTORE] A mentés magja {info['win_build']}, a célé {have}.")
        log(f'   ⚠️ A mentés más Windowsról készült ({info["win_label"]}), mint a cél ({windows_label(have)}). '
            f'A meglévő fájlok érintetlenek maradnak, csak a hiányzók kerülnek be.')
    a = _robocopy_missing(run, info['windows']['repo'], _store_dir(win))
    b = (_robocopy_missing(run, info['windows']['inf'], os.path.join(win, 'INF'), ['*.inf'])
         if info['windows']['inf'] else 'nothing')
    state = 'failed' if 'failed' in (a, b) else ('copied' if 'copied' in (a, b) else 'nothing')
    log({'failed': '   ❌ A visszamásolás hibával ért véget (a napló tartalmazza a robocopy kódját).',
         'copied': '   ✅ A hiányzó Windows-driverfájlok visszakerültek.',
         'nothing': '   ✅ Egy fájl sem hiányzott - a Windows saját drivereihez nem kellett nyúlni.'}[state])
    return state


def _count_in_use(names):
    """Hány visszarakott csomagot használ MOST egy jelen lévő eszköz? None = nem kérdezhető le.
    A többi a driver-tárban várja az eszközét, vagy a Windows jobb/újabb drivert talált hozzá."""
    try:
        used = {(d.get('inf') or '').lower() for d in win32.read_installed_drivers().values()}
    except Exception as e:
        logging.warning(f"[RESTORE] Az eszközök mostani drivere nem olvasható: {e}")
        return None
    return sum(1 for infs in names.values() if used & set(infs))


def restore_drivers(run, log, check_cancel, si, nw, source, target_os_path=None,
                    package_dirs=None, include_windows=True, fix_boot=True):
    """Driverek visszaállítása egy mentésből (bármelyik felismert formátumból).

    `target_os_path` None = erre a gépre (pnputil, csomagonként), különben egy nem induló
    Windowsra (DISM). `package_dirs`: a visszarakandó third-party csomag-mappák (None = mind).
    `include_windows`: a Windows saját részéből a HIÁNYZÓ fájlok visszamásolása (a meglévőket soha
    nem írja felül - egy másik Windows-verzió INF-je egy működő driver mellé rakva több kárt
    tenne). `fix_boot`: offline célnál a boot-betöltő újraírása is.

    A VERDIKT CSOMAGONKÉNT A VISSZAOLVASÁS (2026-12-28): a csomag INF-je ott van-e a cél Windows
    `INF\\oemNN.inf` fájljai közt (`published_infs`). A kilépési kód csak akkor dönt, ha ez nem
    olvasható: egyetlen DISM-parancs egy hibás csomagnál az egész kötegre hibát ad, a pnputil 259-e
    pedig nem mondja meg, hogy a csomag fent van-e.
    Visszatérés: {'status': 'ok'|'errors'|'cancelled'|'fail', 'tp_total', 'tp_done', 'tp_failed',
    'in_use' (ennyit használ is eszköz; None = nem tudjuk), 'reboot', 'windows': None|'copied'|
    'nothing'|'failed', 'boot': None|bool}."""
    res = {'status': 'fail', 'tp_total': 0, 'tp_done': 0, 'tp_failed': [], 'in_use': None, 'reboot': False,
           'windows': None, 'boot': None}
    info = inspect_backup(source)
    if not info['ok']:
        log(f'❌ {info["error"]}')
        return res
    offline = bool(target_os_path)
    root = target_root(target_os_path) if offline else None
    problem = (offline_target_problem(root) if offline else
               'WinPE alatt nincs „erre a gépre” visszaállítás - a nem induló Windows meghajtóját válaszd ki.'
               if in_winpe() else None)
    if problem:
        log(f'❌ {problem}')
        return res
    win = windows_dir(target_os_path)
    pkgs = info['packages']
    if package_dirs is not None:
        want = {os.path.normcase(os.path.normpath(p)) for p in package_dirs}
        pkgs = [p for p in pkgs if os.path.normcase(p['dir']) in want]
    with_windows = bool(include_windows and info['windows'])
    if not pkgs and not with_windows:
        log('❌ Nincs mit visszaállítani: egyetlen driver sincs kiválasztva.')
        return res
    # OFFLINE, HA MINDEN CSOMAG MEGY, és a gyökér csak third-party csomag-mappákat tartalmaz (se a
    # Windows-rész, se maga nem egy csomag): egyetlen parancs, mert a DISM minden híváskor újra
    # betölti a lemezképet. Élő gépen csomagonként: így látszik a haladás, és a Mégse is hat.
    single = (offline and bool(pkgs) and len(pkgs) == len(info['packages']) and info['tp_root_clean']
              and all(os.path.normcase(p['dir']) != os.path.normcase(info['tp_root']) for p in pkgs))
    res['tp_total'] = len(pkgs)
    log(f'Mentés: {info["path"]} - {info["kind"]}')
    if info['warning']:
        log(f'⚠️ {info["warning"]}')
    log(f'Cél: {f"a(z) {root} meghajtón lévő Windowsra" if offline else "erre a gépre"}. '
        f'Third-party csomag: {len(pkgs)} db; a Windows saját része: '
        f'{"igen (csak a hiányzó fájlok)" if with_windows else "nem"}.')
    logging.info(f"[RESTORE] {info['path']} -> {root or 'élő rendszer'}: {len(pkgs)} csomag, "
                 f"windows={with_windows}, boot={fix_boot and offline}, egy parancs={single}")
    scratch = os.path.join(root, 'DV_Temp', 'Scratch') if offline and pkgs else None
    codes, cancelled, broken = {}, False, False
    try:
        if scratch:
            os.makedirs(scratch, exist_ok=True)
        groups = [(info['tp_root'], f'mind a(z) {len(pkgs)} csomag', pkgs)] if single else [
            (p['dir'], _pkg_label(p), [p]) for p in pkgs]
        for i, (folder, label, members) in enumerate(groups, 1):
            if check_cancel and check_cancel():
                cancelled = True
                break
            log(f'\n🧩 {label}' if single else f'🧩 [{i}/{len(groups)}] {label}')
            if offline:
                cmd = ['dism', '/English', f'/Image:{root}', '/Add-Driver', f'/Driver:{folder}', '/ForceUnsigned',
                       f'/ScratchDir:{scratch}'] + (['/Recurse'] if single else [])
            else:
                infs = _main_infs(members[0])
                cmd = ['pnputil', '/add-driver', os.path.join(folder, infs[0] if len(infs) == 1 else '*.inf'),
                       '/install']
            rc, cancelled = _stream_cmd(cmd, log, check_cancel, si, nw)
            for p in members:
                codes[p['dir']] = rc
            res['reboot'] = res['reboot'] or rc == 3010
            if rc is None or rc == common.STATUS_DLL_INIT_FAILED:
                broken = True       # a többi sem indulna el: ne írjunk ki ötvenszer ugyanazt
            if cancelled or broken:
                break
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
            try:
                os.rmdir(os.path.dirname(scratch))       # csak ha üres
            except OSError:
                pass
    published = published_infs(win) if pkgs else {}
    names = {}
    for p in pkgs:
        rc = codes.get(p['dir'])
        found = published_names(p, published) if published is not None else None
        if found:
            names[p['dir']] = found
        if p['dir'] not in codes:
            if broken:
                res['tp_failed'].append(f'{_pkg_label(p)} (nem került sorra)')
            continue                                     # megszakítás: nem került sorra
        code_ok = rc in ((0, 3010) if offline else (0, 259, 3010))     # 259: nincs hozzá eszköz / már fent van
        if found is None:
            ok, why = code_ok, f'kód: {rc}'
        elif found or (code_ok and _in_driver_store(p, win)):
            # Egy közös DISM-parancs kódja nem erről az egy csomagról szól, ott a visszaolvasás elég.
            ok, why = code_ok or single, f'fent van, de az eszközre telepítése hibát adott, kód: {rc}'
        else:
            ok, why = False, f'nincs a driver-tárban, kód: {rc}'
        logging.log(logging.INFO if ok else logging.ERROR,
                    f"[RESTORE] {_pkg_label(p)}: kód {rc}, visszaolvasva: {found} -> {'rendben' if ok else why}")
        if ok:
            res['tp_done'] += 1
        else:
            res['tp_failed'].append(f'{_pkg_label(p)} ({why})')
    if pkgs:
        log(('\nVisszaolvasva: ' if published is not None
             else '\n⚠️ A cél driver-tára nem olvasható vissza, a kilépési kódok szerint: ')
            + f'{res["tp_done"]}/{len(pkgs)} csomag van fent.')
    if with_windows and not cancelled and not broken:
        if check_cancel and check_cancel():
            cancelled = True
        else:
            res['windows'] = _restore_windows_part(run, log, info, win)
    # A már feltett csomagokat megszakítás után is fel kell ismernie a Windowsnak.
    changed = bool(res['tp_done'] or res['windows'] == 'copied')
    if offline:
        if fix_boot and not cancelled:
            log('\n🔧 A boot-betöltő (BCD) javítása...')
            res['boot'] = bool(bcd_core.repair_bcd(run, log, root))
        if changed:
            _write_rescan_script(root, log)
    elif changed and not broken:
        log('\nAz eszközök újraszkennelése...')
        run(['pnputil', '/scan-devices'], timeout=120)
        win32.wait_pnp_idle(60, check_cancel)
        if names:
            res['in_use'] = _count_in_use(names)
    if cancelled:
        res['status'] = 'cancelled'
    elif res['tp_failed'] or broken or res['windows'] == 'failed' or res['boot'] is False:
        res['status'] = 'errors'
    else:
        res['status'] = 'ok'
    logging.info(f"[RESTORE] Kész: {res}")
    return res


# ------------------------------------------------ Windows-driverek telepítő-lemezképből
def _wim_info(run, image):
    """`Windows 10 Pro · 10.0.19041` a lemezkép 1. indexéről, vagy ''."""
    out = run(['dism', '/English', '/Get-WimInfo', f'/WimFile:{image}', '/Index:1']).stdout or ''
    name = re.search(r'^Name\s*:\s*(.+)$', out, re.M)
    ver = re.search(r'^Version\s*:\s*(.+)$', out, re.M)
    return ' · '.join(m.group(1).strip() for m in (name, ver) if m)


def _release_image(run, log, mount_dir, mounted):
    """A csatolt lemezkép leválasztása (3 próba: egy vírusirtó pár másodpercig foghatja), utána a
    csatolási mappa törlése. Egy csatolva maradt lemezkép mappájához nem nyúlunk, kimondjuk."""
    if not mounted:
        run(['dism', '/English', '/Cleanup-Wim'])
    else:
        log('A lemezkép leválasztása...')
        for i in range(3):
            r = run(['dism', '/English', '/Unmount-Image', f'/MountDir:{mount_dir}', '/Discard'])
            if r.returncode == 0:
                break
            time.sleep(3)
        else:
            logging.error(f"[WIM] A lemezkép csatolva maradt: {mount_dir} (DISM kód: {r.returncode}).")
            log(f'⚠️ A lemezkép csatolva maradt (DISM kód: {r.returncode}). Újraindítás után, rendszergazdai '
                f'parancssorban: dism /Unmount-Image /MountDir:"{mount_dir}" /Discard')
            return
    shutil.rmtree(mount_dir, ignore_errors=True)


def extract_windows_drivers(run, log, check_cancel, image_path, dest_root, target_os_path=None, si=None, nw=None):
    """A Windows saját driverei egy telepítő-lemezkép (`install.wim` / `install.esd`) 1.
    indexéből -> egy „a Windows saját driverei” mentés (v1), amit a visszaállítás ugyanúgy
    kezel, mint a gépről készültet. Az ESD-t előbb WIM-mé alakítja (az ESD nem csatolható).
    A csatolás csak olvasható, és hibánál/megszakításkor is leválasztjuk.
    Visszatérés: dict - status: 'ok' | 'partial' | 'fail' | 'no_space' | 'cancelled'; folder; count; error."""
    image = os.path.abspath(image_path or '')
    res = {'status': 'fail', 'folder': None, 'count': 0, 'error': None, 'size_mb': 0, 'problems': []}
    if not os.path.isfile(image) or not image.lower().endswith(('.wim', '.esd')):
        res['error'] = f'Nem install.wim / install.esd fájl: {image_path}'
        log(f'❌ {res["error"]}')
        return res
    # A csatolási mappa NTFS-en legyen (cserélhető USB-t a DISM elutasítja); WinPE-ben a
    # SystemDrive az X: RAM-lemez, oda nagy fájlt soha.
    if in_winpe():
        work = os.path.join(target_root(target_os_path), 'DV_Temp') if target_os_path else r'C:\DV_Temp'
    else:
        work = os.environ.get('SystemDrive', 'C:') + '\\DV_Temp'
    mount_dir = os.path.join(work, f'WIM_{int(time.time())}')
    temp_wim = None
    mounted = False
    source = build = None
    desc = _wim_info(run, image)
    log(f'Lemezkép: {image}' + (f' ({desc})' if desc else ''))

    def dism(args, what, kill=False):
        rc, cancelled = _stream_cmd(['dism', '/English'] + args, log, check_cancel, si, nw,
                                    **({'kill_on_cancel': True} if kill else {}))
        return rc, cancelled, f'{what} nem sikerült (DISM kód: {rc}).'
    try:
        os.makedirs(mount_dir, exist_ok=True)
        if image.lower().endswith('.esd'):
            need = os.path.getsize(image) * 2
            free = shutil.disk_usage(work).free
            if need > free:
                raise RuntimeError(f'Nincs elég hely az ESD átalakításához: kb. {_mb(need)} MB kellene, '
                                   f'{_mb(free)} MB szabad ({work}).')
            temp_wim = os.path.join(work, f'converted_{int(time.time())}.wim')
            log('ESD → WIM átalakítás (ez 10-15 perc is lehet)...')
            rc, cancelled, err = dism(['/Export-Image', f'/SourceImageFile:{image}', '/SourceIndex:1',
                                       f'/DestinationImageFile:{temp_wim}', '/Compress:max', '/CheckIntegrity'],
                                      'Az ESD átalakítása', kill=True)
            if cancelled:
                raise RestoreCancelled()
            if rc != 0:
                raise RuntimeError(err)
        if check_cancel and check_cancel():
            raise RestoreCancelled()
        log('A lemezkép csatolása (csak olvasásra, pár perc)...')
        rc, cancelled, err = dism(['/Mount-Image', f'/ImageFile:{temp_wim or image}', '/Index:1',
                                   f'/MountDir:{mount_dir}', '/ReadOnly'], 'A lemezkép csatolása')
        mounted = rc == 0
        if cancelled:
            raise RestoreCancelled()
        if not mounted:
            raise RuntimeError(err)
        win = os.path.join(mount_dir, 'Windows')
        repo = _store_dir(win)
        if not os.path.isdir(repo):
            raise RuntimeError('A lemezképben nincs Windows\\System32\\DriverStore\\FileRepository.')
        tp_set = set((third_party_store_folders(win) or {}).values())
        need = sum(dir_size(os.path.join(repo, n)) for n in os.listdir(_long_path(repo)) if n.lower() not in tp_set)
        folder = _new_backup_folder(dest_root, need, 'windows', res, log, suffix='Windows_ISO')
        if not folder:
            res['error'] = res['problems'][-1]
            return res
        build = kernel_build(win)
        source = f'telepítő-lemezkép: {image}' + (f' ({desc})' if desc else '')
        _write_manifest(folder, 'windows', source, None, None, state='folyamatban', build=build)
        done, failed = _copy_windows_part(win, folder, tp_set, log, check_cancel)
        res['count'] = done
        if failed:
            res['error'] = f'{len(failed)} elem másolása nem sikerült: {", ".join(failed[:6])}'
        _write_manifest(folder, 'windows', source, None, done, build=build,
                        state='hianyos' if failed else 'kesz', problems=[res['error']] if failed else (),
                        extra='FONTOS: csak ugyanolyan verziójú Windowsra rakd vissza!')
        res['size_mb'] = _mb(dir_size(folder))
        res['status'] = 'partial' if failed else 'ok'
        return res
    except RestoreCancelled:
        res['status'] = 'cancelled'
        if res['folder']:
            _write_manifest(res['folder'], 'windows', source, None, res['count'] or None, state='megszakitva', build=build)
            log('❗ Megszakítva - a félkész mentés-mappa megmaradt (félbemaradtként megjelölve), nyugodtan törölheted.')
        return res
    except Exception as e:
        logging.error(f"[WIM] {e}", exc_info=True)
        res['error'] = str(e)
        log(f'❌ {e}')
        return res
    finally:
        _release_image(run, log, mount_dir, mounted)
        if temp_wim and os.path.exists(temp_wim):
            try:
                os.remove(temp_wim)
            except OSError as e:
                logging.warning(f"[WIM] Az átalakított ideiglenes WIM nem törölhető ({temp_wim}): {e}")
                log(f'⚠️ Az átalakított ideiglenes lemezkép bent maradt, törölheted: {temp_wim}')


def _restore_point_ps(run, script, timeout):
    """Egy visszaállításipont-parancs: (sikerült-e, kimenet). A szkript RPOK-ot vagy RPFAIL-t ír;
    ami egyik sem (időtúllépés, el sem indult PowerShell), az sem siker."""
    r = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            encoding='utf-8', timeout=timeout)
    out = (r.stdout or '').strip()
    if r.returncode == common.CMD_TIMEOUT_RETURNCODE:
        out = f'{timeout} mp alatt nem válaszolt'
    return 'RPOK' in out, out.replace('RPFAIL:', '').strip()


def _allow_frequent_points(run):
    """A Windows 24 óránként egy pontot enged; ez a kapcsoló feloldja."""
    run(['reg', 'add', r'HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SystemRestore',
         '/v', 'SystemRestorePointCreationFrequency', '/t', 'REG_DWORD', '/d', '0', '/f'])


# ------------------------------------------------------------- visszaállítási pont
def create_restore_point(run, log, desc=None):
    """Visszaállítási pont létrehozása (rendszervédelem bekapcsolása fallbackkal,
    24 órás limit feloldása, Checkpoint-Computer + utólagos ellenőrzés).
    Visszatérés: (status, desc) - status: 'ok' | 'ok_unverified' | 'enable_failed' | 'fail'."""
    desc = desc or f"DriverVarázsló_Backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    sysdrv = os.environ.get('SystemDrive', 'C:')
    logging.info("[RESTORE_POINT] Rendszervédelem engedélyezése...")
    log('Rendszervédelem engedélyezése...')
    ok, out = _restore_point_ps(run, RP_ENABLE_PS, RP_ENABLE_TIMEOUT)
    if not ok:
        logging.warning(f"[RESTORE_POINT] Enable-ComputerRestore hiba: {out}")
        log(f'⚠️ Elsőre nem sikerült ({out}) - tartalék út...')
        run(['reg', 'add', r'HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SystemRestore',
             '/v', 'DisableSR', '/t', 'REG_DWORD', '/d', '0', '/f'])
        run(['vssadmin', 'resize', 'shadowstorage', f'/for={sysdrv}', f'/on={sysdrv}', '/maxsize=5%'], timeout=120)
        ok, out = _restore_point_ps(run, RP_ENABLE_PS, RP_ENABLE_TIMEOUT)
        if not ok:
            logging.error(f"[RESTORE_POINT] Rendszervédelem nem kapcsolható be: {out}")
            log(f'❌ Rendszervédelem nem kapcsolható be: {out}')
            return 'enable_failed', desc
    logging.info("[RESTORE_POINT] Rendszervédelem bekapcsolva")
    log('✅ Rendszervédelem bekapcsolva')
    _allow_frequent_points(run)
    log(f'Visszaállítási pont: {desc}')
    ok, out = _restore_point_ps(run, RP_CREATE_PS % desc, RP_CREATE_TIMEOUT)
    if not ok:
        logging.error(f"[RESTORE_POINT] Hiba: {out}")
        log(f'❌ Hiba: {out}')
        return 'fail', desc
    verify = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                  f'(Get-ComputerRestorePoint | Where-Object {{ $_.Description -eq "{desc}" }}).Description'],
                 encoding='utf-8', timeout=RP_ENABLE_TIMEOUT)
    if desc in (verify.stdout or ''):
        logging.info(f"[RESTORE_POINT] Sikeresen létrehozva: {desc}")
        return 'ok', desc
    logging.warning("[RESTORE_POINT] Lefutott, de nem látszik a listában (késleltetett létrehozás?)")
    return 'ok_unverified', desc


def create_restore_point_quick(run, desc):
    """Gyors (nem ellenőrzött) visszaállítási pont - az AutoFix és a kézi törlés/telepítés
    használja, ahol egy elutasított pont nem állítja meg a folyamatot. Visszatérés:
    sikerült-e a parancs.

    A `-ErrorAction SilentlyContinue` mellett a kilépési kód MINDIG 0 volt, tehát a lánc
    akkor is "✅ Visszaállítási pont elkészült"-t írt, ha a Windows elutasította (2026-10-12).
    Most a parancs kimenete (RPOK/RPFAIL) dönt. Időkorlát (2026-12-28): egy beragadt
    kötetárnyékmásolat-szolgáltatás a felügyelet nélküli láncot örökre megállította volna."""
    run(["powershell", "-NoProfile", "-Command",
         'Enable-ComputerRestore -Drive "$($env:SystemDrive)\\" -ErrorAction SilentlyContinue'],
        timeout=RP_ENABLE_TIMEOUT)
    _allow_frequent_points(run)
    ok, out = _restore_point_ps(run, RP_CREATE_PS % desc, RP_CREATE_TIMEOUT)
    if not ok:
        logging.warning(f"[RESTORE_POINT] A gyors visszaállítási pont nem készült el: {out[:300]}")
    return ok
