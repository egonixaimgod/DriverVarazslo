"""A katalógus-döntés magja: a lehozott sorokból MELYIK csomag menjen az eszközre (2026-12-23).

Explicit user decision: *„mindig minden esetben kapjon drivert az eszköz ha az kaphat és van hozzá
… nem feltétlenül az a célom, hogy mindig a legfrissebb drivereket kapja meg"*, és *„elfogadhatatlan,
hogy … vagy nem talál hozzá drivert, vagy rossz drivert rak fel hozzá"*. Ebből két garancia:

  1. RÁSZORULÓ eszköz (nincs drivere / hibakódos / a Windows alapdriverén fut) mindig kap
     csomagot, ha a sorok között van letölthető, hozzá való és meg nem bukott;
  2. bizonyítottan nem hozzá való csomag soha nem jelölt, se nyertesként, se tartalékként.

A menet: `rank_tiers` SORRENDBE teszi a sorokat (kizárni csak azt zárja ki, ami soha nem lehet jó),
a `Picker.walk` a sorrendben haladva megnézi a csomag támogatott azonosítóit, és az első jókat adja
vissza. Nincs mintavétel, nincs „a legjobbak kiestek, tehát nincs csomag" ág: a következő sor jön.

Az előző, hét lépéses változat (`_CatalogProbe`, `_catalog_release_gate`, …) a sorokat előbb
leszűkítette, és ha a szűk kör kiesett, több ágon üres kézzel tért vissza. A rá írt garancia-teszt
(tests/test_search_guarantee_1223.py) generált eseteiben a rászoruló eszközök ~10%-a maradt így
csomag nélkül. Bizonyíték: docs/terep/kereso-katalogus-wu.md (grep: `két garancia`).

Tiszta modul: hálózatot csak a hívó által adott függvényeken át ér el."""

import logging
import re
from concurrent.futures import ThreadPoolExecutor

from app.wu_core import (_is_inbox_driver, _parse_driver_version, catalog_supports_device, driver_model_rank,
                         is_firmware_update, is_newer_release, specific_compat_ids)

# A sor OS-pontja, ha a katalógus címkéje szerint nem erre a gépre szól. A címke mindkét irányban
# téved (mérve: egy „Windows 11"-es AMD GPIO csomag Win10-en is jó), ezért ez csak hátrasorolás;
# a verdikt a letöltött INF dekorációja (`inf_os_applicable`).
OS_MAS_WINDOWS = -1
OS_MAS_PROCESSZOR = -2

# Részletlap / eszköz. A részletlapokat a katalógus nem korlátozza (mérve 2026-12-23: 4 szálon 4, 16 szálon
# 12 lap/mp), ezért RÁSZORULÓNÁL a teljes lehozott lista megnézhető. A korábbi 120-as keret után a 121. sor
# „nem tudjuk"-ként nyert egy olyan listában, amelynek mind a 256 sora más vezérlőé volt.
KERES_KORLAT_RASZORULO = 400
KERES_KORLAT = 64
KERES_SZALAK, KERES_SZALAK_MAX = 4, 16


class _Withdrawn(list):
    """A `supported(guid)` válasza egy VISSZAVONT csomagra: a katalógus listázza, de a részletlapja és a
    letöltési linkje sem létezik (2026-12-23, Dell G15 5530: 21 ilyen sor, élőben 2×21/21)."""


WITHDRAWN = _Withdrawn()      # azonosságra vizsgáljuk (`is`); üres lista, tehát máshol „nem tudjuk”

# Csak ezek a hibakódok javíthatók driverrel (a 12/14/21/22/24/45 nem driver-hiba).
DRIVER_FIXABLE_ERROR_CODES = {1, 3, 10, 18, 19, 28, 31, 32, 37, 39, 43, 52}

_KIEGESZITO_RE = re.compile(r'\b(extension|softwarecomponent)\b', re.IGNORECASE)
_APPLE_RE = re.compile(r'^\s*apple\b', re.IGNORECASE)
_APPLE_ESZKOZ_RE = re.compile(r'VEN_106B|VID_05AC|VID&0001004C|VID&0002004C|^ACPI\\APP', re.IGNORECASE)


def needs_driver(item, inst):
    """RÁSZORULÓ-e az eszköz: nincs drivere, driverrel javítható hibája van, vagy a Windows
    alapdriverén fut és gyári cserére jelölt. Neki bármely hozzá való gyári csomag nyereség."""
    return (not (inst.get('inf') or inst.get('version'))
            or int(item.get('err_code') or 0) in DRIVER_FIXABLE_ERROR_CODES
            or (bool(item.get('generic_ok')) and _is_inbox_driver(inst)))


def is_addon(title, item):
    """Kiegészítő csomag-e (Extension, SoftwareComponent) egy olyan eszköznek, amelyik nem maga is
    szoftverkomponens? Az ilyen csomagtól az eszköz magában nem működik: csak az alapdriverek után jöhet."""
    if str(item.get('id') or '').upper().startswith('SWC\\') and not re.search(r'\bextension\b', title or '', re.I):
        return False
    return bool(_KIEGESZITO_RE.search(title or ''))


def other_maker_only(title, item, machine_maker=''):
    """Csak a saját gépeihez ad-e ki drivert a kiadó, és ez nem az ő gépe? Egyetlen ilyen kiadó van a
    mért 404 chipen és a terepi naplókban: az Apple (Boot Camp). A 2010-es keltezésű Intel USB-csomagja
    négy ThinkPad-láncban minden körben nyert, letöltődött, és a Windows egyszer sem fogadta el."""
    if not _APPLE_RE.match(title or '') or 'apple' in (machine_maker or '').lower():
        return False
    return not any(_APPLE_ESZKOZ_RE.search(str(h or '')) for h in [item.get('id')] + list(item.get('all_hwids') or []))


def _fo_sorrend(row):
    """Egy szinten belül: dátum, aztán OS-illeszkedés, aztán verzió (a verzió-sémák összehasonlíthatatlanok)."""
    return (row[3] or ''), row[0], _parse_driver_version(row[2]) or ()


def _nem_regebbi_verzio(row, inst):
    """Windows-alapdriveren futó, de NEM cserejelölt eszköz (pl. kompozit USB-szülő) kapuja: csak a nagyobb
    verzió jelölt. A dátum itt nem használható: az alapdriver dátuma a Windowsé, minden gyári csomag „újabb" nála."""
    uj, regi = _parse_driver_version(row[2]), _parse_driver_version(inst.get('version'))
    return uj is None or regi is None or uj > regi


def _kiadas_rang(row, inst):
    """Hibás eszköz MEGLÉVŐ gyári driveréhez képest: 0 = másik, nem régebbi kiadás; 1 = ugyanaz (újratelepítés);
    2 = régebbi. Ami most hibázik, azt nem tesszük vissza elsőként."""
    if not inst.get('version'):
        return 0
    if _parse_driver_version(row[2]) and _parse_driver_version(row[2]) == _parse_driver_version(inst.get('version')):
        return 1
    return 2 if is_newer_release(row[3], row[2], inst.get('date'), inst.get('version')) is False else 0


def rank_tiers(item, inst, rows, own_guids, machine_maker='', bad_guids=(), size_ok=None, kesobb=()):
    """A sorok (pont, guid, cím, dátum) szintekre bontva, a legjobbtól: `[(név, [sor, …]), …]`.

    Végleg csak az esik ki, ami soha nem lehet jó: firmware (rögzített szabály), korábban letöltött és
    megbukott GUID, más gépgyártó saját csomagja, és alapdriver cseréjénél a Microsoft saját sora.
    RÁSZORULÓNÁL minden más bent marad, hátrébb sorolva. Hibátlan gyári driveren csak az ÚJABB kiadás
    jelölt (visszalépés nincs), és a más gépgyártóké közül csak a `size_ok` szerinti méretűek.
    `kesobb`: amit az eszköz egy korábbi futásban nem vett át, de bizonyítottan nem rossz - a legvégére."""
    csere = bool(item.get('generic_ok')) and _is_inbox_driver(inst)
    inbox = _is_inbox_driver(inst)
    raszorulo = needs_driver(item, inst)
    ki = {'firmware': 0, 'korábban megbukott': 0, 'más gépgyártóé': 0, 'Microsoft-csomag': 0, 'nem újabb': 0,
          'más Windowsra szól': 0, 'nagy, más gépgyártóé': 0}
    jeloltek = []
    for r in rows:
        ok = ('korábban megbukott' if r[1] in bad_guids
              else 'firmware' if is_firmware_update({'Title': r[2]})
              else 'más gépgyártóé' if other_maker_only(r[2], item, machine_maker)
              else 'Microsoft-csomag' if csere and (r[2] or '').strip().lower().startswith('microsoft')
              else '')
        if ok:
            ki[ok] += 1
        else:
            jeloltek.append(r)
    if not raszorulo:
        illo_os = [r for r in jeloltek if r[0] >= 1] or [r for r in jeloltek if r[0] >= 0] or jeloltek
        ki['más Windowsra szól'] = len(jeloltek) - len(illo_os)
        jeloltek = illo_os
        ujabb = [r for r in jeloltek if (
            _nem_regebbi_verzio(r, inst) if inbox else
            is_newer_release(r[3], r[2], inst.get('date'), inst.get('version')) is not False)]
        ki['nem újabb'] = len(jeloltek) - len(ujabb)
        if own_guids and size_ok:
            jo = [r for r in ujabb if r[1] in own_guids or size_ok(r[1])]
            ki['nagy, más gépgyártóé'] = len(ujabb) - len(jo)
            ujabb = jo
        jeloltek = ujabb
    hibas_gyari = raszorulo and not inbox and bool(inst.get('version'))
    szintek = {}
    for r in jeloltek:
        kulcs = (r[1] in kesobb, is_addon(r[2], item), 0 if r[0] >= 1 else 1 - r[0],
                 _kiadas_rang(r, inst) if hibas_gyari else 0, r[1] not in own_guids)
        szintek.setdefault(kulcs, []).append(r)
    ki = {k: v for k, v in ki.items() if v}
    if ki:
        logging.debug(f"[CATALOG] {item.get('name')}: {sum(ki.values())}/{len(rows)} sor nem jelölt: {ki}")
    out = []
    for kulcs in sorted(szintek):
        volt, kieg, os_szint, rang, idegen = kulcs
        nev = ', '.join(x for x in ('általános kulcs' if idegen else 'a gép saját kulcsa',
                                    ('', 'szerver-Windows', 'más Windowsra címkézve', 'más processzorra')[os_szint],
                                    ('', 'a mostanival azonos kiadás', 'régebbi kiadás')[rang],
                                    'csak kiegészítő' if kieg else '',
                                    'egy korábbi futásban az eszköz nem vette át' if volt else '') if x)
        out.append((nev, sorted(szintek[kulcs], key=_fo_sorrend, reverse=True)))
    return out


def _cim(row):
    return (row[2] or '').strip().lower()


def match_position(dev_ids, supported):
    """Mennyire pontosan nevezi meg a csomag az eszközt: az első egyező azonosító helye az eszköz
    (a legszűkebbel kezdődő) listájában, ahogy a Windows is rangsorol; csak általános egyezésnél a lista hossza."""
    van = {str(s).strip().lower() for s in supported or ()}
    return next((i for i, d in enumerate(dev_ids) if d in van), len(dev_ids))


class Picker:
    """A szintek bejárása: melyik sor az eszközé. A `supported(guid)` a csomag azonosító-listája
    (None = nem tudjuk, `WITHDRAWN` = visszavonták), a `models(guid)` a részletlap `Driver Model` mezője."""

    def __init__(self, item, supported, models, raszorulo):
        self.item, self._supported, self._models, self._raszorulo = item, supported, models, raszorulo
        self._keret = KERES_KORLAT_RASZORULO if raszorulo else KERES_KORLAT
        self.dev_ids = []
        for h in list(item.get('all_hwids') or []) + specific_compat_ids(item):
            if h and str(h).lower() not in self.dev_ids:
                self.dev_ids.append(str(h).lower())
        self.kizart = {}        # {guid: ok}
        self._listak = {}       # {guid: lista | None}

    def _lekerdez(self, sorok):
        """A sorok azonosító-listái párhuzamosan. A keret fölött a sor „nem tudjuk": RÁSZORULÓNÁL jelölt
        marad (a telepítő az INF alapján dönt), egy jól működő eszköznek viszont nem ajánljuk fel."""
        kell = [r[1] for r in sorok if r[1] not in self._listak]
        most, tul = kell[:self._keret], kell[self._keret:]
        self._keret -= len(most)
        if len(most) > 1:
            with ThreadPoolExecutor(max_workers=len(most)) as ex:
                self._listak.update(zip(most, ex.map(self._supported, most)))
        elif most:
            self._listak[most[0]] = self._supported(most[0])
        # A visszavont csomag nem fogyasztja a keretet: mögötte ugyanannyi élő sor legyen megnézhető.
        self._keret += sum(self._listak[g] is WITHDRAWN for g in most)
        if tul:
            self._listak.update(dict.fromkeys(tul))
            if not self._raszorulo:
                self.kizart.update(dict.fromkeys(tul, 'a részletlap-keret elfogyott, nem tudjuk, ide való-e'))

    def verdict(self, row):
        """True = az eszközé, False = bizonyítottan nem az, None = nem tudjuk."""
        ids = self._listak.get(row[1])
        if row[1] in self.kizart:
            return False
        if ids is WITHDRAWN:
            self.kizart[row[1]] = 'a katalógus már visszavonta, nem tölthető le'
            return False
        if not ids or not self.dev_ids:
            return None
        jo, cc_id = catalog_supports_device(self.dev_ids, ids, row[2])
        if not jo:
            self.kizart[row[1]] = (f"a {len(ids)} támogatott azonosítója közül csak a buszvezérlő fajtája "
                                   f"egyezik ({cc_id}), a rajta lógó eszközt nem nevezi meg" if cc_id else
                                   f"a {len(ids)} támogatott azonosítója között nincs ott az eszközé")
        return jo

    def proven(self, guid):
        """A csomag listájában BIZONYÍTOTTAN ott van az eszköz (nem csak „nem tudjuk")."""
        return bool(self._listak.get(guid)) and guid not in self.kizart

    def walk(self, tiers, need):
        """Az első `need` különböző című, ide való csomag, a sorrendjükben. Egy szinten belül a
        bizonyítottan jó megelőzi azt, amiről nem tudjuk. Egy cím alatt több, ELTÉRŐ listájú bejegyzés is
        lehet (mérve: 4-ből 2 illett): ha az egyik kiesik, a testvére jön, a kizárás nem száll át rá."""
        lanc, cimek = [], set()
        for nev, sorok in tiers:
            jok, talan, maradt = {}, {}, list(enumerate(sorok))
            while True:
                maradt = [(i, r) for i, r in maradt if r[1] not in self.kizart and _cim(r) not in cimek]
                van, kell = sorted([*jok, *talan]), need - len(lanc)
                if not maradt or (len(van) >= kell and maradt[0][0] > van[kell - 1]):
                    break
                # Minél több sor esett ki eddig, annál nagyobb adagban nézzük a következőket.
                meret = min(KERES_SZALAK_MAX, min(KERES_SZALAK, max(1, kell - len(van))) + len(self.kizart) // 4)
                elsok = {}
                for i, r in maradt:
                    elsok.setdefault(_cim(r), i)
                # Címenként előbb egy sor megy; ahol egy testvér már kiesett, ott a többi is mehet vele.
                # Enélkül a kevés című listát egyesével kérdeztük (2026-12-23, Dell G15: 159 sor, 3 cím, 4 perc).
                esett = {_cim(r) for r in sorok if r[1] in self.kizart}
                koteg = [(elsok[_cim(r)] != i, i, r) for i, r in maradt if elsok[_cim(r)] == i or _cim(r) in esett]
                koteg = sorted((i, r) for _testver, i, r in sorted(koteg)[:meret])
                self._lekerdez([r for _i, r in koteg])
                for i, r in koteg:
                    if _cim(r) in cimek:
                        continue
                    v = self.verdict(r)
                    if v is not False:
                        cimek.add(_cim(r))
                        (jok if v else talan)[i] = r
            if jok or talan:
                logging.debug(f"[CATALOG] {self.item.get('name')}: szint „{nev}”: {len(jok)} ide való, "
                              f"{len(talan)} nem eldönthető a megnézettekből.")
            lanc += self._holtverseny([jok[i] for i in sorted(jok)]) + [talan[i] for i in sorted(talan)]
            if len(lanc) >= need:
                break
        return lanc[:need]

    def _holtverseny(self, jok):
        """Azonos dátumú, ide való csomagok közül az nyer, amelyik pontosabban nevezi meg az eszközt,
        aztán amelyiknek a `Driver Model` mezőjében ott a neve. Csak a legfrissebb dátumot rendezi."""
        elso = [r for r in jok if r[3] == jok[0][3]] if jok else []
        hely = {r[1]: match_position(self.dev_ids, self._listak.get(r[1])) for r in elso}
        nev = {}
        if len(elso) > 1 and len(set(hely.values())) < len(elso):
            nev = {r[1]: -driver_model_rank(self.item.get('name'), self._models(r[1])) for r in elso}
        return sorted(elso, key=lambda r: (hely[r[1]], nev.get(r[1], 0))) + jok[len(elso):]
