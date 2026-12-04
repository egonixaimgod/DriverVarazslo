"""Halott hangeffekt-hivatkozások takarítása a hangkimenetek beállításaiból.

MIÉRT KELL (2026-12-04, terep: Dóra_PC, ASRock B550 Phantom Gaming 4 + Realtek ALC1220):
a Windows minden hangkimenethez (MMDevices\\Audio\\Render|Capture\\{végpont}) külön
beállításlapot vezet, és ez a FIZIKAI csatlakozóhoz tartozik, nem a driverhez - ezért
túléli a driver törlését. A gyári ASRock-csomag (kiegészítő INF + `realtekapo.inf`) a lap
`FxProperties` kulcsába beírta a Realtek-hangeffekt azonosítóját. A fix a csomagokat
törölte, a hivatkozást nem: a csupasz Realtek-driver (amelyik mérve egyetlen effektre sem
hivatkozik) alatt a kimenet egy nem létező effektet próbált betölteni -> villogó hangikon,
a Realtek nem volt kiválasztható. "AMI TÖRÖL, AZ TÖRÖL" (1. elv): a törlés itt fejeződik be.

MIT VESZÜNK KI - CSAK EZT (élőben mérve a fejlesztői gép 31 végpontján):
  * az `{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},N` (N != 0) értékeket - ezek az effekt-
    modulok COM-azonosítói (szöveg, ill. lista);
  * SOHA a `,0`-t (az a csatlakozó típusa, KS-csomóponttípus GUID-ja, nem effekt), és
    semmilyen más csoportot (a `{d3993a3f-…}` lista feldolgozási módokat tárol, a
    `{C18E2F7E-…}` az alapmód - azok sem effektek).
Egy értéket csak akkor veszünk ki, ha MINDEN benne lévő azonosító:
  1. halott: nincs bejegyezve COM-osztályként, vagy be van, de a DLL-je nincs meg, ÉS
  2. egyetlen telepített drivercsomag (`%WinDir%\\INF\\oem*.inf`) sem említi.
Ha bármelyik nem dönthető el (relatív DLL-út, olvashatatlan kulcs), a hivatkozás MARAD,
és a napló kimondja (3. elv). A lánc a lezáró újraindítás ELŐTT hívja: ott az utolsó
telepítés óta már volt újraindítás, egy most felment, valódi effekt tehát be van jegyezve.

A rendszergazda a kulcsot írhatja (mérve: `BUILTIN\\Administrators: SetValue, ReadKey`;
egy érték törléséhez a Windows a SetValue jogot kéri), SYSTEM-feladat nem kell.
"""
import os
import re
import glob
import logging

try:
    import winreg
except ImportError:            # nem Windows (csak a tesztekhez/importhoz)
    winreg = None

MMDEV_ROOT = r'SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio'
FLOWS = ('Render', 'Capture')
FX_FMTID = '{d04e05a6-594b-4fb6-a80d-01af5eed7d1d}'
NAME_PKEY = '{a45c254e-df1c-4efd-8020-67d146a850e0},2'      # a kimenet neve ("Hangszórók")
DEVICE_PKEY = '{b3f8fa53-0004-438e-9003-51a46e139bfc},6'    # az eszköz neve ("Realtek …")
NULL_GUID = '{00000000-0000-0000-0000-000000000000}'
_GUID_RE = re.compile(r'^\{?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}?$')


def _norm_guid(s):
    s = (s or '').strip()
    if not _GUID_RE.match(s):
        return None
    s = s.strip('{}').upper()
    return '{' + s + '}'


def effect_guids(name, kind, data):
    """Egy FxProperties-érték effekt-azonosítói, vagy None, ha az érték nem effekt-hivatkozás.
    `kind`: 'sz' (szöveg) vagy 'multi' (lista); más típus sosem effekt."""
    n = (name or '').strip().lower()
    if not n.startswith(FX_FMTID + ','):
        return None
    pid = n.split(',', 1)[1].strip()
    if pid == '0':                        # a csatlakozó típusa, nem effekt
        return None
    items = [data] if kind == 'sz' else (list(data or []) if kind == 'multi' else [])
    guids = [_norm_guid(x) for x in items if str(x or '').strip()]
    if not guids or any(g is None for g in guids):
        return None                       # nem csupa GUID: nem a mi dolgunk
    guids = [g for g in guids if g != NULL_GUID]
    return guids or None


def select_dangling(endpoints, com_state, mentioned):
    """Tiszta döntés. `endpoints`: [{'flow','endpoint','label','values':[(név, kind, adat)]}];
    `com_state`: {guid: 'ok'|'missing'|None}; `mentioned`: azon guidok halmaza, amelyeket egy
    telepített INF említ. Visszatérés: (kiveendő, megtartott_nem_eldönthető) - mindkettő
    elemei {'flow','endpoint','label','name','guids'}."""
    remove, unknown = [], []
    for ep in endpoints:
        for name, kind, data in ep.get('values') or []:
            guids = effect_guids(name, kind, data)
            if not guids:
                continue
            item = {'flow': ep['flow'], 'endpoint': ep['endpoint'], 'label': ep.get('label') or '',
                    'name': name, 'guids': guids}
            states = [com_state.get(g) for g in guids]
            if any(s == 'ok' for s in states) or any(g in mentioned for g in guids):
                continue                  # él, vagy egy fent lévő csomag hozza
            if all(s == 'missing' for s in states):
                remove.append(item)
            else:
                unknown.append(item)
    return remove, unknown


# ---------------------------------------------------------------------------
# A valódi gép (winreg). A tesztek ezeket csonkolják (tests/__init__.py).
# ---------------------------------------------------------------------------

def _open(path, access=None):
    acc = (access if access is not None else winreg.KEY_READ) | winreg.KEY_WOW64_64KEY
    return winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, acc)


def _values(key):
    out, i = [], 0
    while True:
        try:
            name, data, typ = winreg.EnumValue(key, i)
        except OSError:
            return out
        kind = 'sz' if typ in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else ('multi' if typ == winreg.REG_MULTI_SZ else 'other')
        out.append((name, kind, data))
        i += 1


def _read_endpoints():
    """Az összes hangkimenet/-bemenet FxProperties-értékei (a nem csatlakoztatottaké is)."""
    eps = []
    for flow in FLOWS:
        try:
            root = _open(MMDEV_ROOT + '\\' + flow)
        except OSError as e:
            logging.warning(f"[AUDIOFX] A {flow} végpontok nem olvashatók: {e}")
            continue
        with root:
            i = 0
            while True:
                try:
                    ep = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                label = ''
                try:
                    with _open(f'{MMDEV_ROOT}\\{flow}\\{ep}\\Properties') as pk:
                        parts = []
                        for pkey in (NAME_PKEY, DEVICE_PKEY):
                            try:
                                parts.append(str(winreg.QueryValueEx(pk, pkey)[0]))
                            except OSError:
                                pass
                        label = ' - '.join(p for p in parts if p)
                except OSError:
                    pass
                try:
                    with _open(f'{MMDEV_ROOT}\\{flow}\\{ep}\\FxProperties') as fk:
                        vals = _values(fk)
                except FileNotFoundError:
                    continue
                except OSError as e:
                    logging.warning(f"[AUDIOFX] {flow}\\{ep} FxProperties nem olvasható: {e}")
                    continue
                eps.append({'flow': flow, 'endpoint': ep, 'label': label, 'values': vals})
    return eps


def _com_state(guid):
    """'ok' (bejegyezve, a DLL megvan) / 'missing' (nincs bejegyezve, vagy a DLL nincs meg) /
    None (nem dönthető el - pl. relatív DLL-út, ami a System32-ben nincs)."""
    try:
        cls = _open('SOFTWARE\\Classes\\CLSID\\' + guid)
    except FileNotFoundError:
        return 'missing'
    except OSError:
        return None
    with cls:
        try:
            with winreg.OpenKey(cls, 'InprocServer32') as ip:
                dll = winreg.QueryValueEx(ip, '')[0]
        except OSError:
            return None
    dll = os.path.expandvars(str(dll or '').strip().strip('"'))
    if not dll:
        return None
    if os.path.isabs(dll):
        return 'ok' if os.path.isfile(dll) else 'missing'
    sysdir = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32')
    return 'ok' if os.path.isfile(os.path.join(sysdir, dll)) else None


def _inf_mentions(guids, inf_dir=None):
    """A guidok közül azok, amelyeket egy telepített (oem*.inf) csomag szövege említ
    (ASCII és UTF-16 alakban is; kapcsos zárójel nélkül keresve)."""
    inf_dir = inf_dir or os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'INF')
    want = {g: g.strip('{}').lower() for g in guids}
    found = set()
    for path in glob.glob(os.path.join(inf_dir, 'oem*.inf')):
        try:
            with open(path, 'rb') as f:
                b = f.read().lower()
        except OSError as e:
            logging.debug(f"[AUDIOFX] {path} nem olvasható: {e}")
            continue
        for g, inner in want.items():
            if g not in found and (inner.encode('ascii') in b or inner.encode('utf-16-le') in b):
                found.add(g)
    return found


def _delete_value(flow, endpoint, name):
    with _open(f'{MMDEV_ROOT}\\{flow}\\{endpoint}\\FxProperties',
               winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
        winreg.DeleteValue(k, name)


def clean_dangling_effects(log=None, inf_dir=None):
    """Megkeresi és kiveszi a halott hangeffekt-hivatkozásokat. Visszatérés:
    {'checked': n, 'removed': [...], 'failed': [(item, hiba)], 'unknown': [...]}.
    `log(szöveg)`: a felületre szánt sorok (ha nincs semmi teendő, nem ír ki semmit)."""
    say = log or (lambda m: None)
    eps = _read_endpoints()
    cands = {g for ep in eps for n, k, d in ep['values'] for g in (effect_guids(n, k, d) or [])}
    state = {g: _com_state(g) for g in cands}
    suspect = {g for g, s in state.items() if s != 'ok'}
    mentioned = _inf_mentions(suspect, inf_dir) if suspect else set()
    remove, unknown = select_dangling(eps, state, mentioned)
    logging.info(f"[AUDIOFX] {len(eps)} hangvégpont, {len(cands)} effekt-azonosító "
                 f"({sum(1 for s in state.values() if s == 'ok')} él, "
                 f"{sum(1 for s in state.values() if s == 'missing')} halott, "
                 f"{sum(1 for s in state.values() if s is None)} nem eldönthető; "
                 f"telepített csomag említi: {sorted(mentioned)}) -> kiveendő: {len(remove)}, "
                 f"nem eldönthető miatt marad: {len(unknown)}")
    for it in unknown:
        logging.info(f"[AUDIOFX] MARAD (nem eldönthető): {it['flow']}\\{it['endpoint']} ({it['label']}) "
                     f"{it['name']} = {it['guids']}")
    failed, done = [], []
    for it in remove:
        logging.warning(f"[AUDIOFX] TÖRLÉS: {it['flow']}\\{it['endpoint']} ({it['label']}) "
                        f"FxProperties {it['name']} = {it['guids']} - halott hangeffektre mutat "
                        f"(nincs bejegyezve / a DLL-je nincs meg, és egy fent lévő csomag sem hozza).")
        try:
            _delete_value(it['flow'], it['endpoint'], it['name'])
        except OSError as e:
            logging.warning(f"[AUDIOFX] A hivatkozás törlése nem sikerült: {e}")
            failed.append((it, str(e)))
            continue
        done.append(it)
    # VERDIKT: A VISSZAOLVASÁS (4. elv), nem az, hogy a DeleteValue nem dobott.
    if done:
        left = {(ep['flow'], ep['endpoint'], n) for ep in _read_endpoints() for n, k, d in ep['values']}
        removed = []
        for it in done:
            if (it['flow'], it['endpoint'], it['name']) in left:
                logging.warning(f"[AUDIOFX] A visszaolvasás szerint MÉG OTT VAN: {it['flow']}\\{it['endpoint']} {it['name']}")
                failed.append((it, 'a visszaolvasás szerint még ott van'))
            else:
                removed.append(it)
    else:
        removed = []
    if removed:
        names = sorted({it['label'] or it['endpoint'] for it in removed})
        say(f"🔊 {len(removed)} hivatkozás kivéve {len(names)} hangkimenet beállításából, amely már "
            f"letörölt hangeffektre mutatott: {', '.join(names)} - a következő újraindítástól a "
            f"hang a mostani driverrel, a régi effekt nélkül megy.")
    if failed:
        say(f"⚠️ {len(failed)} halott hangeffekt-hivatkozást NEM sikerült kivenni (részletek a naplóban) - "
            f"ha a hangkimenet hibásan működik, ez lehet az oka.")
    logging.info(f"[AUDIOFX] Eredmény: kivéve {len(removed)}, sikertelen {len(failed)}, marad (nem eldönthető) {len(unknown)}.")
    return {'checked': len(eps), 'removed': removed, 'failed': failed, 'unknown': unknown}
