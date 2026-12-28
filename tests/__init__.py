"""DriverVarázsló offline regressziós tesztkészlet.

Futtatás a repó gyökeréből (hálózat, rendszergazda és telepítés nélkül):

    python -m unittest discover -s tests -v

Minden teszt a TERepi esetekből épül (a CLAUDE.md mérési adataival): ha egy teszt
elbukik, egy már egyszer kijavított hiba jött vissza. Új javításhoz új teszt jár.
A `tests` mappa NEM build-bemenet (a PyInstaller csak a `driver_tool.py`-ból elérhető
importokat csomagolja).
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# VÉDŐHÁLÓ (2026-11-03): teszt SOHA nem írhat a fejlesztői gép valódi WU-registryjébe.
# A szünet beírása/törlése 2026-11-03 óta mindenhol Pythonból (winreg) megy - egy csonkolt
# `run` már nem véd meg tőle, és a UX\Settings kulcs nem emelt jogon is írható (mérve).
# Aki ezt a két függvényt hívja, annak mockolnia kell (mock.patch.object felülírja ezt).
from app import wusettings_core as _wc  # noqa: E402


def _no_real_registry(*a, **k):
    raise RuntimeError(f"Teszt NEM írhat a valódi registrybe (wusettings_core._reg_write/_reg_delete): {a}")


_wc._reg_write = _no_real_registry
_wc._reg_delete = _no_real_registry

# VÉDŐHÁLÓ (2026-11-04): a kézi driver-törlés óta MENT is (backup_core), és ez a valódi
# `C:\DriverVarazslo`-ba írna, a DISM-et pedig nem a csonkolt `run`-on, hanem Popen-nel
# (`_stream_cmd`) indítja. Teszt egyiket sem teheti: a mentések gyökere egy eldobható
# mappa, a `_stream_cmd` pedig hibát dob (aki kell, mock.patch.object-tel felülírja).
import atexit  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
from app import backup_core as _bc  # noqa: E402

from app import wu_core as _wu  # noqa: E402

TEST_APP_DATA = tempfile.mkdtemp(prefix='dv_test_appdata_')
atexit.register(shutil.rmtree, TEST_APP_DATA, True)
_bc._app_data_dir = lambda: TEST_APP_DATA
# A wu_core is: a 2026-11-03-i Wi-Fi-teszt a valódi `export_wlan_profiles`-t futtatta, ami a
# VALÓDI `C:\DriverVarazslo\wlan_backup`-ot törölte és hozta létre (2026-11-04-én vettük észre).
_wu._app_data_dir = lambda: TEST_APP_DATA
# A gép valódi eszköztelepítési naplóját teszt ne olvassa (`log_setupapi_evidence`, haladás-jel).
_wu.SETUPAPI_DEV_LOG = os.path.join(TEST_APP_DATA, 'setupapi.dev.log')
# A hwscan is (2026-12-15): a láncon belüli katalógus-emlék (`catalog_lanc_emlek.json`) ide ír,
# és a lánc A lába törli - teszt a valódi `C:\DriverVarazslo`-hoz ne nyúljon.
from app.gui import hwscan as _hw  # noqa: E402
_hw._app_data_dir = lambda: TEST_APP_DATA

# VÉDŐHÁLÓ (2026-12-23): a telepített driverek az eszközfából jönnek - teszt ne a fejlesztői gép
# valódi drivereivel számoljon. Kivételre a kód a (csonkolt) WMI-útra esik vissza.
from app import win32 as _w32  # noqa: E402

REAL_READ_INSTALLED_DRIVERS = _w32.read_installed_drivers


def _no_real_device_tree():
    raise OSError('tesztből tiltva (win32.read_installed_drivers)')


_w32.read_installed_drivers = _no_real_device_tree


# VÉDŐHÁLÓ (2026-12-28): a boot-javítás betűjelet adna a fejlesztői gép EFI-partíciójának.
def _no_real_mount(*a, **k):
    raise RuntimeError(f"Teszt NEM adhat betűjelet valódi kötetnek (win32.mount_volume/unmount_volume): {a}")


_w32.mount_volume = _no_real_mount
_w32.unmount_volume = _no_real_mount


# VÉDŐHÁLÓ (2026-12-28): a takarítás (tempclean_core) a VALÓDI %TEMP%-et, Lomtárat, böngészőt törölné.
# Teszt csak a saját eldobható mappáján belül törölhet, a Lomtárhoz pedig egyáltalán nem nyúlhat.
from app import tempclean_core as _tc  # noqa: E402

_TEST_TEMP = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
_real_clean_target = getattr(_tc, 'clean_target', None)
_real_refuse = getattr(_tc, 'refuse_reason', None)


def _only_test_folders(target, *a, **k):
    p = os.path.normcase(os.path.realpath(target.get('path') or 'C:\\'))
    if not p.startswith(_TEST_TEMP + os.sep) and not _real_refuse(target.get('path')):
        raise RuntimeError(f"Teszt NEM törölhet a valódi gépről (tempclean_core.clean_target): {target}")
    return _real_clean_target(target, *a, **k)


def _no_real_recycle_bin(*a, **k):
    raise RuntimeError("Teszt NEM ürítheti a valódi Lomtárat (tempclean_core.empty_recycle_bin)")


REAL_EMPTY_RECYCLE_BIN = getattr(_tc, 'empty_recycle_bin', None)
if _real_clean_target:
    _tc.clean_target = _only_test_folders
    _tc.empty_recycle_bin = _no_real_recycle_bin


# A törlés visszaolvasása (2026-12-28) a fejlesztői gép valódi `INF\\oemNN.inf` fájljait nézné.
from app import drivers_core as _dc  # noqa: E402

REAL_PUBLISHED_INF_LEFT = getattr(_dc, 'published_inf_left', None)
_dc.published_inf_left = lambda pub, target_os_path=None: False


# A színkezelés (2026-12-23): a bejelentkezéskori zárak szkriptje a valódi Program Filesba és a
# valódi C:\DriverVarazslo-ba kerülne, illetve onnan törlődne.
from app import colormgmt_core as _cmg  # noqa: E402

REAL_GUARD_DIR = getattr(_cmg, '_guard_dir', None)
_cmg._app_data_dir = lambda: TEST_APP_DATA
_cmg._guard_dir = lambda: os.path.join(TEST_APP_DATA, 'zar')


def _no_real_process(cmd, *a, **k):
    raise RuntimeError(f"Teszt NEM indíthat valódi folyamatot (backup_core._stream_cmd): {cmd}")


REAL_STREAM_CMD = _bc._stream_cmd     # a saját tesztje (csonkolt Popen-nel) ezt hívja
_bc._stream_cmd = _no_real_process

# VÉDŐHÁLÓ (2026-11-26): az Office-maradék takarító (officeclean_core.deep_clean) a VALÓDI gépről
# törölné az Office mappáit, registryjét, licencét. Teszt csak csonkkal hívhatja.
from app import officeclean_core as _oc  # noqa: E402


def _no_real_office_clean(*a, **k):
    raise RuntimeError("Teszt NEM futtathatja a valódi officeclean_core.deep_clean-t")


REAL_DEEP_CLEAN = _oc.deep_clean
_oc.deep_clean = _no_real_office_clean
# A dokumentum-mentés a valódi profilokat másolná a valódi C:\DriverVarazslo-ba: csak csonkkal,
# vagy közvetlenül hívva eldobható mappákkal (a teszt maga adja a forrást és a célt).
REAL_USER_PROFILES = _oc.user_profiles
_oc.user_profiles = lambda: (_ for _ in ()).throw(
    RuntimeError("Teszt NEM olvashatja a valódi felhasználói profilokat (officeclean_core.user_profiles)"))

# VÉDŐHÁLÓ (2026-11-10): teszt NEM nyúlhat a Windows VALÓDI Hitelesítőadat-kezelőjéhez.
# A `test_toollib` sikeres Drive-letöltései (`password='titok'`) a valódi tárba mentették a
# 'titok'-ot, vagyis MINDEN tesztfuttatás felülírta a fejlesztői gép megjegyzett Drive-
# jelszavát - ez volt a Build 400-as "beragadt 5 karakteres hibás jelszó" valódi oka is.
from app import toollib_core as _tl  # noqa: E402

TEST_CRED_STORE = {}
_tl.load_password = lambda: TEST_CRED_STORE.get('pw', '')
_tl.save_password = lambda p: TEST_CRED_STORE.__setitem__('pw', p)
_tl.forget_password = lambda: TEST_CRED_STORE.pop('pw', None) or True

# VÉDŐHÁLÓ (2026-12-04): a hangeffekt-takarítás (audiofx_core) a VALÓDI gép hangvégpontjainak
# beállításából törölne. A lánc tesztjei a lezáró ágat is futtatják: ott a gép végpontjai
# helyett üres lista jön, a törlés pedig hibát dob (aki kell, mock.patch.object-tel felülírja).
from app import audiofx_core as _afx  # noqa: E402

REAL_READ_ENDPOINTS = _afx._read_endpoints
_afx._read_endpoints = lambda: []


def _no_real_audiofx_delete(*a, **k):
    raise RuntimeError(f"Teszt NEM törölhet a valódi hangvégpontokból (audiofx_core._delete_value): {a}")


_afx._delete_value = _no_real_audiofx_delete

# VÉDŐHÁLÓ (2026-12-05): a szűrő-takarítás (filters_core) a VALÓDI gép eszközosztályaiba és
# eszközeibe írna. Minden láncos újraindítás (`_reboot_or_cancel`) és a kézi törlés hívja: a
# tesztben a gép bejegyzései helyett üres lista jön, az írás hibát dob, betöltött másik
# Windows-registry pedig nincs.
from app import filters_core as _flt  # noqa: E402

REAL_READ_ENTRIES = _flt._read_entries
_flt._read_entries = lambda base=_flt.LIVE_BASE: []
_flt._mounted = lambda mount: False


def _no_real_filter_write(*a, **k):
    raise RuntimeError(f"Teszt NEM írhat a valódi registrybe (filters_core._write_value): {a}")


_flt._write_value = _no_real_filter_write


# 2026-12-22: a lánc WU-köre a VALÓDI gép eszköztelepítési sorára várna; a bejelentkezés-vizsgálat
# pedig a valódi felhasználó nevében próbálna üres jelszóval belépni.
from app import logon_core as _lg  # noqa: E402
from app import win32 as _w32  # noqa: E402

REAL_WAIT_PNP_IDLE = _w32.wait_pnp_idle
_w32.wait_pnp_idle = lambda *a, **k: 'idle'


def _no_real_logon(*a, **k):
    raise RuntimeError("Teszt NEM próbálhat valódi belépést (logon_core._blank_password_probe)")


_lg._blank_password_probe = _no_real_logon
_lg._read_basic_facts = lambda: {'user': ''}      # a fix indulása is megkérdezi: „nem megállapítható”

# VÉDŐHÁLÓ (2026-12-05): az RTSS/Afterburner fix eleji tiltása és záró visszakapcsolása a valódi
# gép ütemezett feladataihoz nyúlna (a fejlesztő gépén mindkettő fent van), és a tiltás-listát
# a valódi C:\DriverVarazslo-ba írná. A tesztben „nincs telepítve” és eldobható lista-útvonal.
from app import overlay_core as _ovl  # noqa: E402

_REAL_OVERLAY_INSTALLED = _ovl.overlay_installed
# A valódi lemezt (os.path.exists) soha nem nézi; egy teszt saját `exists` csonkja átmegy.
_ovl.overlay_installed = lambda exists=os.path.exists: [] if exists is os.path.exists else _REAL_OVERLAY_INSTALLED(exists)
_ovl._fix_state_path = lambda path=None: path or os.path.join(tempfile.gettempdir(), 'dv_test_overlay_fix_tiltas.json')

# VÉDŐHÁLÓ (2026-12-22): a Lenovo Vantage szüneteltetése (a fix eleje/vége) ugyanígy a valódi gép
# szolgáltatásaihoz és a valódi C:\DriverVarazslo-hoz nyúlna.
from app import vendorupd_core as _vu  # noqa: E402

_REAL_VENDOR_INSTALLED = _vu.vendor_installed
_vu.vendor_installed = lambda exists=os.path.exists: [] if exists is os.path.exists else _REAL_VENDOR_INSTALLED(exists)
_vu._fix_state_path = lambda path=None: path or os.path.join(tempfile.gettempdir(), 'dv_test_gyari_frissito_tiltas.json')
