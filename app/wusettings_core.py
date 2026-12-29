"""Windows Update beállítások (driver-push tiltás/engedélyezés, szüneteltetés,
szolgáltatás-újraindítás, teljes WU-reset) - KÖZÖS mag (GUI + CLI + AutoFix).

Korábban a registry-kulcsok, PowerShell scriptek és a reset-szekvencia két(-három)
példányban éltek (app/gui/wu.py, app/cli/wu.py, app/gui/autofix.py) - most EGY
példányban itt. A kiírás a hívóé: minden hosszabb szekvencia egy log(msg) callbackot
kap (GUI: task_progress emit, CLI: print).

Nem tévesztendő össze az app/wu_core.py-jal: az a WU driver-SZKENNELÉS/TELEPÍTÉS
közös magja, ez pedig a WU-BEÁLLÍTÁSOKÉ.
"""

# === AUTO-IMPORTS ===
import glob
import os
import time
import logging
import shutil
import winreg
from app import tempclean_core
from datetime import datetime, timezone
# === /AUTO-IMPORTS ===


# EGY FELADAT = EGY FÜGGVÉNY (2026-11-03, explicit user decision: „ne legyen, hogy valahol
# megváltoztatom, a fix ugyanazt csinálja, mégis más függvényt hív”). Eddig a szünet
# beírására, törlésére és a szolgáltatás-leállításra 2-3 külön kód élt (PowerShell a fixben,
# Python a gombokban, egy harmadik a driverkeresésben). Most mindenki ezeket hívja:
#   szünet beírása   -> pause_for_days / write_pause_until
#   szünet törlése   -> remove_pause
#   szolg. leállítás -> stop_wu_services;  le + vissza -> restart_wu_services
#   gyorsítótár      -> purge_software_distribution
#   driver-tiltás    -> set_wu_driver_policy
# A régi `WU_PAUSE_REMOVE_PS`, `WU_STOP_SERVICES_PS`, `build_wu_pause_ps` és
# `clear_software_distribution` TÖRÖLVE - ne éleszd újra (`tests/test_wu_settings.py:
# EgyFuggvenyTest` őrzi).

# A szünet feloldása utáni wuauserv-újraindítás (a fix telepítő lába így csinálja; mérve a
# keresésnek nem kell, de terepen bevált, maradt).
WU_RESTART_WUAUSERV_PS = """
Stop-Service wuauserv -Force -ErrorAction SilentlyContinue
Start-Service wuauserv -ErrorAction SilentlyContinue
"""


# Az AUTOFIX ZÁRÓ szüneteltetésének hossza NAPBAN (explicit user decision, 2026-07-31).
# A szerviz a gépeket úgy adja át az ügyfélnek, hogy a Windows Update alapból NE induljon
# el magától: a fix épp most rakott fel egy konzisztens driver-készletet, és a legrosszabb,
# ami történhet, hogy a WU pár nap múlva magától felülírja. A korábbi 7 nap ehhez kevés volt.
# 3650 nap = kb. 10 év, azaz gyakorlatilag "amíg valaki kézzel vissza nem kapcsolja".
# FONTOS, és ezért nem "letiltás": ez SZÜNETELTETÉS, amit a felhasználó bármikor felold a
# Beállítások > Windows Update oldalon a "Frissítések folytatása" gombbal - egy kattintás,
# nem kell hozzá szerviz. A biztonsági frissítések tehát nincsenek véglegesen elvágva, csak
# nem indulnak el maguktól.
AUTOFIX_WU_PAUSE_DAYS = 3650
# A záró szünet, ha a 10 év NINCS bepipálva (explicit user decision, 2026-11-24: *„olyan ne
# legyen h instant folytassa a végén, legyen 1 hét mindig”*). Eddig a fix ilyenkor azonnal
# feloldotta (`resume_wu`, azóta törölve), és a frissen driverezett gép rögtön frissíthetett.
AUTOFIX_WU_PAUSE_SHORT_DAYS = 7


def read_wu_status(run):
    """A WU állapotának nyers tényei - a megjelenítendő szöveget a hívó formázza.
    Visszatérés: dict(policy_disabled, search_disabled, service_disabled, paused_until
    [a BEÁLLÍTOTT szünet, ISO vagy None], effective [a Windows TÉNYLEGES állapota vagy
    None], reboot_flags). A `run` a régi hívási alak miatt maradt (2026-11-03 óta minden
    registryből jön, PowerShell nélkül)."""
    policy_disabled, search_disabled = _driver_policy_state()
    # wuauserv Start: 4 = Disabled (a services.msc „Letiltva”).
    start = _reg_read(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Services\wuauserv', 'Start')
    service_disabled = bool(start and start[0] == 4)
    return {'policy_disabled': policy_disabled, 'search_disabled': search_disabled,
            'service_disabled': service_disabled, 'paused_until': wu_paused_until(),
            'effective': read_effective_state(), 'reboot_flags': wu_reboot_flags()}


def _driver_policy_state():
    """(ExcludeWUDriversInQualityUpdate == 1, SearchOrderConfig == 0) - a két driver-tiltó
    registry-érték, a WU nézet ÉS a beírások visszaolvasása is ezt használja."""
    policy_disabled = False
    search_disabled = False
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate", 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "ExcludeWUDriversInQualityUpdate")
            if val == 1:
                policy_disabled = True
            logging.debug(f"[WU_STATUS] ExcludeWUDriversInQualityUpdate = {val}")
    except (FileNotFoundError, OSError):
        logging.debug("[WU_STATUS] ExcludeWUDriversInQualityUpdate kulcs nem létezik")

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\DriverSearching", 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "SearchOrderConfig")
            if val == 0:
                search_disabled = True
            logging.debug(f"[WU_STATUS] SearchOrderConfig = {val}")
    except (FileNotFoundError, OSError):
        logging.debug("[WU_STATUS] SearchOrderConfig kulcs nem létezik")
    return policy_disabled, search_disabled


def wu_paused_until():
    """A WU-szünet lejárata (ISO string), ha a jövőben van; különben None."""
    paused_until = None
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\WindowsUpdate\UX\Settings", 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "PauseUpdatesExpiryTime")
            if val:
                dt = datetime.strptime(val, "%Y-%m-%dT%H:%M:%SZ")
                if dt > datetime.now(timezone.utc).replace(tzinfo=None):
                    paused_until = val
    except Exception as e:
        logging.debug(f"[WU] PauseUpdatesExpiryTime olvasás/értelmezés sikertelen (nincs szünet beállítva?): {e}")
    return paused_until


def set_wu_driver_policy(run, disabled):
    """A WU driver-letöltést vezérlő két registry-érték beállítása.
    disabled=True: SearchOrderConfig=0 + ExcludeWUDriversInQualityUpdate=1;
    disabled=False: SearchOrderConfig=1 + a policy-érték törlése.
    Visszaad: a VISSZAOLVASOTT állapot egyezik-e a kérttel (2026-10-12; eddig a hívó
    feltétel nélkül "✅ letiltva"-t írt, egy ACL-lel lezárt kulcsnál is)."""
    if disabled:
        run(['reg', 'add', r'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\DriverSearching',
             '/v', 'SearchOrderConfig', '/t', 'REG_DWORD', '/d', '0', '/f'])
        run(['reg', 'add', r'HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate',
             '/v', 'ExcludeWUDriversInQualityUpdate', '/t', 'REG_DWORD', '/d', '1', '/f'])
    else:
        run(['reg', 'add', r'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\DriverSearching',
             '/v', 'SearchOrderConfig', '/t', 'REG_DWORD', '/d', '1', '/f'])
        # ok_codes 1: a kulcs nem létezik - várt eset, ha sosem volt letiltva.
        run(['reg', 'delete', r'HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate',
             '/v', 'ExcludeWUDriversInQualityUpdate', '/f'], ok_codes=(0, 1))
    pol, srch = _driver_policy_state()
    ok = (pol and srch) if disabled else (not pol and not srch)
    if not ok:
        logging.error(f"[WU_SETTINGS] A driver-tiltás visszaolvasva nem egyezik (kért: "
                      f"{'tiltás' if disabled else 'engedélyezés'}; ExcludeWUDrivers=1: {pol}, "
                      f"SearchOrderConfig=0: {srch}).")
    return ok


def set_wu_pause(run, pause=True, days=AUTOFIX_WU_PAUSE_DAYS):
    """A fix telepítő lábának saját WU-keresése köré: pause=True fix (nem hosszabbító)
    szünet mostantól + driver-tiltás; pause=False CSAK a szünet feloldása +
    wuauserv-újraindítás - a DRIVER-TILTÁS BENT MARAD (2026-11-24, explicit user decision):
    az ablak perceiben a Windows eszköztelepítője se hozhasson magától drivert a WU-ról. A
    tiltás a program saját WU-keresését (mérve, 2026-09-27) és -telepítését sem zavarja
    (terep: 3 gépen 8 WU-driver ment fel kézi szkennel `ExcludeWUDriversInQualityUpdate=1`,
    `SearchOrderConfig=0` mellett; bizonyíték: docs/terep/lanc-autofix.md, grep: 2026-11-24).
    Visszatérés: minden lépés visszaolvasva rendben-e.

    A `days` alapértéke AUTOFIX_WU_PAUSE_DAYS (~10 év) - lásd a konstans indoklását."""
    if pause:
        ok = pause_for_days(days, extend=False) is not None
        return set_wu_driver_policy(run, disabled=True) and ok
    ok = remove_pause()
    run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", WU_RESTART_WUAUSERV_PS])
    logging.info("[WU_SETTINGS] Szünet feloldva a fix saját WU-köréhez - a driver-tiltás bent marad.")
    return ok


# =====================================================================
# IDEIGLENES KERESÉSI ABLAK SZÜNETELTETETT WU MELLETT (2026-09-27, mérve)
# =====================================================================
# A MÉRÉS (a fejlesztői gépen, rendszergazdaként, ugyanazzal a Microsoft Update
# ServiceID-vel, amit a program használ):
#     szüneteltetve (a fix 10 éves szünete):        driver 0 db, BÁRMI 0 db
#     a szüneteltetési értékek törlése után:        driver 0 db, BÁRMI 5 db (biztonsági)
#     + a driver-tiltás (Exclude...) törlése után:  driver 0 db, BÁRMI 5 db
# Vagyis a SZÜNETELTETÉS a WUA API keresését is elvakítja (létező frissítéseket tagad le),
# a driver-tiltás a keresésre nem hatott. A fix a keresés előtt mindig feloldott, a KÉZI
# szken viszont soha - tehát minden gépen, amin korábban lefutott a fix, a kézi szken WU-
# része vak volt. Szolgáltatás-újraindítás NEM kellett: az értékek puszta törlése elég volt.
_UX_SETTINGS_KEY = r'SOFTWARE\Microsoft\WindowsUpdate\UX\Settings'
_AU_POLICY_KEY = r'SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
WU_PAUSE_VALUE_NAMES = ('PauseUpdatesExpiryTime', 'PauseUpdatesStartTime',
                        'PauseFeatureUpdatesStartTime', 'PauseFeatureUpdatesEndTime',
                        'PauseQualityUpdatesStartTime', 'PauseQualityUpdatesEndTime')


def _reg_read(root_key, sub, name):
    try:
        with winreg.OpenKey(root_key, sub, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            return winreg.QueryValueEx(k, name)
    except OSError:
        return None


def _reg_write(sub, name, value, vtype):
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, sub, 0,
                            winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as k:
        winreg.SetValueEx(k, name, 0, vtype, value)


def _reg_delete(sub, name):
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub, 0,
                            winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as k:
            winreg.DeleteValue(k, name)
    except FileNotFoundError:
        pass


def open_search_window(marker_path):
    """Ha a WU szüneteltetve van: menti a pontos értékeket (a lemezre is - összeomlás
    esetén a következő indulás innen állít vissza), NoAutoUpdate=1 biztosítékot tesz (a
    fix is így csinálja: a feloldás pillanatában a Windows ne kezdjen magától
    frissíteni), majd törli a szüneteltetést. Nem szüneteltetett gépen None (nincs dolga).
    A visszaállítás a close_search_window dolga - a hívó `finally`-ben hívja."""
    import json
    pause = {}
    for n in WU_PAUSE_VALUE_NAMES:
        v = _reg_read(winreg.HKEY_LOCAL_MACHINE, _UX_SETTINGS_KEY, n)
        if v is not None:
            pause[n] = v[0]
    if not pause:
        logging.info("[WU_WINDOW] A WU nincs szüneteltetve - a keresés változtatás nélkül fut.")
        return None
    noau = _reg_read(winreg.HKEY_LOCAL_MACHINE, _AU_POLICY_KEY, 'NoAutoUpdate')
    state = {'pause': pause, 'noau_prev': noau[0] if noau else None}
    try:
        with open(marker_path, 'w', encoding='utf-8') as f:
            json.dump(state, f)
    except OSError as e:
        # Mentés nélkül NEM nyúlunk hozzá: egy összeomlás után nem tudnánk visszaállítani.
        logging.warning(f"[WU_WINDOW] A visszaállítási mentés nem írható ({e}) - a szüneteltetést "
                        f"nem oldjuk fel, a WU-keresés vak maradhat.")
        return None
    logging.warning(f"[WU_WINDOW] A WU szüneteltetve ({pause.get('PauseUpdatesExpiryTime', '?')}-ig) - "
                    f"a keresés idejére IDEIGLENESEN feloldjuk (mentés: {marker_path}).")
    try:
        _reg_write(_AU_POLICY_KEY, 'NoAutoUpdate', 1, winreg.REG_DWORD)
        for n in pause:
            _reg_delete(_UX_SETTINGS_KEY, n)
    except OSError as e:
        logging.warning(f"[WU_WINDOW] A feloldás részben elbukott ({e}) - azonnali visszaállítás.")
        close_search_window(state, marker_path)
        return None
    return state


def close_search_window(state, marker_path):
    """A pontos előző állapot visszaírása + visszaolvasás. Igaz, ha minden visszaállt."""
    if not state:
        return True
    ok = True
    # CSAK AZT ÍRJUK, AMI ELTÉR: ha a feloldás el sem indult (pl. jog nélkül az első írás
    # elbukott), nincs mit visszaírni - és egy fölösleges írási kísérlet hamis "NEM teljes"
    # hibát adna (mérve 2026-09-27, nem emelt jogú futásnál).
    for n, v in (state.get('pause') or {}).items():
        cur = _reg_read(winreg.HKEY_LOCAL_MACHINE, _UX_SETTINGS_KEY, n)
        if cur and cur[0] == v:
            continue
        try:
            _reg_write(_UX_SETTINGS_KEY, n, v, winreg.REG_SZ)
        except OSError as e:
            ok = False
            logging.error(f"[WU_WINDOW] {n} visszaírása SIKERTELEN: {e}")
    cur = _reg_read(winreg.HKEY_LOCAL_MACHINE, _AU_POLICY_KEY, 'NoAutoUpdate')
    if (cur[0] if cur else None) != state.get('noau_prev'):
        try:
            if state.get('noau_prev') is None:
                _reg_delete(_AU_POLICY_KEY, 'NoAutoUpdate')
            else:
                _reg_write(_AU_POLICY_KEY, 'NoAutoUpdate', int(state['noau_prev']), winreg.REG_DWORD)
        except OSError as e:
            ok = False
            logging.error(f"[WU_WINDOW] A NoAutoUpdate visszaállítása SIKERTELEN: {e}")
    # VISSZAOLVASÁS - a verdikt nem az írás, hanem hogy tényleg ott van-e.
    for n, v in (state.get('pause') or {}).items():
        cur = _reg_read(winreg.HKEY_LOCAL_MACHINE, _UX_SETTINGS_KEY, n)
        if not cur or cur[0] != v:
            ok = False
            logging.error(f"[WU_WINDOW] Visszaolvasva {n} = {cur[0] if cur else None}, várt: {v}")
    cur = _reg_read(winreg.HKEY_LOCAL_MACHINE, _AU_POLICY_KEY, 'NoAutoUpdate')
    if (cur[0] if cur else None) != state.get('noau_prev'):
        ok = False
        logging.error(f"[WU_WINDOW] Visszaolvasva NoAutoUpdate = {cur[0] if cur else None}, "
                      f"várt: {state.get('noau_prev')}")
    if ok:
        logging.info("[WU_WINDOW] A WU szüneteltetése pontosan visszaállítva.")
        try:
            os.remove(marker_path)
        except OSError as e:
            logging.debug(f"[WU_WINDOW] A mentés törlése nem sikerült: {e}")
    else:
        logging.error(f"[WU_WINDOW] A visszaállítás NEM teljes - a mentés megmarad ({marker_path}), "
                      f"a következő induláskor újrapróbáljuk.")
    return ok


def restore_stranded_search_window(marker_path):
    """Induláskor: ha egy keresési ablak nyitva maradt (összeomlás), visszaállítjuk."""
    import json
    if not os.path.exists(marker_path):
        return None
    try:
        with open(marker_path, encoding='utf-8') as f:
            state = json.load(f)
    except Exception as e:
        logging.warning(f"[WU_WINDOW] Nyitva maradt keresési ablak mentése olvashatatlan ({e}) - törölve.")
        try:
            os.remove(marker_path)
        except OSError:
            pass
        return False
    logging.warning("[WU_WINDOW] Egy korábbi WU-keresés ablaka nyitva maradt (összeomlás?) - visszaállítás.")
    return close_search_window(state, marker_path)


# A régi `clear_software_distribution` (rmtree + Remove-Item) 2026-11-03-án TÖRÖLVE: a
# 260 karakternél hosszabb útvonalakon azonnal elbukott (terep: ASUS, 735 729 fájl). Minden
# hívó a `purge_software_distribution`-t használja. Ne éleszd újra.


# =====================================================================
# WU-JAVÍTÁS + A WINDOWS SAJÁT (TÉNYLEGES) ÁLLAPOTA (2026-11-03, explicit user decision)
# =====================================================================
# A FELHASZNÁLÓ KÉRÉSE: minden WU-gomb (szünet, feloldás, driver-tiltás/engedélyezés,
# szolgáltatás-újraindítás) takarítsa ki a beragadt WU-szemetet, rakja rendbe a
# szolgáltatásokat, SOHA ne indítson magától frissítés-keresést, és csak akkor mondja,
# hogy kész, ha a Windows tényleg átvette. Ha ehhez újraindítás kell: 10 mp múlva
# újraindít, és bejelentkezés után a program magától befejezi és ellenőrzi.
#
# MÉRVE (2026-11-03, a fejlesztői gépen, Win10 22H2):
#   - A vezénylő a `UpdatePolicy\PolicyState` kulcsban is tart szünet- és driver-értékeket
#     (QualityUpdatesPaused, PauseQualityUpdatesEndTime, ExcludeWUDrivers). A UX\Settings
#     átírása után ezt sem az UsoSvc+wuauserv újraindítása (60 mp), sem a `UsoClient
#     RefreshSettings` (40 mp) nem frissítette.
#   - VISSZAVONVA (ugyanaznap, terepen, ASUS, 30 napos szünet): a PolicyState-et „a Windows
#     tényleges állapotának” vettem, és ha eltért, „még nem vette át”-ot írtam + újraindítást
#     kértem. A Windows (Beállítások oldal) a szünetet mutatta és betartotta, a PolicyState
#     mégis több újraindítás után is a régit őrizte -> a kiírás hamis volt, és MÉRÉS nélküli
#     feltevésre épült. Az igazság a UX\Settings: ezt írja a Beállítások alkalmazás, és a WU
#     keresése ezt tartja be (mérve 2026-09-27). A PolicyState csak naplózott tájékoztatás.
#   - A régi „Szolgáltatások újraindítása” gomb `wuauclt /detectnow` + `UsoClient
#     StartScan` hívással KERESÉST indított (szüneteltetett gépen is) - ez letöltötte a
#     „szemetet”. A régi szünet-gomb leállította a cryptsvc/bits/UsoSvc szolgáltatást, és
#     csak a wuauservet indította vissza -> a WU „halott” maradt.
_POLICY_STATE_KEY = r'SOFTWARE\Microsoft\WindowsUpdate\UpdatePolicy\PolicyState'
WU_REPAIR_SERVICES = ('UsoSvc', 'wuauserv', 'bits', 'cryptsvc')   # leállítási sorrend
WU_REPAIR_START_ORDER = ('cryptsvc', 'bits', 'wuauserv', 'UsoSvc')
WU_SERVICE_STOP_WAIT = 30          # mp szolgáltatásonként, utána a SAJÁT folyamatát lőjük le
WU_PAUSE_MAX_DAYS = 3650
_ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"

WU_REPAIR_STOP_PS = r"""
$deps = @()
foreach ($n in @(__SERVICES__)) {
  $s = Get-Service -Name $n -ErrorAction SilentlyContinue
  if (-not $s) { Write-Output "STOP|$n|MISSING"; continue }
  foreach ($d in $s.DependentServices) { if ($d.Status -eq 'Running') { $deps += $d.Name } }
  if ($s.Status -eq 'Stopped') { Write-Output "STOP|$n|ALREADY"; continue }
  try { Stop-Service -Name $n -Force -NoWait -ErrorAction Stop } catch { Write-Output ("STOPERR|$n|" + $_.Exception.Message) }
  $sw = [Diagnostics.Stopwatch]::StartNew()
  do { Start-Sleep -Milliseconds 500; $s.Refresh() } while ($s.Status -ne 'Stopped' -and $sw.Elapsed.TotalSeconds -lt __WAIT__)
  if ($s.Status -eq 'Stopped') { Write-Output "STOP|$n|OK"; continue }
  # Beragadt (StopPending): CSAK akkor lőjük le a folyamatát, ha abban egyedül ez a
  # szolgáltatás fut - egy közös svchost lelövése más szolgáltatásokat is megölne.
  $svcPid = [int](Get-CimInstance Win32_Service -Filter "Name='$n'").ProcessId
  $shared = @(Get-CimInstance Win32_Service -Filter "ProcessId=$svcPid").Count
  if ($svcPid -gt 0 -and $shared -eq 1) {
    Stop-Process -Id $svcPid -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2; $s.Refresh()
    Write-Output "STOP|$n|KILLED|$svcPid|$($s.Status)"
  } else { Write-Output "STOP|$n|STUCK|$svcPid|$shared" }
}
Write-Output ('DEPS|' + (($deps | Select-Object -Unique) -join ','))
"""

WU_REPAIR_START_PS = r"""
foreach ($n in @(__SERVICES__)) {
  $s = Get-Service -Name $n -ErrorAction SilentlyContinue
  if (-not $s) { Write-Output "START|$n|MISSING"; continue }
  if ($s.StartType -eq 'Disabled') { Write-Output "START|$n|DISABLED"; continue }
  if ($s.Status -ne 'Running') {
    try { Start-Service -Name $n -ErrorAction Stop } catch { Write-Output ("STARTERR|$n|" + $_.Exception.Message) }
  }
  try { $s.WaitForStatus('Running', [TimeSpan]::FromSeconds(30)) } catch {}
  $s.Refresh(); Write-Output "START|$n|$($s.Status)"
}
"""


def _ps_list(names):
    return ','.join("'" + str(n).replace("'", "''") + "'" for n in names)


def parse_service_lines(out):
    """A STOP/START szkriptek soronkénti protokolljának értelmezése."""
    res = {'stop': {}, 'start': {}, 'errors': [], 'deps': []}
    for ln in (out or '').splitlines():
        parts = ln.strip().split('|')
        if len(parts) < 2:
            continue
        tag = parts[0]
        if tag == 'STOP' and len(parts) >= 3:
            res['stop'][parts[1]] = parts[2]
        elif tag == 'START' and len(parts) >= 3:
            res['start'][parts[1]] = parts[2]
        elif tag in ('STOPERR', 'STARTERR'):
            res['errors'].append(f"{parts[1]}: {'|'.join(parts[2:])}")
        elif tag == 'DEPS':
            res['deps'] = [d for d in parts[1].split(',') if d]
    return res


# A SoftwareDistribution kiürítése. TEREPI HIBA (2026-11-03, ASUS Vivobook Go E1504FA,
# Win10 19045, Build 405, a felhasználó fotója + napló): a gomb 28+ percig állt a
# „gyorsítótár törlése” soron. A naplóból:
#   - a gyorsítótárban 735 729 fájl volt (egy Win11 24H2 csomag, `RollupFix 26100.9711`,
#     kibontva; egy órával korábban 425 929 - a régi gomb keresése közben nőtt),
#   - az útvonalak hosszabbak 260 karakternél: a `shutil.rmtree` és a `Remove-Item` is
#     azonnal `WinError 3`-mal (útvonal nem található) bukott,
#   - utána MINDEN maradék fájlt egyenként `MoveFileEx(DELAY_UNTIL_REBOOT)`-tal próbáltunk
#     ütemezni (mind WinError 3, ~5 fájl/mp) -> ~40 óra. EZ VOLT A HIBA (saját, 2026-11-03).
# Most: a SoftwareDistribution ELEMEIT egy mellette lévő mappába NEVEZZÜK ÁT (azonnali,
# mérve 0,015 mp, a fa mélysége nem számít), a WU így azonnal üres gyorsítótárat lát; a
# félretett fát a Windows `rd /s /q "\\?\..."` parancsa törli a HÁTTÉRBEN (a `\\?\` előtaggal
# a 260 karakteres korlát nem érvényes; mérve 618 karakteres útvonalon is). Fájlonkénti
# Python-törlés és registry-ütemezés nincs.
WU_TRASH_SUFFIX = '.dv-torlendo'


def start_background_delete(run, path):
    """A félretett fa törlése egy LEVÁLASZTOTT, rejtett `rd` folyamattal (túléli a program
    kilépését: a Start-Process gyereke nem a mi folyamatfánk része). Igaz, ha elindult."""
    arg = f'/c rd /s /q "\\\\?\\{path}"'
    ps = (f"Start-Process -FilePath $env:ComSpec -ArgumentList '{arg.replace(chr(39), chr(39) * 2)}' "
          f"-WindowStyle Hidden -ErrorAction Stop; 'OK'")
    logging.info(f"[WU_REPAIR] Háttér-törlés indítása: cmd {arg}")
    res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
              timeout=60, encoding='utf-8')
    ok = 'OK' in (getattr(res, 'stdout', '') or '')
    if not ok:
        logging.error(f"[WU_REPAIR] A háttér-törlés nem indult el (kód={getattr(res, 'returncode', None)}): "
                      f"{(getattr(res, 'stderr', '') or '')[:300]}")
    return ok


def resume_trash_delete(run, root=None):
    """Indításkor: ha egy korábbi kiürítés félretett fáját egy újraindítás félbehagyta
    (a fix lánca a kiürítés után azonnal újraindít), a háttér-törlés folytatódik."""
    root = root or os.path.join(os.environ.get('SYSTEMROOT', r'C:\Windows'), 'SoftwareDistribution')
    trash_root = root + WU_TRASH_SUFFIX
    if not os.path.isdir(trash_root):
        return None
    logging.info(f"[WU_REPAIR] Félretett WU-gyorsítótár maradt ({trash_root}) - a háttér-törlés folytatódik.")
    return start_background_delete(run, trash_root)


def purge_software_distribution(run, root=None):
    """A SoftwareDistribution minden elemének félretétele (átnevezés) + a félretett fa
    háttér-törlése. Ami nem nevezhető át (zárolt), az bent marad, és újraindítási ok.
    Visszatérés: {'ok', 'moved', 'locked' [nevek], 'bg_delete'}."""
    root = root or os.path.join(os.environ.get('SYSTEMROOT', r'C:\Windows'), 'SoftwareDistribution')
    trash_root = root + WU_TRASH_SUFFIX
    moved, locked = [], []
    try:
        entries = os.listdir(root)
    except FileNotFoundError:
        entries = []
    except OSError as e:
        logging.error(f"[WU_REPAIR] A SoftwareDistribution nem olvasható: {e}")
        return {'ok': False, 'moved': 0, 'locked': ['(a mappa nem olvasható)'], 'bg_delete': False}
    if entries:
        batch = os.path.join(trash_root, time.strftime('%Y%m%d-%H%M%S'))
        try:
            os.makedirs(batch, exist_ok=True)
        except OSError as e:
            logging.error(f"[WU_REPAIR] A félretevő mappa nem hozható létre ({batch}): {e}")
            return {'ok': False, 'moved': 0, 'locked': entries, 'bg_delete': False}
        for name in entries:
            try:
                os.rename(os.path.join(root, name), os.path.join(batch, name))
                moved.append(name)
            except OSError as e:
                locked.append(name)
                logging.warning(f"[WU_REPAIR] Nem tehető félre (zárolva?): {name}: {e}")
    logging.info(f"[WU_REPAIR] Gyorsítótár: félretéve {moved}, bent maradt {locked}")
    bg = False
    if os.path.isdir(trash_root):          # a korábbi, félbemaradt háttér-törlést is folytatja
        bg = start_background_delete(run, trash_root)
    return {'ok': not locked, 'moved': len(moved), 'locked': locked, 'bg_delete': bg}


def wu_reboot_flags():
    """A Windows saját „újraindítás kell” jelzői, amelyek a WU működését akasztják.
    (A PendingFileRenameOperations szándékosan nincs itt: sok gépen tartósan nem üres,
    és minden gombnyomásra újraindítást kérne.)"""
    reasons = []
    for sub, text in ((r'SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending',
                       'a Windows egy korábbi frissítés befejezéséhez újraindítást vár (CBS RebootPending)'),
                      (r'SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired',
                       'a Windows Update újraindítást vár (RebootRequired)')):
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub, 0,
                                           winreg.KEY_READ | winreg.KEY_WOW64_64KEY))
            reasons.append(text)
        except OSError:
            pass
    return reasons


def stop_wu_services(run, log):
    """A WU-szolgáltatások (UsoSvc, wuauserv, BITS, cryptsvc) leállítása - a KÖZÖS
    leállítás (gombok, a fix törlő lába, a WU-időtúllépés utáni gyógyítás). Beragadásnál
    a szolgáltatás SAJÁT folyamatát lelövi (közös svchost-ot soha).
    Visszatérés: {'deps' [a leállított, futó függők], 'problems', 'reboot_reasons', 'stop'}."""
    problems, reboot_reasons = [], []
    log('🧹 Windows Update szolgáltatások leállítása (UsoSvc, wuauserv, BITS, cryptsvc)...')
    ps = WU_REPAIR_STOP_PS.replace('__SERVICES__', _ps_list(WU_REPAIR_SERVICES)).replace(
        '__WAIT__', str(WU_SERVICE_STOP_WAIT))
    res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
              timeout=WU_SERVICE_STOP_WAIT * len(WU_REPAIR_SERVICES) + 60, encoding='utf-8')
    stop = parse_service_lines(getattr(res, 'stdout', '') or '')
    logging.info(f"[WU_REPAIR] Leállítás: {stop['stop']} | futó függők: {stop['deps']} | hibák: {stop['errors']}")
    for n, st in stop['stop'].items():
        if st == 'KILLED':
            log(f'  ⚠️ {n} beragadt leállítás közben - a folyamata le lett lőve.')
        elif st == 'STUCK':
            log(f'  ⚠️ {n} nem állt le (közös folyamatban fut, nem lőhető le) - újraindítás kell.')
            reboot_reasons.append(f'a(z) {n} szolgáltatás beragadt, nem állt le')
    if not stop['stop']:
        logging.error(f"[WU_REPAIR] A leállító szkript nem adott választ (kód={getattr(res, 'returncode', None)}).")
        problems.append('a szolgáltatások leállítása nem ellenőrizhető')
    return {'deps': stop['deps'], 'problems': problems, 'reboot_reasons': reboot_reasons,
            'stop': stop['stop']}


def restart_wu_services(run, log):
    """Le + vissza, takarítás NÉLKÜL (a driverkeresés WU-időtúllépése után gyógyít).
    Keresést nem indít. Visszatérés: a problémák listája (üres = minden fut)."""
    stop = stop_wu_services(run, log)
    return stop['problems'] + _repair_start_services(run, log, stop['deps'])


def repair_wu(run, log, full_reset=False, catroot2=False):
    """A KÖZÖS WU-javítás, minden WU-gomb ezt futtatja (keresést SOHA nem indít, a szünet-
    és driver-beállításhoz NEM nyúl):
      1. UsoSvc, wuauserv, bits, cryptsvc leállítása (beragadásnál a saját folyamatuk lelövése),
      2. a SoftwareDistribution (beragadt letöltések, WU-adatbázis) kiürítése: az elemek
         félretétele átnevezéssel + háttér-törlés; a zárolt maradék újraindítási ok
         (a befejező lépés üríti),
      3. full_reset: catroot2 átnevezése, WU DLL-ek újraregisztrálása, winsock reset,
      4. a szolgáltatások (és a leállított függőik) visszaindítása MINDIG (`finally`), visszaolvasva.
    `catroot2=True` full_reset nélkül: csak az átnevezés (az újraindítás utáni befejezés pótolja,
    ha előtte nem sikerült).
    Visszatérés: {'services_ok', 'problems', 'cache', 'reboot_reasons', 'carry' (hibák, amiket az
    újraindítás utáni ellenőrzés már nem lát: át kell vinni), 'catroot2_failed' (None = nem volt sorra)}."""
    stop = stop_wu_services(run, log)
    problems, reboot_reasons = list(stop['problems']), list(stop['reboot_reasons'])
    cache = {'ok': False, 'moved': 0, 'locked': [], 'bg_delete': False}
    carry, catroot2_failed = [], None
    try:
        cache = _repair_cleanup(run, log, problems, reboot_reasons)
        if full_reset or catroot2:
            err = rename_catroot2(run, log, stop['deps'])
            catroot2_failed = bool(err)
            if err:
                problems.append(err)
        if full_reset:
            _reregister_wu_dlls(run, log)
            r = run('netsh winsock reset', shell=True, timeout=60)
            if getattr(r, 'returncode', 1) == 0:
                reboot_reasons.append('a winsock reset csak újraindítás után lép életbe')
            else:
                carry.append(WINSOCK_FAILED)
                problems.extend(carry)
    finally:
        # A szolgáltatásokat MINDIG visszaindítjuk (hiba / megszakítás után is) - leállítva
        # hagyni őket volt a régi „megölte a WU-t” hiba.
        start_problems = _repair_start_services(run, log, stop['deps'])
        problems.extend(start_problems)
    services_ok = not problems
    if services_ok:
        log('  ✅ A szolgáltatások futnak.')
    return {'services_ok': services_ok, 'problems': problems, 'cache': cache,
            'reboot_reasons': reboot_reasons, 'carry': carry, 'catroot2_failed': catroot2_failed}


CATROOT2_TRIES = 3
WINSOCK_FAILED = 'a winsock reset nem sikerült'


def rename_catroot2(run, log, deps):
    """A catroot2 félretétele (a Windows újraépíti). A cryptsvc-t bármelyik aláírás-ellenőrzés
    visszaindítja, és akkor nyitva tartja a mappát: a gyorsítótár kiürítése alatt ez megtörténhet
    (terep: `[WinError 5]`, pedig a leállítás OK volt). Ezért KÖZVETLENÜL előtte újra leállítjuk, és
    háromszor próbáljuk. A leállított függők a `deps` listába kerülnek, hogy visszainduljanak.
    Visszatérés: hibaszöveg, vagy None."""
    folder = os.path.join(os.environ.get('SYSTEMROOT', r'C:\Windows'), 'System32', 'catroot2')
    if not os.path.exists(folder):
        logging.info("[WU_REPAIR] Nincs catroot2 mappa - a Windows indításkor létrehozza.")
        log('  ✅ catroot2: nincs mit félretenni (a Windows létrehozza).')
        return None
    for old in glob.glob(glob.escape(folder) + '.bak*'):
        logging.warning(f"[WU_REPAIR] A korábbi félretett catroot2 törlése: {old}")
        shutil.rmtree(old, ignore_errors=True)
    bak, n = folder + '.bak', 1
    while os.path.exists(bak):          # nem törölhető: az új mentés más nevet kap
        n += 1
        bak = f'{folder}.bak{n}'
    ps = WU_REPAIR_STOP_PS.replace('__SERVICES__', _ps_list(['cryptsvc'])).replace('__WAIT__', str(WU_SERVICE_STOP_WAIT))
    err = None
    for i in range(1, CATROOT2_TRIES + 1):
        res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                  timeout=WU_SERVICE_STOP_WAIT + 60, encoding='utf-8')
        stop = parse_service_lines(getattr(res, 'stdout', '') or '')
        deps.extend(d for d in stop['deps'] if d not in deps)
        try:
            os.rename(folder, bak)
            logging.info(f"[WU_REPAIR] catroot2 -> {bak} ({i}. próba, cryptsvc: {stop['stop'].get('cryptsvc')})")
            log('  ✅ catroot2 félretéve (a Windows újraépíti).')
            return None
        except OSError as e:
            err = e
            logging.warning(f"[WU_REPAIR] catroot2 átnevezése, {i}. próba: {e} (cryptsvc: {stop['stop']}, {stop['errors']})")
            time.sleep(1)
    log(f'  ⚠️ catroot2 nem tehető félre ({err}).')
    return f'a catroot2 mappa zárolva, nem tehető félre ({getattr(err, "strerror", None) or err})'


# A `regsvr32 /s` kódjai: 0 = kész, 4 = a fájlnak nincs regisztrálható része (az újabb Windowsok WU
# DLL-jeinél szokásos, nem hiba), minden más bukás.
def _reregister_wu_dlls(run, log):
    sys32 = os.path.join(os.environ.get('SYSTEMROOT', r'C:\Windows'), 'System32')
    done, bad = 0, []
    for dll in ('wuaueng.dll', 'wuapi.dll', 'wups.dll', 'wups2.dll', 'wuwebv.dll', 'wucltux.dll'):
        fp = os.path.join(sys32, dll)
        if not os.path.exists(fp):
            continue
        rc = getattr(run(f'regsvr32.exe /s "{fp}"', shell=True, ok_codes=(0, 3, 4, 5), timeout=60), 'returncode', -1)
        logging.info(f"[WU_REPAIR] regsvr32 {dll}: kód={rc}")
        if rc == 0:
            done += 1
        elif rc != 4:
            bad.append(f'{dll} (kód {rc})')
    log(f"  {'⚠️' if bad else '✅'} WU DLL-ek: {done} újraregisztrálva"
        + (f", nem sikerült: {', '.join(bad)}." if bad else ', a többit ez a Windows nem igényli.'))


def _repair_cleanup(run, log, problems, reboot_reasons):
    """A repair_wu gyorsítótár-ürítése (a leállított szolgáltatások mellett)."""
    log('🧹 Beragadt letöltések és WU-gyorsítótár (SoftwareDistribution) kiürítése...')
    cache = purge_software_distribution(run)
    bg = ('a régi gyorsítótár törlése a háttérben fut' if cache['bg_delete']
          else 'a régi gyorsítótár törlése NEM indult el - lásd a naplót')
    if cache['ok']:
        log(f"  ✅ Gyorsítótár kiürítve ({cache['moved']} elem félretéve; {bg}).")
    else:
        log(f"  ⏳ Zárolva, bent maradt: {', '.join(cache['locked'][:5])} - újraindítás után a program "
            f"kiüríti. ({cache['moved']} elem félretéve; {bg}.)")
        reboot_reasons.append(f"a WU-gyorsítótár egy része zárolva ({', '.join(cache['locked'][:3])}) - "
                              f"újraindítás után üríthető")
    if not cache['bg_delete'] and cache['moved']:
        problems.append('a félretett régi WU-gyorsítótár háttér-törlése nem indult el (a WU-t nem akadályozza)')
    return cache


def _repair_start_services(run, log, deps):
    """A szolgáltatások (és a leállított függőik) visszaindítása, visszaolvasva.
    Visszatérés: a problémák listája (üres = mind fut)."""
    log('▶️ Szolgáltatások visszaindítása (frissítés-keresést NEM indítunk)...')
    names = list(WU_REPAIR_START_ORDER) + [d for d in deps if d not in WU_REPAIR_START_ORDER]
    ps = WU_REPAIR_START_PS.replace('__SERVICES__', _ps_list(names))
    res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
              timeout=30 * len(names) + 60, encoding='utf-8')
    start = parse_service_lines(getattr(res, 'stdout', '') or '')
    logging.info(f"[WU_REPAIR] Indítás: {start['start']} | hibák: {start['errors']}")
    problems = []
    for n in names:
        st = start['start'].get(n)
        if st == 'Running':
            continue
        if st == 'DISABLED':
            msg = f'a(z) {n} szolgáltatás LE VAN TILTVA (services.msc) - a program nem kapcsolja vissza'
        elif st is None:
            msg = f'a(z) {n} szolgáltatás állapota nem ellenőrizhető'
        else:
            msg = f'a(z) {n} szolgáltatás nem indult el (állapot: {st})'
        problems.append(msg)
        log(f'  ⚠️ {msg}')
    return problems


# --- Win 11 frissítés javítása (2026-11-23, explicit user decision) ---
# Terep: ThinkPad T14, a Win 10 -> 11 funkciófrissítés „Hiba történt … 0x80070002” (fájl nem
# található) egy félbeszakadt Installation Assistant után. A gomb 10 év WU-szünetet ír (a
# technikus a Telepítési segéddel frissít, közben a WU ne kezdjen bele a sajátjába - explicit
# user decision), majd a teljes WU-reset UTÁN sorban: a félbemaradt telepítő maradékának törlése,
# a komponenstár javítása (DISM), a rendszerfájlok ellenőrzése (sfc). A személyes fájlokhoz,
# programokhoz, beállításokhoz egyik sem nyúl; formázás, újratelepítés nincs.
UPGRADE_LEFTOVER_DIRS = ('$WINDOWS.~BT', '$WINDOWS.~WS')
UPGRADE_DELETE_TIMEOUT = 900      # mp parancsonként (rd / takeown / icacls)
DISM_RESTORE_TIMEOUT = 7200       # szokásosan 10-30 perc; lassú HDD-n is bőven
SFC_TIMEOUT = 7200


def _rd_tree(run, path):
    # \\?\: a 260 karakternél hosszabb útvonal is törlődik (mint a WU-gyorsítótárnál).
    run(f'rd /s /q "\\\\?\\{path}"', shell=True, timeout=UPGRADE_DELETE_TIMEOUT, ok_codes=(0, 2, 5, 32, 145))


def remove_upgrade_leftovers(run, log, sys_drive=None):
    """A félbemaradt funkciófrissítés telepítőjének maradéka (a rendszermeghajtó gyökerén
    a `$WINDOWS.~BT` és a `$WINDOWS.~WS`, MÁS NEM) törlése. Ami a sima `rd` után megmaradt
    (a telepítő más tulajdonossal hagyja), azt a közös `tempclean_core.remove_tree` viszi el
    (2026-12-28 óta: a korábbi közvetlen `takeown /R` + `icacls /T` a mappában lévő linkeken át az
    élő rendszer jogait is átírhatta). A verdikt a visszaolvasás.
    Visszatérés: a problémák listája (üres = nincs maradék)."""
    root = (sys_drive or os.environ.get('SystemDrive') or 'C:').rstrip('\\/') + '\\'
    problems = []
    for name in UPGRADE_LEFTOVER_DIRS:
        path = os.path.join(root, name)
        if not os.path.exists(path):
            logging.info(f"[WU_UPGRADE] {path} nincs a gépen - nincs mit törölni.")
            continue
        logging.warning(f"[WU_UPGRADE] Törlés: {path} (a félbemaradt frissítés telepítőjének maradéka)")
        log(f'🧹 {name} törlése (a félbemaradt frissítés telepítőjének maradéka)...')
        _rd_tree(run, path)
        if os.path.exists(path):
            tempclean_core.remove_tree(run, path)
        if os.path.exists(path):
            msg = (f'a {name} nem törölhető teljesen (zárolva - fut a Windows telepítője?); '
                   f'újraindítás után nyomd meg újra a gombot')
            logging.error(f"[WU_UPGRADE] {path} a jog-átvétel után is megmaradt.")
            log(f'  ⚠️ {msg[0].upper() + msg[1:]}.')
            problems.append(msg)
        else:
            logging.info(f"[WU_UPGRADE] {path} törölve (visszaolvasva).")
            log(f'  ✅ {name} törölve.')
    return problems


def _output_lines(out):
    """A kimenet értelmes sorai, a %-os folyamatjelző töredékek nélkül (a DISM és az sfc
    a haladást \\r-rel írja egy sorba)."""
    return [ln.strip() for ln in (out or '').replace('\r', '\n').split('\n')
            if ln.strip() and '%' not in ln]


def dism_restore_health(run, log):
    """A Windows komponenstár javítása (`DISM /Online /Cleanup-Image /RestoreHealth`): a
    sérült rendszer-komponenseket a Windows Update-ről tölti le újra. A verdikt a kilépési
    kód ÉS a DISM sikerüzenete. Visszatérés: a problémák listája."""
    from app.common import CMD_TIMEOUT_RETURNCODE
    log('🩺 A Windows komponenstár javítása (DISM /RestoreHealth, 10-30 perc; '
        'a hiányzó részeket a Windows Update-ről tölti le)...')
    logging.warning("[WU_UPGRADE] DISM /Online /Cleanup-Image /RestoreHealth INDUL")
    res = run(['dism', '/English', '/Online', '/Cleanup-Image', '/RestoreHealth'], timeout=DISM_RESTORE_TIMEOUT)
    rc = getattr(res, 'returncode', -1)
    lines = _output_lines(getattr(res, 'stdout', ''))
    ok = rc == 0 and any('completed successfully' in ln.lower() for ln in lines)
    err = next((i for i, ln in enumerate(lines) if ln.lower().startswith('error')), None)
    detail = ' '.join(lines[err:err + 2] if err is not None else lines[-2:])[:300]
    logging.info(f"[WU_UPGRADE] DISM /RestoreHealth vége: rc={rc}, ok={ok}, kimenet: {detail}")
    if ok:
        log('  ✅ A komponenstár javítása sikeresen lefutott (DISM).')
        return []
    why = 'időtúllépés' if rc == CMD_TIMEOUT_RETURNCODE else (detail or f'kód {rc}')
    msg = f'a DISM /RestoreHealth nem sikerült: {why}'
    log(f'  ⚠️ {msg[0].upper() + msg[1:]}')
    return [msg]


def run_sfc(run, log):
    """Rendszerfájl-ellenőrzés (`sfc /scannow`): a sérült Windows-fájlokat a komponenstárból
    cseréli. Az sfc a csőbe UTF-16-ban ír (mérve 2026-11-23). A kilépési kódjainak nincs
    hivatalos táblája, ezért saját ✅-t nem adunk: az sfc SAJÁT záró mondatát írjuk ki;
    hibának csak a nem nulla kód, az időtúllépés és a néma futás számít.
    Visszatérés: a problémák listája."""
    from app.common import CMD_TIMEOUT_RETURNCODE
    log('🩺 Rendszerfájlok ellenőrzése (sfc /scannow, 10-20 perc; csak a Windows saját fájljait nézi)...')
    logging.warning("[WU_UPGRADE] sfc /scannow INDUL")
    res = run(['sfc', '/scannow'], timeout=SFC_TIMEOUT, encoding='utf-16-le')
    rc = getattr(res, 'returncode', -1)
    raw = (getattr(res, 'stdout', '') or '').replace('\r', '\n').split('\n')
    last_pct = max((i for i, ln in enumerate(raw) if '%' in ln), default=-1)
    said = ' '.join(ln.strip() for ln in raw[last_pct + 1:] if ln.strip())[:300]
    logging.info(f"[WU_UPGRADE] sfc vége: rc={rc}, üzenete: {said or '(nincs)'}")
    if rc == 0 and said:
        log(f'  ℹ️ Az sfc eredménye: {said}')
        return []
    why = 'időtúllépés' if rc == CMD_TIMEOUT_RETURNCODE else f"{said or 'nem adott kimenetet'} (kód {rc})"
    msg = f'sfc: {why}'
    log(f'  ⚠️ {msg}')
    return [msg]


def repair_feature_update(run, log, check_cancel=None, deep=False):
    """A „Win 11 frissítés javítása” gomb lépései a teljes WU-reset UTÁN, sorban:
    telepítő-maradék, és ha `deep` (jelölőnégyzet, alapból KI - explicit user decision,
    2026-11-23: *„önmagában az első 2 lépés ami pár perc lenne nem lenne elég?”*) DISM + sfc
    (+15-45 perc; a Telepítési segéd a rendszerfájlokat amúgy is lecseréli).
    Megszakításkor a még el nem kezdett lépések kimaradnak (a futót nem lőjük le: egy
    félbehagyott DISM sérült Windowst hagyhat).
    Visszatérés: a problémák listája (az újraindítás utáni jelentésbe is átkerül)."""
    problems = []
    steps = [('a telepítő-maradék törlése', lambda: remove_upgrade_leftovers(run, log))]
    if deep:
        steps += [('a DISM /RestoreHealth', lambda: dism_restore_health(run, log)),
                  ('az sfc /scannow', lambda: run_sfc(run, log))]
    else:
        logging.info("[WU_UPGRADE] DISM /RestoreHealth és sfc /scannow kihagyva (a jelölőnégyzet nincs bepipálva).")
        log('ℹ️ DISM és sfc kihagyva (nincs bepipálva a „Rendszerfájl-javítás is”).')
    for step, fn in steps:
        if check_cancel and check_cancel():
            logging.warning(f"[WU_UPGRADE] Megszakítás kérve - kimarad: {step}")
            log(f'⏹️ Megszakítva - kimarad: {step}.')
            problems.append(f'megszakítva, kimaradt: {step}')
            continue
        problems.extend(fn())
    log('ℹ️ Újraindítás után: a frissen letöltött Windows 11 Telepítési segéd. Ha elakad, vagy a Windows '
        'Update-ből frissítenél: előbb a szünet feloldása (Beállítások > Windows Update > „Frissítések '
        'folytatása”). Végső út: a Win 11 ISO setup.exe-je („fájlok és alkalmazások megtartása”).')
    return problems


def _parse_iso(val):
    try:
        return datetime.strptime(val, _ISO_FMT)
    except (TypeError, ValueError):
        return None


def read_effective_state():
    """A Windows Update-vezénylő belső PolicyState-je, CSAK NAPLÓZÁSHOZ (nem verdikt, lásd a
    fenti VISSZAVONVA bekezdést), vagy None, ha nem olvasható.
    {'paused_until': ISO|None, 'exclude_drivers': bool|None}"""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _POLICY_STATE_KEY, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            def q(n):
                try:
                    return winreg.QueryValueEx(k, n)[0]
                except OSError:
                    return None
            paused, end, excl = q('QualityUpdatesPaused'), q('PauseQualityUpdatesEndTime'), q('ExcludeWUDrivers')
    except OSError as e:
        logging.info(f"[WU_STATUS] PolicyState nem olvasható ({e}) - a tényleges állapot nem ellenőrizhető.")
        return None
    paused_until = None
    if paused == 1:
        dt = _parse_iso(end)
        if dt is None or dt > datetime.now(timezone.utc).replace(tzinfo=None):
            paused_until = end or '?'
    st = {'paused_until': paused_until, 'exclude_drivers': (excl == 1) if excl is not None else None}
    logging.debug(f"[WU_STATUS] PolicyState: QualityUpdatesPaused={paused}, End={end}, ExcludeWUDrivers={excl}")
    return st


def desired_state():
    """Amit a program (vagy a felhasználó) BEÁLLÍTOTT: a UX\\Settings szünete és a házirend."""
    return {'paused_until': wu_paused_until(), 'exclude_drivers': _driver_policy_state()[0]}


def _day(v):
    return (v or '')[:10] or None


def pause_end_for(days, extend):
    """A szünet új lejárata (UTC, naive). extend=True: egy még érvényes szünethez adódik
    (a „+1 hét” gomb halmozható); különben mostantól számol."""
    days = int(days)
    now = datetime.now(timezone.utc).replace(tzinfo=None).replace(microsecond=0)
    base = now
    if extend:
        cur = _parse_iso(wu_paused_until())
        if cur and cur > now:
            base = cur
    from datetime import timedelta
    return base + timedelta(days=days)


def write_pause_until(end_dt):
    """A szünet beírása a UX\\Settings alá (ugyanazok az értékek, amiket a Beállítások
    alkalmazás ír), visszaolvasva. Visszatérés: a lejárat ISO-ban, vagy None (bukás)."""
    end = end_dt.strftime(_ISO_FMT)
    start = datetime.now(timezone.utc).strftime(_ISO_FMT)
    logging.info(f"[WU_SETTINGS] Szünet beírása: {start} -> {end}")
    try:
        for n in ('PauseUpdatesExpiryTime', 'PauseFeatureUpdatesEndTime', 'PauseQualityUpdatesEndTime'):
            _reg_write(_UX_SETTINGS_KEY, n, end, winreg.REG_SZ)
        for n in ('PauseUpdatesStartTime', 'PauseFeatureUpdatesStartTime', 'PauseQualityUpdatesStartTime'):
            _reg_write(_UX_SETTINGS_KEY, n, start, winreg.REG_SZ)
    except OSError as e:
        logging.error(f"[WU_SETTINGS] A szünet beírása SIKERTELEN: {e}")
        return None
    if wu_paused_until() != end:
        logging.error(f"[WU_SETTINGS] A szünet visszaolvasva nem egyezik (várt: {end}, olvasott: {wu_paused_until()}).")
        return None
    return end


def pause_for_days(days, extend=False):
    """A szünet beírása N napra - a KÖZÖS belépési pont (gombok, CLI, a fix A és B lába).
    Visszatérés: a lejárat ISO-ban, vagy None (bukás, visszaolvasva)."""
    return write_pause_until(pause_end_for(days, extend))


def remove_pause():
    """A szünet törlése a UX\\Settings alól, visszaolvasva. Igaz, ha nincs érvényes szünet."""
    for n in WU_PAUSE_VALUE_NAMES:
        try:
            _reg_delete(_UX_SETTINGS_KEY, n)
        except OSError as e:
            logging.error(f"[WU_SETTINGS] {n} törlése SIKERTELEN: {e}")
    left = wu_paused_until()
    if left:
        logging.error(f"[WU_SETTINGS] A szünet törlése után még érvényes: {left}")
    return left is None


def describe_state(desired):
    """Rövid emberi összefoglaló a BEÁLLÍTOTT (visszaolvasott) állapotról - ezt használja
    a Windows Update, és ezt mutatja a Beállítások oldal is."""
    pu = _day(desired.get('paused_until'))
    pause = f'szüneteltetve {pu}-ig' if pu else 'NINCS szüneteltetve'
    drv = 'driver-frissítés LETILTVA' if desired.get('exclude_drivers') else 'driver-frissítés engedélyezve'
    return f"{pause} · {drv}"


# --- Újraindítás utáni befejezés (a feladat a következő bejelentkezéskor indítja a programot) ---
WU_PENDING_FILE = 'wu_pending.json'


def _pending_path():
    from app.common import _app_data_dir
    return os.path.join(_app_data_dir(), WU_PENDING_FILE)


def save_pending(action, desired, carry=None, catroot2=None):
    """A befejezésre váró művelet: mit kért a technikus, és mikor (a falióra-idő az
    újraindulás felismeréséhez kell: bootidő = most - uptime). carry: az újraindítás előtti
    lépések hibái (DISM, sfc, winsock) - a befejező jelentés is kiírja őket. catroot2: nem volt
    félretehető, a befejezés újra megpróbálja (None = most nem volt sorra). Egy még be nem fejezett kérés hibái megmaradnak."""
    import json
    old = load_pending() or {}
    old_carry = list(old.get('carry') or [])
    if catroot2 is not None:        # most teljes reset futott: a korábbi winsock-hiba helyére a mostani lép
        old_carry = [c for c in old_carry if c != WINSOCK_FAILED]
    data = {'action': action, 'paused_until': desired.get('paused_until'),
            'exclude_drivers': bool(desired.get('exclude_drivers')), 'saved_at': time.time(),
            'carry': list(dict.fromkeys(old_carry + list(carry or []))),
            'catroot2': bool(old.get('catroot2')) if catroot2 is None else bool(catroot2)}
    p = _pending_path()
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)
    logging.info(f"[WU_PENDING] Befejezésre vár újraindítás után: {data}")


def load_pending():
    import json
    try:
        with open(_pending_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except FileNotFoundError:
        return None
    except Exception as e:
        logging.error(f"[WU_PENDING] A befejezésre váró WU-művelet olvashatatlan ({e}) - eldobva.")
        clear_pending()
        return None


def clear_pending():
    try:
        os.remove(_pending_path())
    except FileNotFoundError:
        pass
    except OSError as e:
        logging.error(f"[WU_PENDING] A befejezés-jelző nem törölhető: {e}")


def rebooted_since(saved_at, now=None, uptime=None):
    """Igaz, ha a mentés óta újraindult a gép (a mostani boot ideje későbbi a mentésnél).
    Ismeretlen uptime-nál None (nem eldönthető)."""
    if uptime is None:
        from app.win32 import system_uptime_seconds
        uptime = system_uptime_seconds()
    if uptime is None or not saved_at:
        return None
    now = time.time() if now is None else now
    return (now - uptime) > float(saved_at)


def reassert_pending(run, pending, log):
    """Újraindítás után: ha a beállítás közben elveszett (pl. a Windows kitörölte), újra
    beírjuk pontosan azt, amit a technikus kért. Igaz, ha a beállítás a helyén van."""
    ok = True
    want = pending.get('paused_until')
    have = wu_paused_until()
    if want and have != want:
        dt = _parse_iso(want)
        if dt and dt > datetime.now(timezone.utc).replace(tzinfo=None):
            log(f'  ↻ A szünet beállítása elveszett - újra beírva ({want[:10]}-ig).')
            ok = write_pause_until(dt) is not None and ok
    elif not want and have:
        log('  ↻ A szünet újra megjelent - újra feloldva.')
        ok = remove_pause() and ok
    if bool(pending.get('exclude_drivers')) != _driver_policy_state()[0]:
        log('  ↻ A driver-beállítás eltért - újra beírva.')
        ok = set_wu_driver_policy(run, disabled=bool(pending.get('exclude_drivers'))) and ok
    return ok
