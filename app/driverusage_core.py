r"""EGY MAG ARRA A KÉRDÉSRE, HOGY EGY DRIVER-CSOMAG HASZNÁLATBAN VAN-E.

MIÉRT LÉTEZIK EZ A MODUL (explicit user decision, 2026-09-17): a technikus a Driverek
nézetben és az 1 kattintásos fix törlési előnézetében UGYANAZT a kérdést teszi fel -
"mi az, ami kell a gépnek, és mi az, ami mehet a levesbe?" -, ezért ugyanannak a
függvénynek kell rá válaszolnia. Két külön implementáció előbb-utóbb eltérne, és a
technikus az egyik képernyőn kitörölne valamit, amit a másik védettnek mutatott.

A TEREPI ESET, AMI EZT KIKÉNYSZERÍTETTE: egy távoli asztali program ("ninja...")
kernel-drivere törlődött, és ezzel megszűnt a távoli elérés - a driveren keresztül
kommunikált a program. Az ilyen drivernek NINCS saját eszköz-csomópontja, ezért a régi
felderítés (`Win32_PnPSignedDriver`) SEMMIT nem tudott róla: a listában pontosan úgy
nézett ki, mint egy rég nem használt telefon-driver.

=============================================================================
ÖT FÜGGETLEN JEL - MÉRVE A FEJLESZTŐI GÉPEN (2026-09-17, 144 third-party csomag)
=============================================================================

| jel                                  | mit talált          | idő    |
|--------------------------------------|---------------------|--------|
| jelenlévő eszköz használja           | 20 csomag           | 0,6 mp |
| FUTÓ kernel-szolgáltatás  (ÚJ)       | +6 csomag           | 0,4 mp |
| nem jelenlévő (ghost) eszköz  (ÚJ)   | +27 csomagra van    | 0,7 mp |
| filter-regisztráció  (ÚJ)            | ssudmdm, winusb     | 0,9 mp |
| spoolerben regisztrált nyomtató (ÚJ) | 20 INF (2026-09-18) | 0,6 mp |
| SEMMI JEL -> nyugodtan törölhető     | 118 csomag          |        |

A "+6 csomag" nem elméleti nyereség: az ESET vírusirtó NÉGY kernel-drivere
(`eamonm`, `ehdrv`, `epfw`, `epfwwfp`) pontosan ide esett - futnak, a gép védelme
rajtuk áll, és a régi felderítés mindegyiket "használatlannak" mutatta volna. Ez a
ninja-eset ugyanaz a hibaosztály.

=============================================================================
AZ ÖTÖDIK JEL: A NYOMTATÓ-DRIVER NEM PnP-DRIVER (2026-09-18, TEREPEN MÉRVE)
=============================================================================

Terepi bejelentés: *"ez miért van hogy pl ezt berakja nem használtba? most inditottam a
gepet, oke h nem nyomtattam vele még, de hozzá van kötve a géphez, be is van kapcsolva"*.

A besorolás tényleg hibás volt, de NEM azért, mert "még nem nyomtatott vele". Egy
nyomtató-driver nem kernel-driver, hanem **user-mode DLL, amit a `spoolsv.exe` tölt be**:
nincs kernel-szolgáltatása, és jellemzően eszköz-csomópontja sincs. A fenti NÉGY jel
tehát mind néma marad rá, és a csomag "semmi nem használja" verdiktet kapott.

MÉRVE EZEN A GÉPEN (2026-09-18):
  - a spoolerben **20 nyomtató-driver** van regisztrálva (`Get-PrinterDriver`),
  - **8 telepített nyomtató** használja őket (`Get-Printer`),
  - a **10 `SWD\PRINTENUM\...` nyomtatósor-eszközből 9 a Windows saját `printqueue.inf`-jén
    fut**, és mindössze EGY (`oem113.inf` = HP Universal Printing PCL 6) van a nyomtató
    saját INF-jéhez kötve.

Vagyis a PnP-eszközfa a nyomtató-driverek 95%-áról semmit nem tud - a nyilvántartás a
nyomtatósor-kezelőben (Spooler) van. Az ÖTÖDIK JEL ezért onnan olvas, és a `Get-Printer`
révén a bizonyítékot is meg tudja nevezni ("a WEBSHOP HP LaserJet 700 ... használja").

KÉT ÁLLAPOT, MERT A KETTŐ NEM UGYANAZ:
  - van hozzá TELEPÍTETT NYOMTATÓ  -> `active`  (a gép most is használja)
  - csak be van jegyezve, nyomtató nélkül -> `standby` ("Nincs bedugva"; a Windows tartaléka; ez a legtöbb
    `prnms*.inf` / gyári osztály-driver esete)

A PÁROSÍTÁS KULCSA AZ **EREDETI** INF-NÉV, nem a published `oemNN.inf`: a `Get-PrinterDriver`
`InfPath`-ja a DriverStore-ból jön (`...\hpcu270u.inf_amd64_<hash>\hpcu270u.inf`), ami az
eredeti nevet hordozza. Ezért kell a `build_usage`-nek az `originals` map - enélkül ez a jel
nem tud megszólalni (a hívó ilyenkor DEBUG sort kap, nem néma kihagyást).

EZ TOVÁBBRA SEM SZŰRŐ: a nyomtató-csomag ettől ugyanúgy kipipálható és törölhető marad,
csak a technikus végre LÁTJA, hogy a gép nyomtatói használják.

=============================================================================
AMI NEM LÉTEZIK: "MIKOR HASZNÁLTA UTOLJÁRA" - MÉRVE, NE PRÓBÁLD MEG ÚJRA
=============================================================================

A kérdés természetes, de a Windows nem tárolja, és a három kézenfekvő út mind zsákutca
(mind a három LEMÉRVE ezen a gépen, 2026-09-17):

  1. `DEVPKEY_Device_LastArrivalDate`: a nevével ellentétben NEM az utolsó használat.
     A gép MINDEN eszközére a legutóbbi rendszerindítás időpontját adta (8:45:13 -
     8:45:23, egyetlen 10 másodperces sávban), mert bootkor minden eszköz újra
     "megérkezik". Kiírva ez a legrosszabb fajta adat lenne: pontosnak látszó hazugság.
  2. Ugyanez REGISTRYBŐL: nincs is ott. 339 eszköz-példányt végigjárva NULLA esetben
     szerepelt a `Properties\{83da6326-...}\00000066` érték - a PnP futásidőben tartja.
     A `Get-PnpDeviceProperty` pedig eszközönként ~1,1 mp, 204 ghost eszközre ~4 PERC.
  3. A `.sys` fájl utolsó hozzáférési ideje: `fsutil behavior query disablelastaccess`
     -> `DisableLastAccess = 2 (System Managed, Disabled)`, tehát a Windows NEM
     frissíti. Egy régi driver fájlján a dátum a telepítés napja marad.

Amit HELYETTE adunk, és ami a technikus valódi kérdésére válaszol: a MOST fennálló
állapot, bizonyítékkal (melyik eszköz, melyik futó szolgáltatás), plusz a "van hozzá
eszköz, de épp nincs bedugva" köztes állapot - ez utóbbi a kihúzott nyomtató/telefon
esete, ahol a törlés csak a következő bedugáskor fáj.

=============================================================================
EZ NEM SZŰRŐ, ÉS SOHA NEM IS LEHET AZ
=============================================================================

A CLAUDE.md szabálya ("MINDEN DRIVERT LEHESSEN TÖRÖLNI - a törlésbe SOHA ne tegyél új
szűrőt") érvényben marad: ez a modul CSAK BESOROL és MEGMAGYARÁZ. Semmit nem rejt el,
semmit nem tilt le, egyetlen csomagot sem véd meg a törléstől. A technikus továbbra is
bármit kitörölhet - csak most már tudja, mit töröl. Az offline javítás (másik Windowsból
bootolva) emiatt sértetlen marad.
"""

# === AUTO-IMPORTS ===
import os
import re
import json
import glob
import logging
# === /AUTO-IMPORTS ===


# --- ÁLLAPOTOK -------------------------------------------------------------
# A felület ezt a három értéket csoportosítja; a sorrendjük a fontossági sorrend is.
USAGE_ACTIVE = 'active'      # 🔴 most is használja a gép
USAGE_STANDBY = 'standby'    # 🟡 eszközhöz/nyomtatóhoz tartozik, ami most nincs bedugva
USAGE_IDLE = 'idle'          # 🟡 hardver nélküli (szoftveres) driver, a szolgáltatása nem fut
USAGE_PROGRAM = 'program'    # 🟡 eszköz nélküli, de egy MOST IS FENT LÉVŐ program tette fel (2026-11-26)
USAGE_UNUSED = 'unused'      # ⚪ semmilyen jel - szabadon törölhető
USAGE_UNKNOWN = 'unknown'    # a felderítés nem futott le (offline mód, hiba)

# A rendezéshez: az "aktív" kerül felülre. A felület is ezt használja.
USAGE_ORDER = {USAGE_ACTIVE: 0, USAGE_STANDBY: 1, USAGE_IDLE: 2, USAGE_PROGRAM: 3, USAGE_UNUSED: 4,
               USAGE_UNKNOWN: 5}

# A 'standby' belső kulcs maradt (a felület és a CLI erre csoportosít), a felirata
# 2026-10-30 óta "Nincs bedugva" (explicit user decision: a "Készenlétben" nem mondta
# meg, miért nem aktív). A hardver nélküli eset külön állapot lett, mert arra a
# "nincs bedugva" hamis lenne.
USAGE_LABELS = {
    USAGE_ACTIVE: 'Használatban',
    USAGE_STANDBY: 'Nincs bedugva',
    USAGE_IDLE: 'Nem fut',
    # 2026-11-26 (explicit user decision, terepi eset: az eSzignó kártyaolvasó-drivere
    # „Nem használt” volt, mert épp nem volt bedugva az olvasó): ami egy fent lévő programhoz
    # tartozik, az nem „felesleges”. Bizonyíték: app/drvowner_core.py.
    USAGE_PROGRAM: 'Programhoz tartozik',
    USAGE_UNUSED: 'Nem használt',
    USAGE_UNKNOWN: 'Ismeretlen',
}

# A felderítés időkorlátja. Mérve 2,9 mp a teljes lekérdezés egy 144 csomagos gépen;
# a bőséges keret egy lassú, sok eszközös gépre szól, nem a normál esetre.
USAGE_QUERY_TIMEOUT = 180

# A published INF-ek helye a futó rendszeren. Offline módban ez MÁS lenne - ezért nem
# hívjuk offline (lásd a modul tetején: a futó gép állapota semmit nem mond egy másik
# lemezen lévő Windows csomagjairól).
def _inf_dir():
    return os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'INF')


# =============================================================================
# 1) A RENDSZER ÁLLAPOTA
# =============================================================================
# 2026-09-17 ÓTA AZ ESZKÖZÖKET AZ ESZKÖZFÁBÓL OLVASSUK (`app/win32.py:
# enumerate_device_nodes`, cfgmgr32), és a PowerShell már csak a kernel-szolgáltatásokat
# kérdezi le (SERVICES_PS). MIÉRT: a "Gép felépítése" nézetnek kell az eszközök SZÜLŐJE
# és CONTAINER ID-ja is, és ha a használat-felderítés meg a gép-térkép KÜLÖN
# eszközlistán dolgozna, előbb-utóbb mást mondanának ugyanarról a csomagról (explicit
# user decision: egy mag, ne húsz helyen ugyanaz kicsit másképp). Mérve a fejlesztői
# gépen a két út EGYENÉRTÉKŰ: a 64 érintett INF-en 0 eltérés (jelenlévő és nem jelenlévő
# eszközök, eszköznevek, szűrő-regisztrációk), 1,53 mp helyett 0,38 mp.
# Az alábbi teljes PowerShell (DRIVER_USAGE_PS) TARTALÉK: akkor fut, ha az eszközfa
# olvasása kivételt dob - egy ctypes-hiba miatt a használat-felderítés nem maradhat el.
#
# A TARTALÉK ÚT EREDETI INDOKLÁSA - MIÉRT REGISTRYBŐL ÉS NEM `Win32_PnPSignedDriver`-BŐL (mérve, 2026-09-17):
#   - a jelenlévő eszközökre BIZONYÍTOTTAN ugyanazt adja: mindkét út pontosan ugyanazt
#     a 64 INF-et hozta ki, 0 eltéréssel MINDKÉT irányban;
#   - viszont a `Win32_PnPSignedDriver` CSAK a jelenlévő eszközöket ismeri, a registry
#     a nem jelenlévőket is: +27 csomagra talált ghost eszközt (köztük egy "ThinkPad
#     UltraNav driver"-t és egy BenQ monitort), és épp ezek azok, amiket a technikus
#     tévedésből használatlannak hinne;
#   - ráadásul gyorsabb: a teljes lekérdezés 2,9 mp, míg a `Win32_PnPSignedDriver`
#     önmagában 3,1 mp volt.
# A `Win32_PnPEntity` a jelenlévőség eldöntésére kell (a projekt máshol is ezt
# használja: WU_PNP_QUERY_PS) - a nevet is onnan vesszük, mert az FELOLDOTT szöveg,
# míg a registry `DeviceDesc`-je gyakran `@oem14.inf,%str%;Név` alakú.
#
# Az `[Console]::OutputEncoding` SZÁNDÉKOSAN nincs beleírva: a `_run` minden
# PowerShell `-Command` hívást UTF-8-ra kényszerít (common.ps_force_utf8), és aki
# maga állítja be, azt kihagyja - egy második beállítás itt csak elfedné a közös
# szabályt.
DRIVER_USAGE_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'

# 1) driver-kulcs ({class-guid}\NNNN) -> published INF
$keyInf = @{}
foreach ($c in (Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\Class')) {
  foreach ($n in (Get-ChildItem $c.PSPath)) {
    $ip = (Get-ItemProperty $n.PSPath -Name InfPath).InfPath
    if ($ip) { $keyInf[($c.PSChildName + '\' + $n.PSChildName).ToLower()] = $ip.ToLower() }
  }
}

# 2) jelenlévő eszközök (PNPDeviceID -> feloldott név)
$present = @{}
foreach ($p in (Get-WmiObject Win32_PnPEntity | Where-Object { $_.Present -eq $true -and $_.ConfigManagerErrorCode -ne 45 })) {
  if ($p.PNPDeviceID) { $present[$p.PNPDeviceID.ToLower()] = $p.Name }
}

# 3) MINDEN telepített eszköz-példány (a nem jelenlévők is) -> INF
$devices = @()
$filters = @{}
foreach ($e in (Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Enum')) {
  foreach ($d in (Get-ChildItem $e.PSPath)) {
    foreach ($i in (Get-ChildItem $d.PSPath)) {
      $props = Get-ItemProperty $i.PSPath
      foreach ($fk in 'UpperFilters', 'LowerFilters') {
        foreach ($x in $props.$fk) { if ($x) { $filters[$x.ToLower()] = 1 } }
      }
      if (-not $props.Driver) { continue }
      $inf = $keyInf[$props.Driver.ToLower()]
      if (-not $inf) { continue }
      $id = ($e.PSChildName + '\' + $d.PSChildName + '\' + $i.PSChildName)
      $isPresent = $present.ContainsKey($id.ToLower())
      $name = $present[$id.ToLower()]
      if (-not $name) { $name = $props.FriendlyName }
      if (-not $name) { $name = $props.DeviceDesc }
      $devices += [pscustomobject]@{ inf = $inf; name = $name; present = $isPresent }
    }
  }
}

# 4) class-szintű filter-regisztrációk
foreach ($c in (Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\Class')) {
  foreach ($fk in 'UpperFilters', 'LowerFilters') {
    foreach ($x in (Get-ItemProperty $c.PSPath -Name $fk).$fk) { if ($x) { $filters[$x.ToLower()] = 1 } }
  }
}

# 5) kernel-szolgáltatások állapota: a közös _SERVICES_PS_BLOCK-ból fűződik hozzá (lent).
# (2026-09-28-ig itt egy SAJÁT példány is állt, és a tartalék út kétszer kérdezte le
# ugyanazt - a második felülírta az elsőt. Pont az a duplikáció, amit a lenti komment tilt.)

"""

# A SPOOLERBEN REGISZTRÁLT NYOMTATÓ-DRIVEREK (az ötödik jel - lásd a modul tetején).
# Mérve 610 ms. Az `inf` az EREDETI INF-név (a DriverStore-mappából), a `printers` pedig
# azoknak a TELEPÍTETT nyomtatóknak a neve, amik ezt a drivert használják - ez utóbbi a
# bizonyíték, amit a technikus a képernyőn lát.
#
# A `Get-PrinterDriver`/`Get-Printer` a PrintManagement modulból jön, ami csak Win8+-on
# létezik. Régi Windowson a `SilentlyContinue` miatt csendben üres lista lesz belőle -
# ott a nyomtató-jel egyszerűen nem szólal meg, a másik négy változatlanul működik.
_PRINTER_PS_BLOCK = r"""
$printers = @()
$infOf = @{}
foreach ($pd in (Get-PrinterDriver)) {
  if ($pd.InfPath) { $infOf[$pd.Name] = [System.IO.Path]::GetFileName($pd.InfPath).ToLower() }
}
$used = @{}
foreach ($pr in (Get-Printer)) {
  $inf = $infOf[$pr.DriverName]
  if ($inf) {
    if (-not $used.ContainsKey($inf)) { $used[$inf] = New-Object System.Collections.ArrayList }
    [void]$used[$inf].Add($pr.Name)
  }
}
$seen = @{}
foreach ($k in $infOf.Keys) {
  $inf = $infOf[$k]
  if ($seen.ContainsKey($inf)) { continue }
  $seen[$inf] = 1
  # A ContainsKey-ág KELL: `@($used[$inf])` egy hiányzó kulcsra EGY ELEMŰ, null-t
  # tartalmazó tömböt ad (mérve), amitől a "nincs hozzá nyomtató" eset úgy nézne ki,
  # mintha lenne egy névtelen nyomtatója.
  if ($used.ContainsKey($inf)) { $names = @($used[$inf]) } else { $names = @() }
  $printers += [pscustomobject]@{ inf = $inf; printers = $names }
}
"""

# A KERNEL-SZOLGÁLTATÁSOK LEKÉRDEZÉSE. Az eszközök és a szűrők az eszközfából jönnek.
# `dir` (2026-09-28): a DriverStore-mappa TELJES neve (`amdgpio3.inf_amd64_<hash>`). Az
# eredeti INF-név (`repo`) nem elég, ha két azonos nevű csomag van fent (lásd build_usage).
_SERVICES_PS_BLOCK = r"""
$services = @()
foreach ($s in (Get-WmiObject Win32_SystemDriver)) {
  $file = ''
  $repo = ''
  $dir = ''
  if ($s.PathName) {
    $file = [System.IO.Path]::GetFileName($s.PathName)
    if ($s.PathName -match '(?i)FileRepository\\(([^\\]+?\.inf)_[^\\]*)\\') { $dir = $Matches[1]; $repo = $Matches[2] }
  }
  $services += [pscustomobject]@{ name = $s.Name; state = $s.State; start = $s.StartMode; file = $file; repo = $repo; dir = $dir }
}
"""

# A KÉT SZKRIPT UGYANAZOKBÓL A BLOKKOKBÓL ÁLL ÖSSZE - ez nem stílus: ha a fő út és a
# tartalék út külön példányban tartalmazná a nyomtató- vagy a szolgáltatás-lekérdezést,
# előbb-utóbb más eredményt adnának ugyanarról a gépről (a projekt legrégebbi visszatérő
# hibája: a duplikált logika, aminek egy példánya lemarad egy javításról).
DRIVER_USAGE_PS = (DRIVER_USAGE_PS + _SERVICES_PS_BLOCK + _PRINTER_PS_BLOCK + r"""
[pscustomobject]@{
  devices  = $devices
  services = $services
  filters  = @($filters.Keys)
  printers = @($printers)
} | ConvertTo-Json -Depth 4 -Compress
""")

SERVICES_PS = ("$ErrorActionPreference = 'SilentlyContinue'\n"
               + _SERVICES_PS_BLOCK + _PRINTER_PS_BLOCK + r"""
[pscustomobject]@{ services = $services; printers = @($printers) } | ConvertTo-Json -Depth 4 -Compress
""")


def stale_binding(node_cls, pkg_cls, node_ids=None, pkg_hwids=None, present=True):
    """Igaz, ha egy eszköz `oemNN.inf`-kötése bizonyíthatóan ELAVULT (2026-10-12).

    A Windows a törölt csomag `oemNN` számát újra kiosztja, a nem jelenlévő (és a
    `/force`-szal árván hagyott) eszköz registryje viszont a régi számot őrzi. Mérve: a
    teszt-SSD egy ASRock B450M-ről maradt "AMD SMBus" szellemeszköze `oem2.inf`-re
    mutatott, amit egy Lenovón már a "Microsoft Print to PDF" csomag kapott - és a
    gép-térkép a nyomtató-drivert a Chipset alá tette. Az eszköz osztálya az elsődleges
    kötésnél MINDIG a csomag `[Version] Class`-a, tehát eltérés = nem ez a csomag.
    Csak két tiszta osztálynévre dönt: üres vagy fel nem oldott (`%...%`) név = nem tudjuk.

    AZONOS OSZTÁLYON BELÜL AZ AZONOSÍTÓ DÖNT (2026-11-13, terep: Dell Latitude 5300 /
    E5470, a vándorló teszt-SSD 90 csomagjából ~15): a `System` osztályú Cannon Lake
    Northpeak-INF egy másik gép "Intel Smart Sound OED" + "AMD SMBUS" szellemén ült, ezért
    a Hang alá került; az `appleusbvhci.inf` (USB) egy "Thunderbolt Controller" szellemén.
    A Windows egy eszközt csak olyan INF-re köt, amelynek modell-szekciója az eszköz
    hardver- vagy kompatibilis azonosítóinak EGYIKÉT pontosan felsorolja - ha egyik sincs
    benne, a kötés egy korábbi csomagé. CSAK NEM JELENLÉVŐ eszközre (minden terepi eset
    ilyen volt; a jelenlévő kötést a Windows minden induláskor újraértékeli), és csak ha
    mindkét lista ismert és az INF-é feloldott (`%...%` nélküli)."""
    a, b = (node_cls or '').strip().lower(), (pkg_cls or '').strip().lower()
    if a and b and '%' not in a + b and a != b:
        return True
    if present or not node_ids or not pkg_hwids:
        return False
    inf_ids = {str(h).strip().upper() for h in pkg_hwids if h}
    if not inf_ids or any('%' in h for h in inf_ids):
        return False
    return not ({str(x).strip().upper() for x in node_ids if x} & inf_ids)


def extension_nodes(inf_hwids, nodes):
    """Egy kiegészítő (Extension) INF-re illő eszköz-csomópontok. TISZTA függvény.

    A Windows az Extension INF-et minden olyan eszköz mellé betölti, amelyre az azonosítója
    illik, de ezt az eszköz `DriverInfPath`-ja nem mutatja. EGY párosító a használat-
    besorolásnak és a gép-térképnek (2026-11-13: a térkép nem párosított, így az Intel
    grafika-kiegészítő a jelenlévő iGPU helyett az "eszköz nélküli" részbe került, miközben
    a használat-oszlop szerint az iGPU tölti be). Az osztálykódos (`&CC_`) azonosító
    kimarad: az egy egész eszközcsaládra illene."""
    ids = [h for h in (inf_hwids or []) if '&CC_' not in str(h).upper()]
    if not ids:
        return []
    from app.wu_core import _hwid_matches, _hwid_tokens
    # INDEX (2026-12-16): a régi "minden INF-azonosító x minden eszköz-azonosító" ciklus
    # Dell-méretű adaton (2160 csomópont, 15 kiegészítő INF) 112 mp volt egy erős gépen,
    # terepen ~4 perc a Driverek nézetben és ugyanennyi a gép-térképen. A `_hwid_matches`
    # csak pontos egyezésre vagy azonos buszon részhalmazra mond igent, ezért elég azokat
    # az INF-azonosítókat megnézni, amelyek (a) szövegre egyeznek, (b) legkisebb tokenje
    # az eszköz-azonosítóban van (INF ⊆ eszköz), vagy (c) tartalmazzák az eszköz-
    # azonosító egy tokenjét (eszköz ⊆ INF). A döntést továbbra is a `_hwid_matches` hozza.
    exact, by_first, by_tok = {}, {}, {}
    for i in ids:
        exact.setdefault(str(i).strip().upper(), []).append(i)
        tk = _hwid_tokens(i)
        if tk:
            by_first.setdefault((tk[0], min(tk[1])), []).append(i)
            for t in tk[1]:
                by_tok.setdefault((tk[0], t), []).append(i)

    def _cands(x):
        out = list(exact.get(str(x).strip().upper(), ()))
        tk = _hwid_tokens(x)
        if tk:
            bus, toks = tk
            for t in toks:
                out.extend(by_first.get((bus, t), ()))
            out.extend(min((by_tok.get((bus, t), ()) for t in toks), key=len))
        return out

    out = []
    for n in nodes or []:
        dev_ids = list(n.get('hwids') or []) + list(n.get('compat') or [])
        if dev_ids and any(_hwid_matches(i, x) for x in dev_ids for i in _cands(x)):
            out.append(n)
    return out


def devices_from_nodes(nodes):
    """Az eszközfa csomópontjaiból a használat-besorolás régi eszköz-alakja
    ([{inf, name, present}]). TISZTA függvény.

    A név a feloldott `FriendlyName`, ennek híján a `DeviceDesc` - ugyanaz, amit a
    `Win32_PnPEntity.Name` ad (mérve: 0 eltérés). INF nélküli csomópont kimarad: ahhoz
    nem tartozik driver-csomag."""
    out = []
    for n in nodes or []:
        inf = (n.get('inf') or '').strip()
        if not inf:
            continue
        out.append({'inf': inf.lower(), 'name': n.get('friendly') or n.get('desc') or '',
                    'present': bool(n.get('present')), 'cls': n.get('cls') or '',
                    'ids': list(n.get('hwids') or []) + list(n.get('compat') or [])})
    return out


def filters_from_nodes(nodes, class_filters=None):
    """Az eszköz-szintű (Upper/LowerFilters) és az osztály-szintű szűrők kisbetűs
    halmaza. TISZTA függvény."""
    out = {str(f).strip().lower() for f in (class_filters or []) if f}
    for n in nodes or []:
        for key in ('upper_filters', 'lower_filters'):
            for f in (n.get(key) or []):
                if f:
                    out.add(str(f).strip().lower())
    return out


# =============================================================================
# 2) TISZTA FÜGGVÉNYEK (offline tesztelhetők, subprocess nélkül)
# =============================================================================

# Az INF `AddService=` sorai. A `%TOKEN%` alak feloldása a [Strings] szekcióból megy:
# mérve a fejlesztői gépen az ESET mind az öt csomagja `AddService=%ServiceName%`-et
# ír, tehát feloldás nélkül PONTOSAN a legfontosabb eset (futó vírusirtó-driver)
# maradna felismeretlen.
_ADD_SERVICE_RE = re.compile(r'^\s*AddService\s*=\s*([^,;\s]+)', re.IGNORECASE | re.MULTILINE)
_STRING_DEF_RE = re.compile(r'^\s*([A-Za-z0-9_\-.]+)\s*=\s*"([^"]*)"', re.IGNORECASE | re.MULTILINE)
_SYS_FILE_RE = re.compile(r'([A-Za-z0-9_\-.]+\.sys)', re.IGNORECASE)
_SECTION_RE = re.compile(r'^\s*\[([^\]]+)\]', re.MULTILINE)
_QUOTED_RE = re.compile(r'"([^"]*)"')
_USB_VID_RE = re.compile(r'\bVID_([0-9A-F]{4})', re.IGNORECASE)
_PCI_VEN_RE = re.compile(r'^PCI\\VEN_([0-9A-F]{4})', re.IGNORECASE)
_HDAUDIO_VEN_RE = re.compile(r'^HDAUDIO\\.*?VEN_([0-9A-F]{4})', re.IGNORECASE)
# Az Intel SST-busz kodekjei: CSAK a hang-funkció (FUNC_01 / SUBFUNC_01 / SGPC_FUNC_01)
# gyártókódja számít. A mikrofon (DMIC) és a DSP vezérlő-azonosítójában is VEN_8086 áll
# ("INTELAUDIO\CTLR_DEV_9D71&LINKTYPE_02&…&VEN_8086&DEV_AE20" - terepi naplókból), az
# nem kijelző-hang. 2026-11-13-ig az INTELAUDIO-azonosítókból semmit nem olvastunk ki,
# és minden SST-busz INF "Intel kijelző-hang" lett (a Realtek SST-hangkártya is).
_INTELAUDIO_VEN_RE = re.compile(r'^INTELAUDIO\\(?:SUB|SGPC_)?FUNC_01&VEN_([0-9A-F]{4})', re.IGNORECASE)

# Ennyi modell-leírást viszünk tovább csomagonként. Egy HP Universal Printing INF-ben
# 2970 hardver-azonosító van - a leírásokból a technikusnak az első néhány is elég, a
# teljes lista csak a memóriát és a felület adatforgalmát növelné.
INF_DESCRIPTION_MAX = 8


def _strip_inf_comment(line):
    """A `;` utáni komment levágása, de csak IDÉZŐJELEN KÍVÜL (egy leírásban lehet `;`)."""
    out, quoted = [], False
    for ch in line:
        if ch == '"':
            quoted = not quoted
        elif ch == ';' and not quoted:
            break
        out.append(ch)
    return ''.join(out).strip()


def _inf_sections(text):
    """{szekciónév_kisbetűvel: [sorok]} - a kommentek levágva, az üres sorok nélkül."""
    out = {}
    cur = None
    for raw in text.splitlines():
        line = _strip_inf_comment(raw)
        if not line:
            continue
        m = _SECTION_RE.match(line)
        if m:
            cur = m.group(1).strip().lower()
            out.setdefault(cur, [])
            continue
        if cur is not None:
            out[cur].append(line)
    return out


def _inf_value(raw, strings):
    r"""Egy INF-érték feloldása: `%token%` a [Strings]-ből, és az idézőjeles szakaszok
    összefűzése. Mérve (oem48.inf, Intel grafika): `"Intel(R) HD Graphics" "510"` alakban
    áll a név - a puszta `.strip('"')` ebből `Intel(R) HD Graphics" "510`-et csinált."""
    def _tok(m):
        return strings.get(m.group(1).lower(), m.group(0))
    val = re.sub(r'%([^%]+)%', _tok, raw.strip())
    parts = _QUOTED_RE.findall(val)
    if parts:
        return ' '.join(p.strip() for p in parts if p.strip())
    return val.strip()


def parse_inf_models(text):
    r"""Az INF [Manufacturer] -> modell-szekcióiból: a hardver-azonosítók és a
    gyártó által adott eszköznevek ("Realtek High Definition Audio", "SAMSUNG Mobile
    USB Modem"). TISZTA függvény.

    MIÉRT KELL: a Windows-osztály (`Class=`) a driver GYÁRTÓJÁNAK besorolása arról, milyen
    TÍPUSÚ Windows-eszközt telepít - nem arról, melyik alkatrészhez való. Mérve a
    fejlesztői gép 144 csomagján: a `Camera` egy Samsung TELEFON kameramódja, a `Display`
    egy virtuális monitor-szoftver, a `MEDIA` alatt az alaplapi Realtek hang ÉS a
    processzor-grafika HDMI-hangja is ott van, a `Modem`/`Ports`/`Net`/`USB` sorok zöme
    pedig telefon-driver. Egy csomag rendeltetését a modell-leírás és az azonosítók
    (busz + gyártókód) mondják meg - ezek ugyanúgy magában a driver-fájlban vannak.

    A lokalizált [Strings.XXXX] szekciók NEM írják felül az alap [Strings]-et: különben
    egy német/arab fordítás kerülne a magyar felületre (a gép nyelvének megfelelő
    szekció kiválasztása nem ér annyit, amennyi hibalehetőséget hoz)."""
    secs = _inf_sections(text or '')
    strings = {}
    for name, lines in secs.items():
        if not name.startswith('strings'):
            continue
        is_base = (name == 'strings')
        for line in lines:
            m = re.match(r'^([^=]+)=\s*(.*)$', line)
            if not m:
                continue
            key = m.group(1).strip().lower()
            if is_base or key not in strings:
                parts = _QUOTED_RE.findall(m.group(2))
                strings[key] = (' '.join(p.strip() for p in parts if p.strip())
                                if parts else m.group(2).strip())
    version = {}
    for line in secs.get('version', []):
        m = re.match(r'^([^=]+)=\s*(.*)$', line)
        if m:
            version[m.group(1).strip().lower()] = _inf_value(m.group(2), strings)
    model_sections = []
    for line in secs.get('manufacturer', []):
        m = re.match(r'^([^=]+)=\s*(.*)$', line)
        if not m:
            continue
        parts = [p.strip() for p in m.group(2).split(',')]
        base = parts[0].lower()
        if not base:
            continue
        model_sections.append(base)
        model_sections.extend(f"{base}.{d.lower()}" for d in parts[1:] if d)
    hwids, descs = [], []
    seen_ids = set()
    for sname in model_sections:
        for line in secs.get(sname, []):
            m = re.match(r'^([^=]+)=\s*(.*)$', line)
            if not m:
                continue
            desc = _inf_value(m.group(1), strings)
            parts = [p.strip().strip('"') for p in m.group(2).split(',')]
            for hid in parts[1:]:
                u = hid.upper()
                if u and u not in seen_ids:
                    seen_ids.add(u)
                    hwids.append(u)
            if desc and desc not in descs:
                descs.append(desc)
    return {'version': version, 'hwids': hwids, 'descriptions': descs}


def parse_inf_facts(text):
    r"""Egy INF szövegéből: a telepített szolgáltatások nevei és a hozzá tartozó .sys
    fájlnevek, valamint a csomag RENDELTETÉSÉRE utaló tények. TISZTA függvény - ez a
    modul offline tesztelhető magja.

    Visszatérés: {'services', 'sys_files'} (kisbetűsítve) + {'inf_class', 'provider',
    'descriptions', 'hwid_count', 'buses', 'usb_vids', 'pci_vens', 'hdaudio_vens'}.

    A .sys fájlnevekre azért van szükség, mert a szolgáltatásnév ÖNMAGÁBAN TÉVES
    párosítást ad (mérve 2026-09-17): az `e1d.inf` és az `e1d68x64.inf` UGYANAZT az
    `e1dexpress` szolgáltatást deklarálja, tehát a névre hagyatkozva mindkét csomag
    "futónak" látszana, holott a futó szolgáltatás bináris útvonala
    (`...\FileRepository\e1d.inf_amd64_...\e1d.sys`) egyértelműen az egyiket nevezi meg.
    A 145 futó szolgáltatásból 143-nak EGYEDI a .sys fájlneve, tehát ez a jó horgony."""
    empty = {'services': [], 'sys_files': [], 'inf_class': '', 'provider': '',
             'descriptions': [], 'hwid_count': 0, 'buses': [], 'usb_vids': [],
             'pci_vens': [], 'hdaudio_vens': [], 'hwids': []}
    if not text:
        return empty
    strings = {m.group(1).lower(): m.group(2) for m in _STRING_DEF_RE.finditer(text)}
    services = []
    for m in _ADD_SERVICE_RE.finditer(text):
        val = m.group(1).strip()
        if val.startswith('%') and val.endswith('%') and len(val) > 2:
            val = strings.get(val[1:-1].lower(), '')
        val = val.strip().strip('"').lower()
        if val and val not in services:
            services.append(val)
    sys_files = []
    for m in _SYS_FILE_RE.finditer(text):
        f = m.group(1).lower()
        if f not in sys_files:
            sys_files.append(f)
    out = dict(empty)
    out['services'] = services
    out['sys_files'] = sys_files
    try:
        models = parse_inf_models(text)
    except Exception as e:
        # Egy furcsa INF nem akaszthatja meg a használat-felderítést: a szolgáltatás-
        # adatok ettől még helyesek, csak a rendeltetés marad ismeretlen.
        logging.debug(f"[USAGE] INF modell-szekciók nem értelmezhetők: {e}")
        return out
    hwids = models['hwids']
    buses, usb_vids, pci_vens, hda_vens = set(), set(), set(), set()
    for h in hwids:
        buses.add(h.split('\\', 1)[0] if '\\' in h else h)
        m = _USB_VID_RE.search(h)
        if m and (h.startswith('USB') or h.startswith('HID')):
            usb_vids.add(m.group(1).upper())
        m = _PCI_VEN_RE.match(h)
        if m:
            pci_vens.add(m.group(1).upper())
        m = _HDAUDIO_VEN_RE.match(h) or _INTELAUDIO_VEN_RE.match(h)
        if m:
            hda_vens.add(m.group(1).upper())
    out.update({
        'inf_class': models['version'].get('class', ''),
        'provider': models['version'].get('provider', ''),
        'descriptions': models['descriptions'][:INF_DESCRIPTION_MAX],
        'hwid_count': len(hwids),
        # A kiegészítő (Extension) INF-ek használat-felismeréséhez kell (lásd build_usage).
        'hwids': list(hwids),
        'buses': sorted(buses),
        'usb_vids': sorted(usb_vids),
        'pci_vens': sorted(pci_vens),
        'hdaudio_vens': sorted(hda_vens),
    })
    return out


def _norm_inf(name):
    return (name or '').strip().lower()


def build_usage(raw, inf_facts, published_names=None, originals=None, folders=None, owners=None):
    """A nyers rendszerállapotból csomagonkénti besorolás. TISZTA függvény.

    `raw`: a DRIVER_USAGE_PS kimenete dict-ként (devices/services/filters).
    `inf_facts`: {published_inf: {'services': [...], 'sys_files': [...]}} - a published
        INF-ekből kiolvasott tények (lásd read_inf_facts).
    `published_names`: mely csomagokra kérünk sort. None esetén az `inf_facts` kulcsai.
    `originals`: {published: original} - opcionális, a csomaglistából. Ezzel a futó
        szolgáltatás DriverStore-mappája PONTOSAN egy csomaghoz köthető (a mappa neve
        az EREDETI INF-névvel kezdődik, nem a publikálttal). Enélkül is helyes marad a
        besorolás, csak a .sys-horgonyra támaszkodik.
    `folders`: {published: DriverStore-mappanév} - opcionális (`win32.driver_store_folders`).
        Két azonos eredeti nevű csomagot csak ez választ szét (2026-09-28).

    Minden sor megnevezi a BIZONYÍTÉKOT is (`reasons`), nem csak a verdiktet - a
    CLAUDE.md Rule 0 szellemében: egy besorolás, aminek nem látszik az indoka, a
    technikus számára ugyanolyan vak, mint a puszta INF-név volt."""
    devices = raw.get('devices') or []
    services = raw.get('services') or []
    filters = {str(f).lower() for f in (raw.get('filters') or []) if f}

    # ÖTÖDIK JEL: a spoolerben regisztrált nyomtató-driverek, az EREDETI INF-nevük szerint
    # (lásd a modul tetején). A `None`-szűrés védőháló: a PowerShell egy hiányzó kulcsra
    # egy elemű, null-t tartalmazó tömböt adhat, amitől a "nincs hozzá nyomtató" eset úgy
    # nézne ki, mintha lenne egy névtelen nyomtatója.
    printer_by_orig = {}
    for p in (raw.get('printers') or []):
        inf = _norm_inf((p or {}).get('inf'))
        if inf:
            printer_by_orig[inf] = [str(n).strip() for n in ((p or {}).get('printers') or []) if n]

    # INF -> eszközök (jelenlévő / nem jelenlévő külön)
    dev_present, dev_absent = {}, {}
    stale = []
    for d in devices:
        inf = _norm_inf(d.get('inf'))
        if not inf:
            continue
        f_inf = inf_facts.get(inf) or {}
        if stale_binding(d.get('cls'), f_inf.get('inf_class'), d.get('ids'), f_inf.get('hwids'),
                         d.get('present', True)):
            stale.append(f"{inf}: {d.get('name') or '?'} [{d.get('cls')}]")
            continue
        name = (d.get('name') or '').strip()
        # A registry DeviceDesc gyakran `@oem14.inf,%str%;ThinkPad UltraNav` alakú -
        # a technikusnak a pontosvessző UTÁNI, feloldott név kell.
        if name.startswith('@') and ';' in name:
            name = name.split(';', 1)[1].strip()
        if not name:
            continue
        bucket = dev_present if d.get('present') else dev_absent
        names = bucket.setdefault(inf, [])
        if name not in names:
            names.append(name)
    if stale:
        logging.info(f"[USAGE] {len(stale)} elavult eszköz-kötés kihagyva (az eszköz osztálya vagy "
                     f"azonosítója nem illik a csomagra - az oemNN szám azóta másik csomagé): {stale[:10]}")

    # szolgáltatás-index: név, .sys fájlnév és DriverStore-mappa szerint is
    svc_by_name, svc_by_file, svc_by_repo = {}, {}, {}
    for s in services:
        nm = (s.get('name') or '').strip().lower()
        entry = {'name': s.get('name') or '', 'state': s.get('state') or '',
                 'start': s.get('start') or '', 'file': (s.get('file') or '').lower(),
                 'repo': _norm_inf(s.get('repo')),
                 'dir': (s.get('dir') or '').strip().lower()}
        if nm:
            svc_by_name[nm] = entry
        if entry['file']:
            svc_by_file.setdefault(entry['file'], entry)
        if entry['repo']:
            svc_by_repo.setdefault(entry['repo'], entry)

    names = list(published_names) if published_names is not None else list(inf_facts.keys())
    orig_map = {_norm_inf(k): _norm_inf(v) for k, v in (originals or {}).items()}
    folder_map = {_norm_inf(k): (v or '').strip().lower() for k, v in (folders or {}).items()}

    # HATODIK JEL: A KIEGÉSZÍTŐ (EXTENSION) INF-EK (2026-09-27).
    # A Windows egy Extension INF-et MINDEN olyan eszköz mellé betölt, amelyre a
    # hardver-azonosítója illik - de ezt a kötést az eszköz `DriverInfPath`-ja NEM mutatja
    # (az a fő driveré), szolgáltatást pedig egy kiegészítő INF jellemzően nem telepít.
    # Enélkül egy ténylegesen használt gyártói kiegészítő (hangkártya-effektek, OEM-
    # beállítások) "semmi nem használja"-ként jelent meg a Driverek nézetben - pontosan a
    # "most akkor fos drivert rakott fel?" kérdés, amit a terepi felhasználó feltett. Az
    # eszközfa (`nodes`) hordozza az eszközök azonosítóit; a PowerShell-tartalékon nincs
    # ilyen adat, ott a jel néma marad (a besorolás a régi).
    ext_present, ext_absent = {}, {}
    nodes = raw.get('nodes') or []
    ext_pubs = [_norm_inf(p) for p in names
                if ((inf_facts.get(_norm_inf(p)) or {}).get('inf_class') or '').strip().lower() == 'extension']
    if nodes and ext_pubs:
        try:
            for pub in ext_pubs:
                for n in extension_nodes((inf_facts.get(pub) or {}).get('hwids'), nodes):
                    nm = (n.get('friendly') or n.get('desc') or n.get('id') or '').strip()
                    bucket = ext_present if n.get('present') else ext_absent
                    lst = bucket.setdefault(pub, [])
                    if nm and nm not in lst:
                        lst.append(nm)
        except Exception as e:
            logging.warning(f"[USAGE] A kiegészítő (Extension) INF-ek párosítása nem sikerült: {e}")

    out = {}
    for pub_raw in names:
        pub = _norm_inf(pub_raw)
        if not pub:
            continue
        facts = inf_facts.get(pub) or {'services': [], 'sys_files': []}
        own_origin = orig_map.get(pub)
        present = list(dev_present.get(pub, []))
        absent = list(dev_absent.get(pub, []))
        ext_on = [x for x in ext_present.get(pub, []) if x not in present]
        ext_off = [x for x in ext_absent.get(pub, []) if x not in absent] if not ext_on else []

        own_dir = folder_map.get(pub)

        def _belongs(e):
            """Ez a futó szolgáltatás TÉNYLEG ehhez a csomaghoz tartozik?

            Két csomag deklarálhatja ugyanazt a szolgáltatásnevet (mérve: `e1d.inf` és
            `e1d68x64.inf` -> mindkettő `e1dexpress`), ezért a puszta névegyezés
            kevés - különben a régi verzió is "futónak" látszana. Három pontosító jel,
            és mindegyik csak akkor vétózik, ha VAN mihez hasonlítani.

            A LEGERŐSEBB A DRIVERSTORE-MAPPA TELJES NEVE (2026-09-28, terepi napló, Build
            344): két csomag EREDETI neve és `.sys`-e is lehet azonos (`amdgpio3.inf`, a
            2017-es 2.0.1.0 és a Win11-only 3.0.5.0), így a nem használt csomag is
            "HASZNÁLATBAN - Fut a kernel-szolgáltatása: amdgpio3" lett. A mappa hash-e
            (`amdgpio3.inf_amd64_<hash>`) csomagonként egyedi."""
            if e.get('dir') and own_dir:
                return e['dir'] == own_dir
            if e['repo'] and own_origin and e['repo'] != own_origin:
                return False
            if e['file'] and facts['sys_files'] and e['file'] not in facts['sys_files']:
                return False
            return True

        # A csomaghoz tartozó szolgáltatások összegyűjtése. A .sys fájlnév a
        # legerősebb horgony (lásd parse_inf_facts), a szolgáltatásnév a tartalék.
        matched, seen = [], set()
        for svc_name in facts['services']:
            e = svc_by_name.get(svc_name)
            if not e or e['name'].lower() in seen or not _belongs(e):
                continue
            seen.add(e['name'].lower())
            matched.append(e)
        for sysf in facts['sys_files']:
            e = svc_by_file.get(sysf)
            # A `_belongs` ITT IS KELL (2026-09-28): eddig a .sys-ág ellenőrzés nélkül
            # vette fel a szolgáltatást, így a csomag-azonosság vétója rajta nem futott le.
            if e and e['name'].lower() not in seen and _belongs(e):
                seen.add(e['name'].lower())
                matched.append(e)

        running = [e for e in matched if (e['state'] or '').lower() == 'running']
        stopped = [e for e in matched if (e['state'] or '').lower() != 'running']
        filt = [s for s in facts['services'] if s in filters]

        # A nyomtató-jel az EREDETI INF-névre párosít (a spooler a DriverStore-mappát
        # nevezi meg, ami az eredeti nevet hordozza). `None` = nincs a spoolerben;
        # `[]` = be van jegyezve, de nincs hozzá telepített nyomtató.
        printer_use = printer_by_orig.get(own_origin) if own_origin else None
        in_spooler = printer_use is not None

        reasons = []
        if present:
            reasons.append('Jelenlévő eszköz használja: ' + ', '.join(present[:4])
                           + (f' (+{len(present) - 4})' if len(present) > 4 else ''))
        if running:
            reasons.append('Fut a kernel-szolgáltatása: ' + ', '.join(e['name'] for e in running))
        if printer_use:
            reasons.append('Telepített nyomtató használja: ' + ', '.join(printer_use[:3])
                           + (f' (+{len(printer_use) - 3})' if len(printer_use) > 3 else ''))
        if absent:
            reasons.append('Tartozik hozzá eszköz, de most NINCS csatlakoztatva: '
                           + ', '.join(absent[:3]) + (f' (+{len(absent) - 3})' if len(absent) > 3 else ''))
        if stopped and not running:
            reasons.append('Telepített, de épp nem futó szolgáltatás: '
                           + ', '.join(e['name'] for e in stopped))
        if filt:
            reasons.append('Szűrő-driverként be van jegyezve (akkor lép működésbe, '
                           'ha a hozzá tartozó eszköz csatlakozik): ' + ', '.join(filt))
        if in_spooler and not printer_use:
            reasons.append('Nyomtató-driver: be van jegyezve a nyomtatósor-kezelőbe '
                           '(Spooler), de jelenleg nincs hozzá telepített nyomtató.')
        if ext_on:
            reasons.append('Kiegészítő (Extension) INF, egy jelenlévő eszközre illik - a Windows '
                           'a fő driver mellé tölti be: ' + ', '.join(ext_on[:3])
                           + (f' (+{len(ext_on) - 3})' if len(ext_on) > 3 else ''))
        elif ext_off:
            reasons.append('Kiegészítő (Extension) INF egy most NEM csatlakoztatott eszközhöz: '
                           + ', '.join(ext_off[:3]))

        if present or running or printer_use or ext_on:
            state = USAGE_ACTIVE
        elif absent or in_spooler or ext_off or ((stopped or filt) and facts.get('hwid_count')):
            # Hardvert megnevező INF leállított szolgáltatással = az eszköze nincs bedugva
            # (a szolgáltatás csak a csatlakozáskor indul el; mérve: a Sony-kontroller WINUSB-je).
            state = USAGE_STANDBY
        elif stopped or filt:
            state = USAGE_IDLE
        elif facts.get('unreadable'):
            # NEMTUDÁS, NEM "NEM HASZNÁLT" (3. elv, 2026-10-12): az INF nélkül nem tudjuk,
            # milyen szolgáltatást telepít - egy csak szolgáltatással dolgozó driver
            # (vírusirtó, távoli asztal) futhat, és a "Csak a nem használtak" gomb kijelölné.
            state = USAGE_UNKNOWN
            reasons.append('A csomag INF-je nem olvasható, ezért nem ellenőrizhető, fut-e hozzá '
                           'szolgáltatás - eszköz nem kötődik hozzá.')
        else:
            state = USAGE_UNUSED
            reasons.append('Semmi nem hivatkozik rá: nincs hozzá eszköz a gépben, '
                           'és nem fut hozzá szolgáltatás.')
        # EGY FENT LÉVŐ PROGRAMHOZ TARTOZIK (2026-11-26): eszköz nélkül sem „nem használt” -
        # a programja bármikor használhatja (pl. a kártyaolvasó csak akkor van bedugva, ha
        # aláírnak vele). Csak a jel nélküli (és a nem eldönthető) állapotot írja át; a
        # bizonyíték minden állapotnál a buborékba kerül. NEM SZŰRŐ: a törlés mindenre megy.
        owner = (owners or {}).get(pub)
        if owner:
            reasons.append(f"Egy most is telepített program tette fel: {owner['program']} "
                           f"({owner['evidence']}).")
            if state in (USAGE_UNUSED, USAGE_UNKNOWN):
                state = USAGE_PROGRAM

        out[pub] = {
            'state': state,
            'devices': present,
            'absent_devices': absent,
            'ext_devices': ext_on,      # kiegészítő INF: ezek mellé tölti be a Windows (nem a kötött drivereik)
            'services': [{'name': e['name'], 'state': e['state']} for e in matched],
            'running_services': [e['name'] for e in running],
            'filter_services': filt,
            'printers': list(printer_use or []),
            'in_spooler': in_spooler,
            'program': owner['program'] if owner else None,
            'reasons': reasons,
            'summary': (f'kiegészítő: {ext_on[0]}' if (ext_on and not (present or running or printer_use))
                        else f'kiegészítő (kihúzva): {ext_off[0]}'
                        if (ext_off and state == USAGE_STANDBY and not (absent or stopped or filt or in_spooler))
                        else f"programé: {owner['program']}" if state == USAGE_PROGRAM
                        else 'nem ellenőrizhető (az INF nem olvasható)' if state == USAGE_UNKNOWN
                        else _summary(state, present, running, absent, stopped, filt,
                                      printer_use, in_spooler)),
        }
    return out


def _summary(state, present, running, absent, stopped, filt,
             printer_use=None, in_spooler=False):
    """A táblázat "Használat" oszlopának RÖVID szövege. Egy sor, ami azonnal megmondja,
    MIÉRT az adott állapot - a puszta "Használatban" felirat ugyanolyan vak lenne, mint
    a régi INF-név."""
    if state == USAGE_ACTIVE:
        if present and running:
            return f'{present[0]} + fut: {running[0]["name"]}'
        if present:
            return present[0] + (f' (+{len(present) - 1})' if len(present) > 1 else '')
        if running:
            return 'FUT: ' + ', '.join(e['name'] for e in running[:2])
        return (f'nyomtató: {printer_use[0]}'
                + (f' (+{len(printer_use) - 1})' if len(printer_use) > 1 else ''))
    if state == USAGE_STANDBY:
        if absent:
            return f'kihúzva: {absent[0]}' + (f' (+{len(absent) - 1})' if len(absent) > 1 else '')
        if in_spooler:
            return 'nyomtató-driver (nincs hozzá telepített nyomtató)'
        if filt:
            return 'nincs bedugva (szűrő-driver: ' + filt[0] + ')'
        if stopped:
            return 'nincs bedugva (szolgáltatás: ' + stopped[0]['name'] + ')'
        return 'nincs bedugva'
    if state == USAGE_IDLE:
        if filt:
            return 'szűrő-driver: ' + filt[0]
        return 'leállítva: ' + stopped[0]['name']
    if state == USAGE_UNKNOWN:
        return 'nem vizsgálva'
    return 'semmi nem használja'


def summarize_counts(usage):
    """Állapotonkénti darabszám - a felület fejlécéhez és a naplóhoz. Tiszta függvény."""
    counts = {USAGE_ACTIVE: 0, USAGE_STANDBY: 0, USAGE_IDLE: 0, USAGE_PROGRAM: 0, USAGE_UNUSED: 0,
              USAGE_UNKNOWN: 0}
    for entry in (usage or {}).values():
        st = (entry or {}).get('state', USAGE_UNKNOWN)
        counts[st] = counts.get(st, 0) + 1
    return counts


def present_device_map(usage):
    """A régi `{INF: [jelenlévő eszköznevek]}` alak.

    MIÉRT VAN KÜLÖN FÜGGVÉNYBEN: a lánc három helye (a törlés előtti pillanatkép, a
    "nem jött vissza" jelentés és a törlési előnézet) pontosan ezt az alakot várja, és
    szemantikailag is a JELENLÉVŐ eszközökre kérdez rá ("a gépben van-e még?"). Így a
    régi hívók változatlanul működnek, miközben EGY felderítés fut mindenki alatt."""
    return {inf: list(entry.get('devices') or [])
            for inf, entry in (usage or {}).items() if entry.get('devices')}


# =============================================================================
# 3) BELÉPÉSI PONTOK
# =============================================================================

def read_inf_facts(published_names=None, inf_dir=None, reader=None):
    """A published INF-ek beolvasása és a tények kinyerése.

    Mérve (2026-09-17): a gép mind a 144 third-party csomagjának published INF-je ott
    van a `%WINDIR%\\INF` mappában, tehát ez TISZTA FÁJLOLVASÁS - se `dism`, se
    `pnputil`, se WMI. `published_names` nélkül a mappa `oem*.inf` fájljait olvassuk,
    így a felderítés a csomaglistától is független.

    `reader`: a fájlolvasó (teszteléshez cserélhető). Alapból a projekt kódolás-felismerő
    olvasója, mert az INF-ek hol ANSI-k, hol BOM NÉLKÜLI UTF-16-osak - ez utóbbi némán
    nulla találatot adna (a CLAUDE.md-ben dokumentált NVIDIA-eset)."""
    if reader is None:
        from app.wu_core import _read_text_best_effort
        reader = _read_text_best_effort
    folder = inf_dir or _inf_dir()
    if published_names is None:
        try:
            published_names = [os.path.basename(p) for p in glob.glob(os.path.join(folder, 'oem*.inf'))]
        except Exception as e:
            logging.warning(f"[USAGE] A(z) {folder} mappa nem listázható: {e}")
            published_names = []
    facts, missing = {}, []
    for name in published_names:
        pub = _norm_inf(name)
        if not pub:
            continue
        path = os.path.join(folder, pub)
        text = reader(path)
        if not text:
            missing.append(pub)
        facts[pub] = parse_inf_facts(text)
        # Olvashatatlan INF = a szolgáltatás-jel NEM ellenőrizhető (build_usage ilyenkor
        # "nem használt" helyett "ismeretlen"-t mond, 2026-10-12).
        facts[pub]['unreadable'] = not text
    if missing:
        # Nem hiba: a csomagnak nem kötelező kernel-szolgáltatást telepítenie, és a
        # published INF is hiányozhat. De ki kell mondani, mert ilyenkor a csomag CSAK
        # az eszköz-oldali jelre támaszkodhat - a "miért nincs szolgáltatás-adat?"
        # kérdés máshonnan megválaszolhatatlan lenne.
        logging.debug(f"[USAGE] {len(missing)} published INF nem volt olvasható "
                      f"({folder}): {missing[:10]}")
    return facts


def _run_ps_json(run_fn, script, list_keys):
    """Egy PowerShell szkript JSON-kimenete dict-ként, vagy None (naplózva)."""
    res = run_fn(["powershell", "-NoProfile", "-Command", script],
                 encoding='utf-8', timeout=USAGE_QUERY_TIMEOUT)
    text = (getattr(res, 'stdout', '') or '').strip()
    if not text:
        logging.warning("[USAGE] A rendszerállapot-lekérdezés üres kimenetet adott "
                        f"(returncode={getattr(res, 'returncode', '?')}).")
        return None
    data = json.loads(text)
    if not isinstance(data, dict):
        logging.warning(f"[USAGE] Váratlan válasz-alak: {type(data).__name__}")
        return None
    # A ConvertTo-Json EGYETLEN elemű tömböt objektummá laposít - a lista-mezőket
    # ezért vissza kell listásítani, különben egyetlen eszközös gépen elszállna.
    for key in list_keys:
        val = data.get(key)
        if val is None:
            data[key] = []
        elif isinstance(val, dict):
            data[key] = [val]
    return data


def collect_usage_raw(run_fn, node_fn=None, class_filter_fn=None):
    """A rendszer állapota: eszközök + szűrők az eszközfából, kernel-szolgáltatások
    PowerShellből. Hibánál None.

    `node_fn` / `class_filter_fn`: az eszközfa- és osztályszűrő-olvasó (teszteléshez
    cserélhető; alapból `app/win32.py`). A visszatérő dict `nodes` kulcsa a TELJES
    eszközfa - a "Gép felépítése" nézet ezt használja, hogy ugyanabból az egy
    felderítésből dolgozzon, mint a használat-besorolás.

    Ha az eszközfa olvasása kivételt dob, a régi teljes PowerShell-út fut (WARNING-gal):
    a használat-felderítés egy ctypes-hiba miatt nem maradhat el, csak a gép-térkép."""
    try:
        if node_fn is None or class_filter_fn is None:
            from app import win32
            node_fn = node_fn or win32.enumerate_device_nodes
            class_filter_fn = class_filter_fn or win32.read_class_filters
        nodes = node_fn()
        class_filters = class_filter_fn()
    except Exception as e:
        logging.warning(f"[USAGE] Az eszközfa olvasása sikertelen ({e}) - tartalék: "
                        f"a teljes PowerShell-felderítés fut, a gép-térkép kimarad.",
                        exc_info=True)
        try:
            data = _run_ps_json(run_fn, DRIVER_USAGE_PS,
                                ('devices', 'services', 'filters', 'printers'))
            if data is not None:
                data['nodes'] = None
            return data
        except Exception as e2:
            logging.warning(f"[USAGE] A rendszerállapot lekérdezése sikertelen: {e2}")
            return None
    try:
        svc = _run_ps_json(run_fn, SERVICES_PS, ('services', 'printers'))
    except Exception as e:
        logging.warning(f"[USAGE] A kernel-szolgáltatások lekérdezése sikertelen: {e}")
        svc = None
    if svc is None:
        # A szolgáltatás-jel nélkül a futó, eszköz nélküli driverek (vírusirtó, távoli
        # asztal) "nem használt"-nak látszanának - pontosan a ninja-eset. Ilyenkor
        # inkább "ismeretlen" legyen minden, mint hamisan megnyugtató.
        return None
    return {
        'devices': devices_from_nodes(nodes),
        'services': svc.get('services') or [],
        'filters': sorted(filters_from_nodes(nodes, class_filters)),
        'printers': svc.get('printers') or [],
        'nodes': nodes,
    }


def collect_usage_context(run_fn, packages=None, inf_dir=None, node_fn=None, class_filter_fn=None):
    """A használat-besorolás ÉS a hozzá tartozó nyers adatok (eszközfa, INF-tények) -
    a Driverek nézet ebből építi a gép-térképet is, EGY felderítésből.

    Visszatérés: {'usage', 'raw', 'facts', 'published', 'originals'}, vagy None, ha a
    felderítés nem futott le."""
    published_names, originals = None, {}
    if packages:
        published_names = []
        for p in packages:
            if isinstance(p, dict):
                pub = _norm_inf(p.get('published'))
                if not pub:
                    continue
                published_names.append(pub)
                if p.get('original'):
                    originals[pub] = p['original']
            elif p:
                published_names.append(_norm_inf(p))
    raw = collect_usage_raw(run_fn, node_fn, class_filter_fn)
    if raw is None:
        return None
    facts = read_inf_facts(published_names, inf_dir)
    names = published_names or list(facts.keys())
    # A csomagok DriverStore-mappája (a két azonos nevű csomag szétválasztásához). Offline
    # célnál (`inf_dir` megadva) a futó rendszeré félrevezető lenne, ott kimarad.
    folders = {}
    if inf_dir is None:
        try:
            from app import win32
            folders = win32.driver_store_folders(names)
        except Exception as e:
            logging.debug(f"[USAGE] A DriverStore-mappák feloldása nem sikerült: {e}")
    # PROGRAM-HOVATARTOZÁS (2026-11-26, app/drvowner_core.py): csak élő rendszeren (offline
    # célnál a futó gép programjai semmit nem mondanak a másik Windowsról). `None` = nem
    # állapítható meg -> a besorolás a régi marad (a hiány nem bizonyíték).
    owners = None
    if inf_dir is None:
        try:
            from app import drvowner_core
            owners = drvowner_core.collect_package_owners(
                [{'published': n, 'original': originals.get(n) or '', 'folder': folders.get(n, '')}
                 for n in names])
        except Exception as e:
            logging.warning(f"[USAGE] A program-hovatartozás felderítése nem sikerült: {e}", exc_info=True)
    usage = build_usage(raw, facts, names, originals, folders, owners)
    counts = summarize_counts(usage)
    logging.info(
        f"[USAGE] {len(usage)} csomag besorolva: "
        f"{counts[USAGE_ACTIVE]} használatban, {counts[USAGE_STANDBY]} nincs bedugva, "
        f"{counts[USAGE_IDLE]} nem fut, {counts[USAGE_PROGRAM]} programhoz tartozik, "
        f"{counts[USAGE_UNUSED]} nem használt "
        f"(forrás: {'eszközfa' if raw.get('nodes') is not None else 'PowerShell-tartalék'}, "
        f"{len(raw.get('devices') or [])} kötött eszköz-példány, "
        f"{len(raw.get('services') or [])} kernel-szolgáltatás, "
        f"{len(raw.get('filters') or [])} szűrő-bejegyzés, "
        f"{len(raw.get('printers') or [])} spooler-nyomtatódriver)")
    # A NYOMTATÓ-JEL AZ EREDETI INF-NÉVRE PÁROSÍT, tehát `originals` nélkül NÉMA MARAD.
    # Ezt ki kell mondani, különben egy "miért van a nyomtató-driver a nem használtak közt?"
    # bejelentés megválaszolhatatlan: a naplóból kell látszania, hogy a jel egyáltalán
    # megszólalhatott-e.
    if raw.get('printers') and not originals:
        logging.warning("[USAGE] A spoolerben van nyomtató-driver, de a hívó nem adott "
                        "published->original párosítást - a nyomtató-jel ebben a körben "
                        "nem tud megszólalni.")
    # A "használatban" sorok NEVESÍTVE a naplóba: ha a technikus később arra panaszkodik,
    # hogy egy törlés után elromlott valami, ez a sor mondja meg, mit tudott a program a
    # törlés pillanatában.
    for pub, entry in sorted(usage.items()):
        if entry['state'] == USAGE_ACTIVE:
            logging.debug(f"[USAGE] {pub}: HASZNÁLATBAN - {'; '.join(entry['reasons'])}")
    # A NEM HASZNÁLT ÉS KÉSZENLÉTI CSOMAGOK IS NÉVVEL (2026-09-27): a felület "⚪ Nem
    # használt 3"-at írt, a naplóból viszont nem derült ki, MELYIK 3 - pedig egy "miért
    # nem használja a gép?" kérdés pontosan ezen múlik. Állapotonként EGY sor (nem
    # csomagonként), az eredeti INF-névvel, mert az `oemNN.inf` szám önmagában semmit
    # nem mond.
    for st in (USAGE_STANDBY, USAGE_IDLE, USAGE_PROGRAM, USAGE_UNUSED):
        names = [f"{pub} ({originals.get(pub) or '?'})" for pub, e in sorted(usage.items())
                 if e['state'] == st]
        if names:
            logging.info(f"[USAGE] {USAGE_LABELS.get(st, st)} ({len(names)}): {names}")
    return {'usage': usage, 'raw': raw, 'facts': facts, 'published': names,
            'originals': originals}


def collect_package_usage(run_fn, packages=None, inf_dir=None):
    """A MODUL FŐ BELÉPÉSI PONTJA: csomagonkénti használat-besorolás.

    `packages`: a már betöltött csomaglista (a `dism`/`pnputil` dict-jei `published` +
    `original` mezővel), vagy puszta published nevek listája, vagy None (ilyenkor a
    `%WINDIR%\\INF\\oem*.inf` fájlokból dolgozunk). A dict-alak a legjobb, mert az
    `original` nevekkel a futó szolgáltatások pontosabban köthetők csomaghoz.

    Visszatérés: {published_inf_kisbetűvel: {state, devices, absent_devices, services,
    reasons, summary, ...}}. A felderítés bukásakor ÜRES dict - a hívó ilyenkor
    `unknown` állapotot mutat, ami őszinte: az "ismeretlen" nem ugyanaz, mint a
    "nem használt", és egy törlési döntést nem szabad egy elbukott lekérdezésre
    alapozni.

    Vékony réteg a `collect_usage_context` fölött - a lánc hívói (törlési előnézet,
    "nem jött vissza" jelentés) csak a besorolást kérik, a gép-térképet nem."""
    ctx = collect_usage_context(run_fn, packages, inf_dir)
    return ctx['usage'] if ctx else {}
