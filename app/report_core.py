"""Rendszer Riport (HTML hardver-adatlap S.M.A.R.T. adatokkal) - KÖZÖS mag (GUI + CLI).

A teljes adatgyűjtés (smartctl, akkumulátor, WMI/registry) és a HTML-generálás EGY
példányban itt él. A smartctl saját kis csomag (`smartctl`, app/toollib_core.py), amit a riport-mixin
(app/gui/report.py, a CLI is ezt használja) szükség esetén letölt - ha nincs, a lemezek állapotát a
Windows saját adataiból írjuk ki (`windows_disk_rows`).

Fontos, terepen bizonyított szabályok (lásd CLAUDE.md):
  - GPU VRAM: a Win32_VideoController.AdapterRAM 32 bites, 4 GB fölött hamis -
    a registry HardwareInformation.qwMemorySize-t olvassuk (GPU-Z technika);
  - a <style> -webkit-print-color-adjust: exact nélkül nyomtatáskor eltűnnek a
    háttérszínek;
  - a megjegyzés-sorok border-bottom-os div-ek (NEM repeating-linear-gradient);
  - az egyoldalas zsugorítás `zoom`-mal megy, NEM transform: scale()-lel.
"""

# === AUTO-IMPORTS ===
import os
import re
import time
import logging
import json
from html import escape as html_escape, unescape as html_unescape
from app.common import _app_data_dir, CMD_TIMEOUT_RETURNCODE, DownloadCancelled
from datetime import datetime
# === /AUTO-IMPORTS ===


# === RAM GYÁRTÓ-FELISMERÉS ===================================================
# MÉRT TÉNY (2026-09-22, ASRock B450M Pro4 + G.Skill F4-3200C16-16GIS): ezen a gépen
# EGYETLEN SMBIOS mező sem hordozza a RAM gyártóját. A teljes SMBIOS táblát kiolvasva
# (GetSystemFirmwareTable('RSMB') - a registry `mssmbios\Data` csonkolt, Type 17 rekord
# nincs is benne) a Type 17 rekord így néz ki:
#     Manufacturer (string)      -> 'Unknown'     <- a BIOS szó szerint ezt írja bele
#     ModuleManufacturerID (0x4D)-> 0x0000        <- a numerikus JEDEC kód is ÜRES
#     PartNumber (string)        -> 'F4-3200C16-16GIS'
# Vagyis az EGYETLEN információhordozó a CIKKSZÁM. Az SPD chip közvetlen kiolvasása
# (SMBus) kernel-driver nélkül nem lehetséges, ilyet pedig ügyfélgépre nem teszünk.
# Ezért a sorrend: (1) értelmes gyártó-string, (2) JEDEC hex kód feloldása,
# (3) a cikkszám prefixe, (4) ha semmi: NINCS gyártó - lásd a `ram_vendor` None-ágát.

# A Windows néha a nyers JEDEC azonosítót teszi a Manufacturer mezőbe ('802C', '80AD'...).
RAM_JEDEC_IDS = {
    "802C": "Micron", "80AD": "SK Hynix", "80CE": "Samsung", "859B": "Crucial",
    "04CB": "A-DATA", "04CD": "G.Skill", "0198": "Kingston", "0298": "Kingston",
    "029E": "Corsair", "00CE": "Samsung", "014F": "Transcend", "02FE": "Elpida",
    "0D0B": "Crucial", "830B": "Crucial", "8551": "Patriot", "04EF": "Team Group",
    "0194": "Smart Modular", "83FE": "Elpida", "80B5": "Netlist", "0443": "Ramaxel",
}

# Cikkszám-prefixek. A SORREND SZÁMÍT: a HOSSZABB (specifikusabb) prefix áll elöl,
# különben a rövidebb elnyelné (pl. 'NTB' Netac vs 'NT' Nanya, 'BLS' vs 'BL').
# Ugyanaz a csapda, mint a GVLK-táblánál (winact_core) - ne rendezd át ABC-be!
RAM_PART_PREFIXES = (
    ("KHX", "Kingston"), ("KVR", "Kingston"), ("KCP", "Kingston"), ("KSM", "Kingston"),
    ("KF", "Kingston"), ("HX", "Kingston"),                      # HyperX = Kingston
    ("CMK", "Corsair"), ("CMW", "Corsair"), ("CMH", "Corsair"), ("CMT", "Corsair"),
    ("CMV", "Corsair"), ("CMSO", "Corsair"), ("CMSX", "Corsair"), ("CMU", "Corsair"),
    ("CMD", "Corsair"), ("CMG", "Corsair"), ("CMP", "Corsair"), ("CMZ", "Corsair"),
    ("BLS", "Crucial"), ("BLT", "Crucial"), ("BLM", "Crucial"), ("BLE", "Crucial"),
    ("BL", "Crucial"), ("CT", "Crucial"),
    ("F5-", "G.Skill"), ("F4-", "G.Skill"), ("F3-", "G.Skill"),
    ("HMA", "SK Hynix"), ("HMT", "SK Hynix"), ("HMC", "SK Hynix"), ("HMB", "SK Hynix"),
    ("MTA", "Micron"), ("MT", "Micron"),
    ("M378", "Samsung"), ("M471", "Samsung"), ("M393", "Samsung"), ("M425", "Samsung"),
    ("M323", "Samsung"), ("M321", "Samsung"),
    ("AX5U", "ADATA XPG"), ("AX4U", "ADATA XPG"), ("AX3U", "ADATA XPG"),
    ("AD5U", "ADATA"), ("AD4U", "ADATA"), ("AU", "Apacer"),
    ("TF", "Team Group"), ("TED", "Team Group"), ("TLD", "Team Group"),
    ("TDZ", "Team Group"), ("TTZ", "Team Group"),
    ("PVS", "Patriot"), ("PVE", "Patriot"), ("PVB", "Patriot"), ("PSD", "Patriot"),
    ("NTB", "Netac"), ("NTS", "Netac"), ("NT", "Nanya"),
    ("TS", "Transcend"), ("GN4", "GeIL"), ("GP4", "GeIL"),
    ("MLA", "Mushkin"), ("MLB", "Mushkin"), ("LD4", "Lexar"), ("LD5", "Lexar"),
    ("RMUA", "Ramaxel"), ("RMSA", "Ramaxel"), ("EBJ", "Elpida"),
)

# Amit gyártónévként KI KELL DOBNI: a BIOS-ok ezekkel töltik ki a mezőt, ha nem tudják.
RAM_VENDOR_PLACEHOLDERS = {
    "", "unknown", "undefined", "n/a", "na", "none", "null", "other",
    "to be filled by o.e.m.", "to be filled by oem", "not specified",
    "manufacturer", "manufacturer0", "manufacturer1", "default string",
    "00000000", "000000000000", "ffffffff", "0000", "unknown manufacturer",
}


def ram_vendor(manufacturer, part_number):
    """A RAM modul gyártójának feloldása, vagy None, ha nem állapítható meg.

    TISZTA FÜGGVÉNY (offline tesztelhető). Szándékosan ad None-t a
    'nem tudjuk' esetre: a riportban az 'Unknown' szó gyártóként KIÍRVA egy
    nemtudást állít ténynek - a hívó ilyenkor inkább csak a cikkszámot írja ki.
    """
    man = (manufacturer or "").strip()
    part = (part_number or "").strip()

    # A '0x' prefixet le kell venni a hexa-vizsgálat ELŐTT is: enélkül a '0x80CE' nem
    # számít hexának (az 'x' miatt), és nyers kódként íródna ki gyártónévnek.
    hx = man[2:] if man[:2].lower() == "0x" else man
    # Hossz-korlát NINCS: a Dell a 12 jegyű '80AD000080AD' alakot adja (terep, 2026-11-13,
    # Latitude 5300) - a régi `<= 8` miatt ez nyers kódként gyártónév lett.
    hexish = len(hx) > 0 and all(c in "0123456789ABCDEFabcdef" for c in hx)

    # 1) Valódi gyártónév? (nem placeholder és nem csak hexa/számjegy)
    if man.lower() not in RAM_VENDOR_PLACEHOLDERS and not hexish:
        return man

    # 2) JEDEC hexa kód a Manufacturer mezőben ('802C', '0x802C', '80AD'...)
    if len(hx) >= 4 and all(c in "0123456789ABCDEFabcdef" for c in hx[:4]):
        vendor = RAM_JEDEC_IDS.get(hx[:4].upper())
        if vendor:
            return vendor

    # 3) A cikkszám prefixe - ezen a gépen ez az EGYETLEN forrás (lásd a fenti mérést)
    up = part.upper()
    for prefix, vendor in RAM_PART_PREFIXES:
        if up.startswith(prefix):
            return vendor

    # 4) Nem tudjuk - és ezt nem írjuk ki 'Unknown'-ként.
    return None


def ram_type_name(smbios_type):
    """SMBIOSMemoryType -> 'DDR4' / 'LPDDR4' ... vagy None, ha ismeretlen a kód. A számok az SMBIOS
    „Memory Device - Type” táblájából valók; a CIM `MemoryType` MÁS számozás (ott a 20 = DDR)."""
    try:
        code = int(smbios_type)
    except (TypeError, ValueError):
        return None
    return {15: "SDRAM", 18: "DDR", 19: "DDR2", 20: "DDR2", 24: "DDR3", 26: "DDR4", 27: "LPDDR", 28: "LPDDR2",
            29: "LPDDR3", 30: "LPDDR4", 34: "DDR5", 35: "LPDDR5"}.get(code)


def _gb(size):
    return f"{round(int(size) / 1024 ** 3, 1):g} GB"


def ram_total_text(ram_list, usable):
    """A gépben lévő memória: a modulok összege. A Windows `TotalPhysicalMemory`-ja ennél kevesebb (16 GB-os
    gépen 15,7: a beépített videókártya és a firmware része hiányzik belőle), ezért csak tartalék."""
    caps = [_int_or_none(r.get('Capacity')) for r in ram_list or []]
    usable = int(usable) if usable else 0
    total = sum(caps) if caps and all(caps) else 0
    best = total if total >= usable else usable
    return _gb(best) if best else "Ismeretlen"


def find_smartctl(stress_dir):
    """A smartctl.exe megkeresése a kicsomagolt stresstools mappában (vagy None)."""
    if not stress_dir:
        return None
    for root, dirs, files in os.walk(stress_dir):
        for f in files:
            if f.lower() == "smartctl.exe":
                return os.path.join(root, f)
    return None


# A riportot futtató Windows lemeze (2026-09-24, explicit user decision: a szerviz egy
# USB-s TESZT-SSD-ről futtatja a programot, és a riport a gép saját lemezei közé azt is
# beírta). A Get-Disk a PhysicalDrive számát adja - a smartctl Windowson a /dev/sdX
# nevet pontosan erre képezi ("a" = PhysicalDrive0), ez USB-hídon át is igaz, míg a
# sorozatszám ott a HÍD-é lehet, nem a lemezé. Ezért mindkettő jel, bármelyik elég.
SYSTEM_DISK_PS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {
    $d = Get-Partition -DriveLetter ($env:SystemDrive.TrimEnd(':')) -ErrorAction Stop | Get-Disk -ErrorAction Stop
    @{Number=$d.Number; Serial=$d.SerialNumber; Model=$d.FriendlyName; Bus="$($d.BusType)"} | ConvertTo-Json -Compress
} catch {}
"""


def find_system_disk(run):
    """A futó Windows lemezének azonosítója: {'number','serial','model','bus'} vagy None,
    ha nem állapítható meg (akkor a hívó SEMMIT nem hagy ki - nemtudásra nem törlünk)."""
    try:
        res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", SYSTEM_DISK_PS],
                  encoding='utf-8', timeout=60)
        out = (res.stdout or '').strip()
        data = json.loads(out) if out else None
    except Exception as ex:
        logging.warning(f"[REPORT] A rendszerlemez azonosítása elbukott: {ex}")
        return None
    if not isinstance(data, dict) or data.get('Number') is None:
        logging.warning(f"[REPORT] A rendszerlemez nem azonosítható (kimenet: {out[:200]!r})")
        return None
    disk = {'number': int(data['Number']), 'serial': (data.get('Serial') or '').strip(),
            'model': (data.get('Model') or '').strip(), 'bus': (data.get('Bus') or '').strip()}
    logging.info(f"[REPORT] Rendszerlemez: PhysicalDrive{disk['number']} {disk['model']!r} "
                 f"(sorozatszám={disk['serial'] or '-'}, busz={disk['bus'] or '?'})")
    return disk


def system_disk_is_usb(system_disk):
    """USB-n csatolt lemezről fut-e a Windows (a szerviz teszt-SSD-je USB-adapterben)?
    True / False, vagy None, ha a rendszerlemez nem azonosítható (a nemtudás nem "nem").

    A `Get-Disk` BusType-ja az UAS (USB Attached SCSI) adaptereknél is `USB` - a szerviz
    USB-s SSD-dobozai tipikusan ilyenek. (2026-09-25, explicit user decision: ha a futó
    Windows USB-s lemezről megy, a riport "teszt-SSD" pipája alapból legyen bepipálva.)"""
    if not system_disk:
        return None
    return str(system_disk.get('bus') or '').strip().upper() == 'USB'


def smartctl_drive_number(dev_name):
    """A smartctl Windows-os /dev/sdX (/dev/sdXY) nevének PhysicalDrive-száma, vagy None
    (pl. /dev/nvme0, /dev/csmi... - azokat nem lehet biztosan PhysicalDrive-ra képezni)."""
    m = re.fullmatch(r'/dev/sd([a-z]{1,2})', (dev_name or '').strip().lower())
    if not m:
        m2 = re.fullmatch(r'/dev/pd(\d+)', (dev_name or '').strip().lower())
        return int(m2.group(1)) if m2 else None
    letters = m.group(1)
    if len(letters) == 1:
        return ord(letters) - ord('a')
    return (ord(letters[0]) - ord('a') + 1) * 26 + (ord(letters[1]) - ord('a'))


def _norm_serial(s):
    return re.sub(r'[\s\-_.]', '', str(s or '')).upper()


def is_system_disk(system_disk, dev_name, serial):
    """Ez a smartctl-eszköz a futó Windows lemeze-e? Az ok szövegét adja vissza, vagy None-t."""
    if not system_disk:
        return None
    num = smartctl_drive_number(dev_name)
    if num is not None and num == system_disk.get('number'):
        return f"{dev_name} = PhysicalDrive{num}"
    a, b = _norm_serial(serial), _norm_serial(system_disk.get('serial'))
    if a and b and len(a) >= 6 and a == b:
        return f"egyező sorozatszám ({serial})"
    return None


# A kopásjelző attribútumok NÉV szerint (a smartctl lemez-adatbázisa nevezi el őket); az értékük a
# maradék élettartam %-ban. Az azonosító önmagában kevés: a 231 egy HDD-n hőfok, a 233 egy Kingstonon
# a kiírt GB (2026-12-29-ig mindkettő „egészség %” lett).
ATA_LIFE_NAMES = {'ssd_life_left', 'percent_lifetime_remain', 'media_wearout_indicator',
                  'remaining_lifetime_perc', 'percent_life_remaining'}
NVME_WARNINGS = ((1, 'fogynak a tartalék blokkjai'), (4, 'megbízhatatlanná vált'),
                 (8, 'csak olvasható módba váltott'), (16, 'az áramszünet-védelme meghibásodott'))
HEALTH_GOOD, HEALTH_WARN, HEALTH_BAD = 'health-Healthy', 'health-Warning', 'health-Unhealthy'
# Egy haldokló lemez a smartctl-t percekig is megállíthatja: ennyi idő után „nem válaszolt”.
SMART_TIMEOUT = 60


def _life_class(pct):
    return HEALTH_GOOD if pct > 80 else HEALTH_WARN if pct > 40 else HEALTH_BAD


def _raw_count(attr):
    """Egy S.M.A.R.T. attribútum darabszáma. A `raw.value` 48 bites, több gyártó mást is csomagol
    bele: a szöveges alak eleje a szám. Nem hihető érték → None."""
    raw = attr.get('raw') or {}
    m = re.match(r'\s*(\d+)', str(raw.get('string') or ''))
    n = int(m.group(1)) if m else _int_or_none(raw.get('value'))
    return n if n is not None and n < 10_000_000 else None


def disk_condition(info, rotation=None):
    """Egy lemez állapota CSAK abból, amit a lemez jelentett → (szöveg, szín-osztály, gondok listája).

    2026-12-29-ig minden átment SMART-ú SATA lemez „❤️ 100%” volt (a rossz szektoros HDD is), mellette
    egy soha nem mért „⚡ 100%” teljesítménnyel. Százalék csak valódi kopásjelzőből lehet."""
    passed = (info.get('smart_status') or {}).get('passed')
    problems, cls, life, clean = [], '', None, False
    nv = info.get('nvme_smart_health_information_log') or {}
    used = _int_or_none(nv.get('percentage_used'))
    if used is None:
        used = _int_or_none((info.get('endurance_used') or {}).get('current_percent'))
    if used is not None:
        life = max(0, 100 - used)
        if used > 100:
            problems.append(f'túllépte a gyári élettartamát ({used}% elhasználva)')
    if nv:
        warn = _int_or_none(nv.get('critical_warning')) or 0
        bad = [text for bit, text in NVME_WARNINGS if warn & bit]
        spare, need = _int_or_none(nv.get('available_spare')), _int_or_none(nv.get('available_spare_threshold'))
        if not warn & 1 and spare is not None and need and spare < need:
            bad.append(NVME_WARNINGS[0][1])
        errors = _int_or_none(nv.get('media_errors')) or 0
        if errors:
            problems.append(f'{errors} adathiba')
            cls = HEALTH_WARN
        if bad:
            problems += bad
            cls = HEALTH_BAD
    else:
        attrs = (info.get('ata_smart_attributes') or {}).get('table') or []
        samsung = 'samsung' in str(info.get('model_name') or '').lower()
        moved = pending = lost = None
        for a in attrs:
            name, value = str(a.get('name') or '').lower(), _int_or_none(a.get('value'))
            if a.get('id') == 5 and 'realloc' in name:
                moved = _raw_count(a)
            elif a.get('id') == 197 and 'pending' in name:
                pending = _raw_count(a)
            elif a.get('id') == 198 and 'uncorrect' in name:
                lost = _raw_count(a)
            elif (life is None and not rotation and value is not None and 0 <= value <= 100 and a.get('id') != 230
                  and (name in ATA_LIFE_NAMES or (samsung and name == 'wear_leveling_count'))):
                life = value
        clean = moved == 0 and not pending and not lost
        if moved:
            problems.append(f'{moved} áthelyezett szektor')
            cls = HEALTH_WARN
        if pending or lost:
            problems.append(f'{max(pending or 0, lost or 0)} olvashatatlan szektor')
            cls = HEALTH_BAD
    if passed is False:
        return ' · '.join(['HIBÁS (S.M.A.R.T.)'] + problems), HEALTH_BAD, problems or ['a S.M.A.R.T. szerint hibás']
    if life is not None:
        by_life = _life_class(life)
        rank = ('', HEALTH_GOOD, HEALTH_WARN, HEALTH_BAD)
        return ' · '.join([f'{life}%'] + problems), max(cls, by_life, key=rank.index), problems
    if problems:
        return ' · '.join(problems), cls, problems
    if passed is True:
        return ('Rendben, nincs hibás szektor' if clean else 'Rendben (S.M.A.R.T.)'), HEALTH_GOOD, []
    return 'Ismeretlen', '', []


def smart_row(info, dev_name):
    """A smartctl egy lemezéből a riport sora."""
    rotation = _int_or_none(info.get('rotation_rate'))
    protocol = str((info.get('device') or {}).get('protocol') or '')
    if protocol.lower() == 'nvme':
        typ = 'NVMe SSD'
    elif protocol.lower() == 'ata':
        # hiányzó forgási adat: nem eldönthető, hogy SSD-e (2026-12-29-ig ilyenkor SSD-t írtunk)
        typ = 'SATA' if rotation is None else 'SATA SSD' if rotation == 0 else f'SATA HDD ({rotation} RPM)'
    else:
        typ = protocol.upper() or '?'
    size = _int_or_none((info.get('user_capacity') or {}).get('bytes'))
    temp = (info.get('temperature') or {}).get('current')
    health, cls, problems = disk_condition(info, rotation)
    row = {'Name': str(info.get('model_name') or dev_name or 'Ismeretlen meghajtó').strip(), 'Size': _gb(size) if size else '?',
           'Type': typ, 'Health': health, 'Cls': cls, 'Problems': problems,
           'Hours': _fmt_hours((info.get('power_on_time') or {}).get('hours')),
           'Temp': f'{temp} °C' if temp is not None else '?', 'Serial': str(info.get('serial_number') or '')}
    logging.info(f"[REPORT] Lemez: {row['Name']} [{dev_name}] | {row['Size']} | {typ} | állapot: {health} | "
                 f"üzemidő: {row['Hours']} | hőfok: {row['Temp']}")
    return row


def _smartctl_json(run, cmd):
    """Egy smartctl-hívás JSON-ja → (adat, nem válaszolt-e)."""
    res = run(cmd, encoding='utf-8', timeout=SMART_TIMEOUT)
    if res.returncode == CMD_TIMEOUT_RETURNCODE:
        return {}, True
    data = json.loads(res.stdout) if (res.stdout or '').strip() else {}
    return (data if isinstance(data, dict) else {}), False


def _collect_smart_data(run, smartctl_exe, system_disk=None, excluded=None, win_disks=None, report=None):
    """S.M.A.R.T. adatok smartctl-lel → a riport sorai. Üres lista, ha nincs smartctl vagy nem talált
    lemezt. `system_disk` megadásakor a futó Windows lemezét kihagyja (a neve az `excluded` listába).
    `win_disks` (query_windows_disks): az USB-n bedugott lemez nem a gép része, kimarad
    (`report['external_disks']`), kivéve, ha arról fut a Windows. `report['no_answer']`: a
    PhysicalDrive-számok, amelyek a lekérdezésre nem válaszoltak."""
    report = report if report is not None else {}
    external, no_answer = report.setdefault('external_disks', []), report.setdefault('no_answer', set())
    rows = []
    if not smartctl_exe:
        return rows
    # Friss letöltés után a Defender (felhős ellenőrzés) pár másodpercig blokkolhatja vagy üresen
    # futtathatja az új exét, ezért három próba.
    devices = []
    for attempt in range(1, 4):
        try:
            devices = _smartctl_json(run, [smartctl_exe, "--scan", "-j"])[0].get("devices") or []
        except Exception as e:
            logging.error(f"[REPORT] smartctl --scan hiba (próba {attempt}/3): {e}")
        if devices:
            break
        if attempt < 3:
            logging.warning("[REPORT] smartctl nem talált lemezt, újrapróbálás 2 mp múlva...")
            time.sleep(2)
    if not devices:
        logging.warning("[REPORT] smartctl három próbára sem talált lemezt.")
        return rows
    logging.info(f"[REPORT] smartctl által talált eszközök: {len(devices)}")
    usb = {_int_or_none(d.get('Number')): str(d.get('Model') or '').strip() for d in win_disks or []
           if isinstance(d, dict) and str(d.get('Bus') or '').upper() == 'USB' and not d.get('Boot')}
    seen = set()
    for dev in devices:
        name = dev.get("name")
        if not name:
            continue
        try:
            why = is_system_disk(system_disk, name, None)
            if why:
                logging.warning(f"[REPORT] KIHAGYVA a riportból - a futó Windows lemeze ({why}), a technikus kérésére (teszt-SSD).")
                if excluded is not None:
                    excluded.append(f"{system_disk.get('model') or name} ({why})")
                continue
            number = smartctl_drive_number(name)
            if number is not None and number in usb:
                logging.info(f"[REPORT] Kihagyva: {usb[number] or name} [{name}] - USB-n bedugott (külső) lemez")
                external.append(usb[number] or name)
                continue
            cmd = [smartctl_exe] + (["-d", dev["type"]] if dev.get("type") else []) + ["-a", name, "-j"]
            info = {}
            for attempt in range(1, 3):
                try:
                    info, silent = _smartctl_json(run, cmd)
                except Exception as e:
                    info, silent = {}, False
                    logging.error(f"[REPORT] smartctl -a hiba ({name}, próba {attempt}/2): {e}")
                if silent:
                    logging.error(f"[REPORT] {name}: a lemez {SMART_TIMEOUT} mp alatt sem válaszolt a S.M.A.R.T. lekérdezésre.")
                    no_answer.add(number)
                if info or silent:
                    break
                if attempt < 2:
                    time.sleep(2)
            if not info.get("model_name") and not info.get("user_capacity"):
                # 2026-11-13, Dell Latitude 5300: RAID módú (Intel RST) vezérlő mögötti NVMe, rc=2, üres
                # JSON. A Windows-pótlás (windows_disk_rows) adja meg helyette a lemezt.
                logging.warning(f"[REPORT] smartctl nem tud adatot olvasni: {name} (type={dev.get('type') or '?'}) "
                                f"- RAID/RST vezérlő mögött? A Windows lemezadataiból pótoljuk.")
                continue
            serial = info.get("serial_number", "")
            why = is_system_disk(system_disk, None, serial)
            if why:
                model = str(info.get("model_name") or name).strip()
                logging.warning(f"[REPORT] KIHAGYVA a riportból - a futó Windows lemeze: {model} [{name}] ({why}), "
                                f"a technikus kérésére (teszt-SSD).")
                if excluded is not None:
                    excluded.append(f"{model} ({why})")
                continue
            if serial and serial in seen:
                logging.info(f"[REPORT] Duplikált lemez átugrása (sorozatszám: {serial})")
                continue
            seen.add(serial)
            rows.append(smart_row(info, name))
        except Exception as e:
            # Egy lemez hibás adata nem viheti el a többit (a Windows-pótlás ezt is megkapja).
            logging.error(f"[REPORT] {name}: a S.M.A.R.T. adat nem dolgozható fel: {e}", exc_info=True)
    return rows


def _fmt_hours(power_on):
    if power_on is None:
        return "?"
    try:
        d, h = divmod(int(power_on), 24)
    except (TypeError, ValueError):
        return f"{power_on} óra"
    if d > 0:
        return f"{d} nap {h} óra" if h > 0 else f"{d} nap"
    return f"{h} óra"


# A Windows saját lemezlistája (Storage-modul): a RAID/RST vezérlő mögötti lemezt is látja,
# amit a smartctl nem. A megbízhatósági számláló (kopás/hő/üzemidő) nem minden vezérlőn van.
WINDOWS_DISKS_PS = r"""
$boot = $null
try { $boot = (Get-Partition -DriveLetter ($env:SystemDrive.TrimEnd(':')) -ErrorAction Stop | Get-Disk -ErrorAction Stop).Number } catch {}
$out = @(Get-PhysicalDisk -ErrorAction Stop | ForEach-Object {
    $rc = $null
    try { $rc = $_ | Get-StorageReliabilityCounter -ErrorAction Stop } catch {}
    [PSCustomObject]@{ Number = $_.DeviceId; Model = $_.FriendlyName; Serial = $_.SerialNumber;
        Media = "$($_.MediaType)"; Bus = "$($_.BusType)"; Size = $_.Size; Health = "$($_.HealthStatus)";
        Boot = ($null -ne $boot -and "$($_.DeviceId)" -eq "$boot");
        Wear = $(if ($rc) { $rc.Wear } else { $null });
        Temp = $(if ($rc) { $rc.Temperature } else { $null });
        Hours = $(if ($rc) { $rc.PowerOnHours } else { $null }) }
})
ConvertTo-Json -InputObject $out -Compress
"""


def query_windows_disks(run):
    """A Windows fizikai lemezei (lista), vagy None, ha a lekérdezés elbukott (3. elv)."""
    try:
        res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", WINDOWS_DISKS_PS],
                  encoding='utf-8', timeout=90)
        out = (res.stdout or '').strip()
        data = json.loads(out) if out else None
    except Exception as ex:
        logging.warning(f"[REPORT] A Windows lemezlista lekérdezése elbukott: {ex}")
        return None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        logging.warning(f"[REPORT] A Windows lemezlista nem értelmezhető: {out[:200]!r}")
        return None
    return data


def windows_disk_rows(win_disks, smart_data, system_disk=None, excluded=None, report=None):
    """A smartctl által NEM lefedett belső lemezek riport-sorai a Windows adataiból.

    Kihagyja: a futó Windows lemezét (ha a technikus kérte, `system_disk`), az USB-s lemezeket
    (pendrive/külső doboz, nem a gép része; kivéve, ha arról fut a Windows, és a technikus nem kérte a
    kihagyását), és amit a smartctl már leírt (sorozatszám vagy modellnév egyezik)."""
    no_answer = (report or {}).get('no_answer') or ()
    rows = []
    have_serial = {_norm_serial(s.get('Serial')) for s in smart_data if _norm_serial(s.get('Serial'))}
    have_model = {str(s.get('Name') or '').strip().lower() for s in smart_data}
    for d in win_disks or []:
        if not isinstance(d, dict):
            continue
        model = str(d.get('Model') or '').strip() or 'Ismeretlen meghajtó'
        serial = str(d.get('Serial') or '').strip()
        bus = str(d.get('Bus') or '').strip()
        num = _int_or_none(d.get('Number'))
        if system_disk and num is not None and num == system_disk.get('number'):
            logging.info(f"[REPORT] Windows-lemez kihagyva: {model} - a futó Windows lemeze (PhysicalDrive{num})")
            if excluded is not None and not excluded:
                excluded.append(f"{model} (PhysicalDrive{num})")
            continue
        if bus.upper() == 'USB' and not d.get('Boot'):
            logging.info(f"[REPORT] Windows-lemez kihagyva: {model} - USB-s (külső) lemez")
            continue
        if (_norm_serial(serial) and _norm_serial(serial) in have_serial) or model.lower() in have_model:
            continue
        size = _int_or_none(d.get('Size'))
        media = str(d.get('Media') or '').strip()
        if bus.upper() == 'NVME' or 'nvme' in model.lower():
            typ = "NVMe SSD"
        elif media.upper() in ('SSD', 'HDD'):
            typ = f"{'SATA ' if bus.upper() == 'SATA' else ''}{media.upper()}"
        else:
            typ = bus or "?"
        wear = _int_or_none(d.get('Wear'))
        health_state = str(d.get('Health') or '').strip()
        problems = []
        # A Windows a 0-s kopást akkor is adja, ha a lemez nem jelent ilyet (HDD-nek nincs is): 0-ból csak
        # NVMe-n lesz 100%.
        measured = wear is not None and 0 <= wear <= 100 and media.upper() != 'HDD' and (wear > 0 or typ == 'NVMe SSD')
        if num is not None and num in no_answer:
            health_txt, cls = "Nem válaszolt a S.M.A.R.T. lekérdezésre", HEALTH_BAD
            problems = ['a lemez nem válaszolt a S.M.A.R.T. lekérdezésre - haldokolhat']
        elif health_state.lower() == 'unhealthy':
            health_txt, cls, problems = "HIBÁS (Windows)", HEALTH_BAD, ['a Windows szerint hibás']
        elif health_state.lower() == 'warning':
            health_txt, cls, problems = "Figyelmeztetés (Windows)", HEALTH_WARN, ['a Windows szerint figyelmet igényel']
        elif measured:
            health_txt, cls = f"{100 - wear}%", _life_class(100 - wear)
        elif health_state.lower() == 'healthy':
            health_txt, cls = "Rendben (Windows)", HEALTH_GOOD
        else:
            health_txt, cls = "Ismeretlen", ''
        temp = _int_or_none(d.get('Temp'))
        row = {"Name": model, "Size": _gb(size) if size else "?", "Health": health_txt, "Cls": cls, "Problems": problems,
               "Hours": _fmt_hours(_int_or_none(d.get('Hours'))),
               "Temp": f"{temp} °C" if temp else "?", "Type": typ, "Serial": serial}
        logging.info(f"[REPORT] Lemez (Windows-adatból, smartctl nem olvasta): {model} | {row['Size']} | "
                     f"{typ} | busz={bus or '?'} | Health: {health_txt} | Temp: {row['Temp']}")
        rows.append(row)
    return rows


def physical_gpus(gpu_list):
    """Csak a gépben valóban jelen lévő videókártyák (2026-11-13, Dell Latitude 5300: a riport
    két "USB Mobile Monitor Virtual Display" szoftveres kijelzőt is videókártyának írt).

    Valódi = PCI-buszon (ARM-gépen ACPI-n) ülő eszköz, ami nincs "nincs csatlakoztatva" (45-ös
    kód) állapotban. A virtuális kijelzők (ROOT\\, SWD\\, USB\\ IddCx) kimaradnak. Ha egy sem
    marad (ismeretlen platform / hiányzó PNPDeviceID), a teljes listát adjuk - a nemtudás nem
    "nincs videókártya"."""
    keep, dropped = [], []
    for gd in gpu_list:
        pnp = str(gd.get('PNPDeviceID') or '').upper()
        present = _int_or_none(gd.get('ConfigManagerErrorCode')) != 45
        (keep if present and pnp.startswith(('PCI\\', 'ACPI\\')) else dropped).append(gd)
    if dropped:
        logging.info("[REPORT] Videókártya-listából kihagyva (virtuális vagy nem csatlakoztatott): " +
                     "; ".join(f"{d.get('Name')} [{d.get('PNPDeviceID') or '-'}]" for d in dropped))
    if not keep and gpu_list:
        logging.warning("[REPORT] Egy valódi (PCI) videókártya sem azonosítható - a teljes lista marad.")
        return list(gpu_list)
    return keep


def _int_or_none(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def parse_batteries(stdout):
    """A riport akku-szkriptjének JSON-ja → [{'name','manufacturer','design','full'}],
    MINDEN akkuval (a T440s-ben kettő van; 2026-10-21-ig csak az első került a riportba).
    Az olvashatatlan kapacitás `None`, nem 0 (3. elv)."""
    text = (stdout or '').strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError as e:
        logging.warning(f"[REPORT] Akkumulátor JSON értelmezési hiba (akku-szekció kimarad): {e}; "
                        f"kimenet: {text[:300]!r}")
        return []
    if isinstance(data, dict):  # régi PowerShell egy elemnél kibonthatja a tömböt
        data = [data]
    out = []
    for b in data:
        if not isinstance(b, dict):
            continue
        raw_full, raw_cycles = _int_or_none(b.get('Full')), _int_or_none(b.get('Cycles'))
        wmi_full, wmi_cycles = _int_or_none(b.get('WmiFull')), _int_or_none(b.get('WmiCycles'))
        # A 0 nem mérés (2026-12-08, Dell Latitude 7490, gyári akku: Full=0, Cycles=0;
        # 2026-11-13, Dell Latitude 5300: valós kapacitás mellett is Cycles=0). Ilyenkor
        # a WMI-tanú pozitív értéke számít, ha van; különben None = „nem mérhető”.
        full = raw_full if raw_full else (wmi_full if wmi_full else None)
        cycles = raw_cycles if raw_cycles else (wmi_cycles if wmi_cycles else None)
        out.append({'name': str(b.get('Name') or '').strip(),
                    'manufacturer': str(b.get('Manufacturer') or '').strip(),
                    'design': _int_or_none(b.get('Design')) or None,
                    'full': full,
                    'cycles': cycles,
                    'remaining': _int_or_none(b.get('Remaining')),
                    'power_online': b.get('PowerOnline'),
                    'charging': b.get('Charging')})
        logging.info(f"[REPORT] Akku nyers: {b.get('Manufacturer')} {b.get('Name')}: batteryreport "
                     f"Design={b.get('Design')} Full={b.get('Full')} Cycles={b.get('Cycles')} | WMI "
                     f"FullCharged={b.get('WmiFull')} CycleCount={b.get('WmiCycles')} "
                     f"Remaining={b.get('Remaining')} PowerOnline={b.get('PowerOnline')} "
                     f"Charging={b.get('Charging')}")
    logging.info(f"[REPORT] Akkumulátorok: {len(out)} db - " +
                 ("; ".join(f"{b['manufacturer']} {b['name']}: gyári={b['design']} "
                            f"jelenlegi={b['full']} mWh, ciklus={b['cycles']}" for b in out) or "nincs"))
    return out


def _is_portable():
    """Hordozható gép-e (laptop/tablet) a firmware szerint; nem eldönthető → False
    (ilyenkor a régi viselkedés: akku nélkül nincs akku-szekció)."""
    try:
        from app import win32
        role = win32.platform_role()
    except Exception as e:
        logging.warning(f"[REPORT] A géptípus (platform role) nem olvasható: {e}")
        return False
    logging.info(f"[REPORT] Géptípus (platform role): {role} -> "
                 f"{'hordozható' if role in (2, 8) else 'nem hordozható / nem eldönthető'}")
    return role in (2, 8)


def _unmeasured_reason(b):
    """Miért nincs kapacitás-mérés - csak abból, amit a gép ténylegesen jelentett."""
    r = b.get('remaining')
    if r:
        return f"van töltése ({r} mWh), de a gép nem jelent kapacitást"
    if r == 0:
        return "0 töltést jelent: lemerült vagy hibás - töltsd, és készítsd újra a riportot"
    return "a gép nem jelent kapacitást"


def battery_notes(batteries, laptop, failed):
    """A technikusnak kiírandó figyelmeztetések az akkuról (a riport készítésekor)."""
    if failed:
        return ["az akku adatai nem olvashatók (a lekérdezés elbukott) - a lapon „nem olvasható”"]
    if not batteries:
        return (["laptop, de a Windows nem lát akkumulátort - nincs a gépben, vagy nem érintkezik"]
                if laptop else [])
    notes = []
    for i, b in enumerate(batteries, 1):
        who = f"{i}. akku" if len(batteries) > 1 else "az akku"
        if b['design'] and not b['full']:
            notes.append(f"{who} kapacitása nem mérhető: {_unmeasured_reason(b)}")
    return notes


def battery_section_html(batteries, laptop=False, failed=False):
    """Az akku-szekció HTML-je: egy oszlop akkunként (egy akkunál nincs fejléc-sor).

    A lapra csak mért adat kerül (2026-12-08, explicit user decision: *„szar informaciot
    ne irjunk rá a lapra … ha nincs benne akksi azt is írja ki”*): a 0/hiányzó kapacitás
    „nem mérhető”, nem „0 mWh / 0%”; a ciklus-sor csak valódi (>0) számmal jelenik meg;
    laptopon akku nélkül kiírjuk, hogy nincs akku."""
    if not batteries:
        if not (laptop or failed):
            return ''
        msg = ("⚠️ Az akku adatai nem olvashatók" if failed else
               "⚠️ Nincs akkumulátor (a gépben nincs, vagy nem érintkezik)")
        return f"""
        <div class="section">
            <h2>🔋 Akkumulátor Állapot</h2>
            <table><tr><th>Állapot</th><td>{msg}</td></tr></table>
        </div>"""

    def health(b):
        if not b['design']:
            return '<span class="badge health-Warning">nem olvasható</span>'
        if not b['full']:
            return (f'<span class="badge health-Warning">nem mérhető</span><br>'
                    f'<span style="font-size:11px">{html_escape(_unmeasured_reason(b))}</span>')
        pct = round(b['full'] / b['design'] * 100)
        cls = "health-Healthy" if pct > 80 else "health-Warning" if pct > 50 else "health-Unhealthy"
        icon = "🔋" if pct >= 20 else "⚠️"
        return (f'<span style="font-size:18px; vertical-align:middle;">{icon}</span> '
                f'<span class="badge {cls}" style="font-size:13px; padding:4px 8px;">{pct}%</span>')

    def mwh(v):
        return f"{v} mWh" if v else "nem mérhető"

    def row(title, cells):
        return f"<tr><th>{title}</th>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"

    head = ''
    if len(batteries) > 1:
        head = row('', [f"<b>{i}. akku</b><br><span style='color:#888;font-size:11px'>"
                        f"{html_escape(' '.join(x for x in (b['manufacturer'], b['name']) if x))}</span>"
                        for i, b in enumerate(batteries, 1)])
    # a firmware-ek nagy része nem számolja a ciklust (0-t ad): csak valódi számot írunk ki
    cycle_row = (row('Töltési ciklusok', [str(b['cycles']) if b['cycles'] else '-' for b in batteries])
                 if any(b['cycles'] for b in batteries) else '')
    title = f"🔋 Akkumulátor Állapot ({len(batteries)} db)" if len(batteries) > 1 else "🔋 Akkumulátor Állapot"
    return f"""
        <div class="section">
            <h2>{title}</h2>
            <table>
                {head}
                {row('Gyári kapacitás', [mwh(b['design']) for b in batteries])}
                {row('Jelenlegi max.', [mwh(b['full']) for b in batteries])}
                {cycle_row}
                {row('Egészség', [health(b) for b in batteries])}
            </table>
        </div>"""


# A nyomtatott riport lapja: A4, a riport `@page`-ével egyező 15 mm-es margóval. A WebView2
# PDF-motorja ezt KÜLÖN kapja (a CSS @page size-ot nem veszi figyelembe, alapból Letter).
PRINT_PAGE_W_MM = 210
PRINT_PAGE_H_MM = 297
PRINT_MARGIN_MM = 15
# Ha a kész PDF mégis 1 lapnál több, ennyi mm-rel kisebb hasznos lapmagassággal generáljuk
# újra (a riport igazítója ehhez kicsinyít); az első elem a változatlan riport.
PRINT_FIT_SHRINK_MM = (0, 6, 12, 20, 30, 45, 70)


def with_fit_shrink(html, shrink_mm):
    """A riport HTML-je úgy, hogy az egyoldalas igazító `shrink_mm`-rel kisebb lapmagasságra
    mérjen (a #page-ruler magasságát írja felül; a stíluslap !important-ja a soron belüli
    stílust is felülírja). Ha a riportban nincs vonalzó, változatlanul adja vissza (WARNING)."""
    if 'id="page-ruler"' not in html or '</head>' not in html:
        logging.warning("[REPORT] A riportban nincs #page-ruler / </head> - a szűkítés nem alkalmazható.")
        return html
    usable = PRINT_PAGE_H_MM - 2 * PRINT_MARGIN_MM
    style = f'<style>#page-ruler {{ height: calc({usable}mm - {float(shrink_mm)}mm) !important; }}</style>'
    return html.replace('</head>', style + '\n</head>', 1)


def pdf_media_box(pdf_path):
    """A PDF első MediaBox-a mm-ben ('210x297 mm'), naplózáshoz; None, ha nem olvasható."""
    try:
        with open(pdf_path, 'rb') as f:
            data = f.read()
    except OSError:
        return None
    m = re.search(rb'/MediaBox\s*\[\s*([\d.\-]+)\s+([\d.\-]+)\s+([\d.\-]+)\s+([\d.\-]+)\s*\]', data)
    if not m:
        return None
    x0, y0, x1, y1 = (float(v) for v in m.groups())
    return f"{(x1 - x0) * 25.4 / 72:.0f}x{(y1 - y0) * 25.4 / 72:.0f} mm"


def pdf_page_count(pdf_path):
    """Egy PDF oldalszáma, külső csomag nélkül. Visszatérés: int, vagy None, ha nem
    állapítható meg (a nemtudás nem 1 oldal - 3. elv).

    Két független jel: a lapfa gyökerének `/Count`-ja (a legnagyobb, mert a gyökér az
    összeset számolja) és a `/Type /Page` objektumok száma. A Chromium (Skia) PDF-je
    tömörítetlen objektumokat ír, tehát mindkettő olvasható; ha a kettő ellentmond,
    a nagyobbat adjuk (egy második lap letagadása a rosszabb tévedés)."""
    try:
        with open(pdf_path, 'rb') as f:
            data = f.read()
    except OSError as e:
        logging.warning(f"[REPORT] A PDF nem olvasható az oldalszámhoz ({pdf_path}): {e}")
        return None
    counts = [int(x) for x in re.findall(rb'/Type\s*/Pages\b[^>]*?/Count\s+(\d+)', data)]
    counts += [int(x) for x in re.findall(rb'/Count\s+(\d+)[^>]*?/Type\s*/Pages\b', data)]
    pages = len(re.findall(rb'/Type\s*/Page(?![a-zA-Z])', data))
    best = max(counts + [pages]) if (counts or pages) else 0
    return best or None


# Mit nem adott meg a Windows: a riport ettől még elkészül, de a technikus a lap előtt tudja.
HW_PARTS = (('CPU', 'processzor'), ('RAM', 'memória-modulok'), ('GPU', 'videókártya'), ('OS', 'operációs rendszer'))


def _query_hardware(run, script):
    """A WMI hardver-szkript kimenete szótárként. Üres vagy csonka válaszra egyszer újrapróbálja, utána
    érthető hibával áll meg (2026-12-29-ig a `json.loads` nyers angol hibája ment a képernyőre)."""
    for attempt in range(1, 3):
        res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], encoding='utf-8', timeout=180)
        out = (res.stdout or '').strip()
        try:
            data = json.loads(out)
            if isinstance(data, dict) and (attempt > 1 or all(data.get(k) for k, _n in HW_PARTS)):
                return data
            logging.warning(f"[REPORT] Hiányos hardver-adat (próba {attempt}/2): {sorted(data)}")
        except (ValueError, TypeError) as e:
            logging.warning(f"[REPORT] A hardver-adatok nem értelmezhetők (próba {attempt}/2, kód: {res.returncode}): {e}; "
                            f"kimenet: {out[:200]!r}")
        if attempt < 2:
            time.sleep(2)
    raise Exception("A Windows nem adta meg a gép hardver-adatait (WMI). Várj egy percet, és próbáld újra; "
                    "ha így is ez jön, indítsd újra a gépet.")


def machine_title(cs, bb, product=None):
    """A gép neve a lapra: „HP EliteDesk 800 G2 SFF”, „LENOVO ThinkPad T14 Gen 1 (20Q1S1VF00)”, összerakott
    gépnél az alaplapé. A Lenovo `Model`-je csak típuskód, a nevét a ComputerSystemProduct adja."""
    from app import logupload_core, machine_core

    def pick(first, second):
        for v in (first, second):
            v = str(v or '').strip()
            if v.lower() not in ('system manufacturer', 'system product name', 'not applicable') and not machine_core.is_placeholder(v):
                return v
        return ''
    vendor = logupload_core._trim_vendor_suffix(pick(cs.get('Manufacturer'), bb.get('Manufacturer')))
    model, product = pick(cs.get('Model'), bb.get('Product')), str(product or '').strip()
    if vendor.lower() == 'lenovo' and model and re.search(r'[A-Za-z]{3,}.*\d', product) and product.lower() != model.lower():
        model = f'{product} ({model})'
    if model and vendor and not logupload_core._name_covers_vendor(model, vendor):
        return f'{vendor} {model}'
    return model or vendor or 'Ismeretlen gép'


def report_path():
    """A gép riportjának helye (egy gépnévhez egy fájl, az új felülírja a régit)."""
    return os.path.join(_app_data_dir(), f"Rendszer_Riport_{os.environ.get('COMPUTERNAME', 'PC')}.html")


def last_report():
    """A legutóbb elkészült riport: {'path', 'when', 'model'} vagy None. A gép típusa a fájlból jön: a bolt
    teszt-SSD-je gépről gépre vándorol, tehát egy régi riport egy MÁSIK gépé is lehet."""
    path = report_path()
    try:
        when = datetime.fromtimestamp(os.path.getmtime(path)).strftime('%Y-%m-%d %H:%M')
        with open(path, encoding='utf-8', errors='replace') as f:
            m = re.search(r'Gép típusa: <strong[^>]*>(.*?)</strong>', f.read())
    except OSError:
        return None
    return {'path': path, 'when': when, 'model': html_unescape(m.group(1)).strip() if m else ''}


def generate_system_report(run, smartctl_exe=None, note=None, skip_system_disk=False, report=None, cancelled=None):
    """A teljes HTML rendszer-riport generálása. Visszatérés: a mentett fájl útvonala
    (az _app_data_dir()-ben); hibánál kivételt dob.

    skip_system_disk: a futó Windows lemezét (a szerviz USB-s teszt-SSD-jét) kihagyja a
    háttértárak közül. Ha a rendszerlemez nem azonosítható, NEM hagy ki semmit - ezt a
    `report` dict 'system_disk_unknown' kulcsa jelzi a hívónak, a kihagyott lemezeket
    pedig az 'excluded_disks' lista. További kulcsok a technikusnak: 'external_disks' (USB-n bedugott,
    kihagyott lemezek), 'disk_notes' (gondos lemezek), 'missing' (amit a Windows nem adott meg).
    cancelled: opcionális, True = Mégse: `DownloadCancelled`, és a gép előző riportja érintetlen marad."""
    if report is None:
        report = {}
    report['excluded_disks'] = []
    report['system_disk_unknown'] = False
    system_disk = None
    if skip_system_disk:
        system_disk = find_system_disk(run)
        report['system_disk_unknown'] = system_disk is None
    win_disks = query_windows_disks(run)
    smart_data = _collect_smart_data(run, smartctl_exe, system_disk, report['excluded_disks'], win_disks, report)
    smart_data += windows_disk_rows(win_disks, smart_data, system_disk, report['excluded_disks'], report)
    report['disk_notes'] = [f"{r['Name']}: {', '.join(r['Problems'])}" for r in smart_data if r['Problems']]
    for n in report['disk_notes']:
        logging.warning(f"[REPORT] Lemez-gond: {n}")
    if system_disk and not report['excluded_disks'] and smartctl_exe:
        logging.warning(f"[REPORT] A rendszerlemez (PhysicalDrive{system_disk['number']}, "
                        f"{system_disk['model']!r}) egyik smartctl-eszközzel sem párosítható - "
                        f"nem hagytunk ki semmit.")

    # Akkumulátor információk
    batt_script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$tempXML = "$env:TEMP\batt_$(Get-Random).xml"
try {
    $pc = (powercfg /batteryreport /xml /output $tempXML 2>&1) -join ' '
    # 0x10d2 = nincs akku a gépben (asztali gép) - ez eredmény, nem hiba
    if (-not (Test-Path $tempXML) -and $pc -match '0x10d2') { '[]'; return }
    [xml]$batt = Get-Content $tempXML -ErrorAction Stop
    # MINDEN akku kell (a ThinkPad T440s-ben kettő van: belső + cserélhető)
    $list = @(foreach ($b in @($batt.BatteryReport.Batteries.Battery)) {
        if ($b) { @{Name=$b.Id; Manufacturer=$b.Manufacturer; Design=$b.DesignCapacity; Full=$b.FullChargeCapacity; Cycles=$b.CycleCount} }
    })
    # Második tanú az akku-driver WMI-osztályaiból (2026-12-08, Dell Latitude 7490: a
    # batteryreport Full=0-t adott). Csak EGY akkunál párosítható biztosan: több akkunál
    # a WMI-példányok sorrendje nem bizonyíthatóan egyezik a batteryreportéval.
    if ($list.Count -eq 1) {
        try {
            $st = @(Get-CimInstance -Namespace root\wmi -ClassName BatteryStatus -ErrorAction Stop)
            if ($st.Count -eq 1) {
                $list[0].Remaining = $st[0].RemainingCapacity
                $list[0].PowerOnline = $st[0].PowerOnline
                $list[0].Charging = $st[0].Charging
            }
        } catch { [Console]::Error.WriteLine("BATTWMI|BatteryStatus: $_") }
        try {
            $fc = @(Get-CimInstance -Namespace root\wmi -ClassName BatteryFullChargedCapacity -ErrorAction Stop)
            if ($fc.Count -eq 1) { $list[0].WmiFull = $fc[0].FullChargedCapacity }
        } catch { [Console]::Error.WriteLine("BATTWMI|BatteryFullChargedCapacity: $_") }
        try {
            $cc = @(Get-CimInstance -Namespace root\wmi -ClassName BatteryCycleCount -ErrorAction Stop)
            if ($cc.Count -eq 1) { $list[0].WmiCycles = $cc[0].CycleCount }
        } catch { [Console]::Error.WriteLine("BATTWMI|BatteryCycleCount: $_") }
    }
    ConvertTo-Json -InputObject $list -Compress
} catch { [Console]::Error.WriteLine("BATTERR|$_") }
finally {
    if (Test-Path $tempXML) { Remove-Item $tempXML -Force -ErrorAction SilentlyContinue }
}
"""
    res_batt = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", batt_script], encoding='utf-8', timeout=90)
    batt_err = res_batt.stderr or ''
    batt_failed = 'BATTERR|' in batt_err or (res_batt.returncode != 0 and not (res_batt.stdout or '').strip())
    if batt_failed:
        logging.warning(f"[REPORT] Az akkumulátor-riport lekérdezése elbukott: rc={res_batt.returncode}, "
                        f"{batt_err.strip()[:300]}")
    if 'BATTWMI|' in batt_err:
        # csak a második tanú hiányzik - a batteryreport adata ettől még érvényes
        logging.info(f"[REPORT] Akku WMI-tanú nem olvasható: "
                     f"{' | '.join(l for l in batt_err.splitlines() if 'BATTWMI|' in l)[:300]}")
    batteries = parse_batteries(res_batt.stdout)
    if not batteries and not batt_failed and (res_batt.stdout or '').strip() not in ('[]', ''):
        batt_failed = True  # olvashatatlan JSON (parse_batteries már WARNING-ot írt)
    laptop = _is_portable()
    report['battery_notes'] = battery_notes(batteries, laptop, batt_failed)
    for n in report['battery_notes']:
        logging.warning(f"[REPORT] Akku: {n}")

    # Alapvető WMI hardver adatok
    ps_script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$data = @{}
try { $data.CS = Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer, Model | ConvertTo-Json -Compress } catch {}
try { $data.CSP = Get-CimInstance Win32_ComputerSystemProduct | Select-Object Version | ConvertTo-Json -Compress } catch {}
try { $data.BB = Get-CimInstance Win32_BaseBoard | Select-Object Manufacturer, Product | ConvertTo-Json -Compress } catch {}
try { $data.CPU = Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores, NumberOfLogicalProcessors | ConvertTo-Json -Compress } catch {}
try { $data.RAM = @(Get-CimInstance Win32_PhysicalMemory | Select-Object Capacity, Speed, Manufacturer, PartNumber, SMBIOSMemoryType) | ConvertTo-Json -Compress } catch {}
try { $data.RAMTotal = Get-CimInstance Win32_ComputerSystem | Select-Object TotalPhysicalMemory | ConvertTo-Json -Compress } catch {}
try {
    # Win32_VideoController.AdapterRAM egy 32 bites (UInt32) WMI mezo, ami max. kb. 4 GB-ot
    # tud kifejezni - 4 GB-nal tobb VRAM eseten (pl. egy 12 GB-os RTX 3060-nal) a legtobb
    # modern driver (kulonosen NVIDIA) emiatt egy 0xFFFFFFFF "tullepes" ertekkel ter vissza,
    # ami byte-ban ertelmezve pont ~4.0 GB-nak nez ki - EZ HAMIS, nem a tenyleges VRAM meret.
    # A valodi (64 bites) ertek a registry-ben van, ugyanott, ahonnan a GPU-Z/HWiNFO is
    # kiolvassa: a video-adapter osztaly (Class GUID) alatti szamozott almappak
    # HardwareInformation.qwMemorySize erteke - a megfelelo almappat a MatchingDeviceId
    # (PNPDeviceID elotag) alapjan azonositjuk.
    $gpus = Get-CimInstance Win32_VideoController | Select-Object Name, AdapterRAM, PNPDeviceID, ConfigManagerErrorCode
    $result = @()
    $regBase = "HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    foreach ($gpu in $gpus) {
        $vram = [int64]0
        if ($gpu.AdapterRAM) { $vram = [int64]$gpu.AdapterRAM }
        if (Test-Path $regBase) {
            $matched = $null
            Get-ChildItem $regBase -ErrorAction SilentlyContinue | Where-Object { $_.PSChildName -match '^\d{4}$' } | ForEach-Object {
                if (-not $matched) {
                    $props = Get-ItemProperty -Path $_.PSPath -ErrorAction SilentlyContinue
                    if ($props.MatchingDeviceId -and $gpu.PNPDeviceID -and $gpu.PNPDeviceID.ToLower().StartsWith($props.MatchingDeviceId.ToLower())) {
                        if ($props.'HardwareInformation.qwMemorySize') {
                            $matched = [int64]$props.'HardwareInformation.qwMemorySize'
                        }
                    }
                }
            }
            if ($matched -and $matched -gt 0) { $vram = $matched }
        }
        $result += [PSCustomObject]@{ Name = $gpu.Name; AdapterRAM = $vram; PNPDeviceID = $gpu.PNPDeviceID; ConfigManagerErrorCode = $gpu.ConfigManagerErrorCode }
    }
    $data.GPU = (@($result) | ConvertTo-Json -Compress)
} catch {}
try { $data.OS = Get-CimInstance Win32_OperatingSystem | Select-Object Caption, OSArchitecture | ConvertTo-Json -Compress } catch {}
ConvertTo-Json $data
"""
    raw_data = _query_hardware(run, ps_script)
    report['missing'] = [name for key, name in HW_PARTS if not raw_data.get(key)]
    if report['missing']:
        logging.warning(f"[REPORT] A Windows nem adta meg: {', '.join(report['missing'])}")

    def safe_json(k):
        try:
            return json.loads(raw_data.get(k, "{}")) if raw_data.get(k) else {}
        except Exception:
            return {}

    def safe_json_list(k):
        try:
            parsed = json.loads(raw_data.get(k, "[]")) if raw_data.get(k) else []
            return parsed if isinstance(parsed, list) else [parsed]
        except Exception:
            return []

    cs = safe_json("CS")
    bb = safe_json("BB")
    pc_model = machine_title(cs, bb, safe_json("CSP").get("Version"))

    cpu = safe_json("CPU")
    if isinstance(cpu, list) and len(cpu) > 0:
        cpu = cpu[0]
    ram_list = safe_json_list("RAM")
    gpu_list = physical_gpus(safe_json_list("GPU"))
    os_info = safe_json("OS")

    # HTML Generator (Kompakt A4 méretre optimalizálva, 2 oszlopos grid)
    # g(): WMI/CIM néha a kulcsot megtartja null értékkel ("None" jelenne meg helyette);
    # e(): minden hardver-/firmware-eredetű string HTML-escape-elve kerül a riportba,
    # nehogy egy '<'/'>'/'&'-et tartalmazó modell-/gyártónév eltörje a HTML-t.
    def g(d, key, default='?'):
        v = d.get(key, default)
        if v is None:
            return default
        # A WMI több mezőt szóközökkel tölt ki fix hosszúra (a Win32_Processor.Name pl.
        # 'AMD Ryzen 5 5600 6-Core Processor              ' alakban jön) - HTML-ben ez nem
        # látszik, de bemásolva/PDF-be mentve igen, ezért a szöveges értékeket trimmeljük.
        return v.strip() if isinstance(v, str) else v

    def e(value):
        return html_escape(str(value))

    html = f"""<!DOCTYPE html>
<html lang="hu">
<head>
<meta charset="UTF-8">
<style>
@page {{ size: A4; margin: 15mm; }}
/* Nyomtatáskor a böngészők alapból eldobják a háttérszíneket (tintaspórolás) - enélkül a
sötét "Gyors Összefoglaló" doboz és a színes badge-ek is simán fehérré válnának nyomtatva/
PDF-be mentve, pedig pont a kontraszt a lényegük. */
* {{ -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; color-adjust: exact !important; }}
body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: #fff; color: #333; margin: 0 auto; padding: 20px; font-size: 13px; overflow-x: hidden; max-width: 180mm; box-sizing: border-box; }}
h1 {{ color: #46286e; border-bottom: 2px solid #d488ff; padding-bottom: 5px; font-size: 24px; margin-bottom: 5px; }}
.subtitle {{ color: #666; font-size: 13px; margin-top: 0; margin-bottom: 20px; }}
.grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; align-items: start; }}
.section {{ background: #f9f6ff; padding: 10px 14px; border-radius: 6px; border-left: 4px solid #b855ff; margin-bottom: 10px; page-break-inside: avoid; break-inside: avoid; }}
.item-block {{ page-break-inside: avoid; break-inside: avoid; }}
.section h2 {{ margin-top: 0; color: #46286e; font-size: 16px; margin-bottom: 10px; border-bottom: 1px solid #e0d8f0; padding-bottom: 4px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
th, td {{ padding: 6px 8px; text-align: left; border-bottom: 1px solid #e0d8f0; }}
th {{ background: #eee8f8; color: #46286e; width: 35%; font-weight: 600; }}
.item-title {{ font-weight: bold; color: #46286e; margin-top: 8px; margin-bottom: 4px; font-size: 13px; }}
.badge {{ display: inline-block; padding: 2px 6px; border-radius: 8px; font-size: 11px; font-weight: bold; background: #e0d8f0; color: #46286e; margin-left: 5px; }}
.health-Healthy {{ background: #d4edda; color: #155724; border: 1px solid #c3e6cb; }}
.health-Warning {{ background: #fff3cd; color: #856404; border: 1px solid #ffeeba; }}
.health-Unhealthy {{ background: #f8d7da; color: #721c24; border: 1px solid #f5c6cb; }}
.section.summary-box {{ background: #2b2b30; border: 2px solid #111; border-left: 4px solid #6b6b74; color: #eaeaea; box-shadow: 0 4px 16px rgba(0,0,0,0.3); }}
.section.summary-box h2 {{ color: #fff; border-bottom: 1px solid #55555c; }}
.summary-list {{ list-style: none; margin: 0; padding: 0; }}
.summary-list li {{ padding: 7px 0; border-bottom: 1px solid rgba(255,255,255,0.08); font-size: 12.5px; }}
.summary-list li:last-child {{ border-bottom: none; }}
.summary-list b {{ color: #d488ff; font-weight: 600; }}
.summary-list .si {{ display: inline-block; width: 22px; }}
.note-section {{ margin-top: 4px; padding: 10px 14px; border: 1px dashed #999; border-radius: 6px; background: #fafafa; page-break-inside: avoid; }}
.note-section h2 {{ margin: 0 0 6px 0; color: #46286e; font-size: 14px; }}
.note-content {{ font-family: 'Roboto', 'Segoe UI', -apple-system, sans-serif; font-weight: 500; font-size: 19px; color: #2a2a2a; }}
.note-line {{ min-height: 28px; line-height: 28px; border-bottom: 1px solid #ccc; white-space: pre-wrap; word-break: break-word; }}
/* flow-root: a gyerekek margója (a h1 16 px-es felső margója) NEM csúszhat ki a gyökérből,
különben a scrollHeight nem számolja, és az egyoldalas mérés ennyivel alulbecsül - mérve
2026-09-25: 5-7 beírt megjegyzés-sornál emiatt lett 2 oldalas a nyomtatás. */
#report-root {{ display: flow-root; }}
</style>
</head>
<body>
<div id="page-ruler" style="position:absolute; visibility:hidden; height:267mm; width:1px; top:0; left:0;"></div>
<div id="report-root">
<h1>DriverVarázsló - Rendszer Adatlap</h1>
<p class="subtitle">Gép típusa: <strong style="color:#000; font-size:14px;">{e(pc_model)}</strong> | Generálva: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>

<div class="grid">
    <div class="col">
        <div class="section">
            <h2>💻 Operációs Rendszer</h2>
            <table>
                <tr><th>Verzió</th><td>{e(g(os_info, 'Caption', 'Ismeretlen'))} ({e(g(os_info, 'OSArchitecture', 'Ismeretlen'))})</td></tr>
            </table>
        </div>

        <div class="section">
            <h2>🧠 Processzor (CPU)</h2>
            <table>
                <tr><th>Modell</th><td>{e(g(cpu, 'Name', 'Ismeretlen'))}</td></tr>
                <tr><th>Magok / Szálak</th><td>{e(g(cpu, 'NumberOfCores'))} Mag / {e(g(cpu, 'NumberOfLogicalProcessors'))} Szál</td></tr>
            </table>
        </div>

        <div class="section">
            <h2>🧩 Memória (RAM)</h2>"""

    tot_gb = ram_total_text(ram_list, safe_json("RAMTotal").get('TotalPhysicalMemory'))

    # A modulok típusa (DDR4/DDR5) és gyártója - a fejlécben csak akkor, ha MINDEN modulra
    # ugyanaz jött ki: egy vegyes gépen a "63.9 GB DDR4, G.Skill" összevonás hazudna.
    ram_types = {ram_type_name(r.get('SMBIOSMemoryType')) for r in ram_list} if ram_list else set()
    ram_type = ram_types.pop() if len(ram_types) == 1 else None
    ram_vendors = {ram_vendor(r.get('Manufacturer'), r.get('PartNumber')) for r in ram_list} if ram_list else set()
    ram_brand = ram_vendors.pop() if len(ram_vendors) == 1 else None

    head_bits = [tot_gb]
    if ram_type:
        head_bits.append(ram_type)
    ram_head = " ".join(head_bits)
    ram_detail = f"{len(ram_list)} db modul" + (f", {ram_brand}" if ram_brand else "")
    html += f"<p style='margin: 0 0 8px 0;'><strong>Összes fizikai memória:</strong> {e(ram_head)} ({e(ram_detail)})</p>"
    if ram_list:
        html += "<table><tr><th>Gyártó / Cikkszám</th><th>Kapacitás</th><th>Sebesség</th></tr>"
        for r in ram_list:
            cap = r.get('Capacity')
            cap_gb = _gb(cap) if cap else "?"

            # A gyártó a Manufacturer mezőből, a JEDEC kódból VAGY a cikkszám prefixéből
            # (sok BIOS szó szerint 'Unknown'-t ír a mezőbe - lásd a ram_vendor mérését).
            vendor = ram_vendor(r.get('Manufacturer'), r.get('PartNumber'))
            part = str(g(r, 'PartNumber', '')).strip()
            if vendor and part:
                cell = f"<b>{e(vendor)}</b> {e(part)}"
            elif vendor:
                cell = f"<b>{e(vendor)}</b>"
            else:
                # Ismeretlen gyártó: a cikkszámot MAGÁBAN írjuk ki - az 'Unknown' szó
                # gyártóként kiírva egy nemtudást állítana ténynek.
                cell = e(part) if part else "<i>nincs adat</i>"
            html += f"<tr><td>{cell}</td><td>{e(cap_gb)}</td><td>{e(g(r, 'Speed'))} MHz</td></tr>"
        html += "</table>"
        logging.info("[REPORT] RAM: %d modul, típus=%s, gyártó=%s (Manufacturer='%s', PartNumber='%s')",
                     len(ram_list), ram_type or "ismeretlen", ram_brand or "ismeretlen",
                     str(g(ram_list[0], 'Manufacturer', '')).strip(),
                     str(g(ram_list[0], 'PartNumber', '')).strip())

    html += """</div>
    </div>

    <div class="col">"""

    # Akku szekció ha van (minden akku egy oszlop)
    html += battery_section_html(batteries, laptop=laptop, failed=batt_failed)

    html += """
        <div class="section">
            <h2>🎮 Videókártyák (GPU)</h2>"""

    gpu_summary_list = []
    if not gpu_list:
        html += "<p>Nincs adat a videókártyáról.</p>" if 'videókártya' in report['missing'] else "<p>Nem található videókártya.</p>"
    else:
        gpu_blocks = []
        for gd in gpu_list:
            name = g(gd, 'Name', 'Ismeretlen')
            ram = gd.get('AdapterRAM')
            if ram:
                ram_gb = round(int(ram)/(1024**3), 1)
                ram_gb_str = f"{ram_gb} GB"
                if ("intel" in name.lower() or "amd radeon" in name.lower() or "vega" in name.lower()) and ram_gb <= 2.0:
                    ram_gb_str += " (Megosztott / Dinamikus VRAM)"
            else:
                ram_gb_str = "Ismeretlen"

            gpu_blocks.append(f"<div class='item-block'><table><tr><th>Modell</th><td>{e(name)}</td></tr><tr><th>VRAM</th><td>{e(ram_gb_str)}</td></tr></table></div>")
            gpu_summary_list.append(f"{name} ({ram_gb_str})")
        html += "<br>".join(gpu_blocks)

    html += """</div>
        <div class="section">
            <h2>💾 Háttértárak (S.M.A.R.T. Adatok)</h2>"""

    storage_summary_list = []
    if not smart_data and report['excluded_disks']:
        # Mindent kihagytunk, ami volt: a "nem olvasható a S.M.A.R.T." itt valótlan lenne.
        html += "<p>Nem található más háttértár a gépben.</p>"
    elif not smart_data:
        html += "<p>Nem található háttértár információ vagy nem olvasható a S.M.A.R.T.</p>"
    else:
        smart_blocks = []
        for s in smart_data:
            smart_blocks.append(f"""<div class="item-block"><div class="item-title">{e(s['Name'])} <span class="badge">{e(s['Size'])}</span> <span class="badge">{e(s['Type'])}</span></div>
                <table>
                    <tr><th>Állapot</th><td><span class="badge {s['Cls']}">{'⚠️' if s['Problems'] else '❤️'} {e(s['Health'])}</span></td></tr>
                    <tr><th>Üzemidő / Hőm.</th><td>{e(s['Hours'])} / {e(s['Temp'])}</td></tr>
                </table></div>""")
            storage_summary_list.append(f"{g(s, 'Name', 'Ismeretlen')} ({g(s, 'Size', '?')}, {g(s, 'Type', '?')})")
        html += "<br>".join(smart_blocks)

    # Gyors összefoglaló doboz - szándékosan sötét/szürke, hogy elüssön a riport
    # világos "papíros" stílusától, mint egy gyors terminál-jellegű kivonat a lap alján.
    summary_rows = [
        ("🖥️", "Gép", pc_model),
        ("🧠", "Processzor", g(cpu, 'Name', 'Ismeretlen')),
        ("🎮", "Videokártya", ", ".join(gpu_summary_list) if gpu_summary_list else "Nincs adat"),
        ("🧩", "Memória", f"{ram_head} ({ram_detail})"),
        ("💾", "Háttértár", ", ".join(storage_summary_list) if storage_summary_list
         else ("Nincs más háttértár" if report['excluded_disks'] else "Nincs adat")),
        ("💻", "Operációs rendszer", f"{g(os_info, 'Caption', 'Ismeretlen')} ({g(os_info, 'OSArchitecture', 'Ismeretlen')})"),
    ]
    summary_items = "".join(
        f'<li><span class="si">{icon}</span><b>{e(label)}:</b> {e(value)}</li>'
        for icon, label, value in summary_rows
    )
    html += f"""</div>
        <div class="section summary-box">
            <h2>📋 Gyors Összefoglaló</h2>
            <ul class="summary-list">{summary_items}</ul>
        </div>"""

    html += "\n    </div>\n</div>"

    # Soronként külön <div>, mindegyik saját alsó szegéllyel (border-bottom) - EZ ad
    # egyenletes vastagságú vonalakat nyomtatásban is. Egy repeating-linear-gradient
    # háttérkép helyette a nyomtatási átméretezés (fractional DPI) miatt hol vékonyabb,
    # hol vastagabb vonalat rajzolt ki (böngészőnként/nyomtatásonként eltérő
    # kerekítéssel) - a border-bottom ezzel szemben minden sorban egyformán 1px.
    # Legalább 4 sor mindig látszik (üresen is, ha a megjegyzés rövidebb), hogy legyen
    # hely tollal írni - ha a megjegyzés hosszabb, minden sora megjelenik, plusz még
    # egy üres sor a végén a folytatáshoz.
    note_lines = (note or '').split('\n')
    while len(note_lines) < 4:
        note_lines.append('')
    note_lines.append('')
    note_lines_html = "".join(f'<div class="note-line">{e(line)}</div>' for line in note_lines)

    # Egy oldalra kényszerítő "shrink-to-fit": #page-ruler egy 267mm-es (A4 mínusz a
    # @page 15mm margói) rejtett elem, aminek a lemért px-magassága adja a valódi
    # nyomtatható területet DPI-találgatás nélkül. A tényleges tartalom végét a gyökér
    # UTÁN álló #fit-end jelző mutatja (a gyökér zoomján kívül van, tehát a kicsinyített
    # magasságot adja), és a méret VALÓDI méréssel, felezéses kereséssel dől el - nem
    # arányos becsléssel (lásd a szkript kommentjét).
    #
    # A RIPORT SOSEM LEHET 2 OLDALAS (2026-09-25, explicit user decision: *"NE LEHESSEN
    # 2 oldalas riportot nyomtatni! ... a 4 sor helyett legyen 3 sor vagy 2 sor vagy 1 sor
    # de olyan sose lehessen h atmegy a masik oldalra a megjegyzes"*, és: *"a riport szépen
    # rezponzívan töltse ki az 1 oldalt de mindig rá kell férnie 1 oldalra! a megjegyzéssel
    # is"*). A régi kód 0.75-ös padló alatt hagyta a megjegyzést a 2. oldalra csúszni - ez
    # VISSZAVONVA. A megjegyzés üres sorai a "rugalmas" rész:
    #   1) ha a riport kifér: a megjegyzés üres sorokat kap a lap aljáig (kitölti a lapot);
    #   2) ha nem fér ki: a megjegyzés ÜRES sorai jönnek le hátulról, egyenként,
    #      legfeljebb 1 sorig (a beírt szöveg sorai sosem);
    #   3) ha még így sem: arányos kicsinyítés, padló nélkül - a kisebb betű is jobb, mint
    #      egy második lap.
    # A mérésnél biztonsági ráhagyás van (FIT_SLACK_PX): a képernyős és a nyomtatási
    # tördelés között pár px eltérés lehet, és egy "épp hogy kifér" mérés nyomtatva
    # átlóghat. A nyomtatott PDF oldalszámát a bolti nyomtatós út vissza is olvassa
    # (pdf_page_count) - ott a verdikt a PDF, nem ez a becslés.
    # FONTOS: ez `zoom`-mal megy, NEM `transform: scale()`-lel - élesben tesztelve
    # (Chrome headless --print-to-pdf) kiderült, hogy a transform pusztán vizuális
    # (nem befolyásolja a nyomtatási lapszámítást, ami a transzformáció ELŐTTI
    # magassággal dolgozik), így a tartalom vizuálisan zsugorodna, de nyomtatáskor
    # mégis 2 oldalra törne. A `zoom` Chromium-ban valódi layout-újraszámolást vált ki
    # (a body ezért van rögzítve 180mm szélességre is - így képernyőn és nyomtatáskor
    # ugyanaz a sortördelés, nem téveszti meg a mérést egy szélesebb böngészőablak).
    html += f"""
<div class="note-section">
    <h2>📝 Megjegyzés</h2>
    <div class="note-content">{note_lines_html}</div>
</div>
</div>
<div id="fit-end"></div>
<script>
(function() {{
    var root = document.getElementById('report-root');
    var ruler = document.getElementById('page-ruler');
    var end = document.getElementById('fit-end');
    var box = root && root.querySelector('.note-content');
    if (!root || !ruler || !end || !box) return;
    var FIT_SLACK_PX = 12;
    var MAX_FILL_LINES = 40;
    // A nyomtatható terület alja (a lap tetejétől), a body alsó paddingja és a ráhagyás nélkül.
    var limit = ruler.getBoundingClientRect().height
        - parseFloat(getComputedStyle(document.body).paddingBottom) - FIT_SLACK_PX;
    if (!(limit > 0)) return;
    // VALÓDI MÉRÉS, nem arányos becslés: kicsinyítéskor a tartalom szélesebben tördel, tehát
    // JOBBAN összemegy, mint az arány mondaná (mérve 2026-09-25: az arányos becslés üres sávot
    // hagyott a lap alján). A #fit-end a gyökér UTÁN, a zoomon KÍVÜL áll, így a teteje
    // pontosan ott van, ahol a (kicsinyített) tartalom véget ér.
    function fitsAt(z) {{
        root.style.zoom = z;
        return end.getBoundingClientRect().top - ruler.getBoundingClientRect().top <= limit;
    }}
    function lastEmptyLine() {{
        var all = box.querySelectorAll('.note-line');
        if (all.length <= 1) return null;
        for (var i = all.length - 1; i >= 0; i--) if (!all[i].textContent.trim()) return all[i];
        return null;
    }}
    var z = 1, removed = 0, added = 0;
    if (fitsAt(1)) {{
        // 1) KITÖLTÉS: ha marad hely, a megjegyzés-rész üres sorokat kap a lap aljáig
        while (added < MAX_FILL_LINES) {{
            var extra = document.createElement('div');
            extra.className = 'note-line';
            box.appendChild(extra);
            if (!fitsAt(1)) {{ extra.remove(); break; }}
            added++;
        }}
    }} else {{
        // 2) nem fér ki: előbb a megjegyzés ÜRES sorai fogynak, egyenként, legfeljebb 1 sorig
        while (!fitsAt(1)) {{
            var ln = lastEmptyLine();
            if (!ln) break;
            ln.remove();
            removed++;
        }}
        // 3) ha így sem: arányos kicsinyítés, padló nélkül - a legnagyobb méret, ami kifér
        if (!fitsAt(1)) {{
            var lo = 0.9, hi = 1;
            while (lo > 0.05 && !fitsAt(lo)) {{ hi = lo; lo = lo * 0.85; }}
            for (var i = 0; i < 16; i++) {{ var mid = (lo + hi) / 2; if (fitsAt(mid)) lo = mid; else hi = mid; }}
            z = lo;
        }}
    }}
    root.style.zoom = z < 1 ? z : '';
    document.body.setAttribute('data-fit', 'zoom=' + z.toFixed(3) + ';removed_note_lines=' + removed
        + ';added_note_lines=' + added);
}})();
</script>
</body></html>"""

    # A DriverVarázsló saját adatmappájába mentjük (nem az exe mellé - lásd _app_data_dir).
    final_path = report_path()

    if cancelled and cancelled():
        # A megszakítás után a lekérdezések üresen tértek vissza: ez a lap hiányos lenne.
        raise DownloadCancelled('megszakítva')
    with open(final_path, "w", encoding="utf-8") as f:
        f.write(html)

    if not os.path.exists(final_path):
        raise Exception("A fájl mentése sikertelen volt!")
    return final_path
