"""Win32 ctypes struktúrák és konstansok (SendInput, konzol-puffer, ShellExecuteEx,
GlobalMemoryStatusEx, Lomtár) - főleg a Stabilitás Teszt automatizálás és a
temp-takarítás használja."""

# === AUTO-IMPORTS ===
import contextlib
import ctypes
import ctypes.wintypes
import logging
import threading
# === /AUTO-IMPORTS ===



class _MEMORYSTATUSEX(ctypes.Structure):
    """A Win32 GlobalMemoryStatusEx-hez tartozó struktúra - a teljes fizikai RAM
    lekérdezéséhez (Linpack RAM-opció automatikus kiválasztásához), subprocess/WMI
    hívás nélkül."""
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


# A konzol képernyőpufferének kiolvasásához (GetConsoleScreenBufferInfo /
# ReadConsoleOutputCharacterW) szükséges struktúrák - a Linpack menü-automatizálása ezzel
# ellenőrzi, hogy a várt prompt tényleg megjelent-e, mielőtt begépelné a választ.
class _COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class _SMALL_RECT(ctypes.Structure):
    _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short),
                ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]


class _CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
    _fields_ = [("dwSize", _COORD), ("dwCursorPosition", _COORD),
                ("wAttributes", ctypes.c_ushort), ("srWindow", _SMALL_RECT),
                ("dwMaximumWindowSize", _COORD)]


# SendInput-hoz szükséges struktúrák (a konzolos menük - pl. Linpack - "begépeléséhez"):
# valódi billentyű-esemény szimuláció, mert a konzolablakok (conhost) bemenet-kezelése a
# stdin egyszerű pipe-ra kötésével nem mindig működik együtt (ld. _launch_stress_exe
# docstringje - a Linpack ezzel elindulás előtt megbukott).
_PUL = ctypes.POINTER(ctypes.c_ulong)


class _KeyBdInput(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", _PUL)]


class _HardwareInput(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_short), ("wParamH", ctypes.c_ushort)]


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", _PUL)]


class _InputUnion(ctypes.Union):
    _fields_ = [("ki", _KeyBdInput), ("mi", _MouseInput), ("hi", _HardwareInput)]


class _Input(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("ii", _InputUnion)]


INPUT_KEYBOARD = 1
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_KEYUP = 0x0002
VK_RETURN = 0x0D
BM_CLICK = 0x00F5  # natív Win32 gomb-vezérlők "megnyomása" üzenettel (pl. FurMark GUI-ja)


# ShellExecuteExW-hez szükséges struktúra - ez kell ahhoz, hogy egy UAC 'runas' verbbel
# (adminként) indított exe (pl. HWiNFO64, aminek requireAdministrator a manifestje) valódi
# PID-jét megkapjuk: a sima ShellExecuteW nem ad vissza process handle-t, csak
# ShellExecuteExW SEE_MASK_NOCLOSEPROCESS maszkkal - ld. _launch_stress_exe.
SEE_MASK_NOCLOSEPROCESS = 0x00000040
SW_SHOWNORMAL = 1


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("fMask", ctypes.c_ulong),
        ("hwnd", ctypes.wintypes.HWND),
        ("lpVerb", ctypes.wintypes.LPCWSTR),
        ("lpFile", ctypes.wintypes.LPCWSTR),
        ("lpParameters", ctypes.wintypes.LPCWSTR),
        ("lpDirectory", ctypes.wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.wintypes.LPCWSTR),
        ("hKeyClass", ctypes.wintypes.HANDLE),
        ("dwHotKey", ctypes.wintypes.DWORD),
        ("hIcon", ctypes.wintypes.HANDLE),
        ("hProcess", ctypes.wintypes.HANDLE),
    ]


# SHQueryRecycleBinW-hez (a Temp Törlés funkció Lomtár-ürítés kategóriájához) - ürítés
# ELŐTT kérdezzük le a Lomtár méretét, mert az ürítő hívás (SHEmptyRecycleBinW) magától
# nem adja vissza, mennyi hely szabadult fel.
class _SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("i64Size", ctypes.c_int64),
        ("i64NumItems", ctypes.c_int64),
    ]


# SystemParametersInfoW(SPI_GETWORKAREA) - az elsődleges monitor MUNKATERÜLETE (a képernyő a
# tálca és a többi appbar nélkül). A FurMark benchmark ablakkeret-kompenzációja használja: ha
# a keretmérettel megnövelt ablak már nem férne el a képernyőn, akkor nem kompenzálunk, mert
# ott a renderelt kép úgyis csonkulna (lásd app/gui/benchmark.py + app/benchmark_defs.py).
# FIGYELEM: ez NEM azt jelenti, hogy a Windows a munkaterülethez vágja az ablakot - a
# ténylegesen renderelt méretről kizárólag a FurMark score-fájljának [Resolution=..] mezője
# dönt, sosem a képernyőmérettel való összevetés.
# (A stressz-teszt ablakelrendezése nem ezt hívja: az a _MONITORINFO-val kérdez, lásd lent.)
SPI_GETWORKAREA = 0x0030


# GetMonitorInfoW - a stressz-teszt ablakelrendezése (app/gui/stress_automation.py) ezzel kéri
# le a fő monitor munkaterületét per-monitor DPI-tudatos szálból: így fizikai pixelben kapja,
# ugyanabban a térben, amiben az ablakokat mozgatja (az SPI_GETWORKAREA nem DPI-tudatos).
class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.wintypes.DWORD), ("rcMonitor", ctypes.wintypes.RECT),
                ("rcWork", ctypes.wintypes.RECT), ("dwFlags", ctypes.wintypes.DWORD)]


def enter_per_monitor_dpi(user32):
    """A hívó szálat per-monitor DPI-tudatossá teszi (fizikai képpontok). Visszatérés: az előző kontextus
    (a hívó állítja vissza a `SetThreadDpiAwarenessContext`-tel), vagy None, ha nem állítható."""
    try:
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        # -4 = PER_MONITOR_AWARE_V2 (Win10 1703+), -3 = PER_MONITOR_AWARE (1607+)
        return (user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
                or user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-3)))
    except Exception as e:
        logging.debug(f"[WIN32] SetThreadDpiAwarenessContext nem elérhető: {e}")
        return None


def process_running(pid):
    """Fut-e még a folyamat: True / False / None (nem eldönthető, pl. nincs jogunk hozzá).
    Subprocess nélkül, ezért sűrűn is hívható."""
    SYNCHRONIZE, QUERY_LIMITED, INVALID_PARAMETER, WAIT_TIMEOUT = 0x00100000, 0x1000, 87, 258
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.BOOL, ctypes.wintypes.DWORD]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.wintypes.DWORD]
    k32.WaitForSingleObject.restype = ctypes.wintypes.DWORD
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.OpenProcess(SYNCHRONIZE | QUERY_LIMITED, False, int(pid))
    if not h:
        return False if ctypes.get_last_error() == INVALID_PARAMETER else None
    try:
        return {0: False, WAIT_TIMEOUT: True}.get(k32.WaitForSingleObject(h, 0))
    finally:
        k32.CloseHandle(h)


class HeldProcess:
    """Nyitva tartott folyamat-handle (ShellExecuteExW után; a Popen magától ilyen). Amíg él, a
    Windows nem adja ki újra a PID-et, így egy későbbi `taskkill /PID` nem lőhet le idegen programot."""

    def __init__(self, handle):
        self.handle = handle

    def __del__(self):
        try:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self.handle))
        except Exception:   # az értelmező leállása közben: a Windows úgyis bezárja
            pass


def get_work_area():
    """Az elsődleges monitor munkaterületének mérete FIZIKAI képpontban: (szélesség, magasság),
    vagy None, ha a lekérdezés nem sikerült (a hívó ilyenkor "nem tudjuk"-ként kezeli,
    nem hibaként). A CLI folyamata nem DPI-tudatos: 150%-os nagyításnál 1707x912-t kapott a
    valódi 2560x1368 helyett (élőben mérve, 2026-12-23), ezért a szál a lekérdezés idejére az."""
    user32 = ctypes.WinDLL('user32')
    prev = enter_per_monitor_dpi(user32)
    rect = ctypes.wintypes.RECT()
    try:
        ok = user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    finally:
        if prev:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(prev))
    if not ok:
        return None
    return rect.right - rect.left, rect.bottom - rect.top


# ============================================================================
# DisplayConfig (CCD) API - a Kijelző nézet HDR-kezeléséhez
# ============================================================================
# A user32 QueryDisplayConfig/DisplayConfigGetDeviceInfo/DisplayConfigSetDeviceInfo hármas
# az EGYETLEN támogatott út a HDR állapotának olvasásához és átkapcsolásához (a Beállítások
# alkalmazás is ezt hívja). Élőben ellenőrizve 2026-07-30-án egy AOC AG276QZD2-n: a
# SET_HDR_STATE(16) hívás bekapcsolta a HDR-t (8 bit -> 10 bit, activeColorMode 0 -> 2),
# és a visszakapcsolás is tisztán lement.
#
# A struktúrák mérete KRITIKUS: a header 'size' mezőjébe a teljes struktúra méretét kell
# írni, és ha az nem stimmel, a hívás ERROR_INVALID_PARAMETER-rel bukik. Ezért egyik
# struktúrához sem szabad mezőt hozzáadni/elvenni a Windows definíciójától eltérően.

QDC_ONLY_ACTIVE_PATHS = 2

# DISPLAYCONFIG_DEVICE_INFO_TYPE értékek (csak amiket használunk)
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2
DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9    # régi, minden Win10/11-en megvan
DISPLAYCONFIG_DEVICE_INFO_SET_ADVANCED_COLOR_STATE = 10  # régi HDR-kapcsoló
DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL = 11
DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO_2 = 15  # Win11 24H2+, részletesebb
DISPLAYCONFIG_DEVICE_INFO_SET_HDR_STATE = 16              # Win11 24H2+ HDR-kapcsoló
# Win11 24H2+ WCG-kapcsoló = a Beállítások "Automatically manage color for apps" (ACM)
# kapcsolója. ÉLŐBEN MÉRVE 2026-09-22: 1-re a Beállítások kapcsolója és a
# MonitorDataStore\<monitor>\AutoColorManagementEnabled is 1 lett, 0-ra mindkettő 0.
DISPLAYCONFIG_DEVICE_INFO_SET_WCG_STATE = 17

# DISPLAYCONFIG_VIDEO_OUTPUT_TECHNOLOGY - csak a szerviz által látott gyakoriak
DISPLAY_OUTPUT_TECHNOLOGY = {
    0: 'VGA (D-SUB)', 1: 'S-Video', 2: 'Kompozit', 3: 'Komponens', 4: 'DVI', 5: 'HDMI',
    6: 'LVDS', 8: 'D-Jpn', 9: 'SDI', 10: 'DisplayPort', 11: 'DisplayPort (beépített)',
    12: 'UDI', 13: 'UDI (beépített)', 14: 'SDTV', 15: 'Miracast', 16: 'Közvetett (pl. USB-dokkoló)',
    0x80000000: 'Belső kijelző', 0xFFFFFFFF: 'Egyéb',
}
# A gépbe épített panel csatlakozásai (laptop, AIO): LVDS, eDP, beépített UDI, INTERNAL.
DISPLAY_BUILTIN_OUTPUTS = {6, 11, 13, 0x80000000}

# DISPLAYCONFIG_COLOR_ENCODING
DISPLAY_COLOR_ENCODING = {0: 'RGB', 1: 'YCbCr444', 2: 'YCbCr422', 3: 'YCbCr420',
                          4: 'Intenzitás'}

# DISPLAYCONFIG_ADVANCED_COLOR_MODE (az ACI2 activeColorMode mezője)
DISPLAY_ADVANCED_COLOR_MODE = {0: 'SDR', 1: 'WCG (széles gamut)', 2: 'HDR'}


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", ctypes.wintypes.DWORD), ("HighPart", ctypes.c_long)]


class _LUID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Luid", _LUID), ("Attributes", ctypes.wintypes.DWORD)]


class _TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", ctypes.wintypes.DWORD), ("Privileges", _LUID_AND_ATTRIBUTES * 1)]


_priv_lock = threading.Lock()
_priv_users = 0


def _set_privilege(name, on):
    """Egy jogosultság be-/kikapcsolása a SAJÁT folyamatunkban. True, ha a hívás után a kért állapot él."""
    SE_PRIVILEGE_ENABLED, TOKEN_ADJUST, TOKEN_QUERY = 0x2, 0x20, 0x8
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    adv = ctypes.WinDLL('advapi32', use_last_error=True)
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    adv.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    adv.LookupPrivilegeValueW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.POINTER(_LUID)]
    adv.AdjustTokenPrivileges.argtypes = [ctypes.c_void_p, ctypes.wintypes.BOOL, ctypes.POINTER(_TOKEN_PRIVILEGES),
                                          ctypes.wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    tok = ctypes.c_void_p()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), TOKEN_ADJUST | TOKEN_QUERY, ctypes.byref(tok)):
        return False
    try:
        tp = _TOKEN_PRIVILEGES()
        tp.PrivilegeCount = 1
        tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED if on else 0
        if not adv.LookupPrivilegeValueW(None, name, ctypes.byref(tp.Privileges[0].Luid)):
            return False
        ctypes.set_last_error(0)
        ok = adv.AdjustTokenPrivileges(tok, False, ctypes.byref(tp), 0, None, None)
        # A hívás akkor is "sikeres", ha a jog nincs a tokenben (1300) - az utolsó hibakód dönt.
        return bool(ok) and ctypes.get_last_error() == 0
    finally:
        k32.CloseHandle(tok)


@contextlib.contextmanager
def file_privileges():
    """A `with` idejére a rendszergazda mentési/visszaállítási joga (SeBackup + SeRestore) él: a
    fájlok listázása és törlése nem áll meg a hozzáférési listán (más tulajdonos, `Windows.old`).
    A tulajdonjogot és a jogokat NEM írja át, ezért egy mappa-link célját sem érintheti, szemben a
    `takeown /R` + `icacls /T` párossal, ami átmegy a linken (mérve 2026-12-28: a link MÖGÖTTI fájl
    jogai változtak meg; a Windows.old-ban a linkek az élő `C:\\Users`-re és `C:\\ProgramData`-ra
    mutatnak). Azért elég, mert a Windows `DeleteFileW` / `RemoveDirectoryW` / `FindFirstFileExW` hívása
    FILE_OPEN_FOR_BACKUP_INTENT-tel nyit (a KernelBase kódjából kiolvasva). Nem emelt jogon nincs hatása."""
    global _priv_users
    names = ('SeBackupPrivilege', 'SeRestorePrivilege')
    with _priv_lock:
        _priv_users += 1
        if _priv_users == 1:
            got = {n: _set_privilege(n, True) for n in names}
            logging.debug(f"[WIN32] Fájl-jogosultságok bekapcsolva: {got}")
    try:
        yield
    finally:
        with _priv_lock:
            _priv_users -= 1
            if _priv_users == 0:
                for n in names:
                    _set_privilege(n, False)


class _DISPLAYCONFIG_RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", ctypes.wintypes.UINT), ("Denominator", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.wintypes.UINT),
                ("modeInfoIdx", ctypes.wintypes.UINT), ("statusFlags", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.wintypes.UINT),
                ("modeInfoIdx", ctypes.wintypes.UINT),
                ("outputTechnology", ctypes.wintypes.UINT),
                ("rotation", ctypes.wintypes.UINT), ("scaling", ctypes.wintypes.UINT),
                ("refreshRate", _DISPLAYCONFIG_RATIONAL),
                ("scanLineOrdering", ctypes.wintypes.UINT),
                ("targetAvailable", ctypes.wintypes.BOOL),
                ("statusFlags", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [("sourceInfo", _DISPLAYCONFIG_PATH_SOURCE_INFO),
                ("targetInfo", _DISPLAYCONFIG_PATH_TARGET_INFO),
                ("flags", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
    """A mód-leíró uniójának belsejét nem bontjuk ki (nem használjuk) - csak a méret
    kell, hogy a tömb léptetése stimmeljen. A forrás-mód (felbontás) a blob elejéről
    olvasható ki, lásd source_mode_size()."""
    _fields_ = [("infoType", ctypes.wintypes.UINT), ("id", ctypes.wintypes.UINT),
                ("adapterId", _LUID), ("blob", ctypes.c_byte * 48)]


class _DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [("type", ctypes.wintypes.UINT), ("size", ctypes.wintypes.UINT),
                ("adapterId", _LUID), ("id", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                ("viewGdiDeviceName", ctypes.wintypes.WCHAR * 32)]


class _DISPLAYCONFIG_TARGET_DEVICE_NAME(ctypes.Structure):
    _fields_ = [("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                ("flags", ctypes.wintypes.UINT),
                ("outputTechnology", ctypes.wintypes.UINT),
                ("edidManufactureId", ctypes.wintypes.USHORT),
                ("edidProductCodeId", ctypes.wintypes.USHORT),
                ("connectorInstance", ctypes.wintypes.UINT),
                ("monitorFriendlyDeviceName", ctypes.wintypes.WCHAR * 64),
                ("monitorDevicePath", ctypes.wintypes.WCHAR * 128)]


class _DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO(ctypes.Structure):
    _fields_ = [("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                ("value", ctypes.wintypes.UINT), ("colorEncoding", ctypes.wintypes.UINT),
                ("bitsPerColorChannel", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO_2(ctypes.Structure):
    _fields_ = [("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                ("value", ctypes.wintypes.UINT), ("colorEncoding", ctypes.wintypes.UINT),
                ("bitsPerColorChannel", ctypes.wintypes.UINT),
                ("activeColorMode", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_SET_ADVANCED_COLOR_STATE(ctypes.Structure):
    _fields_ = [("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                ("value", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_SET_HDR_STATE(ctypes.Structure):
    _fields_ = [("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                ("value", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_SET_WCG_STATE(ctypes.Structure):
    """DISPLAYCONFIG_SET_WCG_STATE: header + egy bitmező-unió (enableWcg:1) - a mérete
    pontosan ugyanaz, mint a SET_HDR_STATE-é."""
    _fields_ = [("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                ("value", ctypes.wintypes.UINT)]


class _DISPLAYCONFIG_SDR_WHITE_LEVEL(ctypes.Structure):
    _fields_ = [("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                ("SDRWhiteLevel", ctypes.wintypes.ULONG)]


class _DISPLAY_DEVICEW(ctypes.Structure):
    r"""EnumDisplayDevicesW-hez: az adapter (\\.\DISPLAY1) és a rajta lévő monitor."""
    _fields_ = [("cb", ctypes.wintypes.DWORD), ("DeviceName", ctypes.wintypes.WCHAR * 32),
                ("DeviceString", ctypes.wintypes.WCHAR * 128),
                ("StateFlags", ctypes.wintypes.DWORD),
                ("DeviceID", ctypes.wintypes.WCHAR * 128),
                ("DeviceKey", ctypes.wintypes.WCHAR * 128)]


DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x1
DISPLAY_DEVICE_PRIMARY_DEVICE = 0x4


# =============================================================================
# ESZKÖZFA (cfgmgr32) - a "Gép felépítése" nézet és a használat-felderítés KÖZÖS forrása
# =============================================================================
# MIÉRT cfgmgr32 ÉS NEM PowerShell/WMI (mérve, 2026-09-17, HP EliteDesk 800 G2):
#   - 0,23 mp a TELJES fa (146 eszköz-példány, a nem jelenlévők is), subprocess és admin
#     jog nélkül - a registry-bejárós PowerShell ugyanerre 2,9 mp volt;
#   - EGYEDÜL ez adja meg olcsón az eszköz SZÜLŐJÉT (a `Get-PnpDeviceProperty`
#     eszközönként ~1,1 mp) és a CONTAINER ID-t, ami nélkül a gépet nem lehet
#     alkatrészekre bontani: a Windows ugyanazzal a GUID-dal (`{00000000-0000-0000-
#     FFFF-FFFFFFFFFFFF}`) jelöl minden eszközt, ami a SZÁMÍTÓGÉP RÉSZE, és külön
#     container-t ad minden külső eszköznek (egér, nyomtató, monitor, telefon) - ez az
#     "Eszközök és nyomtatók" ablak saját csoportosítása, nem a mi találgatásunk.
# A PCI/USB OSZTÁLYKÓDOK (a kompatibilis azonosítókban: `PCI\CC_0403`, `USB\Class_0E`)
# a HARDVER által jelentett adatok, nem a driver gyártójának besorolása - a "mi ez az
# eszköz?" kérdésre ezek a legerősebb bizonyítékok.

PC_CONTAINER_ID = '00000000-0000-0000-ffff-ffffffffffff'


class _DEVPROPKEY(ctypes.Structure):
    _fields_ = [('fmtid', ctypes.c_ubyte * 16), ('pid', ctypes.c_ulong)]


def _devpkey(guid, pid):
    import uuid
    k = _DEVPROPKEY()
    ctypes.memmove(k.fmtid, uuid.UUID(guid).bytes_le, 16)
    k.pid = pid
    return k


_DEVPKEY_GUID_DEVICE = 'a45c254e-df1c-4efd-8020-67d146a850e0'
_DEVPKEYS = {
    'desc': (_DEVPKEY_GUID_DEVICE, 2),
    'hwids': (_DEVPKEY_GUID_DEVICE, 3),
    'compat': (_DEVPKEY_GUID_DEVICE, 4),
    'service': (_DEVPKEY_GUID_DEVICE, 6),
    'cls': (_DEVPKEY_GUID_DEVICE, 9),
    'mfg': (_DEVPKEY_GUID_DEVICE, 13),
    'friendly': (_DEVPKEY_GUID_DEVICE, 14),
    'location': (_DEVPKEY_GUID_DEVICE, 15),
    'upper_filters': (_DEVPKEY_GUID_DEVICE, 19),
    'lower_filters': (_DEVPKEY_GUID_DEVICE, 20),
    'busdesc': ('540b947e-8b40-45bc-a8a2-6a0b894cbda2', 4),
    'parent': ('4340a6c5-93fa-4706-972c-7b648008a5a7', 8),
    'container': ('8c7ed206-3f8a-4827-b3ab-ae9e1faefc6c', 2),
    'inf': ('a8b865dd-2e3d-4094-ad97-e593a70c75d6', 5),
    'first_install': ('83da6326-97a6-4088-9453-a1923f573b29', 101),
}
_DRIVER_DEVPKEYS = {
    'date': ('a8b865dd-2e3d-4094-ad97-e593a70c75d6', 2),
    'version': ('a8b865dd-2e3d-4094-ad97-e593a70c75d6', 3),
    'inf': ('a8b865dd-2e3d-4094-ad97-e593a70c75d6', 5),
    'provider': ('a8b865dd-2e3d-4094-ad97-e593a70c75d6', 9),
}

_CR_SUCCESS = 0
_CM_LOCATE_DEVNODE_PHANTOM = 1
_DN_HAS_PROBLEM = 0x400
_DEVPROP_TYPE_STRING = 0x12
_DEVPROP_TYPE_STRING_LIST = 0x2012
_DEVPROP_TYPE_GUID = 0x0D
_DEVPROP_TYPE_FILETIME = 0x10


def _devnode_prop(cfg, devinst, key):
    """Egy eszköz-tulajdonság kiolvasása. Ismeretlen típusnál / hiánynál None."""
    import uuid
    ptype = ctypes.c_ulong(0)
    size = ctypes.c_ulong(0)
    cfg.CM_Get_DevNode_PropertyW(devinst, ctypes.byref(key), ctypes.byref(ptype),
                                 None, ctypes.byref(size), 0)
    if not size.value:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if cfg.CM_Get_DevNode_PropertyW(devinst, ctypes.byref(key), ctypes.byref(ptype),
                                    buf, ctypes.byref(size), 0) != _CR_SUCCESS:
        return None
    raw = buf.raw[:size.value]
    if ptype.value == _DEVPROP_TYPE_STRING:
        return raw.decode('utf-16-le', 'replace').rstrip('\x00')
    if ptype.value == _DEVPROP_TYPE_STRING_LIST:
        return [s for s in raw.decode('utf-16-le', 'replace').split('\x00') if s]
    if ptype.value == _DEVPROP_TYPE_GUID and len(raw) >= 16:
        return str(uuid.UUID(bytes_le=raw[:16]))
    if ptype.value == _DEVPROP_TYPE_FILETIME and len(raw) >= 8:
        return int.from_bytes(raw[:8], 'little')
    return None


def enumerate_device_nodes():
    """A Windows TELJES eszközfája (jelenlévő + nem jelenlévő eszközök), egy lépésben.

    Visszatérés: dict-ek listája - `id`, `present`, `problem` (hibakód vagy 0),
    `parent`, `container`, `cls` (Windows-osztály), `desc`, `friendly`, `busdesc` (a
    hardver saját neve, pl. 'HP USB Optical Mouse'), `inf` (a kötött INF), `hwids`,
    `compat`, `service`, `mfg`, `location`, `upper_filters`, `lower_filters`,
    `first_install` (a példány első telepítése, nyers FILETIME; újrafelismeréskor új lesz).

    Hiba esetén KIVÉTELT dob (nem üres listát): egy üres fa azt állítaná, hogy a gépben
    nincs eszköz, és a hívó erre törlési döntést alapozhatna. A hívó dönti el, hogy
    tartalék úton (PowerShell) próbálkozik-e."""
    keys = {name: _devpkey(g, p) for name, (g, p) in _DEVPKEYS.items()}
    nodes = []
    for cfg, devinst, dev_id, present, problem in _walk_devnodes():
        node = {'id': dev_id, 'present': present, 'problem': problem}
        for name, key in keys.items():
            node[name] = _devnode_prop(cfg, devinst, key)
        nodes.append(node)
    return nodes


def read_installed_drivers():
    """A jelenlévő eszközök MOSTANI drivere: {UPPER(példány-azonosító): {'version', 'date'
    ('yyyy-MM-dd'), 'provider', 'inf'}}. Akinek nincs kötött INF-je, nincs benne. Hiba: kivétel.

    MIÉRT INNEN ÉS NEM A `Win32_PnPSignedDriver`-BŐL (2026-12-23, Dell G15 5530): az ~100 mp-ig a
    régi választ adja. A lánc épp feltett drivereit ezért alapdriveresnek láttuk, újra kerestük, és a
    csere-ellenőrzés hamis ⚠️-t írt. Bizonyíték: docs/terep/lanc-autofix.md (grep: `elavult WMI`)."""
    import datetime
    keys = {name: _devpkey(g, p) for name, (g, p) in _DRIVER_DEVPKEYS.items()}
    out = {}
    for cfg, devinst, dev_id, present, _problem in _walk_devnodes():
        if not present:
            continue
        d = {name: _devnode_prop(cfg, devinst, key) for name, key in keys.items()}
        if not d['inf']:
            continue
        date = ''
        if d['date']:
            date = (datetime.date(1601, 1, 1) + datetime.timedelta(days=d['date'] // 864000000000)).isoformat()
        out[dev_id.upper()] = {'version': d['version'] or '', 'date': date,
                               'provider': d['provider'] or '', 'inf': d['inf']}
    return out


def _walk_devnodes():
    """Az eszközfa bejárása: (cfgmgr32, devinst, példány-azonosító, jelen van-e, hibakód) soronként."""
    cfg = ctypes.WinDLL('cfgmgr32')
    cfg.CM_Get_Device_ID_List_SizeW.argtypes = [ctypes.POINTER(ctypes.c_ulong), ctypes.c_wchar_p, ctypes.c_ulong]
    cfg.CM_Get_Device_ID_ListW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong]
    cfg.CM_Locate_DevNodeW.argtypes = [ctypes.POINTER(ctypes.c_ulong), ctypes.c_wchar_p, ctypes.c_ulong]
    cfg.CM_Get_DevNode_PropertyW.argtypes = [ctypes.c_ulong, ctypes.POINTER(_DEVPROPKEY),
                                             ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p,
                                             ctypes.POINTER(ctypes.c_ulong), ctypes.c_ulong]
    cfg.CM_Get_DevNode_Status.argtypes = [ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
                                          ctypes.c_ulong, ctypes.c_ulong]

    size = ctypes.c_ulong(0)
    cr = cfg.CM_Get_Device_ID_List_SizeW(ctypes.byref(size), None, 0)
    if cr != _CR_SUCCESS or not size.value:
        raise OSError(f"CM_Get_Device_ID_List_SizeW hiba (CR={cr})")
    # Két hívás között új eszköz is megjelenhet (USB-bedugás): a puffer ezért tágabb.
    buf_len = size.value + 4096
    buf = ctypes.create_unicode_buffer(buf_len)
    cr = cfg.CM_Get_Device_ID_ListW(None, buf, buf_len, 0)
    if cr != _CR_SUCCESS:
        raise OSError(f"CM_Get_Device_ID_ListW hiba (CR={cr})")
    ids = [s for s in buf[:buf_len].split('\x00') if s]

    for dev_id in ids:
        devinst = ctypes.c_ulong(0)
        if cfg.CM_Locate_DevNodeW(ctypes.byref(devinst), dev_id, _CM_LOCATE_DEVNODE_PHANTOM) != _CR_SUCCESS:
            continue
        status = ctypes.c_ulong(0)
        problem = ctypes.c_ulong(0)
        present = cfg.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem),
                                            devinst.value, 0) == _CR_SUCCESS
        yield (cfg, devinst.value, dev_id, present,
               problem.value if (present and status.value & _DN_HAS_PROBLEM) else 0)


def read_class_filters():
    """Az osztály-szintű szűrő-driverek (`Control\\Class\\{guid}` Upper/LowerFilters)
    kisbetűs neveinek halmaza. Tiszta registry-olvasás; hibánál üres halmaz + napló."""
    import winreg
    import logging
    out = set()
    base = r'SYSTEM\CurrentControlSet\Control\Class'
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError as e:
        logging.warning(f"[DEVTREE] Az osztály-szűrők nem olvashatók: {e}")
        return out
    with root:
        i = 0
        while True:
            try:
                guid = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, guid) as k:
                    for vn in ('UpperFilters', 'LowerFilters'):
                        try:
                            val, _t = winreg.QueryValueEx(k, vn)
                        except OSError:
                            continue
                        for f in (val if isinstance(val, list) else [val]):
                            if f:
                                out.add(str(f).strip().lower())
            except OSError:
                continue
    return out


def read_hardware_identity():
    """A gép neve, alaplapja és processzora a registryből (`HARDWARE\\DESCRIPTION`).

    Ugyanazt adja, mint a WMI `Win32_ComputerSystem`/`Win32_BaseBoard`/`Win32_Processor`
    (a firmware SMBIOS-táblájából töltődik bootkor), csak subprocess nélkül, azonnal."""
    import winreg
    out = {}

    def _read(path, names):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
                for n in names:
                    try:
                        out[n] = str(winreg.QueryValueEx(k, n)[0]).strip()
                    except OSError:
                        out.setdefault(n, '')
        except OSError:
            for n in names:
                out.setdefault(n, '')

    _read(r'HARDWARE\DESCRIPTION\System\BIOS',
          ('SystemManufacturer', 'SystemProductName', 'SystemFamily', 'SystemVersion',
           'BaseBoardManufacturer', 'BaseBoardProduct'))
    _read(r'HARDWARE\DESCRIPTION\System\CentralProcessor\0', ('ProcessorNameString',))
    return out


def parse_smbios_serials(raw):
    """A nyers SMBIOS-táblából (`GetSystemFirmwareTable('RSMB')`) a gép sorozatszáma,
    UUID-ja és az alaplap sorozatszáma: {'system_serial','system_uuid','board_serial'}.
    Ami nincs benne, az ''. Tiszta függvény (a tesztek nyers bájtokkal hajtják)."""
    out = {'system_serial': '', 'system_uuid': '', 'board_serial': ''}
    data = bytes(raw or b'')[8:]   # RawSMBIOSData fejléc: 4 bájt verzió + DWORD hossz
    i = 0
    while i + 4 <= len(data):
        stype, slen = data[i], data[i + 1]
        if slen < 4:
            break
        end = data.find(b'\x00\x00', i + slen)
        if end < 0:
            break
        strings = data[i + slen:end].split(b'\x00')

        def _s(off):
            if off >= slen:
                return ''
            n = data[i + off]
            if not n or n > len(strings):
                return ''
            return strings[n - 1].decode('latin-1', 'replace').strip()

        if stype == 1:
            out['system_serial'] = _s(7)
            if slen >= 0x18:
                u = data[i + 8:i + 0x18]
                if u not in (b'\x00' * 16, b'\xff' * 16):
                    out['system_uuid'] = u.hex()
        elif stype == 2:
            out['board_serial'] = _s(7)
        elif stype == 127:
            break
        i = end + 2
    return out


def read_smbios_serials():
    """`parse_smbios_serials` a futó gép firmware-táblájából; hibánál üres mezők."""
    try:
        fn = ctypes.windll.kernel32.GetSystemFirmwareTable
        fn.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD, ctypes.c_void_p, ctypes.wintypes.DWORD]
        fn.restype = ctypes.wintypes.UINT
        size = fn(0x52534D42, 0, None, 0)   # 'RSMB'
        if not size:
            return parse_smbios_serials(b'')
        buf = ctypes.create_string_buffer(size)
        got = fn(0x52534D42, 0, buf, size)
        return parse_smbios_serials(buf.raw[:got])
    except Exception:
        return parse_smbios_serials(b'')


def platform_role():
    """A firmware által bejelentett géptípus (`PowerDeterminePlatformRoleEx`).

    1 = asztali, 2 = mobil (laptop), 3 = munkaállomás, 8 = tablet ("Slate"), 0 = nem
    meghatározott. Az ACPI FADT "Preferred PM Profile" mezőjéből jön, tehát a gép
    GYÁRTÓJA mondja meg, nem mi tippeljük. Hibánál None."""
    try:
        powrprof = ctypes.WinDLL('powrprof')
        fn = powrprof.PowerDeterminePlatformRoleEx
        fn.argtypes = [ctypes.c_ulong]
        fn.restype = ctypes.c_int
        return int(fn(2))  # POWER_PLATFORM_ROLE_V2
    except Exception:
        return None


def wait_pnp_idle(max_s=30, check_cancel=None, _wait=None, _sleep=None):
    """Megvárja, amíg a Windowsnak nincs függőben lévő eszköztelepítése (`pnputil /scan-devices`
    után a frissen felderített eszközök drivere még települhet).

    Visszatérés: 'idle' (a sor üres), 'busy' (`max_s` múlva is dolgozik), None (nem kérdezhető le -
    a hívó a régi, fix várakozással megy tovább).

    EGYETLEN "üres" válasz nem elég: a felderítés után a sor pár tizedmásodpercig még üres lehet, és
    egy busz-driver után új gyerek-eszközök jönnek. Ezért 2 mp után nézzük először, és két egymás
    utáni, 1 mp-re lévő üres válasz kell."""
    import logging
    import time
    sleep = _sleep or time.sleep
    if _wait is None:
        try:
            fn = ctypes.WinDLL('cfgmgr32').CMP_WaitNoPendingInstallEvents
            fn.argtypes, fn.restype = [ctypes.wintypes.DWORD], ctypes.wintypes.DWORD
        except (OSError, AttributeError) as e:
            logging.warning(f"[PNP-WAIT] Az eszköztelepítési sor nem kérdezhető le ({e}).")
            return None
        _wait = fn
    sleep(2)
    spent, clean = 2.0, 0
    while spent < max_s:
        if check_cancel and check_cancel():
            return 'busy'
        r = _wait(1000)
        if r == 0:                      # WAIT_OBJECT_0: nincs függő telepítés
            clean += 1
            if clean >= 2:
                logging.info(f"[PNP-WAIT] Az eszköztelepítési sor üres (~{spent:.0f} mp után).")
                return 'idle'
            sleep(1)
        elif r == 258:                  # WAIT_TIMEOUT: 1 mp alatt nem ürült ki
            clean = 0
        else:
            logging.warning(f"[PNP-WAIT] Az eszköztelepítési sor lekérdezése hibát adott (0x{r & 0xFFFFFFFF:X}).")
            return None
        spent += 1
    logging.warning(f"[PNP-WAIT] A Windows {max_s} mp után is telepít eszközt - a kör ezzel az állapottal megy tovább.")
    return 'busy'


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [('ACLineStatus', ctypes.c_ubyte), ('BatteryFlag', ctypes.c_ubyte),
                ('BatteryLifePercent', ctypes.c_ubyte), ('SystemStatusFlag', ctypes.c_ubyte),
                ('BatteryLifeTime', ctypes.wintypes.DWORD), ('BatteryFullLifeTime', ctypes.wintypes.DWORD)]


def on_battery():
    """True = a gép most akkumulátorról megy, False = hálózatról, None = nem tudjuk
    (`GetSystemPowerStatus`; a 255 a Windows „ismeretlen” értéke)."""
    st = _SYSTEM_POWER_STATUS()
    try:
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
            return None
    except Exception:
        return None
    return {0: True, 1: False}.get(st.ACLineStatus)


def system_uptime_seconds():
    """A rendszer bekapcsolása óta eltelt idő másodpercben (`GetTickCount64`), vagy None.
    Óraugrás-független: a lánc-idő mérése ezzel ellenőrzi a lábak közti falióra-rést."""
    try:
        fn = ctypes.windll.kernel32.GetTickCount64
        fn.restype = ctypes.c_ulonglong
        return fn() / 1000.0
    except Exception:
        return None


class _SYSTEMTIME(ctypes.Structure):
    _fields_ = [(n, ctypes.wintypes.WORD) for n in (
        'wYear', 'wMonth', 'wDayOfWeek', 'wDay', 'wHour', 'wMinute', 'wSecond', 'wMilliseconds')]


def set_system_time_utc(dt):
    """A rendszeróra beállítása UTC-ben (`SetSystemTime`, emelt jog kell; a jogosultságot
    a hívás maga kapcsolja be). 0, ha sikerült, különben a Win32 hibakód. Az időzónához
    nem nyúl. A verdikt a hívó visszaolvasása (clock_core.ensure_clock)."""
    st = _SYSTEMTIME(dt.year, dt.month, 0, dt.day, dt.hour, dt.minute, dt.second,
                     dt.microsecond // 1000)
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.SetSystemTime.argtypes = [ctypes.POINTER(_SYSTEMTIME)]
    k32.SetSystemTime.restype = ctypes.wintypes.BOOL
    if k32.SetSystemTime(ctypes.byref(st)):
        return 0
    return ctypes.get_last_error() or -1


def driver_store_folders(published_infs):
    """A publikált INF-ek (`oemNN.inf`) DriverStore-mappájának NEVE (kisbetűsen),
    `SetupGetInfDriverStoreLocationW`-vel - subprocess és admin nélkül.

    Miért kell (2026-09-28, terepi napló, Build 344): ugyanazzal az EREDETI INF-névvel
    (`amdgpio3.inf`) két csomag is lehet a gépen (itt a 2017-es 2.0.1.0 és a Win11-only
    3.0.5.0), azonos `.sys`-szel - a futó szolgáltatás útvonalából így csak a mappa
    HASH-es neve (`amdgpio3.inf_amd64_<hash>`) mondja meg, melyik csomagé. Enélkül a nem
    használt csomagot is "HASZNÁLATBAN"-nak írta a besorolás.

    Visszatérés: {published_kisbetűs: mappanév_kisbetűs}; ami nem oldható fel, kimarad."""
    out = {}
    try:
        setupapi = ctypes.WinDLL('setupapi')
        fn = setupapi.SetupGetInfDriverStoreLocationW
        fn.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_wchar_p,
                       ctypes.c_wchar_p, ctypes.wintypes.DWORD, ctypes.POINTER(ctypes.wintypes.DWORD)]
        fn.restype = ctypes.wintypes.BOOL
    except Exception:
        return out
    for pub in published_infs or []:
        pub_l = (pub or '').strip().lower()
        if not pub_l:
            continue
        buf = ctypes.create_unicode_buffer(1024)
        need = ctypes.wintypes.DWORD(0)
        try:
            if fn(pub_l, None, None, buf, 1024, ctypes.byref(need)) and buf.value:
                folder = buf.value.replace('/', '\\').rstrip('\\').split('\\')
                if len(folder) >= 2:
                    out[pub_l] = folder[-2].lower()
        except Exception:
            continue
    return out


# ============================================================================
# Lemezek, partíciók, kötetek (2026-12-28) - az offline boot-javításhoz (app/bcd_core.py)
# ============================================================================
# MIÉRT NEM DISKPART: a kimenete szövegértelmezést kívánna, és a Windows nyelvétől függ. Ezek a
# lekérdezések nyelvfüggetlenek, és a lemezt 0 hozzáféréssel nyitják (csak olvasnak, admin nélkül
# is mennek; élőben mérve 2026-12-28, GPT-s NVMe + MBR-es pendrive).
_IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x00560000
_IOCTL_DISK_GET_DRIVE_LAYOUT_EX = 0x00070050
GPT_TYPE_EFI_SYSTEM = 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b'
DRIVE_FIXED = 3


def _k32_volumes():
    """A kötet-függvények típusozott kernel32-je (saját példány: az `argtypes` nem hat másra)."""
    w = ctypes.wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateFileW.restype = w.HANDLE
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    k.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID, w.DWORD,
                                  ctypes.POINTER(w.DWORD), w.LPVOID]
    k.CloseHandle.argtypes = [w.HANDLE]
    k.FindFirstVolumeW.restype = w.HANDLE
    k.FindFirstVolumeW.argtypes = [w.LPWSTR, w.DWORD]
    k.FindNextVolumeW.argtypes = [w.HANDLE, w.LPWSTR, w.DWORD]
    k.FindVolumeClose.argtypes = [w.HANDLE]
    k.GetVolumePathNamesForVolumeNameW.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD, ctypes.POINTER(w.DWORD)]
    k.GetDriveTypeW.argtypes = [w.LPCWSTR]
    k.SetVolumeMountPointW.argtypes = [w.LPCWSTR, w.LPCWSTR]
    k.DeleteVolumeMountPointW.argtypes = [w.LPCWSTR]
    return k


def _ioctl_read(k, path, code, size=65536):
    """Egy csak olvasó lekérdezés nyers válasza. Hiba: OSError."""
    invalid = ctypes.wintypes.HANDLE(-1).value
    h = k.CreateFileW(path, 0, 3, None, 3, 0, None)     # 0 hozzáférés, megosztott, OPEN_EXISTING
    if h == invalid:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf = ctypes.create_string_buffer(size)
        got = ctypes.wintypes.DWORD()
        if not k.DeviceIoControl(h, code, None, 0, buf, size, ctypes.byref(got), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return buf.raw[:got.value]
    finally:
        k.CloseHandle(h)


def parse_drive_layout(raw):
    """A DRIVE_LAYOUT_INFORMATION_EX nyers bájtjaiból: {'style': 'GPT'|'MBR'|'RAW', 'partitions':
    [{'number', 'offset', 'length', 'efi', 'active'}]}. Az üres MBR-rekeszek kimaradnak."""
    import struct
    import uuid
    style, count = struct.unpack_from('<II', raw)
    out = {'style': {0: 'MBR', 1: 'GPT'}.get(style, 'RAW'), 'partitions': []}
    for i in range(count):
        o = 48 + i * 144
        if o + 144 > len(raw):
            break
        _st, offset, length, number = struct.unpack_from('<I4xqqI', raw, o)
        p = {'number': number, 'offset': offset, 'length': length, 'efi': False, 'active': False}
        if style == 1:
            p['efi'] = str(uuid.UUID(bytes_le=raw[o + 32:o + 48])) == GPT_TYPE_EFI_SYSTEM
        elif style == 0:
            if not number or not raw[o + 32]:        # üres rekesz, illetve a kiterjesztett partíció kerete
                continue
            p['active'] = bool(raw[o + 33])
            p['efi'] = raw[o + 32] == 0xEF
        out['partitions'].append(p)
    return out


def disk_layout(disk):
    """Egy fizikai lemez partíciós táblája (`parse_drive_layout`). Hiba: OSError."""
    return parse_drive_layout(_ioctl_read(_k32_volumes(), f'\\\\.\\PhysicalDrive{int(disk)}',
                                          _IOCTL_DISK_GET_DRIVE_LAYOUT_EX))


def list_volumes():
    """A gép kötetei, betűjel nélküliek is (EFI-partíció): [{'path': '\\\\?\\Volume{…}\\', 'mounts':
    ['C:\\'], 'disk', 'offset', 'length', 'fixed'}]. Amelyik kötet nem egyetlen lemezen van, vagy nem
    kérdezhető le (üres kártyaolvasó, CD), annak a `disk`-je None. Hiba: OSError."""
    import struct
    k = _k32_volumes()
    invalid = ctypes.wintypes.HANDLE(-1).value
    name = ctypes.create_unicode_buffer(260)
    h = k.FindFirstVolumeW(name, 260)
    if h == invalid:
        raise ctypes.WinError(ctypes.get_last_error())
    out = []
    try:
        while True:
            vol = name.value
            buf = ctypes.create_unicode_buffer(2048)
            got = ctypes.wintypes.DWORD()
            mounts = []
            if k.GetVolumePathNamesForVolumeNameW(vol, buf, 2048, ctypes.byref(got)):
                mounts = [m for m in buf[:got.value].split('\0') if m]
            v = {'path': vol, 'mounts': mounts, 'disk': None, 'offset': None, 'length': None,
                 'fixed': k.GetDriveTypeW(vol) == DRIVE_FIXED}
            try:
                raw = _ioctl_read(k, vol.rstrip('\\'), _IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS)
                count, disk, offset, length = struct.unpack_from('<I4xI4xqq', raw)
                if count == 1:
                    v.update(disk=disk, offset=offset, length=length)
            except OSError as e:
                logging.debug(f"[DISK] {vol} helye nem kérdezhető le: {e}")
            out.append(v)
            if not k.FindNextVolumeW(h, name, 260):
                break
    finally:
        k.FindVolumeClose(h)
    return out


def mount_volume(volume_path, root):
    """Egy kötet ideiglenes betűjele (`S:\\`). True = a Windows elfogadta; a hívó visszaolvas."""
    k = _k32_volumes()
    if k.SetVolumeMountPointW(root, volume_path):
        return True
    logging.warning(f"[DISK] {volume_path} nem kapott {root} betűjelet: "
                    f"{ctypes.WinError(ctypes.get_last_error())}")
    return False


def unmount_volume(root):
    """A `mount_volume`-mal (vagy diskparttal) adott betűjel levétele. True = sikerült."""
    k = _k32_volumes()
    if k.DeleteVolumeMountPointW(root):
        return True
    logging.warning(f"[DISK] A(z) {root} betűjel nem vehető le: {ctypes.WinError(ctypes.get_last_error())}")
    return False
