"""BCD / boot-betöltő újraírás egy MÁSIK, nem induló Windowshoz - KÖZÖS mag (a Mentés nézet és a
CLI offline visszaállítása utáni választható lépés).

ÚJRAÍRVA 2026-12-28 (a Mentés nézet átnézése). A régi változat három hibája, mind mérve/olvasva:
  1. SOHA nem találta meg az EFI-partíciót: a `diskpart`-ot `input=`-tal hívta, a közös `_run`
     pedig `stdin=DEVNULL`-t is adott hozzá, amire a Python `ValueError`-t dob. A hibát elnyelte,
     és mindig a tartalék futott.
  2. A tartalék `bcdboot <cél>\\Windows /f ALL` volt, `/s` NÉLKÜL: ez annak a gépnek a
     boot-partícióját írja át, AMELYIKEN FUT. Egy USB-n rákötött lemeznél a szerelő saját gépe
     kapott új alapértelmezett Windowst, a javítandó lemez semmit - és „✅ sikeresen újraépítve” jött.
  3. A `bootrec` szintén a futó gép rendszerlemezén dolgozik.

MOST: a cél-Windows lemezén keressük meg a boot-partíciót (nyelvfüggetlen lekérdezéssel, lásd
`win32.list_volumes` / `disk_layout`), a `bcdboot` MINDIG megnevezett célt (`/s`) kap, a verdikt a
boot-fájlok visszaolvasása. Ha a lemezen nincs boot-partíció, nem nyúlunk semmihez, és kimondjuk:
azt a BootFixer tudja létrehozni.

A GUI "BCD Boot Hiba Javítása" GOMBJA ettől független: az a felhasználó saját BootFixer.cmd
tooljának letöltője (app/gui/bcd.py), és NEM ezt a javítást futtatja.
"""

# === AUTO-IMPORTS ===
import os
import logging
from app import win32
# === /AUTO-IMPORTS ===

BOOTFIXER_HINT = ('Új boot-partíciót a BootFixer tud létrehozni (Mentés és Visszaállítás → '
                  'Mentőeszközök → BootFixer).')
# A visszaolvasott boot-fájlok (a boot-partíció gyökeréhez képest).
UEFI_FILES = (r'EFI\Microsoft\Boot\BCD', r'EFI\Microsoft\Boot\bootmgfw.efi')
BIOS_FILES = (r'Boot\BCD', r'bootmgr')


def in_winpe():
    return os.environ.get('SystemDrive', 'C:').upper() == 'X:'


def _has_files(volume_path, files):
    """Megvannak-e a boot-fájlok a köteten? Betűjel nélkül, a kötet GUID-útján nézzük."""
    return all(os.path.isfile(volume_path + f) for f in files)


def find_boot_partition(target_root):
    """Melyik partícióról indul(na) a `target_root` (`D:\\`) Windowsa?

    Visszatérés: ({'kind': 'UEFI'|'BIOS', 'volume': <kötet-GUID út>, 'mounts': [...], 'disk',
    'number'}, None), vagy (None, <miért nem>). A cél-Windows SAJÁT lemezén keresünk. Másik
    lemezen csak WinPE alatt, és csak akkor, ha pontosan egy beépített lemez EFI-partícióján
    vannak már Windows boot-fájlok (két lemezes gép: a Windows az egyiken, az EFI a másikon).
    Futó Windowsból egy másik lemez EFI-partíciója a szerelő gépéé lehet, ahhoz nem nyúlunk."""
    root = target_root[:1].upper() + ':\\'
    try:
        vols = win32.list_volumes()
    except OSError as e:
        logging.warning(f"[BCD] A kötetek nem kérdezhetők le: {e}")
        return None, f'A lemezek nem kérdezhetők le ({e}).'
    home = next((v for v in vols if root in [m.upper() for m in v['mounts']]), None)
    if not home or home['disk'] is None:
        logging.warning(f"[BCD] {root} lemeze nem azonosítható: {home}")
        return None, f'Nem állapítható meg, melyik fizikai lemezen van a(z) {root}.'

    def volume_at(disk, part):
        return next((v for v in vols if v['disk'] == disk and v['offset'] == part['offset']), None)

    def entry(kind, disk, part, vol):
        return {'kind': kind, 'volume': vol['path'], 'mounts': list(vol['mounts']), 'disk': disk,
                'number': part['number']}
    try:
        layout = win32.disk_layout(home['disk'])
    except OSError as e:
        logging.warning(f"[BCD] A(z) {home['disk']}. lemez partíciós táblája nem olvasható: {e}")
        return None, f'A(z) {root} lemezének partíciós táblája nem olvasható ({e}).'
    logging.info(f"[BCD] {root} -> {home['disk']}. lemez, {layout['style']}, partíciók: {layout['partitions']}")
    for p in layout['partitions']:
        if p['efi']:
            vol = volume_at(home['disk'], p)
            if vol:
                return entry('UEFI', home['disk'], p, vol), None
            logging.warning(f"[BCD] Az EFI-partícióhoz ({p}) nem tartozik kötet.")
    if layout['style'] == 'MBR':
        for p in layout['partitions']:
            vol = p['active'] and volume_at(home['disk'], p)
            if vol:
                return entry('BIOS', home['disk'], p, vol), None
    if in_winpe():
        found = []
        for disk in sorted({v['disk'] for v in vols if v['fixed'] and v['disk'] not in (None, home['disk'])}):
            try:
                parts = win32.disk_layout(disk)['partitions']
            except OSError as e:
                logging.warning(f"[BCD] A(z) {disk}. lemez nem olvasható: {e}")
                continue
            for p in parts:
                vol = p['efi'] and volume_at(disk, p)
                if vol and _has_files(vol['path'], UEFI_FILES):
                    found.append(entry('UEFI', disk, p, vol))
        logging.info(f"[BCD] Más beépített lemezek EFI-partíciói Windows boot-fájlokkal: {found}")
        if len(found) == 1:
            return found[0], None
        if found:
            return None, (f'A(z) {root} lemezén nincs boot-partíció, másik lemezen viszont {len(found)} is van - '
                          f'nem dönthető el, melyik tartozik hozzá.')
    return None, f'A(z) {root} lemezén nincs boot-partíció.'


def _free_root(vols):
    used = {m[0].upper() for v in vols for m in v['mounts']}
    for c in 'STUVWYZRQP':
        if c not in used and not os.path.exists(c + ':\\'):
            return c + ':\\'
    return None


def _mounted_at(volume_path, root):
    try:
        return any(v['path'] == volume_path and root in v['mounts'] for v in win32.list_volumes())
    except OSError:
        return False


def _diskpart(run, part, action):
    """Tartalék a betűjelhez: csak PARANCSOT adunk a diskpartnak, a kimenetét nem értelmezzük."""
    try:
        run(['diskpart'], input=f"select disk {part['disk']}\nselect partition {part['number']}\n{action}\n",
            timeout=60)
    except OSError as e:
        logging.warning(f"[BCD] A diskpart nem futtatható: {e}")


def _assign_letter(run, part):
    """Ideiglenes betűjel a boot-partíciónak. Visszatérés: `S:\\` (visszaolvasva), vagy None."""
    try:
        root = _free_root(win32.list_volumes())
    except OSError:
        root = None
    if not root:
        return None
    win32.mount_volume(part['volume'], root)
    if _mounted_at(part['volume'], root):
        return root
    _diskpart(run, part, f'assign letter={root[0]}')
    return root if _mounted_at(part['volume'], root) else None


def _release_letter(run, part, root, log):
    win32.unmount_volume(root)
    if _mounted_at(part['volume'], root):
        _diskpart(run, part, f'remove letter={root[0]}')
    if _mounted_at(part['volume'], root):
        logging.warning(f"[BCD] A(z) {root} ideiglenes betűjel a boot-partíción maradt.")
        log(f'ℹ️ A boot-partíció ideiglenes betűjele ({root}) nem vehető le - újraindítás után eltűnik.'
            if in_winpe() else f'⚠️ A boot-partíció ideiglenes betűjele ({root}) megmaradt - a Lemezkezelőben vehető le.')


def _run_bcdboot(run, args, target_root):
    """`bcdboot` a futó rendszerből; ha ott nincs (szegényes WinPE), a cél-Windowsé."""
    res = None
    for exe in ('bcdboot', os.path.join(target_root, 'Windows', 'System32', 'bcdboot.exe')):
        try:
            res = run([exe] + args, timeout=300)
        except OSError as e:
            logging.warning(f"[BCD] {exe} nem futtatható: {e}")
            continue
        if res.returncode == 0:
            return res
    return res


def repair_bcd(run, log, target_drive):
    """A `target_drive`-on (`D:\\`) lévő Windows boot-betöltőjének újraírása a SAJÁT
    boot-partíciójára. True CSAK akkor, ha a bcdboot 0-val tért vissza ÉS a boot-fájlok
    visszaolvasva ott vannak. A futó gép boot-partíciójához nem nyúl."""
    root = target_drive[:1].upper() + ':\\'
    windows = root + 'Windows'
    if not os.path.isdir(windows):
        log(f'⚠️ Windows mappa nem található: {windows}')
        return False
    part, why = find_boot_partition(root)
    if not part:
        logging.error(f"[BCD] {root}: nincs mit javítani - {why}")
        log(f'❌ {why} {BOOTFIXER_HINT}')
        return False
    uefi = part['kind'] == 'UEFI'
    log(f"Boot-partíció: {part['disk']}. lemez, {part['number']}. partíció ({'UEFI' if uefi else 'Legacy/BIOS'})")
    letter = part['mounts'][0] if part['mounts'] else None
    ours = None
    if not letter:
        letter = ours = _assign_letter(run, part)
    if not letter:
        logging.error(f"[BCD] A boot-partíció nem kapott betűjelet: {part}")
        log(f'❌ A boot-partíció nem érhető el (nem kapott betűjelet). {BOOTFIXER_HINT}')
        return False
    try:
        args = [windows, '/s', letter.rstrip('\\'), '/f', part['kind']]
        logging.info(f"[BCD] bcdboot {' '.join(args)}")
        log(f"bcdboot {' '.join(args)}")
        res = _run_bcdboot(run, args, root)
        rc = getattr(res, 'returncode', None)
        present = _has_files(part['volume'], UEFI_FILES if uefi else BIOS_FILES)
    finally:
        if ours:
            _release_letter(run, part, ours, log)
    ok = rc == 0 and present
    logging.log(logging.INFO if ok else logging.ERROR,
                f"[BCD] bcdboot kód: {rc}, boot-fájlok a partíción: {present} -> {'rendben' if ok else 'SIKERTELEN'}")
    if not ok:
        detail = ((getattr(res, 'stderr', '') or '').strip() or (getattr(res, 'stdout', '') or '').strip())[:300]
        log(f'❌ A bcdboot nem járt sikerrel (kód: {rc}{"" if present else "; a boot-fájlok hiányoznak"}). '
            f'{detail} {BOOTFIXER_HINT}')
        return False
    log('✅ A boot-betöltő újraírva, a boot-fájlok visszaolvasva.')
    if uefi and not in_winpe():
        sysdrv = os.environ.get('SystemDrive', 'C:')
        log(f'ℹ️ A bcdboot annak a gépnek a boot-sorrendjét is átírja, amelyiken fut. Ha ez a gép a lemez '
            f'leválasztása után nem a saját Windowsát indítaná: rendszergazdai parancssorban '
            f'bcdboot {sysdrv}\\Windows')
    return True
