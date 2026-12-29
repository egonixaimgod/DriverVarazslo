"""Bolti nyomtató felvétele és levétele egy idegen (ügyfél-) gépen, visszaolvasva (2026-12-29).

SZABÁLYOK:
  - Csak azt vesszük le, amit MI tettünk fel. Amit felteszünk, azt ELŐTTE a jelzőfájlba írjuk
    (`store_print_added.json`): egy elbukott takarítást vagy egy menet közben leállított programot a
    következő bolti nyomtatás fejez be. A jelző nélkül a gépen ragadt „Microstore Bolti Nyomtató”
    legközelebb a bolt saját nyomtatójának látszott, és örökre ott maradt.
  - A driver-csomagot a TARTALMA azonosítja, nem az `oemNN` száma: a szám egy fix után mást jelent.
  - A pnputil verdiktje a driver-tár visszaolvasása, nem a kimenete: a szövege a Windows nyelvén jön,
    a kilépési kódja pedig egy már fent lévő csomagnál 5.
  - „Kinyomtatva” csak akkor, ha a feladat tényleg elhagyta a sort."""

# === AUTO-IMPORTS ===
import json
import logging
import os
import re
from time import monotonic, sleep

from app import backup_core, drivers_core, shoplabel_core
from app.common import _app_data_dir, _ps_quote, CMD_TIMEOUT_RETURNCODE
# === /AUTO-IMPORTS ===

STORE_PRINTER_IP = "192.168.35.12"
STORE_PRINTER_PORT_NAME = "IP_192.168.35.12"
STORE_PRINTER_NAME = "Microstore Bolti Nyomtató"
# Ahol ÉPPEN ez a nyomtató már fel van véve, ott az ő drivere is jó.
STORE_PRINTER_REFERENCE_NAME = "BOLT hp LaserJet 1320 PCL 6"
STORE_PRINTER_HP_DRIVER_NAME = "hp LaserJet 1320 PCL 6"

PARTS = ('printer', 'port', 'driver', 'inf')
WATCH_SEC = 300          # ennyit várunk, ha a lap a nyomtató miatt áll (papír, fedél...)
WATCH_SEC_OWN = 60       # a bolt saját nyomtatójánál: ott a feladat a sorban maradhat
CLEANUP_TRIES = 4        # a port és a driver a nyomtató levétele után pár mp-ig még foglalt


def _win_dir():
    return os.environ.get('SystemRoot', r'C:\Windows')


def marker_path():
    return os.path.join(_app_data_dir(), 'store_print_added.json')


def load_added():
    """Amit egy korábbi futás tett fel, és még nem sikerült levenni."""
    out = {'printer': False, 'port': False, 'driver': False, 'inf': ''}
    try:
        with open(marker_path(), encoding='utf-8') as f:
            data = json.load(f)
        out.update({k: data[k] for k in PARTS if k in data})
        logging.warning(f"[STOREPRINT] Korábbi nyomtatásból bent maradt, a végén levesszük: {out}")
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError) as e:
        logging.warning(f"[STOREPRINT] A jelzőfájl nem olvasható ({marker_path()}): {e}")
    return out


def save_added(ours):
    path = marker_path()
    try:
        if any(ours.values()):
            tmp = path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(ours, f)
            os.replace(tmp, path)
        elif os.path.exists(path):
            os.remove(path)
    except OSError as e:
        logging.warning(f"[STOREPRINT] A jelzőfájl nem írható ({path}): {e}")


def _ps(run, script, timeout):
    return run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script], encoding='utf-8', timeout=timeout)


def read_state(run):
    """A gép nyomtatói EGY lekérdezéssel: {'by_ip': a bolti IP-n lévő nyomtató neve, 'port', 'printer',
    'driver': a mi neveink megvannak-e, 'ref': a referencia-nyomtató drivere}; None = nem lekérdezhető
    (akadozó nyomtatósor: a `Get-Printer` percekig is állhat, terepen „5 perce megy a csúszka”)."""
    q = _ps_quote
    res = _ps(run, (
        "try { $ErrorActionPreference='Stop'; $ports=@(Get-PrinterPort); $pr=@(Get-Printer); "
        f"$ip=@($ports | Where-Object {{ $_.PrinterHostAddress -eq '{STORE_PRINTER_IP}' }} | ForEach-Object {{ $_.Name }}); "
        "[pscustomobject]@{ by_ip=[string]($pr | Where-Object { $ip -contains $_.PortName } | Select-Object -First 1).Name; "
        f"port=[bool]($ports | Where-Object {{ $_.Name -eq '{q(STORE_PRINTER_PORT_NAME)}' }}); "
        f"printer=[bool]($pr | Where-Object {{ $_.Name -eq '{q(STORE_PRINTER_NAME)}' }}); "
        f"ref=[string]($pr | Where-Object {{ $_.Name -eq '{q(STORE_PRINTER_REFERENCE_NAME)}' }} | Select-Object -First 1).DriverName; "
        f"driver=[bool](Get-PrinterDriver | Where-Object {{ $_.Name -eq '{q(STORE_PRINTER_HP_DRIVER_NAME)}' }}) }} "
        "| ConvertTo-Json -Compress } catch { 'ERR|' + $_.Exception.Message }"), 60)
    out = (res.stdout or '').strip()
    try:
        data = json.loads(out)
        state = {'by_ip': str(data['by_ip'] or ''), 'ref': str(data['ref'] or ''),
                 'port': bool(data['port']), 'printer': bool(data['printer']), 'driver': bool(data['driver'])}
    except (ValueError, KeyError, TypeError):
        logging.warning(f"[STOREPRINT] A nyomtatók nem kérdezhetők le (kód: {res.returncode}): {out[:300] or 'üres válasz'}")
        return None
    logging.info(f"[STOREPRINT] A gép nyomtatói: {state}")
    return state


def stage_driver(run, inf_path, ours):
    """A becsomagolt HP-csomag a driver-tárba; hibánál kivétel. `ours['inf']` csak akkor telik ki, ha a
    csomag előtte NEM volt fent."""
    sha = backup_core._sha1(inf_path)
    before = backup_core.published_infs(_win_dir())
    if before and sha in before:
        logging.info(f"[STOREPRINT] A HP-csomag már fent volt ({before[sha]}) - nem a miénk, a végén marad.")
        return
    if before is not None:
        ours['inf'] = sha
        save_added(ours)
    res = run(['pnputil', '/add-driver', inf_path, '/install'], timeout=120, ok_codes=(0, 5, 259, 3010))
    text = ' '.join(((res.stdout or '') + ' ' + (res.stderr or '')).split())
    after = backup_core.published_infs(_win_dir())
    if before is None or after is None:
        logging.warning("[STOREPRINT] A driver-tár nem olvasható vissza - a pnputil válasza dönt.")
        ok = res.returncode in (0, 259, 3010) or 'successfully' in text.lower()
    elif sha in after:
        logging.info(f"[STOREPRINT] A HP-csomag a driver-tárban: {after[sha]} (kód: {res.returncode})")
        ok = True
    else:
        # Ha a közzétett INF nem bájtra a miénk, az egyetlen új bejegyzés az.
        new = [h for h in after if h not in before]
        ours['inf'] = new[0] if len(new) == 1 else ''
        save_added(ours)
        ok = bool(new) or res.returncode == 0
        logging.warning(f"[STOREPRINT] A HP-csomag nem bájtra azonosként jelent meg; új INF-ek: {[after[h] for h in new]}")
    if not ok:
        raise Exception(f"A HP-driver telepítése nem sikerült (pnputil, kód: {res.returncode}): {text[-300:] or 'nincs válasz'}")


def register_driver(run, state, ours):
    """Add-PrinterDriver a driver-tárból. A driver a miénk, ha előtte nem volt regisztrálva."""
    if (state and not state['driver']) or (state is None and ours['inf']):
        ours['driver'] = True
        save_added(ours)
    res = _ps(run, f"Add-PrinterDriver -Name '{_ps_quote(STORE_PRINTER_HP_DRIVER_NAME)}' -ErrorAction Stop", 60)
    if res.returncode != 0:
        raise Exception(f"A HP-driver nem regisztrálható nyomtató-driverként: {(res.stderr or res.stdout or 'nincs válasz').strip()[:300]}")


def add_printer(run, driver_name, state, ours):
    """Port + nyomtató felvétele, külön-külön csak ami hiányzik (egy félbeszakadt próbából a port egyedül
    is ottmaradhat, és egy feltétel nélküli Add-PrinterPort elhasalna rajta)."""
    if state:
        ours['port'] = ours['port'] or not state['port']
        ours['printer'] = ours['printer'] or not state['printer']
        save_added(ours)
    port, name = _ps_quote(STORE_PRINTER_PORT_NAME), _ps_quote(STORE_PRINTER_NAME)
    res = _ps(run, (
        f"if (-not (Get-PrinterPort -Name '{port}' -ErrorAction SilentlyContinue)) "
        f"{{ Add-PrinterPort -Name '{port}' -PrinterHostAddress '{STORE_PRINTER_IP}' -ErrorAction Stop; 'ADDED|port' }}; "
        f"if (-not (Get-Printer -Name '{name}' -ErrorAction SilentlyContinue)) "
        f"{{ Add-Printer -Name '{name}' -DriverName '{_ps_quote(driver_name)}' -PortName '{port}' -ErrorAction Stop; 'ADDED|printer' }}"), 120)
    for part in re.findall(r'ADDED\|(port|printer)', res.stdout or ''):
        ours[part] = True
    save_added(ours)
    if res.returncode == CMD_TIMEOUT_RETURNCODE:
        raise Exception("A nyomtató felvétele 2 perc alatt sem fejeződött be (akadozó nyomtatósor). "
                        "Indítsd újra a Nyomtatásisor-kezelő (Spooler) szolgáltatást, majd próbáld újra.")
    if res.returncode != 0:
        raise Exception(f"Nem sikerült felvenni a nyomtatót: {(res.stderr or res.stdout or 'nincs válasz').strip()[:400]}")


def _remove_registered(run, ours):
    """A nyomtató, a port és a driver levétele + visszaolvasás. Visszatérés: ami bent maradt (halmaz),
    vagy None, ha a Windows nem válaszolt."""
    q, script, check = _ps_quote, [], []
    for part, noun, name in (('printer', 'Printer', STORE_PRINTER_NAME), ('port', 'PrinterPort', STORE_PRINTER_PORT_NAME),
                             ('driver', 'PrinterDriver', STORE_PRINTER_HP_DRIVER_NAME)):
        if ours[part]:
            script.append(f"Remove-{noun} -Name '{q(name)}' -ErrorAction SilentlyContinue")
            check.append(f"if (Get-{noun} -Name '{q(name)}' -ErrorAction SilentlyContinue) {{ 'LEFT|{part}' }}")
    if not script:
        return set()
    res = _ps(run, '; '.join(script + check + ["'DONE'"]), 90)
    out = res.stdout or ''
    return set(re.findall(r'LEFT\|(\w+)', out)) if 'DONE' in out else None


def _remove_inf(run, ours):
    """A driver-csomag törlése a driver-tárból. Visszatérés: a bent maradt `oemNN.inf`, vagy ''."""
    def name():
        return (backup_core.published_infs(_win_dir()) or {}).get(ours['inf'])
    pub = name()
    if not pub:
        return ''
    drivers_core.delete_driver_package(run, pub, timeout=60)
    if name():
        # A nyomtatósor-kezelő fogja: ugyanaz a kör, mint a Driverek nézet törlésénél.
        drivers_core.retry_in_use_deletes(run, [{'published': pub, 'original': 'hpc1320u.inf'}], timeout=60, log_tag='STOREPRINT')
    return name() or ''


def cleanup(run, ours):
    """Amit mi tettünk fel, leszedve és visszaolvasva → a bent maradtak nevei ([] = tiszta gép)."""
    names = {'printer': f'„{STORE_PRINTER_NAME}” nyomtató', 'port': f'{STORE_PRINTER_PORT_NAME} port', 'driver': 'HP nyomtató-driver'}
    logging.info(f"[STOREPRINT] Takarítás indul: {ours}")
    left = None
    for attempt in range(CLEANUP_TRIES):
        if attempt:
            sleep(2)
        left = _remove_registered(run, ours)
        for part in names:
            if left is not None and part not in left:
                ours[part] = False
        if left == set():
            break
    out = [names[p] for p in names if ours[p]]
    if ours['inf']:
        # Amíg a driver regisztrálva van, a csomagja biztosan foglalt: a pnputil és a nyomtatósor leállítása
        # ilyenkor csak idő lenne.
        pub = _remove_inf(run, ours) if not ours['driver'] else 'a driverrel együtt'
        if pub:
            out.append(f'HP driver-csomag ({pub})')
        else:
            ours['inf'] = ''
    save_added(ours)
    if out:
        logging.warning(f"[STOREPRINT] Takarítás után bent maradt: {out} ({'nem ellenőrizhető' if left is None else 'visszaolvasva'})")
    else:
        logging.info("[STOREPRINT] Takarítva, visszaolvasva: a gépen semmi nem maradt tőlünk.")
    return out


def job_ids(run, printer):
    """A nyomtató sorában MOST lévő feladatok azonosítói (None = nem lekérdezhető): a WEBSHOP-féle kész, de
    a sorban ragadt régi feladatok nem számítanak a miénknek."""
    jobs = shoplabel_core.list_jobs(run)
    return None if jobs is None else {j['id'] for j in jobs if j['printer'] == printer}


def watch_job(run, printer, known, limit, log, cancelled):
    """A most küldött feladat sorsa: ('printed' | 'stuck' | 'unknown' | 'cancelled', ok-szöveg)."""
    if known is None:
        return 'unknown', ''
    start, said, wait = monotonic(), None, 1
    while True:
        jobs = shoplabel_core.list_jobs(run)
        if jobs is None:
            return 'unknown', ''
        own = [j for j in jobs if j['printer'] == printer and j['id'] not in known]
        why = shoplabel_core.job_problem(own)
        if not own or (not why and all(j['mask'] & shoplabel_core.JOB_DONE for j in own)):
            logging.info(f"[STOREPRINT] A feladat {monotonic() - start:.0f} mp alatt kiment (a sorban: {own}).")
            return 'printed', ''
        if why and why != said:
            said = why
            logging.warning(f"[STOREPRINT] A lap áll a sorban: {why} ({own})")
            log(f'⏳ A lap a sorban áll, a nyomtató {why}. Ha rendbe teszed, magától kijön (várok még {limit // 60} percet).')
        if cancelled():
            return 'cancelled', why
        if monotonic() - start >= limit:
            logging.warning(f"[STOREPRINT] {limit} mp után is a sorban van: {own}")
            return 'stuck', why
        sleep(wait)
        wait = min(wait + 1, 5)
