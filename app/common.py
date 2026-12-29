"""Közös alapok: WebView2 ellenőrzés, admin-check, útvonal-helperek, PowerShell-quote,
app-adatmappa, webview-állapot eventek, BUILD_NUMBER hordozó és a hívás-logolás."""

# === AUTO-IMPORTS ===
import ctypes
import ctypes.wintypes
import os
import subprocess
import sys
import threading
import time
import logging
import winreg
# === /AUTO-IMPORTS ===


# A BUILD_NUMBER "hordozója": az igazi értéket a driver_tool.py állítja be induláskor
# (common.BUILD_NUMBER = BUILD_NUMBER). A literál AZÉRT marad a driver_tool.py-ban, mert
# a kint lévő (régi) exe-k auto-updatere a GitHubról letöltött driver_tool.py-ból
# regexeli a ^BUILD_NUMBER\s*=\s*(\d+) sort - ha onnan kikerülne, minden régi
# felhasználó örökre a saját buildjén ragadna!
BUILD_NUMBER = 0

# A repo gyökere (app/ szülője) - forrásból futtatva ez a driver_tool.py mappája.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _app_exe_path():
    """A program futtatható fájljának teljes útvonala: fagyasztva (PyInstaller exe) a
    sys.executable, forrásból futtatva a repo-gyökér driver_tool.py. Szétbontás előtt ez
    az `os.path.abspath(__file__)` kifejezés volt - az a csomagolt app/ almodulra mutatna,
    ami pl. az AutoFix ütemezett-feladat útvonalát rontaná el forrásból futtatva."""
    if getattr(sys, 'frozen', False):
        return sys.executable
    return os.path.join(_PROJECT_ROOT, 'driver_tool.py')


try:
    import webview
except ImportError:
    print("HIBA: pywebview nem található! Telepítsd: pip install pywebview")
    sys.exit(1)

# pywebview 6.x deprecation compat
try:
    _FOLDER_DIALOG = webview.FileDialog.FOLDER
    _OPEN_DIALOG = webview.FileDialog.OPEN
except AttributeError:
    _FOLDER_DIALOG = webview.FOLDER_DIALOG
    _OPEN_DIALOG = webview.OPEN_DIALOG

# WebView2 init state (watchdog)
_webview_ready = threading.Event()
_webview_error = threading.Event()

# WebView2 minimum verzió ellenőrzés (ICoreWebView2Environment10 interface min v109 kell)
MIN_WEBVIEW2_MAJOR = 109

def check_webview2_runtime():
    """
    Ellenőrzi, hogy a WebView2 Runtime telepítve van-e és megfelelő verzió-e.
    Visszatérési értékek:
        (True, verzió_string) - OK
        (False, hibaüzenet) - Hiba
    """
    version = None
    
    # 1. Önálló WebView2 Runtime telepítések (EdgeUpdate registry)
    edgeupdate_paths = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
    ]
    for hive, path in edgeupdate_paths:
        try:
            with winreg.OpenKey(hive, path) as key:
                version, _ = winreg.QueryValueEx(key, "pv")
                if version and version != "0.0.0.0":
                    break
        except (FileNotFoundError, OSError):
            continue
    
    # 2. Edge beépített WebView2 (Windows 11 / Edge-be integrált)
    if not version:
        edge_webview_paths = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeWebView\BLBeacon"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeWebView\BLBeacon"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeWebView\BLBeacon"),
        ]
        for hive, path in edge_webview_paths:
            try:
                with winreg.OpenKey(hive, path) as key:
                    version, _ = winreg.QueryValueEx(key, "version")
                    if version:
                        break
            except (FileNotFoundError, OSError):
                continue
    
    # 3. Edge böngésző verzió (fallback - ha WebView2 nincs külön regisztrálva)
    if not version:
        edge_paths = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Edge\BLBeacon"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Edge\BLBeacon"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Edge\BLBeacon"),
        ]
        for hive, path in edge_paths:
            try:
                with winreg.OpenKey(hive, path) as key:
                    version, _ = winreg.QueryValueEx(key, "version")
                    if version:
                        break
            except (FileNotFoundError, OSError):
                continue
    
    # 4. Utolsó esély: GetAvailableCoreWebView2BrowserVersionString (ha van WebView2Loader.dll)
    if not version:
        try:
            wv2_loader = ctypes.windll.LoadLibrary("WebView2Loader.dll")
            buf = ctypes.create_unicode_buffer(256)
            hr = wv2_loader.GetAvailableCoreWebView2BrowserVersionString(None, ctypes.byref(buf))
            if hr == 0 and buf.value:
                version = buf.value
        except Exception as e:
            logging.debug(e)
    
    if not version:
        return (False, "WebView2 Runtime nem található!\n\n"
                       "A program működéséhez telepíteni kell:\n"
                       "https://go.microsoft.com/fwlink/p/?LinkId=2124703\n\n"
                       "(Evergreen Bootstrapper)")
    
    # Verzió parsing: pl. "109.0.1518.61" -> 109
    try:
        major = int(version.split('.')[0])
    except (ValueError, IndexError):
        major = 0
    
    if major < MIN_WEBVIEW2_MAJOR:
        return (False, f"WebView2 Runtime túl régi! (v{version})\n\n"
                       f"Minimum v{MIN_WEBVIEW2_MAJOR}.x szükséges.\n\n"
                       "Frissítsd itt:\n"
                       "https://go.microsoft.com/fwlink/p/?LinkId=2124703")
    
    return (True, version)


# A bejelentkezéskor induló ütemezett feladatok kapcsolói (fix-lánc lábai, WU-befejezés).
LOGON_LAUNCH_FLAGS = ('--resume-autofix', '--resume-step1', '--resume-clockfix', '--wu-finish')
GUI_RETRY_FLAG = '--gui-retry'
GUI_RETRY_DELAY = 20   # mp; terepen a 35 mp-cel későbbi kézi indítás már hibátlan volt


def logon_gui_retry_args(argv):
    """Ha egy bejelentkezéskori indítás felülete nem jött fel: az újrapróbálás argumentumai
    (egyszer, `--gui-retry`-vel jelölve), különben None (kézi indítás, vagy már a második
    próba -> CLI-tartalék). Terep 2026-11-23 (Lenovo T14, Build 419): a `--wu-finish`
    indítás felülete 2 mp alatt, hibaüzenet nélkül bezárult; a 35 mp-cel későbbi kézi
    indítás hibátlan volt. Az ok NEM ismert."""
    if GUI_RETRY_FLAG in argv or not any(f in argv for f in LOGON_LAUNCH_FLAGS):
        return None
    return list(argv) + [GUI_RETRY_FLAG]


# Ennyi mp-en belül bezáruló bejelentkezéskori ablak, amiben munka sem indult = nem a
# technikus zárta be (a fix lábain senki nem ül a gép előtt).
GUI_QUICK_CLOSE = 60


def logon_quick_close(argv, seconds_open, task_busy):
    """Igaz, ha egy bejelentkezéskori indítás (fix-láb / WU-befejezés) ablaka a felület
    feljötte után gyorsan, munka nélkül zárult be - ezt ugyanúgy kell kezelni, mint ha a
    felület fel sem jött volna (újrapróbálás, utána CLI). Terep 2026-12-16 (a fejlesztő
    B450M-je, Build 462, `--resume-step1`): a DOM kész után 1 mp-cel az ablak dump és
    Windows-hiba nélkül bezárult, a program kilépett, a lánc a következő bejelentkezésig
    állt. Az ok NEM ismert (ugyanaz a tünet, mint 2026-11-23-án a Lenovo T14-en)."""
    return (any(f in argv for f in LOGON_LAUNCH_FLAGS) and not task_busy
            and seconds_open < GUI_QUICK_CLOSE)


class TolerantConsoleWriter:
    """A konzol kimenete (sys.stdout/stderr), amibe írni SOSEM dob kivételt.

    Terep 2026-11-23 (Lenovo T14, Build 419): a WU-befejező feladat bejelentkezéskori
    indításánál a felület nem jött fel, a CLI-tartalék első nem-ASCII sora
    (`⚠️  GUI nem elérhető…`) `PermissionError: [WinError 31]`-gyel bukott, és a kezeletlen
    kivétel a programot is vitte (PyInstaller hibaablak). Helyben (Win10 19045, raszteres
    betűvel is) nem jött elő, az ok NEM ismert. Ezért: egy bukott írás ASCII-ra cserélve
    újra; ha az is bukik, a sor elvész (egyszer naplózva), a program fut tovább.
    Nem pufferel: egy bukott írás így nem ragad bent egy pufferben."""

    encoding = 'utf-8'
    errors = 'replace'

    def __init__(self, raw):
        self._raw = raw
        self._ascii = False
        self._dead = False

    def _put(self, data):
        while data:
            n = self._raw.write(data)
            if not n:
                return
            data = data[n:]

    def write(self, s):
        # A jelzőt a naplózás ELŐTT állítjuk: egy konzolra is író naplókezelő különben
        # ugyanide hívna vissza, végtelen rekurzióban.
        if self._dead:
            return len(s)
        try:
            self._put(s.encode('ascii' if self._ascii else 'utf-8', 'replace'))
        except OSError as e:
            if not self._ascii:
                self._ascii = True
                logging.warning(f"[CONSOLE] A konzol nem fogadta a kiírást ({e}) - innentől ékezet nélkül (ASCII).")
                return self.write(s)
            self._dead = True
            logging.error(f"[CONSOLE] A konzolra írás ASCII-val is bukik ({e}) - a kiírás elvész, a program fut tovább.")
        return len(s)

    def flush(self):
        pass

    def writable(self):
        return True

    def isatty(self):
        try:
            return self._raw.isatty()
        except (OSError, ValueError):
            return False

    def fileno(self):
        return self._raw.fileno()


def ensure_console():
    """Konzolablak biztosítása, és a sys.stdout/stderr/stdin ráirányítása.

    MIÉRT NEM ELÉG EGY sima print(): a program windowed (konzol nélküli) exe-ként épül
    (DriverVarazslo.spec: console=False), és PyInstaller alatt ilyenkor a `sys.stdout`
    ÉRTÉKE None - egy print() nem csak láthatatlan, hanem AttributeError-t dob. Ezért
    minden konzolra író ág (CLI-fallback, WebView2-telepítés folyamatjelzése) ezen a
    függvényen keresztül megy.

    Ha a konzol semmiképp nem nyitható (pl. szolgáltatás-környezet), a kimenetet a
    null-eszközre kötjük: a program ettől még fusson tovább - egy hiányzó folyamatjelző
    soha nem érhet annyit, mint maga a művelet.

    Visszatérés: True, ha van valódi (látható) konzol."""
    try:
        if not ctypes.windll.kernel32.GetConsoleWindow():
            ctypes.windll.kernel32.AllocConsole()
        if ctypes.windll.kernel32.GetConsoleWindow():
            # A HÁROM STREAMET MINDIG ÚJRAKÖTJÜK, nem csak ha None vagy zárt (2026-08-31).
            # A régi feltétel (`stream is None or closed`) azon bukott meg, hogy a
            # PyInstaller windowed bootloadere NEM mindig None-t ad: adhat egy nyitott, de
            # SEHOVA nem vezető objektumot is. Olyankor az újrakötés kimaradt, a program
            # vidáman "írt" - és a frissen nyitott konzolablak ÜRESEN, feketén állt (pont
            # ez volt a terepi tünet: a CLI elindult, a napló szerint futott, a képernyőn
            # semmi). A kötés önmagában olcsó és idempotens, tehát nincs értelme feltételhez
            # kötni; egy nem látszó kimenet mindig rosszabb, mint egy felesleges open().
            #
            # UTF-8 KÓDOLÁSSAL: az alapértelmezett locale a magyar Windowson cp852, amin a
            # keretrajzoló karakterek nincsenek meg. `errors='replace'`, hogy egy hiányzó
            # jel se dobhasson kivételt a kiírás közben.
            # A kimenet hibatűrő írón megy (TolerantConsoleWriter, terep 2026-11-23).
            for name, attr in (('CONIN$', 'stdin'), ('CONOUT$', 'stdout'), ('CONOUT$', 'stderr')):
                try:
                    if attr == 'stdin':
                        setattr(sys, attr, open(name, 'r', buffering=1, encoding='utf-8', errors='replace'))
                    else:
                        setattr(sys, attr, TolerantConsoleWriter(open(name, 'wb', buffering=0)))
                except OSError as e:
                    logging.debug(f"[CONSOLE] A(z) {attr} nem nyitható ({name}): {e}")
            # A konzol kódlapját is UTF-8-ra állítjuk (65001), különben a fenti utf-8
            # kódolású írás bájtjait a konzol cp852-ként rajzolná ki - ékezet-szemetet adva.
            try:
                ctypes.windll.kernel32.SetConsoleOutputCP(65001)
                ctypes.windll.kernel32.SetConsoleCP(65001)
            except Exception as e:
                logging.debug(f"[CONSOLE] A kódlap átállítása nem sikerült: {e}")
            return True
    except Exception as e:
        logging.debug(f"[CONSOLE] Konzol nyitása sikertelen: {e}")
    # Végső védőháló: legyen MIBE írni, különben a hívó print()-jei kivételt dobnának.
    for attr in ('stdout', 'stderr'):
        if getattr(sys, attr, None) is None:
            try:
                setattr(sys, attr, open(os.devnull, 'w'))
            except OSError:
                pass
    return False


# ============================================================================
# RÉGI WINDOWS (7/8/8.1) TÁMOGATÁS: .NET-ellenőrzés és induláskori diagnosztika
# ============================================================================
# A pywebview Windows-os GUI-ja pythonnet-en (clr) keresztül .NET Framework-öt tölt be.
# A pythonnet 3.x MINIMUM .NET Framework 4.7.2-t igényel - a Windows 8.1 viszont alapból
# 4.5.1-et hoz, a Windows 7 SP1 pedig 3.5.1-et. Ha hiányzik, a betöltés NEM Python-kivétel:
# a folyamat NATÍVAN esik szét, mielőtt bármilyen except ág lefutna. Terepen pontosan így
# nézett ki (2026-08-13, Win 8.1, Build 269): a napló utolsó sora
#     [MAIN] webview.start() hívása...
# és utána SEMMI - se traceback, se pywebview-hibaüzenet, se ablak, háromszor egymás után.
# Ezért ezt ELŐRE kell ellenőrizni: egy működő CLI + érthető üzenet mérhetetlenül többet ér,
# mint egy néma, nyom nélkül eltűnő program.
#
# A Release-számok a Microsoft hivatalos táblázatából valók (HKLM\...\NDP\v4\Full\Release).
DOTNET_RELEASE_MIN = 461808  # 4.7.2 - a pythonnet 3.x alsó határa
DOTNET_RELEASE_NAMES = (
    (533320, '4.8.1'), (528040, '4.8'), (461808, '4.7.2'), (461308, '4.7.1'),
    (460798, '4.7'), (394802, '4.6.2'), (394254, '4.6.1'), (393295, '4.6'),
    (379893, '4.5.2'), (378675, '4.5.1'), (378389, '4.5'),
)


def file_version(path):
    """Egy fájl (DLL/EXE) verziója 'a.b.c.d' alakban, vagy None, ha nincs/nem olvasható.

    Szándékosan ctypes-szal, nem PowerShell-hívással: ez induláskor fut, és egy
    subprocess ott fél-egy másodpercet vinne el minden indulásból.

    A VS_FIXEDFILEINFO struktúrát nem definiáljuk külön (app/win32.py), mert csak két
    mezőjére van szükség, és azok fix eltolásban vannak a struktúra elején:
    dwSignature(0), dwStrucVersion(4), dwFileVersionMS(8), dwFileVersionLS(12)."""
    import struct as _struct
    try:
        if not path or not os.path.exists(path):
            return None
        size = ctypes.windll.version.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ctypes.windll.version.GetFileVersionInfoW(path, 0, size, buf):
            return None
        ptr = ctypes.c_void_p()
        length = ctypes.c_uint()
        if not ctypes.windll.version.VerQueryValueW(buf, '\\', ctypes.byref(ptr), ctypes.byref(length)):
            return None
        if length.value < 16:
            return None
        data = ctypes.string_at(ptr, length.value)
        ms, ls = _struct.unpack_from('<II', data, 8)
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception as e:
        logging.debug(f"[DIAG] Fájlverzió nem olvasható ({path}): {e}")
        return None


def check_dotnet_framework():
    """A telepített .NET Framework 4.x állapota.

    Visszatérés: (elég_új_e, release_szám_vagy_None, ember-olvasható_verzió).
    Hiányzó kulcs esetén (Win7/8 alapállapot, ahol csak 3.5 van) (False, None, 'nincs 4.x')."""
    release = None
    for view in (winreg.KEY_WOW64_64KEY, 0):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full",
                                0, winreg.KEY_READ | view) as key:
                release, _ = winreg.QueryValueEx(key, "Release")
                if release:
                    break
        except (FileNotFoundError, OSError):
            continue
    if not release:
        return (False, None, 'nincs 4.x')
    name = next((n for r, n in DOTNET_RELEASE_NAMES if release >= r), f'ismeretlen ({release})')
    return (release >= DOTNET_RELEASE_MIN, release, name)


def windows_version():
    """A futó Windows (fő.al.build, ember-olvasható név). A build a döntő: a
    sys.getwindowsversion() a manifest miatt hazudhat a fő/alverzióban, a build nem.

    MIÉRT KELL: a naplóból eddig SEHOL nem derült ki, milyen Windowson futunk - egy
    Win7/8.1-es hibajelentésnél ez az első kérdés, és eddig csak találgatni lehetett."""
    try:
        v = sys.getwindowsversion()
        major, minor, build = v.major, v.minor, v.build
    except Exception:
        return (0, 0, 0, 'ismeretlen')
    names = {
        (6, 1): 'Windows 7', (6, 2): 'Windows 8', (6, 3): 'Windows 8.1',
    }
    if major == 10:
        name = 'Windows 11' if build >= 22000 else 'Windows 10'
    else:
        name = names.get((major, minor), f'Windows {major}.{minor}')
    return (major, minor, build, name)


def is_legacy_windows():
    """Igaz, ha a futó rendszer Windows 8.1 vagy régebbi (build < 10240). Ezeken a
    gépeken több olyan korlát van, amit a kódnak külön kezelnie kell (WebView2 max 109,
    pnputil régi szintaxisa, PowerShell 2.0-4.0)."""
    return windows_version()[2] < 10240


# MEGJEGYZÉS: az induláskori környezet-riport NEM itt van, hanem az app/prereq.py-ban
# (log_environment) - ott, ahol az előfeltételek felmérése és javítása is. Ez a modul csak
# a nyers ellenőrzőket adja (check_dotnet_framework, windows_version, file_version), hogy ne
# legyen két, majdnem azonos riport-implementáció - a duplikált logika, aminek az egyik
# példánya lemarad egy javításról, ennek a projektnek a legrégebbi visszatérő hibája.


# ============================================================================
# GUI-ÖSSZEOMLÁS ŐR: egy némán elszálló felület ne tudja HASZNÁLHATATLANNÁ tenni a programot
# ============================================================================
# A grafikus felület elindítása az egyetlen pont, ahol a program NATÍVAN össze tud omlani:
# a pywebview pythonnet-en át .NET-et tölt be, az pedig egy nem megfelelő környezetben
# (régi .NET, a runtime-nál újabb WebView2 SDK) nem kivételt dob, hanem megöli a folyamatot.
# Ilyenkor sem a sys.excepthook, sem a 60 mp-es webview-watchdog nem fut le - a felhasználó
# annyit lát, hogy "elindítom és nem történik semmi". Terepen bizonyított (2026-08-13,
# Win 8.1, Build 269): a napló utolsó sora háromszor egymás után a `webview.start() hívása...`.
#
# A megoldás nem az összeomlás megelőzése (azt nem tudjuk minden okra), hanem hogy CSAK
# EGYSZER fordulhasson elő: a kísérlet előtt jelzőfájlt írunk, sikeres indulásnál töröljük.
# Ha a következő induláskor a jelző még ott van, az előző kísérlet összeomlott -> egyből a
# (működő) CLI-be megyünk, érthető magyarázattal.
#
# A jelző a KÖRNYEZET ujjlenyomatát is tárolja (WebView2 + .NET verzió): ha a felhasználó
# telepít egy újabb .NET-et vagy WebView2-t, az ujjlenyomat megváltozik, és a program
# magától újra megpróbálja a felületet - különben egy megjavított gép is örökre CLI-ben
# ragadna. Kézi felülbírálás: --force-gui.
GUI_CRASH_MARKER_FILE = 'gui_indulas.json'


def _gui_marker_path():
    return os.path.join(_app_data_dir(), GUI_CRASH_MARKER_FILE)


def gui_env_signature(wv2_version=None, dotnet_release=None):
    """A GUI indulását meghatározó környezet ujjlenyomata (WebView2 + .NET verzió)."""
    return f"wv2={wv2_version or 'nincs'}|net={dotnet_release or 'nincs'}"


def gui_crash_check(signature):
    """Összeomlott-e az ELŐZŐ grafikus indítási kísérlet ugyanebben a környezetben?

    Visszatérés: (összeomlott_e, a_jelzőben_tárolt_ujjlenyomat_vagy_None)."""
    try:
        path = _gui_marker_path()
        if not os.path.exists(path):
            return (False, None)
        import json as _json
        with open(path, 'r', encoding='utf-8') as f:
            data = _json.load(f)
        stored = data.get('env')
        if stored != signature:
            logging.info(f"[GUI-ŐR] Van korábbi sikertelen indítás-jelző, de a környezet "
                         f"azóta megváltozott ({stored} -> {signature}) - újra megpróbáljuk a felületet.")
            return (False, stored)
        return (True, stored)
    except Exception as e:
        # Egy sérült/olvashatatlan jelző SOHA ne akadályozza a program indulását.
        logging.debug(f"[GUI-ŐR] A jelzőfájl nem olvasható: {e}")
        return (False, None)


def gui_attempt_begin(signature):
    """Jelzi, hogy MOST kezdődik egy grafikus indítási kísérlet. Ha a folyamat közben
    natívan elszáll, ez a fájl marad utána - ebből tudja a következő indulás, hogy nem
    szabad újra megpróbálni."""
    try:
        import json as _json
        with open(_gui_marker_path(), 'w', encoding='utf-8') as f:
            _json.dump({'env': signature, 'ts': time.strftime('%Y-%m-%d %H:%M:%S')}, f)
        logging.debug(f"[GUI-ŐR] Indítási kísérlet jelölve ({signature}).")
    except Exception as e:
        logging.debug(f"[GUI-ŐR] A jelzőfájl nem írható: {e}")


def gui_attempt_succeeded():
    """A felület elindult - a jelző törlése. A DOM elkészültekor hívjuk
    (app/gui/base.py: set_window), nem a program végén: az a pont bizonyítja, hogy a
    kockázatos natív szakasz (pythonnet + WebView2 betöltés) túl van."""
    try:
        path = _gui_marker_path()
        if os.path.exists(path):
            os.remove(path)
            logging.debug("[GUI-ŐR] A felület elindult - indítási jelző törölve.")
    except Exception as e:
        logging.debug(f"[GUI-ŐR] A jelzőfájl nem törölhető: {e}")


def gui_attempt_failed_cleanly(reason):
    """A felület NEM indult el, de a folyamat TÚLÉLTE (Python-kivétel / a watchdog
    bezárta) - a jelző törlése, mert az ŐR a NATÍV összeomlás ellen van.

    Miért (2026-09-28, terepi napló, Build 344): a WebView2 telepítése utáni első indulás
    egy elkapott kivétellel bukott (`Failed to resolve Python.Runtime.Loader.Initialize` -
    az `os.execv` öröklött `_MEI`-mappája miatt, lásd `relaunch_detached`). A jelző ott
    maradt, és a KÖVETKEZŐ két indítást az őr natív összeomlásnak vette: CLI-be kényszerítette
    a technikust, és azt írta ki, hogy "régi Windows, telepíts .NET 4.8-at" - egy Win10-en,
    amin már volt .NET 4.8. A technikus fel is rakta a 4.8.1-et, és a felület csak azért
    indult el, mert ettől megváltozott az ujjlenyomat. Ha a folyamat él, a hibát elkaptuk,
    a CLI-tartalék amúgy is lefut - a következő indulás próbálja újra a felületet."""
    try:
        path = _gui_marker_path()
        if os.path.exists(path):
            os.remove(path)
            logging.info(f"[GUI-ŐR] A felület nem indult el, de a folyamat túlélte ({reason}) - "
                         f"ez nem natív összeomlás, a jelző törölve: a következő indulás újra "
                         f"megpróbálja a felületet.")
    except Exception as e:
        logging.debug(f"[GUI-ŐR] A jelzőfájl nem törölhető: {e}")


# Suppress noisy PIL/Pillow debug logging
logging.getLogger('PIL').setLevel(logging.WARNING)
logging.getLogger('PIL.PngImagePlugin').setLevel(logging.WARNING)





def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:
        return False


def resource_path(relative_path):
    if getattr(sys, 'frozen', False):
        base_path = sys._MEIPASS
    else:
        base_path = _PROJECT_ROOT
    return os.path.join(base_path, relative_path)


def _ps_quote(value):
    """PowerShell egyszeres idézőjeles string escape: ' -> '' , hogy egy aposztrófot
    tartalmazó fájlútvonal (pl. C:\\Users\\O'Brien\\...) ne törje meg a generált parancsot."""
    return str(value).replace("'", "''")


# Egy ütemezett feladat állapota: '' = nincs ilyen, 'Disabled' = le van tiltva. A sima `State` a letiltott, de
# még FUTÓ feladatra 'Running'-ot ad (élőben mérve 2026-12-23: State=Running, Settings.Enabled=False), ezért
# a tiltás kérdésére az `Enabled` a válasz.
PS_TASK_STATE = ("function DvTaskState($t) { if (-not $t) { '' } elseif ($t.Settings.Enabled -eq $false) { 'Disabled' } "
                 "else { [string]$t.State } }")


def logon_task_ps(task_name, exec_path, args):
    """A bejelentkezéskor induló (emelt, interaktív) ütemezett feladat regisztrálása +
    visszaolvasása - a fix lánca (DriverVarazsloResume) és a WU-befejezés közös szkriptje.
    A -Settings KÖTELEZŐ (akkuról is induljon; indoklás: autofix._schedule_autofix_resume).
    A kimenet `ARGS=<a feladat argumentuma>` vagy `REGHIBA: …`."""
    return f'''
        $action = New-ScheduledTaskAction -Execute '{_ps_quote(exec_path)}' -Argument '{_ps_quote(args)}'
        $trigger = New-ScheduledTaskTrigger -AtLogOn
        $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero)
        try {{ Register-ScheduledTask -TaskName "{task_name}" -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force -ErrorAction Stop | Out-Null }}
        catch {{ Write-Output ('REGHIBA: ' + $_.Exception.Message); exit 1 }}
        $t = Get-ScheduledTask -TaskName "{task_name}" -ErrorAction SilentlyContinue
        if ($t) {{ Write-Output ('ARGS=' + $t.Actions[0].Arguments) }}
        '''


# ============================================================================
# PARANCS-FUTTATÁS KÖZÖS KONSTANSAI (mindkét _run + a hívók használják)
# ============================================================================

# 0xC0000142 = STATUS_DLL_INIT_FAILED. Nem "a parancs hibázott", hanem "a folyamat EL SEM
# INDULT": a Windows session/asztal olyan állapotba került (leállás alatt, kimerült desktop
# heap, szétesett PnP/session), hogy új processzt már nem lehet inicializálni. Terepen
# bizonyított (Build 218, Dell OptiPlex): egy beragadt tárolóvezérlő-driver törlése után
# ELSŐKÉNT két pnputil hívás 140+ mp-ig lógott, majd onnantól MINDEN pnputil azonnal ezzel
# a kóddal tért vissza - a törlő ciklus így 17 csomagot "törölt" 0,0 mp alatt, majd sikert
# jelentett és rebootolt. Aki ilyet lát, NE folytassa a műveletet: a további hívások
# garantáltan no-opok, és a néma hamis siker rosszabb, mint a látható hiba.
STATUS_DLL_INIT_FAILED = 0xC0000142

# A _run időtúllépéskor ezzel a (szintetikus, Windowsban elő nem forduló) kóddal tér
# vissza, hogy a hívó meg tudja különböztetni a valódi hibakódoktól.
CMD_TIMEOUT_RETURNCODE = -9001


class CommandResult:
    """subprocess.CompletedProcess-kompatibilis minimál eredmény (returncode/stdout/stderr).
    Akkor adjuk vissza, ha nincs valódi CompletedProcess: időtúllépés vagy indítási kivétel."""

    def __init__(self, returncode, stdout='', stderr=''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def spawn_failed(result):
    """Igaz, ha a parancs el sem indult (STATUS_DLL_INIT_FAILED) - lásd a konstans
    kommentjét. Ilyenkor a hívónak MEG KELL ÁLLNIA, nem továbbmennie a következő elemre."""
    return getattr(result, 'returncode', None) == STATUS_DLL_INIT_FAILED


# ============================================================================
# POWERSHELL KIMENET KÓDOLÁSA - MINDEN -Command HÍVÁS ELÉ BEKERÜL (mindkét _run)
# ============================================================================
# TEREPEN BIZONYÍTVA (2026-08-07, bolti nyomtatás): a PowerShell 5.1 az átirányított
# (pipe-ra kötött) stdout-ra az OEM kódlappal ír - magyar Windowson cp852 -, MI viszont
# a hívások jó részét `encoding='utf-8'`-cal olvassuk. Az ékezetes karakterek így
# U+FFFD-re cserélődnek MÉG A MEMÓRIÁBAN, nem csak a logban:
#     Get-Printer ...  ->  'Microstore Bolti Nyomtat�'
# és ezzel a névvel a SumatraPDF `-print-to` már nem talál nyomtatót -> 1-es kilépési
# kód, semmi nem nyomtatódik ki, miközben a program sikert jelentett. Ez NEM logmegjelenítési
# kérdés volt (a napló bájtszinten U+FFFD-t tartalmaz), és nem egyedi hiba: minden ékezetet
# visszaadó PowerShell-hívást érint (nyomtatónevek, eszköznevek, SSID, felhasználónév).
#
# MÉRÉS (fejlesztőgép, CREATE_NO_WINDOW + capture_output, mint az appban):
#     előtag nélkül:  b'Nyomtat\xa2'      (cp852)  -> utf-8 dekódolva 'Nyomtat�'
#     előtaggal:      b'Nyomtat\xc3\xb3' (utf-8)  -> helyesen 'Nyomtató'
# A konzol kódlapjától (65001 vagy 852) FÜGGETLENÜL működik, mert a .NET Console
# kódolását állítja, nem a konzolét.
#
# Miért itt, a _run-ban, és nem a ~66 hívási helyen: a projekt egyik visszatérő hibaosztálya
# épp az, hogy a duplikált logika egyik példánya lemarad (lásd a Build 192-es WU-ügyet).
# Egy helyen javítva minden mostani ÉS jövőbeli hívás rendben van.
#
# BOM NÉLKÜLI UTF8Encoding kell: a `[System.Text.Encoding]::UTF8` BOM-os változat, és egy
# beszivárgó BOM a kimenet elején minden .strip()-alapú parse-olást elrontana (pl. egy
# INF-név elején lévő láthatatlan karakter).
PS_UTF8_PREFIX = "[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding $false; "


def ps_force_utf8(cmd):
    """PowerShell `-Command` hívás esetén az elé illeszti a kimenet-kódolás beállítását,
    és jelzi, hogy a kimenetet utf-8-ként kell dekódolni.

    Visszatérés: (cmd, kell_utf8_dekódolás). A parancsot csak akkor módosítja, ha
    tényleg egy powershell `-Command <script>` hívásról van szó - `-File`-t, más
    programokat (dism/pnputil/reg: azok kimenetét szándékosan NEM piszkáljuk, lásd a
    CLAUDE.md vonatkozó szabályát) és string-parancsokat érintetlenül hagy."""
    if not isinstance(cmd, (list, tuple)) or len(cmd) < 2:
        return cmd, False
    exe = os.path.basename(str(cmd[0])).lower()
    if exe not in ('powershell', 'powershell.exe', 'pwsh', 'pwsh.exe'):
        return cmd, False
    try:
        idx = next(i for i, a in enumerate(cmd)
                   if isinstance(a, str) and a.lower() in ('-command', '/command'))
    except StopIteration:
        return cmd, False
    if idx + 1 >= len(cmd) or not isinstance(cmd[idx + 1], str):
        return cmd, False
    script = cmd[idx + 1]
    if 'outputencoding' in script[:400].lower():
        # A script maga már beállítja (pl. _WIFI_DETECT_PS, a riport WMI-lekérdezése) -
        # ilyenkor csak a dekódolást jelezzük vissza, duplán nem állítjuk be.
        return cmd, True
    new_cmd = list(cmd)
    new_cmd[idx + 1] = PS_UTF8_PREFIX + script
    return new_cmd, True


def _app_data_dir():
    """A DriverVarázsló saját adatmappája (debug log, HTML rendszer riportok) - a
    rendszerlemez gyökerében, NEM a program (exe) mellett. Így mindig ugyanott van (a
    felhasználó/szerviz megszokhatja, hova nézzen), függetlenül attól, honnan futtatják
    épp az exe-t (Asztal, letöltések mappa, USB stick, hálózati megosztás - utóbbi kettő
    akár írásvédett is lehet, ahova maga az exe mellé semmiképp nem tudna írni)."""
    sys_drive = os.environ.get('SystemDrive', 'C:') + '\\'
    path = os.path.join(sys_drive, 'DriverVarazslo')
    try:
        os.makedirs(path, exist_ok=True)
    except Exception as e:
        # Nem logolható megbízhatóan: ez a függvény adja magát a log-mappát is,
        # a logging ilyenkor még nincs feltétlenül beállítva - stderr-re írunk.
        try:
            print(f"[APP_DATA] Mappa létrehozási hiba ({path}): {e}", file=sys.stderr)
        except Exception:
            pass
    return path


# A PowerShell (schannel) letöltési fallbackot kiváltó hibaszövegek. MIND TLS/tanúsítvány
# jellegű: ilyenkor nem a hálózat rossz, hanem a PYTHON SSL-verme nem tud megegyezni a
# túloldallal, miközben a rendszer sajátja (schannel) igen. Bármi más hiba (404, DNS,
# időtúllépés) továbbra is azonnal száll - azon a PS sem segítene, csak lassítana.
#
# CERTIFICATE_VERIFY_FAILED: az eredeti eset - vadonatúj Windows hiányos gyökértár-ral.
#
# UNEXPECTED_EOF_WHILE_READING / EOF occurred: TEREPEN MÉRVE (2026-08-13, Windows 8.1,
# Build 266) a WebView2 bootstrapper letöltésén:
#     <urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of
#      protocol (_ssl.c:1081)>
# Ez az OpenSSL 3.x (Python 3.10+) szigorítása: az 1.1.1 még elnézte, ha a túloldal
# "piszkosan" (close_notify nélkül) bontott, a 3.x viszont hibának veszi. Pont a RÉGI
# gépek úton lévő eszközei (régi proxy/TLS-terminátor, régi middlebox) csinálják ezt,
# vagyis ez a Win7/8/8.1-es gépek tipikus letöltési hibája - miközben ugyanaz az URL a
# rendszer schannel-vermén (PowerShell) simán lejön.
#
# A többi tag a TLS-egyeztetés klasszikus bukásai (verzió/alert/handshake): ugyanaz az
# ok-osztály, ugyanaz a helyes válasz.
DOWNLOAD_PS_FALLBACK_ERRORS = (
    'CERTIFICATE_VERIFY_FAILED',
    'UNEXPECTED_EOF_WHILE_READING',
    'EOF occurred in violation of protocol',
    'WRONG_VERSION_NUMBER',
    'SSLV3_ALERT',
    'TLSV1_ALERT',
    'SSLV3_ALERT_HANDSHAKE_FAILURE',
    'handshake failure',
    'SSLError',
    'SSL:',
)


def _should_try_ps_download(err):
    """Igaz, ha a Python-oldali letöltés olyan TLS/tanúsítvány-hibába futott, amire a
    PowerShell (schannel) fallbacknek van esélye. Kis/nagybetű-független, mert a
    hibaszövegek forrása (OpenSSL, urllib, ssl) nem egységes."""
    text = str(err).lower()
    return any(marker.lower() in text for marker in DOWNLOAD_PS_FALLBACK_ERRORS)


def default_run(cmd, **kwargs):
    """Minimál parancsfuttató azoknak a hívásoknak, ahol nincs kéznél API-példány (és így
    annak `_run` metódusa sem): az auto-updater (app/update_core.py - modul-szintű
    függvények) és a belépési pont WebView2-telepítője.

    Ugyanaz a három lényegi beállítás, mint a két nagy `_run`-ban: rejtett ablak,
    elkapott kimenet, DEVNULL stdin. A parancsot és az eredményt naplózza (Rule 0 -
    minden subprocess hagyjon nyomot), és időtúllépésnél a megszokott
    CMD_TIMEOUT_RETURNCODE-os CommandResult-tal tér vissza, nem kivétellel.

    Létezésének oka: a letöltési fallback (download_with_cert_fallback) egy futtatót vár,
    az updater viszont modul-szintű függvényekből hívja - enélkül minden hívási helyre
    külön kis futtatót kellene írni, ami a projekt legrégebbi visszatérő hibája (a
    duplikált logika egyik példánya lemarad)."""
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    cmd_str = cmd if isinstance(cmd, str) else ' '.join(str(c) for c in cmd)
    logging.debug(f"[CMD] Futtatás (alap futtató): {cmd_str[:300]}")
    kwargs.setdefault('stdin', subprocess.DEVNULL)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, errors='replace',
                             startupinfo=si, creationflags=subprocess.CREATE_NO_WINDOW, **kwargs)
        logging.debug(f"[CMD] returncode={res.returncode}, stdout={(res.stdout or '').strip()[:500]!r}")
        if res.returncode != 0 and res.stderr:
            logging.warning(f"[CMD] stderr: {res.stderr[:1000]}")
        return res
    except subprocess.TimeoutExpired:
        logging.error(f"[CMD] IDŐTÚLLÉPÉS (limit={kwargs.get('timeout')}s): {cmd_str[:200]}")
        return CommandResult(CMD_TIMEOUT_RETURNCODE, '', 'IDŐTÚLLÉPÉS')


def fetch_text_with_cert_fallback(url, *, run_fn=None, timeout=30, ps_timeout=120,
                                  log_tag='FETCH', encoding='utf-8'):
    """Szöveges tartalom letöltése ugyanazzal a régi-Windows-barát letöltési lánccal,
    amit a fájl-letöltés használ (Python -> PowerShell: Invoke-WebRequest/WebClient/
    certutil). Ideiglenes fájlon keresztül megy, mert így NEM kell külön karbantartani
    egy második letöltő-implementációt - a projekt egyik állandó hibaforrása pont az,
    amikor két majdnem-azonos másolat közül csak az egyik kap javítást.

    Az auto-updater használja: annak a BUILD_NUMBER-ellenőrzése eddig csupasz
    urllib-hívás volt, tehát pontosan az a fajta TLS-hiba buktatta volna el egy régi
    gépen, ami 2026-08-13-án a WebView2 telepítőt is elbuktatta - és ezzel a régi gép
    soha nem értesült volna arról, hogy van újabb (épp a hibát javító) build."""
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix='dv_fetch_', suffix='.tmp')
    os.close(fd)
    try:
        download_with_cert_fallback(run_fn or default_run, url, tmp,
                                    timeout=timeout, ps_timeout=ps_timeout, log_tag=log_tag)
        with open(tmp, 'rb') as f:
            return f.read().decode(encoding, errors='replace')
    finally:
        try:
            os.remove(tmp)
        except OSError as e:
            logging.debug(f"[{log_tag}] Az ideiglenes fájl törlése nem sikerült ({tmp}): {e}")


def _ps_download_script(url, dest):
    """A PowerShell-oldali (schannel) letöltés scriptje. SZÁNDÉKOSAN a Windows 7 alap
    PowerShell 2.0-jáig lefelé kompatibilis (a 8 3.0-t, a 8.1 4.0-t hozza) - és pont a
    régi gépeken van a legnagyobb szükség erre az ágra.

    HÁROM LETÖLTŐ ÁG, ebben a sorrendben, mindegyik a MÉRT okból:

    1. `Invoke-WebRequest` (PowerShell 3.0+). A legjobb: rendes hibaüzenetek, HTTP-státusz.
       Windows 7-en (PS 2.0, WMF-frissítés nélkül) NINCS - ezért van a létezés-vizsgálat,
       enélkül "The term 'Invoke-WebRequest' is not recognized" lenne.

    2. `System.Net.WebClient` (.NET 2.0 óta létezik, tehát PS 2.0-n is meghívható).

    3. `certutil.exe -urlcache -split -f` - NATÍV, .NET-FÜGGETLEN. Ez nem elméleti
       biztonsági háló: MÉRVE (2026-08-13, `powershell -Version 2` motor alatt) a .NET-es
       ágak MINDEGYIKE elhasal ugyanazzal a hibával -
           'A konfigurációs rendszer inicializálása sikertelen volt'
       (a WebClient és a HttpWebRequest is, már a példányosításnál/hívásnál), miközben a
       certutil ugyanott hibátlanul lehozta a teljes 1 695 960 bájtos fájlt. A certutil
       Vista óta minden Windowson ott van, a rendszer schannel-vermét használja (tehát a
       tanúsítvány-ellenőrzés TELJES értékű marad), és nem érdekli a .NET konfigurációja.
       Megjegyzés a mérés olvasásához: a `-Version 2` motor a fejlesztőgépen a .NET 4-es
       hoszt konfigjával fut, ezért nem állítható biztosra, hogy egy VALÓDI Win7-en is
       bukna a WebClient - de a certutil-ág épp ezért van a lánc végén: nem kerül semmibe,
       ha nem kell, és megment, ha kell.

    Minden ág után MÉRET-ellenőrzés (nem csak Test-Path): egy megszakadt letöltés
    0 bájtos fájlt hagy maga után, amit a következő ág "kész"-nek látna, a hívó pedig
    sikeres letöltésnek - ez pontosan az a néma hamis siker, amit a projekt mindenhol
    kerül. A csonkot ezért minden bukott ág után töröljük.

    A TLS 1.2 (3072) bekapcsolása try/catch-ben van: a .NET 4.x ezeken a rendszereken
    alapból TLS 1.0-t ajánl, amit a github.com és a Microsoft CDN-jei is elutasítanak -
    enélkül az egész fallback értelmetlen lenne. A try azért kell, mert ha a gépen csak
    .NET 4.0 van, az enum-érték ismeretlen, és a kivétel enélkül megölné a letöltést
    AZELŐTT, hogy egyáltalán megpróbálta volna.

    Explicit exit kód a végén: a `powershell -Command` egy nem-terminating hiba után is
    0-val tér vissza, vagyis a hívó "sikeresnek" látná a semmit (ugyanaz a hibaosztály,
    mint a Sumatra-nyomtatás esete)."""
    u, d = _ps_quote(url), _ps_quote(dest)
    return (
        "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
        "try { [Net.ServicePointManager]::SecurityProtocol = "
        "[Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch { }; "
        f"$u='{u}'; $d='{d}'; $err=''; "
        # Egy ág akkor sikeres, ha a fájl LÉTEZIK ÉS NEM ÜRES. A csonkot töröljük, hogy a
        # következő ág tiszta lappal induljon (és hogy a hívó Python-oldali méret-
        # ellenőrzése se egy fél fájlt lásson).
        "function Test-Dl { if ((Test-Path $d) -and ((Get-Item $d).Length -gt 0)) { return $true }; "
        "  if (Test-Path $d) { Remove-Item $d -Force -ErrorAction SilentlyContinue }; return $false }; "
        # 1) Invoke-WebRequest (PS 3.0+)
        "if (Get-Command Invoke-WebRequest -ErrorAction SilentlyContinue) { "
        "  try { Invoke-WebRequest -Uri $u -OutFile $d -UseBasicParsing } "
        "  catch { $err = 'IWR: ' + $_.Exception.Message } "
        "}; "
        # 2) .NET WebClient (PS 2.0-n is)
        "if (-not (Test-Dl)) { "
        "  try { $wc = New-Object System.Net.WebClient; "
        "        $wc.Headers.Add('User-Agent','Mozilla/5.0'); "
        "        $wc.DownloadFile($u, $d) } "
        "  catch { $err = $err + ' | WebClient: ' + $_.Exception.Message } "
        "}; "
        # 3) certutil (natív) - a natív parancs stderr-je Stop mellett terminating hibát
        #    dobna, ezért erre az egy hívásra Continue-ra váltunk.
        "if (-not (Test-Dl)) { "
        "  $ErrorActionPreference='Continue'; "
        "  try { $null = & certutil.exe -urlcache -split -f $u $d 2>&1 } "
        "  catch { $err = $err + ' | certutil: ' + $_.Exception.Message }; "
        "  $ErrorActionPreference='Stop' "
        "}; "
        "if (Test-Dl) { Write-Output ('OK meret=' + (Get-Item $d).Length); exit 0 } "
        "else { Write-Output ('HIBA:' + $err); exit 1 }"
    )


# Ennyi időnként nézzük meg a PowerShell-ágon, mekkora már a letöltött fájl.
DL_WATCH_SECS = 0.5


def _run_with_size_watch(run_fn, cmd, dest, progress_cb, **kwargs):
    """Egy fájlt letöltő külső parancs futtatása úgy, hogy közben a célfájl növekedő mérete a
    `progress_cb(bájt, None)`-ba megy (az összes méret itt nem ismert). Mérve (2026-12-23): az
    Invoke-WebRequest folyamatosan ír a lemezre."""
    import threading
    stop = threading.Event()

    def watch():
        last = 0
        while not stop.wait(DL_WATCH_SECS):
            try:
                size = os.path.getsize(dest)
            except OSError:
                continue          # még nem hozta létre a fájlt
            if size != last:
                last = size
                try:
                    progress_cb(size, None)
                except Exception as e:
                    logging.debug(f"[DOWNLOAD] progress_cb hiba (figyelmen kívül hagyva): {e}")
    t = threading.Thread(target=watch, daemon=True, name='dl-watch')
    t.start()
    try:
        return run_fn(cmd, **kwargs)
    finally:
        stop.set()
        t.join(5)


class DownloadCancelled(Exception):
    """A felhasználó megszakította a letöltést: a folyamatjelző dobja, és ez az egyetlen kivétele, ami átmegy."""


def download_with_cert_fallback(run_fn, url, dest, *, timeout=60, ps_timeout=120,
                                log_tag='DOWNLOAD', error_msg=None, progress_cb=None):
    """HTTPS letöltés a friss-Windows tanúsítvány-fallbackkel - KÖZÖS példány (korábban
    4 másolatban élt: block.bat, BootFixer.cmd, stresstools.zip + a 2026-07-28-án
    kivett nicpack.zip).

    Vadonatúj Windows-telepítésen a gyökértanúsítvány-tár még hiányos: a Windows a
    gyökereket igény szerint tölti le, de ezt csak a schannel-alapú kliensek (böngésző,
    PowerShell, .NET) váltják ki - a Python OpenSSL-je nem, ezért nála
    CERTIFICATE_VERIFY_FAILED lesz. Tipikus tünet: a github.com (Sectigo/USERTrust
    gyökér) elhasal, miközben a raw.githubusercontent.com (DigiCert gyökér) működik.
    CSAK TLS/tanúsítvány-jellegű hibára esünk vissza PowerShell Invoke-WebRequest-re
    (schannel; a teljes listát lásd DOWNLOAD_PS_FALLBACK_ERRORS): a tanúsítvány-ellenőrzés
    ott is TELJES értékű (SEMMIT nem kapcsolunk ki!), és mellékhatásként a hiányzó gyökér
    bekerül a Windows tárba, így a gép későbbi Python-letöltései is meggyógyulnak. Ez a
    fallback NEM ellenőrzés-megkerülés, és tilos azzá alakítani (admin-jogon futtatott
    payloadokat töltünk le vele).

    RÉGI WINDOWS (7/8/8.1): a fallback ott duplán fontos. Egyrészt az OpenSSL 3.x
    szigorúbb, mint a rendszer schannel-je (lásd UNEXPECTED_EOF_WHILE_READING a
    konstansnál), másrészt a PS-ág explicit TLS 1.2-re kapcsol - a .NET 4.x ezeken a
    rendszereken alapból TLS 1.0-t ajánl, amit ma már szinte minden kiszolgáló elutasít.

    progress_cb: opcionális callback(letöltött_bájt, összes_bájt_vagy_None) - a Python-os
    letöltési ágon darabonként (256 KB) hívódik, hogy a hívó százalékos folyamatjelzőt
    mutathasson. A PowerShell-fallback ágon a célfájl növekedő mérete megy ki, összes méret
    nélkül (`_run_with_size_watch`, 2026-12-23). A callback kivételei nem szakítják meg a letöltést,
    kivéve a `DownloadCancelled`-et (Mégse, 2026-12-29): a félkész fájl törlődik. A PowerShell-ágat nem
    lehet félbehagyni, ott a letöltés végén áll meg a hívó.

    Visszaadja a dest-et; hibánál (vagy üres letöltött fájlnál) kivételt dob."""
    import urllib.request
    import urllib.error
    import ssl
    logging.info(f"[{log_tag}] Letöltés innen: {url}")
    ssl_ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
    try:
        with urllib.request.urlopen(req, context=ssl_ctx, timeout=timeout) as resp, open(dest, 'wb') as f:
            try:
                total = int(resp.headers.get('Content-Length') or 0) or None
            except (TypeError, ValueError):
                total = None
            done = 0
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress_cb is not None:
                    try:
                        progress_cb(done, total)
                    except DownloadCancelled:
                        raise
                    except Exception as cb_err:
                        logging.debug(f"[{log_tag}] progress_cb hiba (figyelmen kívül hagyva): {cb_err}")
        # CSONKA LETÖLTÉS (2026-10-12): a http.client egy bontott kapcsolatnál KIVÉTEL NÉLKÜL
        # adhat vissza rövid fájlt (terepen mérve a katalógusnál: 1,22 GB-ból 139 MB). Egy
        # csonka, de MZ-vel kezdődő és 1 MB-nál nagyobb exe az updater kapuján is átmenne.
        if total is not None and done != total:
            try:
                os.remove(dest)
            except OSError as rm_err:
                logging.debug(f"[{log_tag}] A csonka fájl törlése nem sikerült: {rm_err}")
            logging.error(f"[{log_tag}] CSONKA letöltés: {done} bájt jött a várt {total} helyett.")
            raise Exception(error_msg or f"A letöltés megszakadt ({done} / {total} bájt).")
    except DownloadCancelled:
        logging.info(f"[{log_tag}] Letöltés megszakítva {done} bájtnál.")
        try:
            os.remove(dest)
        except OSError as rm_err:
            logging.debug(f"[{log_tag}] A félkész fájl törlése nem sikerült: {rm_err}")
        raise
    except (urllib.error.URLError, ssl.SSLError) as dl_err:
        # ssl.SSLError is elkapva: az urlopen a legtöbb TLS-hibát URLError-ba csomagolja,
        # de nem mindet - és mindkettő OSError-leszármazott, tehát a szűk, konkrét
        # kivételpár olvashatóbb, mint egy csupasz `except OSError`.
        if not _should_try_ps_download(dl_err):
            raise
        logging.warning(f"[{log_tag}] Python SSL/TLS hiba ({dl_err}) - a Python OpenSSL-verme nem tudott megegyezni "
                        f"a kiszolgálóval (hiányos gyökértár VAGY régi Windows TLS-útvonala). Áttérés PowerShell "
                        f"(schannel) letöltésre, teljes tanúsítvány-ellenőrzéssel...")
        # Törzs: a részleges (megszakadt) fájl útban lenne a második próbának - a
        # stresstools.zip-nél terepen bizonyított, hogy a bennmaradt csonk pont azt a
        # lemezhelyet eszi meg, ami az újrapróbálkozáshoz kellene.
        try:
            if os.path.exists(dest):
                os.remove(dest)
        except OSError as rm_err:
            logging.debug(f"[{log_tag}] A félbemaradt fájl törlése nem sikerült: {rm_err}")
        ps_cmd = ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command',
                  _ps_download_script(url, dest)]
        result = (_run_with_size_watch(run_fn, ps_cmd, dest, progress_cb, timeout=ps_timeout)
                  if progress_cb else run_fn(ps_cmd, timeout=ps_timeout))
        if not result or result.returncode != 0 or not os.path.exists(dest):
            rc = getattr(result, 'returncode', None)
            err_txt = (getattr(result, 'stderr', '') or '')[:500]
            logging.error(f"[{log_tag}] A PowerShell (schannel) letöltés is elhasalt: returncode={rc}, stderr={err_txt!r}")
            raise Exception(error_msg or "A letöltés sikertelen (nincs internet, vagy a GitHub nem elérhető).")
        logging.info(f"[{log_tag}] PowerShell (schannel) letöltés sikeres.")
    if not os.path.exists(dest) or os.path.getsize(dest) == 0:
        raise Exception(error_msg or "A letöltött fájl üres vagy hiányzik.")
    logging.info(f"[{log_tag}] Letöltve: {dest}")
    return dest



# ============================================================================
# HÍVÁS-LOGOLÁS: minden API-metódus be/kimenete a debug logba
# ============================================================================
# Cél: a terepi hibakeresésnél a log önmagában elmondja, MI hívódott MILYEN
# paraméterekkel, MENNYI ideig futott és MI lett az eredménye (vagy a kivétel
# teljes traceback-je). A subprocess-szint ([CMD]) és a UI-események ([EMIT])
# eddig is logolva voltak - ez a réteg az API-metódus szintet fedi le.

# Ezeket NEM csomagoljuk: vagy saját, részletesebb logolásuk van (emit/_run/js_log),
# vagy olyan forró ciklusban hívódnak (billentyűnként/poll-onként), hogy a logot
# másodpercek alatt telepörgetnék és a rotáció épp a hasznos sorokat dobná ki.
_CALL_LOG_EXCLUDE = {
    'emit', '_run', 'js_log', '_check_cancel',
    '_run_stoppable',   # maga naplózza a parancsát és a kimenetét
    # a lánc-állapot nyers olvasása/írása: minden get/set hívja, a hibáit maga naplózza
    '_autofix_stats_read', '_autofix_stats_write',
    '_send_unicode_char', '_send_vk', '_window_title', '_find_child_by_text',
    '_find_window_for_pid', '_read_console_screen', '_normalize_ctrl_text',
    '_text_alternatives',
    # A konzol-olvasás két segédje (2026-12-24, terepi naplóból): 0,5-2 mp-enként 4 sor, egy
    # y-cruncher-lépésnél több ezer. A hibáikat maguk írják ki. A késői ablak keresője is 0,5 mp-enként fut.
    '_own_console_keeper_pid', '_reattach_own_console', '_press_late_popup',
    # Katalógus-sor pontozó: eszközönként MINDEN sorra (25-100 db) meghívódik, és
    # bejegyzésenként 2 sort írna (belépés + visszatérés). Terepen (Build 228) egyetlen
    # 2 eszközös katalógus-kör több SZÁZ sornyi zajt termelt, ami az 5 MB-os rotáló
    # logból kiszorítja a valódi előzményt - épp azt, amiből a hibát keressük. A
    # tényleges DÖNTÉS (mennyi sorból melyik nyert és miért) egyetlen összegző sorként
    # megy ki a _catalog_find_driver-ből, ami többet ér, mint a hívásonkénti nyers zaj.
    '_catalog_row_score',
    # A RAM TEST HCI-figyelő ciklusa (2026-11-09, terepi naplóból MÉRVE: ASRock B450M, Build 407,
    # egész éjszakás teszt): 2 mp-enként, példányonként hívódnak, 54 944 naplósorból 54 136
    # ezek [CALL]-párja volt - 5 MB kb. 2 óránként, a 9,5 órás teszt első 8,5 órája kiesett a
    # rotációból. Döntés egyikben sincs: az állapotot a hívó félpercenként kiírja
    # ("[RAMTEST] HCI állapot"), a bezárt felugró ablakot a _ramtest_hci_dismiss_popups maga.
    '_stress_user32', '_ramtest_ctrl_text', '_ramtest_dlg_item', '_ramtest_hci_dismiss_popups',

    # ------------------------------------------------------------------------------
    # ESZKÖZÖNKÉNT/CSOMAGONKÉNT hívott segédek (2026-09-07, terepi naplóból MÉRVE).
    #
    # Egy ASRock B450M lánc (Build 303, 24 perc 52 mp, 15 driver) 3,4 MB naplót írt, és
    # ennek a 73%-a ezeknek a függvényeknek a [CALL] belépés/visszatérés párja volt:
    #
    #     _rebind_pkg_ids          797 KB / 4011 sor  <- MINDÖSSZE 20 egyedi INF-re!
    #     _catalog_rows_cache      538 KB / 2236 sor
    #     _catalog_find_driver     440 KB / 1002 sor  <- a teljes driver-táblát vitte argumentumként
    #     _catalog_fetch_rows      260 KB / 1792 sor
    #     _catalog_detail_page     255 KB / 902 sor
    #     _catalog_supported_hwids 187 KB / 888 sor
    #
    # A kár nem elméleti: a napló A LÁNC KÖZBEN fordult át (21:17:15), a záró 2 perc
    # egymaga 1,34 MB-ot írt - vagyis egy következő futás után ennek a láncnak a
    # törlési fázisa már kiesne a rotációból, épp az a rész, amiből hibát keresünk.
    # Ez pontosan a Rule 0 ellen-szabálya: maximális INFORMÁCIÓ, nem maximális sor.
    #
    # MINDEGYIKNÉL ELLENŐRIZVE, hogy a DÖNTÉS a saját naplósoraiban megmarad:
    #   _rebind_pkg_ids, _staged_vendor_inf_for -> a kör kiírja a jelölteket, a névvel
    #       felsorolt kihagyottakat és a kiválasztottakat ([REBIND] sorok);
    #   _catalog_find_driver, _catalog_fetch_rows -> minden lekérdezés elé kimegy a
    #       "[CATALOG] Keresés: <eszköz> (<hwid>)" sor, a végén a "Döntés:" összegzés
    #       (Döntés-sor hiánya = nulla sor minden kulcsra - lásd CLAUDE.md 8. lépés);
    #   _catalog_rows_cache -> betöltéskor egy INFO sor, találatkor "Gyorsítótárból:";
    #   _catalog_detail_page, _catalog_supported_hwids -> a hívó NÉVSZERINT logolja
    #       minden letöltés előtt kizárt csomagot ("KIZÁRVA letöltés előtt");
    #   _autofix_stats_path -> állandó útvonal, nincs benne döntés.
    # Ha ezek bármelyikéből eltűnik a saját naplósor, ide is vissza kell nyúlni.
    '_rebind_pkg_ids', '_staged_vendor_inf_for',
    '_catalog_find_driver', '_catalog_fetch_rows', '_catalog_rows_cache',
    '_catalog_detail_page', '_catalog_supported_hwids', '_catalog_withdrawn',
    '_autofix_stats_path',

    # UGYANEZ A HIBA MÉGEGYSZER, EGY NAPPAL KÉSŐBB SZÜLETETT SEGÉDDEL (2026-09-21, mérve).
    #
    # A `_catalog_hwids_cache` a 2026-09-08-i `catalog_hwids.json` perzisztenciával jött,
    # vagyis EGY NAPPAL a fenti mérés után - és nem került rá a listára. Egy 7 perces
    # KÉZI szken (Build 322, HP EliteDesk) naplója:
    #
    #     napló összesen        670 KB / 3509 sor
    #     _catalog_hwids_cache  303 KB          <- a napló 45,2%-a, EGYETLEN segédtől
    #     627 hívás, ebből 204-nél a visszatérés a TELJES 278 KB-os gyorsítótár-dict
    #
    # A döntés a hívó soraiban megmarad ("KIZÁRVA letöltés előtt", a támogatott
    # azonosítók számával és a konkrét okkal), tehát semmit nem veszítünk vele.
    #
    # ÖKÖLSZABÁLY A KÖVETKEZŐHÖZ: ha egy új segéd GYORSÍTÓTÁRAT ad vissza (vagy bármilyen
    # nagy adatszerkezetet), a [CALL]-réteg nem neki való - a listára még aznap tedd rá.
    '_catalog_hwids_cache',

    # A gép-térkép építője (2026-09-17): a teljes eszközfát (146+ csomópont, ~15 mező
    # mindegyiken) kapja és egy ~50 KB-os térképet ad vissza - a [CALL]-réteg ennek a
    # repr-jét minden hívásnál felépítené. A döntés a saját soraiban megmarad: a
    # `log_machine_map` INFO-n kártyánként, DEBUG-on csomagonként INDOKKAL naplóz, és a
    # kivételt a metódus maga kapja el és naplózza WARNING-gal, teljes veremmel.
    '_build_machine_map',
    # A közös felderítés és a DISM-zár belső segédjei (2026-12-16): a teljes ctx-et / a
    # csomaglistát adják vissza; a saját döntésüket naplózzák ([SHARED-SCAN], [MACHINEMAP]),
    # a kifelé látható hívás (`get_driver_usage`, `_get_third_party_drivers`) [CALL]-naplózott.
    '_build_machine_map_uncached', '_shared_scan', '_shared_usage_context',
    '_shared_boot_protection', '_get_third_party_drivers_once',

    # HARMADSZOR UGYANAZ: a 2026-09-27-i szétbontás új lépés-függvényei (2026-09-28, MÉRVE a
    # Build 344-es ASRock-lánc naplóján: 1,86 MB, 25 perc, 6 láb):
    #
    #     _catalog_key_truncated   212 KB  (1824 [CALL] sor)
    #     _catalog_note_total      206 KB  (1824 [CALL] sor)
    #     _catalog_collect_rows    199 KB  (594 sor, a teljes eszköz-dictet vitte)
    #     _catalog_release_gate     73 KB
    #     _catalog_score_rows       59 KB
    #     _catalog_break_tie        19 KB
    #   = ~770 KB, a napló ~41%-a. A szabály (fent: "még aznap tedd rá") már le volt írva.
    #
    # A DÖNTÉS MEGMARAD: a gyűjtő "[CATALOG] Keresés: <eszköz> (<hwid>)" sort ír minden
    # kulcs elé; a nyertest, a szintjét és a tartalékait a "Döntés:" összegző sor mondja ki
    # (2026-12-23 óta a döntés az app/catalogpick_core.py-ban van, a kiesett sorok okonkénti
    # számával); a csonkolás a "mélyebben újra keresünk" sorban látszik. A KIVÉTELEK sem vesznek el:
    # mind a `_catalog_find_driver`-en belül fut, amit a hívó WARNING-gal és teljes
    # veremmel naplóz (lásd fent, 2026-09-07). A `_catalog_driver_models` a holtverseny-
    # döntő segédje, az `invalidate_driver_cache` pedig MINDEN DriverStore-módosító
    # parancs után fut (a `[CMD]` sor maga a bizonyíték; ha valóban eldob valamit, saját
    # DEBUG sort ír).
    '_catalog_key_truncated', '_catalog_note_total', '_catalog_collect_rows',
    '_catalog_driver_models', '_catalog_machine_maker', 'invalidate_driver_cache',
    # Eszközönként hívott egysoros lekérdező (2026-12-23); a kör elején a „Láncon belüli emlék” sor mondja ki.
    '_catalog_chain_mode',
}


def _trunc_repr(value, limit):
    """repr() biztonságosan + hossz-korlátozva (egy óriási driverlista ne öljön logot)."""
    try:
        r = repr(value)
    except Exception:
        r = f'<repr hiba: {type(value).__name__}>'
    if len(r) > limit:
        return r[:limit] + f'...[+{len(r) - limit} kar.]'
    return r


# Ezek a paraméterek SOHA nem kerülnek a naplóba (2026-10-30): a napló felmegy a Drive-ra,
# és a `download_uploaded_logs` / programkönyvtár jelszava eddig olvasható volt benne.
_CALL_LOG_SECRET_PARAMS = {'password', 'pw'}


def _make_logged(cls_name, fn):
    import functools
    import inspect
    try:
        params = list(inspect.signature(fn).parameters)[1:]   # self nélkül
    except (TypeError, ValueError):
        params = []
    secret_pos = {i for i, p in enumerate(params) if p in _CALL_LOG_SECRET_PARAMS}

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        level = logging.DEBUG if fn.__name__.startswith('_') else logging.INFO
        arg_s = ', '.join(['***' if i in secret_pos and a else _trunc_repr(a, 200) for i, a in enumerate(args)] +
                          [f'{k}=***' if k in _CALL_LOG_SECRET_PARAMS and v else f'{k}={_trunc_repr(v, 200)}'
                           for k, v in kwargs.items()])
        logging.log(level, f"[CALL] {cls_name}.{fn.__name__}({arg_s})")
        t0 = time.monotonic()
        try:
            rv = fn(self, *args, **kwargs)
        except Exception as e:
            logging.error(f"[CALL] {cls_name}.{fn.__name__} KIVÉTEL ({time.monotonic() - t0:.2f}s): {e}",
                          exc_info=True)
            raise
        logging.log(level, f"[CALL] {cls_name}.{fn.__name__} -> {_trunc_repr(rv, 300)} ({time.monotonic() - t0:.2f}s)")
        return rv
    return wrapper


def install_call_logging(cls):
    """A cls MINDEN (öröklött, nem-dunder, nem-kizárt) metódusát log-csomagolóba teszi.
    Az app/gui/api.py és app/cli/api.py hívja az összerakott osztályokra. A staticmethod-ok
    kimaradnak (nincs self paraméterük, a wrapper elrontaná őket - egyébként is mind a
    kizárt forró-helper listán vannak)."""
    import inspect
    for name in dir(cls):
        if name.startswith('__') or name in _CALL_LOG_EXCLUDE:
            continue
        static_attr = inspect.getattr_static(cls, name)
        if isinstance(static_attr, staticmethod):
            continue
        fn = getattr(cls, name)
        if not inspect.isfunction(fn):
            continue
        setattr(cls, name, _make_logged(cls.__name__, fn))


# ===========================================================================
# EGYPÉLDÁNYOS MUTEX - a belépési pont hozza létre, de EL KELL TUDNI ENGEDNI
# ---------------------------------------------------------------------------
# MIÉRT: a program csak egy példányban futhat (driver_tool.py, "Global\...Mutex_Lock").
# A CLI módra váltás viszont ÚJ FOLYAMATOT indít, és a régi (grafikus) példány még
# fogja a mutexet, amikor az új elindul - az új példány ezért "A DriverVarázsló már fut
# a rendszeren!" üzenettel azonnal kilépne (terepen ez történt, 2026-08-29).
#
# Ezért a belépési pont ide teszi a handle-t, és a váltás előtt elengedjük. Ha az új
# folyamat indítása mégis elhasal, visszavesszük - különben a mostani példány mutex
# nélkül futna tovább, és utána bárhányszor el lehetne indítani a programot.
# ===========================================================================
APP_MUTEX_HANDLE = None
APP_MUTEX_NAME = r"Global\DriverVarazslo_App_Mutex_Lock"


def release_app_mutex():
    """Az egypéldányos mutex elengedése. True, ha tényleg elengedtük."""
    global APP_MUTEX_HANDLE
    h = APP_MUTEX_HANDLE
    if not h:
        logging.debug("[MUTEX] Nincs elengedhető mutex-handle.")
        return False
    try:
        import ctypes
        ctypes.windll.kernel32.ReleaseMutex(h)
        ctypes.windll.kernel32.CloseHandle(h)
        APP_MUTEX_HANDLE = None
        logging.info("[MUTEX] Az egypéldányos mutex elengedve (új példány indítása előtt).")
        return True
    except Exception as e:
        logging.warning(f"[MUTEX] A mutex elengedése nem sikerült: {e}")
        return False


def acquire_app_mutex():
    """A mutex visszavétele (ha az elengedés utáni művelet elhasalt)."""
    global APP_MUTEX_HANDLE
    if APP_MUTEX_HANDLE:
        return True
    try:
        import ctypes
        APP_MUTEX_HANDLE = ctypes.windll.kernel32.CreateMutexW(None, False, APP_MUTEX_NAME)
        logging.info("[MUTEX] Az egypéldányos mutex visszavéve.")
        return bool(APP_MUTEX_HANDLE)
    except Exception as e:
        logging.warning(f"[MUTEX] A mutex visszavétele nem sikerült: {e}")
        return False


def relaunch_detached(args, reason=''):
    """A program ÚJ, ÖNÁLLÓ példányának indítása (a hívó utána kilép). True, ha elindult.

    EGY HELYEN, mert két hívója van, és mindkettőnek UGYANAZ a három csapdája - ezeket a
    CLI-váltás már egyszer mind kitapasztalta (2026-08-29/31, lásd CLAUDE.md "A CLI mód
    teljes értékű felület"), a WebView2-telepítés utáni újraindítás viszont 2026-09-28-ig
    egy csupasz `os.execv`-vel ment, és terepen (Build 344) bele is futott:

      1. AZ ÚJ PÉLDÁNYNAK SAJÁT `_MEI` MAPPA KELL: a `_PYI_*` változók öröklődnek, és az új
         folyamat a MI kicsomagolt mappánkat használná, amit a kilépő bootloaderünk épp
         töröl. Terepen: `Failed to resolve Python.Runtime.Loader.Initialize from
         ...\\_MEI98802\\pythonnet\\runtime\\Python.Runtime.dll` - a felület nem indult el,
         és a GUI-őr ezután CLI-be zárta a gépet.
      2. AZ EGYPÉLDÁNYOS MUTEXET EL KELL ENGEDNI (különben "már fut" üzenettel kilép).
      3. `cmd /c start` + DETACHED_PROCESS: a kilépésünk `taskkill /T`-je így nem viszi el
         az új példányt, és nem örököl rejtett konzolt.

    Plusz egy, amit az `os.execv` hozott: `[sys.executable] + sys.argv` fagyasztott exe-nél
    KÉTSZER adta át az exe útvonalát (a naplóban: `Parancssor: ['...exe', '...exe']`).
    Ide már csak a VALÓDI argumentumok jönnek (`sys.argv[1:]`)."""
    exe = _app_exe_path()
    released = release_app_mutex()
    try:
        def _q(a):
            a = str(a)
            return f'"{a}"' if (' ' in a or not a) else a
        arg_txt = ' '.join(_q(a) for a in (args or []))
        if getattr(sys, 'frozen', False):
            inner = f'start "" "{exe}" {arg_txt}'.rstrip()
        else:
            inner = f'start "" "{sys.executable}" "{exe}" {arg_txt}'.rstrip()
        # SZTRINGKÉNT, nem listaként (a list2cmdline visszaperjelezné a belső idézőjeleket).
        cmd = f'cmd /c {inner}'
        child_env = {k: v for k, v in os.environ.items() if not k.startswith('_PYI_')}
        child_env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
        logging.info(f"[RELAUNCH] Új példány indítása ({reason or 'újraindítás'}; saját _MEI "
                     f"mappával, DETACHED_PROCESS): {cmd}")
        helper = subprocess.Popen(cmd, creationflags=subprocess.DETACHED_PROCESS,
                                  cwd=os.path.dirname(exe) or None, close_fds=True, env=child_env)
        try:
            helper.wait(timeout=10)
            logging.info(f"[RELAUNCH] A segéd cmd kilépett (kód={helper.returncode}) - az új "
                         f"példány innentől önálló folyamat.")
        except Exception as e:
            logging.warning(f"[RELAUNCH] A segéd cmd nem lépett ki 10 mp alatt ({e}).")
        return True
    except Exception as e:
        if released:
            acquire_app_mutex()
        logging.error(f"[RELAUNCH] Az új példány indítása nem sikerült: {e}", exc_info=True)
        return False
