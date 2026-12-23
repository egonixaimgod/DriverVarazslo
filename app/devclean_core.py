"""Tiszta lap: a fix által törölt driverű eszközök eltávolítása (2026-12-16).

MIÉRT (explicit user decision, 2026-12-16: *„MINDENT amit töröltünk újrakötünk utána!”*):
a `pnputil /delete-driver /uninstall` csak lehúzza a drivert, az eszköz a Windowsban marad a
régi beállításaival együtt (`Enum\\…\\Device Parameters`, a driver-kulcs, a hangvégpontok). Az
új driver erre a régi állapotra megy fel. Terepen ebből lett a Dóra_PC halott hangeffekt-
hivatkozása (12-04) és a HidHide eszköz-szintű szűrője (12-05). A cél: a hardver driver-
szempontból olyan legyen, mint egy szűz Windowson.

MÉRVE (2026-12-16, a fejlesztő gépén, élőben, jelölő-értékekkel; docs/terep/terepi-javitasi-korok.md,
grep: `remove-device`): a `/remove-device` az `Enum\\<példány>` kulcsot teljesen törli, a
`/scan-devices` után az eszköz új, tiszta driver-kulccsal és új hangvégpont-azonosítókkal jön
vissza (NVIDIA HDMI-hang, Razer egér; mindkettő 15 mp alatt `OK`).

AZ EGYETLEN KIVÉTEL: a rendszerlemez eszközlánca (a futó Windows arról a lemezről megy). Ha a
lánc nem azonosítható, biztonsági alapállapot: tároló-osztályú eszköz, és aminek tároló a
leszármazottja, kimarad. A virtuális (ROOT/SWD) eszközök nem jönnek vissza - ez szándékos: a
driverüket a fix törölte, egy szűz Windowson nincsenek (explicit user decision, ugyanaz).

A verdikt a visszaolvasás: az eszköz az eltávolítás után nincs az eszközfában (a `/scan-devices`
ELŐTT nézzük), VAGY új példányként van benne. A Windows ugyanis magától is újra felismerheti, mielőtt
visszaolvasnánk (2026-12-22, Lenovo 20Q1: 6 eszköz, a pnputil szerint mind „removed successfully”).
Az új példány jele az első telepítés ideje (`first_install`): az `Enum`-kulccsal együtt törlődik."""
import logging

from app.common import CMD_TIMEOUT_RETURNCODE, spawn_failed

REMOVE_DEVICE_TIMEOUT = 120
SCAN_DEVICES_TIMEOUT = 300
# Ennyi EGYMÁS UTÁNI időtúllépés után a Windows eszközkezelője beragadt: a többi eszköz is ugyanígy
# járna (a törlési fázis ugyanezt a szabályt használja).
MAX_CONSECUTIVE_TIMEOUTS = 2
CM_PROB_FAILED_INSTALL = 28        # nincs telepítve driver
# Ezek a tároló-osztályok: ha a rendszerlemez lánca nem azonosítható, ezekhez nem nyúlunk.
STORAGE_CLASSES = {'SCSIADAPTER', 'HDC', 'DISKDRIVE'}


def _upper(s):
    return str(s or '').strip().upper()


def select_devices(nodes, deleted_infs, boot_ids, boot_detected):
    """Melyik JELEN LÉVŐ eszközt kell eltávolítani: amelyiknek a kötött INF-jét a fix most törölte.

    Visszatérés: (todo, skipped) - `todo` a node-ok listája a legmélyebbtől a gyökér felé (a
    gyerek előbb megy, így a szülő eltávolítása nem teszi „nem található”-vá a gyereket);
    `skipped` = [(node, ok)]."""
    deleted = {str(i or '').strip().lower() for i in deleted_infs or () if i}
    present = [n for n in nodes or [] if n.get('present')]
    by_id = {_upper(n.get('id')): n for n in present}
    boot = {_upper(i) for i in boot_ids or ()}

    def depth(n):
        d, cur, seen = 0, _upper(n.get('parent')), set()
        while cur in by_id and cur not in seen:
            seen.add(cur)
            d += 1
            cur = _upper(by_id[cur].get('parent'))
        return d

    storage_ancestors = set()
    if not boot_detected:
        for n in present:
            if _upper(n.get('cls')) in STORAGE_CLASSES:
                cur, seen = _upper(n.get('parent')), set()
                while cur in by_id and cur not in seen:
                    seen.add(cur)
                    storage_ancestors.add(cur)
                    cur = _upper(by_id[cur].get('parent'))

    todo, skipped = [], []
    for n in present:
        if str(n.get('inf') or '').strip().lower() not in deleted:
            continue
        nid = _upper(n.get('id'))
        if nid in boot:
            skipped.append((n, 'a rendszerlemez eszközláncán van'))
        elif not boot_detected and (_upper(n.get('cls')) in STORAGE_CLASSES or nid in storage_ancestors):
            skipped.append((n, 'tároló (a rendszerlemez lánca nem azonosítható - biztonsági alapállapot)'))
        else:
            todo.append(n)
    todo.sort(key=depth, reverse=True)
    return todo, skipped


def remove_devices(run, nodes, deleted_infs, boot_ids, boot_detected, node_fn,
                   log=None, check_cancel=None):
    """A törölt driverű eszközök eltávolítása + egy `/scan-devices`.

    `run`: a `_run` (CommandResult), `node_fn`: az eszközfa-olvasó (visszaolvasáshoz).
    Visszatérés: {'removed': [név], 'failed': [(név, ok)], 'skipped': [(név, ok)],
    'scan_ok': bool, 'aborted': str|None}."""
    log = log or (lambda m: None)
    out = {'removed': [], 'failed': [], 'skipped': [], 'scan_ok': False, 'aborted': None}
    todo, skipped = select_devices(nodes, deleted_infs, boot_ids, boot_detected)

    def name(n):
        return n.get('friendly') or n.get('desc') or n.get('id')

    for n, why in skipped:
        out['skipped'].append((name(n), why))
        logging.info(f"[DEVCLEAN] KIHAGYVA: {name(n)} [{n.get('cls')}] {n.get('id')} - {why}")
    logging.info(f"[DEVCLEAN] Tiszta lap: {len(todo)} eszköz eltávolítása (törölt INF-ek: "
                 f"{len(set(deleted_infs or ()))}, kihagyva: {len(skipped)}).")
    if not todo:
        return out
    log(f'\n🧹 Tiszta lap: {len(todo)} eszköz eltávolítása, hogy a Windows régi beállítások nélkül derítse fel őket...')

    tried, timeouts = [], 0
    for n in todo:
        if check_cancel and check_cancel():
            out['aborted'] = 'megszakítva'
            break
        nid = n.get('id')
        logging.info(f"[DEVCLEAN] ELTÁVOLÍTÁS: {name(n)} [{n.get('cls')}] {nid} (INF: {n.get('inf')})")
        res = run(['pnputil', '/remove-device', nid], timeout=REMOVE_DEVICE_TIMEOUT, ok_codes=(0, 3010))
        if spawn_failed(res):
            out['aborted'] = 'a Windows nem tud új folyamatot indítani (0xC0000142)'
            logging.warning(f"[DEVCLEAN] {out['aborted']} - az eltávolítás itt megáll.")
            break
        tried.append((n, getattr(res, 'returncode', None), (getattr(res, 'stdout', '') or '').strip()[-300:]))
        timeouts = timeouts + 1 if getattr(res, 'returncode', None) == CMD_TIMEOUT_RETURNCODE else 0
        if timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
            out['aborted'] = f'a Windows eszközkezelője nem válaszol ({timeouts} egymás utáni időtúllépés)'
            logging.warning(f"[DEVCLEAN] {out['aborted']} - az eltávolítás itt megáll; érintetlen: "
                            f"{[name(x) for x in todo[len(tried):]]}")
            break

    # VISSZAOLVASÁS a felderítés ELŐTT: ami el lett távolítva, az nincs az eszközfában.
    try:
        after = {_upper(x.get('id')): x.get('first_install') for x in node_fn()}
    except Exception as e:
        logging.warning(f"[DEVCLEAN] Az eszközfa nem olvasható vissza: {e}", exc_info=True)
        after = None
    for n, rc, txt in tried:
        if after is None:
            out['failed'].append((name(n), 'nem ellenőrizhető (az eszközfa nem olvasható)'))
        elif _upper(n.get('id')) not in after:
            out['removed'].append(name(n))
        elif n.get('first_install') and after[_upper(n.get('id'))] != n['first_install']:
            out['removed'].append(name(n))
            logging.info(f"[DEVCLEAN] Eltávolítva, a Windows már új példányként fel is ismerte: {name(n)} {n.get('id')} "
                         f"(első telepítés: {n['first_install']} -> {after[_upper(n.get('id'))]})")
        else:
            out['failed'].append((name(n), f'a Windows nem távolította el (kód={rc}): {txt[-160:]}'))
            logging.warning(f"[DEVCLEAN] NEM távolította el: {name(n)} {n.get('id')} kód={rc}: {txt}")

    scan = run(['pnputil', '/scan-devices'], timeout=SCAN_DEVICES_TIMEOUT)
    out['scan_ok'] = getattr(scan, 'returncode', 1) == 0
    if not out['scan_ok']:
        logging.warning(f"[DEVCLEAN] /scan-devices kód={getattr(scan, 'returncode', '?')} - az újraindítás "
                        f"úgyis felderíti az eszközöket.")
    logging.info(f"[DEVCLEAN] Kész: {len(out['removed'])} eltávolítva, {len(out['failed'])} sikertelen, "
                 f"{len(out['skipped'])} kihagyva" + (f", MEGÁLLT: {out['aborted']}" if out['aborted'] else '') + '.')
    if out['removed']:
        log(f"   ✅ {len(out['removed'])} eszköz eltávolítva - újraindítás után tiszta lappal jönnek vissza.")
    for nm, why in out['failed']:
        log(f'   ⚠️ {nm}: {why}')
    if out['aborted']:
        log(f"   ⚠️ Az eltávolítás megállt ({out['aborted']}) - a maradék eszköz a régi beállításaival marad.")
    return out


def remove_driverless_virtual(run, nodes, node_fn, log=None):
    """A driver nélkül maradt VIRTUÁLIS (`ROOT\\`) eszközök eltávolítása a lánc végén, teljes és eredménytelen
    keresés után (2026-12-23, Lenovo 20Q1: egy régi gamepad-program busza, kód 28, két fixen át hibakódosként).

    Az ilyen csomópontot egy program hozta létre, hardver nincs mögötte, és driver nélkül nem csinál semmit; egy
    szűz Windowson nincs ott (ugyanaz a döntés, mint a tiszta lapé). Aminek van drivere, ahhoz nem nyúl, akkor
    sem, ha hibás. Visszatérés: {'removed': [név], 'failed': [(név, ok)]}; a verdikt a visszaolvasott eszközfa."""
    log = log or (lambda m: None)
    out = {'removed': [], 'failed': []}
    todo = [n for n in nodes or [] if n.get('present') and n.get('problem') == CM_PROB_FAILED_INSTALL
            and _upper(n.get('id')).startswith('ROOT\\')]
    if not todo:
        logging.info("[DEVCLEAN] Nincs driver nélkül maradt virtuális eszköz.")
        return out
    codes = {}
    for n in todo:
        logging.info(f"[DEVCLEAN] ELTÁVOLÍTÁS (driver nélküli virtuális eszköz): {n.get('desc')} [{n.get('cls')}] "
                     f"{n.get('id')} {n.get('hwids')}")
        res = run(['pnputil', '/remove-device', n['id']], timeout=REMOVE_DEVICE_TIMEOUT, ok_codes=(0, 3010))
        codes[n['id']] = getattr(res, 'returncode', None)
        if spawn_failed(res):
            break
    try:
        after = {_upper(x.get('id')) for x in node_fn() if x.get('present')}
    except Exception as e:
        logging.warning(f"[DEVCLEAN] Az eszközfa nem olvasható vissza: {e}", exc_info=True)
        after = None
    for n in todo:
        nm = n.get('friendly') or n.get('desc') or n['id']
        if after is not None and _upper(n['id']) not in after:
            out['removed'].append(nm)
            log(f'🧹 Driver nélkül maradt virtuális eszköz eltávolítva: {nm} (egy korábbi program hagyta itt; ha a '
                f'program kell, telepítsd újra).')
        else:
            why = 'nem ellenőrizhető' if after is None else f"a Windows nem távolította el (kód={codes.get(n['id'])})"
            out['failed'].append((nm, why))
            log(f'⚠️ Driver nélküli virtuális eszköz: {nm} - {why}.')
            logging.warning(f"[DEVCLEAN] {nm} {n['id']}: {why}")
    return out
