"""Rendszer karbantartás, 2. szakasz: a rendszermeghajtó ellenőrzése és optimalizálása (közös mag).
A rendszerfájl-javítás (DISM + sfc) a meglévő `wusettings_core.dism_restore_health` / `run_sfc`.
Tiszta függvények: a parancsot a hívó `run`-ja futtatja."""

# === AUTO-IMPORTS ===
import logging
import re
from app.common import CMD_TIMEOUT_RETURNCODE
# === /AUTO-IMPORTS ===

CHKDSK_TIMEOUT = 3600
OPTIMIZE_TIMEOUT = 6 * 3600        # egy nagy, töredezett merevlemeznél órákig is tarthat


def chkdsk_verdict_text(out):
    """A chkdsk záró mondata a kimenetéből (a statisztika előtti utolsó bekezdés), a %-os sorok nélkül."""
    lines = [ln.strip() for ln in re.split(r'\r*\n|\r', out or '')]
    end = next((i for i, ln in enumerate(lines) if re.match(r'[\d\s.,\xa0]*\d\s*KB\b', ln)), len(lines))
    block = []
    for ln in reversed(lines[:end]):
        if not ln:
            if block:
                break
            continue
        if '%' in ln:
            break
        block.insert(0, ln)
    return ' '.join(block)[:300]


def check_volume(run, drive):
    """`chkdsk X: /scan`: a futó Windows alatt ellenőrzi a fájlrendszert, és amit lehet, menet közben javít.
    Visszaad: {'state', 'text'}. A kódok a Microsoft leírásából: 0 = nincs hiba, 1 = talált és javított,
    2 = takarított (vagy /f híján nem), 3 = nem tudta ellenőrizni vagy maradt hiba. A `text` a chkdsk saját
    mondata: a 2-es és a 3-as kód magában nem dönti el, mi történt."""
    logging.warning(f"[SYSREPAIR] chkdsk {drive} /scan INDUL")
    res = run(['chkdsk', drive, '/scan'], timeout=CHKDSK_TIMEOUT, encoding='oem')
    rc = getattr(res, 'returncode', -1)
    text = chkdsk_verdict_text(getattr(res, 'stdout', ''))
    state = {0: 'ok', 1: 'fixed', 3: 'errors'}.get(rc, 'timeout' if rc == CMD_TIMEOUT_RETURNCODE else 'unknown')
    if state == 'ok' and not text:
        state = 'unknown'          # néma futás: nem állítjuk, hogy rendben van
    logging.info(f"[SYSREPAIR] chkdsk vége: rc={rc}, állapot={state}, üzenet: {text or '(nincs)'}")
    return {'state': state, 'text': text, 'rc': rc}


def optimize_volume(run, drive):
    """`Optimize-Volume`: a Windows saját ütemezett karbantartása, most: SSD-nél TRIM, merevlemeznél
    töredezettségmentesítés (a meghajtó típusát a Windows dönti el). NEM a `defrag.exe`: mérve
    (2026-12-28) az jogosultság-hibánál is 0-s kóddal tér vissza. Az `-ErrorAction Stop` a parancsra
    kell: a `$ErrorActionPreference` erre a modulra nem hat (mérve: hiba után is „DONE" jött).
    Visszaad: (ok, üzenet)."""
    letter = (drive or '')[:1]
    if not re.fullmatch(r'[A-Za-z]', letter):
        return False, f'érvénytelen meghajtó: {drive!r}'
    ps = (f"try {{ Optimize-Volume -DriveLetter {letter} -Verbose -ErrorAction Stop 4>&1 | "
          "ForEach-Object { \"$_\" }; 'DONE' } catch { 'ERR:' + $_.Exception.Message }")
    logging.warning(f"[SYSREPAIR] Optimize-Volume {letter}: INDUL")
    res = run(['powershell', '-NoProfile', '-Command', ps], timeout=OPTIMIZE_TIMEOUT)
    rc = getattr(res, 'returncode', -1)
    lines = [ln.strip() for ln in (getattr(res, 'stdout', '') or '').splitlines() if ln.strip()]
    err = next((ln[4:].strip() for ln in lines if ln.startswith('ERR:')), '')
    ok = rc == 0 and not err and 'DONE' in lines
    logging.info(f"[SYSREPAIR] Optimize-Volume vége: rc={rc}, ok={ok}, {err or lines[-3:]}")
    if ok:
        return True, ''
    if rc == CMD_TIMEOUT_RETURNCODE:
        return False, f'{OPTIMIZE_TIMEOUT // 3600} óra alatt nem ért végig'
    return False, err or f'kód: {rc}'
