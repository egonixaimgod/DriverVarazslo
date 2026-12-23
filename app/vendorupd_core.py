"""A gépgyártó saját driver-telepítőjének (Lenovo Vantage / System Update) szüneteltetése az
1 kattintásos fix idejére.

MIÉRT (explicit user decision, 2026-12-22: *„állítsuk le a fix idejére, utána visszakapcsoljuk”*):
terepen (Lenovo 20Q1S1VF00, Build 467) a Vantage a fix telepítő köre KÖZBEN tett fel drivereket
(Realtek/Dolby/Intel SST hangcsomag, `ibmpmdrv.inf`; setupapi: `C:\\ProgramData\\Lenovo\\Vantage\\
AddinData\\LenovoSystemUpdateAddin\\session\\Repository\\…`). Két telepítő egyszerre nyúlt a
driver-tárhoz, és a naplóból nem látszott, mit talált volna meg a program magától.

FORRÁSOK a nevekhez (nyilvános, a terepi naplóban nem szerepelnek; docs/terep/lanc-autofix.md,
grep: `Vantage`):
  - a szolgáltatás a `C:\\Program Files (x86)\\Lenovo\\VantageService\\<verzió>` alatt, a bővítmények a
    `C:\\ProgramData\\Lenovo\\Vantage` alatt vannak; alapból HETENTE magától telepíti az összes kritikus
    és ajánlott frissítést (Lenovo Commercial Vantage telepítési útmutató);
  - az indítója a `\\Lenovo\\Vantage\\Schedule\\LenovoSystemUpdateAddin_WeeklyTask` feladat;
  - a feladat kézi módosítását a Vantage visszaírja (Lenovo CDRT GYIK), ezért a SZOLGÁLTATÁST is
    le kell tiltani, nem elég a feladat.
Ezért nem névre, hanem ÚTVONALRA szűrünk, és minden talált Lenovo-elem a naplóba kerül.

Hogyan: lekérdezés (csak olvas) -> a döntés PYTHONBAN (2026-12-05: egy üres PowerShell-szűrő a gép
minden folyamatát leállította) -> az eredeti állapot lemezre -> tiltás + leállítás -> visszaolvasás.
Épp futó driver-csomag telepítőjét (`…\\Repository\\…`) nem lőjük ki, csak megnevezzük.
A fix végén (`fix_restore`) csak azt kapcsoljuk vissza, amit a fix tiltott le, az eredeti indítási
módra; elindítani nem indítjuk (a záró jelentés alatt ne telepítsen), a következő induláskor megy.

Félbemaradt lánc (áramszünet, kézi bezárás): a program következő indulása kapcsol vissza
(`restore_unfinished`; ugyanez az RTSS/Afterburner tiltására is, `overlay_core`)."""

import json
import logging
import os
import re
import sys

from app import overlay_core
from app.common import PS_TASK_STATE, _ps_quote

STATE_FILE = 'gyari_frissito_tiltas.json'
PS_TIMEOUT = 90
# Gyors út: ha egyik mappa sincs meg, PowerShell sem indul.
INSTALL_DIRS = (
    r'%ProgramFiles(x86)%\Lenovo\VantageService',
    r'%ProgramFiles%\Lenovo\VantageService',
    r'%ProgramData%\Lenovo\Vantage',
    r'%ProgramFiles(x86)%\Lenovo\System Update',
    r'%ProgramFiles%\Lenovo\System Update',
)
_VENDOR_PATH_RE = re.compile(
    r'^"?[a-z]:\\(?:program files(?: \(x86\))?|programdata)\\lenovo\\'
    r'(?:vantageservice|vantage|system update)\\', re.IGNORECASE)
_PACKAGE_RE = re.compile(r'\\repository\\', re.IGNORECASE)
_TASK_FOLDER = '\\lenovo\\vantage\\'
_SC_START = {'auto': 'auto', 'manual': 'demand'}

_QUERY_PS = r"""
$ErrorActionPreference = 'Continue'
try { foreach ($s in @(Get-CimInstance Win32_Service -ErrorAction Stop)) {
  if ([string]$s.PathName -match 'lenovo') {
    'SVC|' + $s.Name + '|' + $s.StartMode + '|' + $s.State + '|' + [bool]$s.DelayedAutoStart + '|' + $s.PathName } } }
catch { 'ERR|SVC|' + $_.Exception.Message }
try { foreach ($t in @(Get-ScheduledTask -ErrorAction Stop)) {
  $exe = (@($t.Actions) | ForEach-Object { [string]$_.Execute }) -join ';'
  if (($t.TaskPath + $exe) -match 'lenovo') {
    'TASK|' + $t.TaskPath + '|' + $t.TaskName + '|' + (DvTaskState $t) + '|' + $exe } } }
catch { 'ERR|TASK|' + $_.Exception.Message }
try { foreach ($p in @(Get-CimInstance Win32_Process -ErrorAction Stop)) {
  if ([string]$p.ExecutablePath -match 'lenovo') {
    'PROC|' + $p.ProcessId + '|' + $p.Name + '|' + $p.ExecutablePath } } }
catch { 'ERR|PROC|' + $_.Exception.Message }
'DONE'
"""

# Van-e még folytatásra váró lánc. Csak a „nincs ilyen feladat” a NINCS, minden más hiba ERR.
RESUME_TASK_PS = r"""
try { Get-ScheduledTask -TaskName 'DriverVarazsloResume' -ErrorAction Stop | Out-Null; 'VAN' }
catch { if ($_.CategoryInfo.Category -eq 'ObjectNotFound') { 'NINCS' } else { 'ERR|' + $_.Exception.Message } }
"""


def _fix_state_path(path=None):
    if path:
        return path
    from app.common import _app_data_dir
    return os.path.join(_app_data_dir(), STATE_FILE)


def vendor_installed(exists=os.path.exists):
    return [d for d in (os.path.expandvars(p) for p in INSTALL_DIRS) if '%' not in d and exists(d)]


def is_vendor_path(path):
    """A Vantage / System Update saját mappájában van-e a program. Üres, gyökér vagy idegen
    útvonalra mindig False."""
    return bool(_VENDOR_PATH_RE.match(os.path.expandvars(str(path or '').strip())))


def build_query_ps():
    return PS_TASK_STATE + _QUERY_PS


def parse_query(out):
    """A lekérdezés kimenete, vagy None, ha nem ért végig / egy része elbukott (3. elv)."""
    q = {'services': [], 'tasks': [], 'procs': []}
    done = False
    for line in (out or '').splitlines():
        p = line.strip().split('|')
        if p[0] == 'SVC' and len(p) >= 6:
            q['services'].append({'name': p[1], 'start': p[2], 'state': p[3],
                                  'delayed': p[4].lower() == 'true', 'path': '|'.join(p[5:])})
        elif p[0] == 'TASK' and len(p) >= 5:
            q['tasks'].append({'folder': p[1], 'name': p[2], 'full': p[1] + p[2], 'state': p[3],
                               'exe': '|'.join(p[4:])})
        elif p[0] == 'PROC' and len(p) >= 4 and p[1].isdigit():
            q['procs'].append({'pid': int(p[1]), 'name': p[2], 'path': '|'.join(p[3:])})
        elif p[0] == 'ERR':
            logging.warning(f"[VENDORUPD] A lekérdezés egy része elbukott: {line.strip()}")
            return None
        elif p[0] == 'DONE':
            done = True
    return q if done else None


def select_targets(q):
    """Mit kell szüneteltetni. Ami már le van tiltva, ahhoz nem nyúlunk (a fix végén sem
    kapcsolnánk be). `busy`: épp futó driver-csomag telepítője."""
    t = {'services': [], 'tasks': [], 'procs': [], 'busy': []}
    for s in q['services']:
        if is_vendor_path(s['path']) and s['start'].lower() != 'disabled':
            t['services'].append(s)
    for k in q['tasks']:
        ours = k['full'].lower().startswith(_TASK_FOLDER) or any(is_vendor_path(e) for e in k['exe'].split(';'))
        if ours and k['state'].lower() != 'disabled':
            t['tasks'].append(k)
    for p in q['procs']:
        if is_vendor_path(p['path']):
            t['busy' if _PACKAGE_RE.search(p['path']) else 'procs'].append(p)
    return t


def _split_task(full):
    folder, _, name = full.rpartition('\\')
    return _ps_quote(folder + '\\'), _ps_quote(name)


def build_disable_ps(targets):
    lines = ["$ErrorActionPreference = 'Continue'", PS_TASK_STATE]
    for k in targets['tasks']:
        tp, nm = _split_task(k['full'])
        lines.append(
            f"$e=''; try {{ Disable-ScheduledTask -TaskPath '{tp}' -TaskName '{nm}' -ErrorAction Stop | Out-Null }} "
            f"catch {{ $e=$_.Exception.Message }}; "
            f"'TASK|{tp}{nm}|' + (DvTaskState (Get-ScheduledTask -TaskPath '{tp}' -TaskName '{nm}' -ErrorAction SilentlyContinue)) + '|' + $e")
    for i, s in enumerate(targets['services']):
        n = _ps_quote(s['name'])
        # -NoWait + saját várakozás: a Stop-Service egy beragadt szolgáltatásnál örökké várna.
        lines.append(
            f"$svcErr{i}=''; try {{ Set-Service -Name '{n}' -StartupType Disabled -ErrorAction Stop; "
            f"Stop-Service -Name '{n}' -Force -NoWait -ErrorAction Stop }} catch {{ $svcErr{i}=$_.Exception.Message }}; "
            f"for ($k=0; $k -lt 20 -and [string](Get-Service -Name '{n}' -ErrorAction SilentlyContinue).Status -ne 'Stopped'; $k++) "
            f"{{ Start-Sleep -Milliseconds 500 }}")
    for p in targets['procs']:
        # A PID-hez az útvonal is egyezzen: a szám közben más folyamaté lehet.
        lines.append(
            f"$e=''; $p=Get-Process -Id {int(p['pid'])} -ErrorAction SilentlyContinue; "
            f"if ($p -and $p.Path -eq '{_ps_quote(p['path'])}') {{ "
            f"try {{ Stop-Process -Id {int(p['pid'])} -Force -ErrorAction Stop }} catch {{ $e=$_.Exception.Message }}; "
            f"Start-Sleep -Milliseconds 300; $p=Get-Process -Id {int(p['pid'])} -ErrorAction SilentlyContinue }} else {{ $p=$null }}; "
            f"'PROC|{int(p['pid'])}|{_ps_quote(p['name'])}|' + [int][bool]$p + '|' + $e")
    # A szolgáltatások visszaolvasása a VÉGÉN: a kilőtt folyamat állapota is látszik.
    for i, s in enumerate(targets['services']):
        n = _ps_quote(s['name'])
        lines.append(f"$x=Get-CimInstance Win32_Service | Where-Object {{ $_.Name -eq '{n}' }}; "
                     f"'SVC|{n}|' + $x.StartMode + '|' + $x.State + '|' + $svcErr{i}")
    lines.append("'DONE'")
    return '\n'.join(lines)


def _read_state(path):
    """{'services': [...], 'tasks': [...]} - hiányzó vagy olvashatatlan fájlnál üres."""
    empty = {'services': [], 'tasks': []}
    try:
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        return {'services': [s for s in d.get('services') or [] if isinstance(s, dict) and s.get('name')],
                'tasks': [t for t in d.get('tasks') or [] if isinstance(t, str) and t.startswith('\\')]}
    except FileNotFoundError:
        return empty
    except Exception as e:
        logging.warning(f"[VENDORUPD] A tiltás-lista olvashatatlan ({path}): {e}")
        return empty


def fix_disable(run, path=None, exists=os.path.exists):
    """A fix elején. Visszatérés: {'skipped', 'changed': [..], 'problems': [..], 'busy': [..]}."""
    path = _fix_state_path(path)
    out = {'skipped': False, 'changed': [], 'problems': [], 'busy': []}
    dirs = vendor_installed(exists)
    if not dirs:
        logging.debug("[VENDORUPD] Lenovo Vantage / System Update nincs telepítve - nincs teendő.")
        return dict(out, skipped=True)
    logging.info(f"[VENDORUPD] Telepítve: {dirs} - a gyári driver-telepítő állapotának lekérdezése.")
    try:
        res = run(['powershell', '-NoProfile', '-Command', build_query_ps()], timeout=PS_TIMEOUT)
        q = parse_query(getattr(res, 'stdout', '') or '')
    except Exception as e:
        logging.warning(f"[VENDORUPD] A lekérdezés nem futott le: {e}", exc_info=True)
        q = None
    if q is None:
        out['problems'].append('az állapota nem kérdezhető le - a fix közben magától telepíthet drivert')
        return out
    t = select_targets(q)
    # Rule 0: minden talált Lenovo-elem, a kihagyottak is (a következő terepi naplóból így látszik).
    logging.info("[VENDORUPD] Talált Lenovo-elemek: "
                 f"szolgáltatás={[(s['name'], s['start'], s['state']) for s in q['services']]}, "
                 f"feladat={[(k['full'], k['state']) for k in q['tasks']]}, "
                 f"folyamat={[(p['pid'], p['name']) for p in q['procs']]}")
    logging.info(f"[VENDORUPD] TILTÁS célja: szolgáltatás={[s['name'] for s in t['services']]}, "
                 f"feladat={[k['full'] for k in t['tasks']]}, leállítandó={[(p['pid'], p['path']) for p in t['procs']]}, "
                 f"futó csomagtelepítő (nem bántjuk)={[(p['pid'], p['path']) for p in t['busy']]}")
    out['busy'] = [p['name'] for p in t['busy']]
    if not (t['services'] or t['tasks'] or t['procs']):
        return out

    state = _read_state(path)          # egy félbemaradt előző fix eredetije nyer
    known = {s['name'] for s in state['services']}
    state['services'] += [{'name': s['name'], 'start': s['start'], 'delayed': s['delayed']}
                          for s in t['services'] if s['name'] not in known]
    state['tasks'] += [k['full'] for k in t['tasks'] if k['full'] not in state['tasks']]
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False)
        logging.info(f"[VENDORUPD] A fix végén visszakapcsolandó: {state} ({path})")
    except Exception as e:
        logging.warning(f"[VENDORUPD] A tiltás-lista nem írható ({path}), ezért NEM tiltunk: {e}", exc_info=True)
        out['problems'].append(f'nem szüneteltethető, mert az eredeti állapota nem menthető ({e})')
        return out

    try:
        res = run(['powershell', '-NoProfile', '-Command', build_disable_ps(t)], timeout=PS_TIMEOUT)
        text = getattr(res, 'stdout', '') or ''
    except Exception as e:
        logging.warning(f"[VENDORUPD] A tiltás nem futott le: {e}", exc_info=True)
        text = ''
    rows = [ln.strip().split('|') for ln in text.splitlines() if '|' in ln]
    svc = {r[1]: r for r in rows if r[0] == 'SVC' and len(r) >= 5}
    tsk = {r[1]: r for r in rows if r[0] == 'TASK' and len(r) >= 4}
    prc = {r[1]: r for r in rows if r[0] == 'PROC' and len(r) >= 5}
    for s in t['services']:
        r = svc.get(s['name'])
        if r and r[2] == 'Disabled' and r[3] == 'Stopped':
            out['changed'].append(s['name'])
        else:
            out['problems'].append(f"a(z) {s['name']} szolgáltatás nem állt le ({(r and (r[4] or r[2] + '/' + r[3])) or 'nincs válasz'})")
    for k in t['tasks']:
        r = tsk.get(k['full'])
        if r and r[2] == 'Disabled':
            out['changed'].append(k['name'])
        else:
            out['problems'].append(f"a(z) {k['name']} feladat nem tiltható le ({(r and (r[3] or r[2])) or 'nincs válasz'})")
    for p in t['procs']:
        r = prc.get(str(p['pid']))
        if not r or r[3] != '0':
            out['problems'].append(f"a(z) {p['name']} nem állt le ({(r and r[4]) or 'nincs válasz'})")
    logging.log(logging.WARNING if out['problems'] else logging.INFO,
                f"[VENDORUPD] Visszaolvasva: szünetel={out['changed']}, probléma={out['problems'] or '-'}")
    return out


def build_restore_ps(state):
    lines = ["$ErrorActionPreference = 'Continue'", PS_TASK_STATE]
    for s in state['services']:
        n = _ps_quote(s['name'])
        start = 'delayed-auto' if s.get('delayed') else _SC_START.get(str(s.get('start')).lower(), 'demand')
        # sc.exe, nem Set-Service: a késleltetett automatikus indítást a PS 5.1 nem tudja beállítani.
        lines.append(f"$e=[string](& sc.exe config '{n}' start= {start}); "
                     f"$x=Get-CimInstance Win32_Service | Where-Object {{ $_.Name -eq '{n}' }}; "
                     f"if ($x) {{ 'SVC|{n}|' + $x.StartMode + '|' + [bool]$x.DelayedAutoStart + '|' + $e }} else {{ 'SVC|{n}|NINCS||' }}")
    for full in state['tasks']:
        tp, nm = _split_task(full)
        lines.append(f"$e=''; try {{ Enable-ScheduledTask -TaskPath '{tp}' -TaskName '{nm}' -ErrorAction Stop | Out-Null }} "
                     f"catch {{ $e=$_.Exception.Message }}; "
                     f"$x=Get-ScheduledTask -TaskPath '{tp}' -TaskName '{nm}' -ErrorAction SilentlyContinue; "
                     f"if ($x) {{ 'TASK|{tp}{nm}|' + (DvTaskState $x) + '|' + $e }} else {{ 'TASK|{tp}{nm}|NINCS|' + $e }}")
    lines.append("'DONE'")
    return '\n'.join(lines)


def fix_restore(run, path=None):
    """A fix végén és a hiba-ágakon: CSAK a fix által letiltottak vissza az eredeti indítási
    módra, visszaolvasva. Visszatérés: {'restored', 'gone', 'problems'}; hiba nélkül a lista törlődik."""
    path = _fix_state_path(path)
    out = {'restored': [], 'gone': [], 'problems': []}
    state = _read_state(path)
    if not (state['services'] or state['tasks']):
        logging.debug("[VENDORUPD] A fix nem tiltott le gyári driver-telepítőt - nincs mit visszakapcsolni.")
        return out
    logging.info(f"[VENDORUPD] VISSZAKAPCSOLÁS (a fix tiltotta le): {state}")
    try:
        res = run(['powershell', '-NoProfile', '-Command', build_restore_ps(state)], timeout=PS_TIMEOUT)
        text = getattr(res, 'stdout', '') or ''
    except Exception as e:
        logging.warning(f"[VENDORUPD] A visszakapcsolás nem futott le: {e}", exc_info=True)
        text = ''
    seen = {(r[0], r[1]): r for r in (ln.strip().split('|') for ln in text.splitlines()) if len(r) >= 4}
    for kind, name in [('SVC', s['name']) for s in state['services']] + [('TASK', t) for t in state['tasks']]:
        r = seen.get((kind, name))
        if r is None:
            out['problems'].append(f'a(z) {name} visszakapcsolása nem ellenőrizhető')
        elif r[2] == 'NINCS':
            out['gone'].append(name)          # közben eltávolították vagy frissült: nincs mit visszakapcsolni
        elif r[2] and r[2] != 'Disabled':
            out['restored'].append(name)
        else:
            out['problems'].append(f"a(z) {name} letiltva maradt ({r[-1] or 'nincs hibaüzenet'})")
    logging.log(logging.WARNING if out['problems'] else logging.INFO, f"[VENDORUPD] Visszakapcsolás eredménye: {out}")
    if not out['problems']:
        try:
            os.remove(path)
        except OSError as e:
            logging.warning(f"[VENDORUPD] A tiltás-lista nem törölhető ({path}): {e}")
    return out


def restore_unfinished(run, argv=None, exists=os.path.exists):
    """Induláskor (`driver_tool.py`): ha egy félbemaradt fix után letiltva maradt a Vantage vagy az
    RTSS/Afterburner, visszakapcsolja. Folytatásra váró láncnál és bizonytalan esetben nem nyúl
    hozzá. Ha nincs ilyen lista (a rendes eset), PowerShell sem indul. Soha nem dob."""
    try:
        if any(str(a).startswith('--resume-') for a in (sys.argv if argv is None else argv)):
            return
        pending = [m for m in (overlay_core, sys.modules[__name__]) if exists(m._fix_state_path())]
        if not pending:
            return
        res = run(['powershell', '-NoProfile', '-Command', RESUME_TASK_PS], timeout=PS_TIMEOUT)
        answer = (getattr(res, 'stdout', '') or '').strip()
        if answer != 'NINCS':
            logging.info(f"[VENDORUPD] Van letiltott program egy fixből, de a lánc még folytatódhat "
                         f"(folytató feladat: {answer or 'nem kérdezhető le'}) - nem kapcsolunk vissza.")
            return
        logging.warning(f"[VENDORUPD] Félbemaradt fix után letiltva maradt program - visszakapcsolás: "
                        f"{[m.__name__ for m in pending]}")
        for m in pending:
            m.fix_restore(run)
    except Exception as e:
        logging.warning(f"[VENDORUPD] A félbemaradt fix utáni visszakapcsolás elhasalt: {e}", exc_info=True)
