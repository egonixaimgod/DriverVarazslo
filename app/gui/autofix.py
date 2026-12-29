"""DriverVarázsló GUI - 1 Kattintásos Driver Fix: a 3-lábú, reboot-láncolt AutoFix folyamat."""

# === AUTO-IMPORTS ===
import ctypes
import ctypes.wintypes
import os
import sys
import subprocess
import re
import time
import logging
import shutil
import json
from concurrent.futures import ThreadPoolExecutor
from app.common import _app_data_dir
from app.common import _app_exe_path
from app.common import logon_task_ps
from app import audiobus_core
from app import avcheck_core
from app import backup_core
from app import bluetooth_core
from app import clock_core
from app import drivers_core
from app import dupdrivers_core
from app import filters_core
from app import storeapps_core
from app import logon_core
from app import overlay_core
from app import vendorupd_core
from app import win32
from app import wusettings_core
from app.ghost_core import build_ghost_ps, printer_ghost_ids
from app.ghost_core import parse_ghost_line
from app.ghost_core import GHOST_REMOVE_TIMEOUT
from app.wu_core import AUTOFIX_PRINTER_SKIP_CLASSES
from app.wu_core import query_pnp_devices
from app.wu_core import WuProcessAborted
from app.wu_core import _build_wu_install_ps
from app.wu_core import _filter_wu_downgrades
from app.wu_core import extension_from_offer, installed_extensions, is_extension_update
from app.wu_core import _filter_wu_scan_devices
from app.wu_core import filter_autofix_risky_devices
from app.wu_core import filter_firmware_updates
from app.wu_core import _iter_process_lines
from app.wu_core import log_setupapi_evidence, log_wu_result_line, wu_ok_not_taken
from app.wu_core import _match_wu_updates_to_devices
from app.wu_core import collect_printer_packages
from app.wu_core import export_drivers_backup
from app.wu_core import _driver_backup_dir
from app.wu_core import _collect_boot_path_protection
from app.wu_core import _is_boot_path_protected
from app.wu_core import BOOT_MODE_TEXT
from app.wu_core import _export_net_driver_backup
from app.wu_core import _restore_net_driver_backup
from app.wu_core import detect_wifi_state
from app.wu_core import collect_driver_usage
from app.driverusage_core import summarize_counts, USAGE_UNKNOWN, present_device_map
from app.wu_core import _parse_driver_version
from app.wu_core import _iso_date_or_none
from app.wu_core import STORAGE_RISK_CLASSES
from app.wu_core import FIRMWARE_RISK_CLASSES
from app.wu_core import collect_wifi_protection
from app.wu_core import is_wifi_protected
from app.wu_core import export_wifi_driver_backup
from app.wu_core import rebuild_wifi_driver
from app.wu_core import export_wlan_profiles
from app.wu_core import restore_wlan_profiles
from app.wu_core import wlan_connect
from app.wu_core import wlan_set_autoconnect
from app.wu_core import clear_wlan_backup
from app.wu_core import WU_MAX_CONSECUTIVE_FAILURES
from app.wu_core import _filter_wu_older_duplicates
from app.wu_core import _install_abort_reason
from app.wu_core import pending_reboot_victim
from app.wu_core import is_reboot_pending
from app.wu_core import WuInstallLog
from app.wu_core import mark_generic_replace_candidates
from app.wu_core import _is_inbox_driver
from app.wu_core import driverstore_package_inf
from app.wu_core import HEALTH_REPORT_SKIP_INFS
from app.wu_core import firmware_declared_port
from app.wu_core import is_specific_hwid
from app.wu_core import deep_catalog_candidates
from app.wu_core import pnp_id_signature
from app.wu_core import wu_cache_search_ok
from app.common import spawn_failed
from app.drivers_core import DELETE_DRIVER_TIMEOUT
from app.gui.hwscan import PNP_ERROR_CODE_DESCRIPTIONS
from app.gui.hwscan import _device_stem
from app.gui.hwscan import _nb_title
from app.gui.hwscan import NO_BIND_REASON_OS
from app.gui.hwscan import catalog_chain_mem_clear
from app.gui.hwscan import no_bind_is_fact
from datetime import datetime
# === /AUTO-IMPORTS ===


# Hány "töröljük be a maradékot" kör futhat (mindegyik egy újraindítással). A gyakorlatban
# egy kör elég; a plafon csak a végtelen ciklus ellen véd, a tényleges leállási feltétel az,
# hogy egy kör alatt haladjunk (ha nulla csomag törlődik, azok eltávolíthatatlanok).
AUTOFIX_MAX_DELETE_ROUNDS = 3

# A katalógus-zárókör MINDEN eszközre lefut-e (True), vagy csak a hibakódosakra és a
# Windows-alapdriveren futókra (False). True esetén egy régi, de hibátlanul működő gyári
# driver is frissülhet - a WU ilyet nem ajánl, mert szerinte az eszköz rendben van.
# Ára: eszközönként max 4 HTTP-lekérdezés a katalógus felé (10 szálon, ~1 perc egy
# átlagos gépen). A _catalog_find_driver verzió-kapuja miatt downgrade-et nem hozhat.
# 2026-12-16 ÓTA KI (explicit user decision: *„ha kapott third party drivert a gép és nem
# az alap windowsos driveren megy … elértem a célom … az hogy MENNYIRE uj a driver ki a
# faszt erdekel”*): a 30 napos terepi naplókban a zárókör 77-145 eszközéből 16-67 (15-50%)
# volt ilyen "mély" eszköz, és a katalógus láncon­ként 10-25 percet vitt el a korlátozás
# miatt. A hibakódos és a Windows-alapdriveres eszközök keresése marad (12. fejezet); a WU
# továbbra is minden eszközt megkérdez; a kézi szken "Meglévő driverekhez is keres újabbat"
# pipája változatlan.
AUTOFIX_DEEP_CATALOG = False

# Hány TELEPÍTŐ láb futhat egy láncban (a pending-reboot miatti újraindításokkal együtt).
# A lánc önmagát láncolja tovább, amíg települ valami vagy reboot van függőben, és a
# NORMÁL leállás az, hogy egy körben már NULLA új driver települ (explicit user decision,
# Build 228: "addig induljon újra, amíg már nem talál újabb drivert; amikor nem talált
# újabbat, akkor van kész"). Ez a szám ezért NEM a szokásos működés kerete, hanem egy
# magas biztonsági backstop egy patologikus, sosem gyógyuló gép ellen (ahol minden körben
# ténylegesen felkerül egy FRISS csomag, ami sosem bind-el át). Reális gépen sosem érjük
# el: a Build-228-as loop oka egy már-létező csomag téves "1 települt"-ként számolása volt,
# amit a hwscan._install_catalog_sync "already exists" no-op-ként kezel - a jelölt így a
# következő körben már nem hoz telepítést, és a lánc magától lezárul.
AUTOFIX_MAX_INSTALL_LEGS = 10

# Meddig várunk egy WU-kör elején, hogy a Windows befejezze a most felderített eszközök telepítését
# (win32.wait_pnp_idle). Üres sornál ~3 mp; beragadt sornál ennyi után a kör továbbmegy.
PNP_SETTLE_MAX_SECONDS = 30

# A `shutdown` "már folyamatban" kódjai: 1115 = a leállítás már tart, 1190 = már ütemezve van.
SHUTDOWN_OK_CODES = (0, 1115, 1190)
SHUTDOWN_ATTEMPTS = 3

# Meddig várunk a hálózat felállására egy-egy láb elején (_wait_for_internet).
# Wi-Fi-s telepítésnél lényegesen tovább: a WLAN szolgáltatás indulása + asszociáció +
# hitelesítés + DHCP együtt terepen 15-45 mp, vállalati (802.1X) hálózaton még több.
# Kábelen is várunk valamennyit, mert lassú switch/DHCP mellett eddig szintén elhasalt
# az egyszeri, 3 mp-es próba. Ha a hálózat már él (a tipikus eset), a várakozás nem
# kerül semmibe: az első próba azonnal visszatér.
AUTOFIX_NET_WAIT_WIFI = 120
AUTOFIX_NET_WAIT_WIRED = 45


# GYÁRTÓ-KÓDOS azonosító: van benne VEN_/VID_ (PCI/USB), vagy ACPI-s gyártói előtag
# (`ACPI\VEN_LEN&DEV_009B` - így jelenik meg a ThinkPad tapipadja). Csak az egészség-
# jelentés használja, annak eldöntésére, hogy egy beviteli eszközhöz létezhet-e egyáltalán
# gyári driver. NEM keresési szűrő (a katalógust minden eszközre megkérdezzük).
_VENDOR_CODED_RE = re.compile(r'(VEN_|VID_|VEN&|&DEV_)', re.IGNORECASE)

# USB-RE CSATLAKOZÓ PERIFÉRIA azonosítója (`HID\VID_046D&PID_C534`, `USB\VID_1532&PID_00B9`).
# Egy külső egér/billentyűzet/headset HELYESEN fut a Windows HID-driverén, gyári csomag nem
# is létezik hozzá - a záró jelentésben ezek csak elfedik az igazi találatokat. A beépített
# beviteli eszközök (ACPI/I2C tapipad, TrackPoint) sosem ilyen alakúak.
_USB_PERIPHERAL_HWID_RE = re.compile(r'(VID_|PID_)', re.IGNORECASE)


def format_duration_hu(seconds):
    """Másodperc -> olvasható magyar időtartam ('1 óra 12 perc 5 mp')."""
    try:
        s = int(round(float(seconds)))
    except (TypeError, ValueError):
        return ''
    if s < 0:
        return ''
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    parts = []
    if h:
        parts.append(f"{h} óra")
    if m:
        parts.append(f"{m} perc")
    if sec or not parts:
        parts.append(f"{sec} mp")
    return ' '.join(parts)


# A lánc teljes idejét VALÓS IDŐBÉLYEGBŐL számoljuk (time.time()), mert a lábak közt
# újraindul a gép, és a monotonic óra ilyenkor nullázódik. Cserébe viszont ki van téve az
# óraugrásnak: terepen mérve egy friss gépen a Windows első időszinkronja a lánc közepén
# +4 óra 51 perccel arrébb tolta a rendszerórát (lásd CLAUDE.md). Ezért a kapott értéket
# józansági határok közé szorítjuk, és ha kilóg, inkább nem állítunk semmit, mint hogy egy
# képtelen számot írjunk ki a technikusnak.
CHAIN_TIME_MAX_SECONDS = 24 * 3600


def chain_duration_text(started_wall, now_wall=None):
    """A lánc teljes ideje szövegesen, vagy '' ha nem megbízható.

    Visszatérés: (szöveg, megbízható-e)."""
    if not started_wall:
        return '', False
    try:
        elapsed = float(now_wall if now_wall is not None else time.time()) - float(started_wall)
    except (TypeError, ValueError):
        return '', False
    if elapsed < 0 or elapsed > CHAIN_TIME_MAX_SECONDS:
        logging.warning(f"[AUTOFIX] A lánc teljes ideje nem megbízható ({elapsed:.0f} mp) - "
                        f"a rendszeróra valószínűleg elmozdult a lánc közben (időszinkron). Nem írjuk ki.")
        return '', False
    return format_duration_hu(elapsed), True


# ===== A LÁNC IDEJE ÓRAUGRÁS-BIZTOSAN (2026-09-28) ===========================
#
# Terepen (Build 344, ASRock B450M) a rendszeróra a lánc 4. lábán, egy 16 mp-es WU-keresés
# alatt 2 órát VISSZAugrott (03:02:05 -> 01:02:21). A fenti falióra-kivonás -5755 mp-et
# adott, a program helyesen nem írta ki - de így a technikus a lánc végén SEMMILYEN időt
# nem kapott, a Drive-mappa pedig "ismeretlen idő"-t kapott. A lánc valójában ~25 perc volt.
#
# A MEGOLDÁS KÉT RÉSZBŐL ÁLL, és mindkettő mért, nem becsült adat:
#   1. a LÁBAK munkaideje `time.monotonic()`-kal (egy lábon belül az óraugrás nem hat rá);
#   2. a lábak KÖZÖTTI újraindulás (leállás + POST + boot + bejelentkezés) a falióra-rés -
#      de csak akkor fogadjuk el, ha összefér a rendszer bekapcsolási idejével (uptime):
#      a rés nem lehet rövidebb a boot óta eltelt időnél, és legfeljebb `CHAIN_GAP_SHUTDOWN_MAX`
#      mp-cel lehet hosszabb (leállás + POST). Ha nem fér össze, az óra ugrott, és a résnek
#      az uptime a (kicsit alábecsült) mérete - a kiírás ilyenkor "kb."-t mond.
# Óraugrás nélkül a kettő összege PONTOSAN a falióra szerinti teljes idő.
CHAIN_GAP_SHUTDOWN_MAX = 600


def _clean_dev_name(name):
    name = (name or '').strip()
    return name.split(';', 1)[1].strip() if name.startswith('@') and ';' in name else name


def _ext_dev_key(name):
    """Eszköznév a példány-sorszám nélkül („… 9560 160MHz #3”): újrafelismeréskor a Windows átszámozza."""
    return re.sub(r'\s*#\d+$', '', _clean_dev_name(name)).lower()


def _present_device_ids_by_inf():
    """{publikált INF kisbetűvel: [a JELENLÉVŐ eszközpéldányok azonosítói]} az eszközfából; hibánál {}."""
    try:
        from app.win32 import enumerate_device_nodes
        out = {}
        for n in enumerate_device_nodes():
            if n.get('present') and n.get('inf'):
                out.setdefault(n['inf'].strip().lower(), []).append(n['id'])
        return out
    except Exception as e:
        logging.warning(f"[AUTOFIX] Az eszközpéldányok nem olvashatók a pillanatképhez: {e}")
        return {}


def _present_devices():
    """A jelenlévő eszközök, bármilyen driveren: ({PÉLDÁNY-AZONOSÍTÓ: INF}, {név kisbetűvel: {INF-ek}});
    az INF kisbetűs, driver nélküli eszköznél ''. None, ha az eszközfa nem olvasható (akkor nem döntünk
    róla, 3. elv)."""
    try:
        from app.win32 import enumerate_device_nodes
        nodes = [n for n in enumerate_device_nodes() if n.get('present')]
    except Exception as e:
        logging.warning(f"[AUTOFIX] Az eszközfa nem olvasható a „visszakerült-e” jelentéshez: {e}")
        return None
    by_id, by_name = {}, {}
    for n in nodes:
        inf = (n.get('inf') or '').strip().lower()
        by_id[(n.get('id') or '').upper()] = inf
        for k in ('friendly', 'desc'):
            by_name.setdefault(_clean_dev_name(n.get(k)).lower(), set()).add(inf)
    by_name.pop('', None)
    return by_id, by_name


def current_infs_of(pkg, present):
    """Egy eltűnt csomag eszközeit MOST melyik INF hajtja ('' = nincs drivere); üres halmaz: az eszköz nincs
    a gépben. Előbb példány-azonosító, aztán név szerint. A nyomtatósor nem az eszköz: a nyomtató
    kihúzva is megvan. Tiszta függvény."""
    by_id, by_name = present
    infs = {by_id[i.upper()] for i in pkg.get('device_ids') or [] if i.upper() in by_id}
    if not infs:
        for name in pkg.get('devices') or []:
            infs |= by_name.get(_clean_dev_name(name).lower(), set())
    return infs - {'printqueue.inf'}


_SOFTWARE_ENUMS = ('ROOT\\', 'SWD\\', 'HTREE\\')


def working_hardware(nodes):
    """A jelenlévő, hibakód nélkül futó HARDVER-eszközök ({'id','name'}). A szoftveres (ROOT/SWD)
    csomópontokat a törölt csomagok maguk hozták létre - az eltűnésük a „nem került vissza”
    jelentés dolga, nem hiba."""
    return [{'id': n['id'], 'name': _clean_dev_name(n.get('friendly') or n.get('desc')) or n['id']}
            for n in nodes or []
            if n.get('present') and not n.get('problem') and n.get('id')
            and not n['id'].upper().startswith(_SOFTWARE_ENUMS)]


def faulty_hardware(nodes):
    """A jelenlévő, HIBAKÓDOS hardver-eszközök ({'id','name','code'}): a záró jelentés ebből tudja, hogy
    egy hiba már a fix előtt is megvolt (2026-12-23, HP 830 G8: ujjlenyomat-olvasó, kód 43)."""
    return [{'id': n['id'], 'name': _clean_dev_name(n.get('friendly') or n.get('desc')) or n['id'],
             'code': n['problem']}
            for n in nodes or []
            if n.get('present') and n.get('problem') and n.get('id')
            and not n['id'].upper().startswith(_SOFTWARE_ENUMS)]


_AUDIO_CODEC_RE = re.compile(r'^(?:HDAUDIO|INTELAUDIO)\\(FUNC_01&VEN_[0-9A-F]{4}&DEV_[0-9A-F]{4}&SUBSYS_[0-9A-F]{8})')


def _presence_stem(dev_id):
    """Az eszköz-azonosító példány nélkül. A hangkártya kodekje busz nélkül: az Intel SST-driver
    ugyanazt a kodeket a HDAUDIO-ról az INTELAUDIO-buszra teszi át (2026-12-22, Lenovo 20Q1: a működő
    Realtek „nincs meg a gépben” lett a záró jelentésben)."""
    m = _AUDIO_CODEC_RE.match(dev_id)
    return 'AUDIO\\' + m.group(1) if m else dev_id.rsplit('\\', 1)[0]


def broken_since(pre_ok, nodes, pre_bad=()):
    """A fix előtt működő eszközökből: (eltűntek, [(eszköz, hibakód)]). Ugyanaz az eszköz-azonosító
    új példánnyal (pl. a kijelző a GPU-driver cseréje után) nem eltűnés, és a buszt váltó hangkártya
    sem (`_presence_stem`). Egy másik busz alatt ÚJONNAN megjelent, azonos nevű, hibátlan eszköz egy
    eltűnést magyaráz (HP 830 G8: a Smart Sound észlelés-ellenőrzője), de csak gyári INF-en: a Windows
    saját nevei („USB beviteli eszköz”) nem azonosítanak. `pre_bad`: a fix előtt hibás eszközök.
    Tiszta függvény."""
    by_id = {(n.get('id') or '').upper(): n for n in nodes or [] if n.get('present')}
    stems = {}
    for i, n in by_id.items():
        stems.setdefault(_presence_stem(i), []).append(n)
    gone, bad = [], []
    for d in pre_ok or []:
        i = (d.get('id') or '').upper()
        n = by_id.get(i)
        if n is None:
            twins = stems.get(_presence_stem(i)) or []
            if any(not t.get('problem') for t in twins):
                continue
            n = twins[0] if twins else None
        if n is None:
            gone.append(d)
        elif n.get('problem'):
            bad.append((d, n['problem']))
    if gone:
        known = {_presence_stem((d.get('id') or '').upper()) for d in list(pre_ok or []) + list(pre_bad or [])}
        fresh = {}
        for i, n in by_id.items():
            if (not n.get('problem') and (n.get('inf') or '').lower().startswith('oem')
                    and not i.startswith(_SOFTWARE_ENUMS) and _presence_stem(i) not in known):
                fresh.setdefault(_clean_dev_name(n.get('friendly') or n.get('desc')).lower(), []).append(i)
        lost = []
        for d in gone:
            moved = fresh.get((d.get('name') or '').lower())
            if moved:
                logging.info(f"[AUTOFIX] Nem tűnt el, másik busz alá került: {d['name']} - {d['id']} -> {moved.pop()}")
            else:
                lost.append(d)
        gone = lost
    return gone, bad


def chain_gap_seconds(last_end_wall, now_wall, uptime_s):
    """Egy újraindulás ideje: (másodperc, becsült-e). Tiszta függvény."""
    try:
        gap_wall = float(now_wall) - float(last_end_wall)
    except (TypeError, ValueError):
        gap_wall = None
    up = float(uptime_s) if uptime_s is not None else None
    if gap_wall is not None and up is not None and up - 5 <= gap_wall <= up + CHAIN_GAP_SHUTDOWN_MAX:
        return gap_wall, False
    if gap_wall is not None and up is None and 0 <= gap_wall <= 3600:
        return gap_wall, False
    return (up if up is not None else 0.0), True


def _wu_pause_line(ok_text):
    """A szüneteltetés képernyő-sora a VISSZAOLVASOTT állapotból (2026-10-12)."""
    if wusettings_core.wu_paused_until():
        return ok_text
    logging.error("[AUTOFIX] A WU-szüneteltetés visszaolvasva NINCS érvényben (a registry-írás elbukott?).")
    return ('⚠️ A Windows Update szüneteltetése NEM íródott be (részletek a naplóban) - a Windows a lánc '
            'alatt magától is frissíthet.\n')


def chain_total_seconds(timer, current_leg_s=0.0):
    """A lánc teljes ideje a lánc-állapot `chain_timer` bejegyzéséből: (mp, becsült-e),
    vagy (None, False), ha nincs mérés (a láncot egy régebbi build indította)."""
    if not isinstance(timer, dict):
        return None, False
    try:
        total = (float(timer.get('work_s') or 0) + float(timer.get('gap_s') or 0)
                 + float(current_leg_s or 0))
    except (TypeError, ValueError):
        return None, False
    return total, bool(timer.get('estimated'))


class GuiAutofixMixin:
    """1 Kattintásos Driver Fix: a 3-lábú, reboot-láncolt AutoFix folyamat. A DriverToolApi része (összerakás: app/gui/api.py)."""

    def _cleanup_leftover_autofix_policy(self):
        """INDULÁSKORI TAKARÍTÁS: a telepítő láb által ideiglenesen beállított
        NoAutoUpdate=1 csoportházirend eltávolítása, ha egy megszakadt lánc ott hagyta.

        Miért kell: a telepítő láb a WU-keresés idejére beállítja a
        HKLM\\SOFTWARE\\Policies\\...\\WindowsUpdate\\AU\\NoAutoUpdate=1 értéket, és egy
        `finally` blokkban törli. A `finally` viszont NEM fut le, ha a gépet BSOD, áramszünet
        vagy kényszerleállás viszi el a telepítés közben (a lánc leghosszabb, legkockázatosabb
        szakasza) - és ez az érték nem "driver-frissítés tiltás", hanem a TELJES Windows
        Update letiltása. Ott felejtve az ügyfél gépe soha többé nem kapna biztonsági
        frissítést sem, teljesen némán.

        SZŰK a feltétel, szándékosan: csak akkor nyúlunk hozzá, ha (a) nem egy futó lánc
        resume lábában vagyunk, és (b) van félbehagyott lánc-állapotfájl - vagyis
        BIZONYÍTHATÓAN a mi megszakadt futásunk hagyta ott. Egy rendszergazda által
        szándékosan beállított házirendet így nem írunk felül. Mindent naplóz, hibát elnyel.
        """
        try:
            if getattr(self, 'resume_mode', False) or getattr(self, 'resume_step1', False) or getattr(self, 'resume_clockfix', False):
                logging.debug("[AUTOFIX-CLEANUP] Resume láb - a NoAutoUpdate ellenőrzése kihagyva (élő lánc).")
                return
            if not os.path.exists(self._autofix_stats_path()):
                logging.debug("[AUTOFIX-CLEANUP] Nincs félbehagyott lánc-állapotfájl - nincs mit takarítani.")
                return
            res = self._run(['reg', 'query', r'HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU',
                             '/v', 'NoAutoUpdate'], ok_codes=(0, 1))
            if res.returncode != 0 or 'NoAutoUpdate' not in (res.stdout or ''):
                logging.info("[AUTOFIX-CLEANUP] Nincs beragadt NoAutoUpdate házirend.")
                return
            logging.warning("[AUTOFIX-CLEANUP] BERAGADT NoAutoUpdate=1 házirend találva egy megszakadt AutoFix lánc után "
                            f"(reg query kimenet: {(res.stdout or '').strip()[:200]}) - eltávolítás...")
            del_res = self._run(['reg', 'delete', r'HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU',
                                 '/v', 'NoAutoUpdate', '/f'], ok_codes=(0, 1))
            if del_res.returncode == 0:
                logging.warning("[AUTOFIX-CLEANUP] A beragadt NoAutoUpdate házirend eltávolítva - a Windows Update újra működhet.")
            else:
                logging.error(f"[AUTOFIX-CLEANUP] A NoAutoUpdate eltávolítása SIKERTELEN (returncode={del_res.returncode}).")
        except Exception as e:
            logging.warning(f"[AUTOFIX-CLEANUP] Induláskori házirend-takarítás hiba (nem kritikus): {e}")

    def _create_restore_point_sync(self, task_id='autofix', label='AutoFix'):
        desc = f"DriverVarázsló {label} - " + datetime.now().strftime("%Y-%m-%d %H:%M")
        self.emit('task_progress', {'task': task_id, 'log': 'Registry Mentés (Restore Point) készítése folyamatban...', 'indeterminate': True})
        # Gyors (nem ellenőrzött) változat a közös backup_core-ból - az AutoFix egy
        # elutasított pont miatt nem áll meg.
        if backup_core.create_restore_point_quick(self._run, desc):
            self.emit('task_progress', {'task': task_id, 'log': '✅ Registry mentés / Visszaállítási pont elkészült.\n'})
        else:
            self.emit('task_progress', {'task': task_id, 'log': '⚠️ Visszaállítási pont elutasítva a rendszer által. - FOLYTATÁS...\n'})

    def _disable_sleep_sync(self, task_id='autofix'):
        self.emit('task_progress', {'task': task_id, 'log': 'Alvó mód ideiglenes blokkolása a folyamat végéig (Windows API)...'})
        try:
            # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002)
            self.emit('task_progress', {'task': task_id, 'log': '✅ Energiagazdálkodás felülbírálva.\n'})
        except Exception as e:
            self.emit('task_progress', {'task': task_id, 'log': f'⚠️ Alvás tiltása sikertelen: {e}\n'})

    def _disable_wu_sync(self, task_id='autofix'):
        self.emit('task_progress', {'task': task_id, 'log': 'Windows automata driver frissítések letiltása a Registryben...', 'indeterminate': True})
        # A registry-értékek a közös wusettings_core-ból (SearchOrderConfig=0 +
        # ExcludeWUDriversInQualityUpdate=1 - utóbbi akadályozza meg, hogy a Gépház
        # "Frissítések keresése" gombja drivereket is lehúzzon).
        if wusettings_core.set_wu_driver_policy(self._run, disabled=True):
            self.emit('task_progress', {'task': task_id, 'log': '✅ Automatikus driver telepítés letiltva.\n'})
        else:
            self.emit('task_progress', {'task': task_id, 'log': '⚠️ A WU driver-tiltás NEM íródott be a registrybe (részletek a naplóban) - a Windows a lánc alatt magától is telepíthet drivert.\n'})

    def _autofix_wu_reset_if_failed(self, task_id='autofix'):
        """TELJES WU-RESET, HA A WU-KERESÉS ELBUKOTT (2026-11-23, explicit user decision: „A”).
        A láncban EGYSZER: catroot2, WU DLL-ek, winsock (közös `repair_wu`, mint a WU-
        gyorsgomboké), utána a hívó újraindít, és a következő telepítő láb újra keres.
        Egészséges WU-hoz nem nyúl. True = újraindítás kell (a winsock csak utána él)."""
        if not getattr(self, '_autofix_wu_search_failed', False) or getattr(self, '_cancel_flag', False):
            return False
        if self._autofix_stats_get('wu_full_reset_done'):
            logging.warning("[AUTOFIX-WU] A WU-keresés a teljes reset után is elbukott - újabb reset nincs, "
                            "a záró jelentés kimondja.")
            return False
        # A reset ELŐTT írjuk: egy közbeni összeomlás után se fusson körbe.
        self._autofix_stats_set('wu_full_reset_done', True)
        log = lambda m: self.emit('task_progress', {'task': task_id, 'log': m})
        log('\n🛠️ A Windows Update keresése elbukott - TELJES WU-reset (catroot2, WU DLL-ek, winsock), '
            'utána újraindítás, és a következő kör újra keres.')
        logging.warning("[AUTOFIX-WU] Teljes WU-reset a bukott keresés miatt (egyszer a láncban).")
        rep = wusettings_core.repair_wu(self._run, log, full_reset=True)
        logging.info(f"[AUTOFIX-WU] A teljes reset eredménye: problémák={rep['problems']}, "
                     f"újraindítás oka={rep['reboot_reasons']}")
        if rep['problems']:
            log(f"⚠️ A reset nem volt hibátlan ({'; '.join(rep['problems'])}) - a következő kör ettől még újra keres.")
        return True

    def _query_pnp_devices(self):
        """Lásd wu_core.query_pnp_devices (None = a lekérdezés elbukott)."""
        return query_pnp_devices(self._run)

    def _driver_list_checked(self):
        """A third-party csomaglista: (lista, '') vagy (None, ok), ha a DISM-lekérdezés
        elbukott. Az üres lista önmagában legitim (friss Windows), a bukás nem az."""
        why = []
        drivers = self._get_third_party_drivers(why)
        if why and not drivers:
            logging.error(f"[AUTOFIX] A driver-lista nem kérdezhető le: {why[0]}")
            return None, why[0]
        return drivers, ''

    def _delete_ghost_devices_sync(self, task_id='autofix', skip_classes=None):
        self.emit('task_progress', {'task': task_id, 'log': 'Nem csatlakoztatott (fantom) eszközök azonosítása és törlése...', 'indeterminate': True})
        # A közös scriptet használjuk (app/ghost_core.py) - az AutoFix csendesebb: a
        # per-eszköz rm/ok/fail eseményeket nem írja ki, csak az összegzőket.
        skip_ids = ()
        if skip_classes:
            # A „Nyomtató-driverek megtartása” pipa a hálózati nyomtató szoftveres eszközére is szól.
            try:
                from app.win32 import enumerate_device_nodes
                skip_ids = printer_ghost_ids(enumerate_device_nodes(), skip_classes)
                logging.info(f"[GHOST] Nyomtatóhoz tartozó szoftveres szellemeszköz, megtartva: {skip_ids}")
            except Exception as e:
                logging.warning(f"[GHOST] Az eszközfa nem olvasható, a nyomtatók szoftveres eszközei nem "
                                f"azonosíthatók: {e}", exc_info=True)
                skip_classes = set(skip_classes) | {'SoftwareDevice'}
                self.emit('task_progress', {'task': task_id, 'log': '⚠️ A nyomtatók eszközei nem azonosíthatók, ezért a szoftveres szellemeszközök megmaradnak (a nyomtató-megtartás miatt).'})
        ps_script = build_ghost_ps(skip_classes, skip_ids)
        logging.debug(f"[CMD] Popen futtatása: {ps_script[:300]}...")
        process = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
            startupinfo=self._si, creationflags=self._nw)

        finished = False
        for line in process.stdout:
            if getattr(self, '_cancel_flag', False):
                self._run(['taskkill', '/F', '/T', '/PID', str(process.pid)])
                process.wait()
                raise Exception("Magyar_Megszakit_Flag")
            parsed = parse_ghost_line(line)
            if not parsed:
                continue
            event, data = parsed
            if event == 'skipped':
                if data > 0:
                    self.emit('task_progress', {'task': task_id, 'log': f'ℹ️ {data} db nyomtató/szkenner szellemeszköz kihagyva.\n'})
            elif event == 'total':
                self.emit('task_progress', {'task': task_id, 'log': f'{data} db szellemeszköz azonosítva. Törlés folyamatban...\n'})
            elif event == 'done':
                finished = True
                self.emit('task_progress', {'task': task_id, 'log': f'✅ {data}\n'})
            # A per-eszköz események a FELÜLETRE szándékosan nem mennek ki (az AutoFix itt
            # csendes), de a LOGBA igen: enélkül csak annyi maradt, hogy "10 db törölve",
            # és egy "eltűnt az eszközöm" bejelentésnél semmi nyom nem volt arról, MELYIK
            # 10 eszközt szedtük ki. Ez törlés - a nevének látszania kell.
            elif event == 'rm':
                logging.info(f"[GHOST] Törlés indul: {data}")
            elif event == 'ok':
                logging.info(f"[GHOST] Törölve: {data}")
            elif event == 'fail':
                logging.warning(f"[GHOST] Törlés SIKERTELEN: {data}")
            # Beragadt eszköz: ez az EGYETLEN per-eszköz esemény, ami a felületre is
            # kimegy. Egy sikertelen törlés a szellemeszközöknél rutin (védett eszköz),
            # egy időtúllépés viszont azt jelenti, hogy a PnP-verem akadozik ezen a
            # gépen - ez a technikusnak érdemi információ, és megmagyarázza a plusz
            # perceket is (mérve: enélkül egyetlen eszköz 4 perc 55 mp-ig blokkolt).
            elif event == 'timeout':
                logging.warning(f"[GHOST] Törlés IDŐTÚLLÉPÉS ({GHOST_REMOVE_TIMEOUT}s), kilőve: {data}")
                self.emit('task_progress', {'task': task_id,
                                            'log': f'⏱️ Beragadt szellemeszköz kihagyva ({GHOST_REMOVE_TIMEOUT} mp után): {data}'})
            elif event == 'other':
                logging.debug(f"[GHOST] script: {data}")

        process.wait()
        logging.info(f"[GHOST] Szellemeszköz-törlő script vége (returncode={process.returncode}, végigért={finished}).")
        if not finished:
            # Nem akasztja meg a láncot (a szellemeszközök a fix mellékszála), de ki kell mondani.
            logging.error("[GHOST] A szellemeszköz-törlő szkript nem ért végig (nincs DONE sor).")
            self.emit('task_progress', {'task': task_id, 'log': f'⚠️ A szellemeszközök törlése NEM ért végig (a PowerShell-szkript leállt, kód {process.returncode}) - a fix megy tovább.\n'})

    def _autofix_export_hung(self, task_id, pub):
        """A törlés előtti export beragadt (terepen: a vírusirtó, 2026-10-15). Megnézzük,
        vírusirtó-e az ok, és kiírjuk. Vírusirtónál a lánc a TÖRLÉS ELŐTT megáll: egy
        blokkolt gépen a törlés lemenne, a telepítés nem, és driver nélküli gép maradna.
        Ha nem vírusirtó, a törlés megy tovább (a beragadt driver-tárat a 'wedged' ág
        és az újraindítás kezeli), de a hiba hangosan kiíródik."""
        self.emit('task_progress', {'task': task_id, 'log':
                  f'\n⏱️ A driver-mentés elakadt ({pub}: a Windows nem válaszol) - ellenőrzöm, '
                  f'hogy a vírusirtó akasztotta-e meg...'})
        result, lines = avcheck_core.diagnose_hang(self._run, 'a driver-mentést')
        for line in lines:
            self.emit('task_progress', {'task': task_id, 'log': line})
        if result['verdict'] in ('defender', 'thirdparty'):
            raise Exception('A vírusirtó blokkolja a programot - az 1 kattintásos fix a törlés '
                            'ELŐTT leállt, egyetlen driver sem lett törölve. Kapcsold ki a vírusirtót '
                            '(vagy vedd fel kivételnek a programot), és indítsd újra a fixet.')

    def _delete_third_party_sync(self, task_id='autofix', skip_classes=None):
        """Third-party csomagok törlése. Visszatérés: 'ok' (végigért) vagy 'wedged'
        (beragadt eszközverem - a hívónak újra kell indítania és FOLYTATNIA a törlést;
        lásd drivers_core.delete_stalled)."""
        self.emit('task_progress', {'task': task_id, 'log': 'Third-party driverek összegyűjtése és törlése...', 'indeterminate': True})
        drivers, why = self._driver_list_checked()
        if drivers is None:
            # A hibaág (run_autofix except) a folytató feladatot is törli: a gép NEM indul
            # újra egy "✅ Nincs third-party driver" hazugsággal, törlés nélkül.
            raise Exception(f"A driver-lista nem kérdezhető le ({why}) - a törlés NEM indult el, "
                            f"egyetlen driver sem lett törölve. Indítsd újra a gépet, és futtasd "
                            f"újra az 1 kattintásos fixet!")
        logging.info(f"[AUTOFIX-DELETE] Törlési fázis indul: {len(drivers)} third-party csomag a listán "
                     f"(nyomtató-kihagyás osztályok: {sorted(skip_classes) if skip_classes else 'nincs'}).")
        skip_classes = skip_classes or set()

        # BOOT-PATH VÉDELEM (mindig fut, a nyomtató-checkboxtól FÜGGETLENÜL): a
        # rendszerlemezt hordozó eszközlánc third-party drivereit nem töröljük. Enélkül
        # egy Intel VMD / RST RAID mögötti rendszerlemeznél a /force-os pnputil leszedi a
        # boot-kritikus vezérlődrivert, és a KÖVETKEZŐ bootnál INACCESSIBLE_BOOT_DEVICE
        # jön - olyan állapot, amit már semmilyen visszaállításunk nem tud helyrehozni.
        # Lásd wu_core._collect_boot_path_protection (ott a fail-safe ág magyarázata is).
        boot_infs, boot_chain, boot_detected = _collect_boot_path_protection(self._run)
        boot_why = {}
        if boot_detected:
            chain_txt = ' → '.join(f"{c.get('Name') or '?'} [{c.get('Class') or '?'}]" for c in boot_chain) or '?'
            self.emit('task_progress', {'task': task_id, 'log': f'💾 Rendszerlemez útvonala: {chain_txt}'})
            boot_mode = ((boot_chain or [{}])[0].get('Mode')) or 'unknown'
            self.emit('task_progress', {'task': task_id, 'log': f'💾 A rendszerlemez {BOOT_MODE_TEXT.get(boot_mode, boot_mode)}.'})
            for c in boot_chain:
                v = c.get('Verdict')
                if v:
                    boot_why[os.path.basename(c.get('Inf') or '').lower()] = v['why']
                    if not v['protect']:
                        self.emit('task_progress', {'task': task_id, 'log':
                                  f"   ✅ {c.get('Inf')} ({c.get('Name') or '?'}) a láncon van, de törölhető: {v['why']}"})
        else:
            self.emit('task_progress', {'task': task_id, 'log': '⚠️ A rendszerlemez eszközlánca nem azonosítható - biztonságból MINDEN tárolóvezérlő-driver védve marad.'})
        boot_protected = [d for d in drivers if _is_boot_path_protected(d, boot_infs, boot_detected)]
        if boot_protected:
            boot_keys = {id(d) for d in boot_protected}
            drivers = [d for d in drivers if id(d) not in boot_keys]
            self.emit('task_progress', {'task': task_id, 'log': f'🛡️ {len(boot_protected)} db boot-kritikus tárolódriver VÉDVE (nem töröljük, különben a gép nem indulna el):'})
            for d in boot_protected:
                line = f"{d.get('published', '?')} ({d.get('original', '?')}) - {d.get('provider', '?')} [{d.get('class', '?')}]"
                why = boot_why.get((d.get('published') or '').lower()) or 'a lánc nem azonosítható - biztonsági alapállapot'
                self.emit('task_progress', {'task': task_id, 'log': f'   • {line} - {why}'})
                logging.warning(f"[BOOT-PROTECT] Törlésből KIZÁRVA (boot-kritikus): {line} - {why}")
        else:
            logging.info("[BOOT-PROTECT] A törlési listán nincs a rendszerlemez útvonalához tartozó csomag.")

        if skip_classes:
            # Nyomtató-védelem 2.0: az osztály-alapú kihagyás mellett a jelenlévő
            # nyomtatási/szkennelési komponensek által TÉNYLEGESEN használt INF-eket és
            # a nyomtatóval jelen lévő gyártók összes csomagját is védjük - a multifunkciós
            # csomagok segéd-driverei (USB/Ports/SYSTEM osztály) különben törlődnének,
            # és az ügyfél nyomtatója/szkennere a fix után megsérülhetne.
            # UGYANAZ AZ EGY FÜGGVÉNY, amit a Driverek nézet lista-szűrője is hív
            # (wu_core.collect_printer_packages): ha a felismerés változik, mindkét helyen
            # egyszerre változik. A `skip_classes` innen már nem külön ág - a közös mag
            # kezeli -, de a paraméter megmarad a hívási lánc kompatibilitása miatt.
            printer_pkgs = collect_printer_packages(self._run, drivers)
            skipped = [d for d in drivers if (d.get('published') or '').lower() in printer_pkgs]
            skipped_keys = {id(d) for d in skipped}
            drivers = [d for d in drivers if id(d) not in skipped_keys]
            if skipped:
                self.emit('task_progress', {'task': task_id, 'log': f'🖨️ {len(skipped)} db nyomtatóhoz/szkennerhez tartozó driver védve (osztály + INF + gyártó alapú védelem).\n'})
                # A "hova tűnt a nyomtatóm drivere?" kérdés csak akkor válaszolható meg a
                # logból, ha NÉV SZERINT látszik, mit hagytunk ki (CLAUDE.md: a
                # listaszűkítő döntéseknek meg kell nevezniük, mit dobtak el).
                for d in skipped:
                    logging.info(f"[PRINTER-PROTECT] Törlésből kizárva: {d.get('published', '?')} "
                                 f"({d.get('original', '?')}) - {d.get('provider', '?')} [{d.get('class', '?')}]")

        # WI-FI-VÉDELEM: a "Wi-Fi-s telepítés" checkboxszal a tech kimondta, hogy a gép
        # vezeték nélkül lóg a hálózaton. Ilyenkor a CSATLAKOZOTT Wi-Fi adapter driverét
        # megtartjuk - kábelnél a beépített LAN-driver átveszi a törölt gyárit, Wi-Finél
        # viszont sok kártyához nincs használható inbox driver, és a gép internet nélkül
        # ragadna, miközben a lánc folytatása pont internetből dolgozna. A "mindent
        # törlünk" alapszabály alóli kivételt itt is a FELHASZNÁLÓ adja meg, ugyanúgy,
        # mint a nyomtató-checkboxnál (lásd CLAUDE.md: nem szabad automatikus,
        # felhasználó nélküli szelektív törlést bevezetni).
        # KÉZI KIVÉTELEK: amit a technikus a megerősítő dialógus jobb oldalán kivett a
        # törlésből. Ez NEM az automatikus szelektív törlés visszahozása (azt a CLAUDE.md
        # tiltja, és jó okkal) - itt minden egyes kivételt a FELHASZNÁLÓ jelölt meg, név
        # szerint, a képernyőn. Ugyanaz az elv, mint a nyomtató-checkboxnál, csak
        # csomag-szinten. Az EREDETI INF-nevet is ellenőrizzük: a listát az előző lábon
        # állította össze a tech, és bár a csomagok azóta nem települtek újra, egy
        # átszámozott oemNN.inf semmiképp ne védjen meg egy másik csomagot.
        keep_list = self._autofix_stats_get('keep_packages') or []
        if keep_list:
            keep_map = {(k.get('published') or '').lower(): (k.get('original') or '').lower()
                        for k in keep_list}
            kept, mismatched = [], []
            for d in drivers:
                pub = (d.get('published') or '').lower()
                if pub not in keep_map:
                    continue
                if keep_map[pub] and keep_map[pub] != (d.get('original') or '').lower():
                    mismatched.append(pub)
                    continue
                kept.append(d)
            if mismatched:
                logging.warning(f"[AUTOFIX-DELETE] {len(mismatched)} kézi kivétel figyelmen kívül hagyva, "
                                f"mert időközben másik csomagé lett a publikált név: {mismatched}")
            if kept:
                kept_keys = {id(d) for d in kept}
                drivers = [d for d in drivers if id(d) not in kept_keys]
                reasons = {(k.get('published') or '').lower(): k.get('reason') for k in keep_list}
                n_soft = sum(1 for d in kept if reasons.get((d.get('published') or '').lower()) == 'software')
                self.emit('task_progress', {'task': task_id, 'log':
                          f'🔒 {len(kept)} db driver kihagyva a törlésből (a fix indításakor választva'
                          + (f'; ebből {n_soft} szoftveres driver a megtartás-kapcsoló szerint' if n_soft else '')
                          + ').\n'})
                for d in kept:
                    why = ('Szoftver-megtartás (kapcsoló)'
                           if reasons.get((d.get('published') or '').lower()) == 'software' else 'Kézi kivétel')
                    logging.info(f"[AUTOFIX-DELETE] {why} - törlésből kizárva: {d.get('published', '?')} "
                                 f"({d.get('original', '?')}) - {d.get('provider', '?')} [{d.get('class', '?')}]")

        wifi_protected_pkgs = []
        if getattr(self, '_autofix_wifi_mode', False):
            wifi_infs, wifi_state = collect_wifi_protection(self._run)
            # Az aktív SSID-t eltesszük: a vész-újracsatlakozás ezt próbálja először.
            # Az aktív SSID-t a LÁNC-ÁLLAPOTBA is elmentjük, nem csak a példányra: a
            # további lábak külön processzek, ott a self-attribútum már üres lenne, és a
            # vész-újracsatlakozás nem tudná, MELYIK hálózathoz kell visszatérni.
            self._autofix_wifi_ssid = wifi_state.get('ssid', '')
            if self._autofix_wifi_ssid:
                self._autofix_stats_set('wifi_ssid', self._autofix_wifi_ssid)
            wifi_skipped = [d for d in drivers if is_wifi_protected(d, wifi_infs)]
            wifi_protected_pkgs = list(wifi_skipped)
            # A megtartott csomag azonosítóit átvisszük a ZÁRÓ lábra (külön processz!):
            # ott derül ki, hogy a lánc közben kapott-e az eszköz újabb Wi-Fi drivert, és
            # ha igen, ez a régi már kivezethető (lásd _replace_old_wifi_driver).
            if wifi_skipped:
                self._autofix_stats_set('wifi_old_driver', [
                    {'published': d.get('published', ''), 'original': d.get('original', ''),
                     'provider': d.get('provider', ''), 'version': d.get('version', '')}
                    for d in wifi_skipped])
            if wifi_skipped:
                wifi_keys = {id(d) for d in wifi_skipped}
                drivers = [d for d in drivers if id(d) not in wifi_keys]
                self.emit('task_progress', {'task': task_id, 'log': f'📶 A Wi-Fi kártya drivere védve a törléstől ({wifi_state.get("adapter") or "Wi-Fi adapter"}) - így a kapcsolat a lánc alatt sem szakad meg.\n'})
                for d in wifi_skipped:
                    logging.info(f"[WIFI-PROTECT] Törlésből kizárva: {d.get('published', '?')} "
                                 f"({d.get('original', '?')}) - {d.get('provider', '?')} [{d.get('class', '?')}]")
            elif wifi_state.get('wifi'):
                # Van Wi-Fi kapcsolat, de a driverét nem tudtuk azonosítani (vagy inbox
                # driveren fut, tehát nincs is third-party csomagja) - ezt ki kell mondani,
                # mert a kapcsolat elvesztésének kockázata a technikusé.
                self.emit('task_progress', {'task': task_id, 'log': '⚠️ A Wi-Fi driver nem azonosítható a törlési listán (lehet, hogy Windows-alapdriveren fut) - a kapcsolat elveszhet a törlés után.\n'})
                logging.warning("[WIFI-PROTECT] Wi-Fi mód bekapcsolva, de a törlési listán nincs "
                                f"az adapterhez tartozó csomag (INF: {wifi_infs or 'ismeretlen'}).")
            # WLAN-profilok mentése: másodlagos háló arra az esetre, ha a kapcsolat
            # mégis elveszne (pl. a driver újraszámozása után árván maradt profil).
            saved = export_wlan_profiles(self._run)
            if saved:
                logging.info(f"[WLAN-BACKUP] {len(saved)} Wi-Fi profil elmentve: {[s['ssid'] for s in saved]}")
                self.emit('task_progress', {'task': task_id, 'log': f'🌐 {len(saved)} Wi-Fi hálózat (jelszóval együtt) megjegyezve a lánc idejére - a mentés a végén törlődik.\n'})
            # A lánc 3-4 felügyelet nélküli újraindítást csinál: ha az ügyfél profilja
            # KÉZI csatlakozásra van állítva, a gép minden boot után hálózat nélkül jön
            # fel, és a lánc megáll - hiába van meg a jelszó. Ezért az aktív hálózatot
            # automatikus csatlakozásra állítjuk.
            if self._autofix_wifi_ssid:
                if wlan_set_autoconnect(self._run, self._autofix_wifi_ssid):
                    self.emit('task_progress', {'task': task_id, 'log': f'📶 A(z) "{self._autofix_wifi_ssid}" hálózat automatikus csatlakozásra állítva, hogy az újraindítások után magától visszakapcsolódjon.\n'})

        total = len(drivers)
        logging.info(f"[AUTOFIX-DELETE] Ténylegesen törlendő csomagok: {total} db.")
        if total > 0:
            # 🌐 Hálózati mentőöv: a Net-driverek exportja törlés előtt - ha a lánc
            # folytatásánál nem lenne internet (a WU/beépített driver nem fedi le a
            # hálózati kártyát), ebből állítjuk vissza őket.
            # A VÉDETT Wi-Fi csomagot is exportáljuk, pedig nem töröljük: ez a
            # visszaállási példány. Ha bármi mégis kilövi (vagy egy későbbi lépés
            # lecseréli és rosszul sül el), csak akkor van honnan visszahozni, ha
            # most elmentettük - a mentés pár másodperc, a hiánya viszont egy
            # internet nélkül maradt ügyfélgép.
            # Közös megszakító MINDEN exportnak ezen a lábon: ha egy beragad, a többi nem
            # indul (terepen 162 × 300 mp lett volna, lásd wu_core.EXPORT_DRIVER_TIMEOUT).
            export_guard = {}
            backed_up = _export_net_driver_backup(self._run, drivers + wifi_protected_pkgs, guard=export_guard)
            if backed_up:
                self.emit('task_progress', {'task': task_id, 'log': f'🌐 {backed_up} db hálózati driver biztonsági mentése kész (vész-visszaállításhoz).\n'})

            # 💾 TELJES MENTÉS A TÖRLÉS ELŐTT (2026-09-17, explicit user decision).
            # NEM automatikus visszaállításra: a fix ugyanúgy nulláról driverez újra
            # (lásd export_drivers_backup docstringjét és a CLAUDE.md "re-driver from
            # ZERO" szabályát). Ez kézi mentsvár a technikusnak - mérve ~233 MB/s, tehát
            # a teljes készlet negyed perc, ami a fix 20-60 perces keretében semmi.
            self.emit('task_progress', {'task': task_id, 'log': '💾 Biztonsági mentés a törlendő driverekről...'})
            saved, saved_mb, saved_sec = export_drivers_backup(
                self._run, drivers, guard=export_guard,
                log=lambda m: self.emit('task_progress', {'task': task_id, 'log': m}))
            if saved:
                self.emit('task_progress', {'task': task_id, 'log':
                          f'   ✅ {saved}/{len(drivers)} csomag elmentve ({saved_mb} MB, {saved_sec:.0f} mp) ide: '
                          f'{_driver_backup_dir()}'
                          # 2026-11-09 (HP ProDesk): 3/4 mentés után is "✅ 3 csomag elmentve" állt.
                          + (f'\n   ⚠️ {len(drivers) - saved} csomagot a Windows nem tudott exportálni - '
                             f'ezekről NINCS mentés (melyik: a naplóban, [DRV-BACKUP]).'
                             if saved < len(drivers) else '')})
                self.emit('task_progress', {'task': task_id, 'log':
                          '   ℹ️ A program ezt magától SOHA nem tölti vissza - ha mégis kellene, '
                          'a mappában lévő INFO.txt leírja, hogyan.\n'})
            else:
                self.emit('task_progress', {'task': task_id, 'log':
                          '   ⚠️ A mentés nem készült el - a törlés ettől függetlenül folytatódik.\n'})
            # A Wi-Fi csomag KÜLÖN mentése is megtörténik, ha az újraépítést kérték: a
            # visszatelepítésnek egyértelmű forrás kell (a netdrv_backup gyökeréből a
            # vezetékes régi csomagját is visszaraknánk - lásd _wifi_backup_dir).
            if getattr(self, '_autofix_rebuild_wifi', False) and wifi_protected_pkgs:
                export_wifi_driver_backup(self._run, wifi_protected_pkgs, guard=export_guard)
            if export_guard.get('hung'):
                self._autofix_export_hung(task_id, export_guard['hung'])
            self.emit('task_progress', {'task': task_id, 'log': f'{total} db third-party driver eltávolítása...\n'})
            # A törlésre kijelölt csomagok listája a lánc-állapotba: a záró láb ebből
            # tudja megmondani, MELYIK csomag nem került vissza a fix végére (a WU nem
            # ismer minden gyári/alkalmazás-drivert - terepen a ViGEmBus és az AMD
            # amdafd.inf némán, örökre eltűnt). Lásd _emit_autofix_summary.
            #
            # ÁTHOZOTT LISTA: ha egy korábbi lánc a törlési fázisban szakadt meg (Mégse,
            # összeomlás), az általa MÁR TÖRÖLT csomagok most nincsenek benne a gép
            # csomaglistájában, tehát a friss lista nem tudna róluk - és a záró jelentésből
            # némán kimaradnának, pedig pont ezek a legveszélyeztetettebbek. Az A láb ezért
            # a régi listát 'carry_pre_packages' néven átmenti (lásd run_autofix).
            carry = self._autofix_stats_get('carry_pre_packages') or []
            # A csomaghoz tartozó ESZKÖZNEVEK is elmennek a lánc-állapotba. Enélkül a záró
            # jelentés nem tudja megkülönböztetni a két gyökeresen más esetet, és terepen
            # (2026-08-05) pont a rosszabbik tanácsot adta: az `ag276qzd2.inf` (AOC monitor)
            # a "nem jött vissza" listára került "dugd be az eszközt / telepítsd újra a
            # programot" tanáccsal - miközben a monitor VÉGIG be volt dugva, ott van az
            # egészség-jelentésben is (monitor.inf-en fut), csak épp sem a WU, sem a
            # katalógus nem ismer hozzá gyári csomagot (a MONITOR\AOCA610 kulcsra négyszer
            # is 0 sor jött). Ha az eszköz JELEN VAN, a teendő a gyártói oldal, nem a
            # bedugás. Egy WMI-lekérdezés, a törlés előtt egyszer.
            # A `drivers` listát ÁT KELL ADNI: a published->original párosítás nélkül a
            # nyomtató-jel néma marad (a spooler az eredeti INF-nevet ismeri), és a
            # nyomtató-csomagok "nem használt"-nak látszanak. Terepen mérve (Dell Latitude
            # 5480, Build 326) a napló ki is mondta, hogy a hívó nem adta át.
            # A teljes besorolásból a `program` (melyik fent lévő program tette fel) és a jelenlévő
            # eszközök AZONOSÍTÓI is feljegyződnek: a záró jelentés ezekből dönti el, hogy egy
            # csomag tényleg „lecserélődött-e, az eszköz működik” (2026-12-05, lásd ott).
            full_usage = collect_driver_usage(self._run, drivers or None, full=True) or {}
            usage = present_device_map(full_usage)
            ids_by_inf = _present_device_ids_by_inf()
            cur_pkgs = []
            for d in drivers:
                if not d.get('original'):
                    continue
                pub = (d.get('published') or '').strip().lower()
                cur_pkgs.append({'original': d.get('original', ''), 'provider': d.get('provider', ''),
                                 'version': d.get('version', ''), 'class': d.get('class', ''),
                                 'devices': usage.get(pub, []), 'device_ids': ids_by_inf.get(pub, []),
                                 'program': (full_usage.get(pub) or {}).get('program'),
                                 'state': (full_usage.get(pub) or {}).get('state'),
                                 'ext_devices': (full_usage.get(pub) or {}).get('ext_devices') or []})
            cur_names = {(p.get('original') or '').strip().lower() for p in cur_pkgs}
            carried = [c for c in carry if (c.get('original') or '').strip().lower() not in cur_names]
            if carried:
                logging.info(f"[AUTOFIX-DELETE] {len(carried)} csomag áthozva egy korábbi, félbeszakadt láncból "
                             f"a 'nem jött vissza' jelentéshez: {[c.get('original') for c in carried]}")
            self._autofix_stats_set('pre_packages', cur_pkgs + carried)

            # ESZKÖZ -> DRIVER PILLANATKÉP A TÖRLÉS ELŐTT. A záró jelentés ebből tudja
            # eldönteni, hogy a fix ROSSZABB állapotban adja-e vissza egy eszközt, mint
            # ahogy kapta: ami gyári driveren futott és a végén Windows-alapdriveren van,
            # az REGRESSZIÓ, akkor is, ha a hibakódja 0.
            #
            # MIÉRT KELL (terepi eset, T580, 2026-08-25): a WU feltette a gyári Synaptics
            # drivert az `ACPI\LEN009B`-re, az eszköz viszont NEM INDULT EL
            # (`CM_PROB_FAILED_START`, a Windows saját setupapi.dev.log-jában), mire a
            # Windows visszaesett az általános `msmouse.inf`-re. Az általános driver
            # hibátlanul elindul, tehát a hibakód 0 lett, és a lánc `✅ Nem maradt
            # hibakódos eszköz`-t jelentett - miközben a tapipad szaggatott és elvesztette
            # a trackinget, mert PS/2-emulációban futott a precíziós út helyett. A
            # hibakód-alapú ellenőrzés ezt elvileg sem tudja elkapni; a "min futott ELŐTTE"
            # összevetés viszont igen.
            try:
                # Az OSZTÁLY is kell: a záró javítás a tárolóvezérlőket/lemezeket SOSEM
                # enumerálja újra (ott a csomópont pillanatnyi eltűnése a futó rendszert
                # vinné el), és ez a mező dönti el, mi az.
                dev_class = {}
                for d in drivers:
                    for used in (usage.get((d.get('published') or '').strip().lower()) or []):
                        dev_class[used.strip().lower()] = (d.get('class') or '')
                snap = self._snapshot_vendor_drivers(drivers, dev_class)
                self._autofix_stats_set('pre_device_drivers', snap)
                logging.info(f"[AUTOFIX] Törlés előtti pillanatkép: {len(snap)} eszköz futott GYÁRI driveren "
                             f"(ezeket vetjük össze a lánc végén).")
            except Exception as e:
                logging.warning(f"[AUTOFIX] Az eszköz-driver pillanatkép nem készült el (a záró "
                                f"regresszió-ellenőrzés kimarad): {e}")
            # MINDEN HIBÁTLANUL MŰKÖDŐ HARDVEREZKÖZ A TÖRLÉS ELŐTT (2026-12-05, explicit user
            # decision: *„csinald meg”*): a záró jelentés név szerint kiírja, ami előtte ment, és a
            # végén eltűnt vagy hibakódos lett - bármi okozta (halott hivatkozás, rossz driver…).
            pre_nodes = None    # a tiszta lap ebből tudja, melyik eszköz melyik INF-en futott
            try:
                from app.win32 import enumerate_device_nodes
                pre_nodes = enumerate_device_nodes()
                ok_devs = working_hardware(pre_nodes)
                self._autofix_stats_set('pre_working_devices', ok_devs)
                bad_devs = faulty_hardware(pre_nodes)
                self._autofix_stats_set('pre_problem_devices', bad_devs)
                logging.info(f"[AUTOFIX] Törlés előtt {len(bad_devs)} hardvereszköz volt hibakódos: "
                             f"{[(d['name'], d['code']) for d in bad_devs]}")
                logging.info(f"[AUTOFIX] Törlés előtt {len(ok_devs)} hardvereszköz működött hibátlanul "
                             f"(a lánc végén összevetjük).")
            except Exception as e:
                logging.warning(f"[AUTOFIX] A működő eszközök pillanatképe nem készült el (a záró "
                                f"összevetés kimarad): {e}")
            deleted_ok = 0
            deleted_names = []  # a sikeresen törölt INF-ek (oemNN.inf) - a tiszta lap ezek eszközeit veszi ki
            stalled_streak = 0
            failed = []     # nem törölhető csomagok (pl. használatban lévő INF) - jelentjük
            deferred = []   # beragadt csomagok - az újraindítás utáni lábon próbáljuk újra
            in_use = []     # "egy telepített eszköz használja" - a fázis végén, szolgáltatás-leállítással
            for i, drv in enumerate(drivers):
                if self._cancel_flag:
                    # MEGSZAKÍTÁS A TÖRLÉSI FÁZISBAN: ez a lánc legkényesebb pontja. A gép
                    # itt FÉLIG lecsupaszított állapotban marad, és a hiba-ág (run_autofix
                    # except) törli a folytató feladatot - vagyis magától SEMMI nem megy
                    # tovább. Ezt ki KELL mondani, különben a szerelő azt hiszi, a Mégse
                    # visszaállított mindent.
                    logging.warning(f"[AUTOFIX-DELETE] Felhasználói megszakítás a törlési fázisban: "
                                    f"{deleted_ok} csomag már törölve, {total - i} érintetlen.")
                    self.emit('task_progress', {'task': task_id, 'log': f'\n❗ MEGSZAKÍTVA a törlési fázisban - {deleted_ok} db driver MÁR TÖRÖLVE lett!'})
                    self.emit('task_progress', {'task': task_id, 'log': '⚠️ A gép jelenleg HIÁNYOS driverekkel fut, és a folyamat magától NEM folytatódik.'})
                    self.emit('task_progress', {'task': task_id, 'log': '👉 TEENDŐ: indítsd újra az 1 kattintásos fixet, hogy a hiányzó driverek visszakerüljenek!'})
                    raise Exception("Magyar_Megszakit_Flag")
                name = drv.get('published', '')
                if not name: continue
                self.emit('task_progress', {'task': task_id, 'log': f'🗑 Törlés ({i+1}/{total}): {name}', 'current': i+1, 'total': total})
                # A közös törlő (drivers_core) - 3010 = siker, de reboot kell; az AutoFix úgyis újraindít.
                # timeout: egy nem válaszoló eszközverem (terepen: Intel RST tárolóvezérlő)
                # különben percekig lógatja a pnputil-t és megakasztja az egész lábat.
                res = drivers_core.delete_driver_package(self._run, name, timeout=DELETE_DRIVER_TIMEOUT)

                # BERAGADT ESZKÖZVEREM: nem őrlünk tovább csomagonként ~1,5-2,5 percet.
                # Ha közben pending-reboot is áll (a tárolóvezérlő törlése után ez a tipikus),
                # az újraindítás bizonyítottan feloldja: a terepi logban ugyanaz a csomag a
                # reboot utáni lábon 0,5 mp alatt törlődött. A 2. egymást követő beragadás
                # akkor is megállít, ha a reboot-jelző valamiért nem áll.
                if drivers_core.delete_stalled(res):
                    stalled_streak += 1
                    # A beragadt csomag MINDIG a "későbbre" listára kerül - akkor is, ha most
                    # továbbmegyünk. E nélkül (terepi futás, Build 224) az iastorhsa_ext.inf
                    # egyszerűen kimaradt: a törlés nem sikerült, a WU meg telepítettként látta,
                    # így az a driver sosem cserélődött ki. Az újraindítás utáni söprésben
                    # viszont 0,5 mp alatt lemegy.
                    deferred.append(drv)
                    self.emit('task_progress', {'task': task_id, 'log': f'⏱️ {name}: az eszköz nem válaszol a törlési kérésre - az újraindítás utánra halasztva.'})
                    if stalled_streak >= 2 or is_reboot_pending(self._run):
                        # NEM indítunk újra itt, és NEM őrlünk tovább: a maradék csomag
                        # mindegyike ugyanígy beragadna (csomagonként ~1,5-2,5 perc). A lánc
                        # úgyis újraindul pár lépéssel lejjebb - a maradékot a KÖVETKEZŐ láb
                        # elején söpörjük be, ahol friss boot után 0,5 mp/csomag (terepen mérve).
                        # A "használatban" csomagok is ide kerülnek: a fázis végi Spooler-kör
                        # ezen az ágon nem fut le, és nélkülük a technikus döntése (töröld)
                        # némán elveszne.
                        pending = deferred + in_use + [d for d in drivers[i + 1:] if d.get('published')]
                        self._autofix_stats_set('pending_deletes', pending)
                        # A beragadt PnP-veremnél egy /remove-device is beragadna (~143 mp/eszköz): a
                        # tiszta lap a következő láb elején, friss boot után fut le.
                        self._defer_clean_slate(pre_nodes, deleted_names, task_id)
                        self.emit('task_progress', {'task': task_id, 'log': f'\n⚠️ A Windows eszközkezelője beragadt (újraindítás nélkül ezek nem távolíthatók el).'})
                        self.emit('task_progress', {'task': task_id, 'log': f'⏭️ A maradék {len(pending)} csomagot NEM erőltetjük most (csomagonként percekbe telne) - az újraindítás után, másodpercek alatt törlődnek.\n'})
                        if failed:
                            self.emit('task_progress', {'task': task_id, 'log': f'ℹ️ {len(failed)} db csomagot nem lehetett eltávolítani:'})
                            for f in failed:
                                self.emit('task_progress', {'task': task_id, 'log': f'   • {f}'})
                        if getattr(self, '_autofix_rebuild_wifi', False) and wifi_protected_pkgs:
                            # 2026-11-03 (terep, ASUS E1504FA): eddig itt végleg elmaradt, és a
                            # záró jelentés sem mondta ki. A mentés a törlés ELŐTT már elkészült,
                            # tehát a következő láb a beragadt törlések befejezése után pótolja
                            # (_finish_pending_wifi_rebuild).
                            self._autofix_stats_set('wifi_rebuild_pending', wifi_protected_pkgs)
                            logging.warning("[WIFI-REBUILD] A beragadt törlés miatt a Wi-Fi driver újraépítése "
                                            "a következő lábra halasztva (wifi_rebuild_pending).")
                            self.emit('task_progress', {'task': task_id, 'log': '⏭️ A Wi-Fi driver teljes újraépítése az újraindítás utánra halasztva (a törlés beragadt) - a beragadt törlések befejezése után pótoljuk.\n'})
                        return 'wedged'
                    continue
                stalled_streak = 0

                if spawn_failed(res):
                    # A folyamat EL SEM INDULT (0xC0000142) - a session szétesett, minden
                    # további törlés garantált no-op lenne. NEM megyünk tovább és NEM
                    # jelentünk sikert: korábban pont ez a néma hamis siker vitte rá a
                    # láncot, hogy 17 nem törölt csomag után "✅ Driverek eltávolítva"-t
                    # írjon ki és újrainduljon (terepi log, Build 218).
                    raise Exception(
                        f"A Windows nem tud több folyamatot indítani (0xC0000142) a(z) {name} törlésénél - "
                        "a rendszer eszközkezelője szétesett vagy leállás alatt van. "
                        "A driver-törlés FÉLBEMARADT. Indítsd újra a gépet, majd futtasd újra az 1 kattintásos fixet!")

                # NEM beragadt, de sikertelen törlés (tipikusan: "legalább egy eszköz
                # használja a megadott INF fájlt"). Eddig ez némán elveszett, és a fázis
                # végén a felhasználó tiszta "✅ Driverek eltávolítva"-t látott, pedig
                # csomagok maradtak vissza - pont az a néma hamis siker, amit a Build 218
                # óta kerülünk. Nem hiba, csak jelentendő tény: a lánc megy tovább.
                if not drivers_core.delete_succeeded(res):
                    # "EGY TELEPÍTETT ESZKÖZ MÉG HASZNÁLJA" - ez nem végleges bukás, hanem
                    # egy megszüntethető akadály. Nyomtató-csomagoknál a használó a
                    # nyomtatósor, amit a Spooler tart életben; a fázis VÉGÉN egyszer
                    # leállítjuk és újrapróbáljuk ezeket (lásd lentebb). Csomagonként
                    # leállítani a szolgáltatást pazarlás és fölösleges kockázat lenne.
                    if drivers_core.delete_blocked_in_use(res):
                        in_use.append(drv)
                        logging.warning(f"[AUTOFIX-DELETE] HASZNÁLATBAN: {name} ({drv.get('original', '')}) - "
                                        f"{drv.get('provider', '?')} [{drv.get('class', '?')}], "
                                        f"returncode={res.returncode} - a fázis végén újrapróbáljuk.")
                        continue
                    failed.append(f"{name} ({drv.get('original', '')})")
                    logging.warning(f"[AUTOFIX-DELETE] SIKERTELEN törlés: {name} ({drv.get('original', '')}) - "
                                    f"{drv.get('provider', '?')} [{drv.get('class', '?')}], returncode={res.returncode}")
                else:
                    deleted_ok += 1
                    deleted_names.append(name)
                    # Törlés = destruktív művelet, a nevének látszania kell a logban (CLAUDE.md).
                    logging.info(f"[AUTOFIX-DELETE] Törölve ({deleted_ok}/{total}): {name} ({drv.get('original', '')}) - "
                                 f"{drv.get('provider', '?')} [{drv.get('class', '?')}]")

            # ================================================================
            # MÁSODIK KÖR: amit "egy telepített eszköz használ" (2026-09-07)
            # ================================================================
            # Terepen (Lenovo, 2026-09-04) négy nyomtató-csomag bukott el így, PEDIG a
            # technikus kifejezetten kikapcsolta a nyomtató-védelmet, tehát törölni akarta
            # őket. A pnputil `/uninstall` része lefutott, csak a csomag maradt bent, mert
            # a nyomtatósort a Spooler szolgáltatás tartja életben.
            #
            # HÁROM SZABÁLY, ami nélkül ez többet ártana, mint használ:
            #  1. A szolgáltatást EGYSZER állítjuk le az egész kötegre, nem csomagonként.
            #  2. A visszaindítás `finally`-ben van, tehát egy kivétel, egy megszakítás
            #     vagy egy törlési hiba után is megtörténik - egy Spooler nélkül
            #     visszaadott gép nem tud nyomtatni, az pedig sokkal rosszabb, mint egy
            #     megmaradt driver-csomag.
            #  3. NEM szűrünk osztályra: amit a technikus törölni akart, azt törölni
            #     akarjuk (CLAUDE.md: a törlésbe soha ne kerüljön új szűrő). A Spoolert
            #     csak akkor állítjuk le, ha tényleg van mit vele nyerni.
            # A 2. kör sem mindenható, és a MÉRT határa is ide tartozik (2026-09-07,
            # ASRock B450M, Build 303): a Spooler LEÁLLT ("The Print Spooler service was
            # stopped successfully."), a törlés mégis ugyanazzal a 0xE000023D kóddal
            # bukott a `prnms009.inf` / `prnms006.inf` csomagokon. Az ok az, hogy ezeket
            # nem a SZOLGÁLTATÁS tartja, hanem a `SWD\PRINTENUM\{...}` nyomtatósor-ESZKÖZ,
            # ami a szolgáltatás leállítása után is bejegyezve marad a PnP-ben. Ez a két
            # csomag a Windows saját virtuális nyomtatója (Print to PDF / XPS Document
            # Writer) - a Windows úgyis visszateszi őket, tehát a megmaradásuk ártalmatlan.
            # Ezért a kör MARAD (ahol tényleg fájl-zárolás az akadály, ott segít), de a
            # bukást nevén nevezzük a technikusnak, nem "jellemzően valami tartja"-ként.
            # NEM megoldás a nyomtatósor-eszköz eltávolítása: az az ügyfél nyomtatóját
            # venné ki a gépből, amit a technikus nem kért - lásd a nyomtató-védelem
            # indoklását a CLAUDE.md-ben.
            # A KÖR MAGA A `drivers_core.retry_in_use_deletes`-ben él, mert a KÉZI törlés
            # is ugyanezt hívja (2026-09-18): két példány előbb-utóbb eltérne, és a két
            # képernyő mást mondana ugyanarról a csomagról.
            still_in_use = []
            if in_use:
                r = drivers_core.retry_in_use_deletes(
                    self._run, in_use,
                    log=lambda m: self.emit('task_progress', {'task': task_id, 'log': m}),
                    check_cancel=lambda: bool(self._cancel_flag),
                    timeout=DELETE_DRIVER_TIMEOUT, log_tag='AUTOFIX-DELETE')
                deleted_ok += len(r['deleted'])
                deleted_names.extend(d.get('published') for d in r['deleted'])
                failed.extend(r['failed'])
                still_in_use = r['still_in_use']

            self._autofix_clean_slate(pre_nodes, deleted_names, boot_chain, boot_detected, task_id)

            logging.info(f"[AUTOFIX-DELETE] Törlési fázis vége: {deleted_ok} sikeres, {len(failed)} sikertelen, "
                         f"{len(deferred)} halasztott (összesen {total} csomag).")
            if failed:
                self.emit('task_progress', {'task': task_id, 'log': f'\nℹ️ {len(failed)} db csomagot nem lehetett eltávolítani (jellemzően használatban lévő eszköz tartja):'})
                for f in failed:
                    self.emit('task_progress', {'task': task_id, 'log': f'   • {f}'})
                if still_in_use:
                    # A KONKRÉT okot mondjuk meg, ne a "jellemzően valami tartja"-t: ezeknél
                    # a nyomtatósor ESZKÖZ-csomópontja tartja a csomagot, ami a Spooler
                    # leállítása után is bejegyezve marad (mérve, lásd fentebb). A szöveg a
                    # magban van, hogy a kézi törlés ugyanezt mondja.
                    self.emit('task_progress', {'task': task_id,
                              'log': drivers_core.in_use_explanation(len(still_in_use))})
                self.emit('task_progress', {'task': task_id, 'log': 'Ez általában nem gond: ezek a driverek maradnak, a folyamat megy tovább.\n'})
            if deferred:
                # Végigértünk, de maradt beragadt csomag - az újraindítás utáni láb söpri be.
                self._autofix_stats_set('pending_deletes', deferred)
                self.emit('task_progress', {'task': task_id, 'log': f'✅ Driverek eltávolítva ({len(deferred)} db az újraindítás után fejeződik be).\n'})
                self._rebuild_wifi_driver_step(wifi_protected_pkgs, task_id)
                return 'ok'
            self.emit('task_progress', {'task': task_id, 'log': '✅ Driverek eltávolítva.\n'})
            self._rebuild_wifi_driver_step(wifi_protected_pkgs, task_id)
        else:
            self.emit('task_progress', {'task': task_id, 'log': '✅ Nincs third-party driver a rendszerben.\n'})
        return 'ok'

    @staticmethod
    def _catalog_skip_text(kihagyott, wrong_pkg_keys):
        """A "korábbi körben már foglalkoztunk vele" kihagyás SZÖVEGE, okonként bontva.
        Visszatérés: (más_gépre_való_db, egyéb_db, képernyő-szöveg). Tiszta függvény.

        MIÉRT KÜLÖN A KÉT OK (2026-09-08, terepen mérve): a kihagyás forrása HÁROM,
        gyökeresen különböző eset, és a régi, egységes szöveg ("egy korábbi körben már
        felment, de az eszköz nem vette át") közülük kettőre VALÓTLAN volt:

          INF-vétó      -> a csomag EL SEM INDULT: letöltés után bizonyítottuk, hogy más
                           gépgyártó változata. SOHA nem "ment fel".
          nem kötött rá -> tényleg felment, csak az eszköz nem vette át.
          már próbáltuk -> egy korábbi láb már foglalkozott vele ebben a láncban.

        Mérve a 2026-09-07-i ASRock-láncban: a kiírt "↷ 2 csomag kihagyva: egy korábbi
        körben már felment..." MINDKÉT tétele INF-vétós Realtek-csomag volt - vagyis a
        mondat pont az ellenkezőjét állította a valóságnak. (Ugyanennek a függvénynek a
        letöltési hibáról szóló kommentje már 2026-09-03 óta "valótlan"-nak nevezi ezt a
        szöveget; csak az INF-vétós ág maradt ki az akkori javításból.)"""
        # A kulcs ugyanaz, amivel a hívó építi a `wrong_pkg_keys`-t: (törzs, előtag nélküli
        # cím) - lásd a katalógus-zárókör 2026-09-26-i indoklását.
        n_wrong = sum(1 for h in (kihagyott or [])
                      if (_device_stem(h.get('pnp_id')), _nb_title(h.get('wu_title')))
                      in (wrong_pkg_keys or set()))
        n_other = len(kihagyott or []) - n_wrong
        okok = []
        if n_wrong:
            okok.append(f'{n_wrong} db esetében már bizonyítottuk, hogy más '
                        f'gépre/alaplapra készült (fel sem telepítettük)')
        if n_other:
            # 2026-10-12, Lenovo 20KG: a 3 tételből az egyik naprakész volt, egy a régi
            # driverén maradt - a "felment, de nem vette át" csak egy esetre igaz.
            okok.append(f'{n_other} db-bal egy korábbi lábban már foglalkoztunk (feltelepült, '
                        f'naprakész volt, vagy az eszköz nem vette át - lásd a lábak tételes mérlegét)')
        return n_wrong, n_other, (f'↷ {len(kihagyott or [])} katalógus-csomag kihagyva - '
                                  + '; '.join(okok) + '. Nem töltjük le újra.')

    def _snapshot_vendor_drivers(self, drivers, dev_class):
        """Melyik eszköz futott GYÁRI driveren a törlés előtt: {PnP: {inf, original, provider, version, class}}.

        Az EREDETI INF-név is kell (2026-12-22): az `oemNN` szám a törlés után mást jelent, a DriverStore
        mappája pedig az eredeti nevet viseli - csak az `oemNN`-nel a záró javítás soha nem találta meg a
        csomagot (terep: Dóra_PC 2026-11-28, HP 830 G8 2026-11-23, „oem16.inf csomag nincs stage-elve”)."""
        by_inf = {(d.get('published') or '').strip().lower(): d for d in drivers or []}
        snap = {}
        for pnp, info in (self._get_installed_driver_info() or {}).items():
            if not info or _is_inbox_driver(info):
                continue
            pkg = by_inf.get((info.get('inf') or '').strip().lower()) or {}
            snap[pnp] = {'inf': info.get('inf') or '', 'original': pkg.get('original') or '',
                         'provider': info.get('provider') or '', 'version': info.get('version') or '',
                         'class': dev_class.get((info.get('name') or '').strip().lower(), '')
                         or pkg.get('class') or ''}
        return snap

    def _wait_pnp_settled(self):
        """`pnputil /scan-devices` után megvárja a most felderített eszközök telepítését (2026-12-22,
        explicit user decision; a fix 10 mp lánconként ~1 perc volt, egy lassan települő eszköznek
        viszont kevés). Ha a sor nem kérdezhető le: a régi 10 mp."""
        state = win32.wait_pnp_idle(max_s=PNP_SETTLE_MAX_SECONDS,
                                    check_cancel=lambda: getattr(self, '_cancel_flag', False))
        if state is None:
            time.sleep(10)
        return state

    def _autofix_remember_wu_ok(self, uid, ok_uids):
        """Egy SIKERESEN felment WU-csomag a lánc-állapotba (`wu_ok_uids`) - hurok-védelem,
        lásd _scan_and_install_wu_sync. Ismeretlen cím (nincs UpdateID) -> nincs teendő."""
        if uid and uid not in ok_uids:
            ok_uids.add(uid)
            self._autofix_stats_set('wu_ok_uids', sorted(ok_uids))

    def _autofix_wu_repeat(self, repeat, devices, installed_info, ok_before, retried, task_id='autofix'):
        """A láncban már SIKERESNEK jelentett, mégis újra felajánlott WU-csomagok sorsa. Visszaadja azokat
        az UpdateID-kat, amelyek most egyszer újra felmehetnek: az eszközük nem kapta meg őket
        (`wu_core.wu_ok_not_taken`), a siker egy KORÁBBI lábon volt, és ez a próba még nem járt nekik."""
        hianyzik = wu_ok_not_taken(repeat, devices, installed_info)
        ujra = {u for u in hianyzik if u in ok_before and u not in retried}
        csoport = {'hurok': [], 'ujra': [], 'ketszer': [], 'most': []}
        for w in repeat:
            u = w.get('UpdateID')
            csoport['hurok' if u not in hianyzik else 'ujra' if u in ujra else
                    'ketszer' if u in retried else 'most'].append(w.get('Title') or u)
        nevek = {k: ', '.join(v[:3]) + (', …' if len(v) > 3 else '') for k, v in csoport.items()}
        logging.warning(f"[AUTOFIX-WU] {len(repeat)} WU-csomag ebben a láncban már SIKERESEN felment, a WU mégis "
                        f"újra felajánlja: hurok-védelem miatt kimarad {csoport['hurok']}; az eszköze nem kapta "
                        f"meg, egyszer újra: {csoport['ujra']}; másodszorra sem kapta meg: {csoport['ketszer']}; "
                        f"ezen a lábon ment fel, újraindítás után dől el: {csoport['most']} | eszközök: "
                        f"{[(d.get('name'), d.get('pnp_id'), d.get('err_code')) for d in hianyzik.values()]}")
        kiirt = self.__dict__.setdefault('_setupapi_logged', set())      # lábanként (folyamatonként) egyszer
        uj = [d for u, d in hianyzik.items() if u not in kiirt][:3]
        kiirt.update(hianyzik)
        if uj:
            log_setupapi_evidence(uj)
        for kulcs, szoveg in (
                ('hurok', '↷ {n} csomag kihagyva: ebben a láncban már sikeresen felment, a Windows Update mégis újra '
                          'felajánlja (újra feltéve sem változna semmi): '),
                ('ujra', '🔁 {n} csomagra a Windows Update korábban sikert jelentett, de az eszköz nem kapta meg - '
                         'egyszer újra feltesszük: '),
                ('ketszer', '⚠️ {n} csomagra a Windows Update kétszer is sikert jelentett, az eszköz mégsem kapta meg - '
                            'harmadszor nem próbáljuk'
                            + (', a katalógusban keresünk hozzá drivert: '
                               if getattr(self, '_autofix_use_catalog', True) else ': ')),
                ('most', '↷ {n} csomag most ment fel, az eszköz az újraindítás után veheti át: ')):
            if csoport[kulcs]:
                self.emit('task_progress', {'task': task_id, 'log':
                          szoveg.format(n=len(csoport[kulcs])) + nevek[kulcs]})
        return ujra

    def _scan_and_install_wu_sync(self, task_id='autofix'):
        max_loops = 4
        total_installed_in_session = 0
        # MI NEM FUTOTT LE ebben a lábban a keresésből (elbukott WU-keresés, nem válaszoló
        # katalógus). A láb zárása ebből dönti el, hogy mondhatja-e: "minden driver fent van"
        # (2026-11-09, HP ProDesk: 0 driver + bukott keresés után "SIKERESEN BEFEJEZŐDÖTT" jött).
        self._autofix_search_gaps = []
        self._autofix_wu_search_failed = False   # -> _autofix_wu_reset_if_failed

        # Kísérlet-számláló UpdateID-nként. A SIKERESEN telepített csomagot a következő
        # körben maga a WU szerver szűri ki (IsInstalled=0), ezért itt csak loop-védelem
        # kell: ami már 2x felajánlódott (tehát legalább egyszer elbukott vagy nem tudott
        # érvényesülni), azt nem próbáljuk tovább. A régi viselkedés (első felajánláskor
        # végleges kizárás) egy átmeneti letöltési hiba után a drivert véglegesen
        # kihagyta a maradék körökből.
        attempt_counts = {}
        # Telepítés-hibával (nem letöltési hibával) bukott UpdateID-k: ezeket NEM próbáljuk
        # újra a következő körökben. Field-seen (Build 214, Dell OptiPlex): 8 driver code=4-gyel
        # bukott, mindegyik ~2,5 perc, és a régi 1-retry politika miatt a 2. kör újra végigment
        # rajtuk (~+20 perc a semmiért). Egy code=4 telepítés-hiba ugyanabban a session-ben
        # gyakorlatilag sosem gyógyul retry-ra; a letöltési hiba (átmeneti hálózat) viszont
        # kaphat egy retry-t az attempt_counts-on keresztül, ezért azt itt nem szűrjük.
        #
        # A lista a LÁNC EGÉSZÉRE él, nem csak erre a lábra: a lábak külön processzek, és
        # amíg ez csak memóriában volt, minden telepítő láb ÚJRA nekifutott ugyanannak a
        # bukott csomagnak (lábanként ~2,5 perc a semmiért). A katalógus-oldalon a
        # 'catalog_no_bind' már pontosan így, az autofix_stats.json-ban őrzi ugyanezt -
        # itt is az a helyes minta. A fájl a lánc végén (és az A lábon) törlődik, tehát
        # egy ÚJ fix újra megpróbálja őket.
        install_failed_uids = set(self._autofix_stats_get('wu_failed_uids') or [])
        if install_failed_uids:
            logging.info(f"[AUTOFIX-WU] {len(install_failed_uids)} korábbi lábon bukott UpdateID kizárva "
                         f"ebből a lábból: {sorted(install_failed_uids)}")
            self.emit('task_progress', {'task': task_id, 'log': f'↷ {len(install_failed_uids)} csomag kihagyva: egy korábbi körben már megbukott a telepítése (nem próbáljuk újra).'})
        # HUROK-VÉDELEM A SIKERES OLDALON (2026-11-24, Dell G15 5530, Build 421): a WU ugyanazt
        # az Intel Display 31.0.101.5382-t minden körben újra felajánlotta, és minden körben
        # "SIKERES"-en felment (a Windows a meglévő, azonos kiadást tartotta) -> "települt
        # valami" -> új láb, elvileg a lábplafonig. Ami a láncban egyszer SIKERESEN felment,
        # azt nem tesszük fel újra: a lánc-állapotban él, mint a bukottaké.
        wu_ok_uids = set(self._autofix_stats_get('wu_ok_uids') or [])
        # ...KIVÉVE, HA AZ ESZKÖZE NEM KAPTA MEG (2026-12-23, ugyanaz a Dell, Build 471): a WUA ugyanerre a
        # csomagra sikert adott, de az UHD Graphics a `display.inf`-en maradt, és a védelem utána minden
        # körben kihagyta. Az ilyen csomag egy KÉSŐBBI lábon (tehát újraindítás után) EGYSZER újra felmehet;
        # `wu_ok_retry` = akinek ez már járt, a telepítés ELŐTT írva.
        wu_ok_before = set(wu_ok_uids)
        wu_ok_retry = set(self._autofix_stats_get('wu_ok_retry') or [])
        # Az attempt_counts SZÁNDÉKOSAN marad lábon belüli: az "egy retry" annak szól, ha
        # egy letöltés átmenetileg elhasal ugyanabban a sessionben. Lábak közt viszont pont
        # az újraindítás a gyógyír (a pending-reboot miatt bukott csomag a friss booton
        # simán felmegy), ezért ott a számlálót nem visszük tovább.
        devices_to_check = []
        watchdog_tripped = False
        # Igaz, ha a kört pending-reboot (vagy sorozatos hiba) miatt szakítottuk meg: ilyenkor
        # a hívó (run_autofix) akkor is újraindít és láncol egy újabb telepítő lábat, ha
        # egyetlen driver sem települt ebben a lábban - a maradék ott fog tisztán felmenni.
        self._autofix_reboot_pending = False
        # WU-KERESÉS A HELYI GYORSÍTÓTÁRBÓL (2026-12-15, explicit user decision; mérve 11 terepi
        # láncon: körönként 1-2 perc online keresés, láncon­ként 4-9 kör). A lábon belüli körök
        # között nincs újraindítás: ha azóta nem jelent meg új eszköz-azonosító, a WU helyi
        # gyorsítótára ugyanazt tudja (wu_core.wu_cache_search_ok). Biztosíték: ha a
        # gyorsítótáras kör "nincs több" eredményt ad, a WU-köröket CSAK egy online megerősítés
        # zárhatja le; az utolsó kör mindig online.
        # Az utolsó WU-kör eszközlistája és telepített-driver állapota, HA az a kör semmit nem
        # telepített (a „nincs több” kilépés): a katalógus-zárókör ezt használja újra, mert
        # közte és a zárókör között semmi nem változtat a gépen (2026-12-16, explicit user
        # decision: ugyanazt ne kérdezze le feleslegesen; terep: Dell G15, lábanként 2 WMI-
        # lekérdezés másodpercekkel a WU-kör ugyanilyen lekérdezései után).
        clean_snapshot = None
        # KÉRT, DE LE NEM JÖTT / EL SEM INDULT WU-csomagok: UpdateID -> cím (2026-12-22). Ami a láb
        # végéig itt marad, arról nem mondhatjuk, hogy "minden driver fent van" - `_autofix_search_gaps`.
        # Kikerül innen, ha egy későbbi kör felteszi, bizonyítottan megbukik a TELEPÍTÉSE (az a saját
        # listáján él: wu_failed_uids), vagy egy online keresés már nem ajánlja.
        wu_missing = {}
        wu_online_sig = None          # az utolsó SIKERES online keresés eszköz-azonosítói
        wu_confirm_online = False     # a következő kör kötelezően online (megerősítés)

        for loop_idx in range(1, max_loops + 1):
            if getattr(self, '_cancel_flag', False):
                break
            self.emit('task_progress', {'task': task_id, 'log': f'\n--- DRIVER KERESÉS KÖR: {loop_idx} / {max_loops} ---'})
            round_inst = None
            self.emit('task_progress', {'task': task_id, 'log': 'Új eszközök szkennelése PnP Util-lal...', 'indeterminate': True})
            self._run(['pnputil', '/scan-devices'])
            self._wait_pnp_settled()
            self.emit('task_progress', {'task': task_id, 'log': 'Hivatalos driverek keresése és egyeztetése (Windows Update). Ez percekig is eltarthat...'})

            # Eszköz-lekérdezés és párosítás a KÖZÖS magból (_filter_wu_scan_devices +
            # _match_wu_updates_to_devices) - pontosan ugyanaz fut, mint a manuális
            # hardver-szkennelésnél, ne ide írj szűrési/párosítási logikát!
            pnp_data = self._query_pnp_devices()
            if pnp_data is None:
                # NEM "0 eszköz, minden telepítve": a lekérdezés bukott el. A WU-körök itt
                # lezárulnak, a katalógus-zárókör újra megpróbálja a lekérdezést.
                self.emit('task_progress', {'task': task_id, 'log': '⚠️ A Windows eszközlistája most nem kérdezhető le (WMI nem válaszolt) - a Windows Update-egyeztetés ebben a körben kimarad.'})
                self._autofix_search_gaps.append(
                    'az eszközlista nem volt lekérdezhető, a Windows Update-egyeztetés kimaradt')
                break
            devices_to_check = _filter_wu_scan_devices(pnp_data)
            # TÁROLÓVEZÉRLŐ-KAPU: a fix indításakor bejelölt engedély nélkül a
            # SCSIAdapter/HDC/DiskDrive eszközök NEM kerülnek a WU-egyeztetésbe. Enélkül
            # az AutoFix felügyelet nélkül tett fel NVMe/AHCI vezérlődrivert, miközben a
            # katalógus-ágakon ugyanez tiltva volt (lásd wu_core.filter_autofix_risky_devices).
            devices_to_check, risky_skipped = filter_autofix_risky_devices(
                devices_to_check,
                allow_storage=getattr(self, '_autofix_allow_storage', False),
                allow_firmware=getattr(self, '_autofix_allow_firmware', False))
            # >>> EZ A SOR 2026-09-21 ÓTA CSAK A NAPLÓBA MEGY, A KÉPERNYŐRE NEM. <<<
            # A KÉZI SZKENBŐL a felhasználó már 2026-09-03-án kivetette (*"azt se írja ki
            # nekem h a tároló és firmware driverek kihagyva, senkit se érdekel minek van
            # ott"*), az AutoFix köreiből viszont NEM - és ott lábanként, körönként újra
            # kimegy. Terepen mérve (Dell Latitude 5480, Build 326): 22 ilyen sor az 538
            # képernyő-sorból, és EGYETLEN döntést sem magyaráz, amit bárki meghozott
            # volna: 2026-09-02 óta ez a program rögzített szabálya, nincs hozzá kapcsoló.
            # Ugyanaz a hibaosztály, mint a "gyártói kártyák" és a "jelölőnégyzet"
            # szövegeknél: egy döntés megszűnt, de nem minden példányát írtuk át.
            # AMI MEGMARAD: a záró jelentés EGYSZER, NEVESÍTVE kiírja ugyanezt
            # (`_emit_driver_health`: "🛡️ N eszköz ... mert tároló- vagy firmware-eszköz:
            # <nevek>"), ott ugyanis a technikus a lánc végén áll, és az a "mi maradt"
            # pillanata - nem egy percenként visszatérő figyelmeztetés.
            for _label, _items in risky_skipped.items():
                if _items:
                    logging.info(f"[AUTOFIX-WU] {len(_items)} {_label}-eszköz kihagyva "
                                 f"(rögzített szabály, nem kapcsoló): "
                                 f"{[d.get('name') for d in _items]}")

            self.emit('task_progress', {'task': task_id, 'log': f'✅ {len(devices_to_check)} hardverelem azonosítva. Egyeztetés...'})
            # A _search_wu_api HÁROM külön kimenetelt ad, és ezeket NEM szabad összemosni:
            #   None -> a keresés ELBUKOTT (5 perces időtúllépés vagy WUA hiba),
            #   []   -> a keresés lefutott, de a szerver nem ajánl semmit,
            #   [..] -> vannak találatok.
            # A régi `or []` a None-t üres listává mosta, és a lenti "nincs találat" ág
            # ilyenkor azt írta ki, hogy "Minden elérhető driver telepítve!" - vagyis egy
            # döglött WU Agent után a felhasználó (és a terepi log) SIKERT látott. Ez a
            # legrosszabb fajta hiba: néma, és pont az ellenkezőjét állítja a valóságnak.
            wu_from_cache = (loop_idx < max_loops and not wu_confirm_online
                             and wu_cache_search_ok(wu_online_sig, pnp_data))
            wu_confirm_online = False
            if wu_from_cache:
                logging.info(f"[AUTOFIX-WU] A(z) {loop_idx}. kör a WU helyi gyorsítótárából keres: a lábon "
                             f"belül már volt online keresés, és azóta nem jelent meg új eszköz-azonosító.")
            # A két KIEGÉSZÍTŐ keresés (opcionális, elrejtett) lábanként EGYSZER, az első körben fut
            # (2026-12-22, explicit user decision; mérve 8,3 + 8,3 mp egy 11,3 mp-es alap-keresés
            # mellett, 73 terepi keresésből 73-szor 0 találat). Nem marad ki semmi: 2. kör csak akkor
            # van, ha az 1. telepített (vagy próbált) valamit, telepítés után pedig új láb jön, ami
            # az első körében újra megkérdezi. SZÁNDÉKOSAN nem gyorsítótárból.
            extras = {} if loop_idx == 1 else {'extras': False}
            wu_search_raw = (self._search_wu_api(online=False, **extras) if wu_from_cache
                             else self._search_wu_api(**extras))
            if wu_from_cache and wu_search_raw is None:
                logging.warning(f"[AUTOFIX-WU] A gyorsítótáras WU-keresés elbukott a(z) {loop_idx}. körben - "
                                f"ugyanez online.")
                wu_from_cache = False
                wu_search_raw = self._search_wu_api(**extras)
            if not wu_from_cache and wu_search_raw is not None:
                wu_online_sig = pnp_id_signature(pnp_data)
            wu_search_failed = wu_search_raw is None
            wu_results = wu_search_raw or []
            if wu_missing and not wu_from_cache and not wu_search_failed:
                offered = {w.get('UpdateID') for w in wu_results}
                for uid in [u for u in wu_missing if u not in offered]:
                    logging.info(f"[AUTOFIX-WU] A korábban le nem jött csomagot a WU már nem ajánlja: {wu_missing.pop(uid)}")
            # ELREJTETT driver-frissítések: nem telepítjük (szándékos blokkolás lehet), de a
            # láncban is kimondjuk - körönként csak az elsőnél, hogy ne ismétlődjön.
            _hid = getattr(self, '_wu_hidden', None) or []
            if _hid and loop_idx == 1:
                self.emit('task_progress', {'task': 'autofix', 'log':
                    f"🙈 {len(_hid)} driver-frissítés el van rejtve a Windows Update-ben (valaki "
                    f"korábban letiltotta, ezért nem telepítjük): "
                    + ', '.join(h['title'] for h in _hid[:5]) + (', …' if len(_hid) > 5 else '')})
            if wu_search_failed:
                self._autofix_wu_search_failed = True
                # A KONKRÉT HIBAKÓD A KÉPERNYŐRE IS KIMEGY (2026-09-07): eddig minden
                # WU-bukás ugyanazt az "időtúllépés vagy WUA hiba" mondatot kapta, pedig
                # a kettő teljesen más teendőt jelent, és a kód a stderr-ben ott volt.
                code, hint = getattr(self, '_wu_search_error', ('', '')) or ('', '')
                logging.warning(f"[AUTOFIX-WU] A WU keresés elbukott a(z) {loop_idx}. körben "
                                f"({code or 'nincs hibakód'}{(' - ' + hint) if hint else ''}) - "
                                f"a kör a katalógus-zárókörrel folytatódik.")
                if code:
                    self.emit('task_progress', {'task': task_id, 'log':
                              f'\n⚠️ A Windows Update elutasította a keresést - hibakód: {code}'
                              + (f'\n   ({hint})' if hint else '')})
                else:
                    self.emit('task_progress', {'task': task_id, 'log': '\n⚠️ A Windows Update nem válaszolt (időtúllépés vagy hibás WU-ügynök).'})
                self.emit('task_progress', {'task': task_id, 'log': 'A WU-ból most NEM tudunk drivert telepíteni - áttérés a Microsoft Update Catalog keresésre.'})
            else:
                logging.info(f"[AUTOFIX-WU] A(z) {loop_idx}. kör WU keresése lefutott: {len(wu_results)} nyers találat.")

            installed_info = round_inst = self._get_installed_driver_info()
            repeat = [w for w in (wu_results or []) if w.get('UpdateID') in wu_ok_uids]
            wu_retry_uids = (self._autofix_wu_repeat(repeat, devices_to_check, installed_info, wu_ok_before,
                                                     wu_ok_retry, task_id) if repeat else set())
            exclude_uids = ({uid for uid, c in attempt_counts.items() if c >= 2} | install_failed_uids
                            | (wu_ok_uids - wu_retry_uids))
            matches = _match_wu_updates_to_devices(wu_results, devices_to_check, exclude_uids=exclude_uids)

            # DOWNGRADE-VÉDELEM (közös mag: wu_core._filter_wu_downgrades): a WU néha a
            # telepítettnél RÉGEBBI csomagot ajánl (pl. friss gyári NVIDIA driver után) -
            # hibátlan eszközön az ilyet kihagyjuk, hibakódos eszközön sosem szűrünk.
            wu_by_uid = {w.get('UpdateID'): w for w in wu_results if w.get('UpdateID')}
            # FIRMWARE-KAPU csomag-szinten is: egy firmware-csomag nem feltétlenül a
            # `Firmware` OSZTÁLYÚ eszközhöz párosul (SSD-firmware a tárolóvezérlőhöz,
            # dokkoló-firmware egy USB-eszközhöz), ezért az eszközszűrő nem elég.
            matches, fw_skipped = filter_firmware_updates(
                matches, wu_by_uid, getattr(self, '_autofix_allow_firmware', False))
            for d in fw_skipped:
                self.emit('task_progress', {'task': task_id, 'log': f'🛡️ [KIHAGYVA] {d["title"]} - {d["reason"]}'})
            extensions = (installed_extensions() + (self._autofix_stats_get('wu_ok_ext') or [])
                          if any(is_extension_update(wu_by_uid.get(m.get('uid'))) for m in matches) else [])
            matches, downgrades = _filter_wu_downgrades(matches, wu_by_uid, installed_info, extensions)
            for d in downgrades:
                self.emit('task_progress', {'task': task_id, 'log': f'[KIHAGYVA] {d.get("label", "Downgrade-védelem")}: {d["title"]} - {d["reason"]}'})

            # CSAK A LEGÚJABB VERZIÓ csomagcsaládonként (közös mag: _filter_wu_older_duplicates).
            # A WU a teljes csomag-történetet felajánlja (terepen 10 db iigd_ext Intel UHD 630
            # Extension 2018-tól), amiből régen mind fel is települt - feleslegesen.
            matches, older_dups = _filter_wu_older_duplicates(matches, wu_by_uid)
            if older_dups:
                self.emit('task_progress', {'task': task_id, 'log': f'📦 {len(older_dups)} db elavult verzió kihagyva (csomagcsaládonként csak a legújabb települ).'})
                for d in older_dups:
                    logging.debug(f"[AUTOFIX] Régebbi verzió kihagyva: {d['title']} - {d['reason']}")

            # (2026-09-27 és 2026-12-22 között itt a WU-csomagok HALASZTÁSA állt, ha a katalógusban
            #  ugyanabból újabb volt. VISSZAVONVA, explicit user decision: „nem feltétlen kell a legujabb
            #  driver … inkabb legyen mindenen egy driver”. Mérve: 10 terepi láncból 10-ben lefutott, egy
            #  HP-n 7 driver várt rá 9 percet, és ha a katalógus csomagja nem kötött rá, a WU-csomag
            #  elveszhetett. Ne tedd vissza: docs/terep/lanc-autofix.md, grep: `2026-12-22`.)

            matched_updates = [m['uid'] for m in matches]
            for uid in matched_updates:
                attempt_counts[uid] = attempt_counts.get(uid, 0) + 1
            if wu_retry_uids.intersection(matched_updates):
                wu_ok_retry.update(wu_retry_uids.intersection(matched_updates))
                self._autofix_stats_set('wu_ok_retry', sorted(wu_ok_retry))

            if not matched_updates and wu_from_cache:
                # A gyorsítótár szerint nincs több - ezt egy ONLINE keresésnek kell megerősítenie,
                # mielőtt a WU-körök lezárulnak (az utolsó kör mindig online, tehát van rá hely).
                logging.info(f"[AUTOFIX-WU] A gyorsítótáras keresés ({loop_idx}. kör) szerint nincs több "
                             f"telepíthető WU-driver - a lezárás előtt online megerősítjük.")
                wu_confirm_online = True
                continue
            if not matched_updates:
                # A megfogalmazás attól függ, MIÉRT nincs találat - egy elbukott keresésre
                # nem szabad "minden telepítve"-t írni (lásd a wu_search_failed ágat fent).
                if wu_search_failed:
                    self.emit('task_progress', {'task': task_id, 'log': '⚠️ A Windows Update keresés nem adott eredményt (nem válaszolt) - a WU-s driverek egy része HIÁNYOZHAT.'})
                    self.emit('task_progress', {'task': task_id, 'log': 'A katalógus-zárókör még megpróbálja pótolni; utána érdemes kézi szkennelést futtatni a "Driver Keresés és Telepítés" menüben.'})
                    logging.warning("[AUTOFIX-WU] A kör WU-találat nélkül zárul, mert a keresés elbukott (NEM azért, mert minden telepítve van).")
                    self._autofix_search_gaps.append(
                        f"a Windows Update keresése elbukott ({code or 'nem válaszolt'})")
                elif wu_missing:
                    self.emit('task_progress', {'task': task_id, 'log':
                              f'⚠️ {len(wu_missing)} Windows Update-csomag most nem jött le - a következő kör újra megpróbálja: '
                              + ', '.join(list(wu_missing.values())[:4]) + (', …' if len(wu_missing) > 4 else '')})
                    logging.warning(f"[AUTOFIX-WU] A WU-körök lezárulnak, de {len(wu_missing)} kért csomag nem jött le: "
                                    f"{list(wu_missing.values())}")
                else:
                    self.emit('task_progress', {'task': task_id, 'log': '✅ Szerveren nincs újabb valós illesztőprogram.'})
                    self.emit('task_progress', {'task': task_id, 'log': 'A Windows Update minden ajánlata telepítve, a WU-keresés lezárul.'})
                    logging.info("[AUTOFIX-WU] A WU keresés lefutott és nem ajánl több drivert - a WU körök lezárulnak.")
                clean_snapshot = (pnp_data, round_inst)   # ez a kör semmit nem telepített
                break

            self.emit('task_progress', {'task': task_id, 'log': f'✅ Telepítendő driverek száma: {len(matched_updates)}'})

            # A kör ELŐTTI csomaglista a "sikertelen" telepítések utóellenőrzéséhez
            # (verify_failed_installs): a WUA orcFailed(4)-et ad olyan csomagokra is,
            # amelyeket a PnP közben rendben letett a DriverStore-ba.
            # None = a lista nem kérdezhető le: ilyenkor az utóellenőrzés kimarad, különben
            # az üres "előtte" lista miatt MINDEN bukott csomag "felkerültnek" látszana.
            pkgs_before, _why = self._driver_list_checked()
            # Melyik kért csomaggal mi lett, UpdateID szerint (a cím nem azonosít, lásd ott).
            book = WuInstallLog((m['uid'], m['title']) for m in matches)
            consecutive_failures = 0
            reboot_pending = False
            check_reboot_after_line = False
            # Amíg a szkript nem mond róla mást, minden kért csomag "nem jött le".
            wu_missing.update({m['uid']: m['title'] for m in matches})
            script_error, script_ended = None, False

            def _remember_ok(uid):
                """Felment csomag a lánc-állapotba, akkor is, ha ezt csak az utóellenőrzés igazolta."""
                self._autofix_remember_wu_ok(uid, wu_ok_uids)
                if uid and is_extension_update(wu_by_uid.get(uid)):
                    dev = next((m.get('device') for m in matches if m.get('uid') == uid), None) or {}
                    self._autofix_stats_set('wu_ok_ext', (self._autofix_stats_get('wu_ok_ext') or [])
                                            + [extension_from_offer(wu_by_uid[uid], dev)])

            def _settle(kind, title):
                """Egy csomag sorsa eldőlt (felment / a telepítése bukott el): nem hiányzik többé."""
                uid = book.add(kind, title)
                wu_missing.pop(uid, None)
                if kind == 'ok':
                    _remember_ok(uid)

            def _abort_check():
                """Az _iter_process_lines soronként hívja. A (PowerShell-es, ~0,5 mp)
                pending-reboot lekérdezés CSAK telepítési hiba után fut le: az az egyetlen
                jel, ami a "mérgezett session"-t bizonyítja. Ha ilyenkor áll a reboot-jelző,
                a maradék csomag is darabonként ~2,5 perc után hamis hibát adna - kör vége."""
                nonlocal reboot_pending, check_reboot_after_line
                if check_reboot_after_line:
                    check_reboot_after_line = False
                    if is_reboot_pending(self._run):
                        reboot_pending = True
                return _install_abort_reason(consecutive_failures, reboot_pending)

            # A telepítő script a KÖZÖS _build_wu_install_ps-ből jön - ugyanaz, mint a
            # manuális telepítésnél, csak itt a kör összes párosított UpdateID-jával fut.
            install_ps = _build_wu_install_ps(target_uids=matched_updates)
            logging.debug(f"[CMD] Popen futtatása: {install_ps[:300]}...")
            process = subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", install_ps],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                startupinfo=self._si, creationflags=self._nw)

            # A sorokat a KÖZÖS _iter_process_lines olvassa (wu_core): cancel-ellenőrzés
            # fél másodpercenként + watchdog (30 perc néma folyamat leölve). A régi
            # közvetlen stdout-olvasás beragadt WU-keresésnél örökre blokkolt.
            aborted_reason = None
            try:
                for line in _iter_process_lines(
                        process, self._run,
                        cancel_check=lambda: getattr(self, '_cancel_flag', False),
                        abort_check=_abort_check,
                        # A watchdog-hosszabbítás ne legyen néma: egy 30+ perces, de HALADÓ
                        # telepítésnél a technikus lássa, hogy a program vár, nem fagyott le.
                        on_notice=lambda msg: self.emit('task_progress', {'task': task_id, 'log': msg})):
                    # A közös script kimeneti protokollja (INIT/SEARCH/UID/FOUND/SKIP/TOTAL/DLONE/
                    # INSTONE/OK/OKRB/FAIL/EMPTY/DONE/ERROR) - lásd _build_wu_install_ps docstring.
                    if line.startswith("UID:"):
                        book.start(line[4:].strip())
                    elif line.startswith("TOTAL:"):
                        self.emit('task_progress', {'task': task_id, 'log': '--- LETÖLTÉS ÉS TELEPÍTÉS ---'})
                    elif line.startswith("DLONE:"):
                        self.emit('task_progress', {'task': task_id, 'log': f'[LETOLTES] {line[6:].strip()}'})
                    elif line.startswith("INSTONE:"):
                        self.emit('task_progress', {'task': task_id, 'log': f'[TELEPITES] Telepítés alatt: {line[8:].strip()}'})
                    elif line.startswith("OKRB:"):
                        # Sikeres, újraindítás-igényes - az AutoFix lánc úgyis reboot-tal folytatódik.
                        # SZÁNDÉKOSAN nem szakítjuk meg itt a kört, pedig ilyenkor már áll a
                        # pending-reboot jelző: a terepi logban az OKRB-s Display driver UTÁN
                        # még három csomag simán felment. Amíg sikerülnek a telepítések, megyünk
                        # tovább; a megszakítás jele a HIBA (lásd a FAIL ágat), nem a reboot-igény.
                        total_installed_in_session += 1
                        consecutive_failures = 0
                        _settle('ok', line[5:].strip())
                        self.emit('task_progress', {'task': task_id, 'log': f'[OK] SIKERES (újraindítás után él): {line[5:].strip()}'})
                    elif line.startswith("OK:"):
                        total_installed_in_session += 1
                        consecutive_failures = 0
                        _settle('ok', line[3:].strip())
                        self.emit('task_progress', {'task': task_id, 'log': f'[OK] SIKERES: {line[3:].strip()}'})
                    elif line.startswith("FAIL:"):
                        fail_text = line[5:].strip()  # pl. "[kód=4] Intel..." vagy "[LETÖLTÉS HIBA] ..."
                        # A telepítés-hibás címeket csak GYŰJTJÜK; hogy tényleg hiba volt-e,
                        # a kör után a DriverStore dönti el (book.confirm_failed) - a WUA
                        # ugyanis hamis orcFailed(4)-et is ad ténylegesen felkerült csomagra.
                        # A letöltési hiba átmeneti lehet, azt az attempt_counts 1-retry-ja fedi.
                        if 'LETÖLTÉS HIBA' not in fail_text:
                            _settle('failed', re.sub(r'^\[[^\]]*\]\s*', '', fail_text))
                            consecutive_failures += 1
                            check_reboot_after_line = True
                        self.emit('task_progress', {'task': task_id, 'log': f'[HIBA] SIKERTELEN: {fail_text}'})
                    elif line.startswith("EMPTY:"):
                        script_ended = True
                        self.emit('task_progress', {'task': task_id, 'log': f'[FIGYELMEZTETES] {line[6:].strip()}'})
                    elif line.startswith("ERROR:"):
                        script_error = line[6:].strip() or 'ismeretlen hiba'
                        logging.error(f"[AUTOFIX-WU] PowerShell hiba: {script_error}")
                        self.emit('task_progress', {'task': task_id, 'log': f'[HIBA] {line[6:].strip()}'})
                    elif line.startswith("DONE:"):
                        script_ended = True
                        self.emit('task_progress', {'task': task_id, 'log': f'--- {line[5:].strip()} ---'})
                    elif line.startswith("FOUND:"):
                        # Csak gyűjtjük: a kör végén ebből derül ki, ha egy KÉRT csomag
                        # nem került be a telepítési listába (book.unoffered).
                        book.add('found', line[6:].strip())
                    elif log_wu_result_line(line):
                        pass  # eredménykód + HResult, csak a naplóba
                    elif line.startswith("INIT:") or line.startswith("SEARCH:") or line.startswith("SKIP:"):
                        pass  # protokoll-sorok, a kör elején már kiírtuk az összesítést
                    else:
                        self.emit('task_progress', {'task': task_id, 'log': line})
            except WuProcessAborted as ab:
                aborted_reason = ab.reason
                if ab.reason == 'cancel':
                    self.emit('task_progress', {'task': task_id, 'log': '\n❗ Megszakítva!'})
                    raise Exception("Magyar_Megszakit_Flag")
                elif ab.reason == 'reboot':
                    # A gép pending-reboot állapotba került (jellemzően egy tárolóvezérlő /
                    # chipset driver telepítése után). Innentől a WUA minden további
                    # csomagra ~2,5 perc várakozás után hamis hibát adna - kör vége.
                    self.emit('task_progress', {'task': task_id, 'log': '\n🔄 A rendszer újraindítást igényel - a maradék driver ebben az állapotban nem tud rendesen települni.'})
                    self.emit('task_progress', {'task': task_id, 'log': 'A telepítés az újraindítás után automatikusan folytatódik!'})
                elif ab.reason == 'failstreak':
                    self.emit('task_progress', {'task': task_id, 'log': f'\n⚠️ {WU_MAX_CONSECUTIVE_FAILURES} egymást követő telepítési hiba - a Windows Update ebben az állapotban nem tud tovább dolgozni.'})
                    self.emit('task_progress', {'task': task_id, 'log': 'Újraindítás után újrapróbáljuk a maradékot!'})
                else:
                    # Watchdog: a WU telepítő 30 percig néma volt. Nincs értelme újabb WU
                    # körnek (az is beragadna) - kilépünk a körökből, jöhet a katalógus-zárókör.
                    watchdog_tripped = True
                    self._autofix_search_gaps.append(
                        'a Windows Update telepítője 30 percig nem adott életjelet, ezért leállítottuk')
                    self.emit('task_progress', {'task': task_id, 'log': '\n[HIBA] A WU telepítő 30 percen át nem adott életjelet - a watchdog leállította. Áttérés a katalógus-keresésre...'})
            finally:
                # A WU telepítője nem a `_run`-on át fut, ezért a csomaglista gyorsítótárát (120 mp) nem dobta el
                # semmi: az utóellenőrzés a telepítés ELŐTTI listát kapta vissza, és egy felment csomagot is
                # véglegesen kizárt (2026-12-28, HP 830 G8: `HP Inc. - Extension - 1.6.856.0`, 7 mp-es lista).
                drivers_core.drop_driver_list_cache(self)

            # --- ELTŰNT CSOMAGOK: amit kértünk, de a script már nem talált meg ---
            # E nélkül a "Telepítendő driverek száma: 3" után némán 2 települt (terepi log).
            # Egy hibával (ERROR) vagy zárósor (DONE/EMPTY) nélkül leállt szkript után a hiányzó
            # csomag NEM "már telepített": nem tudjuk, mi lett vele, a `wu_missing`-ben marad.
            if not aborted_reason and not script_error and not script_ended:
                script_error = 'a telepítő szkript zárósor nélkül leállt'
                logging.error(f"[AUTOFIX-WU] {script_error} (rc={getattr(process, 'returncode', '?')})")
                self.emit('task_progress', {'task': task_id, 'log': '⚠️ A Windows Update telepítője idő előtt leállt - a következő kör újra megpróbálja.'})
            if not aborted_reason and not script_error:
                for u in book.unoffered():
                    wu_missing.pop(u, None)
                    self.emit('task_progress', {'task': task_id, 'log': f'[KIHAGYVA] {book.titles[u]} - a Windows Update már telepítettként látja, nincs mit telepíteni.'})

            # --- KÖR UTÁNI UTÓELLENŐRZÉS: mi bukott el VALÓJÁBAN? ---
            # A WUA hamis orcFailed(4)-et is ad olyan csomagra, amit a PnP közben rendben
            # letett a DriverStore-ba (terepen mind a 8 "bukott" driver felkerült). Amit a
            # csomaglista igazol, az siker: beleszámít, és NEM kerül a végleges tiltólistára.
            round_failed = list(book.failed)
            if round_failed:
                verified = (book.confirm_failed(pkgs_before, self._get_third_party_drivers())
                            if pkgs_before is not None else [])
                if verified:
                    total_installed_in_session += len(verified)
                    self.emit('task_progress', {'task': task_id, 'log': f'\nℹ️ Utóellenőrzés: {len(verified)} "sikertelen" driver valójában FELKERÜLT a rendszerre (a Windows Update jelentése félrevezető volt):'})
                    for u in verified:
                        _remember_ok(u)      # nélküle egy újra felajánlott, felment csomag a következő körben kizárt lenne
                        self.emit('task_progress', {'task': task_id, 'log': f'   ✅ {book.titles[u]}'})
                # PENDING-REBOOT KEGYELEM: a pending-reboot miatt megszakadt kör utolsó
                # bukott csomagja nem a saját hibájából bukott - nem tiltjuk ki véglegesen,
                # a gyógyír rá pont az az újraindítás, ami közvetlenül utána következik.
                # A szabály és a terepi bizonyíték a közös magban: wu_core.pending_reboot_victim.
                reboot_victim = pending_reboot_victim(round_failed, aborted_reason)
                newly_failed = []
                for fuid in book.failed:              # az igazoltak már nincsenek benne
                    title = book.titles[fuid]
                    if fuid == reboot_victim:
                        logging.info(f"[AUTOFIX-WU] NEM kizárva (a pending-reboot miatt megszakadt kör "
                                     f"utolsó csomagja, újraindítás után újrapróbáljuk): {title}")
                        self.emit('task_progress', {'task': task_id, 'log': f'↻ {title} - az újraindítás után újrapróbáljuk (ez a hiba a reboot-váró állapot miatt jött).'})
                        continue
                    install_failed_uids.add(fuid)
                    newly_failed.append((title, fuid))
                if newly_failed:
                    # A KÖVETKEZŐ LÁBNAK is szólnia kell róla (külön processz!) - lásd a
                    # install_failed_uids inicializálását a metódus elején.
                    self._autofix_stats_set('wu_failed_uids', sorted(install_failed_uids))
                    for t, u in newly_failed:
                        logging.warning(f"[AUTOFIX-WU] Véglegesen kizárt (telepítés-hiba, utóellenőrzés sem igazolta): {t} [{u}]")

            if aborted_reason in ('reboot', 'failstreak'):
                # A hívó (run_autofix) ebből tudja, hogy akkor is újra kell indítani és
                # láncolni a következő telepítő lábat, ha 0 driver települt ebben a körben.
                self._autofix_reboot_pending = True
                break
            if aborted_reason == 'hang':
                break

        if wu_missing:
            names = list(wu_missing.values())
            logging.warning(f"[AUTOFIX-WU] {len(names)} kért WU-csomag a láb végéig nem települt (letöltési "
                            f"hiba vagy félbeszakadt telepítő): {names}")
            self._autofix_search_gaps.append(f"{len(names)} Windows Update-csomag nem jött le vagy nem települt ("
                                             + ', '.join(names[:3]) + (', …' if len(names) > 3 else '') + ')')

        # --- KATALÓGUS-ZÁRÓKÖR ---
        # A WU API után a Microsoft Update Catalog-ot is ráengedjük a MÉG MINDIG hibakódos
        # (driver nélküli / hibás) eszközökre - a manuális szken hibrid kiegészítésének
        # AutoFix-megfelelője. Korábban az AutoFix kizárólag WU-ból dolgozott, és ha a WU
        # nem adott semmit egy eszközre, az hibásan maradt, pedig a katalógusban lett
        # volna driver. A már-telepített verzió-szűrő (a _catalog_find_driver-ben)
        # garantálja, hogy a lánc nem pörög végtelenségig ugyanazon a csomagon.
        # Pending-reboot állapotban a katalógus-telepítés is ugyanabba a falba futna
        # (és percekbe kerülne) - kihagyjuk, az újraindítás utáni láb újra nekifut.
        if getattr(self, '_autofix_reboot_pending', False):
            self.emit('task_progress', {'task': task_id, 'log': 'ℹ️ Katalógus-zárókör elhalasztva az újraindítás utánra.'})
            return total_installed_in_session

        # GYORS MÓD: a technikus kikapcsolta a Microsoft Update Catalog keresést, tehát a
        # lánc CSAK a WU Agentre támaszkodik (explicit user decision, 2026-09-02).
        # KIMONDJUK A KÉPERNYŐN IS, nem csak a naplóban: ha utólag kiderül, hogy egy eszköz
        # driver nélkül maradt, a technikusnak látnia kell, hogy ez a kapcsoló következménye
        # volt, nem a program hibája. A záró egészségjelentés amúgy is felsorolja, mi maradt
        # Windows-alapdriveren.
        if not getattr(self, '_autofix_use_catalog', True):
            logging.info("[AUTOFIX] A katalógus-zárókör KIHAGYVA (gyors mód, --no-catalog).")
            self.emit('task_progress', {'task': task_id, 'log': '\n⏭️ Katalógus-keresés kihagyva (gyors mód) - a lánc csak a Windows Update-ből telepít.'})
            self.emit('task_progress', {'task': task_id, 'log': '   Ha a végén marad Windows-alapdriveres eszköz, futtasd újra a fixet bekapcsolt katalógus-kereséssel.'})
            return total_installed_in_session

        try:
            if not getattr(self, '_cancel_flag', False):
                if clean_snapshot and clean_snapshot[0] is not None:
                    pnp_data = clean_snapshot[0]
                    logging.info("[AUTOFIX] Katalógus-zárókör: az eszközlista az utolsó WU-körből (az óta semmi "
                                 "nem települt) - nem kérdezzük le újra.")
                else:
                    pnp_data = self._query_pnp_devices()
                devices_now = _filter_wu_scan_devices(pnp_data) if pnp_data is not None else devices_to_check
                if pnp_data is None:
                    self.emit('task_progress', {'task': task_id, 'log':
                              (f'⚠️ Az eszközlista most nem kérdezhető le - a katalógus-zárókör a WU-kör '
                               f'eszközlistájával dolgozik ({len(devices_to_check)} eszköz).') if devices_to_check else
                              '⚠️ Az eszközlista nem kérdezhető le (WMI nem válaszolt) - a katalógus-zárókör kimarad. '
                              'A lánc végén futtass egy szkennelést a "Driver Keresés és Telepítés" menüben!'})
                    if not devices_to_check:
                        self._autofix_search_gaps.append(
                            'az eszközlista nem volt lekérdezhető, a katalógus-keresés kimaradt')
                # TÁROLÓ-/FIRMWARE-KAPU A ZÁRÓKÖR EGÉSZÉRE (2026-07-28).
                #
                # Eddig ez a kapu csak a mély szkenre (deep_catalog_candidates) volt
                # ráhúzva, a `problem_devs` ág viszont NYERSEN a hibakódos eszközöket
                # vette - és sem a _catalog_search_collect, sem a _catalog_find_driver nem
                # szűr osztály szerint. Vagyis egy hibakódos NVMe/AHCI vezérlőre vagy egy
                # Firmware osztályú eszközre az AutoFix FELÜGYELET NÉLKÜL feltett egy
                # katalógus-csomagot akkor is, ha a felhasználó egyik jelölőnégyzetet sem
                # pipálta be - pont azt, amit a projekt legerősebb szabálya tilt
                # (INACCESSIBLE_BOOT_DEVICE a következő bootnál, illetve visszafordíthatatlan
                # firmware-írás). A checkbox tehát megkerülhető volt egy hibakódon keresztül.
                #
                # A szűrés itt, a lista TETEJÉN történik, nem áganként: így a zárókör
                # HÁROM forrása (hibakódos + generikus csere + mély szken) garantáltan
                # ugyanazt a kaput kapja, és egy jövőbeli negyedik ág sem tudja megkerülni.
                # (A generikus-csere ág amúgy is kizárja ezeket az osztályokat, a mély szken
                # pedig a saját include_risky/include_firmware kapcsolóján - a dupla szűrés
                # idempotens, csak a `problem_devs`-nél változik érdemben a viselkedés.)
                devices_now, cat_risky_skipped = filter_autofix_risky_devices(
                    devices_now,
                    allow_storage=getattr(self, '_autofix_allow_storage', False),
                    allow_firmware=getattr(self, '_autofix_allow_firmware', False),
                    log_tag='AUTOFIX-CAT', context='a katalógus-zárókörből')
                # CSAK NAPLÓBA, nem a képernyőre - lásd a WU-kör azonos szabályát fentebb
                # (a `filter_autofix_risky_devices` maga is nevesítve logolja őket).
                for _label, _items in cat_risky_skipped.items():
                    if _items:
                        logging.info(f"[AUTOFIX-CAT] {len(_items)} {_label}-eszköz kihagyva "
                                     f"(rögzített szabály, nem kapcsoló): "
                                     f"{[d.get('name') for d in _items]}")
                problem_devs = [d for d in devices_now if d.get('err_code')]
                # A hibás eszközök mellé a GENERIKUS (Windows-beépített) driveren futók is
                # bekerülnek a zárókörbe: a WU ezekre semmit nem ajánl (szerinte rendben
                # vannak), a katalógusban viszont ott a chipgyártó saját csomagja - és a
                # szerviz-cél az, hogy ne maradjon alaplapi hang/LAN a generikus driveren.
                # A kiválasztás a KÖZÖS wu_core.mark_generic_replace_candidates-szel megy,
                # pontosan úgy, ahogy a manuális szkennél (app/gui/hwscan.py) - a tároló-
                # vezérlők és a videokártya szándékosan ki vannak zárva, lásd ott.
                if clean_snapshot and clean_snapshot[1]:
                    inst_info = clean_snapshot[1]
                    logging.info("[AUTOFIX] Katalógus-zárókör: a telepített driverek állapota az utolsó WU-körből "
                                 "(az óta semmi nem települt) - nem kérdezzük le újra.")
                else:
                    inst_info = self._get_installed_driver_info()
                # A két kockázati kapcsoló ezt a kört is vezérli (2026-07-28): korábban a
                # generikus->gyári csere SAJÁT osztály-tiltólistával dolgozott, amiben a
                # tároló és a firmware fixen benne volt - vagyis a felhasználó akkor sem
                # kapta meg őket, ha kifejezetten bejelölte. A devices_now amúgy is át van
                # szűrve fent, ez a dupla kapu csak explicitté teszi a szándékot.
                generic_devs = mark_generic_replace_candidates(
                    devices_now, inst_info,
                    allow_storage=getattr(self, '_autofix_allow_storage', False),
                    allow_firmware=getattr(self, '_autofix_allow_firmware', False))
                # MÉLY KATALÓGUS-KÖR (AUTOFIX_DEEP_CATALOG): a hibás és a generikus
                # driveres eszközök mellé MINDEN eszköz bekerül. Enélkül egy eszköz, ami
                # egy régi gyári driveren hibátlanul fut, sosem kapott újabbat: a WU
                # szerint rendben van, inbox-jelölt nem lévén a katalógust meg se kérdeztük
                # rá. A verzió-kapu (_catalog_find_driver) csak SZIGORÚAN újabb csomagot
                # enged át, tehát ez nem hozhat downgrade-et - és pont ez a kapu az, ami a
                # kört is véget vet: a második lábon már semmi nem lesz újabb.
                # include_risky: a fix indításakor bejelölt tároló-engedély a KATALÓGUS-ágra
                # is hat, nem csak a WU-ra - a felhasználó egy kapcsolóval dönt a
                # tárolódriverekről, nem forrásonként külön (explicit user decision).
                deep_devs = deep_catalog_candidates(
                    devices_now, inst_info,
                    include_risky=getattr(self, '_autofix_allow_storage', False),
                    include_firmware=getattr(self, '_autofix_allow_firmware', False)
                ) if AUTOFIX_DEEP_CATALOG else []
                cat_devs, cat_ids = [], set()
                for d in problem_devs + generic_devs + deep_devs:
                    if d['id'] not in cat_ids:
                        cat_ids.add(d['id'])
                        cat_devs.append(d)
                if watchdog_tripped and not cat_devs:
                    # A WU elhasalt, de nincs se hibakódos, se generikus driveres eszköz.
                    self.emit('task_progress', {'task': task_id, 'log': 'ℹ️ Nincs hibakódos eszköz, a katalógus-keresés kihagyva.'})
                elif cat_devs:
                    # A felirat a TÉNYLEGES kört írja le. Korábban csak a hibás + generikus
                    # eszközöket sorolta fel, így a mély körnél "0 hibás + 1 Windows-
                    # alapdriveres eszköz keresése" jelent volna meg, miközben 16 eszköz
                    # lekérdezése futott - a log ([EMIT:]) is ezt a téves számot őrizte volna.
                    primary_ids = {d['id'] for d in problem_devs + generic_devs}
                    deep_extra = sum(1 for d in cat_devs if d['id'] not in primary_ids)
                    detail = []
                    if problem_devs:
                        detail.append(f'{len(problem_devs)} hibás')
                    if generic_devs:
                        detail.append(f'{len(generic_devs)} Windows-alapdriveres')
                    if deep_extra:
                        detail.append(f'{deep_extra} mélykeresés')
                    logging.info(f"[AUTOFIX] Katalógus-zárókör: {len(cat_devs)} eszköz "
                                 f"(hibás={len(problem_devs)}, generikus={len(generic_devs)}, mély={deep_extra})")
                    self.emit('task_progress', {'task': task_id, 'log': f'\n--- KATALÓGUS-ZÁRÓKÖR: {" + ".join(detail)} eszköz keresése a Microsoft Update Catalogban ({len(cat_devs)} db)... ---'})
                    found = self._catalog_search_collect(cat_devs, inst_info)
                    # AMIRE A KATALÓGUS KÉT MENET UTÁN SEM VÁLASZOLT (2026-09-26): nem "nincs
                    # hozzá csomag", hanem "nem tudtuk megkérdezni". A következő láb (vagy egy
                    # kézi szken) újra megkérdezi - a gyorsítótár a hibát szándékosan nem tette el.
                    _unreached = getattr(self, '_catalog_unreached', None) or []
                    if _unreached:
                        self._autofix_search_gaps.append(
                            f"a Microsoft Update Catalog {len(_unreached)} eszközre nem válaszolt")
                        self.emit('task_progress', {'task': task_id, 'log':
                                  f'🌐 {len(_unreached)} eszközről nem tudtuk ellenőrizni, van-e újabb '
                                  f'driver (a katalógus nem válaszolt, vagy a telepített driverek nem '
                                  f'voltak lekérdezhetők) - a következő kör újra megpróbálja: '
                                  f'{", ".join((d.get("name") or "?") for d in _unreached[:6])}'
                                  f'{", ..." if len(_unreached) > 6 else ""}'})
                    # (2026-09-04 és 2026-09-21 között itt egy külön szűrés állt, ami a
                    #  `class_code_only`-val megjelölt csomagokat vette ki az AutoFix
                    #  köréből, miközben a kézi szken felajánlotta őket. Ez VISSZA VAN
                    #  VONVA: ami bizonyítottan nem ehhez a géphez való, azt MOST MÁR
                    #  EGYIK felület sem ajánlja fel, mert a letöltés előtti szűrő
                    #  (`catalogpick_core.Picker`) kizárja - tehát idáig
                    #  el sem jut. Explicit user decision; a mérés és az indoklás a
                    #  CLAUDE.md "A class_code_only vak volt..." szekciójában.)
                    # MÁR MEGBUKOTT CSOMAGOK KISZŰRÉSE (lábakon átívelő emlékezet). Ha egy
                    # csomag egy korábbi lábon feltelepült, de az eszköz nem vette át (más
                    # gépre szabott változat, vagy egy specifikusabb HWID-en álló driver
                    # verte), akkor a katalógus MINDEN további lábon újra megtalálja - a
                    # verzió-kapu szerint ugyanis a telepített verzió változatlanul régebbi.
                    # Terepen (2026-07-25) ez az NVIDIA-csomag KÉTSZERI letöltését jelentette
                    # (~1,2 GB, 2,5 perc a semmiért). A tiltólista a lánc végéig él.
                    tried = self._autofix_stats_get('catalog_no_bind') or []
                    # A KULCS A TARTÓS TÖRZS + a megjelenítési előtag nélküli cím (2026-09-26).
                    # A lánc a TELJES példány-azonosítót tette a kulcsba, a lánc saját
                    # újrafelderítései (regresszió-javítás, újrakötés: `pnputil /remove-device`)
                    # viszont LÉPTETIK a példányszámot - ugyanaz a hiba, amit a tartós no-bind
                    # tár 2026-08-31-én már megtanult (`_device_stem`). A cím az `MS Katalógus:`
                    # előtag nélkül: a tartalék-jelöltek nyers címmel jegyződnek fel.
                    _k = lambda pnp, title: (_device_stem(pnp), _nb_title(title))
                    tried_keys = {_k(t.get('pnp', ''), t.get('title', '')) for t in tried}

                    # EGY LÁNCON BELÜL EGY CSOMAGOT EGY ESZKÖZRE CSAK EGYSZER PRÓBÁLUNK.
                    #
                    # Terepen (ASUS Vivobook Go E1504FA, Build 272, 2026-08-25) enélkül a
                    # lánc VÉGTELEN HUROKBA került és elérte a 10 láb plafont. A mechanizmus
                    # önfenntartó volt, és külön-külön minden lépése helyesen működött:
                    #   1. a katalógus-csomag (AMD Radeon, 762 MB) felment: "Added driver
                    #      packages: 3", a kör 1 telepítést számolt -> új láb indult;
                    #   2. a csomag 5 INF-jéből 3-at a _cleanup_unused_staged_infs jogosan
                    #      kivezetett (egyetlen jelen lévő eszköz sem használta őket);
                    #   3. a KÖVETKEZŐ láb emiatt a csomagot újra "nem telepítettnek" látta
                    #      (a szülő eszköz verziója változatlan, mert a driver a GYEREK-
                    #      interfészre kötött rá) -> újra letöltötte a 762 MB-ot;
                    #   4. vissza az 1. pontra - nyolc körön át, ~6 GB fölösleges forgalom.
                    # A `catalog_no_bind` lista ezt nem fogta meg, mert ez NEM nem-kötés
                    # volt: a csomag sikeresen felment és rá is kötött.
                    #
                    # A javítás azért biztonságos, mert EGY láncon belül ugyanannak a
                    # csomagnak ugyanarra az eszközre való újratelepítése definíció szerint
                    # fölösleges: vagy sikerült (kész), vagy nem kötött rá (arra ott a
                    # catalog_no_bind). A lánc végén a lista a stats-fájllal együtt törlődik,
                    # tehát egy KÉSŐBBI fix újra megpróbálja.
                    done = self._autofix_stats_get('catalog_done') or []
                    done_keys = {_k(t.get('pnp', ''), t.get('title', '')) for t in done}
                    # A KÉT OK KÜLÖN, MERT A KÉPERNYŐN NEM MONDHATNAK UGYANAZT (2026-09-08,
                    # terepen mérve). A `tried_keys` HÁROM, gyökeresen különböző esetet fog
                    # össze, és a régi egységes szöveg ("már felment, de az eszköz nem vette
                    # át") közülük kettőre VALÓTLAN volt:
                    #
                    #   INF-vétó       -> a csomag EL SEM INDULT: letöltés után bizonyítottuk,
                    #                     hogy más gépgyártó változata. Soha nem "ment fel".
                    #   nem kötött rá  -> tényleg felment, de az eszköz nem vette át.
                    #   ebben a láncban már próbáltuk -> egy korábbi láb már foglalkozott vele.
                    #
                    # Mérve a 2026-09-07-i ASRock-láncban: a kiírt "2 csomag ... már felment"
                    # mindkét tétele INF-vétós Realtek-csomag volt, vagyis a mondat pont az
                    # ellenkezőjét állította a valóságnak. Ugyanennek a függvénynek a lentebbi
                    # kommentje (a letöltési hibáról) már nevén nevezi ezt a szöveget
                    # "valótlan"-ként - csak az INF-vétós ág maradt ki a javításból.
                    wrong_pkg_keys = {_k(t.get('pnp', ''), t.get('title', '')) for t in tried
                                      if 'nem alkalmazható' in (t.get('reason') or '')}
                    # Azonos cím alatt ELTÉRŐ listájú változatok is vannak: ha az egyik INF-je nem
                    # ehhez a géphez való volt, egy MÁSIK, amelynek a listájában bizonyítottan ott az
                    # eszköz, még mehet (2026-12-23). A „felment, de nem vette át" a címre szól.
                    def _masik_valtozat(h):
                        voltak = [t for t in tried if _k(t.get('pnp', ''), t.get('title', ''))
                                  == _k(h.get('pnp_id'), h.get('wu_title'))]
                        return (h.get('cat_guid') in (h.get('proven_guids') or ())
                                and all(no_bind_is_fact(t) and t.get('guid') and t['guid'] != h.get('cat_guid')
                                        for t in voltak))
                    failed = {_k(t.get('pnp', ''), t.get('title', '')): t
                              for t in self._autofix_stats_get('catalog_failed') or []}
                    skipped_known = 0
                    if tried_keys or done_keys:
                        before = len(found)
                        kihagyott = [h for h in found
                                     if _k(h.get('pnp_id'), h.get('wu_title')) in done_keys
                                     or (_k(h.get('pnp_id'), h.get('wu_title')) in tried_keys
                                         and not _masik_valtozat(h))]
                        ketszer = [h.get('name') or '?' for h in kihagyott
                                   if _k(h.get('pnp_id'), h.get('wu_title')) in failed]
                        if ketszer:
                            # Újra is hibával állt le, és az eszköznek még mindig ez kellene: ez nem „kész".
                            self._autofix_search_gaps.append(
                                f"{len(ketszer)} driver telepítése kétszer is hibával állt le ("
                                + ', '.join(ketszer[:3]) + (', …' if len(ketszer) > 3 else '') + ')')
                        found = [h for h in found if h not in kihagyott]
                        # Az Intel hangbusz és a hangkártyája csak együtt mehet (audiobus_core).
                        found, kihagyott = audiobus_core.pair_filter(found, kihagyott)
                        skipped_known = before - len(found)
                        if skipped_known:
                            n_wrong, n_other, uzenet = self._catalog_skip_text(
                                kihagyott, wrong_pkg_keys)
                            logging.info(f"[AUTOFIX-CAT] {skipped_known} katalógus-tétel kihagyva "
                                         f"(más gépre való: {n_wrong}, nem kötött rá / már próbáltuk: "
                                         f"{n_other}): {[h.get('name') for h in kihagyott][:8]}")
                            self.emit('task_progress', {'task': task_id, 'log': uzenet})
                    if found:
                        self.emit('task_progress', {'task': task_id, 'log': f'✅ A katalógusban {len(found)} eszközre van driver - telepítés...'})
                        # A MEGKÍSÉRELT tételeket MÉG A TELEPÍTÉS ELŐTT feljegyezzük: ha a
                        # lépés kivétellel száll el vagy a gép közben újraindul, akkor sem
                        # kezdi elölről a következő láb ugyanazt a több száz MB-os letöltést.
                        self._autofix_stats_set('catalog_done', done + [
                            {'pnp': (d.get('pnp_id') or '').upper(), 'title': d.get('wu_title') or '',
                             'name': d.get('name') or ''} for d in found])
                        logging.info(f"[AUTOFIX] {len(found)} katalógus-csomag megjelölve 'ebben a láncban "
                                     f"már próbáltuk'-ként: {[d.get('name') for d in found][:8]}")
                        s, _f, _c = self._install_catalog_sync(found, task_id=task_id)
                        total_installed_in_session += s
                        # A "MÁR PRÓBÁLTUK" JELÖLÉS VISSZAVONÁSA AZOKRA, AMIK EL SEM JUTOTTAK
                        # A GÉPRE (2026-09-03, terepen mérve). A `catalog_done`-t szándékosan
                        # a telepítés ELŐTT írjuk ki, hogy egy crash után ne induljon elölről
                        # egy több száz MB-os letöltés - de ez CSAK akkor helyes, ha a csomag
                        # tényleg megérkezett. Egy hálózat-kiesésnél a jelölés ugyanúgy ott
                        # maradna, és a lánc TÖBBI LÁBA kihagyná az eszközt, ráadásul a
                        # képernyőn a valótlan "már felment, de az eszköz nem vette át"
                        # szöveggel. Mérve: egy 8 másodperces DNS-kiesés így hat eszközt vitt
                        # el egyszerre (HD Graphics, Management Engine, SMBus, AMT SOL,
                        # Alaplap erőforrásai, HD Audio vezérlő) - a technikus pedig azt
                        # látta, hogy "hiába telepítgetem, sose lesz minden naprakész".
                        dl_bad = [_k(d.get('pnp_id'), d.get('wu_title'))
                                  for d in (getattr(self, '_catalog_dl_failed', None) or [])]
                        if dl_bad:
                            self._autofix_search_gaps.append(
                                f"{len(dl_bad)} katalógus-csomag nem jött le (hálózati hiba)")
                            keep = [t for t in (self._autofix_stats_get('catalog_done') or [])
                                    if _k(t.get('pnp', ''), t.get('title', '')) not in set(dl_bad)]
                            self._autofix_stats_set('catalog_done', keep)
                            logging.warning(f"[AUTOFIX] {len(dl_bad)} csomag CSAK a letöltésen bukott el "
                                            f"(hálózat) - a 'már próbáltuk' jelölést visszavontuk, a "
                                            f"következő láb újra megpróbálja: "
                                            f"{[d.get('name') for d in self._catalog_dl_failed][:8]}")
                            self.emit('task_progress', {'task': task_id, 'log':
                                      f'↻ {len(dl_bad)} csomag le sem jött (hálózati hiba) - a következő '
                                      f'kör ÚJRA megpróbálja, nem íródik le véglegesen sikertelenként.'})
                        # AMI NEM LETT KÉSZ, AZ EGYSZER ÚJRA JÖHET (2026-12-23): a „már próbáltuk" jelölés
                        # csak a felment vagy a másodszor is sikertelen tételnek jár. A hibával leállt
                        # telepítésre (pnputil-hiba) az újraindítás a gyógymód, ugyanúgy, mint a WU-nál.
                        allapot = getattr(self, '_catalog_item_states', None)
                        if allapot is not None:
                            uj_proba = {_k(d.get('pnp_id'), d.get('wu_title')): d for d in found
                                        if id(d) not in allapot}
                            volt_mar = {tuple(x) for x in self._autofix_stats_get('catalog_retry') or []}
                            uj_proba = {k: d for k, d in uj_proba.items() if k not in volt_mar and k not in set(dl_bad)}
                            if uj_proba:
                                self._autofix_stats_set('catalog_retry', [list(k) for k in volt_mar | set(uj_proba)])
                                self._autofix_stats_set('catalog_done', [
                                    t for t in (self._autofix_stats_get('catalog_done') or [])
                                    if _k(t.get('pnp', ''), t.get('title', '')) not in uj_proba])
                                logging.info(f"[AUTOFIX] {len(uj_proba)} katalógus-tétel nem lett kész, a következő láb "
                                             f"egyszer újra megpróbálhatja: {[d.get('name') for d in uj_proba.values()][:8]}")
                        hibas = getattr(self, '_catalog_install_failed', None) or []
                        kesz = {_k(d.get('pnp_id'), d.get('wu_title')) for d in found if id(d) in (allapot or {})}
                        if kesz & set(failed):
                            failed = {k: t for k, t in failed.items() if k not in kesz}
                            self._autofix_stats_set('catalog_failed', list(failed.values()))
                        if hibas:
                            nevek = [d.get('name') or '?' for d in hibas]
                            self._autofix_stats_set('catalog_failed', [t for t in failed.values()] + [
                                {'pnp': (d.get('pnp_id') or '').upper(), 'title': d.get('wu_title') or '',
                                 'name': d.get('name') or ''} for d in hibas])
                            logging.warning(f"[AUTOFIX] {len(hibas)} katalógus-csomag telepítése hibával állt le: {nevek[:8]}")
                            self._autofix_search_gaps.append(
                                f"{len(hibas)} driver telepítése hibával állt le ("
                                + ', '.join(nevek[:3]) + (', …' if len(nevek) > 3 else '') + ')')
                        # Amit most nem vett át az eszköz, azt jegyezzük fel a következő lábnak.
                        # A BUKÁS OKA is elmegy: a záró jelentés csak ebből tudja
                        # megkülönböztetni a két, gyökeresen mást jelentő esetet -
                        # "fel sem ment, mert nem ide való INF" vs. "felment, de az
                        # eszköz nem vette át". Lásd _emit_catalog_no_bind.
                        fresh = [{'pnp': (d.get('pnp_id') or '').upper(), 'title': d.get('wu_title') or '',
                                  'name': d.get('name') or '', 'reason': d.get('no_bind_reason') or '',
                                  'guid': d.get('cat_guid') or ''}
                                 for d in (getattr(self, '_catalog_no_bind', None) or [])]
                        if fresh:
                            self._autofix_stats_set('catalog_no_bind', tried + fresh)
                            logging.info(f"[AUTOFIX] {len(fresh)} nem-kötő katalógus-csomag feljegyezve a következő lábnak: "
                                         f"{[f['name'] for f in fresh]}")
                    elif not skipped_known and not _unreached:
                        # Ha a katalógus nem válaszolt, a "nincs driver" nem igaz - a 🌐 sor már kimondta.
                        self.emit('task_progress', {'task': task_id, 'log': 'ℹ️ A katalógusban sincs telepíthető driver ezekre az eszközökre.'})
        except Exception as e:
            logging.warning(f"[AUTOFIX] Katalógus-zárókör hiba (nem kritikus): {e}", exc_info=True)
            self._autofix_search_gaps.append(f"a katalógus-keresés hibára futott ({e})")
            self.emit('task_progress', {'task': task_id, 'log': f'⚠️ Katalógus-zárókör hiba (a folyamat megy tovább): {e}'})

        # ================================================================
        # A GÉPGYÁRTÓI (Lenovo/Dell/HP) KATALÓGUS-KÖR ITT VOLT, ÉS TELJESEN KIKERÜLT
        # (explicit user decision, 2026-09-02): *"a gyártói katalógust vedd ki teljesen a
        # kódból... felesleges, mire az lefut, már megvan szinte minden driver az adott
        # géphez"*. A modulok (`app/oemcatalog_core.py`, `app/gui/oemcatalog.py`) is
        # törölve; a gépazonosítás - amit a napló-feltöltés is használ - `app/machine_core.py`.
        # NE ÉLESZD ÚJRA egy "hátha segít" alapon: a mért indoklás a CLAUDE.md-ben van.
        return total_installed_in_session

    # ================================================================
    # LÁNC-STATISZTIKA (a záró összefoglalóhoz)
    # A 3-lábú lánc minden lába KÜLÖN processz, ezért a lábankénti telepítés-számot
    # egy app-adatmappabeli JSON-ban visszük át a reboot-okon; a záró láb összesíti.
    # ================================================================
    def _schedule_autofix_resume(self, resume_flag, task_id='autofix', required=True):
        """Az ÚJRAINDÍTÁS UTÁNI folytatás beütemezése (DriverVarazsloResume feladat).

        Mindhárom láncolási pont (A láb -> --resume-step1, B láb -> --resume-autofix,
        telepítő láb -> --resume-autofix) ezen keresztül megy: korábban ugyanez a ~25 sor
        háromszor szerepelt, és bármelyik módosítása után szétcsúszhatott a másik kettő.

        A NYOMTATÓ-KIHAGYÁS FLAG-JÉT IS ITT FŰZZÜK HOZZÁ, nem a hívási helyeken: a lábak
        külön processzek, a felhasználó választása kizárólag a feladat argumentumában él
        tovább (lásd CLAUDE.md), és a hét hívási helyből eddig CSAK az A láb tette hozzá.
        A B láb és a telepítő lábak ezért `--resume-autofix`-ot ütemeztek flag nélkül, így
        a lánc 2. lábától a beállítás némán elveszett: a terepi logban a bekapcsolt
        checkbox mellett is `Nyomtató-kihagyás (érvényes érték): False` állt volna a
        későbbi lábakon. Ma ennek látható következménye nincs (csak a B láb töröl), de a
        log így ÖNMAGÁNAK MOND ELLENT, és az első nyomtató-érzékeny lépés a telepítő lábon
        némán rossz ágra futna. Egy helyen kezelve ez nem felejthető el.

        A feladat AtLogOn triggerrel, interaktív + legmagasabb jogosultsággal fut - a
        folytatást ténylegesen az ui.html indítja el (get_init_data resume flag-jei
        alapján), ezért a GUI-nak láthatóan és adminként kell elindulnia.

        Visszaad: True, ha a feladat visszaolvasva ott van a kért argumentummal. Ha nincs:
        `required=True` (minden újraindítás előtti hívás) -> kivétel, a lánc hibaága nem
        indít újra; `required=False` (a láb eleji összeomlás-biztosítás) -> False."""
        if getattr(self, '_autofix_skip_printers', False) and '--skip-printer-drivers' not in resume_flag:
            resume_flag += ' --skip-printer-drivers'
        if getattr(self, '_autofix_allow_storage', False) and '--allow-storage-drivers' not in resume_flag:
            resume_flag += ' --allow-storage-drivers'
        if getattr(self, '_autofix_allow_firmware', False) and '--allow-firmware' not in resume_flag:
            resume_flag += ' --allow-firmware'
        if getattr(self, '_autofix_wifi_mode', False) and '--wifi-mode' not in resume_flag:
            resume_flag += ' --wifi-mode'
        if getattr(self, '_autofix_rebuild_wifi', False) and '--rebuild-wifi-driver' not in resume_flag:
            resume_flag += ' --rebuild-wifi-driver'
        # A ZÁRÓ WU-szüneteltetés lemondása. Fordítva utazik, mint a többi kapcsoló (a
        # TILTÁS a flag), mert az alapértelmezés a szüneteltetés: így egy régi ütemezett
        # feladat argumentuma is a megszokott viselkedést adja.
        if not getattr(self, '_autofix_wu_pause', True) and '--no-wu-pause' not in resume_flag:
            resume_flag += ' --no-wu-pause'
        if not getattr(self, '_autofix_use_catalog', True) and '--no-catalog' not in resume_flag:
            resume_flag += ' --no-catalog'
        # CLI MÓD TOVÁBBVITELE (2026-08-29). A lábak külön processzek, és a `--cli` nélkül
        # az ütemezett feladat a GRAFIKUS felületet indítaná el - pont azon a régi gépen,
        # ahol a technikus azért választotta a CLI-t, mert a GUI használhatatlan. Onnantól
        # a lánc vagy elakad, vagy percekig tartó felületre vár. Ugyanaz az elv, mint a
        # többi kapcsolónál: EGY helyen fűzzük hozzá, nem a hívási helyeken.
        if '--cli' in sys.argv and '--cli' not in resume_flag:
            resume_flag += ' --cli'
        exe_path = _app_exe_path()
        temp_env = os.environ.get('TEMP', '!!').lower()
        # Ha temp mappából fut a program, a következő indulásig törlődhet alóla az exe -
        # ilyenkor a Public mappába másolt példányt ütemezzük.
        if temp_env in exe_path.lower():
            try:
                public_dir = os.environ.get('PUBLIC', 'C:\\Users\\Public')
                safe_exe = os.path.join(public_dir, "DriverVarazslo_Resume.exe" if getattr(sys, 'frozen', False) else "DriverVarazslo_Resume.py")
                shutil.copy2(exe_path, safe_exe)
                exe_path = safe_exe
                self.emit('task_progress', {'task': task_id, 'log': 'ℹ️ Temp mappából futás detektálva. Biztonsági másolat készítve a Public mappába.'})
            except Exception as e:
                logging.error(f"[AUTOFIX] Biztonsági másolat hiba: {e}")

        if getattr(sys, 'frozen', False):
            exec_path, args = exe_path, resume_flag
        else:
            exec_path, args = sys.executable, f'"{exe_path}" {resume_flag}'

        # Az idézőjelek egyszeresek (a common.logon_task_ps _ps_quote-tal escapel): enélkül egy aposztrófos felhasználónév
        # (C:\Users\O'Brien\...) széttörné a generált parancsot és megölné a láncot.
        #
        # A -Settings KÖTELEZŐ, nem díszítés (terepen bizonyított, 2026-08-05, Dell
        # Latitude 7400): a Register-ScheduledTask -Settings nélkül a Windows
        # alapértelmezését kapja, abban pedig `DisallowStartIfOnBatteries = True` -
        # vagyis a feladat AKKUMULÁTORRÓL EL SEM INDUL. A tünet néma és félrevezető:
        # a regisztráció sikeres ("State: Ready"), a gép szabályosan újraindul, aztán
        # a lánc egyszerűen nem folytatódik, és a `schtasks /query /v` szerint a feladat
        # "Last Result: 267011" (= soha nem futott). Semmi hibaüzenet, sehol.
        # Addig nem derült ki, amíg a gépek a szerelőpulton, hálózati kábellel ÉS
        # töltőn álltak; a Wi-Fi-s telepítés viszont pont azt hozta magával, hogy a
        # laptop hálózati kábel nélkül - így gyakran töltő nélkül is - fut.
        #   -AllowStartIfOnBatteries    : induljon el akkuról is (ez a tényleges javítás)
        #   -DontStopIfGoingOnBatteries : ha menet közben húzzák ki a töltőt, ne álljon le
        #   -StartWhenAvailable         : ha a bejelentkezéskori indítás valamiért kimaradt,
        #                                 pótolja, amint teheti
        #   -ExecutionTimeLimit 0       : nincs időkorlát (az alapértelmezett 72 óra egy
        #                                 megakadt lábnál elvágná a láncot)
        # A VERDIKT A VISSZAOLVASÁS (2026-10-12): a regisztráció eredményét eddig senki nem
        # nézte, és utána feltétel nélkül jött a `shutdown /r /f` - egy elbukott regisztráció
        # (letiltott Feladatütemező, PowerShell-hiba) után a lánc némán megállt, a B láb után
        # egy driverek nélküli gépen. Most a feladat argumentumát olvassuk vissza.
        task_ps = logon_task_ps("DriverVarazsloResume", exec_path, args)
        res = self._run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", task_ps], ok_codes=(0, 1))
        out = res.stdout or ''
        if any(ln.strip().startswith('ARGS=') and resume_flag in ln for ln in out.splitlines()):
            logging.info(f"[AUTOFIX] A folytató feladat regisztrálva és visszaolvasva: {resume_flag}")
            return True
        logging.error(f"[AUTOFIX] A folytató feladat (DriverVarazsloResume) NEM regisztrálható / a "
                      f"visszaolvasás nem egyezik (várt: {resume_flag!r}, kód={res.returncode}): {out.strip()[:400]}")
        if not required:
            return False
        raise Exception("A folytató feladat (DriverVarazsloResume) nem regisztrálható - a gép NEM indul újra, "
                        "mert a lánc utána nem tudna folytatódni. Ellenőrizd, hogy a Feladatütemező szolgáltatás fut-e, "
                        "majd futtasd újra az 1 kattintásos fixet!")

    # ----- lánc-idő mérése (lásd chain_gap_seconds / chain_total_seconds) -----
    def _chain_timer_start_new(self):
        """Az A láb: új mérés indul (a lánc-állapot törlése UTÁN hívandó)."""
        self._autofix_stats_set('chain_timer', {'work_s': 0.0, 'gap_s': 0.0, 'estimated': False,
                                                'last_end_wall': None, 'reboots': 0})
        self._chain_leg_t0 = time.monotonic()
        logging.info("[AUTOFIX-IDŐ] Lánc-idő mérése indul (lábak: monotonic óra, újraindulások: "
                     "falióra-rés az uptime-mal ellenőrizve).")

    def _chain_timer_leg_begin(self):
        """Egy folytató láb eleje: a láb órája indul, és az előző láb végétől eltelt
        újraindulási idő bekerül a mérésbe."""
        self._chain_leg_t0 = time.monotonic()
        timer = self._autofix_stats_get('chain_timer')
        if not isinstance(timer, dict):
            logging.info("[AUTOFIX-IDŐ] Nincs lánc-idő mérés (a láncot egy régebbi build indította) - "
                         "a zárás a falióra szerinti időt próbálja.")
            return
        last_end = timer.get('last_end_wall')
        if not last_end:
            return
        from app.win32 import system_uptime_seconds
        uptime = system_uptime_seconds()
        gap, est = chain_gap_seconds(last_end, time.time(), uptime)
        timer['gap_s'] = float(timer.get('gap_s') or 0) + gap
        timer['estimated'] = bool(timer.get('estimated')) or est
        timer['last_end_wall'] = None
        self._autofix_stats_set('chain_timer', timer)
        if est:
            # Az OKA nem tudható (3. elv): vagy az óra ugrott, vagy a gép közben ki volt kapcsolva /
            # újraindult / másik rendszert futtatott (2026-12-05: a fejlesztő gépén az óra pontos
            # volt, a 18 perces rés a másik Windowsban töltött idő volt).
            logging.warning(f"[AUTOFIX-IDŐ] Az újraindulás falióra-rése nem fér össze a rendszer "
                            f"bekapcsolási idejével (uptime={uptime}) - vagy a rendszeróra ugrott, vagy "
                            f"a gép közben ki volt kapcsolva / többször indult / másik rendszert futtatott; "
                            f"a rés BECSÜLT értéke {gap:.0f} mp.")
        else:
            logging.info(f"[AUTOFIX-IDŐ] Újraindulás: {gap:.0f} mp (uptime {uptime:.0f} mp).")

    def _chain_timer_leg_end(self, reboot):
        """Egy láb vége: a láb munkaideje hozzáadódik; újraindulásnál a falióra is
        feljegyződik a következő láb rés-számításához."""
        t0 = getattr(self, '_chain_leg_t0', None)
        if t0 is None:
            return
        self._chain_leg_t0 = None
        timer = self._autofix_stats_get('chain_timer')
        if not isinstance(timer, dict):
            return
        leg = time.monotonic() - t0
        timer['work_s'] = float(timer.get('work_s') or 0) + leg
        if reboot:
            timer['last_end_wall'] = time.time()
            timer['reboots'] = int(timer.get('reboots') or 0) + 1
        self._autofix_stats_set('chain_timer', timer)
        logging.info(f"[AUTOFIX-IDŐ] A láb munkaideje: {leg:.0f} mp (eddig összesen: munka "
                     f"{timer['work_s']:.0f} mp + újraindulások {float(timer.get('gap_s') or 0):.0f} mp).")

    def _reboot_or_cancel(self, status, task_id='autofix'):
        """A lánc újraindítási pontja: 5 mp türelmi idő, ALATTA a Mégse gomb még megfog.

        Korábban a `time.sleep(5)` után feltétel nélkül jött a `shutdown` - terepen
        bizonyított (Build 224): a felhasználó megnyomta a "Folyamat Leállítása" gombot,
        a megszakítás rögzült, és a gép 5 másodperccel később MÉGIS újraindult.

        Megszakításkor az ütemezett feladatot is töröljük, különben a lánc a következő
        bejelentkezéskor magától folytatódna - vagyis a Mégse csak látszólag állítaná meg."""
        # Ha egy halott szűrő-bejegyzést nem sikerült kivenni, NEM indulunk újra (utána
        # billentyűzet/egér nélkül állna a gép a bejelentkezésnél).
        if not self._autofix_clean_dead_filters(task_id):
            self.emit('task_progress', {'task': task_id, 'log':
                      '❗ A gép NEM indul újra, mert utána a fenti eszközök nem működnének. NE indítsd újra '
                      'kézzel sem: előbb vedd ki a megnevezett szűrő nevét a regisztrációs adatbázisból '
                      '(HKLM\\SYSTEM\\CurrentControlSet\\Control\\Class\\{…} vagy …\\Enum\\…, UpperFilters / '
                      'LowerFilters; a pontos kulcs a naplóban: [FILTERS] TÖRLÉS), utána indítsd újra az 1 kattintásos fixet.'})
            raise Exception("Halott szűrő-bejegyzés maradt - az újraindítás elmarad")
        # `reboot`: a felület ilyenkor nem kér friss driver-listát (a leállás kilőné a DISM-et).
        self.emit('task_complete', {'task': task_id, 'status': status, 'reboot': True})
        for _ in range(10):          # 10 x 0,5 mp = a régi 5 mp-es ablak
            if getattr(self, '_cancel_flag', False):
                self._run(["powershell", "-NoProfile", "-Command",
                           'Unregister-ScheduledTask -TaskName "DriverVarazsloResume" -Confirm:$false -ErrorAction SilentlyContinue'],
                          ok_codes=(0, 1))
                self.emit('task_progress', {'task': task_id, 'log': '\n❗ Megszakítva - az újraindítás elmarad, a folytatás törölve.'})
                raise Exception("Magyar_Megszakit_Flag")
            time.sleep(0.5)
        self._chain_timer_leg_end(reboot=True)
        self._restart_now(task_id)

    def _restart_now(self, task_id='autofix', continues=True):
        """Azonnali újraindítás a visszatérési kód ELLENŐRZÉSÉVEL (2026-12-22): eddig egy elutasított
        `shutdown` után a képernyőn „újraindulás…” maradt, a gép pedig állt.

        Tartós bukásnál NEM dobunk kivételt: a hibaág törölné a folytató feladatot, pedig egy kézi
        újraindítás után a lánc onnan folytatódik. `continues=False`: nincs folytató feladat."""
        for attempt in range(1, SHUTDOWN_ATTEMPTS + 1):
            res = self._run(['shutdown', '/r', '/t', '0', '/f'], ok_codes=SHUTDOWN_OK_CODES)
            rc = getattr(res, 'returncode', 0)
            if rc in SHUTDOWN_OK_CODES:
                return True
            logging.error(f"[AUTOFIX] A shutdown elutasítva (rc={rc}), {attempt}/{SHUTDOWN_ATTEMPTS}. próba: "
                          f"{(getattr(res, 'stderr', '') or getattr(res, 'stdout', '') or '').strip()[:200]}")
            if attempt < SHUTDOWN_ATTEMPTS:
                time.sleep(5)
        self.emit('task_progress', {'task': task_id, 'log':
                  f'❗ A gép NEM indult újra (a Windows elutasította, kód: {rc}). Indítsd újra kézzel'
                  + (' - a fix utána magától folytatódik.' if continues else '.')})
        self.emit('task_complete', {'task': task_id, 'status': '❗ Indítsd újra a gépet kézzel!'})
        return False

    def _autofix_overlays_off(self, task_id='autofix'):
        """A fix idejére az RTSS/Afterburner automatikus indítása letiltva + leállítva
        (app/overlay_core.py; 2026-12-05, explicit user decision), és a Lenovo Vantage szünetel
        (`_autofix_vendorupd_off`). Bukás nem állítja meg a láncot."""
        self._autofix_vendorupd_off(task_id)
        try:
            r = overlay_core.fix_disable(self._run)
        except Exception as e:
            logging.warning(f"[OVERLAY] A fix eleji kikapcsolás kivételt dobott: {e}", exc_info=True)
            r = {'skipped': False, 'changed': [], 'problems': [f"az ellenőrzés elhasalt ({e})"]}
        if r.get('skipped'):
            return
        if r.get('changed'):
            self.emit('task_progress', {'task': task_id, 'log': '🛡️ RivaTuner / MSI Afterburner a fix idejére: ' + '; '.join(r['changed']) + ' (a fix végén visszakapcsolom).'})
        for p in r.get('problems') or []:
            self.emit('task_progress', {'task': task_id, 'log': '⚠️ RivaTuner / MSI Afterburner: ' + p})

    def _autofix_overlays_restore(self, task_id='autofix'):
        """A fix végén (és ha a lánc megáll) CSAK a fix által letiltott RTSS/Afterburner-
        feladatok és a Lenovo Vantage visszakapcsolása, visszaolvasva."""
        self._autofix_vendorupd_restore(task_id)
        try:
            r = overlay_core.fix_restore(self._run)
        except Exception as e:
            logging.warning(f"[OVERLAY] A visszakapcsolás kivételt dobott: {e}", exc_info=True)
            r = {'restored': [], 'gone': [], 'problems': [f"a visszakapcsolás elhasalt ({e}) - Feladatütemező → Engedélyezés"]}
        if r['restored']:
            self.emit('task_progress', {'task': task_id, 'log': '🔁 RivaTuner / MSI Afterburner automatikus indítása visszakapcsolva (a következő bejelentkezéskor indul): ' + ', '.join(r['restored'])})
        for p in r['problems']:
            self.emit('task_progress', {'task': task_id, 'log': '⚠️ RivaTuner / MSI Afterburner: ' + p})

    def _autofix_vendorupd_off(self, task_id='autofix'):
        """A gép saját driver-telepítője (Lenovo Vantage) a fix idejére szünetel, hogy ne a fixszel
        egyszerre telepítsen (app/vendorupd_core.py; 2026-12-22, explicit user decision)."""
        try:
            r = vendorupd_core.fix_disable(self._run)
        except Exception as e:
            logging.warning(f"[VENDORUPD] A fix eleji szüneteltetés kivételt dobott: {e}", exc_info=True)
            r = {'skipped': False, 'changed': [], 'busy': [], 'problems': [f'a szüneteltetés elhasalt ({e})']}
        if r['changed']:
            self.emit('task_progress', {'task': task_id, 'log': '🛡️ Lenovo Vantage a fix idejére szüneteltetve, hogy ne telepítsen drivert a fixszel egyszerre (a fix végén visszakapcsolom).'})
        if r['busy']:
            self.emit('task_progress', {'task': task_id, 'log': f"⚠️ Lenovo Vantage: épp telepít egy csomagot ({', '.join(r['busy'][:3])}) - ezt nem állítom le, az újraindítás szakítja félbe."})
        for p in r['problems']:
            self.emit('task_progress', {'task': task_id, 'log': f'⚠️ Lenovo Vantage: {p}.'})

    def _autofix_vendorupd_restore(self, task_id='autofix'):
        try:
            r = vendorupd_core.fix_restore(self._run)
        except Exception as e:
            logging.warning(f"[VENDORUPD] A visszakapcsolás kivételt dobott: {e}", exc_info=True)
            r = {'restored': [], 'gone': [], 'problems': [f'a visszakapcsolás elhasalt ({e})']}
        if r['restored']:
            self.emit('task_progress', {'task': task_id, 'log': '🔁 Lenovo Vantage visszakapcsolva (a gép következő indulásakor működik tovább).'})
        for p in r['problems']:
            self.emit('task_progress', {'task': task_id, 'log': f'⚠️ Lenovo Vantage: {p}. A program következő indulása újra megpróbálja.'})

    def _autofix_clean_slate(self, pre_nodes, deleted_names, boot_chain, boot_detected, task_id='autofix'):
        """TISZTA LAP (2026-12-16, explicit user decision: *„MINDENT amit töröltünk újrakötünk utána!”*):
        a most törölt driverű eszközök eltávolítása, hogy a Windows a következő indításkor régi
        beállítások nélkül derítse fel őket (`devclean_core`). Kivétel csak a rendszerlemez lánca.
        Hibája nem állítja meg a láncot (a driver már törölve van; a régi beállítás marad).
        Visszatérés: hány eszköz lett eltávolítva."""
        if not deleted_names:
            return 0
        if pre_nodes is None:
            logging.warning("[DEVCLEAN] A törlés előtti eszközfa nincs meg - a tiszta lap kimarad.")
            self.emit('task_progress', {'task': task_id, 'log':
                      '⚠️ Tiszta lap kimarad: a törlés előtti eszközlista nem olvasható (a régi eszköz-beállítások megmaradnak).'})
            return 0
        try:
            from app import devclean_core
            from app.win32 import enumerate_device_nodes
            out = devclean_core.remove_devices(
                self._run, pre_nodes, deleted_names,
                {c.get('Id') for c in boot_chain or []}, boot_detected, enumerate_device_nodes,
                log=lambda m: self.emit('task_progress', {'task': task_id, 'log': m}),
                check_cancel=lambda: bool(getattr(self, '_cancel_flag', False)))
            return len(out['removed'])
        except Exception as e:
            logging.warning(f"[DEVCLEAN] A tiszta lap hibára futott: {e}", exc_info=True)
            self.emit('task_progress', {'task': task_id, 'log': f'⚠️ Tiszta lap: nem futott végig ({e}).'})
            return 0

    def _defer_clean_slate(self, pre_nodes, deleted_names, task_id='autofix'):
        """Beragadt törlésnél a már törölt csomagok eszközei a lánc-állapotba kerülnek
        (`clean_slate_pending`), a következő láb elején `_finish_pending_clean_slate` veszi le őket.

        MIÉRT (2026-12-23, HP EliteBook 830 G8, Build 474): a 71 csomagból a 70. törlése beragadt, és a
        tiszta lap mind a 68 már törölt csomag eszközeire kimaradt, csak a naplóban kimondva. Az eszközt
        MOST kell feljegyezni: a törlés után a kötött INF már nem mondja meg, melyik csomagé volt."""
        if not deleted_names:
            return
        if pre_nodes is None:
            self._autofix_clean_slate(None, deleted_names, [], False, task_id)      # kimondja, hogy kimarad
            return
        deleted = {str(n or '').strip().lower() for n in deleted_names}
        devs = [{'id': n.get('id'), 'inf': n.get('inf'), 'name': n.get('friendly') or n.get('desc') or n.get('id')}
                for n in pre_nodes if n.get('present') and str(n.get('inf') or '').strip().lower() in deleted]
        logging.warning(f"[DEVCLEAN] Beragadt törlés: a tiszta lap a következő lábra halasztva - {len(devs)} eszköz "
                        f"({len(deleted)} már törölt csomag): {[(d['name'], d['inf']) for d in devs]}")
        if not devs:
            return
        self._autofix_stats_set('clean_slate_pending', (self._autofix_stats_get('clean_slate_pending') or []) + devs)
        self.emit('task_progress', {'task': task_id, 'log': f'⏭️ Tiszta lap: {len(devs)} eszköz eltávolítása az újraindítás utánra halasztva (a törlés beragadt).'})

    def _finish_pending_clean_slate(self, task_id='autofix'):
        """A beragadt törlés miatt elhalasztott tiszta lap pótlása friss boot után, MÉG a maradék törlések
        előtt (ha azok újra beragadnának, ez akkor is megvan). Visszatérés: hány eszköz lett eltávolítva -
        ha nem nulla, a hívónak telepítés előtt újra kell indítania, ahogy a törlési fázis végén.

        A lista a munka ELŐTT törlődik: egy közbeni összeomlás után a lánc továbbmegy, nem kezdi újra."""
        pending = self._autofix_stats_get('clean_slate_pending') or []
        if not pending:
            return 0
        self._autofix_stats_set('clean_slate_pending', [])
        inf_of = {str(p.get('id') or '').strip().upper(): p.get('inf') for p in pending}
        try:
            from app.win32 import enumerate_device_nodes
            nodes = enumerate_device_nodes()
        except Exception as e:
            logging.warning(f"[DEVCLEAN] Az elhalasztott tiszta laphoz az eszközfa nem olvasható: {e}", exc_info=True)
            nodes = None
        # A mostani eszközfa a törlés előtti INF-fel: csak a feljegyzett eszközök kerülhetnek sorra.
        merged = None if nodes is None else [
            dict(n, inf=inf_of.get(str(n.get('id') or '').strip().upper(), '')) for n in nodes]
        here = {str(n.get('id') or '').strip().upper() for n in merged or [] if n.get('present')}
        logging.info(f"[DEVCLEAN] Az elhalasztott tiszta lap pótlása: {len(pending)} feljegyzett eszköz, ebből már nincs "
                     f"jelen: {[p.get('name') for p in pending if str(p.get('id') or '').strip().upper() not in here]}")
        _, chain, detected = _collect_boot_path_protection(self._run)
        removed = self._autofix_clean_slate(merged, sorted({i for i in inf_of.values() if i}), chain, detected, task_id)
        if removed:
            self._wait_pnp_settled()        # a felderítés ne ütközzön a következő csomag-törléssel
        return removed

    def _autofix_remove_leftover_virtual(self, task_id='autofix'):
        """Driver nélkül maradt virtuális (ROOT) eszközök eltávolítása, ha a teljes keresés sem talált hozzájuk
        semmit (`devclean_core.remove_driverless_virtual`). Hibája nem állítja meg a láncot."""
        try:
            from app import devclean_core
            from app.win32 import enumerate_device_nodes
            devclean_core.remove_driverless_virtual(
                self._run, enumerate_device_nodes(), enumerate_device_nodes,
                log=lambda m: self.emit('task_progress', {'task': task_id, 'log': m}))
        except Exception as e:
            logging.warning(f"[DEVCLEAN] A driver nélküli virtuális eszközök ellenőrzése hibára futott: {e}", exc_info=True)

    def _autofix_clean_dead_filters(self, task_id='autofix'):
        """A törölt szűrő-driverek osztály- és eszköz-bejegyzéseinek kivétele (app/filters_core.py;
        2026-12-05, HidHide a HIDClass-on: utána nem volt billentyűzet a bejelentkezésnél, a lánc
        megállt). MINDEN láncos újraindítás előtt fut, mert a lábak bármelyike törölhet. False =
        maradt halott bejegyzés (a visszaolvasás szerint); egy elhasalt ellenőrzés nem az (3. elv)."""
        try:
            rep = filters_core.clean_dead_filters(
                log=lambda m: self.emit('task_progress', {'task': task_id, 'log': m}))
        except Exception as e:
            logging.warning(f"[FILTERS] A szűrő-bejegyzések ellenőrzése hibára futott: {e}", exc_info=True)
            self.emit('task_progress', {'task': task_id, 'log': f'⚠️ A szűrő-driver bejegyzések ellenőrzése nem futott le ({e}).'})
            return True
        return not rep['failed']

    def _autofix_clock_gate(self, mode, keep_packages=None, task_id='autofix'):
        """A rendszeróra ellenőrzése és javítása a láncban (explicit user decision, 2026-11-09:
        *„ha szar az óra … a progi állítsa be az órát és próbálja újra”*). Terep: HP ProDesk
        600 G5, az óra 2 évet késett, minden TLS-kapcsolat elbukott, 0 driver egy letörölt gépen.

        mode: 'start' (A láb, a kattintás után) / 'after_reboot' (az óra-javítás utáni
        újraindulás: ellenőrzés, majd a fix ELÖLRŐL) / 'leg' (telepítő láb eleje).
        False = a láb itt véget ér (újraindulunk, vagy megálltunk - MÉG A TÖRLÉS ELŐTT)."""
        state, off = clock_core.ensure_clock()
        drift = clock_core.drift_text(off) if off is not None else ''
        logging.info(f"[AUTOFIX-ÓRA] mód={mode}, állapot={state}, eltérés={off}")
        if state == 'ok':
            if mode == 'after_reboot':
                self.emit('task_progress', {'task': task_id, 'log': '✅ A rendszeróra az újraindítás után is pontos - a fix most elölről indul.\n'})
            return True
        if state == 'unknown':
            if mode != 'leg':
                self.emit('task_progress', {'task': task_id, 'log': 'ℹ️ A rendszeróra most nem ellenőrizhető (az időkiszolgálók nem válaszoltak) - a fix megy tovább.'})
            return True
        if state == 'failed':
            if mode == 'leg':
                self.emit('task_progress', {'task': task_id, 'log': f'⚠️ A gép órája hibás ({drift}), és nem sikerült beállítani - a driver-keresés emiatt elbukhat.'})
                return True
            self.emit('task_progress', {'task': task_id, 'log':
                      f'❌ A gép órája hibás ({drift}), és NEM sikerült beállítani. Hibás órával a driver-letöltések '
                      f'biztonságos kapcsolata nem épül fel, ezért a fix NEM indul el - semmi nem törlődött.\n'
                      f'👉 TEENDŐ: állítsd be a dátumot és az időt a Windowsban (vagy a BIOS-ban), és indítsd újra a fixet.'})
            self.emit('toast', {'message': '❌ Hibás a gép órája, és nem sikerült beállítani - a fix nem indult el.', 'type': 'error'})
            self.emit('task_complete', {'task': task_id, 'status': '❌ Hibás rendszeróra!'})
            return False
        # 'fixed': hibás volt, beállítva és visszaolvasva
        self._autofix_stats_set('clock_fixed', drift)
        if mode != 'start':
            self.emit('task_progress', {'task': task_id, 'log':
                      f'🕒 A gép órája az újraindítás után megint hibás volt ({drift}) - újra beállítottuk, a fix megy tovább. '
                      f'Az óra valószínűleg a kimerült alaplapi (CMOS) elem miatt nem marad meg.'})
            return True
        self.emit('task_progress', {'task': task_id, 'log':
                  f'🕒 A gép órája hibás volt: {drift}. Emiatt a Windows Update és a Microsoft Update Catalog '
                  f'kapcsolata nem épülne fel - beállítottuk a pontos időre.'})
        self.emit('task_progress', {'task': task_id, 'log': '🔄 Újraindítás, utána az óra ellenőrzése - ha rendben van, a fix magától ELÖLRŐL indul.'})
        # A dialógus kézi kivételei a következő (külön) folyamatnak: az A láb onnan olvassa vissza.
        self._autofix_stats_set('clock_keep_packages', [
            {'published': k.get('published') or '', 'original': k.get('original') or '',
             'reason': k.get('reason') or 'manual'}
            for k in (keep_packages or []) if k.get('published')])
        self._schedule_autofix_resume('--resume-clockfix', task_id)
        self._reboot_or_cancel('Újraindulás az óra beállítása után...', task_id)
        return False

    def _autofix_stats_path(self):
        return os.path.join(_app_data_dir(), 'autofix_stats.json')

    def _autofix_stats_clear(self):
        try:
            os.remove(self._autofix_stats_path())
        except FileNotFoundError:
            pass
        except OSError as e:
            # Ha bent marad, az új lánc a RÉGI lánc állapotával indulna (lábszámláló,
            # catalog_done, keep_packages...) - ezt látni kell a naplóban.
            logging.error(f"[AUTOFIX-STATS] A lánc-állapot NEM törölhető, a régi állapot "
                          f"megmaradhat: {e}")

    def _autofix_stats_read(self):
        """A teljes lánc-állapot. Hiányzó fájl -> {}. Olvashatatlan fájl -> ERROR a naplóba,
        a fájl `.corrupt` néven félrekerül (bizonyíték, és így csak EGYSZER jelez), {} jön vissza."""
        p = self._autofix_stats_path()
        try:
            with open(p, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except Exception as e:
            logging.error(f"[AUTOFIX-STATS] A lánc-állapot OLVASHATATLAN ({e}) - a korábbi lábak "
                          f"döntései (pl. keep_packages, pending_deletes) elvesztek. Félretéve: {p}.corrupt")
            try:
                os.replace(p, p + '.corrupt')
            except OSError as e2:
                logging.warning(f"[AUTOFIX-STATS] A sérült állapot nem tehető félre: {e2}")
            return {}

    def _autofix_stats_write(self, data):
        """ATOMIKUS írás (2026-10-11): ideiglenes fájl + fsync + os.replace. A régi
        `open(p, 'w')` előbb kiürítette a fájlt - egy BSOD/áramszünet az írás közben csonka
        JSON-t hagyott, és a következő láb az EGÉSZ lánc-memóriát elvesztette (a technikus
        által megtartott csomagokat is). Így a fájl mindig vagy a régi, vagy az új állapot."""
        p = self._autofix_stats_path()
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)

    def _autofix_stats_add(self, installed):
        """Egy láb telepítés-számának hozzáfűzése a `legs` listához."""
        legs = self._autofix_stats_get('legs') or []
        legs.append({'installed': int(installed), 'time': datetime.now().isoformat(timespec='seconds')})
        self._autofix_stats_set('legs', legs)

    def _autofix_stats_set(self, key, value):
        """Tetszőleges kulcs eltárolása a lánc-állapot JSON-ban (a lábak KÜLÖN processzek,
        ezért csak fájlon át tudnak üzenni egymásnak). A láncot nem akasztja meg, de a
        hibát WARNING-gal naplózza."""
        try:
            data = self._autofix_stats_read()
            data[key] = value
            self._autofix_stats_write(data)
        except Exception as e:
            logging.warning(f"[AUTOFIX-STATS] '{key}' mentése sikertelen: {e}")

    def _autofix_stats_get(self, key, default=None):
        """A _autofix_stats_set párja. Hiányzó kulcsnál (vagy olvashatatlan fájlnál, amit a
        _autofix_stats_read naplóz) a default."""
        return self._autofix_stats_read().get(key, default)

    def _finish_pending_deletes(self, task_id='autofix'):
        """A beragadt eszközverem miatt félbehagyott törlések BEFEJEZÉSE a friss boot után.

        Az előző láb (0. LÉPÉS) csak akkor hagy itt listát, ha a pnputil beleakadt egy
        eltávolíthatatlan csomagba - ilyenkor a maradékot nem erőltette, mert újraindítás
        előtt csomagonként ~1,5-2,5 percbe telt volna. Újraindítás után ugyanaz a csomag
        0,5 mp alatt törlődik (terepen mérve), tehát itt fut le gyorsan, EXTRA ÚJRAINDÍTÁS
        NÉLKÜL - ez a lánc amúgy is meglévő reboot-ját használja ki.

        Biztonsági korlát: csak azokat a csomagokat törli, amelyek MÉG MINDIG ugyanazzal az
        eredeti INF-névvel szerepelnek a DriverStore-ban - így egy időközben újraszámozott
        oemXX.inf semmiképp nem egy friss drivert töröl le.

        Visszatérés: (állapot, hány csomag törlődött) - az állapot 'ok' (végigért) vagy
        'wedged' (megint beragadt; a hívó dönt az újabb reboot-körről)."""
        pending = self._autofix_stats_get('pending_deletes') or []
        if not pending:
            return 'ok', 0
        self._autofix_stats_set('pending_deletes', [])

        listed, why = self._driver_list_checked()
        if listed is None:
            self.emit('task_progress', {'task': task_id, 'log': f'⚠️ A driver-lista nem kérdezhető le ({why}) - a korábban félbehagyott {len(pending)} csomag törlése kimarad: {", ".join(p.get("original") or p.get("published") or "?" for p in pending[:8])}\n'})
            return 'ok', 0
        current = {d.get('published', '').lower(): d for d in listed}
        todo = []
        for p in pending:
            pub = (p.get('published') or '').lower()
            cur = current.get(pub)
            # Csak akkor töröljük, ha ugyanaz az EREDETI INF név van most is a helyén.
            if cur and (cur.get('original') or '').lower() == (p.get('original') or '').lower():
                todo.append(p)
        if not todo:
            self.emit('task_progress', {'task': task_id, 'log': 'ℹ️ A korábban félbehagyott csomagok már nincsenek a rendszerben.\n'})
            return 'ok', 0

        self.emit('task_progress', {'task': task_id, 'log': f'🗑 Az újraindítás előtt beragadt {len(todo)} driver törlésének befejezése...'})
        pre_nodes = None    # a tiszta lapnak: melyik eszköz melyik INF-en futott a törlés előtt
        try:
            from app.win32 import enumerate_device_nodes
            pre_nodes = enumerate_device_nodes()
        except Exception as e:
            logging.warning(f"[DEVCLEAN] A söprés előtti eszközfa nem olvasható: {e}")
        done, left, in_use, deleted_names = 0, [], [], []

        def _wedged(i):
            # A "használatban" csomagok is maradnak a listán (2026-12-22): a Spooler-kör rájuk még nem
            # futott le, és eddig némán kiestek; ami pedig bizonyítottan nem törölhető, az névvel látszik.
            # A beragadt csomag a sor VÉGÉRE kerül (2026-12-23): eddig mindig ő jött elsőnek, és a mögötte
            # állókat soha nem próbáltuk meg.
            self._autofix_stats_set('pending_deletes', in_use + todo[i + 1:] + [todo[i]])
            self._defer_clean_slate(pre_nodes, deleted_names, task_id)
            for f in left:
                self.emit('task_progress', {'task': task_id, 'log': f'   • nem törölhető: {f}'})
            return 'wedged', done
        for i, p in enumerate(todo):
            if getattr(self, '_cancel_flag', False):
                raise Exception("Magyar_Megszakit_Flag")
            name = p['published']
            res = drivers_core.delete_driver_package(self._run, name, timeout=DELETE_DRIVER_TIMEOUT)
            if spawn_failed(res):
                self.emit('task_progress', {'task': task_id, 'log': f'⚠️ {name}: a Windows nem tud több folyamatot indítani - a törlés itt megáll.'})
                return _wedged(i)
            if drivers_core.delete_stalled(res):
                # Megint beragadt egy csomagon: a maradékot ismét félretesszük, a hívó
                # dönti el, hogy megéri-e még egy reboot-kör (lásd AUTOFIX_MAX_DELETE_ROUNDS).
                self.emit('task_progress', {'task': task_id, 'log': f'⏱️ {name}: ismét beragadt eszközverem - a maradék {len(in_use) + len(todo) - i} csomag későbbre marad.'})
                return _wedged(i)
            if drivers_core.delete_succeeded(res):
                done += 1
                deleted_names.append(name)
            elif drivers_core.delete_blocked_in_use(res):
                in_use.append(p)
            else:
                left.append(f"{name} ({p.get('original', '')})")
                logging.warning(f"[AUTOFIX-DELETE] A félbehagyott csomag most sem törölhető: {name} "
                                f"({p.get('original', '')}), returncode={res.returncode}")
        if in_use:      # ugyanaz a Spooler-kör, mint a törlési fázis végén
            r = drivers_core.retry_in_use_deletes(
                self._run, in_use,
                log=lambda m: self.emit('task_progress', {'task': task_id, 'log': m}),
                check_cancel=lambda: bool(self._cancel_flag),
                timeout=DELETE_DRIVER_TIMEOUT, log_tag='AUTOFIX-DELETE')
            done += len(r['deleted'])
            deleted_names.extend(d.get('published') for d in r['deleted'])
            left.extend(r['failed'])
        if deleted_names:
            _, chain, detected = _collect_boot_path_protection(self._run)
            self._autofix_clean_slate(pre_nodes, deleted_names, chain, detected, task_id)
        self.emit('task_progress', {'task': task_id, 'log': f'{"✅" if not left else "⚠️"} Befejezve: {done}/{len(todo)} maradék driver törölve.' + ('\n' if not left else '')})
        for f in left:
            self.emit('task_progress', {'task': task_id, 'log': f'   • nem törölhető: {f}'})
        return 'ok', done

    def _autofix_leg_count(self):
        """Hány TELEPÍTŐ láb futott már le ebben a láncban (az AUTOFIX_MAX_INSTALL_LEGS
        plafonhoz). Hibánál 0 - a plafon ilyenkor nem lép közbe, de a lánc a szokásos
        "nincs több telepíthető driver" feltétellel akkor is leáll."""
        return len(self._autofix_stats_get('legs') or [])

    def _autofix_stats_total_and_clear(self):
        """A korábbi lábak összesített telepítés-száma; a fájl törlődik (a következő
        lánc tiszta lappal indul)."""
        total = sum(int(leg.get('installed') or 0) for leg in self._autofix_stats_get('legs') or [])
        # Amit a WU sikeresnek jelentett, de az eszköz nem kapta meg, és újra fel kellett tenni, az EGY driver.
        total = max(0, total - len(self._autofix_stats_get('wu_ok_retry') or []))
        self._autofix_stats_clear()
        catalog_chain_mem_clear('a lánc véget ért')
        return total

    def _fix_driver_regressions(self, pre_drivers, task_id='autofix'):
        """GYÁRI -> ALAPDRIVER REGRESSZIÓK felderítése, javítási kísérlet, jelentés.

        MIÉRT (terepi eset, ThinkPad T580, 2026-08-25 - a naplósor szó szerint):
            Installing best driver (oem19.inf) on device 'ACPI\\LEN009B'
            Strong Name=oem19.inf:...:LENOVO_GROUP53_InterTouch_Win8_Inst:19.3.4.228
            Device NOT STARTED: Device has problem: 0x0a (CM_PROB_FAILED_START)
        A gyári Synaptics driver felment, de FUTÓ RENDSZEREN nem tudott elindulni, mire a
        Windows visszaesett az általános `msmouse.inf`-re. Az általános driver hibátlanul
        elindul, tehát a hibakód 0 lett, és a lánc `✅ Nem maradt hibakódos eszköz`-t
        jelentett - miközben a tapipad szaggatott és elvesztette a trackinget, mert
        PS/2-emulációban futott a precíziós út helyett.

        Két tanulság épült ebbe a lépésbe:
          1. A HIBAKÓD NEM ELÉG. Az "ugyanaz az eszköz gyári driveren futott a fix előtt,
             most meg alapdriveren" összevetés elkapja azt, amit a hibakód elvileg sem tud.
          2. A JAVÍTÁS ITT INGYEN VAN. A csomag ott van a DriverStore-ban (a lánc most
             telepítette), és a záró ülepítő újraindítás UTÁN vagyunk - friss bootnál az a
             kötés jó eséllyel sikerül, ami futó rendszeren nem. Ez NEM a tiltott
             "mentsük el a régit és rakjuk vissza" minta: a MOST telepített, aktuális
             csomag telepítésének befejezése, nem a fix előtti állapot konzerválása.

        Visszatérés: (javítva, megmaradt_regresszió) darabszám."""
        fixed = regressed = 0
        if not pre_drivers:
            return 0, 0
        try:
            now = self._get_installed_driver_info() or {}
            names = {}
            # Csak a megjelenített nevekhez kell: bukásnál a PnP-azonosító marad a név.
            for d in _filter_wu_scan_devices(self._query_pnp_devices() or []):
                names[(d.get('pnp_id') or '').upper()] = d.get('name') or ''

            suspects = []
            for pnp, before in pre_drivers.items():
                info = now.get(pnp)
                if not info:
                    continue                     # az eszköz nincs jelen - nem a mi dolgunk
                if not _is_inbox_driver(info):
                    continue                     # gyári driveren fut, rendben
                suspects.append((pnp, before, info))
            if not suspects:
                logging.info("[REGRESSZIO] Nincs olyan eszköz, ami gyáriról alapdriverre esett vissza.")
                return 0, 0

            self.emit('task_progress', {'task': task_id, 'log': f'\n🔧 {len(suspects)} eszköz a fix ELŐTT gyári driveren futott, most Windows-alapdriveren van - javítási kísérlet...', 'indeterminate': True})
            for pnp, before, info in suspects:
                dev_name = names.get((pnp or '').upper()) or pnp
                orig = (before.get('original') or before.get('inf') or '')
                logging.warning(f"[REGRESSZIO] {dev_name}: ELŐTTE {orig} ({before.get('provider')} "
                                f"{before.get('version')}) -> MOST {info.get('inf')} ({info.get('provider')})")
                cls = (before.get('class') or '').strip().upper()
                if cls in FIRMWARE_RISK_CLASSES:
                    # A firmware-csomag nem driver: a lánc sosem telepíti (nem felejtő memóriát ír).
                    regressed += 1
                    self._note_lost_vendor_driver(
                        dev_name, before, 'szándékos: a fix firmware-csomagot nem telepít', intended=True)
                    logging.info(f"[REGRESSZIO] {dev_name}: firmware-osztály, a fix szándékosan nem telepíti ({orig}).")
                    continue
                # A tárolónál a csomag megléte sem számít (2026-12-22): amíg a keresés az `oemNN` számmal
                # ment, itt soha nem volt útvonal; a jó névvel megtalált csomagot a lánc akkor sem teheti fel.
                path = driverstore_package_inf(orig) if orig and cls not in STORAGE_RISK_CLASSES else None
                if cls in STORAGE_RISK_CLASSES:
                    # SZÁNDÉKOS ÁLLAPOT (2026-11-04, szűkített boot-védelem): egy szabványos
                    # NVMe/AHCI vezérlő gyári driverét a fix törli, a Windows sajátja viszi
                    # tovább, tárolót pedig a lánc soha nem telepít. A jelentésben MARAD (az
                    # elveszett gyári driverek listája szűrés nélküli), de nem teendőként.
                    regressed += 1
                    self._note_lost_vendor_driver(
                        dev_name, before, f'szándékos: most a Windows saját tároló-driverén fut ({info.get("inf")}), '
                        f'a fix tároló-drivert nem telepít; a régi a törlés előtti mentésben megvan', intended=True)
                    self.emit('task_progress', {'task': task_id, 'log': f'   ℹ️ {dev_name}: a Windows saját tároló-driverén fut ({info.get("inf")}) - ez a szándékos állapot.'})
                    logging.info(f"[REGRESSZIO] {dev_name}: tároló-vezérlő, szándékosan a Windows saját "
                                 f"driverén ({info.get('inf')}); a gyári {orig} nincs a gépen.")
                    continue
                if not path:
                    regressed += 1
                    self._note_lost_vendor_driver(dev_name, before, 'a gyári csomag már nincs a gépen')
                    self.emit('task_progress', {'task': task_id, 'log': f'   ⚠️ {dev_name}: a gyári driver ({orig or "?"}) nincs a DriverStore-ban - nem tudjuk visszakötni.'})
                    logging.warning(f"[REGRESSZIO] {dev_name}: a(z) {orig} csomag nincs stage-elve, nincs mit újrakötni.")
                    continue
                # A javítás KÖZÖS MAGON megy (app/gui/rebind.py): újratelepítés, majd - ha
                # az nem elég - a csomópont eltávolítása. Ugyanazt a kódot használja a kézi
                # "Eszközök újrakötése" gomb is, hogy a kettő sose csússzon szét.
                # ITT CSAK AZ ÚJRATELEPÍTÉS (2026-12-22): a záró lábon ez után már nincs újraindítás, és a
                # rendszerlemez láncát sem nézi - egy eltávolított eszköz halott maradna. Az eltávolítás a
                # záró újrakötő kör dolga (`_rebind_sweep`: boot-lánc védelem + saját újraindítás).
                state = self._rebind_device(pnp, path, dev_name, before.get('class') or '', task_id,
                                            allow_remove=False)
                after = (self._get_installed_driver_info() or {}).get(pnp) or {}
                if state == 'fixed' and after and not _is_inbox_driver(after):
                    fixed += 1
                    self.emit('task_progress', {'task': task_id, 'log': f'   ✅ {dev_name}: visszakötve a gyári driverre ({after.get("inf")}).'})
                    logging.warning(f"[REGRESSZIO] SIKER: {dev_name} -> {after.get('inf')} ({after.get('provider')})")
                else:
                    regressed += 1
                    self._note_lost_vendor_driver(dev_name, before, 'a gyári driver a gépen van, de az eszköz nem vette át')
                    # EZT KI KELL MONDANI. Pont az a néma hiba, ami miatt a technikus egy
                    # látszólag hibátlan gépet vesz át, aztán az ügyfélnél derül ki.
                    self.emit('task_progress', {'task': task_id, 'log': f'   ⚠️ {dev_name}: a gyári driver ({orig}) a gépen van, de az eszköz most a Windows alapdriverén fut.'})
                    self.emit('task_progress', {'task': task_id, 'log': f'      Ez működik, de gyengébb (pl. tapipadnál szaggatás, elveszett tracking). Teendő: a gyártó letöltőoldaláról telepítsd kézzel.'})
                    logging.error(f"[REGRESSZIO] MEGMARADT: {dev_name} - a gyári {orig} nem kötött rá, "
                                  f"marad {after.get('inf')}.")
        except Exception as e:
            logging.warning(f"[REGRESSZIO] A regresszió-ellenőrzés hibára futott (nem kritikus): {e}", exc_info=True)
        logging.info(f"[REGRESSZIO] Eredmény: {fixed} azonnal javítva, {regressed} megmaradt.")
        return fixed, regressed

    def _note_lost_vendor_driver(self, dev_name, before, why, intended=False):
        """Egy ELVESZETT gyári driver feljegyzése a ZÁRÓ JELENTÉSHEZ (2026-09-07).

        MIÉRT KELL (terepi napló, ASRock B450M-HDV, 2026-09-04): a lánc törölte az
        `oem6.inf`-et (AMD 24.10.0.1) a HD Audio Controllerről, a visszakötés nem
        sikerült (a csomag már nem volt a gépen), és a program ezt menet közben ki is
        írta - a záró `🏭 ... Windows-alapdriveren maradt` lista viszont CSAK a monitort
        tartalmazta. Márpedig a technikus a végén azt a listát olvassa el, és az volt a
        teendő-lista. Egy elveszett gyári driver pedig nem ugyanaz a kategória, mint egy
        eszköz, amihez sosem létezett csomag: itt a gép VESZTETT valamit a fix során.

        Azért nem elég a `_health_report_worth_listing`-re bízni, mert az pont ezt a
        készüléket szűrné ki (nincs hozzá stage-elt csomag - lásd a 2026-09-03-i
        szűkítést), vagyis a legfontosabb sor esne ki. Ezért a regressziók MINDIG,
        szűrő nélkül bekerülnek, külön szekcióban."""
        try:
            if not hasattr(self, '_health_lost_vendor'):
                self._health_lost_vendor = []
            self._health_lost_vendor.append({
                'name': dev_name,
                'inf': (before or {}).get('inf') or '?',
                'provider': (before or {}).get('provider') or '?',
                'version': (before or {}).get('version') or '?',
                'why': why,
                'intended': intended,
            })
        except Exception as e:
            logging.debug(f"[REGRESSZIO] Az elveszett driver feljegyzése nem sikerült: {e}")

    def _autofix_closing_rebind(self):
        """A lánc ZÁRÓ ÚJRAKÖTŐ KÖRE. Visszatérés: újraindulunk-e miatta.

        A kézi gombbal KÖZÖS magot futtatja (`_rebind_sweep`), csak a keretezés más: itt
        nincs külön task és nincs visszaszámlálós újraindítás, mert a lánc a saját ütemezett
        lábával indul újra - a technikus nincs a gép mellett, épp ez a lényeg.

        Ha egyetlen csomópontot sem kellett eltávolítani, NEM indítunk újra: a lezárás
        ugyanebben a lábban megy tovább (fölösleges reboot = fölösleges perc a kávészünetből).

        Hibára SOSEM bukik el a lánc lezárása: ez a kör kényelmi javítás, nem feltétel.
        Ilyenkor viszont a naplóban WARNING marad, mert a "miért maradt alapdriveren?"
        kérdésre a záró jelentés önmagában nem adna választ."""
        try:
            fixed, failed, pending = self._rebind_sweep('autofix')
        except Exception as e:
            logging.warning(f"[AUTOFIX] A záró újrakötő kör hibára futott (nem kritikus): {e}", exc_info=True)
            self.emit('task_progress', {'task': 'autofix', 'log': '⚠️ A záró újrakötő kör nem futott le teljesen - a driverek ettől még fent vannak.'})
            return False

        if fixed:
            self.emit('task_progress', {'task': 'autofix', 'log': f'✅ {fixed} eszköz azonnal átvette a gyári drivert.'})
        if failed:
            self.emit('task_progress', {'task': 'autofix', 'log': f'⚠️ {len(failed)} eszközt nem sikerült újra felderíttetni: {", ".join(failed[:6])}'})
        if not pending:
            logging.info("[AUTOFIX] A záró újrakötő kör nem igényel újraindítást.")
            return False

        # A csomópontok már NINCSENEK meg - ezek az eszközök CSAK az újraindítás után
        # élednek fel. A lánc innen kötelezően újraindul, akkor is, ha a felhasználó közben
        # a Mégsére nyomott: egy billentyűzet nélkül átadott gép rosszabb, mint egy plusz
        # reboot. Megszakításkor viszont a lánc NEM folytatódik - a feladatot töröljük, és
        # a gép csak azért indul újra, hogy az eszközök visszajöjjenek.
        self.emit('task_progress', {'task': 'autofix', 'log': f'\n🔄 {len(pending)} eszköz csomópontja eltávolítva - a Windows az újraindítás után deríti fel őket újra, ekkor kapják meg a gyári drivert.'})
        if self._cancel_flag:
            logging.warning(f"[AUTOFIX] Megszakítás a záró újrakötő körben, de {len(pending)} eszköz "
                            f"csomópontja már nincs meg - a gép a helyreállásukhoz újraindul, a lánc nem folytatódik.")
            self.emit('task_progress', {'task': 'autofix', 'log': '⏹️ Leállítás kérve. A gép ettől még újraindul, különben az imént eltávolított eszközök nem működnének - a lánc viszont NEM folytatódik.'})
            self._run(["powershell", "-NoProfile", "-Command", 'Unregister-ScheduledTask -TaskName "DriverVarazsloResume" -Confirm:$false -ErrorAction SilentlyContinue'], ok_codes=(0, 1))
            self._autofix_overlays_restore()
            self._autofix_clean_dead_filters()
            self._restart_now('autofix', continues=False)
            return True
        try:
            self._schedule_autofix_resume('--resume-autofix')
        except Exception as e:
            # Az eltávolított csomópontok miatt az újraindítás itt NEM maradhat el (lásd fent).
            logging.error(f"[AUTOFIX] {e} - a gép a záró újrakötés miatt ettől még újraindul.")
            self.emit('task_progress', {'task': 'autofix', 'log': '⚠️ A folytató feladat nem regisztrálható: a gép újraindul (az imént eltávolított eszközök miatt muszáj), de a lánc NEM folytatódik és a záró jelentés elmarad. Indítás után futtass egy szkennelést a "Driver Keresés és Telepítés" menüben.'})
            self._autofix_clean_dead_filters()
            self._restart_now('autofix', continues=False)
            return True
        self._reboot_or_cancel('Záró újrakötés - újraindulás felkészítve...')
        return True

    def _emit_missing_packages(self, pre_packages, task_id='autofix'):
        """A fix ELŐTT meglévő, de a végére VISSZA NEM KERÜLT driver-csomagok kiírása.

        Miért kell: az AutoFix minden third-party csomagot töröl, és abból indul ki, hogy
        amit a gép tényleg használ, azt a Windows Update visszaadja. Ez nem mindig igaz -
        terepen (2026-07, X670) a `vigembus.inf` (ViGEmBus, egy FELHASZNÁLÓ ÁLTAL telepített
        program drivere, a WU-ban nem is létezik) és az `amdafd.inf` (generikus CC_ HWID-je
        miatt a párosítás sosem találja meg) örökre eltűnt, teljesen némán. Nem tudjuk
        automatikusan visszatenni őket (nincs honnan), de a szerviznek TUDNIA kell róla,
        hogy a program újratelepítésével pótolható. Csak tájékoztat, semmit nem módosít.

        A párosítás az EREDETI INF-néven megy (`original`), nem a publikált oemXX.inf-en:
        utóbbi újratelepítés után más sorszámot kap (terepen a wireguard.inf oem1 maradt,
        de az amdgpio2.inf oem25-ből oem13 lett)."""
        if not pre_packages:
            return
        try:
            listed, why = self._driver_list_checked()
            if listed is None:
                # Üres listával MINDEN csomag "eltűntnek" látszana - inkább kimondjuk, hogy nem tudjuk.
                self.emit('task_progress', {'task': task_id, 'log': f'⚠️ A "visszakerült-e minden csomag" ellenőrzés kimarad: a driver-lista nem kérdezhető le ({why}).'})
                return
            current = [d for d in listed if d.get('original')]
            now = {(d.get('original') or '').strip().lower() for d in current}
            gone = [p for p in pre_packages
                    if (p.get('original') or '').strip().lower() not in now]
            if not gone:
                self.emit('task_progress', {'task': task_id, 'log': '✅ Minden korábbi driver-csomag visszakerült (vagy újabbra cserélődött).'})
                return

            # HÁROM CSOPORT, nem egy. A puszta "ez az INF-név nincs meg" félrevezet: terepen
            # (2026-07-25) a listára került az `nv_dispi.inf` (helyette az `nvle.inf` van fent,
            # ugyanattól a gyártótól, ugyanabban az osztályban) és 11 db Razer csomag, holott
            # az egér VÉGIG BE VOLT DUGVA és működik - a WU csak egy másik, általánosabb Razer
            # csomagot rakott fel. A régi szöveg ezekre azt tanácsolta, hogy "dugd be az
            # eszközt", ami ilyenkor konkrétan téves. Ezért:
            #   - lecserélve: ugyanattól a gyártótól UGYANABBAN az osztályban van csomag;
            #   - más csomagra váltott: a gyártótól van csomag, de más osztályban;
            #   - tényleg eltűnt: a gyártótól semmi nincs fent -> ez az igazi teendő.
            def _prov(p):
                return (p.get('provider') or '').strip().lower()

            def _cls(p):
                return (p.get('class') or '').strip().lower()

            def _same_vendor(a, b):
                a, b = _prov(a), _prov(b)
                return bool(a) and bool(b) and (a.startswith(b) or b.startswith(a))

            # AMI BIZONYÍTOTTAN ELVESZETT, AZ NEM "LECSERÉLŐDÖTT" (2026-11-09, MSI MS-7D69): az
            # amdhdaudbus.inf a "lecserélődött (az eszköz működik)" listán állt, miközben a
            # regresszió-jelentés szerint az eszköze a Windows hdaudbus.inf-jére esett vissza.
            # Az ilyen csomag a két jóindulatú csoportból kimarad - a ❗ szekció mondja ki.
            lost_keys = {((l.get('provider') or '').strip().lower(), (l.get('version') or '').strip())
                         for l in (getattr(self, '_health_lost_vendor', None) or [])}
            lost_pkgs = [p for p in gone if (_prov(p), (p.get('version') or '').strip()) in lost_keys]
            if lost_pkgs:
                logging.info(f"[AUTOFIX] Nem soroljuk a 'lecserélődött' csomagok közé (az eszköze elvesztette "
                             f"a gyári driverét, a ❗ szekció írja ki): {[p.get('original') for p in lost_pkgs]}")
            replaced, vendor_other, missing = [], [], []
            for p in gone:
                same_vendor = [c for c in current if _same_vendor(p, c)]
                if same_vendor and p in lost_pkgs:
                    continue
                if any(_cls(c) == _cls(p) for c in same_vendor):
                    replaced.append(p)
                elif same_vendor:
                    vendor_other.append(p)
                else:
                    missing.append(p)

            def _line(p):
                prov = p.get('provider') or 'ismeretlen gyártó'
                ver = p.get('version') or '?'
                cls = p.get('class') or ''
                return f"   • {p.get('original')} - {prov} ({ver}){f' [{cls}]' if cls else ''}"

            # A két JÓINDULATÚ csoport képernyő-listája felül van korlátozva: terepen
            # (2026-07-28, a Razer-csomagbloat utáni első futás) a "lecserélődött" csoport
            # 175 tételes fala az összefoglaló minden hasznos sorát kigörgette a képernyőről.
            # A teljes névsor ilyenkor EGY log-sorba kerül (a törlési fázis amúgy is nevén
            # nevezett minden csomagot); a "tényleg eltűnt" csoport szándékosan NINCS
            # levágva - az a teendős lista, ott minden név a felhasználóé.
            BUCKET_SCREEN_MAX = 15

            def _emit_bucket(items, header):
                self.emit('task_progress', {'task': task_id, 'log': header})
                for p in items[:BUCKET_SCREEN_MAX]:
                    self.emit('task_progress', {'task': task_id, 'log': _line(p)})
                if len(items) > BUCKET_SCREEN_MAX:
                    self.emit('task_progress', {'task': task_id, 'log': f'   … és további {len(items) - BUCKET_SCREEN_MAX} hasonló csomag (a teljes névsor a debug logban).'})
                    logging.info(f"[AUTOFIX] Teljes csoport-névsor ({len(items)} db): "
                                 f"{sorted(p.get('original') or '?' for p in items)}")

            # A HANGKÁRTYA GYÁRTÓI KIEGÉSZÍTŐJE NEM "EXTRA FUNKCIÓ" (2026-11-29, a fejlesztő
            # gépe, ASRock B550 + Realtek ALC1220, Build 442): a `hdx_asrokext_avo_rtk.inf`
            # (ASRock Extension: a lapra szabott jack-kiosztás) és a `realtekapo.inf`
            # (hangfeldolgozó) a "MÁSIK csomagja került fel ... az eszköz működik" ℹ️ alatt
            # állt - a WU és a katalógus ezeket nem szállítja vissza, a hangkártya csak az
            # általános driverrel ment tovább. Ezek TEENDŐK, a gyártó oldalával.
            # CSAK AMIT EZ A GÉP HASZNÁLT (2026-12-28, HP 830 G8, az SSD előtte egy Lenovóban volt): a Lenovo
            # `hdx_lenovoext_dolby_forte_kd.inf`-jére jött a teendő, pedig a törlés előtt semmi nem használta.
            # Az ismeretlen előzmény (nincs `state` / 'unknown') továbbra is figyelmeztet (3. elv).
            from app.driverusage_core import USAGE_IDLE, USAGE_PROGRAM, USAGE_STANDBY, USAGE_UNUSED

            def _hang_kiegeszito(p):
                if p.get('state') in (USAGE_UNUSED, USAGE_IDLE, USAGE_STANDBY):
                    return False
                c = _cls(p)
                if c == 'audioprocessingobject':
                    return True
                if c != 'extension':
                    return False
                devs = ' '.join(p.get('devices') or []).lower()
                return 'audio' in devs or 'hang' in devs or (p.get('original') or '').lower().startswith('hdx')
            hang_ext = [p for p in replaced + vendor_other if _hang_kiegeszito(p)]
            if hang_ext:
                replaced = [p for p in replaced if p not in hang_ext]
                vendor_other = [p for p in vendor_other if p not in hang_ext]
                logging.warning(f"[AUTOFIX] A hangkártya gyártói kiegészítői nem jöttek vissza: "
                                f"{[p.get('original') for p in hang_ext]}")
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\n⚠️ A HANGKÁRTYA {len(hang_ext)} gyártói kiegészítője nem jött vissza (a WU és a '
                          f'katalógus nem szállítja) - a hang az általános driverrel megy, de a gépre szabott '
                          f'beállítás (csatlakozók, effektek, hangvezérlő) hiányozhat:'})
                for p in hang_ext:
                    self.emit('task_progress', {'task': task_id, 'log': _line(p)})
                self.emit('task_progress', {'task': task_id, 'log':
                          '👉 TEENDŐ: a gép (asztali gépnél az alaplap) gyártójának letöltőoldaláról az '
                          'Audio / hangdriver csomag telepítése, utána a hang kipróbálása.'})
            # „AZ ESZKÖZ MŰKÖDIK” CSAK BIZONYÍTÉKKAL (2026-12-05, a fejlesztő B450-e): az Xbox-
            # szolgáltatás két drivere (`synthgpdriver.inf`, `xboxsyntheticdeviceext.inf`) a
            # „gyártó MÁSIK csomagja került fel … az eszköz működik” alá került, mert a Gaming
            # Services (egy MÁSIK program) `xvdd`/`gameflt` csomagja ugyanúgy „Xbox” - közben a
            # szintetikus gamepad eszköz el is tűnt. Ami egy programé, az a program
            # újratelepítésével jön vissza; aminek az eszköze (példány-azonosító ÉS név szerint
            # is) nincs a gépben, az nem „működik”. Mindkettő a „NEM került vissza” csoportba megy.
            pres, demoted = None, []
            for p in replaced + vendor_other:
                why = None
                if p.get('program'):
                    why = f"programé ({p['program']})"
                elif p.get('device_ids') or p.get('devices'):
                    if pres is None:
                        pres = _present_devices() or ()
                    if pres and not (any(i.upper() in pres[0] for i in p.get('device_ids') or [])
                                     or any(_clean_dev_name(n).lower() in pres[1] for n in p.get('devices') or [])):
                        why = 'az eszköze már nincs a gépben'
                if why:
                    demoted.append(p)
                    logging.info(f"[AUTOFIX] Nem „lecserélődött”: {p.get('original')} ({p.get('provider')}) - {why}.")
            if demoted:
                replaced = [p for p in replaced if p not in demoted]
                vendor_other = [p for p in vendor_other if p not in demoted]
                missing.extend(demoted)
            # KIEGÉSZÍTŐ (Extension) CSAK UGYANAZON AZ ESZKÖZÖN CSERÉLŐDHET LE (2026-12-23, Lenovo 20Q1): a Wi-Fi
            # `prosetextension.inf`-je „LECSERÉLŐDÖTT” volt, mert az Intelnek a grafikához is van kiegészítője.
            ext_lost = []
            ext_gone = [p for p in replaced + vendor_other if _cls(p) == 'extension' and p.get('ext_devices')]
            ext_now = self._collect_extension_device_names(current) if ext_gone else None
            for p in ext_gone if ext_now is not None else []:       # None = nem eldönthető, marad a régi besorolás
                mine = {_ext_dev_key(n) for n in p['ext_devices']}
                if not any(_same_vendor(p, c) and mine & {_ext_dev_key(n) for n in ext_now.get(
                        (c.get('published') or '').strip().lower(), [])} for c in current):
                    ext_lost.append(p)
                    logging.info(f"[AUTOFIX] Nem „lecserélődött”: {p.get('original')} - ugyanennek az eszköznek "
                                 f"({p['ext_devices']}) nincs másik kiegészítője a gyártótól.")
            if ext_lost:
                replaced = [p for p in replaced if p not in ext_lost]
                vendor_other = [p for p in vendor_other if p not in ext_lost]
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\nℹ️ {len(ext_lost)} kiegészítő (Extension) csomag nem jött vissza. Az eszközt a fő drivere '
                          f'működteti, a kiegészítő csak mellé töltődik (ha az eszközzel baj van, azt a jelentés külön '
                          f'kiírja):'})
                for p in ext_lost:
                    self.emit('task_progress', {'task': task_id, 'log': f"{_line(p)} → {', '.join(p['ext_devices'][:2])}"})
            # AMIT A FIX ELŐTT SEM HASZNÁLT SEMMI (se jelenlévő eszköz, se futó szolgáltatás), AZ NEM FIGYELMEZTETÉS
            # (2026-12-23, Lenovo 20Q1: egy sosem csatlakoztatott kártyaolvasó és egy VPN-program csomagja állt a ⚠️
            # alatt „dugd be az eszközt” tanáccsal). A kihúzott eszközé ('standby') továbbra is az.
            idle = [p for p in missing if p.get('state') in (USAGE_UNUSED, USAGE_IDLE, USAGE_PROGRAM)
                    and not p.get('devices') and not p.get('device_ids')]
            missing = [p for p in missing if p not in idle]

            # MI HAJTJA MOST AZ ELTŰNT CSOMAG ESZKÖZÉT? (2026-12-23, HP 830 G8). A régi ellenőrzés a
            # csomagonkénti használat-térképet kérdezte, amiben csak GYÁRI csomagon futó eszköz van: a
            # Windows-driverre visszaesett eszközre „dugd be” jött, a MÁSIK gyártó csomagjára került hang-
            # effektre pedig „NEM találtunk pótlást”. Az eszközfa mindkettőt látja. Egy program csomagja
            # kimarad: azt a programja teszi vissza.
            other_vendor, still_here, really_gone = [], [], []
            if missing and pres is None:
                pres = _present_devices() or ()
            for p in missing:
                infs = current_infs_of(p, pres) if pres and not p.get('program') else set()
                if not infs:
                    really_gone.append(p)
                    continue
                p['_now'] = sorted(infs)
                (other_vendor if all(i.startswith('oem') for i in infs) else still_here).append(p)
                logging.info(f"[AUTOFIX] Nem jött vissza: {p.get('original')} ({p.get('provider')}), de az eszköze a "
                             f"gépben van: {p.get('devices')} - most: {p['_now']}")
            missing = still_here + really_gone

            def _emit_idle():
                if not idle:
                    return
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\nℹ️ {len(idle)} csomag nem jött vissza, de a fix előtt sem használta semmi (se jelenlévő '
                          f'eszköz, se futó szolgáltatás):'})
                for p in idle:
                    self.emit('task_progress', {'task': task_id, 'log':
                              _line(p) + (f" → programé: {p['program']}" if p.get('program') else '')})
                self.emit('task_progress', {'task': task_id, 'log':
                          '   Nincs vele teendő. Ha egy program (pl. VPN, kártyaolvasó) később hiányolja, azt a '
                          'programot kell újratelepíteni.'})
            if replaced:
                _emit_bucket(replaced, f'\nℹ️ {len(replaced)} csomag LECSERÉLŐDÖTT ugyanannak a gyártónak egy másik csomagjára (az eszköz működik):')
            if vendor_other:
                _emit_bucket(vendor_other, f'\nℹ️ {len(vendor_other)} csomag helyett a gyártó MÁSIK csomagja került fel (jellemzően általánosabb; az eszköz működik, de a gyártói szoftver extra funkciói hiányozhatnak):')
            if other_vendor:
                by_pub = {(c.get('published') or '').strip().lower(): c for c in current}
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\nℹ️ {len(other_vendor)} csomag helyett MÁSIK gyártó csomagja hajtja az eszközt (nincs teendő):'})
                for p in other_vendor:
                    now_pkgs = ', '.join(f"{c.get('original')} - {c.get('provider')} ({c.get('version')})" if c else i
                                         for i in p['_now'] for c in [by_pub.get(i)])
                    self.emit('task_progress', {'task': task_id, 'log':
                              f"{_line(p)} → {', '.join((p.get('devices') or [])[:2])}: {now_pkgs}"})
            if not missing:
                self.emit('task_progress', {'task': task_id, 'log':
                          '✅ A külön felsoroltakon kívül minden csomag visszakerült vagy lecserélődött.'
                          if idle or ext_lost or other_vendor else '✅ Nincs olyan csomag, ami nyom nélkül eltűnt volna.'})
                _emit_idle()
                return

            # NEGYEDIK CSOPORT: az eszköz JELEN VAN, csak nincs hozzá csomag sehol.
            # A törlés előtt feljegyeztük, melyik eszköz(ök) használták a csomagot; ha
            # valamelyik most is ott van a gépben, akkor a "dugd be az eszközt" tanács
            # egyszerűen téves - a program mindent megkeresett, a WU és a katalógus sem
            # ismer hozzá gyári csomagot. Ilyenkor a gyártó letöltőoldala a teendő.
            # (Terepi eset: AOC AG276QZD2 monitor - a gyári monitor-INF-fel a gyári ICC
            # színprofil is elveszett, és a Kijelző nézet is emiatt mutat "Generic PnP
            # Monitor"-t.)
            if still_here:
                self.emit('task_progress', {'task': task_id, 'log': f'\n⚠️ {len(still_here)} db csomaghoz NEM találtunk pótlást, pedig az eszköz A GÉPBEN VAN:'})
                for p in still_here:
                    drv = ', '.join(i or 'nincs drivere' for i in p['_now'])
                    self.emit('task_progress', {'task': task_id, 'log':
                              f"{_line(p)} → {', '.join((p.get('devices') or [])[:2])} (most: {drv})"})
                # „Nem ismer hozzá csomagot” csak TELJES keresés után mondható (3. elv).
                self.emit('task_progress', {'task': task_id, 'log':
                          '   Ezek GYÁRI driver nélkül, a Windows saját driverén futnak (vagy driver nélkül állnak). '
                          + ('A driver-keresés most nem volt teljes, ezért lehet hozzájuk csomag.'
                             if getattr(self, '_autofix_summary_gaps', None) else
                             'Sem a Windows Update, sem a Microsoft Update Catalog nem adott hozzájuk gyári csomagot.')})
                # A SZÖVEG NEM HIVATKOZHAT A "gyártói kártyákra": azok a link-kártyák
                # 2026-09-02-án (videokártya) és 09-18-án (gép/alaplap) TELJESEN kikerültek
                # a programból, tehát a technikus egy nem létező felületi elemet keresett.
                # Ugyanaz a hibaosztály, mint a megszüntetett tároló/firmware-jelölőnégyzetre
                # küldő szövegek - ha egy döntés megszüntet egy felületi elemet, a TELJES
                # szövegkészletben rá kell keresni, mert egy elemhez több szöveg tartozik.
                self.emit('task_progress', {'task': task_id, 'log': '👉 TEENDŐ: az eszköz GYÁRTÓJÁNAK letöltőoldaláról pótolható, kézzel (monitornál ezzel a gyári színprofil is visszajön).'})

            if not really_gone:
                _emit_idle()
                return
            # AMIT EGY MOST IS TELEPÍTETT PROGRAM TETT FEL, azt nem bedugással kell pótolni (2026-12-23, Dell G15:
            # `dellinstrumentation.inf`, Dell Core Services). Előtte külön csoport, a program nevével.
            owned = [p for p in really_gone if p.get('program')]
            missing = [p for p in really_gone if not p.get('program')]
            if owned:
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\n⚠️ {len(owned)} csomag NEM került vissza, mert egy telepített programé (a Windows Update '
                          f'nem szállítja):'})
                for p in owned:
                    self.emit('task_progress', {'task': task_id, 'log': _line(p) + f" → programé: {p['program']}"})
                self.emit('task_progress', {'task': task_id, 'log':
                          '👉 TEENDŐ: ha kell a program, telepítsd újra (vagy javítsd), az visszateszi a driverét: '
                          + ', '.join(sorted({p['program'] for p in owned})) + '.'})
            if not missing:
                _emit_idle()
                return
            self.emit('task_progress', {'task': task_id, 'log': f'\n⚠️ {len(missing)} db csomag NEM került vissza a fix után:'})
            for p in missing:
                self.emit('task_progress', {'task': task_id, 'log': _line(p)})
            # A leggyakoribb ok NEM az, hogy a WU "nem ismeri" a csomagot, hanem hogy az
            # eszköz nem volt CSATLAKOZTATVA a fix alatt: a WU (és a mi párosításunk is)
            # csak JELENLÉVŐ hardverre ad drivert, tehát a kihúzott bluetooth-dongle /
            # kontroller / nyomtató drivere törlődik, de nem tud visszajönni. Ez nem hiba
            # (a teljes törlés a fix lényege), csak tudni kell róla - és van rá teendő.
            self.emit('task_progress', {'task': task_id, 'log': 'Ennek három oka lehet:'})
            self.emit('task_progress', {'task': task_id, 'log': '   1) Az eszköz NEM VOLT BEDUGVA a fix alatt - a Windows Update csak a jelenlévő hardverhez ad drivert.'})
            self.emit('task_progress', {'task': task_id, 'log': '   2) Külön telepített program drivere volt (pl. VPN, kontroller-emulátor), amit a WU nem is szállít.'})
            # 2026-12-28 (HP 830 G8, Lenovóból áttett SSD): mind a 8 felsorolt csomag a másik gépé, vagy egy
            # lecserélt fő driver szoftveres kiegészítője volt; ezeket nincs mit bedugni.
            self.emit('task_progress', {'task': task_id, 'log': '   3) Másik gép drivere volt (ez a Windows / SSD korábban másik gépben futott), vagy a régi fő driver szoftveres kiegészítője - ilyenkor nincs teendő.'})
            self.emit('task_progress', {'task': task_id, 'log': '👉 TEENDŐ: ha ehhez a géphez tartozik, dugd be az eszközt, majd futtass egy szkennelést a "Driver Keresés és Telepítés" menüben - a program megkeresi hozzá a drivert. Programhoz tartozó drivernél telepítsd újra az adott programot.'})
            _emit_idle()
        except Exception as e:
            logging.warning(f"[AUTOFIX] Eltűnt csomagok összevetése sikertelen (nem kritikus): {e}", exc_info=True)

    def _collect_extension_device_names(self, drivers):
        """{publikált INF: [jelenlévő eszköznevek]} a gépen lévő kiegészítő (Extension) csomagokra; None, ha
        nem olvasható (akkor nem döntünk róla, 3. elv)."""
        try:
            from app.driverusage_core import extension_nodes, read_inf_facts
            from app.win32 import enumerate_device_nodes
            pubs = [(d.get('published') or '').strip().lower() for d in drivers or []
                    if (d.get('class') or '').strip().lower() == 'extension']
            nodes = [n for n in enumerate_device_nodes() if n.get('present')]
            return {pub: [n.get('friendly') or n.get('desc') or n.get('id') for n in extension_nodes(f.get('hwids'), nodes)]
                    for pub, f in read_inf_facts(pubs).items()}
        except Exception as e:
            logging.warning(f"[AUTOFIX] A kiegészítő csomagok eszközei nem olvashatók: {e}", exc_info=True)
            return None

    @staticmethod
    def _health_report_worth_listing(dev, inst, pkg_devices=None):
        """Érdemes-e ezt az inbox-driveres eszközt KIÍRNI a záró egészségjelentésbe?

        Nem szűrő a keresés felé: a katalógust minden eszközre megkérdezzük. Ez kizárólag
        azt dönti el, hogy a szerelőnek van-e ezzel TEENDŐJE - lásd _emit_driver_health.

        Két feltétel, mindkettő kell:
          1) konkrét, gyártó-kódos hardver-azonosító (is_specific_hwid). Egy típuskódos
             azonosítóra (ACPI\\VEN_PNP&DEV_0100 - rendszeridőzítő, ROOT\\..., *PNP...)
             eleve nem létezik gyári csomag, és a katalógus is csak vaktalálatot adna rá.
          2) az eszköz nem Windows busz-/beviteli-/szoftver-INF-en fut
             (HEALTH_REPORT_SKIP_INFS): PCI-híd, USB-gyökérhub, WAN Miniport, HID-egér.
        """
        if not is_specific_hwid(dev.get('id') or ''):
            return False
        # KIVÉTEL A SKIP-LISTA ALÓL: a MUTATÓESZKÖZÖK és billentyűzetek közül azok, amiknek
        # GYÁRTÓ-KÓDOS azonosítójuk van (pl. a ThinkPad tapipadja: ACPI\VEN_LEN&DEV_009B).
        #
        # Terepen (T580, 2026-08-25) a gyári Synaptics driver felment, de az eszköz nem
        # indult el rajta (CM_PROB_FAILED_START), mire a Windows visszaesett a generikus
        # `msmouse.inf`-re. Az `msmouse.inf` rajta van a skip-listán, ezért a jelentés nem
        # csak elhallgatta a problémát, hanem azt írta ki, hogy "billentyűzet/egér -
        # ezekhez gyári driver nem is létezik" - ami egy precíziós tapipadnál konkrétan
        # téves (a Lenovo katalógusában ott az UltraNav csomag). A skip-lista célja az,
        # hogy a gyári driverrel NEM rendelkező eszközöket ne emlegesse (általános USB-egér,
        # PCI-híd, WAN Miniport); egy gyártó-kódos beviteli eszköz nem ilyen.
        # A KIVÉTEL NEM VONATKOZIK A USB-RE CSATLAKOZÓ PERIFÉRIÁKRA (2026-08-25, mérve).
        # A `_VENDOR_CODED_RE` a `VID_`-re is illeszkedik, márpedig MINDEN USB-s egér,
        # billentyűzet és headset ilyen azonosítót visel - a dev gépen ettől 36 soros lett a
        # jelentés, amiből 34 sor `HID\VID_046D&PID_C534` típusú külső periféria volt, ami
        # HELYESEN fut a Windows HID-driverén. Ez pont az a "42 sorból 40 zaj" hiba, amit ez
        # a szűrő megszüntetni hivatott. A kivétel célja a BEÉPÍTETT beviteli eszköz
        # (`ACPI\VEN_LEN&DEV_009B` tapipad, `ACPI\SYNA30A0` I2C precíziós tapipad), amihez
        # a gyártó katalógusában valóban van csomag - azok viszont sosem VID_/PID_ alakúak.
        # ...ÉS A KIVÉTELHEZ BIZONYÍTÉK IS KELL, HOGY LÉTEZIK GYÁRI CSOMAG (2026-09-03,
        # terepen mérve, HP Pavilion x360 / Win11). A `VID_`/`PID_` kizárása a KÜLSŐ USB-s
        # perifériákat fogta meg, de egy laptop BEÉPÍTETT HID-eszközei `HID\VEN_HPQ&DEV_6001`
        # alakúak - `VEN_`+`DEV_`, tehát "gyártó-kódos" -, így MINDEGYIK átment a kivételen.
        # A záró jelentés ettől 21 sorra hízott, amiből 17 sor beépített HID/beviteli eszköz
        # volt (`input.inf`, `keyboard.inf`, `hidserv.inf`, `hidi2c.inf`, `msgpiowin32.inf`),
        # mind HELYESEN a Windows driverén - ugyanaz a "sok sorból kevés a valódi" hiba,
        # amit ez a szűrő megszüntetni hivatott, csak egy másik azonosító-alakon.
        #
        # A kivétel EREDETI célja egy konkrét eset volt: a T580 tapipadja, amihez a gyártó
        # katalógusában VAN csomag. A helyes feltétel tehát nem az azonosító alakja, hanem
        # az, hogy találtunk-e valaha csomagot ehhez az eszközhöz. Ezt a lánc tudja: a
        # `pkg_devices` halmaz azoknak az eszközöknek a törzsét tartalmazza, amikre a
        # keresés bármelyik forrásból adott ajánlatot, vagy amikhez van stage-elt gyári
        # csomag a gépen. Ha ilyen nincs, a technikusnak NINCS TEENDŐJE - a sor puszta zaj.
        cls = (dev.get('pclass') or '').strip().upper()
        van_csomag = bool(pkg_devices
                          and _device_stem(dev.get('pnp_id') or dev.get('id') or '')
                          in pkg_devices)
        vendor_coded_input = (cls in ('MOUSE', 'HIDCLASS', 'KEYBOARD')
                              and not _USB_PERIPHERAL_HWID_RE.search(dev.get('id') or '')
                              and van_csomag)
        if (inst.get('inf') or '').strip().lower() in HEALTH_REPORT_SKIP_INFS and not vendor_coded_input:
            return False
        return True

    @staticmethod
    def _health_remedy_text(pclasses):
        """A záró jelentés `🏭 Windows-alapdriveren maradt` listájának TEENDŐ-mondata,
        az eszközök FAJTÁJA szerint (tiszta függvény, offline tesztelhető).

        Csak az kerül bele, ami a listán tényleg szerepel: egy monitorra ne az
        alaplapgyártó oldalát ajánljuk, egy hangkártyára ne a monitorét."""
        cls = {(p or '').strip().upper() for p in pclasses or []}
        parts = []
        if 'MONITOR' in cls:
            parts.append('Monitor: a monitor gyártójának oldaláról pótolható, típusszám alapján '
                         '(a kép enélkül is jó, a gyári driver főleg a gyári színprofilt hozza).')
        if cls & {'MEDIA', 'NET', 'SYSTEM', 'USB', 'HDC', 'SCSIADAPTER', 'BLUETOOTH'}:
            parts.append('Alaplapi hang/LAN/chipset: az alaplap- vagy gépgyártó letöltőoldaláról pótolható, kézzel.')
        if cls & {'PRINTER', 'IMAGE'}:
            parts.append('Nyomtató/szkenner: a nyomtató gyártójának oldaláról pótolható.')
        if 'DISPLAY' in cls:
            parts.append('Videokártya: az NVIDIA/AMD/Intel oldaláról pótolható.')
        if not parts:
            parts.append('Az eszköz gyártójának letöltőoldaláról pótolható, kézzel.')
        return ' '.join(parts)

    def _emit_driver_health(self, devices, task_id='autofix'):
        """DRIVER-EGÉSZSÉGJELENTÉS: mely eszközök maradtak a fix végén a Windows BEÉPÍTETT
        (inbox) driverén, gyári helyett.

        Miért kell: eddig a záró összefoglaló csak azt mondta meg, mi települt, mi tűnt el
        és mi maradt hibakódos - a legcsendesebb hiányt viszont nem: azt az eszközt, ami
        hibakód nélkül, "működőnek látszva" fut a Microsoft generikus driverén, mert sem a
        WU, sem a katalógus nem adott rá gyárit. Terepen mérve (2026-07-24, ASRock B450M):
        egy hibátlanul lefutott lánc után az alaplapi hang és a LAN is így maradt - a
        szerviznek pont ezt kell tudnia, mert ilyenkor az alaplapgyártó oldaláról kell
        kézzel pótolni.

        A JELENTÉS SZŰRŐJE SZÁNDÉKOSAN SZŰKEBB, MINT A KERESÉSÉ (2026-07-28). Sokáig
        `is_generic_replace_candidate` volt a feltétel, de aznap abból kikerült az
        osztály-whitelist, a busz-enumerátor INF-tiltás és a gyártó-kódos HWID követelménye
        (a KERESÉS mostantól mindent megkérdez - lásd wu_core). A jelentés viszont ettől
        használhatatlanná vált: terepi futásban (2026-07-28, AMD Ryzen 7 5700X, 108 eszköz)
        **87 sort** írt ki "gyári driver jobb lenne" címmel - PCI-hidakat, DMA-vezérlőt,
        rendszeridőzítőt, WAN Miniportokat -, miközben az "ez így helyes" rovatba mindössze
        5 eszköz került. Pont a fordítottja annak, ami hasznos.
        Ez ugyanaz a hiba, amit egy korábbi mérés (2026-07, 99 eszköz) már megmutatott: a
        puszta "inbox driveren fut" feltétel 42 sorból 40 használhatatlant adott.

        A kereséstől eltérően itt tehát MEGMARAD a szűkítés, mert más a kérdés:
          - a keresés kérdése: "megéri-e megkérdezni a katalógust?" -> mindenre igen, egy
            eredménytelen lekérdezés ára néhány másodperc;
          - a jelentés kérdése: "van-e ezzel a szerelőnek TEENDŐJE?" -> csak ott, ahol
            egyáltalán LÉTEZHET gyári driver. Egy pci.inf-en futó PCI-hídhoz nem létezik,
            így az nem teendő, hanem zaj.
        A feltétel: konkrét (nem típuskódos) hardver-azonosító ÉS nem Windows busz-INF.

        A többi inbox-driveres eszköz csak összesített számként jelenik meg. Semmit nem
        módosít, minden hibát elnyel."""
        try:
            inst_info = self._get_installed_driver_info()
            # AMIT A FELHASZNÁLÓ KIPIPÁLT, AZT MEG SEM KERESTÜK - tehát nem állíthatjuk
            # róla, hogy "nem találtunk hozzá gyári csomagot". Terep (Build 264,
            # 2026-08-06): a tároló-jelölőnégyzet KI volt kapcsolva, a `Standard NVM
            # Express Controller` így ki sem került a keresésbe - a záró jelentés mégis a
            # "gyári driver jobb lenne, egyik forrás sem adott csomagot" listára tette.
            # A szerelő ebből azt olvassa ki, hogy a program nem talált valamit, holott
            # nem is kereste. Külön soron a helye, a valódi okkal.
            gated = STORAGE_RISK_CLASSES if not getattr(self, '_autofix_allow_storage', False) else set()
            gated_fw = FIRMWARE_RISK_CLASSES if not getattr(self, '_autofix_allow_firmware', False) else set()
            # MELY BEVITELI ESZKÖZÖKHÖZ VAN EGYÁLTALÁN GYÁRI CSOMAG A GÉPEN (2026-09-03).
            # A `_health_report_worth_listing` kivétel-szabálya ezt kérdezi: egy beépített
            # HID-eszközt csak akkor érdemes felsorolni, ha a technikusnak van vele TEENDŐJE
            # - vagyis ha létezik hozzá gyári csomag. Az `_staged_vendor_inf_for` (rebind.py)
            # pontosan ezt tudja, és a lánc végén amúgy is lefutott, tehát olcsó.
            # Hibára üres halmaz: olyankor a régi, szűkebb viselkedés marad (nem sorolunk
            # fel HID-eszközt), ami rosszabb esetben egy sort hallgat el - nem hazudik.
            self._health_pkg_devices = set()
            try:
                third = self._get_third_party_drivers() or []
                for dev in devices or []:
                    if (dev.get('pclass') or '').strip().upper() not in ('MOUSE', 'HIDCLASS', 'KEYBOARD'):
                        continue
                    path, _orig = self._staged_vendor_inf_for(dev, third)
                    if path:
                        self._health_pkg_devices.add(
                            _device_stem(dev.get('pnp_id') or dev.get('id') or ''))
                logging.info(f"[HEALTH] {len(self._health_pkg_devices)} beviteli eszközhöz van "
                             f"stage-elt gyári csomag a gépen - csak ezeket soroljuk fel "
                             f"(a többinél nincs mit tenni).")
            except Exception as e:
                logging.debug(f"[HEALTH] A gyári-csomag felmérés nem sikerült ({e}) - "
                              f"a beviteli eszközök a skip-listán maradnak.")
            worth, by_design, skipped_by_user = [], 0, []
            for dev in devices or []:
                if dev.get('err_code'):
                    continue   # a hibakódosakat a másik szekció listázza
                inst = inst_info.get((dev.get('pnp_id') or '').upper()) or {}
                if not inst or not _is_inbox_driver(inst):
                    continue
                pclass = (dev.get('pclass') or '').strip().upper()
                if pclass in gated or pclass in gated_fw:
                    skipped_by_user.append((dev, inst))
                elif self._health_report_worth_listing(dev, inst, self._health_pkg_devices):
                    worth.append((dev, inst))
                else:
                    by_design += 1
            # ELVESZETT GYÁRI DRIVEREK - MINDIG, a szűrőktől függetlenül (2026-09-07).
            # Ez a szekció áll elöl, mert ez az EGYETLEN, ahol a gép a fix miatt lett
            # rosszabb: volt gyári drivere, és most nincs. Külön mondat kell rá, mert a
            # "sosem volt hozzá csomag" eset (lentebb) egészen mást jelent a technikusnak.
            lost = getattr(self, '_health_lost_vendor', None) or []
            if lost:
                logging.warning(f"[HEALTH] {len(lost)} eszköz ELVESZTETTE a gyári driverét a lánc során: "
                                f"{[l['name'] for l in lost]}")
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\n❗ {len(lost)} eszköz a fix ELŐTT gyári driveren futott, most viszont a Windows alapdriverén van:'})
                for l in lost:
                    self.emit('task_progress', {'task': task_id, 'log':
                              f"   {'ℹ️' if l.get('intended') else '•'} {l['name']} - előtte: {l['provider']} "
                              f"{l['version']} ({l['inf']}) - {l['why']}"})
                if any(not l.get('intended') for l in lost):
                    self.emit('task_progress', {'task': task_id, 'log':
                              '👉 A gép ezekkel MŰKÖDIK, de gyengébben (pl. hangkártyánál hiányzó effektek, '
                              'tapipadnál szaggatás). A gyári drivert a gép- vagy alaplapgyártó '
                              'letöltőoldaláról érdemes kézzel pótolni.'})
                if any(l.get('intended') for l in lost):
                    self.emit('task_progress', {'task': task_id, 'log':
                              'ℹ️ A tároló-vezérlőknél (ℹ️) ez a szándékos állapot: szabványos NVMe/AHCI, a Windows '
                              'saját drivere teljes értékűen viszi. Ha mégis a gyári kellene: Mentés és '
                              'Visszaállítás → „1 kattintásos fix előtt” mentés.'})
                # Egy eszköz csak EGY listában szerepeljen: amit itt már kimondtunk, azt a
                # lenti "nincs hozzá gyári csomag" felsorolás ne ismételje meg más üzenettel.
                lost_names = {(l['name'] or '').strip().lower() for l in lost}
                worth = [(d, i) for d, i in worth
                         if (d.get('name') or '').strip().lower() not in lost_names]
            # A SZABVÁNYOS (UVC) WEBKAMERA NEM HIÁNY (2026-12-23, Dell G15 5530: hibátlan gépen „gyári driver
            # jobb lenne", teendővel). Van gép, amelyiknek a kamerájához a WU ad gyárit (Lenovo 20Q1), ezért
            # nincs a skip-listán: csak TELJES keresés után mondjuk, hogy nincs vele teendő.
            uvc = ([] if getattr(self, '_autofix_summary_gaps', None) else
                   [d for d, i in worth if (i.get('inf') or '').strip().lower() == 'usbvideo.inf'])
            worth = [(d, i) for d, i in worth if d not in uvc]
            if not worth and not by_design and not skipped_by_user and not lost and not uvc:
                self.emit('task_progress', {'task': task_id, 'log': '✅ Nincs olyan eszköz, ami Windows-alapdriveren maradt.'})
                return
            if worth:
                self.emit('task_progress', {'task': task_id, 'log': f'\n🏭 {len(worth)} eszköz Windows-alapdriveren maradt (gyári driver jobb lenne):'})
                for dev, inst in worth:
                    ver = inst.get('version') or '?'
                    inf = inst.get('inf') or '?'
                    self.emit('task_progress', {'task': task_id, 'log': f"   • {dev['name']} [{dev.get('cat', '')}] - {inf} {ver}"})
                # Nem hivatkozunk "gyártói kártyákra" - azok 2026-09-02/09-18-án kikerültek
                # a programból (lásd a `_emit_missing_packages` azonos javítását).
                # A TEENDŐ AZ ESZKÖZ FAJTÁJÁHOZ IGAZODIK (2026-09-27, terepi naplóból): a
                # régi, egyetlen mondat mindenre az "alaplapi hang/LAN/chipset -> alaplap-
                # gyártó" teendőt írta, egy monitornál is - ami ott valótlan útmutatás.
                _gaps = getattr(self, '_autofix_summary_gaps', None) or []
                self.emit('task_progress', {'task': task_id, 'log':
                          (f'👉 A driver-keresés ezen a gépen NEM volt teljes ({"; ".join(_gaps)}), ezért NEM tudjuk, '
                           f'van-e ezekhez gyári csomag - a fix újrafuttatása eldönti. '
                           if _gaps else
                           '👉 Ezekhez sem a Windows Update, sem a Microsoft Update Catalog nem adott gyári csomagot. ')
                          + self._health_remedy_text([d.get('pclass') for d, _i in worth])})
            if uvc:
                self.emit('task_progress', {'task': task_id, 'log':
                          'ℹ️ Webkamera a Windows szabványos kameradriverén: ' + ', '.join(d['name'] for d in uvc)
                          + '. Sem a Windows Update, sem a katalógus nem ad hozzá gyárit, a szabványos (UVC) '
                            'webkamerák enélkül is működnek.'})
            if skipped_by_user:
                names = ', '.join(f"{d['name']}" for d, _i in skipped_by_user[:4])
                more = f" (és további {len(skipped_by_user) - 4})" if len(skipped_by_user) > 4 else ''
                # A SZÖVEG NEM HIVATKOZHAT JELÖLŐNÉGYZETRE (2026-09-07, terepi naplóból):
                # 2026-09-02 óta a tároló/firmware kizárás a program RÖGZÍTETT szabálya,
                # nincs hozzá kapcsoló sehol. A régi mondat ("indítsd újra a fixet a
                # megfelelő jelölőnégyzettel") egy nem létező felületre küldte a
                # technikust, és egy meg nem hozott döntést magyarázott. Ugyanez a hiba a
                # kézi szken `hw-risk-note` szövegénél már javítva lett - ez volt a
                # második, kimaradt példány. A valódi teendő: a gyártó oldala, kézzel.
                logging.info(f"[AUTOFIX] Tároló/firmware miatt ki sem keresett, alapdriveres eszközök: "
                             f"{[d['name'] for d, _i in skipped_by_user]}")
                self.emit('task_progress', {'task': task_id, 'log': f'\n🛡️ {len(skipped_by_user)} eszköz a Windows beépített driverén fut, mert tároló- vagy firmware-eszköz: {names}{more}.'})
                self.emit('task_progress', {'task': task_id, 'log': '   Ez nem hiba, hanem szándékos: ezekhez a program soha nem keres drivert, mert egy rossz csere itt visszafordíthatatlan (a gép nem indul el, vagy a firmware véglegesen elromlik). Ha valamelyikhez tényleg új driver kell, azt a gyártó letöltőoldaláról, kézzel érdemes feltenni.'})
            if by_design:
                self.emit('task_progress', {'task': task_id, 'log': f'ℹ️ További {by_design} eszköz a Windows beépített driverén fut, és ez így HELYES: PCI-hidak, ACPI-csomópontok, USB-gyökérhubok, WAN Miniportok, billentyűzet/egér - ezekhez gyári driver nem is létezik, a gyártók ide szoftvert adnak, nem drivert.'})
        except Exception as e:
            logging.warning(f"[AUTOFIX] Driver-egészségjelentés hiba (nem kritikus): {e}")

    def _emit_fast_startup_note(self, task_id='autofix'):
        """Kiírja, hogy a Gyors Rendszerindítás (hiberboot) kikapcsolva maradt-e a lánc után.

        A 0. LÉPÉS `powercfg /h off`-ot futtat, és ezt SEHOL nem kapcsolja vissza. Ez
        szándékos (hiberboot mellett a reboot nem építi újra a PnP vermet), de tartós
        változás az ügyfél gépén, amiről eddig semmilyen visszajelzés nem ment ki. Az
        állapotot nem feltételezzük, hanem LEKÉRDEZZÜK - így ha a powercfg valamiért
        elbukott, nem írunk ki valótlant. Hibát elnyel.

        KÉT registry-értéket kell nézni, és sokáig csak az egyiket néztük (2026-07-28-i
        terepi log): a `powercfg /h off` a `HibernateEnabled`-et nullázza (Control\\Power),
        a Gyors Rendszerindítás checkbox-át (`HiberbootEnabled`, Session Manager\\Power)
        NEM bántja - az 1-en marad, csak hatástalan, mert a Fast Startup hibernálásra épül.
        Az addigi kód csak a HiberbootEnabled-et olvasta, így egy TÖKÉLETESEN sikeres
        `powercfg /h off` (returncode=0) után is azt hitte, hogy a Fast Startup vissza van
        kapcsolva: WARNING ment a naplóba, a felhasználó pedig NEM kapta meg a tájékoztatót
        a maradandó változásról - épp azt, amiért ez a függvény készült.
        Igaz állítás: a Gyors Rendszerindítás akkor és csak akkor működik, ha MINDKÉT
        érték 1."""
        try:
            res = self._run(['reg', 'query', r'HKLM\SYSTEM\CurrentControlSet\Control\Power',
                             '/v', 'HibernateEnabled'], ok_codes=(0, 1))
            hib = None
            m = re.search(r'HibernateEnabled\s+REG_DWORD\s+0x([0-9a-fA-F]+)', res.stdout or '')
            if m:
                hib = int(m.group(1), 16) != 0

            res2 = self._run(['reg', 'query', r'HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Power',
                              '/v', 'HiberbootEnabled'], ok_codes=(0, 1))
            boot = None
            m2 = re.search(r'HiberbootEnabled\s+REG_DWORD\s+0x([0-9a-fA-F]+)', res2.stdout or '')
            if m2:
                boot = int(m2.group(1), 16) != 0

            # A checkbox önmagában nem árul el semmit: hibernálás nélkül hatástalan.
            if hib is False:
                enabled = False           # powercfg /h off megvolt -> Fast Startup nem működik
            elif hib is True and boot is not None:
                enabled = boot            # hibernálás él -> a checkbox dönt
            else:
                enabled = None            # nem sikerült megállapítani
            logging.info(f"[AUTOFIX] Gyors Rendszerindítás a lánc végén: {enabled} "
                         f"(HibernateEnabled={hib} rc={res.returncode}, "
                         f"HiberbootEnabled={boot} rc={res2.returncode}).")

            # Az üzenetet CSAK akkor küldjük ki, ha a mi beavatkozásunk hatása látszik
            # (HibernateEnabled=0). Ha a hibernálás vissza van kapcsolva, akkor a lánc
            # `powercfg /h off` lépése nem érvényesült - ilyenkor azt állítani, hogy "mi
            # kapcsoltuk ki, így kapcsolod vissza", valótlan lenne, és a javasolt
            # `powercfg /h on` sem azt csinálná, amit a szöveg ígér.
            if hib is False:
                self.emit('task_progress', {'task': task_id, 'log': '\nℹ️ A Gyors Rendszerindítás (Fast Startup) KIKAPCSOLVA maradt - erre a driverek megbízható újra-felismeréséhez volt szükség.'})
                self.emit('task_progress', {'task': task_id, 'log': '   Ez így biztonságosabb, a hidegindítás viszont pár másodperccel lassabb lehet. Visszakapcsolás (rendszergazdaként): powercfg /h on'})
            elif hib is True:
                logging.warning(f"[AUTOFIX] A hibernálás VISSZA van kapcsolva (HibernateEnabled=1, "
                                f"Fast Startup checkbox={boot}) - a lánc powercfg /h off lépése vagy "
                                f"elbukott, vagy valami visszaállította. Tájékoztató nem megy ki.")
        except Exception as e:
            logging.debug(f"[AUTOFIX] Fast Startup állapot lekérdezése sikertelen (nem kritikus): {e}")

    # A `_apply_performance_power_plan` (teljesítmény-mód a lánc végén) 2026-10-01 óta az
    # `app/gui/powerplan.py`-ban él, mert az Operációs rendszer nézet "Teljesítmény mód"
    # gombja is UGYANAZT hívja. A hívás a láncban változatlan (lásd a záró lépéseket).

    def _emit_catalog_no_bind(self, no_bind, task_id='autofix'):
        """Jelentés azokról a katalógus-csomagokról, amiket a lánc MEGTALÁLT, de az eszköz
        végül nem kapott meg (a csomag nem erre a gépre való, vagy nem kötött rá).

        Miért kell: ezek a lánc alatt bizonyítottan LÉTEZŐ, újabb driverek, amik némán
        elvesztek. A 'catalog_no_bind' lista eddig kizárólag a lábak közti ismétlés
        megelőzésére szolgált, majd a lánc végén az állapotfájllal együtt törlődött -
        a szerelő sosem tudta meg, hogy pl. az RTX 3060-hoz volt egy újabb csomag a
        katalógusban (terepi futás, 2026-07-27: 32.0.15.9595 a telepített 32.0.15.9186
        helyett), csak épp nem sikerült ráadni. Márpedig ezekre van kézi megoldás:
        a hardver gyártójának saját letöltőoldala. (2026-09-02-ig itt a manuális szken
        "gyártói NVIDIA/AMD/Intel kártyája" szerepelt - az az ág azóta törölve van.)"""
        if not no_bind:
            return
        try:
            # 1) AMI MÁR FENT VAN, AZT NEM JELENTJÜK HIÁNYZÓNAK.
            # Terep (Build 264, 2026-08-06): a Creative csomag (1.16.4.26) a WU-n keresztül
            # SIKERESEN felment és rá is kötött a Sound Blaster Play! 4-re (oem7.inf) - a
            # katalógus-kör viszont ugyanezt a csomagot a szomszédos HID-csomópontra
            # ("USB Input Device") is felajánlotta, ahol az INF jogosan nem illeszkedik, és
            # ez a jelentésben "megtaláltuk, de az eszköz nem vette át"-ként jelent meg.
            # Vagyis a szerelő azt olvasta, hogy hiányzik egy driver, ami valójában fent van
            # és működik. A csomag AZONOSSÁGA a gyártó + verzió párosból látszik: a
            # katalógus-cím mindkettőt tartalmazza ('Creative Technology Ltd. - MEDIA - 1.16.4.26').
            installed = [d for d in (self._get_third_party_drivers() or []) if d.get('provider')]

            def _already_installed(title):
                ver = _parse_driver_version(title)
                if ver is None:
                    return None
                t = (title or '').lower()
                for d in installed:
                    prov = (d.get('provider') or '').strip().lower()
                    if not prov or _parse_driver_version(d.get('version') or '') != ver:
                        continue
                    # A cím a gyártó nevével kezdődik; elég az első pár szó egyezése
                    # (a katalógus és a DISM másképp rövidít: "Creative Technology Ltd."
                    # vs "Creative Technology Ltd").
                    head = ' '.join(prov.replace(',', ' ').split()[:2])
                    if head and head in t:
                        return d
                return None

            fresh, already = [], []
            for nb in no_bind:
                hit = _already_installed(nb.get('title') or '')
                (already if hit else fresh).append((nb, hit))
            for nb, hit in already:
                logging.info(f"[AUTOFIX] NEM jelentjük hiányzónak ({nb.get('name')} - {nb.get('title')}): "
                             f"a csomag már fent van a gépen ({hit.get('published')} / "
                             f"{hit.get('original')} {hit.get('version')}), csak egy másik "
                             f"eszközcsomópontra nem volt alkalmazható.")
            # 1/b) AHOL A WINDOWS SAJÁT DRIVERE A HELYES, OTT NINCS TEENDŐ (2026-11-17, MSI
            # MS-7B61): a HD Audio hangbusz-vezérlő (`hdaudbus.inf`) 6 idegen Intel SST-csomagja
            # "📎 más gépre készült ... 👉 TEENDŐ: a gyártó oldala" alatt állt, miközben az
            # egészségjelentés ugyanezt az eszközt - helyesen - nem sorolta fel. Ugyanaz a
            # feltétel, mint ott (HEALTH_REPORT_SKIP_INFS), hogy a két lista ne mondjon mást.
            try:
                inst = self._get_installed_driver_info() or {}
            except Exception as e:
                # Lekérdezés nélkül nem dönthető el - ilyenkor minden tétel marad (a régi viselkedés).
                logging.warning(f"[AUTOFIX] A no-bind jelentéshez a telepített driverek nem kérdezhetők le: {e}")
                inst = {}

            def _inbox_is_right(nb):
                info = inst.get((nb.get('pnp') or '').upper()) or {}
                return (bool(info) and _is_inbox_driver(info)
                        and (info.get('inf') or '').strip().lower() in HEALTH_REPORT_SKIP_INFS)
            right = [(nb, h) for nb, h in fresh if _inbox_is_right(nb)]
            if right:
                logging.info(f"[AUTOFIX] NEM jelentjük teendőnek (a Windows saját drivere a helyes): "
                             f"{sorted({nb.get('name') or '?' for nb, _h in right})} - "
                             f"{len(right)} kipróbált, idegen csomag.")
                fresh = [p for p in fresh if p not in right]
            # 1/c) AMELYIK ESZKÖZ KÖZBEN MÁSIK GYÁRI CSOMAGOT KAPOTT, AZZAL NINCS TEENDŐ (2026-12-23, Dell G15
            # 5530): az intelliGo szolgáltatás első jelöltje más Windowsra készült, a tartaléka felment
            # (oem64.inf, használatban), a jelentés mégis a gyártó oldalára küldte a technikust. Csak a
            # fel sem tett csomagokra (más gép / más Windows): amit felraktunk és nem kötött rá, az hír.
            def _fel_sem_tettuk(nb):
                return 'nem alkalmazható' in (nb.get('reason') or '') or nb.get('reason') == NO_BIND_REASON_OS

            def _mast_kapott(nb):
                info = inst.get((nb.get('pnp') or '').upper()) or {}
                return bool(info.get('inf')) and not _is_inbox_driver(info)
            megvan = [p for p in fresh if _fel_sem_tettuk(p[0]) and _mast_kapott(p[0])]
            if megvan:
                logging.info("[AUTOFIX] NEM jelentjük teendőnek (az eszköz másik gyári csomagot kapott): " + str(
                    [(nb.get('name'), (inst.get((nb.get('pnp') or '').upper()) or {}).get('inf'), nb.get('title'))
                     for nb, _h in megvan]))
                fresh = [p for p in fresh if p not in megvan]
            if not fresh:
                return

            # 2) A KÉT ESET SZÉTVÁLASZTVA. A régi szöveg ("az eszköz végül NEM vette át")
            # a kötési hibát írja le - az INF-vétónál viszont a csomag EL SEM INDULT, mert
            # bizonyítottan más gépre való. Ugyanaz a mondat a két esetre félrevezető.
            def _line(nb):
                nm = (nb.get('name') or '?').strip()
                ttl = (nb.get('title') or '').strip()
                return f"   • {nm} - {ttl}" if ttl else f"   • {nm}"

            wrong_pkg = [nb for nb, _h in fresh if 'nem alkalmazható' in (nb.get('reason') or '')]
            # MÁS WINDOWSRA KÉSZÜLT (2026-11-09, ASUS E1504FA): ezeket sem telepítettük fel, a
            # régi kód mégis a "feltelepült, de az eszköz nem vette át" csoportba tette őket.
            wrong_os = [nb for nb, _h in fresh if (nb.get('reason') or '') == NO_BIND_REASON_OS]
            not_bound = [nb for nb, _h in fresh if nb not in wrong_pkg and nb not in wrong_os]
            logging.info(f"[AUTOFIX] Katalógus-csomag nem jutott el az eszközig - más gépre való: "
                         f"{[nb.get('name') for nb in wrong_pkg]}; nem kötött rá: "
                         f"{[nb.get('name') for nb in not_bound]}")

            # A LISTA CSOMAGONKÉNTI, A SZÁM VISZONT ESZKÖZÖNKÉNT ÉRTELMES (2026-09-08).
            # Egy eszközre több jelöltet is végigpróbálunk, tehát egy eszköz TÖBB sort adhat:
            # terepen a "📎 3 eszközhöz volt ugyan csomag" alatt 2 eszköz állt (az egyik
            # hangkártya két külön Realtek-csomaggal). A darabszám így nemcsak pontatlan
            # volt, hanem nagyobbnak mutatta a hiányt, mint amekkora.
            def _devcount(tetelek):
                return len({(nb.get('pnp') or nb.get('name') or '?') for nb in tetelek})

            if wrong_pkg:
                n_dev, n_pkg = _devcount(wrong_pkg), len(wrong_pkg)
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\n📎 {n_dev} eszközhöz volt ugyan csomag a Microsoft Update Catalogban, '
                          f'de az MÁS GÉPRE/ALAPLAPRA készült (nem telepítettük fel'
                          + (f'; {n_pkg} csomagot próbáltunk végig' if n_pkg != n_dev else '') + '):'})
                for nb in wrong_pkg:
                    self.emit('task_progress', {'task': task_id, 'log': _line(nb)})
                self.emit('task_progress', {'task': task_id, 'log': '   A katalógus ugyanarra a chipre a többi gépgyártó változatát is felkínálja; a program ellenőrizte az INF-eket, és ezek egyike sem ismeri ezt az eszközt. Ez nem hiba, csak ehhez a géphez nincs gyári csomag a katalógusban.'})
            if wrong_os:
                n_dev, n_pkg = _devcount(wrong_os), len(wrong_os)
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\n📎 {n_dev} eszközhöz a Microsoft Update Catalog csak MÁS WINDOWS-VERZIÓRA készült '
                          f'csomagot adott (nem telepítettük fel'
                          + (f'; {n_pkg} csomagot próbáltunk végig' if n_pkg != n_dev else '') + '):'})
                for nb in wrong_os:
                    self.emit('task_progress', {'task': task_id, 'log': _line(nb)})
            if not_bound:
                n_dev, n_pkg = _devcount(not_bound), len(not_bound)
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\n📎 {n_pkg} csomag feltelepült, de az eszköz végül NEM vette át'
                          + (f' ({n_dev} eszköz)' if n_pkg != n_dev else '') + ':'})
                for nb in not_bound:
                    self.emit('task_progress', {'task': task_id, 'log': _line(nb)})
                self.emit('task_progress', {'task': task_id, 'log': '   A Windows egy nála pontosabban illeszkedő drivert részesített előnyben.'})
            # A szöveg 2026-09-02-ig a manuális szken "gyártói (NVIDIA/AMD/Intel) kártyájára"
            # küldte a technikust - az az ág aznap TÖRLŐDÖTT a programból, tehát nem létező
            # felületre mutatott volna. A teendő ugyanaz maradt, csak most a gyártó saját
            # letöltőoldala a cím, ami videokártyára és alaplapi eszközre egyaránt igaz.
            self.emit('task_progress', {'task': task_id, 'log': '👉 TEENDŐ: a legfrissebb drivert a hardver gyártójának saját letöltőoldala adja - videokártyánál az NVIDIA/AMD/Intel oldala, alaplapi eszköznél az alaplap- vagy gépgyártóé.'})
        except Exception as e:
            logging.warning(f"[AUTOFIX] A nem-kötő katalógus-csomagok jelentése hiba (nem kritikus): {e}")

    def _emit_broken_since(self, pre_working, task_id='autofix', pre_problem=None):
        """Ami a fix előtt hibátlanul működött, és most eltűnt vagy hibakódos lett - név szerint."""
        if not pre_working:
            logging.info("[AUTOFIX] Nincs fix előtti működő-eszköz pillanatkép (régebbi build indította "
                         "a láncot, vagy nem készült el) - a záró összevetés kimarad.")
            return
        try:
            from app.win32 import enumerate_device_nodes
            nodes = enumerate_device_nodes()
        except Exception as e:
            logging.warning(f"[AUTOFIX] Az eszközfa nem olvasható a záró összevetéshez: {e}")
            self.emit('task_progress', {'task': task_id, 'log': f'⚠️ Nem ellenőrizhető, hogy minden eszköz megvan-e, ami a fix előtt működött ({e}).'})
            return
        gone, bad = broken_since(pre_working, nodes, pre_problem)
        logging.info(f"[AUTOFIX] Záró összevetés: a fix előtt {len(pre_working)} hardvereszköz működött; "
                     f"eltűnt: {[d['name'] for d in gone]}, hibakódos lett: {[(d['name'], c) for d, c in bad]}")
        if not gone and not bad:
            self.emit('task_progress', {'task': task_id, 'log': f'✅ Mind a(z) {len(pre_working)} hardvereszköz, ami a fix előtt működött, most is megvan és hibátlanul fut.'})
            return
        # A lekerült Bluetooth-párosítás SZÁNDÉKOS, nem hiba (explicit user decision, 2026-12-23: *„egyáltalán nem
        # probléma … SŐT ez a lényege”*): a tiszta lap az adaptert is eltávolítja, és a Windows annak a bemeneti
        # eszköznek törli a párosítását, amelyik az első újracsatlakozáskor ki van kapcsolva.
        bt_lost, gone = bluetooth_core.split_lost_devices(gone)
        paired = bluetooth_core.paired_addresses() if bt_lost else None
        unpaired = [n for a, n in bt_lost if paired is not None and a not in paired]
        if bt_lost:
            logging.warning(f"[AUTOFIX] Eltűnt Bluetooth-eszközök: {bt_lost}; párosítva most: {paired}; megszűnt párosítás: {unpaired}")
        if unpaired:
            self.emit('task_progress', {'task': task_id, 'log': f'ℹ️ Lekerült a Bluetooth-párosítása: {", ".join(unpaired)}. A fix a Bluetooth-t is tiszta lappal telepíti újra; ha kell az eszköz, párosítsd újra.'})
        missing = [n for a, n in bt_lost if paired is None or a in paired]
        if not missing and not gone and not bad:
            self.emit('task_progress', {'task': task_id, 'log': '✅ Minden más hardvereszköz, ami a fix előtt működött, most is megvan és hibátlanul fut.'})
            return
        self.emit('task_progress', {'task': task_id, 'log': f'\n⚠️ {len(missing) + len(gone) + len(bad)} eszköz a fix ELŐTT még hibátlanul működött, most nem:'})
        for n in missing:
            self.emit('task_progress', {'task': task_id, 'log': f"   • {n} - Bluetooth-eszköz, most nem látszik"})
        for d in gone:
            self.emit('task_progress', {'task': task_id, 'log': f"   • {d['name']} - nincs meg a gépben ({d['id']})"})
        for d, code in bad:
            desc = PNP_ERROR_CODE_DESCRIPTIONS.get(code, f'hibakód {code}')
            self.emit('task_progress', {'task': task_id, 'log': f"   • {d['name']} - {desc} (kód {code})"})
        if missing:
            self.emit('task_progress', {'task': task_id, 'log': '👉 TEENDŐ (Bluetooth-eszköz): kapcsold be. Ha úgy sem csatlakozik, párosítsd újra.'})
        if not gone and not bad:
            return
        self.emit('task_progress', {'task': task_id, 'log': '👉 TEENDŐ: ha közben kihúztál egy eszközt, az rendben van. Ha a gépben van: indítsd újra a gépet, és ha utána is így van, a "Driver Keresés és Telepítés" nézet 🔴 Hibás fülén ott a teendő - és küldd el a naplót.'})

    def _emit_autofix_summary(self, chain_total, pre_packages=None, task_id='autofix', no_bind=None,
                              clock_note=None, search_gaps=None, pre_working=None, pre_problem=None):
        """ZÁRÓ ÖSSZEFOGLALÓ a lánc legvégén: hány driver települt a TELJES lánc alatt,
        MELY csomagok nem kerültek vissza, mely katalógus-csomagokat nem vett át az eszköz,
        és mely eszközök maradtak hibakódosak (hogy a maradék lyuk sose legyen néma).
        Minden hibát elnyel - az összefoglaló sosem akaszthatja meg a lezárást."""
        try:
            self.emit('task_progress', {'task': task_id, 'log': f'\n📊 ÖSSZEFOGLALÓ: a teljes AutoFix lánc alatt összesen {chain_total} driver települt.'})
            # A health-jelentés "sem a WU, sem a katalógus nem adott" mondata ebből tudja, hogy
            # a keresés nem volt teljes (lásd _emit_driver_health).
            self._autofix_summary_gaps = search_gaps or []
            if clock_note:
                self.emit('task_progress', {'task': task_id, 'log':
                          f'🕒 A gép órája a fix elején hibás volt ({clock_note}) - a program beállította. '
                          f'Ha újra elállítódik, az alaplapi (CMOS) elem cseréje a teendő.'})
            self._emit_missing_packages(pre_packages, task_id)
            self._emit_catalog_no_bind(no_bind, task_id)
            pnp_data = self._query_pnp_devices()
            all_devs = _filter_wu_scan_devices(pnp_data) if pnp_data is not None else []
            if pnp_data is None:
                # A "✅ Nem maradt hibakódos eszköz" itt hazugság lenne: nem tudjuk.
                self.emit('task_progress', {'task': task_id, 'log': '⚠️ A záró eszköz-ellenőrzés NEM futott le (a Windows eszközlistája nem kérdezhető le) - azt, hogy maradt-e hibakódos vagy Windows-alapdriveres eszköz, most nem tudjuk megmondani.'})
                self.emit('task_progress', {'task': task_id, 'log': '👉 TEENDŐ: futtass egy szkennelést a "Driver Keresés és Telepítés" menüben.'})
            # ALAPLAPI, ÜRESEN ÁLLÓ PORT (tipikusan PS/2) NEM SZÁMÍT HIBÁNAK.
            # Enélkül a lánc a "0 hibával" záró üzenet helyett két olyan eszközt
            # sorolna fel, amivel nincs és nem is lehet teendő - épp az
            # elfogadási feltételt rontva el. Mérve (HP EliteDesk 800 G2): 97
            # eszközből 2 hibakódos, MINDKETTŐ ilyen, tehát a gép valójában tiszta.
            # A szabály a `wu_core.firmware_declared_port`-nál; a napló alább
            # nevesíti őket, tehát nem tűnnek el nyomtalanul (Rule 0).
            fw_ports = [d for d in all_devs
                        if firmware_declared_port(d.get('pnp_id', ''), d.get('err_code'))]
            if fw_ports:
                logging.info(
                    f"[AUTOFIX] {len(fw_ports)} alaplapi (ACPI) port üresen áll - NEM hiba, "
                    f"kimarad a záró jelentésből: "
                    f"{[(d['name'], d.get('pnp_id', '')) for d in fw_ports]}")
            problems = [d for d in all_devs if d.get('err_code')
                        and not firmware_declared_port(d.get('pnp_id', ''), d.get('err_code'))]
            if pnp_data is None:
                pass    # fent már kimondtuk, hogy nem ellenőrizhető
            elif problems:
                self.emit('task_progress', {'task': task_id, 'log': f'⚠️ Továbbra is hibakódos eszköz: {len(problems)} db'})
                # AMI A FIX ELŐTT IS HIBÁS VOLT, azt kimondjuk (2026-12-23, HP 830 G8): enélkül a technikus a
                # fix hibájának nézi. A régi buildek pillanatképe nélkül nem állítunk semmit.
                before = {(d.get('id') or '').upper(): d.get('code') for d in pre_problem or []}
                same_fault = []
                for p in problems:
                    desc = PNP_ERROR_CODE_DESCRIPTIONS.get(p['err_code'], f"Hibakód: {p['err_code']}")
                    old = before.get((p.get('pnp_id') or '').upper())
                    if old == p['err_code'] and old in (10, 43):
                        same_fault.append(p['name'])
                    self.emit('task_progress', {'task': task_id, 'log': f"   • {p['name']} - {desc} (kód {p['err_code']})"
                                                + (f' - a fix ELŐTT is hibás volt (kód {old})' if old else '')})
                if same_fault:
                    self.emit('task_progress', {'task': task_id, 'log': f'   ℹ️ {", ".join(same_fault)}: a driver cseréje után is ugyanaz a hiba, ezért az ok valószínűleg nem a driver, hanem a BIOS-beállítás, a csatlakozás vagy maga az alkatrész.'})
                self.emit('task_progress', {'task': task_id, 'log': 'Ezekhez a "Driver Keresés és Telepítés" nézet 🔴 Hibás fülén soronként ott a teendő.'})
            else:
                self.emit('task_progress', {'task': task_id, 'log': '✅ Nem maradt hibakódos eszköz a rendszerben!'})
            self._emit_broken_since(pre_working, task_id, pre_problem)
            # Egészségjelentés: mi maradt Windows-alapdriveren (a leg csendesebb hiány).
            if pnp_data is not None:
                self._emit_driver_health(all_devs, task_id)
            # TARTÓS RENDSZERVÁLTOZÁS BEJELENTÉSE: a 0. LÉPÉS kikapcsolja a Gyors
            # Rendszerindítást (`powercfg /h off`), mert hiberboot mellett a "újraindítás"
            # nem építi újra rendesen a PnP vermet, és a driver-törlés utáni újra-
            # felismerés megbízhatatlan. Ez a beállítás a lánc után is KIKAPCSOLVA marad -
            # eddig szó nélkül, pedig ez az ügyfél gépének tartós, észrevehető változása
            # (lassabb hidegindítás). Nem kapcsoljuk vissza automatikusan (a szerviz
            # szempontjából a kikapcsolt hiberboot a helyesebb állapot), de kimondjuk.
            self._emit_fast_startup_note(task_id)
            # TELJESÍTMÉNY-MÓD: a szervizből kiadott gép ne legyen lassú. Ez is tartós
            # rendszerváltozás, tehát ugyanúgy bejelentjük, mint a Fast Startup-ot.
            self._apply_performance_power_plan(task_id)
            # WI-FI MÓD ZÁRÁSA: kimondjuk, hogy a Wi-Fi driver szándékosan maradt a helyén
            # (a "mindent törlünk" elvtől való eltérést mindig ki kell mondani - ugyanúgy,
            # mint a nyomtatóknál), és eltakarítjuk a WLAN-profil mentést, hogy ügyfélgépen
            # ne maradjon hátra hálózati profil-fájl.
            if getattr(self, '_autofix_wifi_mode', False):
                self._emit_wifi_closing(task_id)
                clear_wlan_backup()
            # A WU videokártya-driverei jellemzően hónapokkal a gyári kiadás mögött járnak.
            # 2026-09-02-ig itt az állt, hogy a manuális szken "az NVIDIA/AMD/Intel gyári
            # legújabb verzióját is ellenőrzi" - az az ág aznap TÖRLŐDÖTT (explicit user
            # decision), tehát ez az ígéret azóta valótlan lett volna. A tény, ami maradt:
            # a lánc WU + katalógus forrásból dolgozik, a gyári GPU-driver pedig ezeknél
            # újabb szokott lenni - ezt kimondjuk, de már nem ígérünk hozzá funkciót.
            # A TIPP A GÉPBEN LÉVŐ KÁRTYÁT NEVEZI MEG (2026-09-27): a régi szöveg feltételes
            # módban beszélt ("ha a gépbe dedikált videokártya kerül") egy RTX 5070-es
            # gépen is. Csak NVIDIA/AMD/Intel PCI-grafikánál írjuk ki - Microsoft Basic
            # Display Adapteren vagy virtuális kijelzőn nincs mire vonatkoznia.
            gpus = [d.get('name') for d in all_devs
                    if (d.get('pclass') or '').strip().upper() == 'DISPLAY'
                    and re.search(r'PCI\\VEN_(10DE|1002|8086)', d.get('pnp_id') or '', re.I)]
            logging.info(f"[AUTOFIX] Videokártya-tipp: {gpus or 'nincs NVIDIA/AMD/Intel grafika - kimarad'}")
            if gpus:
                self.emit('task_progress', {'task': task_id, 'log':
                          f'\n💡 TIPP ({", ".join(gpus)}): a Windows Update és a katalógus a videokártyához '
                          f'rendszerint nem a legfrissebb drivert adja. A legújabbat a gyártó oldaláról '
                          f'(NVIDIA/AMD/Intel) érdemes kézzel felrakni.'})
        except Exception as e:
            logging.warning(f"[AUTOFIX] Összefoglaló hiba (nem kritikus): {e}", exc_info=True)

    # ------------------------------------------------------------------
    # WI-FI-S TELEPÍTÉS (a dialógus nagy checkboxa). A közös mag a wu_core-ban:
    # detect_wifi_state / collect_wifi_protection / export_wlan_profiles /
    # restore_wlan_profiles / clear_wlan_backup - ott van az indoklás is.
    # ------------------------------------------------------------------
    def get_autofix_delete_preview(self, known_drivers=None):
        """A megerősítő dialógus jobb oldali listája: MI FOG TÖRLŐDNI, és mi mihez tartozik.

        MIÉRT: eddig a tech vakon nyomott Igent egy "minden third-party driver törlődik"
        mondatra. Terepen (2026-08-05) egy távoli asztali program drivere tűnt el, és
        utólag nem lehetett kideríteni, mihez tartozott. Ezért itt NÉV SZERINT látszik
        minden csomag, mellette hogy MELYIK JELEN LÉVŐ ESZKÖZ használja - és
        kipipálható/kivehető egyenként.

        A védettségeket SZÁNDÉKOSAN ugyanazok a függvények számolják, amiket a törlési
        fázis is használ (collect_printer_packages, collect_wifi_protection,
        _collect_boot_path_protection) - ha az előnézet és a valóság külön logikán
        futna, az előbb-utóbb hazudna a technikusnak.

        Csoportok: 'boot' (rendszerlemez útja - MINDIG védett, a checkboxoktól
        függetlenül), 'printer', 'wifi', 'normal'. A felület ezek alapján szürkíti ki
        a sorokat a bal oldali kapcsolók állása szerint.

        SEBESSÉG - ez a felület reakcióidejét szabja meg, ezért két külön dolgot teszünk
        (terep, 2026-08-07: egy Dell laptopon ~2 PERCIG állt a lista, a technikus addig
        hiába kapcsolgatta a bal oldali kapcsolókat, semmi nem szürkült ki):
          - a driver-listát a HÍVÓTÓL is elfogadjuk (`known_drivers`), ha a Driverek
            nézet már betöltötte - a `dism /Get-Drivers` önmagában 15-77 mp, és pontosan
            ugyanazt adná vissza, amit a felület már kirajzolt;
          - a négy felderítés (eszközhasználat / nyomtató / Wi-Fi / boot-lánc) FÜGGETLEN
            egymástól, ezért párhuzamosan fut - így az összidő a leglassabbé, nem a
            négy összege.
        A JS ettől még aszinkron hívja, de a válaszra addig NEM lehet elindítani a fixet
        (a csoportosítás nélkül a zárolások hazudnának).

        A GÉP FELÉPÍTÉSE IS ITT JÖN (`machine`, 2026-10-01, explicit user decision): a
        lista ugyanúgy ALKATRÉSZ szerint csoportosul, mint a Driverek nézet táblázata
        (grafika / hang / hálózat / chipset / szoftveres / nincs hozzá eszköz). UGYANAZ a
        `_build_machine_map` fut, UGYANABBÓL az egy felderítésből - két külön besorolás
        előbb-utóbb mást mondana ugyanarról a csomagról a két képernyőn."""
        try:
            drivers = [d for d in (known_drivers or []) if isinstance(d, dict) and d.get('published')]
            if drivers:
                logging.info(f"[PREVIEW] A driver-listát a felülettől kaptuk ({len(drivers)} csomag) - "
                             f"a dism lekérdezés kihagyva.")
            else:
                drivers, why = self._driver_list_checked()
                if drivers is None:     # az except-ág 'error'-ral adja vissza, nem üres listával
                    raise Exception(f'A driver-lista nem kérdezhető le: {why}')
                logging.info(f"[PREVIEW] A driver-lista frissen lekérdezve ({len(drivers)} csomag).")

            def _usage_and_map():
                # UGYANAZ A MAG, amit a Driverek nézet "Használat" oszlopa és gép-térképe
                # használ (app/driverusage_core.py + app/machinemap_core.py) - a két képernyő
                # nem mondhat mást ugyanarról a csomagról. A gazdagabb alak kell: a puszta
                # eszköznév-lista nem mutatná meg a futó kernel-szolgáltatásokat, azaz pont a
                # ninja-eset (távoli asztal drivere, eszköz-csomópont nélkül) maradna
                # láthatatlan. A térkép hibája SOSEM viheti el a besorolást (a
                # `_build_machine_map` maga kapja el és naplózza).
                ctx = self._shared_usage_context(drivers)   # közös a Driverek nézettel (2026-12-16)
                if not ctx:
                    return {}, {'machine': None,
                                'machine_error': 'A használat-felderítés nem futott le, a gép felépítése nem rajzolható ki.'}
                return ctx['usage'], self._build_machine_map(ctx, drivers)

            # A négy felderítés párhuzamosan; mindegyik csak self._run-t használ (külön
            # subprocess), közös állapotot nem írnak, ezért szálbiztos.
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix='preview') as pool:
                f_usage = pool.submit(_usage_and_map)
                f_printer = pool.submit(collect_printer_packages, self._run, drivers)
                f_wifi = pool.submit(collect_wifi_protection, self._run)
                f_boot = pool.submit(self._shared_boot_protection)
                usage, mm_out = f_usage.result()
                printer_pkgs = f_printer.result()
                wifi_infs, wifi_state = f_wifi.result()
                # A boot-védelem HÁRMAST ad vissza, és a `detected=False` ág (nem sikerült
                # felderíteni a rendszerlemez láncát) fail-safe módon az egész
                # BOOT_FALLBACK_PROTECT_CLASSES-t védi - ezt a döntést nem szabad itt
                # újraírni, ezért a törléssel KÖZÖS _is_boot_path_protected dönt.
                boot_infs, boot_chain, boot_detected = f_boot.result()
            # A boot-lánc döntésének INDOKA soronként (2026-11-04): a dialógus ezt írja ki a
            # zárolt (RAID/VMD) és a „láncon van, de törölhető” (NVMe/AHCI) sorokhoz is.
            boot_why = {os.path.basename(c.get('Inf') or '').lower(): c['Verdict']
                        for c in boot_chain or [] if c.get('Verdict')}
            out = []
            for d in drivers:
                pub = (d.get('published') or '').lower()
                if _is_boot_path_protected(d, boot_infs, boot_detected):
                    group = 'boot'
                elif is_wifi_protected(d, wifi_infs):
                    group = 'wifi'
                elif pub in printer_pkgs:
                    group = 'printer'
                else:
                    group = 'normal'
                u = usage.get(pub) or {}
                out.append({
                    'published': d.get('published', ''), 'original': d.get('original', ''),
                    'provider': d.get('provider', ''), 'version': d.get('version', ''),
                    'class': d.get('class', ''), 'date': d.get('date', ''),
                    'devices': u.get('devices', []), 'group': group,
                    # A használat-állapot: a technikus ebből látja, MIT vesz el a géptől,
                    # ha bent hagyja a pipát. Nem zárol semmit - a döntés az övé.
                    'usage': u.get('state', USAGE_UNKNOWN),
                    'usage_text': u.get('summary', ''),
                    'usage_reasons': u.get('reasons', []),
                    'boot': boot_why.get(pub),
                })
            groups = {}
            for r in out:
                groups[r['group']] = groups.get(r['group'], 0) + 1
            usage_counts = summarize_counts(usage)
            logging.info(f"[PREVIEW] Törlési előnézet: {len(out)} csomag, csoportok: {groups}; "
                         f"használat: {usage_counts}; "
                         f"eszközhöz kötött: {sum(1 for r in out if r['devices'])}; "
                         f"boot-lánc felderítve: {boot_detected}; "
                         f"Wi-Fi kártya: jelen={wifi_state.get('present')} "
                         f"csatlakozva={wifi_state.get('wifi')} inf={sorted(wifi_infs)}")
            if wifi_state.get('present') and not groups.get('wifi'):
                # Ezt KÜLÖN ki kell mondani: ilyenkor a felületen a Wi-Fi-s kapcsoló
                # semmit nem fog zárolni, és a technikus joggal hiszi, hogy elromlott.
                logging.warning("[PREVIEW] Van Wi-Fi kártya, de EGYETLEN third-party csomag sem "
                                f"illeszkedik rá (védett INF-ek: {sorted(wifi_infs)}) - a Wi-Fi "
                                "driver vagy a Windows sajátja, vagy az INF-je nem olvasható ki.")
            # A `boot_detected` a felületnek is kell: a 'boot' zárolásnak KÉT külön oka
            # lehet, és nem mindegy, melyiket írjuk ki. Felderített láncnál a csomag
            # tényleg a rendszerlemez útvonalán van; felderítetlennél viszont a fail-safe
            # ág véd MINDEN tároló-osztályt (BOOT_FALLBACK_PROTECT_CLASSES), és ilyenkor
            # a "a rendszerlemez útvonalán van" állítás túlmutatna a bizonyítékon.
            mm = mm_out.get('machine')
            if mm:
                placed = sum(1 for r in out if (r['published'] or '').lower() in (mm.get('packages') or {}))
                logging.info(f"[PREVIEW] Alkatrész szerinti csoportosítás: {placed}/{len(out)} csomag "
                             f"kapott helyet, {len(mm.get('slots') or [])} csoport.")
            else:
                # Térkép nélkül a felület a használat szerinti csoportosításra esik vissza -
                # ezt ki kell mondani, különben egy "miért nincs kategorizálva?" bejelentés
                # a naplóból megválaszolhatatlan.
                logging.warning(f"[PREVIEW] Nincs gép-térkép, a lista használat szerint "
                                f"csoportosul: {mm_out.get('machine_error') or '?'}")
            return {'drivers': out, 'wifi_adapter': wifi_state.get('adapter', ''),
                    'wifi_present': bool(wifi_state.get('present')),
                    'wifi_connected': bool(wifi_state.get('wifi')),
                    'wifi_rows': groups.get('wifi', 0),
                    'boot_detected': boot_detected,
                    'boot_mode': (boot_chain[0].get('Mode') if boot_detected and boot_chain else None),
                    'usage_counts': usage_counts,
                    'machine': mm, 'machine_error': mm_out.get('machine_error', '')}
        except Exception as e:
            logging.warning(f"[PREVIEW] A törlési előnézet összeállítása sikertelen: {e}", exc_info=True)
            return {'drivers': [], 'wifi_adapter': '', 'wifi_present': False,
                    'wifi_connected': False, 'wifi_rows': 0, 'error': str(e),
                    'machine': None}

    def _finish_pending_wifi_rebuild(self, task_id='autofix'):
        """A B lábon beragadt törlés miatt elhalasztott Wi-Fi újraépítés pótlása (a
        `wifi_rebuild_pending` a lánc-állapotban). A jelzőt a lépés UTÁN töröljük: egy
        közbeni összeomlás után a következő láb újra megpróbálja (a lépés megismételhető:
        eltávolítás + visszatöltés ugyanabból a mentésből)."""
        pkgs = self._autofix_stats_get('wifi_rebuild_pending')
        if not pkgs:
            return False
        logging.info(f"[WIFI-REBUILD] Az elhalasztott újraépítés pótlása: "
                     f"{[p.get('original') or p.get('published') for p in pkgs]}")
        self.emit('task_progress', {'task': task_id, 'log': '📶 A törlés beragadása miatt elhalasztott Wi-Fi driver-újraépítés pótlása...'})
        self._rebuild_wifi_driver_step(pkgs, task_id)
        self._autofix_stats_set('wifi_rebuild_pending', [])
        return True

    def _rebuild_wifi_driver_step(self, wifi_pkgs, task_id='autofix'):
        """A Wi-Fi driver TELJES újraépítése a törlési fázis végén (opcionális lépés).

        A HELYE SZÁNDÉKOS: közvetlenül a törlési láb újraindítása ELŐTT. A művelet alatt
        a gépnek pár percre nincs Wi-Fije (leszedjük a drivert, majd a mentett példányból
        visszarakjuk), és épp az utána jövő reboot teszi ezt ártalmatlanná: a következő
        lábon a MÁR MEGLÉVŐ mentőág (_wait_for_internet -> _autofix_recover_wifi ->
        _restore_net_driver_backup) magától helyreállítja a kapcsolatot, ha bármi
        félrement. A lánc VÉGÉRE ugyanez nem tehető: ott nincs több újraindítás, tehát
        egy reboot-igényes driver net nélkül hagyná a gépet.

        Miért nem fut vezetékes gépen: ott nincs Wi-Fi mód, tehát az adapter drivere a
        NORMÁL törlési fázisban megy el a többivel együtt, és a WU rakja vissza - a teljes
        újraépítés külön lépés nélkül is megtörténik. (A felületen ezért látszik a
        jelölőnégyzet kiszürkítve, bekapcsolva: azt mutatja, ami amúgy is történik.)

        Bármelyik hiba esetén a lánc MEGY TOVÁBB: a Wi-Fi driver állapota nem ér annyit,
        hogy egy egyébként sikeres fixet megbuktasson."""
        if not getattr(self, '_autofix_rebuild_wifi', False):
            return
        if not wifi_pkgs:
            logging.info("[WIFI-REBUILD] Nincs védett Wi-Fi csomag - az újraépítés tárgytalan.")
            return
        try:
            names = ', '.join(f"{p.get('original') or p.get('published')}" for p in wifi_pkgs)
            self.emit('task_progress', {'task': task_id, 'log': f'\n📶 Wi-Fi driver TELJES újraépítése ({names})...'})
            self.emit('task_progress', {'task': task_id, 'log': '   A kapcsolat pár percre megszakadhat - a gép a mentett jelszavakkal magától visszacsatlakozik.'})
            ok, detail = rebuild_wifi_driver(self._run, wifi_pkgs)
            if not ok:
                # A régi driver ilyenkor a helyén maradt (vagy vissza sem került) - a
                # reboot utáni mentőág a következő lábon úgyis lefut.
                logging.warning(f"[WIFI-REBUILD] Az újraépítés nem ment végig: {detail}")
                self.emit('task_progress', {'task': task_id, 'log': f'   ⚠️ Az újraépítés nem ment végig ({detail}). A folyamat megy tovább, az újraindítás után a program ellenőrzi és szükség esetén visszaállítja a kapcsolatot.\n'})
                return
            # A záró „📶” sornak: az oemNN szám nem árulja el (a Build 470 oem0 -> oem0 volt).
            self._autofix_stats_set('wifi_rebuilt', [(p.get('original') or '').lower() for p in wifi_pkgs])
            # Az adapter újraszámozódhatott -> a mentett WLAN-profilok árván maradhattak.
            # A visszaimport + csatlakozás pontosan erre való (ugyanaz a mag, mint a
            # reboot utáni vész-újracsatlakozásé).
            restore_wlan_profiles(self._run, getattr(self, '_autofix_wifi_ssid', '')
                                  or (self._autofix_stats_get('wifi_ssid') or ''))
            if self._wait_for_internet(AUTOFIX_NET_WAIT_WIFI, task_id, 'a Wi-Fi driver újraépítése után'):
                self.emit('task_progress', {'task': task_id, 'log': f'   ✅ A Wi-Fi újra működik, a driver tiszta állapotból indul ({detail}).\n'})
                logging.info(f"[WIFI-REBUILD] Kész, a kapcsolat helyreállt ({detail}).")
            else:
                # Nincs net: a mentésből visszatöltjük, amit tudunk, a többit a reboot
                # utáni mentőágra bízzuk. Ez nem a lánc bukása.
                logging.warning("[WIFI-REBUILD] Az újraépítés után nincs internet - "
                                "visszatöltjük a mentett hálózati drivereket.")
                _restore_net_driver_backup(self._run)
                self.emit('task_progress', {'task': task_id, 'log': '   ⚠️ Az újraépítés után nem jött vissza a net - visszaállítottuk a mentett hálózati drivert. Az újraindítás után a program újra megpróbálja a csatlakozást.\n'})
        except Exception as e:
            logging.warning(f"[WIFI-REBUILD] Az újraépítés hibára futott (a lánc megy tovább): {e}")
            self.emit('task_progress', {'task': task_id, 'log': f'   ⚠️ A Wi-Fi driver újraépítése hibára futott ({e}) - a folyamat megy tovább.\n'})

    def _emit_wifi_closing(self, task_id='autofix'):
        """A záró „📶” sor: melyik Wi-Fi driveren fut a kártya a lánc végén (`_replace_old_wifi_driver` dönti el)."""
        wifi_outcome = getattr(self, '_autofix_wifi_outcome', None)
        logging.info(f"[WIFI-SWAP] Záró állapot: {wifi_outcome}, csere={getattr(self, '_autofix_wifi_swapped', False)}")
        if getattr(self, '_autofix_wifi_swapped', False):
            self.emit('task_progress', {'task': task_id, 'log': '\n📶 Wi-Fi-s telepítés: az eszköz ÚJABB Wi-Fi drivert kapott, és a régi csomagot a végén eltávolítottuk - így minden driver kicserélődött.'})
        elif wifi_outcome == 'none':
            self.emit('task_progress', {'task': task_id, 'log': '\n📶 Wi-Fi-s telepítés: a Wi-Fi kártyának a lánc elején nem volt third-party drivere, így a törlésből nem kellett semmit kihagyni - a kártya a többi eszközzel együtt került a driver-keresésbe.'})
        elif wifi_outcome == 'rebuilt':
            self.emit('task_progress', {'task': task_id, 'log': f'\n📶 Wi-Fi-s telepítés: a Wi-Fi kártya drivere újraépült - eltávolítva, majd ugyanaz a kiadás tisztán visszatelepítve ({getattr(self, "_autofix_wifi_rebuilt", "?")}). Újabbat a fix nem talált hozzá.'})
        elif wifi_outcome == 'new':
            self.emit('task_progress', {'task': task_id, 'log': f'\n📶 Wi-Fi-s telepítés: a Wi-Fi kártya ÚJABB drivert kapott ({getattr(self, "_autofix_wifi_current_inf", "?")}), de a régi csomag a DriverStore-ban maradt (az ok a naplóban: [WIFI-SWAP]).'})
        elif wifi_outcome == 'kept':
            self.emit('task_progress', {'task': task_id, 'log': '\n📶 Wi-Fi-s telepítés: a Wi-Fi kártya drivere MEGMARADT, hogy a kapcsolat a lánc alatt ne szakadjon meg.'})
            self.emit('task_progress', {'task': task_id, 'log': 'A Windows Update és a katalógus sem kínált hozzá újabbat, tehát a jelenlegi a legfrissebb elérhető. Ha mindenképp tiszta újratelepítést akarsz, tedd kábelre a gépet, és futtasd újra a fixet Wi-Fi mód nélkül.'})
        else:
            self.emit('task_progress', {'task': task_id, 'log': '\n📶 Wi-Fi-s telepítés: a Wi-Fi kártya drivere ki volt hagyva a törlésből; hogy a végén melyik driveren fut, nem olvasható ki.'})
        if self._autofix_stats_get('wifi_rebuild_pending'):
            # A kért teljes újraépítés el sem jutott a pótlásig (a beragadt törlés
            # újraindításokkal sem fejeződött be) - ezt ki kell mondani.
            logging.warning("[WIFI-REBUILD] A kért teljes újraépítés a lánc végéig sem futott le.")
            self.emit('task_progress', {'task': task_id, 'log': '⚠️ A kért teljes Wi-Fi driver-újraépítés ELMARADT: a törlés beragadt, és újraindítás után sem fejeződött be. A Wi-Fi a régi driverén működik.'})

    def _replace_old_wifi_driver(self, task_id='autofix'):
        """ZÁRÓ LÉPÉS Wi-Fi módban: a fölöslegessé vált RÉGI Wi-Fi driver kivezetése.

        A sorrend szándékosan ez (explicit user decision, 2026-08-05), és ez a biztonságos
        irány: a lánc alatt a Wi-Fi eszköz a többivel együtt megkapja a legújabb drivert
        (a Wi-Fi mód CSAK a törlést hagyja ki, a keresést nem - az adapter végig benne van
        a WU-egyeztetésben és a katalógus-zárókörben), és MOST, a legvégén nézzük meg, hogy
        tényleg átvett-e újat. Ha igen és a kapcsolat működik, a régi csomag már csak
        szemét a DriverStore-ban - az mehet. Így minden driver kicserélődik, DE egyetlen
        pillanatra sincs a gép hálózat nélkül: nem előbb törlünk és utána reménykedünk,
        hanem az új már fent van és bizonyítottan működik.

        A "letöltöm előre, aztán törlök és cserélek" alternatívát pont ezért nem építettük
        meg: ott van egy ablak, amikor a gép se régi, se új driverrel nem áll - ügyfélgépen
        ez a rosszabb kimenetel.

        Biztonsági szabályok (bármelyik sérül -> a régi MARAD, ez sosem hiba):
          - csak akkor törlünk, ha az eszköz MÁS INF-en fut, mint a védett régi;
          - csak akkor, ha van internet (a csere bizonyítottan működik);
          - csak akkor, ha a régi csomag már nem szerepel az AKTÍV INF-ek közt
            (get_active_published_infs; None -> nem törlünk);
          - sima `pnputil /delete-driver`: se /uninstall, se /force. Ha bármi mégis
            használja, a pnputil elutasítja és a csomag marad.

        Megjegyzés: a záró duplikátum-takarítás (auto_cleanup_duplicates) az AZONOS eredeti
        INF-nevű régi verziót amúgy is eltakarítja. Ez a lépés arra az esetre kell, amikor
        a gyártó NEVET is váltott (pl. netwtw08.inf -> netwtw10.inf) - olyankor a két csomag
        külön csoportba esik, és a régi különben örökre bent maradna."""
        # A záró "📶" sor ebből dönt (2026-10-12): eddig minden nem-csere esetre azt írta,
        # hogy "a WU és a katalógus sem kínált újabbat", akkor is, ha nem volt mit
        # megtartani, és a katalógus közben új drivert tett a kártyára (Lenovo 20KG).
        self._autofix_wifi_outcome = 'none'
        self._autofix_wifi_swapped = False
        old_pkgs = self._autofix_stats_get('wifi_old_driver') or []
        if not old_pkgs:
            logging.info("[WIFI-SWAP] A törlésből nem volt védett third-party Wi-Fi csomag - nincs mit kivezetni.")
            return
        self._autofix_wifi_outcome = 'unknown'
        state = detect_wifi_state(self._run)
        current_inf = (state.get('inf') or '').lower()
        if not current_inf:
            logging.info("[WIFI-SWAP] A Wi-Fi eszköz aktuális INF-je nem olvasható ki - a régi driver marad.")
            return
        self._autofix_wifi_outcome = 'new'
        self._autofix_wifi_current_inf = current_inf
        present = {(d.get('published') or '').lower(): d for d in self._get_third_party_drivers()}
        candidates = []
        gone_by_cleanup = False
        cur = present.get(current_inf) or {}
        rebuilt = self._autofix_stats_get('wifi_rebuilt') or []
        for p in old_pkgs:
            pub = (p.get('published') or '').lower()
            if (pub != current_inf and p.get('version') and cur.get('version') == p.get('version')
                    and (cur.get('original') or '').lower() == (p.get('original') or '').lower()):
                # UGYANAZ a csomag más oemNN számon: a teljes újraépítés levette és visszatette (2026-12-23,
                # Lenovo 20Q1: oem44 -> oem0, a záró sor mégis „ÚJABB drivert kapott”-at írt).
                self._autofix_wifi_outcome = 'rebuilt'
                self._autofix_wifi_rebuilt = f"{p.get('original')} {p.get('version')}"
                logging.info(f"[WIFI-SWAP] Az eszköz UGYANAZON a kiadáson fut, új számon ({pub} -> {current_inf}, "
                             f"{self._autofix_wifi_rebuilt}) - újraépítve, nem cserélve.")
                continue
            if pub == current_inf:
                if cur and ((cur.get('original') or '').lower() != (p.get('original') or '').lower()
                            or (p.get('version') and cur.get('version') != p.get('version'))):
                    # A régi csomag számát az ÚJ Wi-Fi csomag kapta meg: a régi már nincs a gépen.
                    gone_by_cleanup = True
                    logging.info(f"[WIFI-SWAP] {pub} most már az új Wi-Fi csomagé ({cur.get('original')} "
                                 f"{cur.get('version')}, volt: {p.get('original')} {p.get('version')}).")
                    continue
                if (p.get('original') or '').lower() in rebuilt:
                    self._autofix_wifi_outcome = 'rebuilt'
                    self._autofix_wifi_rebuilt = f"{p.get('original')} {p.get('version') or ''}".strip()
                    logging.info(f"[WIFI-SWAP] Az eszköz ugyanazon a kiadáson fut, ugyanazon a számon ({pub}), de a "
                                 f"láncban teljesen újraépült ({self._autofix_wifi_rebuilt}).")
                    continue
                logging.info(f"[WIFI-SWAP] Az eszköz TOVÁBBRA IS a régi Wi-Fi driveren fut ({pub}) - "
                             "nem kapott újabbat, marad.")
                self._autofix_wifi_outcome = 'kept'
                continue
            if pub not in present:
                gone_by_cleanup = True
                logging.info(f"[WIFI-SWAP] A régi Wi-Fi csomag ({pub}) már nincs a DriverStore-ban "
                             "(a duplikátum-takarítás elvitte) - nincs teendő.")
                continue
            if (present[pub].get('original') or '').lower() != (p.get('original') or '').lower():
                gone_by_cleanup = True
                logging.info(f"[WIFI-SWAP] {pub} időközben MÁSIK csomagé lett ({present[pub].get('original')} != "
                             f"{p.get('original')}): a régi Wi-Fi csomag már nincs a gépen, ehhez nem nyúlunk.")
                continue
            candidates.append(p)
        if not candidates:
            # Új driveren fut, a régit a duplikátum-takarítás már elvitte: ez is csere.
            if self._autofix_wifi_outcome == 'new' and gone_by_cleanup:
                self._autofix_wifi_swapped = True
            return
        if not self._check_internet():
            logging.warning("[WIFI-SWAP] Nincs internet a lánc végén - a régi Wi-Fi drivert biztonságból MEGTARTJUK.")
            self.emit('task_progress', {'task': task_id, 'log': '⚠️ A régi Wi-Fi driver megmarad: a kapcsolat most nem ellenőrizhető.'})
            return
        active = dupdrivers_core.get_active_published_infs(self._run)
        if active is None:
            logging.warning("[WIFI-SWAP] Az aktív INF-lista nem kérdezhető le - a régi Wi-Fi driver marad.")
            return
        self.emit('task_progress', {'task': task_id, 'log': f'\n📶 A Wi-Fi eszköz újabb drivert kapott ({current_inf}) és a kapcsolat működik - a régi csomag kivezetése...'})
        removed = []
        for p in candidates:
            pub = p['published']
            if pub.lower() in active:
                logging.info(f"[WIFI-SWAP] {pub} még AKTÍV (más eszköz használja) - marad.")
                continue
            logging.warning(f"[WIFI-SWAP] Régi Wi-Fi driver kivezetése: {pub} ({p.get('original')}) - "
                            f"{p.get('provider')} {p.get('version')}")
            res = self._run(['pnputil', '/delete-driver', pub], ok_codes=(0, 3010),
                            timeout=DELETE_DRIVER_TIMEOUT)
            if res and res.returncode in (0, 3010):
                removed.append(f"{p.get('original') or pub} ({p.get('version') or '?'})")
            else:
                logging.info(f"[WIFI-SWAP] A kivezetést a pnputil elutasította (marad): {pub}, "
                             f"rc={getattr(res, 'returncode', '?')}")
        if not removed:
            return
        self._autofix_wifi_swapped = True
        # A törlés UTÁN is meg kell néznünk a kapcsolatot: ha bármi félresikerült, azt a
        # technikusnak látnia kell, nem a következő ügyfélnek.
        still_ok = self._wait_for_internet(60, task_id, 'a régi Wi-Fi driver kivezetése után')
        # Ha mégis elment a kapcsolat, itt is a megjegyzett jelszóval próbálunk vissza -
        # ugyanaz az út, mint az újraindítások után (a mentés még megvan, a lánc végi
        # törlése csak az összefoglaló után jön).
        if not still_ok:
            still_ok = self._autofix_recover_wifi(task_id)
        for r in removed:
            self.emit('task_progress', {'task': task_id, 'log': f'   🗑 Régi Wi-Fi driver törölve: {r}'})
        if still_ok:
            self.emit('task_progress', {'task': task_id, 'log': '✅ A Wi-Fi az ÚJ driveren fut, a régi eltávolítva - így minden driver kicserélődött.\n'})
        else:
            logging.error("[WIFI-SWAP] A régi Wi-Fi driver törlése UTÁN megszűnt az internet!")
            self.emit('task_progress', {'task': task_id, 'log': '⚠️ A régi Wi-Fi driver törlése után megszűnt a kapcsolat! Ha nem jön vissza magától, dugj a gépbe USB-RJ45 átalakítót, és futtass egy szkennelést a "Driver Keresés és Telepítés" menüben.\n'})

    def _net_wait_seconds(self):
        """Mennyit várjunk a hálózatra ebben a lábban. Wi-Fi módban lényegesen többet."""
        return AUTOFIX_NET_WAIT_WIFI if getattr(self, '_autofix_wifi_mode', False) else AUTOFIX_NET_WAIT_WIRED

    def get_autofix_net_state(self):
        """A megerősítő dialógus hívja: van-e aktív Wi-Fi / vezetékes kapcsolat.

        Ebből jelöli be előre a "Wi-Fi-s telepítés" checkboxot (explicit user decision:
        automatikus felismerés) - ha a gép Wi-Fin lóg és NINCS aktív vezetékes link,
        akkor a fixnek Wi-Fi módban kell futnia, és ezt ne kelljen fejben tartani.
        Aszinkron hívás a JS-ből: a dialógus azonnal megjelenik, a pipa utólag kerül be."""
        try:
            state = detect_wifi_state(self._run)
            state['suggest'] = bool(state.get('wifi') and not state.get('wired'))
            logging.info(f"[WIFI] Dialógus-javaslat: wifi-mód előre bejelölve={state['suggest']}")
            return state
        except Exception as e:
            logging.warning(f"[WIFI] A dialógus hálózat-felismerése sikertelen: {e}")
            return {'wifi': False, 'wired': False, 'adapter': '', 'ssid': '', 'suggest': False}

    def get_autofix_logon_state(self):
        """A megerősítő ablak (GUI, CLI) és a fix indulása hívja: kér-e jelszót/PIN-t a gép
        bejelentkezéskor. {'asks': True/False/None, 'why', 'text'} - a `text` csak biztos esetben nem
        üres. FIGYELMEZTETÉS, nem kapu: a fixet nem tiltja (lásd app/logon_core.py)."""
        try:
            state = logon_core.logon_prompt_state()
        except Exception as e:
            logging.warning(f"[LOGON] A bejelentkezés vizsgálata nem sikerült: {e}", exc_info=True)
            state = {'asks': None, 'why': 'nem megállapítható'}
        return dict(state, text=logon_core.warning_text(state))

    def _autofix_recover_wifi(self, task_id='autofix'):
        """Utolsó esély Wi-Fi módban: a mentett WLAN-profilok visszaimportálása és
        csatlakozás, majd újabb várakozás. Csak akkor fut, ha a türelmes várakozás után
        SINCS internet - vagyis vagy a driver, vagy a profil, vagy a hálózat maga hiányzik.
        Visszatérés: lett-e internet."""
        # A megjegyzett hálózat neve a LÁNC-ÁLLAPOTBÓL jön: a lábak külön processzek, a
        # példány-attribútum itt (a telepítő lábon) már üres - a nevet a törlési fázis
        # tette el az autofix_stats.json-ba.
        ssid = (getattr(self, '_autofix_wifi_ssid', '') or self._autofix_stats_get('wifi_ssid') or '')
        # 1. GYORS ÚT: a profil és a jelszó jellemzően megvan, a Windows csak nem
        #    kapcsolódott vissza magától. Ehhez semmit nem kell importálni.
        if ssid:
            self.emit('task_progress', {'task': task_id, 'log': f'📶 Újracsatlakozás a megjegyzett hálózathoz: "{ssid}"...'})
            wlan_set_autoconnect(self._run, ssid)
            if wlan_connect(self._run, ssid) and self._wait_for_internet(45, task_id, 'újracsatlakozás'):
                self.emit('task_progress', {'task': task_id, 'log': '✅ Wi-Fi kapcsolat helyreállt (a megjegyzett jelszóval).\n'})
                return True
        # 2. TELJES ÚT: a profil elveszett (jellemzően azért, mert a driver újratelepítése
        #    után az interfész új GUID-ot kapott, és a profilok árván maradtak) - a mentett
        #    profilokat visszaimportáljuk a JELSZAVAKKAL együtt, és újra csatlakozunk.
        self.emit('task_progress', {'task': task_id, 'log': '📶 A mentett Wi-Fi profilok (jelszavakkal) visszatöltése...'})
        try:
            tried = restore_wlan_profiles(self._run, ssid)
            if ssid:
                wlan_set_autoconnect(self._run, ssid)
        except Exception as e:
            logging.warning(f"[WIFI] A WLAN-profilok visszaállítása elhasalt: {e}")
            tried = False
        if not tried:
            self.emit('task_progress', {'task': task_id, 'log': '⚠️ Nincs mentett Wi-Fi profil, amivel újra lehetne csatlakozni.'})
            return False
        ok = self._wait_for_internet(AUTOFIX_NET_WAIT_WIFI, task_id, 'Wi-Fi újracsatlakozás után')
        self.emit('task_progress', {'task': task_id,
                                    'log': ('✅ Wi-Fi kapcsolat helyreállítva!\n' if ok
                                            else '⚠️ A Wi-Fi újracsatlakozás nem sikerült.')})
        return ok

    def run_autofix(self, skip_printer_drivers=True, allow_storage_drivers=False, allow_firmware=False,
                    wifi_mode=False, keep_packages=None, rebuild_wifi_driver=True,
                    pause_windows_update=True, use_catalog=True):
        logging.info(f"[API] run_autofix() indítása (skip_printer_drivers={skip_printer_drivers}, "
                     f"allow_storage_drivers={allow_storage_drivers}, allow_firmware={allow_firmware}, "
                     f"wifi_mode={wifi_mode}, rebuild_wifi_driver={rebuild_wifi_driver}, "
                     f"pause_windows_update={pause_windows_update}, use_catalog={use_catalog}, "
                     f"keep_packages={len(keep_packages or [])} db)")
        if self.target_os_path:
            self.emit('toast', {'message': 'Az 1 kattintásos fix csak az Élő (jelenlegi) rendszeren futtatható le biztonságosan!', 'type': 'error'})
            return

        def worker():
            is_resume_step1 = getattr(self, 'resume_step1', False)
            is_resume_mode = getattr(self, 'resume_mode', False)
            # Az A láb ÚJRAKEZDÉSE egy óra-javítás utáni újraindítás után (_autofix_clock_gate):
            # az A láb fut le elölről, de a dialógus döntései már argv-ből és a lánc-állapotból jönnek.
            is_resume_clockfix = getattr(self, 'resume_clockfix', False)
            from_argv = is_resume_step1 or is_resume_mode or is_resume_clockfix
            keep_pkgs = keep_packages
            # Resume lábakon (új processz, a dialógus meg sem jelenik újra) a JS-paraméter
            # irreleváns - az A láb által a Scheduled Task argumentumába épített flag-et kell
            # sys.argv-ből visszaolvasni (lásd __init__: self.skip_printer_drivers).
            if from_argv:
                skip_printers = getattr(self, 'skip_printer_drivers', True)
                allow_storage = getattr(self, 'allow_storage_drivers', False)
                allow_fw = getattr(self, 'allow_firmware_updates', False)
                wifi = getattr(self, 'wifi_mode', False)
                rebuild_wifi = getattr(self, 'rebuild_wifi_driver', False)
                # Itt a TILTÁS utazik jelzőként (alapértelmezés: szüneteltetünk), ezért
                # negálva olvassuk vissza - lásd GuiBaseMixin.__init__: self.no_wu_pause.
                wu_pause = not getattr(self, 'no_wu_pause', False)
                # Ugyanaz a negált minta (alapértelmezés: keresünk a katalógusban).
                use_cat = not getattr(self, 'no_catalog', False)
            else:
                skip_printers = skip_printer_drivers
                allow_storage = bool(allow_storage_drivers)
                allow_fw = bool(allow_firmware)
                wifi = bool(wifi_mode)
                rebuild_wifi = bool(rebuild_wifi_driver)
                wu_pause = bool(pause_windows_update)
                use_cat = bool(use_catalog)
            # TÁROLÓ ÉS FIRMWARE: VÉGLEGESEN TILTVA (2026-09-02, explicit user decision:
            # "ne lehessen bekapcsolni sose... inkább ne tudják bekapcsolni az ügyfelek mert
            # abbol sok baj lehet"). A felületről eltűnt a két kapcsoló, a CLI sem kérdezi
            # már - ez a KÖZÖS, mindkét ág utáni kapu, ami a JS-paramétert ÉS egy régi
            # ütemezett feladat --allow-storage-drivers / --allow-firmware argumentumát is
            # semlegesíti. MIÉRT ilyen szigorú: rossz tároló-driver után a Windows el sem
            # indul (INACCESSIBLE_BOOT_DEVICE, csak helyreállító médiával javítható), és ez
            # egy FELÜGYELET NÉLKÜL futó lánc - a technikus kávézik, amikor kiderülne; a
            # firmware-írás pedig visszafordíthatatlan, egy megszakadt flash hardveresen
            # teszi tönkre az eszközt. A mögöttes logika (wu_core szűrői, a piros jelölés,
            # a lánc-flagek) SZÁNDÉKOSAN érintetlen: ha valaha újra kell, ennek a két
            # értékadásnak a törlése + a felületi kapcsolók visszatétele elég.
            if allow_storage or allow_fw:
                logging.warning(f"[AUTOFIX] Tároló/firmware engedély érkezett "
                                f"(tároló={allow_storage}, firmware={allow_fw}), de ez "
                                f"véglegesen tiltva van - figyelmen kívül hagyva.")
            allow_storage = False
            allow_fw = False
            # A belépési log a JS-paramétert írja ki, ami a resume lábakon a frontend
            # ALAPÉRTÉKE (mindig True), nem a felhasználó választása - egy nyomtató-panasz
            # kivizsgálásánál pont ez a mező vinne félre. Ezért a FELOLDOTT értéket is
            # kilogoljuk, forrás-megjelöléssel.
            logging.info(f"[AUTOFIX] Nyomtató-kihagyás (érvényes érték): {skip_printers} "
                         f"(forrás: {'sys.argv --skip-printer-drivers' if from_argv else 'GUI dialógus'})")
            # A forrás-megjelölés itt SZÁNDÉKOSAN nem "GUI dialógus"/"sys.argv": 2026-09-02
            # óta egyik sem dönt, a program szabálya dönt. A sor azért marad, mert egy
            # terepi naplóból ki kell derülnie, hogy a tároló/firmware NEM azért maradt ki,
            # mert a technikus elfelejtett bepipálni valamit.
            logging.info(f"[AUTOFIX] Tárolóvezérlő-driverek engedélyezve: {allow_storage} "
                         f"(forrás: véglegesen tiltva, nincs hozzá kapcsoló)")
            # A többi feloldott érték innentől a _schedule_autofix_resume-é: MINDEN további
            # láb ütemezésekor ő fűzi hozzá a flageket, hogy a választás ne veszhessen el a
            # lánc közepén (lásd ott a részletes indoklást).
            logging.info(f"[AUTOFIX] Firmware-frissítések engedélyezve: {allow_fw} "
                         f"(forrás: véglegesen tiltva, nincs hozzá kapcsoló)")
            logging.info(f"[AUTOFIX] Wi-Fi-s telepítés: {wifi} "
                         f"(forrás: {'sys.argv --wifi-mode' if from_argv else 'GUI dialógus'})")
            # Csak Wi-Fi módban jelent bármit: vezetékesen az adapter drivere a normál
            # törlési fázisban megy el és a WU rakja vissza, tehát ott a "teljes
            # újraépítés" külön lépés nélkül is megtörténik.
            logging.info(f"[AUTOFIX] Wi-Fi driver teljes újraépítése: {rebuild_wifi and wifi} "
                         f"(kapcsoló={rebuild_wifi}, Wi-Fi mód={wifi}, forrás: "
                         f"{'sys.argv --rebuild-wifi-driver' if from_argv else 'GUI dialógus'})")
            self._autofix_skip_printers = skip_printers
            self._autofix_allow_storage = allow_storage
            self._autofix_allow_firmware = allow_fw
            logging.info(f"[AUTOFIX] Záró Windows Update-szüneteltetés: {'~10 év' if wu_pause else '1 hét'} "
                         f"(forrás: {'sys.argv --no-wu-pause' if from_argv else 'GUI dialógus'})")
            logging.info(f"[AUTOFIX] Microsoft Update Catalog keresés: {use_cat} "
                         f"(forrás: {'sys.argv --no-catalog' if from_argv else 'GUI dialógus'})")
            self._autofix_wifi_mode = wifi
            self._autofix_rebuild_wifi = bool(rebuild_wifi) and wifi
            self._autofix_wu_pause = wu_pause
            self._autofix_use_catalog = use_cat

            task_title = '1 Katt. Fix (RESTART UTÁNI LÁNC FOLYTATÁSA!)' if from_argv else '1 Kattintásos Driver Javítás és Frissítés'
            self.emit('task_start', {'task': 'autofix', 'title': task_title})
            if is_resume_mode or is_resume_step1:
                # A lánc-idő mérése: az előző láb óta eltelt újraindulás + ennek a lábnak az órája.
                self._chain_timer_leg_begin()
            try:
                # Internet ellenőrzés autofix elején (ha nem resume mód). Wi-Fi módban
                # türelmesebben: a lánc indítása pillanatában is előfordulhat, hogy a
                # Wi-Fi épp most áll fel (a tech az imént kapcsolt hálózatot).
                if not is_resume_mode and not is_resume_step1:
                    if is_resume_clockfix:
                        # Az óra-javítás folytató feladata egyszer használatos: ha ez a láb megáll
                        # (nincs net, az óra nem állítható), ne induljon el minden bejelentkezéskor.
                        # Ha továbbmegy, az A láb lentebb újra regisztrálja (--resume-step1).
                        self._run(["powershell", "-NoProfile", "-Command", 'Unregister-ScheduledTask -TaskName "DriverVarazsloResume" -Confirm:$false -ErrorAction SilentlyContinue'], ok_codes=(0, 1))
                        keep_pkgs = self._autofix_stats_get('clock_keep_packages') or []
                    self.emit('task_progress', {'task': 'autofix', 'log': '⏳ Internetkapcsolat ellenőrzése...'})
                    if not self._wait_for_internet(self._net_wait_seconds(), 'autofix', 'a fix indítása előtt'):
                        self.emit('toast', {'message': '❌ Nincs internetkapcsolat! Kérlek csatlakozz egy hálózathoz az Autofix előtt!', 'type': 'error'})
                        self.emit('task_complete', {'task': 'autofix', 'status': '❌ Nincs Internetkapcsolat!'})
                        return
                    # Egy WU-gomb elhalasztott befejezése ne induljon a lánc feladatával egyszerre, és ne
                    # írja vissza a régi kérést a lánc után (az óra-javítás újraindítása előtt kell).
                    self._wu_drop_pending('az 1 kattintásos fix indul')
                    # RENDSZERÓRA (2026-11-09): hibás órával minden TLS-kapcsolat elbukik, ezért
                    # MÉG A TÖRLÉS ELŐTT ellenőrizzük és javítjuk - lásd _autofix_clock_gate.
                    if not self._autofix_clock_gate('after_reboot' if is_resume_clockfix else 'start', keep_pkgs):
                        return
                    # Csak az óra-javítás utáni lábon: máskor egy félbehagyott régi lánc maradéka lenne.
                    clock_note = self._autofix_stats_get('clock_fixed') if is_resume_clockfix else None

                # ÚJ LÉPÉS (-1. LÉPÉS)
                if not is_resume_mode and not is_resume_step1:
                    logon_warn = self.get_autofix_logon_state()['text']
                    if logon_warn:
                        self.emit('task_progress', {'task': 'autofix', 'log': f'⚠️ {logon_warn}'})
                    self.emit('task_progress', {'task': 'autofix', 'log': '-1. LÉPÉS: WU driver-tiltás, Windows Update szüneteltetése és újraindítás...'})
                    # A WU DRIVER-TILTÁS A LEGELSŐ, AMIT A GÉPEN ÁTÍRUNK (2026-11-24, explicit user
                    # decision: *„mindenek előtt az 1 katt fix első lépése legyen az, hogy driver
                    # letiltás”*) - a két ellenőrzés (internet, óra) után, hogy egy el sem induló fix
                    # ne írjon át semmit. Innentől a lánc végéig semmi nem oldja fel; a B láb
                    # törlés előtti hívása csak megerősít.
                    self._disable_wu_sync()
                    # Friss lánc indul - egy esetleges korábbi (félbehagyott) lánc
                    # statisztikája ne számítson bele az összefoglalóba.
                    #
                    # EGY KIVÉTEL: a korábbi lánc 'pre_packages' listája. Ha az előző futás
                    # a törlési fázisban szakadt meg, az akkor MÁR letörölt csomagok ma már
                    # nincsenek a gépen, tehát az új lánc friss listája nem tudna róluk -
                    # és a záró "nem jött vissza" jelentésből némán kimaradnának, pedig
                    # pont ezek a legveszélyeztetettebb csomagok. Ezért a törlés előtt
                    # átmentjük őket (a törlési fázis olvassa: 'carry_pre_packages').
                    prev_pre = self._autofix_stats_get('pre_packages') or []
                    self._autofix_stats_clear()
                    # Új lánc = üres katalógus-emlék (egy félbehagyott lánc válaszai nem öröklődnek).
                    catalog_chain_mem_clear('új lánc indul')
                    # Ami a RÉGI driverek mellett nem kötött rá, az a tiszta lapon újra jöhet.
                    self._no_bind_forget_state()

                    # A LÁNC INDULÁSÁNAK IDŐPONTJA - a záró összefoglaló ebből számolja a
                    # TELJES időt. A lábak külön processzek, és köztük újraindul a gép,
                    # ezért ez az EGYETLEN pont, ahol a "mikor nyomta meg" rögzíthető, és
                    # a lánc-állapotban kell tárolni (a self-attribútum a következő lábon
                    # már üres lenne). Szándékosan a _autofix_stats_clear() UTÁN.
                    #
                    # Ez az egyik olyan hely, ahol a time.time() a HELYES választás a
                    # time.monotonic() helyett (lásd CLAUDE.md): a monotonic óra minden
                    # újraindításnál nullázódik, tehát lábakon átívelő időt nem tud mérni.
                    # Itt valódi időbélyeg kell, nem eltelt idő.
                    self._autofix_stats_set('chain_started', time.time())
                    # Az óraugrás-biztos mérés (a fenti időbélyeg csak tartalék).
                    self._chain_timer_start_new()
                    if prev_pre:
                        logging.warning(f"[AUTOFIX] Egy korábbi, be nem fejezett lánc {len(prev_pre)} csomagot hagyott hátra - "
                                        f"átvisszük az új lánc jelentésébe: {[p.get('original') for p in prev_pre]}")
                        self._autofix_stats_set('carry_pre_packages', prev_pre)
                        self.emit('task_progress', {'task': 'autofix', 'log': f'ℹ️ Egy korábbi, félbeszakadt fix {len(prev_pre)} csomagot érintett - ezeket is figyeljük a záró jelentésben.'})

                    # A dialógus jobb oldalán KÉZZEL kivett csomagok. A törlés a KÖVETKEZŐ
                    # lábon fut (külön processz), ezért a lánc-állapotba kell tenni - és
                    # csak a fenti _autofix_stats_clear() UTÁN, különben azonnal elveszne.
                    # Név szerint naplózzuk: a "hova tűnt / miért maradt meg X" kérdés
                    # később csak így válaszolható meg a logból.
                    if clock_note:
                        # A _autofix_stats_clear() UTÁN: a záró jelentés mondja ki (clock_fixed).
                        self._autofix_stats_set('clock_fixed', clock_note)
                    if keep_pkgs:
                        # `reason`: 'software' = a "Szoftveres driverek megtartása" kapcsoló
                        # (2026-11-13), 'manual' = soronkénti/csoportos kézi kivétel.
                        keep_clean = [{'published': (k.get('published') or ''),
                                       'original': (k.get('original') or ''),
                                       'reason': ('software' if k.get('reason') == 'software' else 'manual')}
                                      for k in keep_pkgs if k.get('published')]
                        if keep_clean:
                            self._autofix_stats_set('keep_packages', keep_clean)
                            soft = [k['original'] or k['published'] for k in keep_clean if k['reason'] == 'software']
                            manual = [k['original'] or k['published'] for k in keep_clean if k['reason'] != 'software']
                            logging.info(f"[AUTOFIX] A technikus {len(keep_clean)} csomagot vett ki a törlésből - "
                                         f"szoftver-megtartás kapcsolóval {len(soft)}: {soft}; kézzel {len(manual)}: {manual}")
                            if soft:
                                self.emit('task_progress', {'task': 'autofix', 'log': f'🧰 {len(soft)} szoftveres driver (alkalmazásokhoz) megmarad - a "Szoftveres driverek megtartása" kapcsoló szerint.'})
                            if manual:
                                self.emit('task_progress', {'task': 'autofix', 'log': f'🔒 {len(manual)} db drivert kézzel kivettél a törlésből - ezek megmaradnak.'})

                    self._disable_sleep_sync()
                    self._autofix_overlays_off()
                    
                    self.emit('task_progress', {'task': 'autofix', 'log': 'Windows Update szüneteltetése (~10 év)...'})
                    # Fix (nem hosszabbító) szünet a KÖZÖS függvénnyel (ugyanaz, mint a gomboké),
                    # AUTOFIX_WU_PAUSE_DAYS hosszan (~10 év) - explicit user decision.
                    wusettings_core.pause_for_days(wusettings_core.AUTOFIX_WU_PAUSE_DAYS, extend=False)
                    self.emit('task_progress', {'task': 'autofix', 'log': _wu_pause_line(
                        '✅ Windows Update szüneteltetve (~10 év - a Beállításokban egy kattintással folytatható).\n')})

                    self.emit('task_progress', {'task': 'autofix', 'log': '🔄 A számítógép újraindul, majd a folyamat a rendszer előkészítésével folytatódik!'})

                    # A nyomtató-kihagyás választása MÁSIK PROCESSZBE megy át, ezért nem
                    # paraméter, hanem a feladat argumentumába épített flag (lásd CLAUDE.md).
                    # A flag hozzáfűzése a _schedule_autofix_resume dolga (self._autofix_skip_printers),
                    # hogy a lánc egyetlen későbbi lábán se maradhasson le.
                    self._schedule_autofix_resume('--resume-step1')

                    self._reboot_or_cancel('Újraindulás felkészítve (-1. lépés)...')
                    return

                if not is_resume_mode:
                    if is_resume_step1:
                        # ÖSSZEOMLÁS-BIZTOSÍTÁS: az ütemezett feladatot NEM töröljük, hanem
                        # AZONNAL átállítjuk a KÖVETKEZŐ lábra (--resume-autofix).
                        #
                        # Ez a láb törli az összes third-party drivert; ha közben elszáll a
                        # gép (BSOD, áramszünet, kényszerleállás), a régi kód állapotában
                        # egyáltalán nem maradt ütemezett feladat - a lánc némán megszakadt,
                        # a gép meg félig lecsupaszított driverekkel maradt, és a
                        # felhasználónak kézzel kellett újraindítania az egészet.
                        # Terepen bizonyított (2026-07, Win10 + R9 200): a leállás a
                        # törlési fázisban történt, 9 csomag már törölve volt, és az
                        # újraindulás után SEMMI nem folytatta.
                        #
                        # Azért a KÖVETKEZŐ lábra állítjuk (és nem erre a lábra vissza), mert
                        # ha éppen a driver-törlés vitte el a gépet, egy újrapróbálás
                        # végtelen újraindulás-hurokba vinne; a telepítő láb viszont a
                        # meglévő állapotból is értelmesen folytatja.
                        # (Register-ScheduledTask -Force: felülírja a meglévő bejegyzést.)
                        self._schedule_autofix_resume('--resume-autofix')
                    self.emit('task_progress', {'task': 'autofix', 'log': '0. LÉPÉS: Rendszer előkészítése és régi driverek törlése...'})
                    
                    self._disable_sleep_sync()
                    
                    self.emit('task_progress', {'task': 'autofix', 'log': 'Windows Gyors Rendszerindítás (Fast Startup) kikapcsolása...'})
                    # TARTÓS változás: a lánc után sem kapcsoljuk vissza (a záró összefoglaló
                    # ki is mondja - lásd _emit_fast_startup_note). Naplózzuk az eredményt,
                    # mert ha ez elbukik, a reboot utáni PnP újra-felismerés megbízhatatlan
                    # lesz, és az a hiba máshol, később üt vissza.
                    hib_res = self._run(["powercfg", "/h", "off"])
                    logging.info(f"[AUTOFIX] powercfg /h off returncode={hib_res.returncode} "
                                 f"(a Gyors Rendszerindítás kikapcsolása a PnP verem újraépüléséhez kell).")
                    if hib_res.returncode != 0:
                        logging.warning(f"[AUTOFIX] A Gyors Rendszerindítás kikapcsolása NEM sikerült: {(hib_res.stdout or hib_res.stderr or '')[:200]}")
                    
                    self._disable_wu_sync()
                    if getattr(self, '_cancel_flag', False): raise Exception("Magyar_Megszakit_Flag")
                    
                    self._create_restore_point_sync()
                    if getattr(self, '_cancel_flag', False): raise Exception("Magyar_Megszakit_Flag")

                    skip_cls = AUTOFIX_PRINTER_SKIP_CLASSES if skip_printers else None

                    self._delete_ghost_devices_sync(skip_classes=skip_cls)
                    if getattr(self, '_cancel_flag', False): raise Exception("Magyar_Megszakit_Flag")

                    # AZ AUTOFIX SEMMILYEN MÓDON NEM NYÚL A SZÍNPROFILOKHOZ (explicit user
                    # decision, 2026-07-31). Itt korábban lefutott a színprofil-visszaállítás;
                    # kivéve, mert (a) a színkezelésnek azóta van saját nézete (Kijelző &
                    # Színkezelés), ahol a szerelő LÁTJA, mit csinál, és külön kérésre indítja,
                    # (b) a driver-rendberakás és a színkezelés két különböző dolog: egy néma,
                    # a fix mellékhatásaként lefutó színprofil-törlés a felhasználó számára
                    # kideríthetetlen képváltozást okoz. Terepi bizonyíték mindkét irányból:
                    # egy szélesgamutos OLED-en a hozzárendelés eltűnése látványos javulás volt,
                    # ugyanaz a lépés egy TN Dellen viszont használhatatlanul kiégett fehéret
                    # hagyott. Ezt a döntést a felhasználónak kell meghoznia, nem a láncnak.
                    # NE tedd vissza ide, és ne hívd innen a színprofil-visszaállító magot.

                    # A visszatérési értéket NEM dobjuk el: a 'wedged' azt jelenti, hogy a
                    # maradék csomagokat a következő láb söpri be (_finish_pending_deletes).
                    # A lánc menete ettől nem változik (a reboot úgyis jön), de a logban és
                    # a felhasználó felé látszania kell, hogy a törlés még NEM fejeződött be.
                    del_state = self._delete_third_party_sync(skip_classes=skip_cls)
                    logging.info(f"[AUTOFIX] A törlési fázis állapota: {del_state}")
                    if del_state == 'wedged':
                        self.emit('task_progress', {'task': 'autofix', 'log': 'ℹ️ A törlés az újraindítás után fejeződik be (beragadt eszközverem).\n'})
                    if getattr(self, '_cancel_flag', False): raise Exception("Magyar_Megszakit_Flag")
                    
                    self.emit('task_progress', {'task': 'autofix', 'log': 'Szolgáltatások leállítása és újraindítási jelzések (Pending Reboot) törlése...'})
                    # A KÖZÖS leállítás (ugyanaz, mint a WU-gomboké). A szolgáltatásokat itt
                    # szándékosan nem indítjuk vissza: pár másodperc múlva újraindul a gép.
                    wusettings_core.stop_wu_services(
                        self._run, lambda m: self.emit('task_progress', {'task': 'autofix', 'log': m}))
                    # ok_codes=(0, 1): az 1-es kód a "kulcs nem létezik" - nincs beragadt reboot-jelzés, várt eset.
                    self._run(['reg', 'delete', r'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired', '/f'], ok_codes=(0, 1))

                    self.emit('task_progress', {'task': 'autofix', 'log': 'Beragadt frissítések és WU gyorsítótár (SoftwareDistribution) ürítése...'})
                    # A verdikt a visszaolvasás (2026-09-28): a lenti záró sor eddig akkor is
                    # "gyorsítótár ürítve"-t írt, ha zárolt fájlok maradtak.
                    # 2026-11-03: ugyanaz a félretevős kiürítés, mint a WU-gomboké (terepen egy
                    # 735 729 fájlos, 260 karakternél hosszabb útvonalú gyorsítótárnál a régi
                    # rmtree + Remove-Item azonnal elbukott). A háttér-törlést az újraindítás
                    # félbeszakítja - indításkor a program folytatja (resume_trash_delete).
                    sd_res = wusettings_core.purge_software_distribution(self._run)
                    if not sd_res['ok']:
                        self.emit('task_progress', {'task': 'autofix', 'log':
                                  f"⚠️ A WU-gyorsítótár egy része zárolva ({', '.join(sd_res['locked'][:3])}) - "
                                  f"a Windows Update működését nem akadályozza, a következő WU-gomb kiüríti."})

                    self.emit('task_progress', {'task': 'autofix', 'log': 'Windows Update szüneteltetése (~10 év)...'})
                    # Fix (nem hosszabbító) szünet a KÖZÖS függvénnyel, AUTOFIX_WU_PAUSE_DAYS
                    # hosszan (~10 év) - explicit user decision, lásd a konstans indoklását.
                    wusettings_core.pause_for_days(wusettings_core.AUTOFIX_WU_PAUSE_DAYS, extend=False)
                    self.emit('task_progress', {'task': 'autofix', 'log': _wu_pause_line(
                              '✅ WU gyorsítótár ürítve, a Windows Update szüneteltetve (~10 év).\n'
                              if sd_res['ok'] else
                              '✅ A Windows Update szüneteltetve (~10 év).\n')})
                    
                    self.emit('task_progress', {'task': 'autofix', 'log': '🔄 A számítógép újraindul, majd a folyamat automatikusan a TELEPÍTÉSSEL folytatódik!'})

                    self._schedule_autofix_resume('--resume-autofix')

                    self._reboot_or_cancel('Újraindulás felkészítve...')
                    return
                else:
                    # ÖSSZEOMLÁS-BIZTOSÍTÁS a TELEPÍTŐ lábon is - ugyanaz az indok, mint a
                    # 0. lépésnél: ez a lánc leghosszabb és legkockázatosabb szakasza (itt
                    # mennek fel a tároló-/chipset-driverek, itt él a "mérgezett session"
                    # jelenség), és eddig a láb elején TÖRÖLTÜK a feladatot, tehát egy
                    # összeomlás itt is némán megszakította a láncot - félig telepített
                    # driverekkel és automatika nélkül.
                    #
                    # A számláló a boot-hurok ellen véd: MINDEN belépést számolunk (a
                    # tervezett újraindításokat és az összeomlás utáni folytatásokat is),
                    # és a plafon felett már nem hagyunk magunk után feladatot - egy soha
                    # meg nem gyógyuló gép így legfeljebb eggyel többször indul újra, mint
                    # a normál lánc, aztán megáll. A számláló az autofix_stats.json-nal
                    # együtt törlődik a lánc végén (és az A lábon).
                    starts = (self._autofix_stats_get('install_leg_starts') or 0) + 1
                    self._autofix_stats_set('install_leg_starts', starts)
                    if starts <= AUTOFIX_MAX_INSTALL_LEGS + 1:
                        # Csak biztosítás egy váratlan leállásra: ha nem sikerül, a láb attól még
                        # lefuthat (és ha újraindulna, ott a kötelező regisztráció úgyis megáll).
                        if not self._schedule_autofix_resume('--resume-autofix', required=False):
                            self.emit('task_progress', {'task': 'autofix', 'log': '⚠️ Az összeomlás-biztosító feladat nem regisztrálható - ha a gép most váratlanul leállna, a lánc nem folytatódna magától.'})
                    else:
                        self._run(["powershell", "-NoProfile", "-Command", 'Unregister-ScheduledTask -TaskName "DriverVarazsloResume" -Confirm:$false -ErrorAction SilentlyContinue'], ok_codes=(0, 1))  # 1: a feladat már nem létezik (idempotens duplatörlés)
                        logging.warning(f"[AUTOFIX] {starts}. belépés a telepítő lábba - az összeomlás-biztosítás kikapcsolva, hogy a gép ne indulhasson újra a végtelenségig.")
                    self.emit('task_progress', {'task': 'autofix', 'log': 'Láncolt folytatás gépújraindítás után. Régi driverek törlése kihagyva, hogy ne töröljünk friss drivereket.\n'})
                    self._disable_sleep_sync()

                    # Az egyetlen kivétel a "nem törlünk ezen a lábon" szabály alól: a 0. LÉPÉS
                    # által NÉV SZERINT itt hagyott, beragadt csomagok befejezése. Ezek még a
                    # törlési fázisból maradtak (semmi frisset nem érinthet, mert a telepítés
                    # csak ezután indul), és friss boot után másodpercek alatt lemennek.
                    # Előtte a beragadás miatt elhalasztott tiszta lap (2026-12-23).
                    slate_done = self._finish_pending_clean_slate()
                    if getattr(self, '_cancel_flag', False): raise Exception("Magyar_Megszakit_Flag")
                    del_status, del_done = self._finish_pending_deletes()
                    if getattr(self, '_cancel_flag', False): raise Exception("Magyar_Megszakit_Flag")

                    # "Addig töröljük, amíg össze nem jön": ha a besöprés MEGINT beragadt,
                    # de közben HALADT (törölt legalább egy csomagot), megér még egy
                    # reboot-kört - a következő induláskor folytatja ugyanitt.
                    # Leállási feltételek (hogy sose pörögjön a végtelenségig):
                    #  - egy kör alatt semmi nem haladt, és CSAK a beragadt csomag van hátra ->
                    #    eltávolíthatatlan, újraindítás sem segít;
                    #  - elértük az AUTOFIX_MAX_DELETE_ROUNDS kört.
                    if del_status == 'wedged':
                        rounds = (self._autofix_stats_get('delete_rounds') or 0) + 1
                        self._autofix_stats_set('delete_rounds', rounds)
                        stuck = self._autofix_stats_get('pending_deletes') or []
                        if (del_done > 0 or slate_done or len(stuck) > 1) and rounds < AUTOFIX_MAX_DELETE_ROUNDS:
                            self.emit('task_progress', {'task': 'autofix', 'log': f'\n🔄 Maradt még törlendő - újraindulás és folytatás ({rounds}. kör)...'})
                            self._schedule_autofix_resume('--resume-autofix')
                            self._reboot_or_cancel('Újraindulás a törlés befejezéséhez...')
                            return
                        names = ', '.join(f"{p.get('published')} ({p.get('original', '')})" for p in stuck)
                        self.emit('task_progress', {'task': 'autofix', 'log': f'⚠️ {rounds} törlési kör és újraindítás után sem távolítható el: {names} - továbblépünk a telepítésre.\n'})
                        self._autofix_stats_set('pending_deletes', [])
                        if (slate_done or self._autofix_stats_get('clean_slate_pending')
                                or self._autofix_stats_get('wifi_rebuild_pending')):
                            # Eltávolított eszközökre (tiszta lap) csak friss boot után telepítünk, és a kért
                            # Wi-Fi újraépítés is csak akkor pótolható: ez a munkamenet beragadt.
                            self._schedule_autofix_resume('--resume-autofix')
                            self._reboot_or_cancel('Újraindulás a telepítés előtt...')
                            return

                    elif del_done > 0 or slate_done or self._autofix_stats_get('wifi_rebuild_pending'):
                        # A TÖRLÉS MOST ÉRT VÉGET (ez a lépés csak akkor fut le, ha a 0. LÉPÉS
                        # hagyott itt maradékot). Mielőtt bármit telepítenénk: ÚJRAINDÍTÁS.
                        # Két okból: (1) a friss boot zárja le a most törölt csomagok
                        # eltávolítását és építi újra az eszközfát, (2) e nélkül a törlés
                        # pending-reboot állapotban hagyná a gépet, és a telepítés első
                        # csomagja azonnal a [kód=4]-es falba futna.
                        # (Hogy mi nem volt törölhető, azt a söprés név szerint már kiírta.)
                        self.emit('task_progress', {'task': 'autofix', 'log': '\n✅ A törlési fázis befejeződött.'})
                        # A beragadás miatt elhalasztott Wi-Fi újraépítés helye ugyanaz, mint a
                        # B lábon: a törlés vége, közvetlenül egy újraindítás ELŐTT.
                        self._finish_pending_wifi_rebuild()
                        self.emit('task_progress', {'task': 'autofix', 'log': '🔄 Újraindulás, és utána indul a TELEPÍTÉS!'})
                        self._schedule_autofix_resume('--resume-autofix')
                        self._reboot_or_cancel('Újraindulás a telepítés előtt...')
                        return

                    # Az ELŐZŐ láb újraindítás-igényes (3010) katalógus-csomagjainak fel nem
                    # használt INF-jei: most, friss boot után dől el, hogy rákötött-e rájuk
                    # eszköz. Ami nem kötött, az kivezethető a DriverStore-ból. E nélkül
                    # örökre bent maradtak (2026-08-05, Latitude 7400: az Intel chipset-cab
                    # ~100 idegen platformra szánt INF-je hízlalta a gépet 143 csomagra).
                    self._finish_deferred_inf_cleanup()
                    if getattr(self, '_cancel_flag', False): raise Exception("Magyar_Megszakit_Flag")

                    # 🌐 Hálózati mentőöv: ha a driver-törlés után a gép internet nélkül
                    # maradt (a WU/beépített driver nem fedte le a hálózati kártyát -
                    # terepen látott eset friss AM5-ös Realtek 2.5GbE-vel), a törlés előtt
                    # elmentett Net-drivereket visszatöltjük, különben a lánc WU-keresése
                    # esélytelen lenne.
                    #
                    # ELŐBB VISZONT MEGVÁRJUK A HÁLÓZATOT: az itteni ellenőrzés eddig egyetlen
                    # 3 mp-es próba volt, közvetlenül a bejelentkezés után - Wi-Fin ez jóval
                    # a kapcsolat felállása ELŐTT fut le, és a lánc feleslegesen esett a
                    # mentőöv-ágra (ez volt a "wifivel nem megy" fő oka, 2026-08-05).
                    net_ok = self._wait_for_internet(self._net_wait_seconds(), 'autofix', 'a driver-törlés után')
                    # Wi-Fi módban a WLAN-profil az első esély: ha a driver megvan (védve
                    # volt), jellemzően csak az újracsatlakozás hiányzik - ez olcsóbb és
                    # célzottabb, mint a teljes Net-driver visszatöltés.
                    if not net_ok and getattr(self, '_autofix_wifi_mode', False):
                        net_ok = self._autofix_recover_wifi('autofix')
                    if not net_ok:
                        self.emit('task_progress', {'task': 'autofix', 'log': '🌐 Nincs internet a driver-törlés után! Mentett hálózati driverek visszaállítása...'})
                        if _restore_net_driver_backup(self._run):
                            self._run(['pnputil', '/scan-devices'])
                            net_ok = self._wait_for_internet(self._net_wait_seconds(), 'autofix', 'a hálózati driver visszaállítása után')
                            if net_ok:
                                self.emit('task_progress', {'task': 'autofix', 'log': '✅ Hálózat helyreállítva a mentett driverekből!\n'})
                        else:
                            self.emit('task_progress', {'task': 'autofix', 'log': '⚠️ Nincs mentett hálózati driver.'})
                        if not net_ok:
                            # A nicpack.zip-es "utolsó esély" ág 2026-07-28-án, kifejezett
                            # felhasználói döntésre TÖRÖLVE (a szervizben USB-RJ45 átalakítóval
                            # oldják meg, aminek beépített drivere van) - az üzenet ezért ezt
                            # tanácsolja.
                            self.emit('task_progress', {'task': 'autofix', 'log': '⚠️ A hálózat továbbra sem él - a WU keresés így valószínűleg üres lesz. Ellenőrizd a kábelt/Wi-Fi-t, vagy dugj a gépbe USB-RJ45 átalakítót (annak beépített drivere van)!\n'})
                    if net_ok:
                        # Ha a gép órája nem éli túl az újraindítást (kimerült CMOS-elem),
                        # minden telepítő láb elején újra be kell állítani.
                        self._autofix_clock_gate('leg')

                # A LEZÁRÓ LÁB NEM KERES ÚJRA (2026-12-05), ha az ülepítő újraindítás előtti kör
                # teljes kereséssel 0 drivert talált: azóta csak egy újraindítás történt, új
                # telepítés nem. Hiányos keresés után viszont igen (ott ez az újrapróba).
                if self._autofix_stats_get('settle_done') and self._autofix_stats_get('settle_search_complete'):
                    logging.info("[AUTOFIX] Lezáró láb: az előző kör teljes kereséssel 0 drivert talált - "
                                 "nincs új WU-/katalógus-keresés, a lezárás következik.")
                    self.emit('task_progress', {'task': 'autofix', 'log': '✅ Az előző kör teljes kereséssel már nem talált új drivert - a lezárás következik.'})
                    installed_count = 0
                else:
                    # 4. A szünet átmeneti feloldása a saját WU-keresésünkhöz (szüneteltetve a WU
                    # nekünk sem ad semmit). A driver-tiltás 2026-11-24 óta BENT MARAD (set_wu_pause):
                    # így az ablak perceiben az eszköztelepítő sem hozhat magától drivert a WU-ról.
                    self.emit('task_progress', {'task': 'autofix', 'log': 'Windows Update ideiglenes felébresztése a szükséges driverek lekéréséhez (a WU magától továbbra sem telepít drivert)...', 'indeterminate': True})
                    # BIZTOSÍTÉK: Teljesen letiltjuk a háttérben futó Automatikus Frissítéseket (Group Policy)
                    self._run(['reg', 'add', r'HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU', '/v', 'NoAutoUpdate', '/t', 'REG_DWORD', '/d', '1', '/f'])
                    self._set_wu_pause(pause=False)

                    # 4. Keresés és visszaépítés
                    # A finally garantálja, hogy az 5. lépés (WU letiltás/szüneteltetés visszaállítása)
                    # akkor is lefusson, ha a scan/install kivétellel elszáll - különben a WU
                    # véglegesen (NoAutoUpdate=1) letiltva maradna a gépen, ütemezett feladat nélkül,
                    # ami ezt valaha visszaállítaná.
                    try:
                        installed_count = self._scan_and_install_wu_sync()
                    finally:
                        # 5. Végső WU letiltás és szüneteltetés visszaállítása
                        self._run(['reg', 'delete', r'HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU', '/v', 'NoAutoUpdate', '/f'])
                        self._disable_wu_sync()
                        self._set_wu_pause(pause=True)

                # Újraindulunk és láncolunk egy újabb telepítő lábat, ha (a) települt valami
                # (a friss driverek új eszközöket hozhatnak elő), VAGY (b) a kört pending-reboot
                # / sorozatos hiba miatt vágtuk el - ilyenkor a maradék csomag CSAK újraindítás
                # után tud rendesen felmenni (ez volt a ~20 perces, 8 hamis hibás terepi eset).
                # (c) a WU-keresés elbukott -> egyszer teljes WU-reset + újraindítás + új kör.
                wu_reset = self._autofix_wu_reset_if_failed()
                reboot_needed = getattr(self, '_autofix_reboot_pending', False) or wu_reset
                should_chain = installed_count > 0 or reboot_needed

                # ================================================================
                # ZÁRÓ ÜLEPÍTŐ ÚJRAINDÍTÁS (2026-08-25, terepen bizonyított)
                #
                # A lánc eddig az UTOLSÓ telepítő láb végén, ÚJRAINDÍTÁS NÉLKÜL zárult:
                # kiírta a "kész"-t, és a gép abban a félig leülepedett állapotban maradt,
                # amiben az utolsó driver-telepítés hagyta. A záró egészség-jelentés is
                # EBBEN az állapotban készült, tehát arról a gépről szólt, ami még nem
                # állt össze.
                #
                # TEREPI ESET (ThinkPad T580, 2026-08-24): a fix hibátlanul feltette a
                # gyári Synaptics UltraNav drivert (a Windows saját setupapi.dev.log-ja
                # igazolja: `Strong Name=oem17.inf:...:19.3.4.228:acpi\len009b`, majd
                # `Start:`), a technikus mégis működésképtelen tapipad-gombokat kapott
                # kézbe, és jogosan hitte, hogy a program rontotta el. A gép ezután
                # ÉRINTETLENÜL, pusztán egy későbbi indítástól rendbe jött - vagyis egyetlen
                # boot hiányzott neki. A driverekkel semmi baj nem volt.
                #
                # Ez közvetlenül sérti az elfogadási kritériumot (CLAUDE.md): a szerelő
                # elmegy kávézni, és KÉSZ gépet kell találnia - nem olyat, ami még egy
                # újraindításra vár. Ezért a lánc a lezárás előtt még EGYSZER újraindul,
                # és a takarítás + a záró jelentés már a leülepedett gépen fut.
                #
                # NEM TUD VÉGTELEN CIKLUST OKOZNI: a jelző a lánc-állapotban (autofix_stats.json)
                # él, ami túléli az újraindítást és a lánc elején törlődik - tehát pontosan
                # EGY plusz újraindítás lehet belőle. A visszatérő láb `settle_done`-t lát,
                # és egyenesen a lezárásra megy.
                settle_done = bool(self._autofix_stats_get('settle_done'))
                if not should_chain and not settle_done:
                    # REGRESSZIÓ-JAVÍTÁS MÉG A ZÁRÓ ÚJRAINDÍTÁS ELŐTT. Ez a sorrend a lényeg:
                    # ami gyáriról alapdriverre esett vissza, annak a csomópontját itt
                    # eltávolítjuk, és a pár másodperc múlva következő újraindítás deríti fel
                    # újra - PONTOSAN úgy, ahogy a technikus a lemez ki-be pakolásával
                    # javította meg a tapipadot. Terepen (Build 273) bebizonyosodott, hogy a
                    # `/remove-device` + `/scan-devices` páros ÚJRAINDÍTÁS NÉLKÜL 8 eszközből
                    # nullát kötött vissza - a reboot nem opcionális része a gyógymódnak.
                    self._fix_driver_regressions(
                        self._autofix_stats_get('pre_device_drivers') or {}, 'autofix')
                    # HALOTT HANGEFFEKT-HIVATKOZÁSOK (2026-12-04, Dóra_PC): a törölt gyári hangcsomag
                    # effektjére a hangkimenet beállítása tovább mutatott -> villogó hangikon, a
                    # Realtek nem volt kiválasztható. Itt az utolsó telepítés óta már volt
                    # újraindítás (egy valódi új effekt be van jegyezve), és a pár mp múlva jövő
                    # újraindítás után a hangszolgáltatás a tiszta beállítással indul.
                    try:
                        from app import audiofx_core
                        audiofx_core.clean_dangling_effects(
                            log=lambda m: self.emit('task_progress', {'task': 'autofix', 'log': m}))
                    except Exception as e:
                        logging.warning(f"[AUDIOFX] A hangeffekt-hivatkozások takarítása hibára futott: {e}", exc_info=True)
                        self.emit('task_progress', {'task': 'autofix', 'log':
                                  f'⚠️ A hangkimenetek beállításának ellenőrzése nem futott le ({e}).'})
                    self._autofix_stats_set('settle_done', True)
                    logging.info("[AUTOFIX] Záró ülepítő újraindítás: a lezárás és a jelentés a "
                                 "friss boot utáni, végleges állapoton fut le.")
                    gaps = getattr(self, '_autofix_search_gaps', None) or []
                    # Teljes volt a keresés -> a visszatérő láb NEM keres újra (2026-12-05: a
                    # fejlesztő gépén a lezáró láb 7,5 percig ugyanazt kereste, 0 eredménnyel).
                    # Hiányos kereséskor a következő láb újrapróbál (lent).
                    self._autofix_stats_set('settle_search_complete', not gaps)
                    if not gaps:
                        self._autofix_remove_leftover_virtual('autofix')
                    if gaps:
                        self.emit('task_progress', {'task': 'autofix', 'log': f'\n🔄 Ebben a körben nem települt driver, DE a keresés nem volt teljes ({"; ".join(gaps)}). Újraindítás - a következő kör újra megpróbálja.'})
                    else:
                        self.emit('task_progress', {'task': 'autofix', 'log': '\n🔄 Minden driver fent van. Egy utolsó újraindítás következik, hogy az eszközök véglegesen a helyükre álljanak - utána a gép KÉSZ.'})
                    self._schedule_autofix_resume('--resume-autofix')
                    self._reboot_or_cancel('Záró újraindulás felkészítve...')
                    return

                # ================================================================
                # ZÁRÓ ÚJRAKÖTŐ KÖR (2026-08-25, explicit user decision)
                #
                # "a lánc végén telibe ez fusson le és csak akkor legyen vége a láncnak ha
                # ez lefutott... amikor visszajovok a kavezasrol minden hibatlanul mukodjon
                # a fix utan egybol."
                #
                # MI A KÜLÖNBSÉG A _fix_driver_regressions-HÖZ KÉPEST (a kettő ÁTFED, de
                # egyik sem váltja ki a másikat - 2026-09-02-i pontosítás):
                #   * a regresszió-javítás kulcsa a fix ELŐTTI állapot: ami akkor gyári
                #     driveren futott és most alapdriveren van. Cserébe INGYEN VAN - a
                #     már úgyis következő ülepítő újraindításra ül rá, nem kér sajátot.
                #   * ez a kör a JELENLEGI állapotból dolgozik: minden alapdriveres eszköz,
                #     amihez VAN stage-elt gyári csomag a gépen (REBIND_ONLY_WITH_PACKAGE).
                #     Így elkapja azt is, ami a fix előtt IS alapdriveren futott - tehát
                #     regressziónak sosem látszana -, viszont EGY EXTRA ÚJRAINDÍTÁST kér.
                #   * amit CSAK a regresszió-javítás lát: az az eszköz, aminek a csomagját a
                #     lánc törölte és nem jött vissza semmi. Ott nincs mit rákötni, de a
                #     jelentés név szerint kimondja - ez a kör azt némán kihagyná.
                # Ugyanaz a mag fut, mint a kézi gombban
                # (app/gui/rebind.py: _rebind_sweep) - két külön példány előbb-utóbb más
                # eszközöket érintene, és a terepi naplóból nem lehetne megmondani, melyik
                # futott.
                #
                # A HELYE A LÁNCBAN: a záró ülepítő újraindítás UTÁN, a lezárás ELŐTT. Így
                # (a) a kör már a leülepedett gépen dönt arról, mi maradt alapdriveren,
                # (b) az általa eltávolított csomópontok a KÖVETKEZŐ indításkor derülnek fel
                #     újra (reboot nélkül a /remove-device semmit nem javít - Build 273),
                # (c) a záró egészség-jelentés és az összefoglaló így már a VÉGLEGES
                #     állapotról szól, nem egy félig szétszedett gépről.
                #
                # NEM TUD VÉGTELEN CIKLUST OKOZNI: a `rebind_done` jelző a lánc-állapotban
                # él (autofix_stats.json), ami túléli az újraindítást és a lánc elején
                # törlődik - tehát pontosan EGY plusz újraindítás lehet belőle.
                if not should_chain and not bool(self._autofix_stats_get('rebind_done')):
                    self._autofix_stats_set('rebind_done', True)
                    if self._autofix_closing_rebind():
                        return      # újraindulunk; a visszatérő láb zárja le a láncot
                    # Ha nem kellett eltávolítani egy csomópontot sem, nincs mire várni:
                    # ugyanebben a lábban megyünk tovább a lezárásra.
                # A "MINDEN LÉPÉS KÉSZ" CSAK akkor igaz, ha nem jön még egy láb. Korábban
                # a kör végén mindig kiment, majd közvetlenül utána a gép újraindult -
                # a felhasználó felé ez befejezett folyamat + váratlan reboot volt.
                # A HIÁNYOS KERESÉS NEM "KÉSZ" (2026-11-09): ha a záró láb WU-keresése elbukott
                # vagy a katalógus nem válaszolt, a lánc végigért, de a gép nincs bizonyítottan
                # feldriverezve - a 🎉 és a "SIKERESEN BEFEJEZŐDÖTT" ilyenkor néma hamis siker lenne.
                search_gaps = getattr(self, '_autofix_search_gaps', None) or []
                if not should_chain and not search_gaps:
                    self.emit('task_progress', {'task': 'autofix', 'log': '\n🎉 EZ A KÖR KÉSZ!'})
                if should_chain:
                    # A láb-statisztika a záró összefoglalóhoz ÉS a plafon számlálójához kell.
                    self._autofix_stats_add(installed_count)
                    if self._autofix_leg_count() >= AUTOFIX_MAX_INSTALL_LEGS:
                        should_chain = False
                        self.emit('task_progress', {'task': 'autofix', 'log': f'\n⚠️ Elértük a maximális újraindítás-számot ({AUTOFIX_MAX_INSTALL_LEGS} telepítő kör) - a lánc itt lezárul, hogy a gép ne induljon újra a végtelenségig.'})
                        if reboot_needed:
                            self.emit('task_progress', {'task': 'autofix', 'log': 'ℹ️ A rendszer még újraindítást igényel: a maradék driver a következő kézi újraindítás után lép életbe.'})

                if should_chain:
                    if wu_reset and installed_count == 0:
                        self.emit('task_progress', {'task': 'autofix', 'log': '\n🔄 Újraindítás a Windows Update resetje miatt - utána a következő kör újra keres.'})
                    elif reboot_needed and installed_count == 0:
                        self.emit('task_progress', {'task': 'autofix', 'log': '\n🔄 A rendszer újraindítást igényel a hátralévő driverek telepítéséhez!\nA folyamat az újraindulás után automatikusan folytatódik!'})
                    else:
                        self.emit('task_progress', {'task': 'autofix', 'log': f'\n🔄 EBBEN A KÖRBEN {installed_count} DRIVER TELEPÜLT!\nTovább láncolt hardverek aktiválásához újabb automatikus újraindítás szükséges!\nA rendszer az újraindulás után folytatja a szkennelést!'})

                    self._schedule_autofix_resume('--resume-autofix')

                    self._reboot_or_cancel('Újraindulás felkészítve...')
                    return
                else:
                    if installed_count > 0:
                        # Ide a láb-plafon miatt jutottunk (települt driver, de már nem
                        # indítunk újabb kört) - ne írjunk "nulla új drivert".
                        self.emit('task_progress', {'task': 'autofix', 'log': f'\n🎉 KÉSZ! Ebben a körben {installed_count} driver települt, a lánc lezárul.'})
                    elif search_gaps:
                        logging.error(f"[AUTOFIX] A lánc végigért, de a driver-keresés NEM volt teljes: {search_gaps}")
                        self.emit('task_progress', {'task': 'autofix', 'log': f'\n⚠️ A lánc végigért, de a driver-keresés NEM volt teljes: {"; ".join(search_gaps)}. Hogy minden driver fent van-e, azt NEM tudjuk.'})
                    else:
                        self.emit('task_progress', {'task': 'autofix', 'log': '\n🎉 KÉSZ! Nulla újonnan fellelt driver, a konfiguráció végigért.'})
                    self._run(["powershell", "-NoProfile", "-Command", 'Unregister-ScheduledTask -TaskName "DriverVarazsloResume" -Confirm:$false -ErrorAction SilentlyContinue'], ok_codes=(0, 1))  # 1: a feladat már nem létezik (idempotens duplatörlés)

                    # ZÁRÓ DriverStore-TAKARÍTÁS: a lánc alatt telepített driverek régi
                    # verzióinak eltakarítása (közös mag: dupdrivers_core.auto_cleanup_duplicates,
                    # a kézi takarító panel biztonsági szabályaival - hibája sosem
                    # akasztja meg a lánc lezárását, a core mindent elnyel).
                    if getattr(self, '_catalog_bus_reboot_pending', False):
                        # Csak a láb-plafonnál fordulhat elő: a hangkártya új drivere az újraindításig
                        # „nem használt régi verzió”-nak látszik (hwscan.py, kézi telepítés vége).
                        logging.warning("[AUDIOBUS] A duplikátum-takarítás kimarad: a hangbusz drivere újraindításra vár.")
                        self.emit('task_progress', {'task': 'autofix', 'log': '\nℹ️ A régi driver-verziók takarítása kimarad: az Intel hangbusz drivere újraindításra vár.'})
                    else:
                        self.emit('task_progress', {'task': 'autofix', 'log': '\n🧹 DriverStore-takarítás: elavult driver-verziók törlése...'})
                        dupdrivers_core.auto_cleanup_duplicates(
                            self._run,
                            lambda m: self.emit('task_progress', {'task': 'autofix', 'log': m}),
                            self._get_third_party_drivers)

                    # WI-FI ZÁRÓ CSERE: a törlésből védett RÉGI Wi-Fi driver kivezetése,
                    # ha az eszköz időközben újabbat kapott és a kapcsolat működik. Csak
                    # Wi-Fi módban van mit tennie, és szándékosan a duplikátum-takarítás
                    # UTÁN fut: az az azonos eredeti INF-nevű régi verziót amúgy is elviszi,
                    # ide már csak a gyártói NÉVVÁLTÁS esete marad (lásd a metódus doc-ját).
                    if getattr(self, '_autofix_wifi_mode', False):
                        try:
                            self._replace_old_wifi_driver('autofix')
                        except Exception as e:
                            logging.warning(f"[WIFI-SWAP] A régi Wi-Fi driver kivezetése nem sikerült (nem kritikus): {e}")

                    # ZÁRÓ ÖSSZEFOGLALÓ: lánc-szintű telepítés-szám + vissza nem került
                    # csomagok + maradék hibakódos eszközök. A pre_packages-t a stats-fájl
                    # TÖRLÉSE ELŐTT kell kiolvasni (_autofix_stats_total_and_clear utána
                    # már nem találná).
                    # A lánc INDULÁSÁNAK időbélyege - a stats-fájl TÖRLÉSE ELŐTT kell
                    # kiolvasni (_autofix_stats_total_and_clear utána már nem találná),
                    # ugyanaz a csapda, mint a pre_packages-nél.
                    chain_started = self._autofix_stats_get('chain_started')
                    chain_timer = self._autofix_stats_get('chain_timer')
                    pre_packages = self._autofix_stats_get('pre_packages') or []
                    # MÁSODIK KÖR a záró újraindítás UTÁN: az előző lábon eltávolított
                    # csomópontokat a Windows az imént derítette fel újra. Ami mégis
                    # alapdriveren maradt, azt itt még egyszer megpróbáljuk, és ami ezután
                    # sem megy, azt a jelentés név szerint kimondja.
                    pre_drivers = self._autofix_stats_get('pre_device_drivers') or {}
                    self._fix_driver_regressions(pre_drivers, 'autofix')
                    # Ugyanígy a stats-fájl TÖRLÉSE ELŐTT: a lánc alatt megtalált, de az
                    # eszköz által át nem vett katalógus-csomagok (lásd _emit_catalog_no_bind).
                    no_bind = self._autofix_stats_get('catalog_no_bind') or []
                    clock_note = self._autofix_stats_get('clock_fixed')
                    pre_working = self._autofix_stats_get('pre_working_devices')
                    pre_problem = self._autofix_stats_get('pre_problem_devices')
                    # A lánc alatt telepített driverek száma. VÁLTOZÓBA MENTVE, mert a
                    # `_autofix_stats_total_and_clear()` TÖRLI a stats-fájlt - egy második
                    # hívás már 0-t adna. A napló-feltöltés (lentebb) is ezt az értéket
                    # használja; korábban egy nem létező `chain_total` névre hivatkozott.
                    chain_total = self._autofix_stats_total_and_clear()
                    # A DRIVEREKHEZ TARTOZÓ STORE-ALKALMAZÁSOK (NVIDIA Vezérlőpult, Intel
                    # Graphics Command Center, Realtek Audio Console...) - 2026-09-27.
                    #
                    # A régi lépés CSAK az MDM UpdateScanMethod-ot futtatta: az a MÁR FENT
                    # lévő alkalmazásokat frissíti, hiányzót NEM telepít, és a visszatérési
                    # értékét sem nézte (mindig "✅ kész"). Közben a lánc SearchOrderConfig=0-t
                    # ír, ami a Windows "gyártói alkalmazások automatikus letöltése" kapcsolóját
                    # is kikapcsolja - vagyis a fix után a Windows SOHA nem rakta fel ezeket.
                    # Most a driverek INF-jéből kiolvassuk, mit kérnek, és a hiányzókat mi
                    # telepítjük (lásd app/storeapps_core.py). Az általános frissítés-keresés
                    # (update_all) MARAD, most már ellenőrzött visszatérési értékkel.
                    #
                    # Explicit user decision (Build 228): VÁRUNK rá, max 10 percig (a régi
                    # fire-and-forget Popen-t a kilépéskori taskkill kilőtte) - ezt a
                    # run_store_update_scan saját időkorlátja tartja.
                    #
                    # 2026-12-23 (explicit user decision: *„végigvárjuk a fix végén hogy felmenjen
                    # mindne ilyen app … es csak utana lenne kész a fix”*): az ÖSSZEFOGLALÓ ELŐTT
                    # fut, folyamatsávval, és ha valamelyik nem ment fel, a záró verdikt kimondja.
                    store_gap = storeapps_core.report_gap(
                        self._sync_driver_store_apps('autofix', update_all=True))
                    self._autofix_overlays_restore()
                    self._emit_autofix_summary(chain_total,
                                               pre_packages=pre_packages, no_bind=no_bind,
                                               clock_note=clock_note, search_gaps=search_gaps,
                                               pre_working=pre_working, pre_problem=pre_problem)
                    
                    # ZÁRÓ WINDOWS UPDATE-ÁLLAPOT (a fix indításakor bepipálható választás).
                    # A lánc ALATT a WU mindenképp szüneteltetve van - enélkül a Windows a
                    # lábak között a hátunk mögött telepítene drivereket, és pont az általunk
                    # felrakott, koherens készletet írná felül. A kérdés csak az, hogy a gépet
                    # MILYEN állapotban adjuk vissza. Bepipálva ~10 év szünet (a bolt
                    # alapértelmezése); kipipálatlanul 1 HÉT (2026-11-24, explicit user decision:
                    # *„olyan ne legyen h instant folytassa a végén”* - eddig azonnal feloldotta).
                    # Mindkét esetben MOSTANTÓL számolva, visszaolvasva.
                    # A DRIVER-TILTÁS ETTŐL FÜGGETLENÜL ÉRVÉNYBEN MARAD, és ezt ki KELL
                    # mondani. A _disable_wu_sync() minden lezáráskor lefut
                    # (SearchOrderConfig=0 + ExcludeWUDriversInQualityUpdate=1), tehát a
                    # frissen felrakott driverkészletet a WU akkor sem írja felül, ha a
                    # technikus a szüneteltetést kivette. E nélkül a sor nélkül a képernyő
                    # azt sugallná, hogy a pipa kivételével a gép "teljesen normál" WU-val
                    # megy vissza - pedig a driver-ág továbbra is zárva van.
                    long_pause = getattr(self, '_autofix_wu_pause', True)
                    days = (wusettings_core.AUTOFIX_WU_PAUSE_DAYS if long_pause
                            else wusettings_core.AUTOFIX_WU_PAUSE_SHORT_DAYS)
                    try:
                        end = wusettings_core.pause_for_days(days, extend=False)
                    except Exception as e:
                        logging.warning(f"[AUTOFIX] A záró WU-szünet beírása kivétellel bukott: {e}", exc_info=True)
                        end = None
                    if end:
                        logging.info(f"[AUTOFIX] Záró WU-állapot: {days} nap szünet, {end}-ig "
                                     f"(a dialóguson {'bepipálva' if long_pause else 'nem volt bepipálva'}).")
                        self.emit('task_progress', {'task': 'autofix', 'log':
                                  f'ℹ️ A Windows Update szüneteltetve ~10 évig ({end[:10]}-ig) - a Beállítások > Windows Update alatt egy kattintással folytatható.'
                                  if long_pause else
                                  f'⏸️ A Windows Update 1 hétig szünetel ({end[:10]}-ig), utána magától folytatódik - a frissen driverezett gép így nem kezd azonnal frissíteni.'})
                    else:
                        # A driverek fent vannak, de a választástól eltérő állapotot ki KELL mondani.
                        left = wusettings_core.wu_paused_until()
                        logging.error(f"[AUTOFIX] A záró WU-szünet ({days} nap) NEM íródott be; visszaolvasva: {left}.")
                        self.emit('task_progress', {'task': 'autofix', 'log':
                                  f"⚠️ A záró WU-szünet ({'~10 év' if long_pause else '1 hét'}) NEM íródott be - a registry szerint "
                                  f"{('szüneteltetve ' + left[:10] + '-ig') if left else 'NINCS szüneteltetve'}. A Beállítások > Windows Update alatt állítható."})
                    self.emit('task_progress', {'task': 'autofix', 'log': 'ℹ️ A Windows Update DRIVERT a szünet után sem telepít (ez a védelem a szüneteltetéstől függetlenül marad érvényben, hogy a most felrakott driverkészlet ne íródjon felül).'})

                    try:
                        if search_gaps:
                            self.emit('task_progress', {'task': 'autofix', 'log':
                                      f'\n⚠️ A FOLYAMAT VÉGIGÉRT, DE NEM TELJES: {"; ".join(search_gaps)}.\n'
                                      f'👉 TEENDŐ: ellenőrizd az internetkapcsolatot és a gép dátumát/idejét, majd futtasd újra '
                                      f'az 1 kattintásos fixet (vagy egy szkennelést a "Driver Keresés és Telepítés" menüben).'})
                        elif store_gap:
                            self.emit('task_progress', {'task': 'autofix', 'log':
                                      f'\n⚠️ A FOLYAMAT VÉGIGÉRT, a driverek fent vannak, DE {store_gap}.\n'
                                      f'👉 TEENDŐ: "Driver Keresés és Telepítés" menü → 🛍️ Driver-alkalmazások telepítése.'})
                        else:
                            self.emit('task_progress', {'task': 'autofix', 'log': '\nA FOLYAMAT SIKERESEN BEFEJEZŐDÖTT!'})
                    except Exception as e:
                        logging.debug(f"[AUTOFIX] Záró emit sikertelen (ablak már bezárva?): {e}")

                    # A TELJES LÁNC IDEJE. A modál addig csak az AKTUÁLIS LÁB idejét
                    # mutatta (a számláló minden lábon nullázódik), ami félrevezető: a
                    # technikus 4 újraindításnyi munka után "6 perc"-et olvasott. Ezt
                    # csak ITT, a lánc tényleges végén írjuk ki.
                    # ÓRAUGRÁS-BIZTOSAN (2026-09-28, terepen, Build 344): a falióra-kivonás
                    # egy visszaugró órán -5755 mp-et adott, és a technikus SEMMILYEN időt nem
                    # kapott. Most a lábak monotonic órája + az uptime-mal ellenőrzött
                    # újraindulások összege; a falióra csak egy régebbi build indította lánc
                    # tartaléka.
                    leg_t0 = getattr(self, '_chain_leg_t0', None)
                    cur_leg = (time.monotonic() - leg_t0) if leg_t0 is not None else 0.0
                    total_s, becsult = chain_total_seconds(chain_timer, cur_leg)
                    if total_s is not None and 0 < total_s <= CHAIN_TIME_MAX_SECONDS:
                        chain_time = ('kb. ' if becsult else '') + format_duration_hu(total_s)
                        ok_time = True
                        wall_txt, wall_ok = chain_duration_text(chain_started)
                        logging.info(f"[AUTOFIX-IDŐ] A lánc teljes ideje: {chain_time} (munka "
                                     f"{float(chain_timer.get('work_s') or 0) + cur_leg:.0f} mp + "
                                     f"{chain_timer.get('reboots', 0)} újraindulás "
                                     f"{float(chain_timer.get('gap_s') or 0):.0f} mp; becsült: {becsult}; "
                                     f"falióra szerint: {wall_txt if wall_ok else 'nem megbízható'}).")
                    else:
                        chain_time, ok_time = chain_duration_text(chain_started)
                    if ok_time:
                        megj = (' - egy újraindulás ideje nem volt pontosan mérhető (vagy a rendszeróra '
                                'ugrott, vagy a gép közben ki volt kapcsolva / többször indult / másik '
                                'rendszert futtatott), ezért azt a gép bekapcsolási idejéből becsültük'
                                if chain_time.startswith('kb.') else '')
                        self.emit('task_progress', {'task': 'autofix', 'log': f'\n⏱️ A teljes AutoFix {chain_time} alatt futott le (az indítástól, az újraindításokkal együtt{megj}).'})
                        logging.info(f"[AUTOFIX] A lánc teljes ideje: {chain_time}.")
                    else:
                        logging.warning("[AUTOFIX-IDŐ] A lánc teljes ideje nem állapítható meg (nincs mérés, "
                                        "és a falióra sem megbízható).")

                    # NAPLÓ FELTÖLTÉSE A BOLT DRIVE-JÁRA (explicit user decision, 2026-08-26).
                    # Ennek a projektnek a hibajelentése maga a napló, és pont akkor marad el,
                    # amikor a legfontosabb lenne: mire kiderül, hogy valami furcsa volt, a gép
                    # már az ügyfélnél van. SZÁNDÉKOSAN ITT, a lánc legvégén: így a feltöltött
                    # napló a záró jelentést és a teljes időt IS tartalmazza. A hibája sosem
                    # akaszthatja meg a lezárást (a upload_logs mindent elnyel), és a napló a
                    # gépen is ott marad - ez csak másolat.
                    # A KÖZÖS segédfüggvény (app/gui/logs.py: upload_run_log). 2026-09-03-ig
                    # itt egy beágyazott másolat állt; amikor a kézi telepítés is megkapta a
                    # feltöltést, ugyanez a nyolc sor HARMADSZOR készült volna el - ezért
                    # kikerült egy helyre. Mindenki ugyanazt a `self`-et használja.
                    self.upload_run_log(
                        'autofix',
                        f"1 KATTINTÁSOS FIX - {chain_total} driver telepítve, "
                        f"{chain_time or 'ismeretlen idő'}"
                        + (' - A KERESÉS NEM VOLT TELJES' if search_gaps else ''))
                    self.emit('task_complete', {'task': 'autofix',
                                                'status': ('❌ Végigért, de a driver-keresés NEM volt teljes'
                                                           if search_gaps else
                                                           f'⚠️ A driverek fent vannak, de {store_gap}'
                                                           if store_gap else 'Teljesen befejezve'),
                                                'chain_time': chain_time})
                    if not getattr(self, 'resume_mode', False):
                        time.sleep(1)
                        self.emit('ask_reboot', None)

            except Exception as e:
                # A 0. lépés elején beregisztrált összeomlás-biztosító feladat (lásd ott)
                # csak a VÁRATLAN leállásra szól. Ha a láb hibával vagy megszakítással ér
                # véget, a lánc itt lezárul - e nélkül a gép a következő bejelentkezéskor
                # magától nekiállna a telepítő lábnak egy olyan folyamat után, amit a
                # felhasználó épp leállított (vagy ami hibára futott).
                try:
                    self._run(["powershell", "-NoProfile", "-Command",
                               'Unregister-ScheduledTask -TaskName "DriverVarazsloResume" -Confirm:$false -ErrorAction SilentlyContinue'],
                              ok_codes=(0, 1))  # 1: már nem létezik - idempotens
                except Exception as ue:
                    logging.warning(f"[AUTOFIX] A folytató feladat törlése sikertelen a hiba-ágon: {ue}")
                # A lánc itt lezárul: amit a fix letiltott (RTSS/Afterburner), az visszakapcsol.
                self._autofix_overlays_restore()
                if str(e) == "Magyar_Megszakit_Flag":
                    self.emit('task_error', {'task': 'autofix', 'error': 'Felhasználó által megszakítva.'})
                else:
                    logging.error(f"[AUTOFIX] Hiba: {e}", exc_info=True)
                    self.emit('task_error', {'task': 'autofix', 'error': str(e)})
                    
        self._safe_thread('autofix', worker)
