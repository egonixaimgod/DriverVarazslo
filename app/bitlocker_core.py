"""BitLocker: minden meghajtó állapota és a titkosítás kikapcsolása - KÖZÖS mag (GUI + CLI).

2026-12-29-ig csak a rendszermeghajtót ismerte, és egy felfüggesztett védelmű (új laptopnál, helyi
fiókkal tipikus) lemezt „Aktív”-nak írt. Az állapotot a Windows számkódjai adják, nem szöveg:
VolumeStatus 0-7, ProtectionStatus 0-2, LockStatus 0-1 (a BitLocker modul típusaiból kiolvasva).
Csak élő rendszeren fut."""

# === AUTO-IMPORTS ===
import logging
import os
import re
# === /AUTO-IMPORTS ===

BL_STATUS_TIMEOUT = 120
BL_DISABLE_TIMEOUT = 300

# Egy sor = egy kötet. A zárolt kötet állapota üres: az üres mező NEM 0 (0 = nincs titkosítva).
# Egy kártyaolvasó hibája ne vigye el a többi meghajtót, ezért nem -ErrorAction Stop.
BITLOCKER_STATUS_PS = r"""
$e = @(); $v = @()
try { $v = @(Get-BitLockerVolume -ErrorAction SilentlyContinue -ErrorVariable e -WarningAction SilentlyContinue) }
catch { Write-Output ('HIBA|' + $_.Exception.Message) }
function N($x) { if ($null -eq $x) { '' } else { [int]$x } }
foreach ($x in $v) {
  Write-Output ('VOL|' + (@($x.MountPoint, (N $x.VolumeType), (N $x.VolumeStatus), (N $x.ProtectionStatus), (N $x.LockStatus),
    (N $x.EncryptionPercentage), (N $x.AutoUnlockEnabled), (N $x.AutoUnlockKeyStored), (N $x.CapacityGB)) -join '|'))
}
foreach ($x in $e) { Write-Output ('HIBA|' + $x.Exception.Message) }
Write-Output 'VEGE'
"""

_DRIVE = re.compile(r'^[A-Z]:$')
# állapot -> (szöveg, szín); a szerviznek a titkosított lemez a figyelmeztetés, nem a titkosítatlan
_TEXT = {
    'on': ('Titkosítva, a védelem aktív', 'warning'),
    'suspended': ('Titkosítva, de a védelem felfüggesztve (vagy még a bekapcsolására vár)', 'warning'),
    'encrypting': ('Titkosítás folyamatban, {pct}% kész', 'warning'),
    'enc_paused': ('A titkosítás félbemaradt {pct}%-nál', 'warning'),
    'decrypting': ('Kikapcsolás folyamatban, még {pct}% van hátra', 'working'),
    'dec_paused': ('A kikapcsolás félbemaradt, még {pct}% titkosított', 'warning'),
    'locked': ('Zárolva: előbb fel kell oldani a jelszavával vagy a helyreállítási kulcsával', 'warning'),
    'off': ('Nincs titkosítva', 'enabled'),
    'unknown': ('Az állapota nem olvasható', 'unknown'),
}
_BUSY = ('encrypting', 'decrypting')
_CAN_DISABLE = ('on', 'suspended', 'encrypting', 'enc_paused', 'dec_paused')


def _int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def volume_state(status, prot, lock):
    if lock == 1:
        return 'locked'
    if status in (1, 6, 7):
        return 'suspended' if prot == 0 else 'on'
    return {0: 'off', 2: 'encrypting', 3: 'decrypting', 4: 'enc_paused', 5: 'dec_paused'}.get(status, 'unknown')


def parse_volumes(out):
    """(kötetek, hibaszövegek, végigért-e). Betűjel nélküli kötet csak akkor kerül be, ha titkosított."""
    vols, errors, done = [], [], False
    for ln in (out or '').splitlines():
        p = ln.strip().split('|')
        if p[0] == 'VEGE':
            done = True
        elif p[0] == 'HIBA':
            errors.append('|'.join(p[1:]).strip())
        elif p[0] == 'VOL' and len(p) >= 10:
            state = volume_state(_int(p[3]), _int(p[4]), _int(p[5]))
            if state in ('off', 'unknown') and not _DRIVE.match(p[1]):
                continue
            pct = _int(p[6])
            text, color = _TEXT[state]
            vols.append({'mount': p[1], 'system': _int(p[2]) == 0, 'state': state, 'percent': pct, 'color': color,
                         'text': text.format(pct='?' if pct is None else pct), 'size_gb': _int(p[9]) or 0,
                         'auto_unlock': _int(p[7]) == 1, 'auto_keys': _int(p[8]) == 1,
                         'can_disable': state in _CAN_DISABLE and bool(_DRIVE.match(p[1]))})
    vols.sort(key=lambda v: (not v['system'], v['mount']))
    for v in vols:
        v['blocked'], v['note'] = _obstacle(v, vols)
    return vols, errors, done


def _obstacle(v, vols):
    """(ami miatt most nem kapcsolható ki, amit a kérdésben ki kell mondani).

    A Windows megtagadja a rendszermeghajtó kikapcsolását, amíg más meghajtók automatikus feloldó-kulcsa
    rajta van (a Disable-BitLocker saját kódja). A kulcsot törölni egy még titkosított adatmeghajtónál
    TILOS: az a helyreállítási kulcsát kérné, ami az ügyfélnek talán nincs meg."""
    if not (v['system'] and v['auto_keys'] and v['can_disable']):
        return '', ''
    first = [o['mount'] for o in vols if o is not v and o['state'] != 'off' and (o['auto_unlock'] or o['state'] == 'locked')]
    if first:
        return (f"Előbb a(z) {', '.join(first)} meghajtót kapcsold ki, és várd meg a végét: a feloldó-kulcsa "
                f"a(z) {v['mount']} meghajtón van, ezért a Windows addig nem engedi.", '')
    return '', ('Egy most nem csatlakoztatott titkosított meghajtó automatikus feloldása is erre a gépre van '
                'bízva: legközelebb a jelszavát vagy a helyreállítási kulcsát fogja kérni.')


def get_bitlocker_status(run):
    """{'volumes', 'status' (egy mondat), 'color', 'percent', 'busy'}. Nemtudás = 'unknown', sosem „nincs titkosítva”."""
    try:
        res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", BITLOCKER_STATUS_PS],
                  encoding='utf-8', timeout=BL_STATUS_TIMEOUT)
        vols, errors, done = parse_volumes(getattr(res, 'stdout', ''))
    except Exception as e:
        logging.error(f"[BITLOCKER] Az állapot lekérdezése hibára futott: {e}", exc_info=True)
        vols, errors, done = [], [str(e)], False
    for e in errors:
        logging.warning(f"[BITLOCKER] Lekérdezési hiba: {e}")
    logging.info(f"[BITLOCKER] {[(v['mount'], v['state'], v['percent'], v['auto_unlock'], v['auto_keys']) for v in vols]}, végigért={done}")
    if not vols:
        why = errors[0] if errors else 'a lekérdezés nem válaszolt'
        return {'volumes': [], 'status': f'Nem kérdezhető le ({why})', 'color': 'unknown', 'percent': None, 'busy': False}
    enc = [v for v in vols if v['state'] not in ('off', 'unknown')]
    if enc:
        status, color = '; '.join(f"{v['mount']} {v['text']}" for v in enc), enc[0]['color']
    elif any(v['state'] == 'unknown' for v in vols):
        status, color = 'Nem minden meghajtó állapota olvasható', 'unknown'
    else:
        status, color = 'Nincs titkosított meghajtó', 'enabled'
    busy = [v for v in vols if v['state'] in _BUSY]
    return {'volumes': vols, 'status': status, 'color': color,
            'percent': busy[0]['percent'] if busy else None, 'busy': bool(busy)}


def disable_bitlocker(run, mount=None):
    """A titkosítás kikapcsolása egy meghajtón (None = a rendszermeghajtó); a visszafejtés a háttérben
    fut. Visszatérés: (elindult-e, hibaszöveg). A verdikt a VISSZAOLVASÁS (2026-10-12): a parancs
    `-ErrorAction Stop` nélkül el sem indult visszafejtésre is 0-t adott."""
    mount = str(mount or os.environ.get('SystemDrive') or 'C:').upper()
    if not _DRIVE.match(mount):
        logging.error(f"[BITLOCKER] Érvénytelen meghajtó: {mount!r}")
        return False, f'érvénytelen meghajtó: {mount}'

    def find():
        st = get_bitlocker_status(run)
        return next((v for v in st['volumes'] if v['mount'] == mount), None), st

    v, st = find()
    if not v:
        return False, f"a(z) {mount} meghajtó állapota nem olvasható: {st['status']}"
    if v['state'] == 'off':
        logging.info(f"[BITLOCKER] {mount} nincs titkosítva - nincs teendő.")
        return True, ''
    if v['blocked'] or not v['can_disable']:
        logging.warning(f"[BITLOCKER] {mount} most nem kapcsolható ki: {v['blocked'] or v['text']}")
        return False, v['blocked'] or v['text']

    def cmd(ps):
        res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], timeout=BL_DISABLE_TIMEOUT)
        return '' if res.returncode == 0 else (res.stderr or res.stdout or f'kód: {res.returncode}').strip()[:400]

    if v['system'] and v['auto_keys']:
        logging.warning("[BITLOCKER] ÁRVA AUTOMATIKUS FELOLDÓ-KULCSOK TÖRLÉSE (nincs hozzájuk titkosított meghajtó a gépben)")
        err = cmd("Clear-BitLockerAutoUnlock -ErrorAction Stop | Out-Null")
        if err:
            return False, f'a más meghajtók feloldó-kulcsa nem törölhető: {err}'
    logging.warning(f"[BITLOCKER] TITKOSÍTÁS KIKAPCSOLÁSA: {mount}")
    err = cmd(f"Disable-BitLocker -MountPoint '{mount}' -ErrorAction Stop | Out-Null")
    if err:
        return False, err
    v, st = find()
    if not v or v['state'] not in ('decrypting', 'off'):
        logging.error(f"[BITLOCKER] {mount}: a Disable-BitLocker után az állapot: {v or st['status']}")
        return False, f"a parancs lefutott, de az állapot nem változott: {v['text'] if v else st['status']}"
    return True, ''
