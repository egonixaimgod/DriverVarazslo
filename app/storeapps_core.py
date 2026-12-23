# -*- coding: utf-8 -*-
"""A DRIVEREKHEZ TARTOZÓ MICROSOFT STORE-ALKALMAZÁSOK SZINKRONJA (2026-09-27).

MIÉRT KELL EZ EGYÁLTALÁN - mért tény, nem feltevés:
  A modern (DCH) driverek a vezérlőpultjukat NEM a csomagban hozzák, hanem az INF-ben
  KÉRIK a Store-ból (Hardware Support App). Az INF-ben ez így néz ki (élőben kiolvasva
  a fejlesztői gép NVIDIA display-INF-jéből, oem9.inf):

      AddSoftware = NVIDIACorp.NVIDIAControlPanel, 0, nv_store_software_CPL_install64
      [nv_store_software_CPL_install64]
      SoftwareType = 2
      SoftwareVersion = 8.1.944.0
      SoftwareID = pfn://NVIDIACorp.NVIDIAControlPanel_56jybvy8sckqj

  Ezt a Windows MAGÁTÓL csak akkor telepíti, ha az "Eszköztelepítési beállítások"
  engedik a gyártói alkalmazások letöltését - a lánc viszont `SearchOrderConfig=0`-t ír
  (wusettings_core), ami PONTOSAN ezt a kapcsolót kapcsolja ki (szándékosan: különben a
  WU a lábak közt felülírná a driverkészletet). Vagyis a fix után a Windows SOHA nem
  rakja fel ezeket - ha mi nem, senki. A régi záró lépés (MDM UpdateScanMethod) csak a
  MÁR FENT LÉVŐ alkalmazásokat frissíti, hiányzót nem telepít, és a visszatérési
  értékét sem nézte (mindig "✅ kész"-t írt).

A LÁNC:
  1. a jelen lévő eszközök által HASZNÁLT INF-ekből kiolvassuk a SoftwareType=2 bejegyzéseket
     (csomagnév = PFN + minimális verzió);
  2. a PFN-t a Store saját katalógusából termékazonosítóra fordítjuk
     (displaycatalog.mp.microsoft.com, mérve 202 ms, NVIDIA -> 9NF8H0H7WMLT);
  3. telepítés/frissítés: elsőként `winget --source msstore` (mérve 0,5 mp egy naprakész
     alkalmazásra), tartalékként a Windows saját Store-telepítő API-ja (AppInstallManager,
     WinRT) - friss Windowson a winget alias még nem feltétlenül regisztrált;
  4. A VERDIKT A VISSZAOLVASÁS: Get-AppxPackage szerint fent van-e, a kért verzióval.
     A winget/Store visszatérési kódja csak tájékoztató.

A FOLYAMATSÁV (2026-12-23, explicit user decision: „real time latom h mennyi a letoltesi
sebesseg hanyadik appnal tart es hol tart overall … es csak utana lenne kész a fix"): a winget
csendes módban semmit nem ír ki menet közben, a Windows Store telepítési sora viszont
(AppInstallManager.AppInstallItems) megmondja a letöltött bájtot, a méretet és a százalékot,
bárki indította is a telepítést. A `StoreQueueMonitor` egy külön, CSAK OLVASÓ PowerShellben
másodpercenként lekérdezi, a `StoreProgress` ebből számol sebességet és teljes százalékot. A
telepítés útja ettől nem változott: ha a figyelő nem indul, a sáv alkalmazásonként lép.

A modul semmit nem töröl és semmit nem kapcsol ki - csak telepít."""
import json
import logging
import os
import re
import subprocess
import threading
import time
from collections import deque

from app import wu_core
from app.common import ps_force_utf8

STORE_CATALOG_LOOKUP_URL = ('https://displaycatalog.mp.microsoft.com/v7.0/products/lookup'
                            '?alternateId=PackageFamilyName&Value={pfn}&market=US'
                            '&languages=en-US&fieldsTemplate=Details')
WINGET_TIMEOUT = 600          # egy alkalmazás telepítése legfeljebb ennyi mp
APPINSTALL_TIMEOUT = 600      # a WinRT-tartalék ugyanennyit kap
STORE_UPDATE_SCAN_TIMEOUT = 600
STORE_WAIT_STALL = 300        # mp változás nélkül: a háttérben futó letöltést nem várjuk tovább
STORE_WAIT_MAX = 1800         # mp: egy alkalmazás háttér-letöltésére legfeljebb ennyit várunk

# A DRIVER-ALKALMAZÁS ASZTALI (KLASSZIKUS) VÁLTOZATA (2026-11-29, a fejlesztő gépe, ASRock
# B550 + RX 6600, Build 442): a WU-s AMD-driver INF-je a Store-os "AMD Radeon Software"-t
# kéri, a gépen viszont a gyártói telepítővel feltett klasszikus Adrenalin (AMD Software
# 26.11.2) volt - a program "HIÁNYZIK"-nak vette, feltette a Store-osat is, és a jobb klikkes
# menüben két "AMD Software: Adrenalin Edition" lett. Ha az asztali változat fent van, a
# Store-ost nem telepítjük (a már fent lévő Store-ost nem bántjuk). CSAK MÉRT esetet vegyél
# fel: {PFN-előtag (kisbetű): (név, [fájl a %ProgramFiles% stb. alatt])}.
DESKTOP_EQUIVALENTS = {
    'advancedmicrodevicesinc-2.amdradeonsoftware_': (
        'AMD Software: Adrenalin Edition (asztali)',
        [r'%ProgramFiles%\AMD\CNext\CNext\RadeonSoftware.exe']),
}


def desktop_equivalent(pfn, exists=os.path.exists):
    """A Store-alkalmazás asztali megfelelője, ha fent van: (név, útvonal), különben None."""
    key = (pfn or '').lower()
    for elotag, (nev, utak) in DESKTOP_EQUIVALENTS.items():
        if key.startswith(elotag):
            for ut in utak:
                teljes = os.path.expandvars(ut)
                if exists(teljes):
                    return nev, teljes
    return None

# winget-kódok (APPINSTALLER_CLI_ERROR_*), amik NEM hibák: "nincs újabb" / "már fent van".
# ELŐJEL NÉLKÜLI alakban tároljuk, és az összehasonlítás előtt a kódot is arra hozzuk:
# a Python subprocess a Windows DWORD-ot ELŐJEL NÉLKÜL adja (mérve: 2316632107), a
# PowerShell $LASTEXITCODE viszont előjelesen (-1978335189). Az első változat csak az
# előjeles alakot ismerte, és egy naprakész alkalmazást hibának vett - majd a tartalék úton
# fölöslegesen újratelepítette (élő teszt fogta meg, 2026-09-27).
WINGET_UPTODATE_CODES = {
    0x8A15002B,   # UPDATE_NOT_APPLICABLE (mérve: naprakész alkalmazásra)
    0x8A150061,   # PACKAGE_ALREADY_INSTALLED
}


# Store-hibakódok magyarázata. CSAK MÉRT kód kerül ide (kitalált jelentés nem):
STORE_ERROR_TEXT = {
    # 2026-09-27, mindkét úton (winget + AppInstallManager) ugyanez: a Realtek Audio
    # Console-t egy olyan gépre kértük, aminek a Realtek-drivere NEM deklarálja. A
    # gyártói támogató-alkalmazásokat (HSA) a Store csak a hozzájuk tartozó driverrel
    # rendelkező gépre engedi.
    '0x803FB005': 'a Store szerint ez az alkalmazás erre a gépre nem telepíthető '
                  '(a gyártó csak a hozzá tartozó driverrel engedi)',
    # 2026-12-23, HP 830 G8, 80 mp-cel a bejelentkezés után (WU_E_SERVICE_STOP); 5 mp-cel később a Store
    # frissítés-keresése már hibátlanul futott.
    '0x8024001E': 'a Windows Update szolgáltatás épp leállt vagy újraindult (átmeneti hiba)',
}

# Átmeneti Store-hiba: ugyanaz a kérés kis várakozás után átmehet. Csak mért kód kerül ide.
STORE_TRANSIENT_CODES = ('0x8024001E',)
STORE_RETRY_WAITS = (15, 30, 45)      # mp az egyes próbák előtt
# Végleges elutasítás: erre a gépre a Store nem engedi, újrapróbálni fölösleges.
STORE_FINAL_CODES = ('0x803FB005',)

# A winget a Store-forrást ezen a gépen nem tudja megnyitni (0x8A15005E: a szerver tanúsítványa nem az,
# amit ez a winget-változat vár; HP 830 G8, mind a 4 alkalmazásra). Nem az alkalmazás hibája, tehát a
# többinél is ez jönne: a futás végéig a Windows saját Store-API-ja dolgozik. A tanúsítvány-ellenőrzést
# kikapcsolni tilos.
WINGET_SOURCE_BROKEN_CODES = {0x8A15005E}


def store_error_text(detail):
    m = re.search(r'0x[0-9A-Fa-f]{8}', detail or '')
    if m:
        txt = STORE_ERROR_TEXT.get('0x' + m.group(0)[2:].upper())
        if txt:
            return f"{txt} [{m.group(0)}]"
    return (detail or '')[:160]


def _u32(rc):
    try:
        return int(rc) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return None

_SECTION_RE = re.compile(r'^\s*\[([^\]]+)\]\s*$')
_PFN_RE = re.compile(r'pfn://\s*([A-Za-z0-9][A-Za-z0-9.\-]*_[a-z0-9]{13})', re.I)


def _split_sections(text):
    sections, cur = {}, None
    for line in (text or '').splitlines():
        line = line.split(';', 1)[0]
        m = _SECTION_RE.match(line)
        if m:
            cur = m.group(1).strip().lower()
            sections.setdefault(cur, [])
            continue
        if cur is not None and line.strip():
            sections[cur].append(line.strip())
    return sections


def _kv(line):
    if '=' not in line:
        return None, None
    k, v = line.split('=', 1)
    return k.strip().lower(), v.strip().strip('"').strip()


# `[<DDInstall>(.NT<arch>).Software]` - a Windows ezt a szakaszt a modell-sor DDInstall-jához
# fűzi; benne `AddSoftware = név, jelzők, telepítő-szakasz`.
_SOFTWARE_SECTION_RE = re.compile(r'^(.+?)(?:\.nt(?:x86|amd64|ia64|arm|arm64)?)?\.software$', re.I)


def _applicable_install_sections(sections, hwid_sets):
    """Az INF azon `AddSoftware` telepítő-szakaszai, amelyeket a Windows egy JELEN LÉVŐ
    eszközre végrehajtana: modell-sor (illeszkedő azonosító) -> DDInstall -> .Software ->
    AddSoftware. Visszatérés: szakasznév-halmaz, vagy None, ha nem dönthető el (nincs
    AddSoftware-hivatkozás, vagy egy modell-sor sem illik - ilyenkor a hívó a régi,
    "minden szakasz" módon dönt, és ezt naplózza)."""
    by_ddinstall = {}
    for name, lines in sections.items():
        m = _SOFTWARE_SECTION_RE.match(name)
        if not m:
            continue
        for line in lines:
            k, v = _kv(line)
            if k == 'addsoftware':
                parts = [p.strip().strip('"').lower() for p in v.split(',')]
                if len(parts) >= 3 and parts[2]:
                    by_ddinstall.setdefault(m.group(1).lower(), set()).add(parts[2])
    if not by_ddinstall:
        return None
    models = set()
    for line in sections.get('manufacturer', []):
        _k, v = _kv(line)
        if v:
            models.add(v.split(',')[0].strip().lower())
    ids = [h for s in hwid_sets for h in s]
    matched = set()
    for name, lines in sections.items():
        if not any(name == mdl or name.startswith(mdl + '.') for mdl in models):
            continue
        for line in lines:
            _k, v = _kv(line)
            fields = [f.strip() for f in (v or '').split(',')]
            if len(fields) < 2:
                continue
            if any(wu_core._hwid_matches(f, h) for f in fields[1:] if f for h in ids):
                matched.add(fields[0].lower())
    if not matched:
        return None
    return {sec for dd in matched for sec in by_ddinstall.get(dd, ())}


def parse_inf_store_apps(text, hwid_sets=None):
    """Egy INF szövegéből a Store-alkalmazás igények: [{'pfn', 'min_version'}].

    Szekciónként dolgozik: egy AddSoftware-szekció SoftwareType=2-vel és pfn:// ID-vel
    egy igény. A SoftwareType=1 (a csomagban hozott telepítő) nem ide tartozik - azt a
    Windows a driver telepítésekor maga futtatja. Tiszta függvény.

    `hwid_sets` (a jelen lévő eszközök azonosítói): CSAK a gép eszközére illő modell-sor
    alkalmazásai számítanak (2026-12-03, terep: Lenovo 20X4, Build 447 - a Dolby Extension
    INF modellenként más-más Dolby-alkalmazást kér, a program mind a 9-et feltette, a
    gépre csak a "Dolby Audio Premium" illett, és az már fent is volt)."""
    sections = _split_sections(text)
    allowed = _applicable_install_sections(sections, hwid_sets) if hwid_sets else None
    out = {}
    for _name, lines in sections.items():
        if allowed is not None and _name not in allowed:
            continue
        kv = {}
        for line in lines:
            k, v = _kv(line)
            if k:
                kv[k] = v
        if kv.get('softwaretype', '').strip() != '2':
            continue
        m = _PFN_RE.search(kv.get('softwareid', ''))
        if not m:
            continue
        pfn = m.group(1)
        ver = kv.get('softwareversion', '').strip()
        key = pfn.lower()
        prev = out.get(key)
        if not prev or version_tuple(ver) > version_tuple(prev['min_version']):
            out[key] = {'pfn': pfn, 'min_version': ver}
    return list(out.values())


def version_tuple(v):
    try:
        return tuple(int(x) for x in re.findall(r'\d+', v or '')[:4])
    except Exception:
        return ()


def version_ok(installed, required):
    """A telepített verzió eléri-e a kértet. Kért verzió nélkül a jelenlét elég."""
    if not required:
        return bool(installed)
    return bool(installed) and version_tuple(installed) >= version_tuple(required)


_SWTYPE_MARKERS = (b'softwaretype', 'softwaretype'.encode('utf-16-le'))


def _mentions_software_type(path):
    """Gyors előszűrő: van-e egyáltalán 'SoftwareType' a fájlban (UTF-16 is). Mérve: 19 INF /
    5,8 MB = 0,02 mp, tehát egy nagy DriverStore-ral is olcsó."""
    try:
        with open(path, 'rb') as f:
            b = f.read().lower()
    except OSError:
        return False
    return any(m in b for m in _SWTYPE_MARKERS)


def collect_required_store_apps(published_infs, inf_dir=None, present_hwid_sets=None):
    """A gép driverei által KÉRT Store-alkalmazások, PFN szerint összevonva:
    {pfn_lower: {'pfn', 'min_version', 'infs': [...]}}.

    KÉT FORRÁS, mert az egyik vak (2026-09-27):
      1. `published_infs`: a jelen lévő eszközök FŐ (function) driverei - ezt adja a
         Win32_PnPSignedDriver. Csakhogy az EXTENSION INF-eket nem nevezi meg (CLAUDE.md:
         "only ever names a device's FUNCTION driver"), a gyártók pedig a vezérlőpultjukat
         jellemzően pont az extension INF-ben kérik.
      2. `present_hwid_sets` (ha megadták): MINDEN telepített gyári INF, amelyik Store-
         alkalmazást kér ÉS a hardver-azonosítói illeszkednek egy jelen lévő eszközre. Így
         az extension/komponens INF is számít, egy korábbi gépről ottmaradt INF (vándorló
         teszt-lemez!) viszont nem."""
    inf_dir = inf_dir or os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'INF')
    pubs = {p.lower() for p in (published_infs or [])}
    candidates = set(pubs)
    if present_hwid_sets:
        try:
            candidates |= {f.lower() for f in os.listdir(inf_dir)
                           if f.lower().startswith('oem') and f.lower().endswith('.inf')}
        except OSError as e:
            logging.warning(f"[STOREAPP] Az INF-mappa nem olvasható ({inf_dir}): {e}")
    req = {}
    skipped_foreign = []
    for pub in sorted(candidates):
        path = os.path.join(inf_dir, pub)
        if not os.path.isfile(path) or not _mentions_software_type(path):
            continue
        try:
            text = wu_core._read_text_best_effort(path)
            apps = parse_inf_store_apps(text, present_hwid_sets)
            if present_hwid_sets and len(apps) != len(parse_inf_store_apps(text)):
                logging.info(f"[STOREAPP] {pub}: az INF több Store-alkalmazást ismer, a gép eszközére "
                             f"illő modell-sor ezeket kéri: {[a['pfn'] for a in apps]}")
        except Exception as e:
            logging.debug(f"[STOREAPP] {pub} nem értelmezhető: {e}")
            continue
        if not apps:
            continue
        if pub not in pubs:
            ids = wu_core.extract_inf_hardware_ids(text)
            hit = any(wu_core._hwid_matches(i, h) for i in ids
                      for s in present_hwid_sets for h in s)
            if not hit:
                skipped_foreign.append(pub)
                continue
            logging.info(f"[STOREAPP] {pub}: nem fő driver, de egy jelen lévő eszközre illik "
                         f"(extension/komponens) - a kért alkalmazásai számítanak.")
        for a in apps:
            k = a['pfn'].lower()
            cur = req.setdefault(k, {'pfn': a['pfn'], 'min_version': a['min_version'], 'infs': []})
            if version_tuple(a['min_version']) > version_tuple(cur['min_version']):
                cur['min_version'] = a['min_version']
            cur['infs'].append(pub)
    if skipped_foreign:
        logging.info(f"[STOREAPP] Store-alkalmazást kérő, de a gép egyetlen eszközére sem illő "
                     f"(más gépről maradt) INF-ek - kihagyva: {skipped_foreign}")
    return req


INSTALLED_APPX_PS = (
    "$ErrorActionPreference='SilentlyContinue'; "
    "@(Get-AppxPackage | Select-Object PackageFamilyName,Version) | ConvertTo-Json -Compress; "
    "'DONE'")


def installed_store_apps(run):
    """{pfn_lower: verzió} a jelenlegi felhasználóra. Hiba esetén None (a nemtudás
    nem üres lista: egy üres halmaz azt állítaná, hogy semmi nincs fent)."""
    try:
        res = run(['powershell', '-NoProfile', '-Command', INSTALLED_APPX_PS],
                  encoding='utf-8', timeout=120)
        out = (getattr(res, 'stdout', '') or '').strip()
        if 'DONE' not in out:
            logging.warning(f"[STOREAPP] Az alkalmazás-lista lekérdezése nem futott végig "
                            f"(rc={getattr(res, 'returncode', '?')}).")
            return None
        body = out.rsplit('DONE', 1)[0].strip()
        data = json.loads(body) if body else []
        if isinstance(data, dict):
            data = [data]
        apps = {}
        for d in data:
            pfn = (d.get('PackageFamilyName') or '').lower()
            if pfn:
                v = str(d.get('Version') or '')
                if version_tuple(v) >= version_tuple(apps.get(pfn, '')):
                    apps[pfn] = v
        if not apps:
            logging.warning("[STOREAPP] Az alkalmazás-lista ÜRES - ez hiba, nem eredmény.")
            return None
        return apps
    except Exception as e:
        logging.warning(f"[STOREAPP] Az alkalmazás-lista lekérdezése elhasalt: {e}")
        return None


def lookup_store_product(pfn, fetch):
    """PFN -> (termékazonosító, cím) a Store katalógusából. Nincs ilyen termék: (None, '').
    A lekérdezés két próbára is elhasalt: (None, None) - ez nem "nincs ilyen alkalmazás".
    `fetch(url) -> str` (a hívó a közös, régi-Windows-barát letöltőt adja)."""
    for proba in range(2):
        try:
            txt = fetch(STORE_CATALOG_LOOKUP_URL.format(pfn=pfn))
            data = json.loads(txt or '')
        except Exception as e:
            logging.warning(f"[STOREAPP] A Store-katalógus lekérdezése elhasalt ({pfn}, {proba + 1}/2): {e}")
            if proba == 0:
                time.sleep(3)
            continue
        for p in data.get('Products') or []:
            pid = p.get('ProductId')
            if pid:
                title = ''
                lp = p.get('LocalizedProperties') or []
                if lp:
                    title = lp[0].get('ProductTitle') or ''
                return pid, title
        logging.warning(f"[STOREAPP] A Store katalógusában nincs termék ehhez: {pfn}")
        return None, ''
    return None, None


# ---------------------------------------------------------------- a Store telepítési sora

STORE_STATE_TEXT = {
    'Pending': 'várakozik', 'Starting': 'indul', 'AcquiringLicense': 'licenc lekérése',
    'Downloading': 'letöltés', 'ReadyToDownload': 'letöltésre vár', 'RestoringData': 'adatok visszaállítása',
    'Installing': 'telepítés', 'Completed': 'kész', 'Canceled': 'megszakítva', 'Error': 'hiba',
    'Paused': 'szünetel', 'PausedLowBattery': 'szünetel: alacsony az akku',
    'PausedWiFiRecommended': 'szünetel: Wi-Fi-re vár', 'PausedWiFiRequired': 'szünetel: Wi-Fi-re vár',
}
STORE_FINAL_STATES = ('Completed', 'Canceled', 'Error')


def build_store_queue_ps(parent_pid):
    """A Store telepítési sorának CSAK OLVASÓ figyelője. Sor-protokoll, másodpercenként:
    tételenként `Q|<PFN>|<termék>|<állapot>|<százalék>|<letöltött bájt>|<méret>`, a kör végén
    `T|<eltelt ms>`; hibánál `QERR|<szöveg>`. A program kilépése után magától leáll."""
    return (
        "$ErrorActionPreference='Stop'\n"
        "try {\n"
        "$null=[Windows.ApplicationModel.Store.Preview.InstallControl.AppInstallManager,"
        "Windows.ApplicationModel.Store.Preview,ContentType=WindowsRuntime]\n"
        "$m = New-Object Windows.ApplicationModel.Store.Preview.InstallControl.AppInstallManager\n"
        "$sw = [Diagnostics.Stopwatch]::StartNew()\n"
        "while ($sw.Elapsed.TotalHours -lt 3) {\n"
        f"  if (-not (Get-Process -Id {int(parent_pid)} -ErrorAction SilentlyContinue)) {{ break }}\n"
        "  foreach ($i in $m.AppInstallItems) {\n"
        "    try { $s = $i.GetCurrentStatus()\n"
        "      'Q|{0}|{1}|{2}|{3}|{4}|{5}' -f $i.PackageFamilyName, $i.ProductId, $s.InstallState, "
        "[int]$s.PercentComplete, [uint64]$s.BytesDownloaded, [uint64]$s.DownloadSizeInBytes } catch {}\n"
        "  }\n"
        "  'T|' + $sw.ElapsedMilliseconds\n"
        "  Start-Sleep -Milliseconds 1000\n"
        "}\n"
        "} catch { 'QERR|' + $_.Exception.Message }\n")


def parse_queue_line(line):
    """Egy `Q|…` sor -> {'pfn','pid','state','pct','bytes','size'}, bármi másra None."""
    parts = (line or '').strip().split('|')
    if len(parts) != 7 or parts[0] != 'Q':
        return None
    try:
        return {'pfn': parts[1].lower(), 'pid': parts[2].upper(), 'state': parts[3],
                'pct': int(parts[4]), 'bytes': int(parts[5]), 'size': int(parts[6])}
    except ValueError:
        return None


def _same_app(rec, pfn, pid):
    return bool((pfn and rec['pfn'] == pfn.lower()) or (pid and rec['pid'] == pid.upper()))


class StoreQueueMonitor:
    """A Store telepítési sorának figyelője külön folyamatban. `on_tick(ms, tételek)`-et hív
    körönként, az `item()` a legutóbbi kör szerinti állapotot adja (None = nincs a sorban)."""

    def __init__(self, on_tick):
        self._on_tick, self._proc, self._items, self._ticks = on_tick, None, [], 0

    def start(self):
        cmd, _utf8 = ps_force_utf8(['powershell', '-NoProfile', '-Command', build_store_queue_ps(os.getpid())])
        logging.info("[STOREAPP] A Store telepítési sorának figyelése indul (csak olvas).")
        self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                                      creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        threading.Thread(target=self._read, daemon=True, name='store-queue').start()

    def _read(self):
        try:
            kor = []
            for line in self._proc.stdout:
                rec = parse_queue_line(line)
                if rec:
                    kor.append(rec)
                elif line.startswith('T|'):
                    self._items, kor = kor, []
                    self._ticks += 1
                    self._on_tick(int(line[2:].strip() or 0), self._items)
                elif line.strip():
                    logging.warning(f"[STOREAPP] A Store-sor figyelője ezt írta: {line.strip()[:300]}")
        except Exception as e:
            logging.warning(f"[STOREAPP] A Store-sor figyelése megszakadt: {e}", exc_info=True)
        finally:
            self._items = []

    def item(self, pfn, pid):
        return next((r for r in self._items if _same_app(r, pfn, pid)), None)

    def stop(self):
        if not self._proc:
            return
        try:
            self._proc.kill()
            self._proc.wait(timeout=10)
        except Exception as e:
            logging.warning(f"[STOREAPP] A Store-sor figyelője nem állítható le (PID={self._proc.pid}): {e}")
        logging.info(f"[STOREAPP] A Store-sor figyelése véget ért ({self._ticks} lekérdezés).")


class StoreProgress:
    """A folyamatsáv számolása: hányadik alkalmazás, teljes százalék, letöltési sebesség.
    `emit(dict)` csak változáskor kap új állapotot. Két szál hívja (telepítő + figyelő)."""

    SPEED_WINDOW_MS = 4000

    def __init__(self, emit):
        self._emit, self._lock = emit, threading.Lock()
        self._total = self._idx = 0
        self._name = self._pfn = self._pid = ''
        self._app_pct = self._pct = 0
        self._samples = deque()
        self._last, self._seen_state = None, None

    def _send(self, **extra):
        if self._total:
            nyers = (max(self._idx - 1, 0) + self._app_pct / 100.0) / self._total * 100
            self._pct = max(self._pct, 1, min(int(nyers), 99))
        d = {'pct': self._pct, 'idx': self._idx, 'total': self._total, 'name': self._name,
             'state': '', 'speed': None, 'bytes': 0, 'size': 0, 'done': False, 'ok': 0, 'failed': []}
        d.update(extra)
        if d != self._last:
            self._last = d
            self._emit(dict(d))

    def begin(self, total):
        with self._lock:
            self._total = total
            self._send(state='alkalmazások keresése')

    def app(self, idx, name, pfn, pid):
        with self._lock:
            self._idx, self._name, self._pfn, self._pid = idx, name, pfn, pid
            self._app_pct, self._seen_state = 0, None
            self._samples.clear()
            self._send(state='ellenőrzés')

    def app_done(self):
        with self._lock:
            self._app_pct = 100

    def tick(self, ms, items):
        with self._lock:
            rec = next((r for r in items if self._idx and _same_app(r, self._pfn, self._pid)), None)
            if not rec:
                return
            if rec['state'] != self._seen_state:
                self._seen_state = rec['state']
                logging.info(f"[STOREAPP] Store-sor: {self._name} - {rec['state']} {rec['pct']}% "
                             f"({rec['bytes']}/{rec['size']} bájt)")
            pct = rec['pct'] or (rec['bytes'] * 100 // rec['size'] if rec['size'] else 0)
            self._app_pct = max(self._app_pct, min(pct, 100))
            speed = None
            if rec['state'] == 'Downloading':
                if self._samples and rec['bytes'] < self._samples[-1][1]:
                    self._samples.clear()       # új letöltés (függőség) kezdődött
                self._samples.append((ms, rec['bytes']))
                while len(self._samples) > 2 and ms - self._samples[0][0] > self.SPEED_WINDOW_MS:
                    self._samples.popleft()
                t0, b0 = self._samples[0]
                speed = int((rec['bytes'] - b0) * 1000 / (ms - t0)) if ms > t0 else None
            self._send(state=STORE_STATE_TEXT.get(rec['state'], rec['state']), speed=speed,
                       bytes=rec['bytes'], size=rec['size'])

    def finish(self, ok, failed):
        with self._lock:
            self._pct, self._last = 100, None
            self._emit({'pct': 100, 'idx': self._total, 'total': self._total, 'name': '', 'state': 'kész',
                        'speed': None, 'bytes': 0, 'size': 0, 'done': True, 'ok': ok, 'failed': failed})


def _wait_store_queue(monitor, pfn, pid, name, log, check_cancel=None):
    """A Store háttérben futó letöltésének kivárása, miután a telepítő (winget) már feladta.
    Visszatérés: True, ha az alkalmazás a sorban volt és onnan lekerült (a verdikt a
    visszaolvasás); False, ha nem volt ott, hibára futott, vagy nem haladt."""
    rec = monitor.item(pfn, pid) if monitor else None
    if not rec or rec['state'] in STORE_FINAL_STATES:
        return False
    log(f"   ⏳ {name}: a Store a háttérben tovább tölti - megvárjuk...")
    logging.info(f"[STOREAPP] {name}: a telepítő feladta, de a Store-sorban él ({rec}) - várakozás.")
    t0 = valtozott = time.monotonic()
    elozo = rec
    while True:
        time.sleep(1)
        most = time.monotonic()
        rec = monitor.item(pfn, pid)
        if not rec or rec['state'] in STORE_FINAL_STATES:
            logging.info(f"[STOREAPP] {name}: a Store-sor lezárta ({rec['state'] if rec else 'lekerült a sorról'}).")
            return not rec or rec['state'] == 'Completed'
        if rec != elozo:
            elozo, valtozott = rec, most
        if (check_cancel and check_cancel()) or most - valtozott > STORE_WAIT_STALL or most - t0 > STORE_WAIT_MAX:
            logging.warning(f"[STOREAPP] {name}: nem várunk tovább ({most - t0:.0f} mp, utolsó állapot: {rec}).")
            return False


def install_via_winget(run, product_id):
    """(eredmény, részlet): 'ok' | 'uptodate' | 'missing' (nincs winget) | 'fail'."""
    # ELŐBB MEGNÉZZÜK, VAN-E WINGET (2026-09-28, terepi napló, Build 344): a hiánya várt
    # eset (friss / lecsupaszított Windows), a Store-API tartalék pedig működik - a vak
    # hívás viszont a `_run`-ban "[ERROR] [CMD] Kivétel: [WinError 2]" sort hagyott, ami egy
    # hibátlan futás naplójában hamis riasztás.
    import shutil
    alias = os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Microsoft', 'WindowsApps', 'winget.exe')
    winget = shutil.which('winget') or (alias if os.path.exists(alias) else None)
    if not winget:
        return 'missing', 'a winget nincs telepítve/regisztrálva (nem található a PATH-on)'
    cmd = [winget, 'install', '--id', product_id, '--source', 'msstore',
           '--accept-package-agreements', '--accept-source-agreements',
           '--silent', '--disable-interactivity']
    try:
        res = run(cmd, encoding='utf-8', timeout=WINGET_TIMEOUT,
                  ok_codes=(0,) + tuple(WINGET_UPTODATE_CODES)
                  + tuple(c - 0x100000000 for c in WINGET_UPTODATE_CODES))
    except FileNotFoundError:
        return 'missing', 'a winget nincs telepítve/regisztrálva'
    except Exception as e:
        return 'fail', str(e)
    rc = _u32(getattr(res, 'returncode', None))
    lines = [l.strip() for l in (getattr(res, 'stdout', '') or '').splitlines()]
    tail = ' | '.join(l for l in lines if l and not set(l) <= set('-\\|/█▒ '))[-240:]
    if rc == 0:
        return 'ok', tail
    if rc in WINGET_UPTODATE_CODES:
        return 'uptodate', tail
    if rc == 9009:
        return 'missing', 'a winget nem indítható'
    if rc in WINGET_SOURCE_BROKEN_CODES:
        return 'missing', f"a winget Store-forrása ezen a gépen nem használható (0x{rc:08X}) {tail}"
    return 'fail', f"rc={rc} {tail}"


def build_appinstall_ps(product_id, timeout_s=APPINSTALL_TIMEOUT):
    """A Windows saját Store-telepítő API-ja (AppInstallManager) - a winget tartaléka.
    Sor-protokoll: STATE|<állapot>|<százalék>, a végén DONE|<állapot>|<hibakód>."""
    pid = re.sub(r'[^A-Za-z0-9]', '', product_id)
    return (
        "$ErrorActionPreference='Stop'\n"
        "try {\n"
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime\n"
        "$null=[Windows.ApplicationModel.Store.Preview.InstallControl.AppInstallManager,"
        "Windows.ApplicationModel.Store.Preview,ContentType=WindowsRuntime]\n"
        "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { "
        "$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
        "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]\n"
        "$m = New-Object Windows.ApplicationModel.Store.Preview.InstallControl.AppInstallManager\n"
        f"$op = $m.StartAppInstallAsync('{pid}','',$false,$false)\n"
        "$t = $asTask.MakeGenericMethod([Windows.ApplicationModel.Store.Preview.InstallControl."
        "AppInstallItem]).Invoke($null,@($op))\n"
        "$t.Wait(60000) | Out-Null\n"
        "$item = $t.Result\n"
        "if (-not $item) { 'DONE|NoItem|0'; exit 0 }\n"
        f"$deadline = (Get-Date).AddSeconds({int(timeout_s)})\n"
        "$last = ''\n"
        "while ((Get-Date) -lt $deadline) {\n"
        "  $s = $item.GetCurrentStatus()\n"
        "  $st = [string]$s.InstallState\n"
        "  $line = 'STATE|' + $st + '|' + [int]$s.PercentComplete\n"
        "  if ($line -ne $last) { $line; $last = $line }\n"
        "  if ($st -in @('Completed','Canceled','Error')) {\n"
        "    'DONE|' + $st + '|' + ('0x{0:X8}' -f $s.ErrorCode.HResult); exit 0 }\n"
        "  Start-Sleep -Milliseconds 1000\n"
        "}\n"
        "'DONE|Timeout|0'\n"
        "} catch { 'DONE|Exception|' + $_.Exception.Message }\n")


def install_via_appinstaller(run, product_id):
    """(eredmény, részlet): 'ok' | 'fail'. Az 'ok' csak azt jelenti, hogy a Store
    'Completed'-et mondott - a valódi verdiktet a hívó a visszaolvasással mondja ki."""
    try:
        res = run(['powershell', '-NoProfile', '-Command', build_appinstall_ps(product_id)],
                  encoding='utf-8', timeout=APPINSTALL_TIMEOUT + 90)
    except Exception as e:
        return 'fail', str(e)
    out = getattr(res, 'stdout', '') or ''
    done = [l for l in out.splitlines() if l.startswith('DONE|')]
    if not done:
        return 'fail', f"rc={getattr(res, 'returncode', '?')} (nincs DONE sor)"
    parts = done[-1].split('|', 2)
    state = parts[1] if len(parts) > 1 else '?'
    code = parts[2] if len(parts) > 2 else ''
    if state == 'Completed':
        return 'ok', 'Completed'
    return 'fail', f"{state} {code}".strip()


def _install_via_api(run, product_id, name, log, check_cancel=None):
    """`install_via_appinstaller`, átmeneti hibánál (`STORE_TRANSIENT_CODES`) várakozással újrapróbálva."""
    how, detail = install_via_appinstaller(run, product_id)
    for n, wait in enumerate(STORE_RETRY_WAITS, 2):
        if how == 'ok' or not any(c in detail for c in STORE_TRANSIENT_CODES):
            break
        logging.warning(f"[STOREAPP] {name}: átmeneti hiba ({detail}) - {n}. próba {wait} mp múlva.")
        log(f"   ⏳ {name}: {store_error_text(detail)} - {wait} mp múlva újra...")
        for _ in range(wait):
            if check_cancel and check_cancel():
                return how, detail
            time.sleep(1)
        how, detail = install_via_appinstaller(run, product_id)
    return how, detail


def missing_store_apps(run, published_infs, inf_dir=None, present_hwid_sets=None):
    """Hálózat NÉLKÜL: a használt driverek által kért, de hiányzó / túl régi alkalmazások.
    Visszatérés: lista [{'pfn','name','min_version','installed'}], vagy None, ha a telepített
    alkalmazások listája nem volt lekérdezhető (a nemtudás nem "nincs hiány")."""
    req = collect_required_store_apps(published_infs, inf_dir=inf_dir,
                                      present_hwid_sets=present_hwid_sets)
    if not req:
        return []
    have = installed_store_apps(run)
    if have is None:
        return None
    out = []
    for key, info in req.items():
        now = have.get(key)
        if not now and desktop_equivalent(info['pfn']):
            logging.info(f"[STOREAPP] {info['pfn']}: nem hiányzik - az asztali változata fent van.")
            continue
        if not version_ok(now, info['min_version']):
            out.append({'pfn': info['pfn'], 'name': info['pfn'].split('_', 1)[0],
                        'min_version': info['min_version'], 'installed': now})
    logging.info(f"[STOREAPP] Hiányzó/elavult driver-alkalmazás: {len(out)}/{len(req)} "
                 + ', '.join(f"{o['pfn']} (fent: {o['installed'] or '-'})" for o in out))
    return out


def sync_driver_store_apps(run, log, published_infs, fetch, check_cancel=None,
                           inf_dir=None, present_hwid_sets=None, on_progress=None, monitor_factory=None,
                           only=None):
    """A driverekhez tartozó Store-alkalmazások telepítése/frissítése, és kivárása.

    `on_progress(dict)`: a folyamatsáv állapota (`StoreProgress`); `monitor_factory`: a Store-sor
    figyelője (`StoreQueueMonitor`), enélkül a sáv alkalmazásonként lép. `only`: csak ezek a csomagcsaládok
    (kisbetűs PFN-ek; a kimaradtak második próbája).

    Visszatérés: {'required': [...], 'ok': [...], 'installed': [...], 'failed': [...],
    'unverified': bool} - minden lista elem {'pfn','title','min_version',...}.
    `log(msg)` a képernyő-sor (GUI: task_progress, CLI: print)."""
    report = {'required': [], 'ok': [], 'installed': [], 'failed': [], 'unverified': False}
    req = collect_required_store_apps(published_infs, inf_dir=inf_dir,
                                      present_hwid_sets=present_hwid_sets)
    if only is not None:
        req = {k: v for k, v in req.items() if k in only}
    logging.info(f"[STOREAPP] A használt driverek {len(req)} Store-alkalmazást kérnek: "
                 + ', '.join(f"{v['pfn']} (>= {v['min_version'] or '?'}, {','.join(v['infs'])})"
                             for v in req.values()))
    if not req:
        return report
    before = installed_store_apps(run)
    if before is None:
        report['unverified'] = True
        before = {}
    prog = StoreProgress(on_progress or (lambda _d: None))
    prog.begin(len(req))
    monitor = None
    if monitor_factory:
        try:
            monitor = monitor_factory(prog.tick)
            monitor.start()
        except Exception as e:
            monitor = None
            logging.warning(f"[STOREAPP] A Store-sor figyelője nem indult ({e}) - a sáv alkalmazásonként lép.")
    try:
        _install_required(run, log, req, before, report, fetch, check_cancel, prog, monitor)
    finally:
        if monitor:
            monitor.stop()
    _verify_required(run, log, report)
    prog.finish(len(report['ok']) + len(report['installed']), [e['title'] for e in report['failed']])
    return report


def retryable_failures(report):
    """A mérleg azon hibás tételei (kisbetűs PFN-ek), amelyeknél egy későbbi próba segíthet: nem a Store
    utasította el véglegesen, és a katalógusa sem mondta, hogy nincs ilyen."""
    return {e['pfn'].lower() for e in (report or {}).get('failed') or []
            if e.get('result') != 'nincs_termek'
            and not any(c in (e.get('method_result') or '') for c in STORE_FINAL_CODES)}


def merge_reports(first, second):
    """A második próba mérlege felülírja az elsőét azoknál az alkalmazásoknál, amelyeket érintett."""
    done = {e['pfn'].lower() for e in second.get('required') or []}
    out = {k: [e for e in first.get(k) or [] if e['pfn'].lower() not in done] + list(second.get(k) or [])
           for k in ('required', 'ok', 'installed', 'failed')}
    out['unverified'] = bool(first.get('unverified') or second.get('unverified'))
    return out


def report_gap(report):
    """Mi hiányzik a driver-alkalmazásokból, egy mondatrészben ('' = semmi). A fix, a kézi
    telepítés és a gomb záró sora is ezt írja ki, így egyik sem mondhat hibátlant fölötte."""
    if not report:
        return ''
    names = [e['title'] for e in report.get('failed') or []]
    if names:
        return f"{len(names)} driver-alkalmazás nem ment fel: {', '.join(names)}"
    if report.get('unverified'):
        return 'a driver-alkalmazások megléte nem ellenőrizhető'
    return ''


def _install_required(run, log, req, before, report, fetch, check_cancel, prog, monitor):
    """A kért alkalmazások telepítése sorban; a verdiktet a `_verify_required` mondja ki."""
    winget_missing = False
    for idx, (key, info) in enumerate(req.items(), 1):
        if check_cancel and check_cancel():
            break
        pfn, need = info['pfn'], info['min_version']
        prog.app(idx, pfn.split('_', 1)[0], pfn, '')
        pid, title = lookup_store_product(pfn, fetch)
        name = title or pfn.split('_', 1)[0]
        entry = {'pfn': pfn, 'title': name, 'min_version': need,
                 'product_id': pid, 'before': before.get(key)}
        report['required'].append(entry)
        prog.app(idx, name, pfn, pid)
        if not pid:
            valasz = title is not None      # None = a katalógus nem válaszolt, '' = nincs benne
            if version_ok(before.get(key), need):
                entry['result'] = 'mar_fent'
                report['ok'].append(entry)
                log(f"   ✅ {name}: fent van ({before.get(key)}) - frissítést nem tudtunk "
                    f"keresni (a Store katalógusa nem adott termékazonosítót).")
            else:
                entry['result'] = 'nincs_termek' if valasz else 'nem_valaszolt'
                report['failed'].append(entry)
                log(f"   ❌ {name}: a driver kéri, de a Store katalógusában nem található ({pfn})." if valasz
                    else f"   ❌ {name}: a driver kéri, de a Store katalógusa nem válaszolt, ezért nem tudtuk "
                         f"feltenni ({pfn}). Netkapcsolat után újra: Driver Keresés → Driver-alkalmazások.")
            continue
        was = before.get(key)
        asztali = None if was else desktop_equivalent(pfn)
        if asztali:
            entry['result'] = 'asztali_fent'
            report['ok'].append(entry)
            logging.info(f"[STOREAPP] {name} ({pfn}): NEM telepítjük - az asztali változat fent "
                         f"van: {asztali[0]} ({asztali[1]}); a kettő együtt duplikált lenne.")
            log(f"   ✅ {name}: nem kell - a gyártó asztali változata már fent van "
                f"({asztali[0]}).")
            continue
        log(f"   ⬇️ {name} ({pid}) - " + ("HIÁNYZIK, telepítés..." if not was else
                                          f"fent: {was}, ellenőrzés..." if winget_missing else
                                          f"fent: {was}, frissítés keresése..."))
        how, detail = ('missing', '') if winget_missing else install_via_winget(run, pid)
        if how == 'fail' and _wait_store_queue(monitor, pfn, pid, name, log, check_cancel):
            how, detail = 'ok', f'a Store a háttérben fejezte be ({detail})'
        if how == 'missing':
            winget_missing = True
            logging.info(f"[STOREAPP] winget nem érhető el ({detail}) - a Windows Store-API-ja jön.")
            if was and version_ok(was, need):
                # Naprakész-e: ezt a winget nélkül nem tudjuk megkérdezni; a fent lévő,
                # a driver kérését teljesítő alkalmazást a záró Store-frissítés viszi tovább.
                how, detail = 'uptodate', 'winget nélkül nincs külön frissítés-keresés'
                entry['unchecked'] = True
            else:
                how, detail = _install_via_api(run, pid, name, log, check_cancel)
        elif how == 'fail':
            if was and version_ok(was, need):
                # A fent lévő, a driver kérését teljesítő alkalmazást a tartalék út NEM
                # telepíti újra (a StartAppInstallAsync egy fent lévő alkalmazást is
                # újrarak - fölösleges munka, mérve 2026-09-27). A frissítését a záró
                # Store-frissítés (run_store_update_scan) viszi.
                logging.warning(f"[STOREAPP] winget sikertelen ({pid}): {detail} - az alkalmazás "
                                f"fent van ({was}), újratelepítést nem indítunk.")
                entry['unchecked'] = True
            else:
                logging.warning(f"[STOREAPP] winget sikertelen ({pid}): {detail} - a Windows Store-API-ja jön.")
                how, detail = _install_via_api(run, pid, name, log, check_cancel)
        if how == 'fail' and _wait_store_queue(monitor, pfn, pid, name, log, check_cancel):
            how, detail = 'ok', f'a Store a háttérben fejezte be ({detail})'
        entry['method_result'] = f"{how}: {detail}"[:300]
        logging.info(f"[STOREAPP] {name} ({pfn}): {how} - {detail[:300]}")
        prog.app_done()


def _verify_required(run, log, report):
    """VISSZAOLVASÁS: ez a verdikt, nem a telepítők kódja."""
    after = installed_store_apps(run)
    if after is None:
        report['unverified'] = True
    for entry in report['required']:
        if entry.get('result'):
            continue
        if after is None:
            # A visszaolvasás elbukott: NEM "nincs fent" (eddig minden tétel ❌ lett, a
            # frissen telepítettek is) - kimondjuk, hogy nem ellenőrizhető (2026-10-12).
            entry['result'] = 'nem_ellenorizheto'
            log(f"   ⚠️ {entry['title']}: a telepítő lefutott ({entry.get('method_result', '?')[:80]}), "
                f"de az alkalmazás-lista most nem kérdezhető le - nem ellenőrizhető, fent van-e.")
            continue
        key = entry['pfn'].lower()
        now = after.get(key)
        entry['after'] = now
        if version_ok(now, entry['min_version']):
            if entry['before'] and version_tuple(now) <= version_tuple(entry['before']):
                entry['result'] = 'naprakesz'
                report['ok'].append(entry)
                # „Naprakész” csak akkor, ha a frissítés-keresés tényleg lefutott (3. elv).
                log(f"   ✅ {entry['title']}: " + (f"fent van ({now}) - újabb verziót most nem tudtunk keresni."
                                                   if entry.get('unchecked') else f"naprakész ({now})."))
            else:
                entry['result'] = 'telepitve'
                report['installed'].append(entry)
                log(f"   ✅ {entry['title']}: " + (f"frissítve {entry['before']} → {now}."
                                                   if entry['before'] else f"telepítve ({now})."))
        else:
            entry['result'] = 'hiba'
            report['failed'].append(entry)
            log(f"   ❌ {entry['title']}: NINCS fent a kért verzióban "
                f"(most: {now or 'nincs telepítve'}, kell: {entry['min_version'] or 'bármely'}). "
                f"Ok: {store_error_text(entry.get('method_result', ''))}")
    logging.info(f"[STOREAPP] Mérleg: {len(report['required'])} kért, {len(report['ok'])} rendben, "
                 f"{len(report['installed'])} telepítve/frissítve, {len(report['failed'])} hiba"
                 + (" (a visszaolvasás nem sikerült)" if report['unverified'] else ''))


UPDATE_SCAN_PS = (
    "$ErrorActionPreference='Stop'; try { "
    "$r = Get-CimInstance -Namespace 'Root\\cimv2\\mdm\\dmmap' "
    "-ClassName 'MDM_EnterpriseModernAppManagement_AppManagement01' | "
    "Invoke-CimMethod -MethodName UpdateScanMethod; 'RV=' + $r.ReturnValue "
    "} catch { 'ERR=' + $_.Exception.Message }")


def run_store_update_scan(run, timeout=STORE_UPDATE_SCAN_TIMEOUT):
    """Az ÖSSZES fent lévő Store-alkalmazás frissítés-keresése (MDM UpdateScanMethod).
    Visszatérés: ('ok'|'timeout'|'fail', részlet). A régi hívás a visszatérési értéket nem
    nézte, és mindig "kész"-t írt."""
    from app.common import CMD_TIMEOUT_RETURNCODE
    try:
        res = run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command',
                   UPDATE_SCAN_PS], timeout=timeout)
    except Exception as e:
        return 'fail', str(e)
    if getattr(res, 'returncode', None) == CMD_TIMEOUT_RETURNCODE:
        return 'timeout', ''
    out = (getattr(res, 'stdout', '') or '').strip()
    m = re.search(r'RV=(\d+)', out)
    if m and m.group(1) == '0':
        return 'ok', out[-200:]
    return 'fail', out[-300:] or f"rc={getattr(res, 'returncode', '?')}"
