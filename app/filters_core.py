"""Halott szűrő-driver bejegyzések takarítása (eszközosztályok ÉS egyes eszközök).

MIÉRT KELL (2026-12-05, a fejlesztő ASRock B450M Pro4 gépe, Build 450, 1 kattintásos fix):
a Nefarius HidHide (kontroller-elrejtő program) a saját szolgáltatását SZŰRŐKÉNT jegyzi be
a HIDClass, XboxComposite és XnaComposite eszközosztályra
(`Control\\Class\\{guid}\\UpperFilters` = `HidHide`). A fix `pnputil /delete-driver
/uninstall /force`-szal törölte a csomagot és a szolgáltatást ("Deleted service 'HidHide'",
"Reboot required to stop service"), az osztály-bejegyzést NEM - ezt se a pnputil, se a
Windows nem takarítja. Újraindítás után az osztály minden eszköze egy nem létező szűrőt
próbált betölteni: egyetlen USB-s billentyűzet és egér sem indult, a jelszót nem lehetett
beírni, a lánc a bejelentkezésnél megállt. "AMI TÖRÖL, AZ TÖRÖL" (1. elv): a törlés itt
fejeződik be.

HOL: ugyanez a hivatkozás két helyen lehet, mindkettőt nézzük:
  * osztály: `Control\\Class\\{guid}\\UpperFilters|LowerFilters` (az osztály MINDEN eszköze);
  * egy eszköz: `Enum\\<busz>\\<azonosító>\\<példány>\\UpperFilters|LowerFilters`.
És két Windowson: a futón (`SYSTEM\\CurrentControlSet`), illetve egy másik, nem futó Windows
lemezén - annak a SYSTEM-hive-ját betöltjük (`reg load`), és a `Select\\Current` vezérlőkészletét
javítjuk (a Driverek nézet „Másik Windows” törlése után).

MIT VESZÜNK KI - CSAK EZT:
  * a listából azt a NEVET, amelynek a szolgáltatása halott: a `Services\\<név>` kulcs nincs
    meg, VAGY törlésre van jelölve (`DeleteFlag` = 1 - egy FUTÓ driver szolgáltatását a
    Windows csak megjelöli, a kulcs az újraindításig megmarad; a HidHide pontosan így járt,
    élőben mérve);
  * a lista többi neve érintetlen marad, a sorrendjük is; üres lista helyett az érték törlődik.
Ha egy szolgáltatás állapota nem olvasható (nem "nincs meg"-hiba), a név MARAD, és a napló
kimondja (3. elv). Egy élő szűrő (`partmgr`, `fvevol`, `kbdclass`…) kivétele a gépet
indíthatatlanná tenné, ezért más jel (pl. hiányzó .sys) NEM dönt: a HidHide.sys a törlés
után is a lemezen maradt.

A rendszergazda az osztály- és az eszközpéldány-kulcsot is írhatja (mérve:
`BUILTIN\\Administrators: FullControl` mindkettőn).
"""
import gc
import logging
import os
import time

try:
    import winreg
except ImportError:            # nem Windows (csak a tesztekhez/importhoz)
    winreg = None

LIVE_BASE = r'SYSTEM\CurrentControlSet'
OFFLINE_MOUNT = 'DV_OFFLINE_SYSTEM'
FILTER_VALUES = ('UpperFilters', 'LowerFilters')


def select_dead(entries, service_state):
    """Tiszta döntés. `entries`: [{'key','label','values':{'UpperFilters':[...], ...}}] (a kulcs a
    vezérlőkészlethez képest relatív: `Control\\Class\\{…}` vagy `Enum\\…`); `service_state`:
    {kisbetűs név: 'ok'|'dead'|None}. Visszatérés: (változások, nem eldönthető) - változás:
    {'key','label','value','old','new','dead'}; nem eldönthető: (kulcs, érték, név)."""
    changes, unknown = [], []
    for e in entries:
        for vn, names in (e.get('values') or {}).items():
            dead = []
            for n in names:
                if not n:
                    continue
                st = service_state.get(n.lower())
                if st == 'dead':
                    dead.append(n)
                elif st is None:
                    unknown.append((e['key'], vn, n))
            if dead:
                changes.append({'key': e['key'], 'label': e.get('label') or '', 'value': vn,
                                'old': list(names), 'new': [n for n in names if n not in dead],
                                'dead': dead})
    return changes, unknown


# ---------------------------------------------------------------------------
# A valódi gép (winreg). A tesztek ezeket csonkolják (tests/__init__.py).
# ---------------------------------------------------------------------------

def _filters_of(k, where):
    vals = {}
    for vn in FILTER_VALUES:
        try:
            data, typ = winreg.QueryValueEx(k, vn)
        except FileNotFoundError:
            continue
        if typ != winreg.REG_MULTI_SZ:
            logging.info(f"[FILTERS] {where} {vn} nem lista ({typ}) - nem nyúlunk hozzá.")
            continue
        if data:
            vals[vn] = list(data)
    return vals


def _label(k, *names):
    for n in names:
        try:
            v = str(winreg.QueryValueEx(k, n)[0] or '')
        except OSError:
            continue
        if v:
            return v.rsplit(';', 1)[-1]        # '@input.inf,%hid…%;HID Keyboard Device' -> a név
    return ''


def _subkeys(k):
    i = 0
    while True:
        try:
            yield winreg.EnumKey(k, i)
        except OSError:
            return
        i += 1


def _read_entries(base=LIVE_BASE):
    """Az összes osztály és eszközpéldány nem üres REG_MULTI_SZ szűrő-listája."""
    out = []
    hk = winreg.HKEY_LOCAL_MACHINE
    with winreg.OpenKey(hk, base + r'\Control\Class') as root:
        for guid in list(_subkeys(root)):
            rel = r'Control\Class' + '\\' + guid
            try:
                with winreg.OpenKey(root, guid) as k:
                    vals = _filters_of(k, rel)
                    if vals:
                        out.append({'key': rel, 'label': _label(k, 'Class'), 'values': vals})
            except OSError as e:
                logging.warning(f"[FILTERS] {rel} nem olvasható: {e}")
    with winreg.OpenKey(hk, base + r'\Enum') as enum:
        for bus in list(_subkeys(enum)):
            try:
                bk = winreg.OpenKey(enum, bus)
            except OSError as e:
                logging.warning(f"[FILTERS] Enum\\{bus} nem olvasható: {e}")
                continue
            with bk:
                for dev in list(_subkeys(bk)):
                    try:
                        dk = winreg.OpenKey(bk, dev)
                    except OSError as e:
                        logging.warning(f"[FILTERS] Enum\\{bus}\\{dev} nem olvasható: {e}")
                        continue
                    with dk:
                        for inst in list(_subkeys(dk)):
                            rel = '\\'.join(('Enum', bus, dev, inst))
                            try:
                                with winreg.OpenKey(dk, inst) as k:
                                    vals = _filters_of(k, rel)
                                    if vals:
                                        out.append({'key': rel, 'values': vals,
                                                    'label': _label(k, 'FriendlyName', 'DeviceDesc')})
                            except OSError as e:
                                logging.warning(f"[FILTERS] {rel} nem olvasható: {e}")
    return out


def _service_state(name, base=LIVE_BASE):
    """'ok' / 'dead' (nincs kulcs, vagy törlésre jelölve) / None (nem olvasható)."""
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base + r'\Services' + '\\' + name)
    except FileNotFoundError:
        return 'dead'
    except OSError as e:
        logging.warning(f"[FILTERS] A(z) {name} szolgáltatás nem olvasható: {e}")
        return None
    with k:
        try:
            flag = winreg.QueryValueEx(k, 'DeleteFlag')[0]
        except FileNotFoundError:
            return 'ok'
        except OSError as e:
            logging.warning(f"[FILTERS] A(z) {name} DeleteFlag nem olvasható: {e}")
            return None
    return 'dead' if flag == 1 else 'ok'


def _write_value(key, value, names, base=LIVE_BASE):
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base + '\\' + key, 0,
                        winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
        if names:
            winreg.SetValueEx(k, value, 0, winreg.REG_MULTI_SZ, names)
        else:
            winreg.DeleteValue(k, value)


def _where(ch):
    return ch['label'] or ch['key']


def clean_dead_filters(log=None, base=LIVE_BASE):
    """Megkeresi és kiveszi a halott szűrő-bejegyzéseket a `base` vezérlőkészletben. Visszatérés:
    {'changed': [...], 'failed': [(változás, hiba)], 'unknown': [...]}.
    `log(szöveg)`: a felületre szánt sorok (ha nincs teendő, nem ír ki semmit)."""
    say = log or (lambda m: None)
    t0 = time.monotonic()
    entries = _read_entries(base)
    names = {n.lower() for e in entries for lst in e['values'].values() for n in lst if n}
    state = {n: _service_state(n, base) for n in names}
    changes, unknown = select_dead(entries, state)
    logging.info(f"[FILTERS] {base}: {len(entries)} kulcs szűrővel (osztály + eszköz), {len(names)} "
                 f"szűrő-név (halott: {sorted(n for n, s in state.items() if s == 'dead')}, "
                 f"nem eldönthető: {sorted(n for n, s in state.items() if s is None)}) -> "
                 f"javítandó bejegyzés: {len(changes)} ({time.monotonic() - t0:.2f} mp)")
    for k, vn, n in unknown:
        logging.info(f"[FILTERS] MARAD (nem eldönthető): {k} {vn} {n}")
    failed, written = [], []
    for ch in changes:
        logging.warning(f"[FILTERS] TÖRLÉS: {base}\\{ch['key']} [{ch['label']}] {ch['value']}: {ch['old']} -> "
                        f"{ch['new'] or '(érték törölve)'} - a(z) {ch['dead']} szolgáltatása nincs meg "
                        f"/ törlésre jelölt, újraindítás után ezek az eszközök nem indulnának.")
        try:
            _write_value(ch['key'], ch['value'], ch['new'], base)
        except OSError as e:
            logging.error(f"[FILTERS] A bejegyzés javítása nem sikerült: {e}")
            failed.append((ch, str(e)))
            continue
        written.append(ch)
    # VERDIKT: A VISSZAOLVASÁS (4. elv), nem az, hogy az írás nem dobott.
    changed = []
    if written:
        now = {e['key']: e['values'] for e in _read_entries(base)}
        for ch in written:
            got = now.get(ch['key'], {}).get(ch['value'], [])
            if got == ch['new']:
                changed.append(ch)
            else:
                logging.error(f"[FILTERS] A visszaolvasás szerint NEM változott: {ch['key']} {ch['value']} = {got}")
                failed.append((ch, f'a visszaolvasás szerint: {got}'))
    if changed:
        say(f"🧹 {len(changed)} halott szűrő-bejegyzés kivéve ("
            + '; '.join(f"{_where(ch)}: {', '.join(ch['dead'])}" for ch in changed)
            + ") - a törölt driver szűrője nélkül az eszközök az újraindítás után is elindulnak.")
    if failed:
        say(f"❌ {len(failed)} halott szűrő-bejegyzést NEM sikerült kivenni ("
            + '; '.join(f"{_where(ch)}: {', '.join(ch['dead'])}" for ch, _e in failed)
            + ") - újraindítás után ezek az eszközök (pl. billentyűzet, egér) nem indulnának el!")
    logging.info(f"[FILTERS] Eredmény: javítva {len(changed)}, sikertelen {len(failed)}, "
                 f"marad (nem eldönthető) {len(unknown)}.")
    return {'changed': changed, 'failed': failed, 'unknown': unknown}


def _current_control_set(mount):
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, mount + r'\Select') as k:
        return int(winreg.QueryValueEx(k, 'Current')[0])


def _mounted(mount):
    try:
        winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, mount).Close()
        return True
    except OSError:
        return False


def clean_offline_dead_filters(run, target_root, log=None):
    """Ugyanez egy másik, NEM futó Windowson (`target_root` = a lemez gyökere, pl. `D:\\`): a
    SYSTEM-hive betöltése, javítás a `Select\\Current` vezérlőkészletben, leválasztás.
    None = nem ellenőrizhető (a hive nem tölthető be / nem olvasható) - a hívó kimondja."""
    say = log or (lambda m: None)
    hive = os.path.join(target_root, 'Windows', 'System32', 'config', 'SYSTEM')
    key = 'HKLM\\' + OFFLINE_MOUNT
    if _mounted(OFFLINE_MOUNT):            # egy korábbi, félbemaradt futás itt hagyta
        logging.warning(f"[FILTERS] {key} már be van töltve (korábbi futásból) - leválasztás az újratöltés előtt.")
        run(['reg', 'unload', key])
    logging.info(f"[FILTERS] A másik Windows registryjének betöltése: {hive} -> {key}")
    res = run(['reg', 'load', key, hive])
    if not res or res.returncode != 0:
        logging.warning(f"[FILTERS] A(z) {hive} nem tölthető be (rc={getattr(res, 'returncode', None)}): "
                        f"{(getattr(res, 'stdout', '') or '')[:300]}")
        say(f"⚠️ A(z) {target_root} Windowsának szűrő-bejegyzései NEM ellenőrizhetők (a registryje nem "
            f"tölthető be) - ha ott a billentyűzet/egér nem indulna, ez lehet az oka.")
        return None
    try:
        try:
            cs = _current_control_set(OFFLINE_MOUNT)
        except OSError as e:
            logging.warning(f"[FILTERS] A másik Windows aktív vezérlőkészlete nem olvasható: {e}")
            say(f"⚠️ A(z) {target_root} Windowsának szűrő-bejegyzései NEM ellenőrizhetők (a registryje nem olvasható).")
            return None
        return clean_dead_filters(log=log, base=f'{OFFLINE_MOUNT}\\ControlSet{cs:03d}')
    finally:
        gc.collect()
        for i in range(5):
            r = run(['reg', 'unload', key])
            if r and r.returncode == 0:
                break
            time.sleep(1)
        else:
            logging.error(f"[FILTERS] A(z) {key} leválasztása 5 próbára sem sikerült - a következő "
                          f"újraindításig be marad töltve (a(z) {target_root} Windowsát ez nem rontja el).")
