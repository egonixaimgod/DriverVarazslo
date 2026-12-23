"""Kijelző-kezelés MAGJA: monitor-felderítés, HDR-állapot és -kapcsolás, SDR fehér szint,
EDID-elemzés (luminancia + gamut), ICC-profil olvasás és a Windows színkezelés állapota.

MIÉRT VAN EZ A PROGRAMBAN (explicit felhasználói kérés, 2026-07-30): a Windows 11 saját
felülete ezekhez vagy hiányos, vagy szét van szórva három különböző helyre, és a szerviznek
pont az kell, hogy EGY képernyőn lássa, mi van a kijelzővel: van-e HDR, be van-e kapcsolva,
milyen profil van rátéve, és hogy a színkezelés egyáltalán ép-e.

MINDEN ITT LÉVŐ ADAT ÉLŐBEN ELLENŐRIZVE (2026-07-30, AOC AG276QZD2 QD-OLED, DisplayPort,
RTX 3060) - a hozzátartozó minta a fejlesztői gépről:
  - QueryDisplayConfig  -> 1 aktív út, GDI név '\\\\.\\DISPLAY1', barátságos név 'AG276QZD2'
  - GET_ADVANCED_COLOR_INFO(9)   -> value=0x1: HDR támogatott, kikapcsolva, 8 bit, RGB
  - GET_ADVANCED_COLOR_INFO_2(15)-> hdrSupported+wcgSupported, activeColorMode=0 (SDR)
  - SET_HDR_STATE(16)            -> bekapcsolva: 10 bit, activeColorMode=2 (HDR), tisztán vissza
  - GET_SDR_WHITE_LEVEL(11)      -> SDR-ben 1000 (=80 nit), HDR-ben 3000 (=240 nit)
  - EDID (384 bájt, CTA-861)     -> csúcs 1015 nit, teljes képmezős 254 nit, fekete 0.0006 nit
  - EDID színpontok              -> R .686/.304  G .240/.712  B .144/.058  W .3135/.3291

ICC-PROFIL TÁRSÍTÁS: 2026-09-22 óta az app/colormgmt_core.py-ban él, a MODERN
`ColorProfileAddDisplayAssociation` API-val (élőben mérve működik, SDR és HDR módra is).
A 2026-07-31-i megállapítás, hogy "az mscms társító API-k nem csinálnak semmit", a RÉGI
`WcsAssociateColorProfileWithDevice`/`AssociateColorProfileWithDeviceW` párosra igaz, a
modernre NEM. Itt csak az olvasás (profil-fejléc, kalibráció-kapcsoló, regisztrációk) és
a telepítés (InstallColorProfileW) maradt.

AMI TOVÁBBRA SINCS ITT: ICC-profil generálás és a vezetett nit-teszt.
"""

# === AUTO-IMPORTS ===
import os
import filecmp
import struct
import ctypes
import logging
import winreg
from app import win32 as w32
# === /AUTO-IMPORTS ===


_user32 = ctypes.windll.user32
_mscms = ctypes.WinDLL('mscms', use_last_error=True)

# A színkezelés registry-gyökere.
_ICM_BASE = r'SOFTWARE\Microsoft\Windows NT\CurrentVersion\ICM'
# A "Windows-kijelzőkalibráció használata" kapcsoló a Calibration ALKULCSBAN ül, nem az ICM
# gyökerében - ezt a különbséget az első kiadásom elrontotta, és pont a legfontosabb esetet
# tette vakká: az érték hiánya és a 0 érték ugyanúgy "nincs beállítva"-ként jött vissza.
_ICM_CALIB = _ICM_BASE + r'\Calibration'
_ICM_REGISTERED = _ICM_BASE + r'\RegisteredProfiles'
_EDID_ROOT = r'SYSTEM\CurrentControlSet\Enum\DISPLAY'
_DEVICE_CLASS_ROOT = r'SYSTEM\CurrentControlSet\Control\Class'

# A DisplayConfig SDR-fehérszint nyers értéke ezzel a képlettel nit: raw / 1000 * 80.
# (A Windows 1000-et ad alapon, ami a szabványos 80 nites SDR fehér.)
SDR_WHITE_LEVEL_UNIT = 80.0 / 1000.0


# ============================================================================
# Monitorok felderítése
# ============================================================================

def _query_display_paths():
    """Az aktív megjelenítési utak lekérése. Visszaad: [(path, mode-tömb)] vagy [] hibánál.

    A méret-lekérdezés és a tényleges lekérdezés között változhat a kijelzők száma (épp
    bedugott monitor, HDR-váltás): ilyenkor 122 (ERROR_INSUFFICIENT_BUFFER) jön, és a
    Microsoft leírása szerint elölről kell kezdeni - nem „nincs kijelző”."""
    rc = 122
    for _attempt in range(4):
        n_path = ctypes.wintypes.UINT()
        n_mode = ctypes.wintypes.UINT()
        rc = _user32.GetDisplayConfigBufferSizes(w32.QDC_ONLY_ACTIVE_PATHS,
                                                 ctypes.byref(n_path), ctypes.byref(n_mode))
        if rc != 0:
            logging.error(f"[DISPLAY] GetDisplayConfigBufferSizes hiba: {rc}")
            return [], []
        paths = (w32._DISPLAYCONFIG_PATH_INFO * n_path.value)()
        modes = (w32._DISPLAYCONFIG_MODE_INFO * n_mode.value)()
        rc = _user32.QueryDisplayConfig(w32.QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_path), paths,
                                        ctypes.byref(n_mode), modes, None)
        if rc == 0:
            return list(paths)[:n_path.value], list(modes)[:n_mode.value]
        if rc != 122:
            break
        logging.info("[DISPLAY] A kijelzők száma a lekérdezés közben változott (122) - újra.")
    logging.error(f"[DISPLAY] QueryDisplayConfig hiba: {rc}")
    return [], []


def _device_info(struct_obj, info_type, adapter_id, target_id):
    """Egy DisplayConfigGetDeviceInfo hívás. Visszaad: a visszatérési kód (0 = OK)."""
    struct_obj.header.type = info_type
    struct_obj.header.size = ctypes.sizeof(struct_obj)
    struct_obj.header.adapterId = adapter_id
    struct_obj.header.id = target_id
    return _user32.DisplayConfigGetDeviceInfo(ctypes.byref(struct_obj))


def read_hdr_state(adapter_id, target_id):
    """Egy kijelző HDR/színállapota. Két API-t kérdezünk: a RÉGI (9) minden Win10/11-en
    megvan, az ÚJ (15) csak Win11 24H2-től, viszont sokkal többet mond (külön HDR és WCG
    támogatás/engedélyezés, aktív színmód). Amit az új tud, azt onnan vesszük, a régi a
    tartalék - így egy régebbi Windowson sem marad üres a nézet.
    Visszaad: dict (soha nem None; hibánál 'supported': False)."""
    out = {'supported': False, 'enabled': False, 'bits': None, 'encoding': None,
           'mode': None, 'wcg_supported': False, 'wcg_enabled': False,
           'limited_by_policy': False, 'api': None, 'raw': ''}
    aci = w32._DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO()
    if _device_info(aci, w32.DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO,
                    adapter_id, target_id) == 0:
        v = aci.value
        # A 0x4 (wideColorEnforced) az ACM jele: MÉRVE, bekapcsolt ACM + kikapcsolt HDR mellett
        # aci9=0x7 (0x1|0x2|0x4), alapállapotban 0x1. Az ACM a Win11 22H2 óta létezik, az új (15)
        # lekérdezés viszont csak 24H2 óta: a kettő között ez az ág dönt, és a puszta 0x2 az
        # ACM-et is HDR-nek mutatná (ugyanaz a hiba, mint 2026-09-22-én az ACI2-ágon).
        wide = bool(v & 0x2) and bool(v & 0x4)
        out.update(supported=bool(v & 0x1), enabled=bool(v & 0x2) and not wide,
                   wcg_enabled=wide,
                   mode=w32.DISPLAY_ADVANCED_COLOR_MODE[1 if wide else 2 if v & 0x2 else 0],
                   limited_by_policy=bool(v & 0x8),
                   bits=aci.bitsPerColorChannel,
                   encoding=w32.DISPLAY_COLOR_ENCODING.get(aci.colorEncoding, str(aci.colorEncoding)),
                   api='legacy', raw=f'aci9=0x{v:X}')
    aci2 = w32._DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO_2()
    if _device_info(aci2, w32.DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO_2,
                    adapter_id, target_id) == 0:
        v = aci2.value
        # A HDR-t CSAK a HDR-bitek és az aktív színmód jelzik - a 0x1 (advancedColorSupported)
        # és a 0x2 (advancedColorActive) az ACM/WCG módban IS igaz. TEREPEN MÉRVE
        # 2026-09-22: bekapcsolt ACM + kikapcsolt HDR mellett value=0xD7, activeColorMode=1
        # (WCG), a 0x20 NINCS beállítva - a régi `or (v & 0x2)` ebből "HDR BEKAPCSOLVA"-t
        # olvasott, a nézet HDR-t mutatott, az ACM-kapcsolót letiltotta, a HDR-kikapcsolás
        # pedig "nem sikerült"-tel bukott.
        out.update(supported=bool(v & 0x10),
                   enabled=bool(v & 0x20) or aci2.activeColorMode == 2,
                   limited_by_policy=bool(v & 0x8),
                   wcg_supported=bool(v & 0x40), wcg_enabled=bool(v & 0x80),
                   bits=aci2.bitsPerColorChannel,
                   encoding=w32.DISPLAY_COLOR_ENCODING.get(aci2.colorEncoding, str(aci2.colorEncoding)),
                   mode=w32.DISPLAY_ADVANCED_COLOR_MODE.get(aci2.activeColorMode,
                                                            str(aci2.activeColorMode)),
                   api='win11',
                   raw=out.get('raw', '') + f' aci2=0x{v:X} mód={aci2.activeColorMode}')
    return out


def read_sdr_white_level(adapter_id, target_id):
    """Az "SDR-tartalom fényereje" csúszka aktuális értéke nitben (None, ha nem elérhető).
    HDR-ben ez mondja meg, milyen fényesen jelenik meg a hagyományos (SDR) tartalom."""
    swl = w32._DISPLAYCONFIG_SDR_WHITE_LEVEL()
    if _device_info(swl, w32.DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL,
                    adapter_id, target_id) != 0:
        return None
    return round(swl.SDRWhiteLevel * SDR_WHITE_LEVEL_UNIT, 1)


def set_hdr(adapter_id, target_id, enable):
    """HDR be-/kikapcsolása egy kijelzőn. Először az ÚJ (Win11 24H2+) SET_HDR_STATE(16)
    hívást próbáljuk, és csak ha az nem vezet eredményre, akkor a régi
    SET_ADVANCED_COLOR_STATE(10)-et - a régi API a WCG-t is bekapcsolhatja HDR helyett,
    ezért nem az az elsődleges. A siker mércéje NEM a visszatérési kód, hanem hogy a
    VISSZAOLVASOTT állapot tényleg megváltozott-e (élőben mérve: a rossz struktúraméret
    0-t ad vissza, miközben nem történik semmi).
    Visszaad: (sikerult, uj_allapot_dict)."""
    want = bool(enable)
    logging.warning(f"[DISPLAY] HDR {'BEkapcsolása' if want else 'KIkapcsolása'} "
                    f"(adapter={adapter_id.LowPart}:{adapter_id.HighPart}, target={target_id})...")
    s = w32._DISPLAYCONFIG_SET_HDR_STATE()
    s.header.type = w32.DISPLAYCONFIG_DEVICE_INFO_SET_HDR_STATE
    s.header.size = ctypes.sizeof(s)
    s.header.adapterId = adapter_id
    s.header.id = target_id
    s.value = 1 if want else 0
    rc_new = _user32.DisplayConfigSetDeviceInfo(ctypes.byref(s))
    state = read_hdr_state(adapter_id, target_id)
    logging.info(f"[DISPLAY] SET_HDR_STATE(16) rc={rc_new} -> HDR most: "
                 f"{'BE' if state['enabled'] else 'KI'}")
    if state['enabled'] == want:
        return True, state
    # A régi SET_ADVANCED_COLOR_STATE(10) Win11 24H2-n az egész "advanced color"-t kapcsolja,
    # vagyis az ACM-et (WCG) is - ott TILOS tartaléknak használni, mert a HDR helyett az
    # ACM-et kapcsolná ki/be. Csak ott hívjuk, ahol az új (ACI2) API nincs meg; a verdikt
    # ott is a visszaolvasás.
    if state.get('api') == 'win11':
        logging.error(f"[DISPLAY] A HDR átkapcsolása NEM sikerült (kért: {want}, tényleges: "
                      f"{state['enabled']}, rc={rc_new}); a régi tartalék-hívás Win11 24H2-n az "
                      f"ACM-et is kapcsolná, ezért kihagyva.")
        return False, state

    s2 = w32._DISPLAYCONFIG_SET_ADVANCED_COLOR_STATE()
    s2.header.type = w32.DISPLAYCONFIG_DEVICE_INFO_SET_ADVANCED_COLOR_STATE
    s2.header.size = ctypes.sizeof(s2)
    s2.header.adapterId = adapter_id
    s2.header.id = target_id
    s2.value = 1 if want else 0
    rc_old = _user32.DisplayConfigSetDeviceInfo(ctypes.byref(s2))
    state = read_hdr_state(adapter_id, target_id)
    logging.info(f"[DISPLAY] tartalék SET_ADVANCED_COLOR_STATE(10) rc={rc_old} -> HDR most: "
                 f"{'BE' if state['enabled'] else 'KI'}")
    if state['enabled'] != want:
        logging.error(f"[DISPLAY] A HDR átkapcsolása NEM sikerült (kért: {want}, "
                      f"tényleges: {state['enabled']}; rc_uj={rc_new}, rc_regi={rc_old}).")
    return state['enabled'] == want, state


def set_acm(adapter_id, target_id, enable):
    """A Windows "Automatically manage color for apps" (ACM) kapcsolója egy kijelzőn.

    MIT KAPCSOL VALÓJÁBAN: a DisplayConfig WCG (széles színtartomány) állapotát. A
    Beállítások ACM-kapcsolója pontosan ez - élőben mérve (2026-09-22, AOC AG276QZD2):
    a 17-es hívás 1 értékére az aktív színmód 'WCG' lett és a Windows a
    MonitorDataStore\\<monitor>\\AutoColorManagementEnabled értéket 1-re írta, 0-ra
    mindkettő visszaállt. HDR módban a hívásnak nincs értelme (ott a Windows mindig
    színkezelt), ezért ott nem is próbáljuk - a nézet ezt kiírja.

    A siker mércéje - mint a set_hdr-nél - a VISSZAOLVASOTT állapot, nem a visszatérési
    kód. Visszaad: (sikerult, uj_allapot_dict)."""
    want = bool(enable)
    before = read_hdr_state(adapter_id, target_id)
    logging.warning(f"[DISPLAY] ACM (automatikus színkezelés) {'BEkapcsolása' if want else 'KIkapcsolása'} "
                    f"(adapter={adapter_id.LowPart}:{adapter_id.HighPart}, target={target_id}; "
                    f"eddig: {'BE' if before.get('wcg_enabled') else 'KI'})...")
    if not before.get('wcg_supported'):
        logging.warning("[DISPLAY] Ezen a kijelzőn/Windowson az ACM nem elérhető (nincs WCG-támogatás "
                        "vagy a Windows régebbi, mint 11 24H2).")
        return False, before
    if before.get('enabled'):
        # HDR-ben a 17-es hívás hatását soha nem mértük - nem küldjük ki (a GUI is letiltja).
        logging.warning("[DISPLAY] A kijelző HDR módban van - az ACM itt nem kapcsolható "
                        "(HDR-ben a Windows mindig színkezelt); a hívás NEM ment ki.")
        return False, before
    s = w32._DISPLAYCONFIG_SET_WCG_STATE()
    s.header.type = w32.DISPLAYCONFIG_DEVICE_INFO_SET_WCG_STATE
    s.header.size = ctypes.sizeof(s)
    s.header.adapterId = adapter_id
    s.header.id = target_id
    s.value = 1 if want else 0
    rc = _user32.DisplayConfigSetDeviceInfo(ctypes.byref(s))
    state = read_hdr_state(adapter_id, target_id)
    ok = bool(state.get('wcg_enabled')) == want
    (logging.info if ok else logging.error)(
        f"[DISPLAY] SET_WCG_STATE(17) rc={rc} -> ACM most: {'BE' if state.get('wcg_enabled') else 'KI'}"
        f"{'' if ok else ' - NEM a kért állapot!'}")
    return ok, state


# A gamma-rámpa "lineárisnak" tekintésének tűréshatára (65535-ös skálán). Nem 0, mert a
# Windows/illesztőprogram kerekítése miatt egy érintetlen rámpa is szórhat pár egységet.
#
# 257 = PONTOSAN EGY 8 BITES LÉPCSŐFOK (65535 / 255). Ez a korlát azért ekkora, mert ennél
# kisebb eltérés a kimeneten meg sem tud jelenni: a panel 8 bites jelet kap, tehát egy 256
# egységnyi eltérés ugyanarra a kimeneti szintre kerekedik, mint a korrekciómentes érték.
# Terepen mérve (2026-08-03, Intel HD Graphics 530 + DELL P2414H, frissen telepített Windows,
# semmilyen kalibráció): max. eltérés 255/65535, azaz 0.39% - tisztán a driver kerekítése,
# a görbe szemre tökéletes egyenes. A korábbi 64-es korláttal ez "MÓDOSÍTVA" jelzést kapott,
# vagyis a nézet gyakorlatilag MINDEN Intel-gépen korrekciót kiáltott ott, ahol semmi nem
# volt - pont az a hamis riasztás, amit a projekt máshol (ok_codes) szándékosan kerül.
# NE vidd vissza 64-re: egy valódi korrekció (ICC VCGT-je, kalibráló program, full->limited
# range konverzió) nagyságrendekkel nagyobb eltérést okoz - a 0-255 -> 16-235 szűkítés
# például kb. 4100 egységet -, tehát a 257-es korlát azokat mind meg fogja fogni.
GAMMA_LINEAR_TOLERANCE = 257
# Hány pontot adunk vissza a görbéből a felületnek (a 256-ból mintavételezve). 17 pont
# elég egy felismerhető görbe kirajzolásához, és nem fújja fel a JS-nek küldött adatot.
GAMMA_CURVE_POINTS = 17


def read_gamma_ramp(gdi_name):
    """A kijelzőre TÉNYLEGESEN betöltött gamma-rámpa (a videokártya LUT-ja) beolvasása.

    EZ A LEGKÖZVETLENEBB TÉNY az egész színkezelésből: hiába van (vagy nincs) profil
    társítva, a képet végső soron ez a tábla módosítja. Lineáris rámpa = a jel érintetlenül
    megy a panelre; módosított rámpa = valami (ICC-profil VCGT tagja, kalibráló program,
    gyártói eszköz) korrekciót tölt be. A nézetben ezért külön kiírjuk.

    A DC-t a konkrét kijelzőre nyitjuk (CreateDCW a GDI-névvel), nem a teljes asztalra:
    több monitornál külön-külön más rámpa lehet betöltve.
    Visszaad: dict(linear, max_deviation, curve) vagy None, ha nem olvasható (az elsődleges
    kijelző DC-je NEM tartalék: az egy másik monitor gammáját mutatná ennek a neve alatt)."""
    hdc = ctypes.windll.gdi32.CreateDCW(None, gdi_name, None, None) if gdi_name else 0
    if not hdc:
        logging.warning(f"[DISPLAY] Nem sikerült DC-t nyitni a gamma-rámpához ({gdi_name}).")
        return None
    ramp = (ctypes.c_ushort * 768)()
    try:
        ok = ctypes.windll.gdi32.GetDeviceGammaRamp(hdc, ctypes.byref(ramp))
    finally:
        ctypes.windll.gdi32.DeleteDC(hdc)
    if not ok:
        logging.info(f"[DISPLAY] GetDeviceGammaRamp nem támogatott ezen a kijelzőn ({gdi_name}).")
        return None
    ideal = [(i * 65535) // 255 for i in range(256)]
    max_dev = 0
    for ch in range(3):
        for i in range(256):
            d = abs(ramp[ch * 256 + i] - ideal[i])
            if d > max_dev:
                max_dev = d
    step = 255 / (GAMMA_CURVE_POINTS - 1)
    curve = {}
    for ch, name in enumerate(('r', 'g', 'b')):
        curve[name] = [round(ramp[ch * 256 + min(255, int(round(k * step)))] / 65535.0, 4)
                       for k in range(GAMMA_CURVE_POINTS)]
    linear = max_dev <= GAMMA_LINEAR_TOLERANCE
    logging.info(f"[DISPLAY] Gamma-rámpa ({gdi_name}): "
                 f"{'LINEÁRIS' if linear else 'MÓDOSÍTOTT'}, "
                 f"max eltérés a lineáristól {max_dev}/65535 "
                 f"(tűrés {GAMMA_LINEAR_TOLERANCE}).")
    return {'linear': linear, 'max_deviation': max_dev,
            'tolerance': GAMMA_LINEAR_TOLERANCE, 'curve': curve}


def _gdi_monitors(gdi_name):
    """Egy GDI-kijelzőn lévő ÖSSZES monitor. Tükrözött (klón) módban több is van, és a lista
    első eleme egy épp nem használt monitor is lehet - ezért a párosítás nem sorszám, hanem
    az eszközútvonal szerint megy (pick_monitor). A felület-út a dwFlags=1
    (EDD_GET_DEVICE_INTERFACE_NAME) lekérdezésből jön: MÉRVE betűre a DisplayConfig
    monitorDevicePath értéke."""
    out = []
    j = 0
    while True:
        mon = w32._DISPLAY_DEVICEW()
        mon.cb = ctypes.sizeof(mon)
        if not _user32.EnumDisplayDevicesW(gdi_name, j, ctypes.byref(mon), 0):
            break
        iface = w32._DISPLAY_DEVICEW()
        iface.cb = ctypes.sizeof(iface)
        path = iface.DeviceID if _user32.EnumDisplayDevicesW(gdi_name, j, ctypes.byref(iface), 1) else ''
        out.append({'id': mon.DeviceID, 'name': mon.DeviceString, 'path': path,
                    'active': bool(mon.StateFlags & 1)})
        j += 1
    return out


def pick_monitor(monitors, device_path):
    """A DisplayConfig eszközútvonalához tartozó monitor-bejegyzés ({} ha nincs monitor)."""
    want = (device_path or '').lower()
    for m in monitors:
        if want and m['path'].lower() == want:
            return m
    if len(monitors) > 1:
        logging.warning(f"[DISPLAY] A(z) {device_path!r} útvonalhoz nincs pontos monitor-bejegyzés "
                        f"({len(monitors)} jelölt) - az első aktív lesz.")
    return next((m for m in monitors if m['active']), monitors[0] if monitors else {})


def monitor_inf(monitor_device_id):
    """A monitor-példány driverének INF-je (MONITOR\\AOCA610\\{guid}\\0004 -> 'monitor.inf') vagy None."""
    parts = (monitor_device_id or '').split('\\')
    if len(parts) < 4:
        return None
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f'{_DEVICE_CLASS_ROOT}\\{parts[2]}\\{parts[3]}')
        return str(winreg.QueryValueEx(k, 'InfPath')[0]) or None
    except OSError as e:
        logging.info(f"[DISPLAY] A monitor INF-je nem olvasható ({monitor_device_id}): {e}")
        return None


def is_generic_monitor(inf, driver_name):
    """A Windows általános monitor-drivere fut-e (True/False), vagy None, ha nem eldönthető.
    Az INF dönt: a driver NEVE lefordított (magyar Windowson „Általános PnP monitor”), a régi
    „generic” szó-keresés ott gyári drivernek mutatta."""
    if inf:
        return inf.lower() == 'monitor.inf'
    name = (driver_name or '').lower()
    return True if 'generic' in name or 'általános' in name else None


def display_name(friendly, edid, tech, gdi_name, idx):
    """A kijelző neve a felületen. A laptop-panelnek többnyire nincs saját neve, és eddig a
    VIDEOKÁRTYA neve állt a helyén."""
    if friendly or (edid or {}).get('name'):
        return friendly or edid['name']
    if tech in w32.DISPLAY_BUILTIN_OUTPUTS:
        return 'Beépített kijelző'
    return f"Kijelző ({(gdi_name or '').split(chr(92))[-1] or idx + 1})"


def _gdi_devices():
    """A rendszer GDI kijelző-nevei (\\\\.\\DISPLAY1, ...) és a rajtuk lévő monitorok."""
    out = {}
    i = 0
    while True:
        d = w32._DISPLAY_DEVICEW()
        d.cb = ctypes.sizeof(d)
        if not _user32.EnumDisplayDevicesW(None, i, ctypes.byref(d), 0):
            break
        i += 1
        if not (d.StateFlags & w32.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP):
            continue
        out[d.DeviceName] = {
            'adapter': d.DeviceString,
            'primary': bool(d.StateFlags & w32.DISPLAY_DEVICE_PRIMARY_DEVICE),
            'monitors': _gdi_monitors(d.DeviceName),
        }
    return out


def active_refresh_rates():
    """A bekapcsolt kijelzők képfrissítése Hz-ben, ismétlés nélkül; hibánál üres lista."""
    try:
        paths, _modes = _query_display_paths()
        rates = [p.targetInfo.refreshRate for p in paths]
        return sorted({round(r.Numerator / r.Denominator, 2) for r in rates if r.Denominator})
    except Exception as e:
        logging.warning(f"[DISPLAY] A kijelzők képfrissítése nem olvasható: {e}")
        return []


def enumerate_displays():
    """A csatlakoztatott kijelzők teljes állapota. Ez a nézet fő adatforrása.
    Visszaad: lista dict-ekből; hibánál üres lista (a nézet ezt üzenetként mutatja)."""
    paths, _modes = _query_display_paths()
    gdi = _gdi_devices()
    edids = collect_edids()
    displays = []
    for idx, p in enumerate(paths):
        src = w32._DISPLAYCONFIG_SOURCE_DEVICE_NAME()
        gdi_name = ''
        if _device_info(src, w32.DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME,
                        p.sourceInfo.adapterId, p.sourceInfo.id) == 0:
            gdi_name = src.viewGdiDeviceName
        tgt = w32._DISPLAYCONFIG_TARGET_DEVICE_NAME()
        friendly, dev_path, tech = '', '', None
        if _device_info(tgt, w32.DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME,
                        p.targetInfo.adapterId, p.targetInfo.id) == 0:
            friendly = tgt.monitorFriendlyDeviceName
            dev_path = tgt.monitorDevicePath
            tech = tgt.outputTechnology
        hdr_state = read_hdr_state(p.targetInfo.adapterId, p.targetInfo.id)
        rr = p.targetInfo.refreshRate
        info = gdi.get(gdi_name, {})
        mon = pick_monitor(info.get('monitors') or [], dev_path)
        inf = monitor_inf(mon.get('id'))
        edid = match_edid(dev_path, edids)
        displays.append({
            'index': idx,
            'gdi_name': gdi_name,
            'name': display_name(friendly, edid, tech, gdi_name, idx),
            'device_path': dev_path,
            'adapter': info.get('adapter', ''),
            # A MONITOR illesztőprogramja ("Generic PnP Monitor" vs. a gyári modellnév). Ez dönti
            # el, hogy VAN-E egyáltalán gyári ICC-profil esély ezen a gépen: a gyári monitor-INF
            # telepít és társít egy gyári profilt, a Windows monitor.inf-je nem. Enélkül a "miért
            # nem olyan a kép, mint gyárilag" kérdés megválaszolhatatlan.
            'monitor_driver': mon.get('name', ''),
            'monitor_inf': inf,
            'monitor_device_id': mon.get('id', ''),
            'generic_monitor': is_generic_monitor(inf, mon.get('name')),
            'primary': info.get('primary', False),
            'connection': w32.DISPLAY_OUTPUT_TECHNOLOGY.get(tech, f'0x{tech:x}' if tech else '?'),
            'refresh_hz': round(rr.Numerator / rr.Denominator, 2) if rr.Denominator else None,
            'hdr': hdr_state,
            'sdr_white_nits': read_sdr_white_level(p.targetInfo.adapterId, p.targetInfo.id),
            'gamma_ramp': read_gamma_ramp(gdi_name),
            'edid': edid,
            # a kapcsoláshoz kell - a nézet ezt küldi vissza a set_hdr híváskor
            'adapter_low': p.targetInfo.adapterId.LowPart,
            'adapter_high': p.targetInfo.adapterId.HighPart,
            'target_id': p.targetInfo.id,
            # A modern színprofil-API (ColorProfileAddDisplayAssociation) a FORRÁS
            # azonosítót kéri, nem a target-et - lásd app/colormgmt_core.py.
            'source_adapter_low': p.sourceInfo.adapterId.LowPart,
            'source_adapter_high': p.sourceInfo.adapterId.HighPart,
            'source_id': p.sourceInfo.id,
        })
    logging.info(f"[DISPLAY] {len(displays)} aktív kijelző: "
                 + '; '.join(f"{d['name']} ({d['connection']}, "
                             f"HDR {'BE' if d['hdr']['enabled'] else ('elérhető' if d['hdr']['supported'] else 'nincs')})"
                             for d in displays))
    return displays


def find_display_target(adapter_low, adapter_high, target_id):
    """A nézetből visszakapott azonosítókból a kapcsoláshoz kellő LUID+target előállítása.
    KÜLÖN függvény, mert a JS oldalról érkező értékek nem struktúrák - és mert így a
    kapcsolás mindig FRISSEN lekérdezett utak közül választ (a kijelző-elrendezés a nézet
    megnyitása óta változhatott)."""
    paths, _ = _query_display_paths()
    for p in paths:
        if (p.targetInfo.adapterId.LowPart == adapter_low
                and p.targetInfo.adapterId.HighPart == adapter_high
                and p.targetInfo.id == target_id):
            return p.targetInfo.adapterId, p.targetInfo.id
    logging.warning(f"[DISPLAY] A kért kijelző (adapter={adapter_low}:{adapter_high}, "
                    f"target={target_id}) már nincs az aktív utak között - "
                    f"a kijelző-elrendezés közben megváltozhatott.")
    return None, None


# ============================================================================
# EDID - a monitor saját adatlapja (luminancia + gamut)
# ============================================================================

def _edid_luminance(raw):
    """A CTA-861 HDR Static Metadata blokkból a fényerő-adatok.
    A kódolás a szabvány szerint: nit = 50 * 2^(érték/32); a minimum ebből százalékosan
    származik. A 0 nyers érték a szabványban „nincs megadva” (nem 50 nit). A CTA-blokk nem
    mindig az első kiterjesztés. Visszaad: dict vagy None, ha nincs ilyen blokk (nem HDR-képes EDID)."""
    for start in range(128, len(raw) - 127, 128):
        if raw[start] == 0x02:
            lum = _cta_luminance(raw[start:start + 128])
            if lum:
                return lum
    return None


def _cta_luminance(cta):
    end = min(cta[2], 127)      # az időzítés-leírók kezdete = az adatblokkok vége; 0 és 4 = nincs adatblokk
    idx = 4
    while idx < end and idx < len(cta):
        b0 = cta[idx]
        tag, ln = (b0 >> 5) & 0x7, b0 & 0x1F
        body = cta[idx + 1: idx + 1 + ln]
        if tag == 7 and body and body[0] == 0x06 and len(body) >= 3:   # extended tag 6 = HDR static
            eotf = body[1]
            out = {
                'eotf_sdr': bool(eotf & 1), 'eotf_hdr_gamma': bool(eotf & 2),
                'eotf_pq': bool(eotf & 4), 'eotf_hlg': bool(eotf & 8),
                'peak_nits': None, 'frame_avg_nits': None, 'min_nits': None,
            }
            if len(body) > 3 and body[3]:
                out['peak_nits'] = round(50 * (2 ** (body[3] / 32.0)))
            if len(body) > 4 and body[4]:
                out['frame_avg_nits'] = round(50 * (2 ** (body[4] / 32.0)))
            if len(body) > 5 and body[5] and out['peak_nits']:
                out['min_nits'] = round(out['peak_nits'] * ((body[5] / 255.0) ** 2) / 100.0, 4)
            return out
        idx += 1 + ln
    return None


def _edid_chromaticity(raw):
    """Az EDID színpontjai (a monitor VALÓDI gamutja) + a névleges gamma.
    A 10 bites értékek 2-2 bitje két közös bájtban (25-26) ül, a felső 8 bit külön -
    ezt a szétszórt kódolást könnyű elrontani, ezért van külön függvényben."""
    if len(raw) < 38:
        return None
    lo1, lo2 = raw[25], raw[26]
    q = lambda hi, sh, src: (((src >> sh) & 3) | (hi << 2)) / 1024.0
    out = {
        'red':   (q(raw[27], 6, lo1), q(raw[28], 4, lo1)),
        'green': (q(raw[29], 2, lo1), q(raw[30], 0, lo1)),
        'blue':  (q(raw[31], 6, lo2), q(raw[32], 4, lo2)),
        'white': (q(raw[33], 2, lo2), q(raw[34], 0, lo2)),
    }
    (rx, ry), (gx, gy), (bx, by) = out['red'], out['green'], out['blue']
    if abs((gx - rx) * (by - ry) - (bx - rx) * (gy - ry)) / 2 < 0.02 or not out['white'][1]:
        # Kitöltetlen színpontok (virtuális/olcsó kijelző): az sRGB háromszöge 0,112, egy valódi
        # panelé soha nem esik 0,02 alá. A „0% sRGB” hamis állítás lenne.
        logging.info("[DISPLAY] Az EDID színpontjai kitöltetlenek - nincs színtartomány-adat.")
        return None
    out = {k: (round(v[0], 4), round(v[1], 4)) for k, v in out.items()}
    out['gamma'] = round((raw[23] + 100) / 100.0, 2) if raw[23] != 0xFF else None
    return out


def _edid_name(raw):
    """A monitor neve az EDID leíró blokkjaiból (0xFC = Monitor Name)."""
    for off in range(54, min(126, len(raw) - 18), 18):
        if raw[off:off + 3] == b'\x00\x00\x00' and raw[off + 3] == 0xFC:
            return raw[off + 5:off + 18].decode('ascii', 'ignore').strip().strip('\n').strip()
    return ''


def parse_edid(raw):
    """Egy nyers EDID feldolgozása. Visszaad: dict, vagy None ha értelmezhetetlen."""
    if not raw or len(raw) < 128:
        return None
    try:
        return {
            'name': _edid_name(raw),
            'bytes': len(raw),
            'chroma': _edid_chromaticity(raw),
            'luminance': _edid_luminance(raw),
        }
    except Exception as e:
        logging.warning(f"[DISPLAY] EDID feldolgozási hiba: {e}")
        return None


def collect_edids():
    """Minden monitor EDID-je a registryből: {instance_kulcs: parse_edid(...)}.
    FONTOS: egy monitorhoz TÖBB példány is tartozhat (élőben mérve 3 db ugyanahhoz az
    AOC-hoz), és közülük csak EGYNEK van 384 bájtos, CTA-kiterjesztéses EDID-je - a
    többi 128 bájtos csonk, HDR-adat nélkül. Ezért a hosszabb EDID mindig nyer."""
    out = {}
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _EDID_ROOT)
    except OSError as e:
        logging.warning(f"[DISPLAY] A DISPLAY enum ág nem olvasható: {e}")
        return out
    i = 0
    while True:
        try:
            mon = winreg.EnumKey(root, i)
        except OSError:
            break
        i += 1
        try:
            mk = winreg.OpenKey(root, mon)
        except OSError:
            continue
        j = 0
        while True:
            try:
                inst = winreg.EnumKey(mk, j)
            except OSError:
                break
            j += 1
            try:
                dk = winreg.OpenKey(mk, inst + r'\Device Parameters')
                raw = winreg.QueryValueEx(dk, 'EDID')[0]
            except OSError:
                continue
            parsed = parse_edid(bytes(raw))
            if not parsed:
                continue
            key = f'{mon}\\{inst}'
            parsed['instance'] = key
            prev = out.get(key)
            if not prev or parsed['bytes'] > prev['bytes']:
                out[key] = parsed
    logging.debug(f"[DISPLAY] {len(out)} EDID beolvasva a registryből.")
    return out


def match_edid(device_path, edids):
    """A DisplayConfig eszközútvonalához (\\\\?\\DISPLAY#AOCA610#5&...&UID28931#{guid})
    tartozó EDID megkeresése. Az útvonal középső két tagja a registry-beli monitor- és
    példánykulcs, csak '#' helyett '\\' elválasztóval. Ha a pontos példány nem található,
    ugyanannak a monitor-modellnek a LEGBŐVEBB EDID-jével esünk vissza (a csonka
    példányokon nincs HDR-adat, lásd collect_edids)."""
    if not device_path or not edids:
        return None
    parts = device_path.lower().split('#')       # a registry kulcsnevei nem különböztetnek kis- és nagybetűt
    if len(parts) >= 3:
        exact = f'{parts[1]}\\{parts[2]}'
        for k, v in edids.items():
            if k.lower() == exact:
                return v
        model = parts[1]
        same = [v for k, v in edids.items() if k.lower().split('\\')[0] == model]
        if same:
            best = max(same, key=lambda e: e['bytes'])
            logging.debug(f"[DISPLAY] EDID: a pontos példány ({exact}) nincs meg, "
                          f"a modell legbővebb EDID-je használva ({best['instance']}, "
                          f"{best['bytes']} bájt).")
            return best
    return None


# ============================================================================
# ICC-profilok
# ============================================================================

def color_directory():
    """A Windows színprofil-mappája (rendszerint …\\system32\\spool\\drivers\\color)."""
    buf = ctypes.create_unicode_buffer(260)
    size = ctypes.wintypes.DWORD(ctypes.sizeof(buf))
    if _mscms.GetColorDirectoryW(None, buf, ctypes.byref(size)):
        return buf.value
    logging.warning("[DISPLAY] GetColorDirectoryW nem adott vissza mappát - a beépített út lesz.")
    return os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                        'System32', 'spool', 'drivers', 'color')


_ICC_CLASS = {b'mntr': 'Monitor', b'prtr': 'Nyomtató', b'scnr': 'Szkenner',
              b'spac': 'Színtér', b'link': 'Eszközlánc', b'abst': 'Absztrakt',
              b'nmcl': 'Névszerinti'}
_ICC_INTENT = {0: 'Perceptuális', 1: 'Relatív kolorimetriás', 2: 'Telítettség',
               3: 'Abszolút kolorimetriás'}


def parse_icc(path):
    """Egy ICC/ICM profil fejlécének és fontos tagjeinek kiolvasása.

    Amit kiszedünk, és miért pont azt: az osztály és a színtér mondja meg, hogy egyáltalán
    MONITOR-profilról van-e szó (a mappában nyomtató-profilok is ülnek); a TRC-görbe a
    gamma (a "2.2 kell-e" kérdés innen dől el); az rXYZ/gXYZ/bXYZ a profil szerinti gamut;
    az MHC2 tag jelenléte pedig azt jelzi, hogy ez egy Windows HDR-kalibrációs profil.
    Visszaad: dict (a 'hiba' kulcs jelzi, ha nem sikerült)."""
    try:
        with open(path, 'rb') as fh:
            data = fh.read()
        if len(data) < 132:
            return {'file': os.path.basename(path), 'hiba': 'túl rövid fájl'}
        ver = struct.unpack('>I', data[8:12])[0]
        cls, space, pcs = data[12:16], data[16:20], data[20:24]
        intent = struct.unpack('>I', data[64:68])[0]
        n_tags = struct.unpack('>I', data[128:132])[0]
        out = {
            'file': os.path.basename(path), 'path': path, 'size': len(data),
            'version': f'{(ver >> 24) & 0xFF}.{(ver >> 20) & 0xF}.{(ver >> 16) & 0xF}',
            'class': _ICC_CLASS.get(cls, cls.decode('ascii', 'replace')),
            'is_monitor': cls == b'mntr',
            'space': space.decode('ascii', 'replace').strip(),
            'pcs': pcs.decode('ascii', 'replace').strip(),
            'intent': _ICC_INTENT.get(intent, str(intent)),
            'desc': '', 'gamma': None, 'tags': [], 'has_vcgt': False, 'has_mhc2': False,
            'primaries': {},
        }
        tags = []
        for i in range(min(n_tags, 200)):
            off = 132 + i * 12
            if off + 12 > len(data):
                break
            sig, o, sz = struct.unpack('>4sII', data[off:off + 12])
            tags.append((sig.decode('ascii', 'replace'), o, sz))
        out['tags'] = [t[0] for t in tags]
        out['has_vcgt'] = 'vcgt' in out['tags']
        out['has_mhc2'] = 'MHC2' in out['tags']
        for sig, o, sz in tags:
            if o + sz > len(data) or sz < 8:
                continue
            body = data[o:o + sz]
            if sig == 'desc' and not out['desc']:
                if body[:4] == b'desc':
                    ln = struct.unpack('>I', body[8:12])[0]
                    out['desc'] = body[12:12 + max(ln - 1, 0)].decode('ascii', 'replace').strip('\x00')
                elif body[:4] == b'mluc' and sz >= 28:
                    ln, ofs = struct.unpack('>II', body[20:28])
                    if ofs + ln <= sz:
                        out['desc'] = body[ofs:ofs + ln].decode('utf-16-be', 'replace').strip('\x00')
            elif sig == 'rTRC' and out['gamma'] is None:
                if body[:4] == b'curv' and sz >= 12:
                    cnt = struct.unpack('>I', body[8:12])[0]
                    if cnt == 0:
                        out['gamma'] = 1.0
                    elif cnt == 1 and sz >= 14:
                        out['gamma'] = round(struct.unpack('>H', body[12:14])[0] / 256.0, 3)
                    else:
                        out['gamma'] = 'táblázat'
                elif body[:4] == b'para':
                    out['gamma'] = 'paraméteres'
            elif sig in ('rXYZ', 'gXYZ', 'bXYZ', 'wtpt') and sz >= 20:
                x, y, z = struct.unpack('>iii', body[8:20])
                out['primaries'][sig] = (round(x / 65536.0, 4), round(y / 65536.0, 4),
                                         round(z / 65536.0, 4))
        if not out['desc']:
            out['desc'] = out['file']
        return out
    except Exception as e:
        logging.warning(f"[DISPLAY] ICC olvasási hiba ({path}): {e}")
        return {'file': os.path.basename(path), 'path': path, 'hiba': str(e)}


# ============================================================================
# A Windows színkezelésének állapota
# ============================================================================

def install_profile(src_path):
    """Egy ICC/ICM fájl TELEPÍTÉSE a rendszerbe (bemásolás a színprofil-mappába).

    Az `InstallColorProfileW` az EGYETLEN mscms-hívás, ami ezen a gépen bizonyítottan
    működik (rc=1, err=0) - ezért ezt használjuk, és nem kézzel másolunk: így a Windows
    a saját nyilvántartásába is felveszi a profilt.
    Visszaad: (sikerult, telepitett_fajlnev_vagy_hibauzenet)."""
    if not src_path or not os.path.isfile(src_path):
        return False, 'A fájl nem található.'
    if not src_path.lower().endswith(('.icc', '.icm')):
        return False, 'Csak .icc vagy .icm kiterjesztésű színprofil telepíthető.'
    name = os.path.basename(src_path)
    logging.warning(f"[DISPLAY] ICC-profil TELEPÍTÉSE a rendszerbe: {src_path}")
    ctypes.set_last_error(0)
    ok = _mscms.InstallColorProfileW(None, src_path)
    err = ctypes.get_last_error()
    if not ok:
        logging.error(f"[DISPLAY] InstallColorProfileW sikertelen (err={err}).")
        return False, f'A Windows nem fogadta el a profilt (hibakód: {err}).'
    dest = os.path.join(color_directory(), name)
    if not os.path.exists(dest):
        logging.warning(f"[DISPLAY] A telepítés sikeresnek tűnt, de a fájl nincs a mappában: {dest}")
        return False, 'A telepítés nem hozta létre a fájlt a színprofil-mappában.'
    if not filecmp.cmp(src_path, dest, shallow=False):
        logging.error(f"[DISPLAY] A mappában lévő {name} tartalma eltér a telepített fájltól.")
        return False, (f'Már van ugyanilyen nevű, de más tartalmú profil a gépen ({name}), és a Windows azt '
                       'hagyta meg. Töröld a régit, vagy nevezd át az új fájlt.')
    logging.info(f"[DISPLAY] Telepítve: {dest}")
    return True, name


def calibration_management():
    """A "Windows kijelzőkalibráció használata" kapcsoló állapota.

    Ez dönti el, betöltődik-e egyáltalán a profilok gamma-görbéje (VCGT). Ha ki van
    kapcsolva, hiába társít bárki bármilyen profilt - a gamma nem fog betöltődni, és a
    panel korrekció nélkül marad (terepen: egy TN Dellen kiégett fehér, eltűnő
    világosszürkék). A saját programunk Build 235-ös kiadása KIKAPCSOLTA ezt az AutoFix
    végén; a 238-as kiadás javította (azóta 1-re állítja) - de egy 235-tel megfixált gépen
    a 0 MAGÁTÓL SOSEM áll vissza, ezért kell ezt kiírni a szerviznek.

    Mindkét lehetséges helyet nézzük: a kapcsoló az ICM-Calibration alkulcsban ül (ezt
    írja a Windows és a mi resetünk is), de a régebbi leírások az ICM gyökeret említik -
    egy hiányzó érték nem jelenthet "rendben van"-t, ha a másik helyen 0 áll.
    Visszaad: 1 / 0 / None (sehol nincs beállítva = a Windows alapértelmezése)."""
    found = None
    for path in (_ICM_CALIB, _ICM_BASE):
        try:
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
            val = int(winreg.QueryValueEx(k, 'CalibrationManagementEnabled')[0])
        except (OSError, ValueError, TypeError):
            continue
        logging.info(f"[DISPLAY] CalibrationManagementEnabled = {val} "
                     f"(HKLM\\{path})")
        if val == 0:            # a rossz állapot mindig nyer: ez az, amiről szólni kell
            return 0
        if found is None:
            found = val
    if found is None:
        logging.debug("[DISPLAY] CalibrationManagementEnabled sehol nincs beállítva "
                      "(a Windows alapértelmezése érvényes).")
    return found


def set_calibration_management(enabled):
    """A "Windows-kijelzőkalibráció használata" kapcsoló ÁTÁLLÍTÁSA (1 = be, 0 = ki).

    MIT CSINÁL EZ VALÓJÁBAN - a két irány NEM szimmetrikus a hatását tekintve:
      - 1 (be): a Windows alapértelmezése. Önmagában SEMMILYEN kalibrációt nem állít be,
        csak MEGENGEDI, hogy egy társított profil gamma-görbéje (VCGT) betöltődjön. Ha
        nincs társított profil, semmi nem változik a képen.
      - 0 (ki): a betöltés letiltása. Ettől kezdve a gépen BÁRMILYEN profilt lehet
        társítani, a gamma akkor sem tölt be - a panel korrekció nélkül, natívan megy.

    MINDKÉT IRÁNYNAK VAN LEGITIM HASZNÁLATA (explicit user decision, 2026-07-31), ezért van
    rá kapcsoló és nem csak "javítás" gomb:
      - KI: szélesgamutos OLED-en, ahol a felhasználó szándékosan a natív, telített képet
        akarja, és biztosra akar menni, hogy semmi (frissítés, gyártói eszköz, egy másik
        program) ne tudjon a háttérben gamma-görbét betölteni;
      - BE: minden más gépen, különösen ha egy korábbi kiadásunk (Build 235-237) AutoFixe
        kikapcsolta - ott a 0 magától soha nem áll vissza, és a panel korrekció nélkül marad
        (terepen: TN Dell, kiégett fehér, eltűnő világosszürkék).

    A művelet destruktív-jellegű (tartós rendszerbeállítás), ezért az ÁTÁLLÍTÁS ELŐTT
    naplózzuk az előző értéket. Visszaad: (sikerult, elozo_ertek)."""
    want = 1 if enabled else 0
    prev = calibration_management()
    logging.warning(f"[DISPLAY] CalibrationManagementEnabled beállítása {want}-re "
                    f"(előző érték: {prev if prev is not None else 'nincs beállítva'}) - "
                    f"HKLM-{_ICM_CALIB}")
    try:
        k = winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, _ICM_CALIB, 0, winreg.KEY_SET_VALUE)
        winreg.SetValueEx(k, 'CalibrationManagementEnabled', 0, winreg.REG_DWORD, want)
    except OSError as e:
        logging.error(f"[DISPLAY] A kalibrációkezelés átállítása nem sikerült: {e}")
        return False, prev
    # A verdikt a VISSZAOLVASÁS: a calibration_management() az ICM gyökerét is nézi, és ha ott
    # egy idegen program 0-t hagyott, az engedélyezés hatástalan (a nézet továbbra is tiltottat mutat).
    now = calibration_management()
    if (now == 0) != (want == 0):
        logging.error(f"[DISPLAY] A visszaolvasott CalibrationManagementEnabled = {now}, nem {want} "
                      f"(a HKLM\\{_ICM_BASE} gyökérben eltérő érték állhat).")
        return False, prev
    logging.info(f"[DISPLAY] A Windows kijelzőkalibráció-kezelése "
                 f"{'BEkapcsolva' if want else 'KIkapcsolva'} "
                 f"(a hatáshoz ki-be jelentkezés vagy újraindítás kellhet).")
    return True, prev


def registered_profiles_report():
    """A Windowsban REGISZTRÁLT profilok (pl. az sRGB munkatér) + létezik-e a fájljuk.

    MIÉRT KELL EZ - terepen bizonyított, a fejlesztői gépen (2026-07-30): a
    HKCU\\...\\ICM\\RegisteredProfiles\\sRGB egy 'srgb_to_gamma2p2_300_mhc2.icm' nevű fájlra
    mutatott, ami NINCS a színprofil-mappában (egy külső HDR-eszköz hagyta ott). Ettől a
    mscms MINDEN hívása ERROR_FILE_NOT_FOUND-dal tért vissza - vagyis a gép színkezelése
    csendben törött volt, és ezt semmilyen Windows-felület nem mutatja meg.
    Visszaad: lista dict-ekből, a 'missing' kulcs jelzi a törött bejegyzést."""
    cdir = color_directory()
    out = []
    for root, rname in ((winreg.HKEY_CURRENT_USER, 'HKCU'), (winreg.HKEY_LOCAL_MACHINE, 'HKLM')):
        try:
            k = winreg.OpenKey(root, _ICM_REGISTERED)
        except OSError:
            continue
        i = 0
        while True:
            try:
                name, val, _t = winreg.EnumValue(k, i)
            except OSError:
                break
            i += 1
            if not isinstance(val, str) or not val.strip():
                continue
            full = val if os.path.isabs(val) else os.path.join(cdir, val)
            missing = not os.path.exists(full)
            out.append({'root': rname, 'name': name, 'profile': val, 'missing': missing})
            if missing:
                logging.warning(f"[DISPLAY] TÖRÖTT színkezelés-regisztráció: {rname} "
                                f"RegisteredProfiles\\{name} = '{val}', de ez a fájl NINCS MEG "
                                f"({full}). Emiatt a Windows színkezelő hívásai hibára futnak.")
    return out


def repair_registered_profiles(defaults=None):
    """A törött (nem létező fájlra mutató) profil-regisztrációk eltávolítása.

    Csak azokat a bejegyzéseket törli, amelyek fájlja BIZONYÍTOTTAN hiányzik - ép
    regisztrációhoz nem nyúlunk. A törlés előtt minden érintett bejegyzést névvel
    naplózunk (destruktív lépés). A Windows saját gépszintű bejegyzéseit (`defaults`:
    név -> (típus, érték)) nem töröljük, hanem a gyári értékre írjuk vissza.
    Visszaad: (eltavolitott_lista, hiba_lista)."""
    removed, errors = [], []
    for entry in registered_profiles_report():
        if not entry['missing']:
            continue
        root = winreg.HKEY_CURRENT_USER if entry['root'] == 'HKCU' else winreg.HKEY_LOCAL_MACHINE
        label = f"{entry['root']}\\RegisteredProfiles\\{entry['name']} -> '{entry['profile']}'"
        default = (defaults or {}).get(entry['name'].lower()) if entry['root'] == 'HKLM' else None
        logging.warning(f"[DISPLAY] Törött regisztráció {f'-> gyári érték ({default[1]})' if default else 'ELTÁVOLÍTÁSA'}: {label}")
        try:
            k = winreg.OpenKey(root, _ICM_REGISTERED, 0, winreg.KEY_SET_VALUE)
            if default:
                winreg.SetValueEx(k, entry['name'], 0, default[0], default[1])
            else:
                winreg.DeleteValue(k, entry['name'])
            removed.append(label)
        except OSError as e:
            logging.error(f"[DISPLAY] Nem sikerült eltávolítani ({label}): {e}")
            errors.append(f"{label}: {e}")
    return removed, errors
