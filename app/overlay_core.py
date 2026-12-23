"""Injektáló overlay-programok (RivaTuner Statistics Server, MSI Afterburner) kikapcsolása
induláskor.

MIÉRT (explicit user decision, 2026-11-29: *„a program indulaskor nezze meg, hogy az RTSS
meg az msi afterburner elindul-e automatikusan a rendszerrel, ha igen akkor vegye ki h ne
induljon és ennyi!”*, a futó példány leállításával együtt):
  - 2026-09-18: a RivaTuner `RTSSHooks64.dll`-je a WebView2-be injektálva üres (fehér)
    felületet okozott (minidump, CLAUDE.md 10. fejezet).
  - 2026-11-28 (a fejlesztő gépe, ASRock B550 + RX 6600, Build 442): ugyanez a fix
    LÁNCÁT ölte meg - a záró láb ablaka fehér lett, a dump modullistájában ott volt az
    `RTSSHooks64.dll`; a félbemaradt lánc után indított második fix felülírta a mentést.
    Az RTSS saját ütemezett feladattal (`\\RTSS`, `RTSS.exe /s`) indult minden
    bejelentkezéskor, az Afterburner "Start with Windows" kapcsolójától függetlenül.
    Utána RTSS nélkül a fix végigért, és a PUBG is elindult (előtte fekete kép).

Mit csinál (emelt jogon, a felület indulása ELŐTT):
  1. Ha a két program egyike sincs telepítve (a szokásos mappák), semmit (gyors út).
  2. Az automatikus indításukat adó ÜTEMEZETT FELADATOKAT letiltja (`Disable-ScheduledTask`),
     visszaolvasva. Ez a MÉRT forrás. A Run-kulcsos / Indítópult-bejegyzéseket csak
     MEGNEVEZI (WARNING), nem nyúl hozzájuk - nincs rájuk mérésünk.
  3. A futó példányokat leállítja (`Stop-Process -Force`), visszaolvasva - az
     automatikus indulás kikapcsolása az aktuális munkamenetben nem segítene.
2026-12-05 ÓTA SZŰKÍTVE (explicit user decision: *„az, hogy fut a programom és nem futhat
mellette az msi afterburner az egy kicsit fos”*, *„csinaljuk meg h a kettő megéljen egymás
mellett!”*, *„fix idejere legyen letiltva az rtss is”*). Mérve a fejlesztő gépén (RTX 5070,
bekapcsolt OSD): 10 WebView2-indításból (5 GPU-driverrel, 5 szoftveres WARP-pal) egy sem
omlott össze; a két terepi fehér ablak driver nélkül / driver-csere közben jött. Ezért:
  - normál indítás működő GPU-driverrel: SEMMIT nem csinál (az Afterburner fut tovább);
  - a fix lábain (`--resume-*`) és ha nincs rendes GPU-driver: a futó példányt leállítja,
    az automatikus indításhoz nem nyúl (`run_at_startup`);
  - az 1 kattintásos fix elején letiltja az automatikus indítást + leállít (`fix_disable`,
    a letiltott feladatok nevét `overlay_fix_tiltas.json`-ba írja), a záró jelentés előtt
    CSAK azt kapcsolja vissza, amit ő tiltott le (`fix_restore`, visszaolvasva).
Visszavont: a 2026-11-29-i „minden indításkor letilt, soha nem kapcsol vissza” változat.

Tiszta mag: a futtató `run` paraméter (tesztből csonkolható)."""

import json
import logging
import os
import re
import sys

from app.common import PS_TASK_STATE, _ps_quote

# A telepítési mappák (a gyors úthoz): ha egyik sincs meg, PowerShell sem indul.
OVERLAY_INSTALL_DIRS = (
    r'%ProgramFiles(x86)%\RivaTuner Statistics Server',
    r'%ProgramFiles%\RivaTuner Statistics Server',
    r'%ProgramFiles(x86)%\MSI Afterburner',
    r'%ProgramFiles%\MSI Afterburner',
)
# Folyamatnevek (kiterjesztés nélkül), amiket leállítunk. Az EncoderServer az RTSS része.
OVERLAY_PROCESSES = ('RTSS', 'RTSSHooksLoader64', 'RTSSHooksLoader', 'EncoderServer',
                     'MSIAfterburner')
# Az ütemezett feladat / Run-bejegyzés célja (regex, kis-nagybetű mindegy).
OVERLAY_EXE_RE = r'(\\|^|")(RTSS|MSIAfterburner)\.exe'
OVERLAY_TIMEOUT = 60
# A fix által letiltott feladatok listája (a lánc lábai külön folyamatok, ezért fájlban).
FIX_STATE_FILE = 'overlay_fix_tiltas.json'
# A „nincs rendes GPU-driver” jele: a kijelző a Windows alap-driverén fut.
BASIC_DISPLAY_INFS = ('display.inf', 'basicdisplay.inf')

_PS = r"""
$ErrorActionPreference = 'Continue'
$re = '__RE__'
__STATE__
if ($__DISABLE__) { try {
  foreach ($t in @(Get-ScheduledTask -ErrorAction Stop)) {
    $exe = (@($t.Actions) | ForEach-Object { [string]$_.Execute }) -join ';'
    if ($exe -notmatch $re) { continue }
    $before = DvTaskState $t
    $err = ''
    if ($before -ne 'Disabled') {
      try { Disable-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath -ErrorAction Stop | Out-Null }
      catch { $err = $_.Exception.Message }
    }
    $after = DvTaskState (Get-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath -ErrorAction SilentlyContinue)
    'TASK|' + $t.TaskPath + $t.TaskName + '|' + $before + '|' + $after + '|' + $exe + '|' + $err
  }
} catch { 'TASKERR|' + $_.Exception.Message }
foreach ($k in 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run',
               'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run',
               'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run') {
  $p = Get-ItemProperty $k -ErrorAction SilentlyContinue
  if (-not $p) { continue }
  foreach ($n in $p.PSObject.Properties) {
    if ($n.Name -like 'PS*') { continue }
    if ([string]$n.Value -match $re) { 'RUNKEY|' + $k + '|' + $n.Name + '|' + [string]$n.Value }
  }
} }
foreach ($pn in @(__PROCS__)) {
  foreach ($pr in @(Get-Process -Name $pn -ErrorAction SilentlyContinue)) {
    $err = ''
    try { Stop-Process -Id $pr.Id -Force -ErrorAction Stop } catch { $err = $_.Exception.Message }
    'KILL|' + $pn + '|' + $pr.Id + '|' + $err
  }
}
Start-Sleep -Milliseconds 800
$left = @(Get-Process -Name @(__PROCS__) -ErrorAction SilentlyContinue | ForEach-Object { $_.Name + ':' + $_.Id })
'LEFT|' + ($left -join ',')
'DONE'
"""


# Az indulási ellenőrzés eredménye: a felület a betöltése után ebből ad értesítést
# (`app/gui/base.py: overlay_startup_notice`). None = még nem futott.
STARTUP_RESULT = None


def gpu_driver_ok(nodes):
    """Van-e jelenlévő, hibátlan kijelző-adapter a gyártó driverén (nem a Windows alap-
    driverén). Nincs ilyen -> False (a fix közben, driver nélkül ez a tipikus)."""
    for n in nodes or []:
        if ((n.get('cls') or '').lower() == 'display' and n.get('present') and not n.get('problem')
                and (n.get('inf') or '').lower() not in BASIC_DISPLAY_INFS):
            return True
    return False


def startup_reason(argv, nodes_fn):
    """Miért kell indításkor leállítani a futó RTSS/Afterburnert - None = nem kell.
    Az olvashatatlan eszközfa nem „rendben”: ilyenkor is leállítjuk (3. elv)."""
    if any(a.startswith('--resume-') for a in argv):
        return 'az 1 kattintásos fix egyik lába indul'
    try:
        if gpu_driver_ok(nodes_fn()):
            return None
        return 'nincs gyártói GPU-driver (a kijelző a Windows alap-driverén fut)'
    except Exception as e:
        logging.warning(f"[OVERLAY] Az eszközfa nem olvasható ({e}) - a GPU-driver állapota nem eldönthető.")
        return 'a GPU-driver állapota nem eldönthető'


# Az RTSS profilja a WebView2 motorjára: injektálás (hooking) kikapcsolva. Ugyanaz, amit az
# RTSS a saját `ProfileTemplates\msedge.exe.cfg` / `chrome.exe.cfg` sablonjában gyárilag ad.
WEBVIEW_PROFILE = 'msedgewebview2.exe.cfg'
_HOOK_OFF_RE = re.compile(r'^\s*EnableHooking\s*=\s*0\s*$', re.MULTILINE | re.IGNORECASE)
_HOOK_LINE_RE = re.compile(r'^(\s*EnableHooking\s*=\s*)\S*', re.MULTILINE | re.IGNORECASE)


def _read_text(path):
    with open(path, encoding='utf-8', errors='replace') as f:
        return f.read()


def ensure_webview_exclusion(dirs=None):
    """Az RTSS NE injektáljon a WebView2-be (2026-12-16, explicit user decision: *„indulaskor
    mindig minden esetben zarja ki az rtss overlay … nem kell a programomba rtss overlay
    amugyse”*). Terep (a fejlesztő gépe, Build 461, működő GPU-driverrel): a WebView2 böngésző-
    folyamata `0xC0000005`-tel az `RTSSHooks64.dll`-ben (RTSS 7.3.5) omlott össze, fekete/fehér
    ablak; a WebView2 Runtime előző nap frissült 159-re. Az RTSS a Chrome-ot és az Edge-et
    gyárilag kizárja (sablon), a WebView2-t nem.

    Minden RTSS-mappában létrehozza / javítja a `Profiles\\msedgewebview2.exe.cfg`-t
    (`[Hooking] EnableHooking=0`); a fájl többi sorához nem nyúl. Verdikt: a visszaolvasás.
    Visszatérés: {'changed': [útvonal…], 'problems': [szöveg…]}. Soha nem dob."""
    out = {'changed': [], 'problems': []}
    if dirs is None:
        dirs = overlay_installed()
    for d in dirs:
        if 'rivatuner' not in d.lower():
            continue
        path = os.path.join(d, 'Profiles', WEBVIEW_PROFILE)
        try:
            old = _read_text(path) if os.path.exists(path) else None
            if old is not None and _HOOK_OFF_RE.search(old):
                logging.info(f"[OVERLAY] Az RTSS WebView2-kizárása már megvan: {path}")
                continue
            if old is None:
                new = '[Hooking]\nEnableHooking=0\n'
            elif _HOOK_LINE_RE.search(old):
                new = _HOOK_LINE_RE.sub(lambda m: m.group(1) + '0', old)
            else:
                new = old.rstrip('\r\n') + '\n[Hooking]\nEnableHooking=0\n'
            logging.info(f"[OVERLAY] Az RTSS WebView2-kizárásának írása: {path} "
                         f"({'új fájl' if old is None else 'EnableHooking -> 0'})")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(new)
            if not _HOOK_OFF_RE.search(_read_text(path)):
                raise OSError('a visszaolvasott fájlban nincs EnableHooking=0')
            out['changed'].append(path)
        except Exception as e:
            logging.warning(f"[OVERLAY] Az RTSS WebView2-kizárása nem írható ({path}): {e}", exc_info=True)
            out['problems'].append(f"Az RTSS kizárása a programból nem sikerült ({e}) - "
                                   f"ha a felület fekete/fehér lesz, zárd be az RTSS-t.")
    return out


def run_at_startup(argv=None):
    """Indulási belépési pont (`driver_tool.py`, emelt jogon, a felület ELŐTT). Soha nem dob."""
    global STARTUP_RESULT
    excl = ensure_webview_exclusion()
    try:
        STARTUP_RESULT = _run_at_startup(argv)
    except Exception as e:  # a _run_at_startup maga is elkap mindent; ez csak védőháló
        logging.warning(f"[OVERLAY] Az indulási ellenőrzés kivételt dobott: {e}", exc_info=True)
        STARTUP_RESULT = {'skipped': False, 'ok': False, 'changed': [], 'problems': [str(e)]}
    STARTUP_RESULT['problems'] = list(STARTUP_RESULT.get('problems') or []) + excl['problems']
    return STARTUP_RESULT


def _run_at_startup(argv=None):
    global STARTUP_RESULT
    try:
        from app.common import default_run
        from app import win32
        reason = startup_reason(sys.argv if argv is None else argv, win32.enumerate_device_nodes)
        if reason is None:
            logging.info("[OVERLAY] Működő GPU-driver, nem fix-láb: az RTSS/Afterburner futhat (nem nyúlunk hozzá).")
            STARTUP_RESULT = {'skipped': True, 'ok': True, 'changed': [], 'problems': []}
        else:
            logging.info(f"[OVERLAY] Indításkori leállítás oka: {reason} (az automatikus indításhoz nem nyúlunk).")
            STARTUP_RESULT = disable_overlays(default_run, disable_tasks=False)
    except Exception as e:
        logging.warning(f"[OVERLAY] Az indulási ellenőrzés kivételt dobott: {e}", exc_info=True)
        STARTUP_RESULT = {'skipped': False, 'ok': False, 'changed': [],
                          'problems': [f"Az RTSS/Afterburner ellenőrzése elhasalt ({e})."]}
    return STARTUP_RESULT


def startup_notice_text(result):
    """A felületi/CLI-értesítés szövege, vagy None, ha nincs mit mondani."""
    if not result or not (result.get('changed') or result.get('problems')):
        return None
    sorok = []
    if result.get('changed'):
        sorok.append("🛡️ RivaTuner / MSI Afterburner: " + "; ".join(result['changed'])
                     + " (GPU-driver nélkül a programba injektálva fehér ablakot okoz).")
    for p in result.get('problems') or []:
        sorok.append("⚠️ " + p)
    return "\n".join(sorok)


def overlay_installed(exists=os.path.exists):
    """Az RTSS / Afterburner valamelyik telepítési mappája létezik-e (a gyors úthoz)."""
    return [d for d in (os.path.expandvars(p) for p in OVERLAY_INSTALL_DIRS)
            if '%' not in d and exists(d)]


def build_overlay_ps(disable_tasks=True):
    procs = ','.join(f"'{p}'" for p in OVERLAY_PROCESSES)
    return (_PS.replace('__RE__', OVERLAY_EXE_RE).replace('__PROCS__', procs).replace('__STATE__', PS_TASK_STATE)
            .replace('$__DISABLE__', '$true' if disable_tasks else '$false'))


def parse_overlay_output(out):
    """A szkript kimenetének értelmezése. Visszatérés: dict
    {'tasks': [(név, előtte, utána, exe, hiba)], 'runkeys': [(kulcs, név, érték)],
     'killed': [(folyamat, pid, hiba)], 'left': [..] vagy None, 'task_error': str|None,
     'done': bool}."""
    r = {'tasks': [], 'runkeys': [], 'killed': [], 'left': None, 'task_error': None,
         'done': False}
    for line in (out or '').splitlines():
        line = line.strip()
        parts = line.split('|')
        tag = parts[0]
        if tag == 'TASK' and len(parts) >= 6:
            r['tasks'].append((parts[1], parts[2], parts[3], parts[4], '|'.join(parts[5:])))
        elif tag == 'TASKERR':
            r['task_error'] = '|'.join(parts[1:])
        elif tag == 'RUNKEY' and len(parts) >= 4:
            r['runkeys'].append((parts[1], parts[2], '|'.join(parts[3:])))
        elif tag == 'KILL' and len(parts) >= 4:
            r['killed'].append((parts[1], parts[2], '|'.join(parts[3:])))
        elif tag == 'LEFT':
            r['left'] = [x for x in '|'.join(parts[1:]).split(',') if x]
        elif tag == 'DONE':
            r['done'] = True
    return r


def disable_overlays(run, exists=os.path.exists, disable_tasks=True):
    """Az RTSS / Afterburner automatikus indításának kikapcsolása + a futó példányok
    leállítása. Visszatérés: {'skipped': bool, 'ok': bool, 'changed': [magyar sorok],
    'problems': [magyar sorok]} - a `changed` üres, ha nem volt mit tenni.

    `ok` = a visszaolvasás szerint egyik feladat sincs engedélyezve, és egyik folyamat
    sem fut (a 4. elv: nem a parancs kódja a verdikt)."""
    dirs = overlay_installed(exists)
    if not dirs:
        logging.debug("[OVERLAY] RTSS / MSI Afterburner nincs telepítve - nincs teendő.")
        return {'skipped': True, 'ok': True, 'changed': [], 'problems': []}
    logging.info(f"[OVERLAY] Telepítve: {dirs} - automatikus indítás és futó példány ellenőrzése "
                 f"(cél: a {', '.join(OVERLAY_PROCESSES)} folyamatok és az ezeket indító ütemezett "
                 f"feladatok).")
    try:
        res = run(['powershell', '-NoProfile', '-Command', build_overlay_ps(disable_tasks)],
                  timeout=OVERLAY_TIMEOUT)
    except Exception as e:
        logging.warning(f"[OVERLAY] A szkript nem futott le: {e}", exc_info=True)
        return {'skipped': False, 'ok': False, 'changed': [],
                'problems': [f"Az RTSS/Afterburner ellenőrzése nem futott le ({e})."]}
    out = getattr(res, 'stdout', '') or ''
    p = parse_overlay_output(out)
    changed, problems, disabled = [], [], []
    if not p['done']:
        logging.warning(f"[OVERLAY] A szkript nem ért végig (rc={getattr(res, 'returncode', '?')}): "
                        f"{out[-500:]!r} {(getattr(res, 'stderr', '') or '')[-300:]!r}")
        problems.append("Az RTSS/Afterburner ellenőrzése nem ért végig - nem tudjuk, fut-e.")
    if p['task_error']:
        logging.warning(f"[OVERLAY] Az ütemezett feladatok nem listázhatók: {p['task_error']}")
        problems.append("Az ütemezett feladatok nem olvashatók - az automatikus indítás nem ellenőrizhető.")
    for nev, elotte, utana, exe, hiba in p['tasks']:
        if utana == 'Disabled':
            if elotte != 'Disabled':
                logging.info(f"[OVERLAY] Ütemezett feladat LETILTVA (visszaolvasva): {nev} "
                             f"({elotte} -> {utana}; {exe})")
                changed.append(f"„{nev}” automatikus indítása kikapcsolva")
                disabled.append(nev)
            else:
                logging.debug(f"[OVERLAY] Ütemezett feladat már le volt tiltva: {nev} ({exe})")
        else:
            logging.warning(f"[OVERLAY] Az ütemezett feladat NEM tiltható le: {nev} "
                            f"({elotte} -> {utana or '?'}; {exe}) {hiba}")
            problems.append(f"„{nev}” automatikus indítását nem sikerült kikapcsolni ({hiba or utana or '?'}).")
    for kulcs, nev, ertek in p['runkeys']:
        # NEM nyúlunk hozzá: erre az indítási módra nincs mérésünk (lásd a modul tetejét).
        logging.warning(f"[OVERLAY] Run-bejegyzés is indítja (NEM módosítjuk, nincs rá mérés): "
                        f"{kulcs}\\{nev} = {ertek}")
        problems.append(f"„{nev}” a Windows indítási listájából is indul - kézzel kell kikapcsolni "
                        f"(Feladatkezelő → Indítás).")
    for folyamat, pid, hiba in p['killed']:
        if hiba:
            logging.warning(f"[OVERLAY] {folyamat} ({pid}) leállítása sikertelen: {hiba}")
        else:
            logging.info(f"[OVERLAY] Futó példány leállítva: {folyamat} ({pid})")
    if p['killed']:
        changed.append("a futó RivaTuner/Afterburner leállítva")
    if p['left']:
        logging.warning(f"[OVERLAY] Leállítás után is fut: {p['left']}")
        problems.append(f"Nem sikerült leállítani: {', '.join(p['left'])} - zárd be kézzel, "
                        f"különben a felület fehér maradhat.")
    elif p['left'] is None and p['done']:
        problems.append("A futó példányok nem ellenőrizhetők.")
    ok = not problems
    logging.info(f"[OVERLAY] Eredmény: {'rendben' if ok else 'PROBLÉMA'}; változás: {changed or '-'}; "
                 f"probléma: {problems or '-'}")
    return {'skipped': False, 'ok': ok, 'changed': changed, 'problems': problems, 'disabled': disabled}


def _fix_state_path(path=None):
    if path:
        return path
    from app.common import _app_data_dir
    return os.path.join(_app_data_dir(), FIX_STATE_FILE)


def _read_fix_state(path):
    try:
        with open(path, encoding='utf-8') as f:
            return [t for t in json.load(f).get('tasks', []) if isinstance(t, str) and t.startswith('\\')]
    except FileNotFoundError:
        return []
    except Exception as e:
        logging.warning(f"[OVERLAY] A fix tiltás-listája olvashatatlan ({path}): {e}")
        return []


def fix_disable(run, path=None, exists=os.path.exists):
    """Az 1 kattintásos fix elején: automatikus indítás letiltása + leállítás. A MOST
    letiltott feladatokat hozzáírja a listához (egy félbemaradt előző fix listája megmarad),
    hogy a fix végén pontosan ezeket kapcsoljuk vissza."""
    path = _fix_state_path(path)
    r = disable_overlays(run, exists)
    tasks = _read_fix_state(path)
    tasks += [t for t in r.get('disabled', []) if t not in tasks]
    if tasks:
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'tasks': tasks}, f, ensure_ascii=False)
            logging.info(f"[OVERLAY] A fix végén visszakapcsolandó feladatok: {tasks} ({path})")
        except Exception as e:
            logging.warning(f"[OVERLAY] A tiltás-lista nem írható ({path}): {e}", exc_info=True)
            r['problems'].append("A letiltott RTSS/Afterburner-feladatok listája nem menthető - a fix "
                                 "végén kézzel kell visszakapcsolni (Feladatütemező).")
            r['ok'] = False
    return r


def build_restore_ps(tasks):
    lines = ["$ErrorActionPreference = 'Continue'", PS_TASK_STATE]
    for t in tasks:
        tpath, _, name = t.rpartition('\\')
        tp, nm = _ps_quote(tpath + '\\'), _ps_quote(name)
        # Soronként, ciklus nélkül: egy 1 elemű tömb-a-tömbben a PowerShellben kilapul.
        lines.append(f"$e=''; try {{ Enable-ScheduledTask -TaskPath '{tp}' -TaskName '{nm}' -ErrorAction Stop | Out-Null }} "
                     f"catch {{ $e=$_.Exception.Message }}; "
                     f"$s=DvTaskState (Get-ScheduledTask -TaskPath '{tp}' -TaskName '{nm}' -ErrorAction SilentlyContinue); "
                     f"'EN|{tp}{nm}|' + $s + '|' + $e")
    lines.append("'DONE'")
    return '\n'.join(lines)


def fix_restore(run, path=None):
    """A fix végén: CSAK a fix által letiltott feladatok visszakapcsolása, visszaolvasva.
    Elindítani nem indítja el őket (a következő bejelentkezéskor indulnak). Visszatérés:
    {'restored': [..], 'gone': [..], 'problems': [..]}; sikernél a lista-fájl törlődik."""
    path = _fix_state_path(path)
    tasks = _read_fix_state(path)
    out = {'restored': [], 'gone': [], 'problems': []}
    if not tasks:
        logging.debug("[OVERLAY] A fix nem tiltott le RTSS/Afterburner-feladatot - nincs mit visszakapcsolni.")
        return out
    logging.info(f"[OVERLAY] Visszakapcsolás (a fix tiltotta le): {tasks}")
    try:
        res = run(['powershell', '-NoProfile', '-Command', build_restore_ps(tasks)], timeout=OVERLAY_TIMEOUT)
        text = getattr(res, 'stdout', '') or ''
    except Exception as e:
        logging.warning(f"[OVERLAY] A visszakapcsolás nem futott le: {e}", exc_info=True)
        text = ''
    seen = {}
    for line in text.splitlines():
        parts = line.strip().split('|')
        if parts[0] == 'EN' and len(parts) >= 4:
            seen[parts[1]] = (parts[2], '|'.join(parts[3:]))
    for t in tasks:
        state, err = seen.get(t, (None, ''))
        if state is None:
            out['problems'].append(f"„{t}” visszakapcsolása nem ellenőrizhető.")
        elif state == '':
            out['gone'].append(t)            # azóta eltávolították: nincs mit visszakapcsolni
        elif state != 'Disabled':
            out['restored'].append(t)
        else:
            out['problems'].append(f"„{t}” nem kapcsolható vissza ({err or 'letiltva maradt'}).")
    logging.info(f"[OVERLAY] Visszakapcsolás eredménye: {out}")
    if out['problems']:
        logging.warning(f"[OVERLAY] Visszakapcsolási probléma: {out['problems']}")
    else:
        try:
            os.remove(path)
        except OSError as e:
            logging.warning(f"[OVERLAY] A tiltás-lista nem törölhető ({path}): {e}")
    return out
