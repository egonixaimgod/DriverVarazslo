"""DriverVarázsló GUI - ESZKÖZ-ÚJRAKÖTÉS ("miért nem a friss drivert használja?").

A DriverToolApi része (összerakás: app/gui/api.py).

MIÉRT LÉTEZIK - terepen kétszer bizonyítva, ThinkPad T580, 2026-08-24 és 08-25:
egy driver FEL TUD MENNI ÚGY, hogy az eszköz mégsem indul el rajta. A gép saját
`setupapi.dev.log`-ja szó szerint ezt írta:

    Installing best driver (oem19.inf) on device 'ACPI\\LEN009B'
    Strong Name=oem19.inf:...:LENOVO_GROUP53_InterTouch_Win8_Inst:19.3.4.228
    Start: ACPI\\LEN009B\\4&27A0EA9D&0
    Device 'ACPI\\LEN009B' not started: Device has problem: 0x0a (CM_PROB_FAILED_START)

A Windows ilyenkor VISSZAESIK a saját általános driverére (itt: `msmouse.inf`, PS/2
egér-emuláció), ami hibátlanul elindul - tehát a ConfigManagerErrorCode 0 lesz, és minden
hibakód-alapú ellenőrzés (a miénk is) tisztának látja a gépet. Közben a tapipad szaggat,
dobálja a kurzort, elveszti a trackinget, a fizikai gombjai nem működnek - mert a
precíziós út helyett PS/2-emulációban fut.

MI GYÓGYÍTJA MEG: az eszköz ÚJRAENUMERÁLÁSA. A technikus terepen véletlenül találta meg -
kivette az SSD-t a gépből, betette máshova, majd visszarakta, és utána hibátlan lett a
tapipad. Nem új driver kellett: a friss eszköz-felderítéskor a Windows NULLÁRÓL választ
drivert, és akkor a gyári csomag már el tud indulni. Ennek pontos szoftveres megfelelője
a `pnputil /remove-device` + `/scan-devices` páros, és ezt csinálja ez a modul - hogy
soha többé ne kelljen hozzányúlni a vashoz.

EZ NEM A TILTOTT "mentsük el a régi drivert és rakjuk vissza" MINTA (lásd CLAUDE.md):
itt a lánc által MOST telepített, a DriverStore-ban ott lévő csomag telepítését fejezzük
be. Semmit nem konzerválunk a gép fix előtti állapotából.

A KÖR TERJEDELME (explicit user decision, 2026-08-25): MINDEN alapdriveres eszköz, kivéve
a tárolót/firmware-t és a rendszerlemez eszközláncát - lásd REBIND_BLOCKED_CLASSES. A
korábbi osztály-FEHÉRLISTA ugyanabba a hibába esett, amit a CLAUDE.md a generic-replace
osztálylistáinál már egyszer megírt: egy eszköz azért nem kapta meg a gépen MÁR OTT LÉVŐ
gyári drivert, mert az osztálya nem volt felsorolva (kimaradt pl. a videokártya és a
kártyaolvasó is). Az ár, amit ezért cserébe kezelni kell: a kör az USB-vezérlőt és a
HID-eszközöket is érinti, tehát a billentyűzet/egér a kör után halott lehet - ezért kéri a
felület ELŐRE a hozzájárulást, és ezért indul újra a gép magától a végén
(_rebind_countdown).
"""
import time
import json
import logging

from app.common import _ps_quote
from app.wu_core import query_pnp_devices
from app.wu_core import _filter_wu_scan_devices
from app.wu_core import _is_inbox_driver
from app.wu_core import _hwid_tokens
from app.wu_core import _hwid_token_seq
from app.wu_core import is_specific_hwid
from app.wu_core import extract_inf_hardware_ids
from app.wu_core import _read_text_best_effort
from app.wu_core import driverstore_package_inf
from app.wu_core import _pnputil_device_lines
from app.wu_core import inf_is_placeholder
from app.wu_core import STORAGE_RISK_CLASSES
from app.wu_core import FIRMWARE_RISK_CLASSES
from app.wu_core import _collect_boot_path_protection

# A PnP-nek kell pár másodperc, mire az újraenumerálás után rákötötte a drivert.
REBIND_SETTLE_SECONDS = 5

# CSAK AZOKAT AZ ESZKÖZÖKET RÚGJUK MEG, AMIKHEZ VAN GYÁRI CSOMAG A GÉPEN
# (explicit user decision, 2026-09-01 - a 2026-08-25-i "mindent meg lehet rúgva"
# terjedelem SZŰKÍTÉSE, nem a visszavonása).
#
# MIÉRT: a kör két, minőségileg különböző esetet kezelt egyformán. Ahol van stage-elt
# gyári csomag, ott az újraenumerálás VALÓDI munkát végez: a Windows nulláról választ, és
# a csomag el tud indulni - pontosan ez a T580 tapipadjának esete, amiért a modul született.
# Ahol viszont NINCS csomag a gépen, ott a Windowsnak nincs miből jobbat választania, tehát
# garantáltan ugyanazt az inbox drivert köti vissza - ezt a kör saját üzenete is kimondja
# ("Ha nincs jobb, ugyanazt kapja vissza"). Az a menet tehát idő és kockázat, nulla
# nyereséggel.
#
# MÉRVE (2026-09-01, Dell Latitude 5580, Build 288): 30 megrúgott eszközből **4**-hez volt
# csomag, 26-hoz nem; a kör ~3,5 percig tartott, és a záró jelentés szerint utána is 9
# eszköz maradt alapdriveren. Ugyanez a T580-on 8 eszközből 0 azonnali visszakötés.
#
# A KOCKÁZAT-CSÖKKENÉS ÖNMAGÁBAN IS INDOK: a kör az USB-vezérlőt, a HID-eszközöket és a
# billentyűzetet is érinti, ezek az újraindításig halottak. Minél kevesebb csomópontot
# bántunk feleslegesen, annál kisebb az esély, hogy a technikus egy használhatatlan géppel
# marad, ha az újraindítás valamiért elmarad.
#
# A kihagyott eszközök NEM tűnnek el a szem elől: a záró egészségjelentés
# (`_emit_driver_health`) továbbra is felsorolja, ami alapdriveren maradt.
REBIND_ONLY_WITH_PACKAGE = True

# Visszaszámlálás a kör végi automatikus újraindításig (lásd _rebind_countdown).
REBIND_REBOOT_GRACE_SECONDS = 10

# MINDEN ÚJRAENUMERÁLHATÓ, KIVÉVE A TÁROLÓT ÉS A FIRMWARE-T (explicit user decision,
# 2026-08-25): "mindent rúgjon meg ami nem boot kritikus... ha van gyári driver akkor
# inkább az legyen fent mint az inbox, kivéve a vezérlő és a firmware".
#
# Ez a projekt általános szabályának a folytatása (CLAUDE.md): a kizárás csak az lehet,
# amit a felhasználó tilt le, illetve ami nem hardver. A korábbi FEHÉRLISTA
# (egér/HID/billentyű/hang/háló/kamera/monitor) ugyanabba a hibába esett, mint a
# generic-replace osztálylistái: egy kártyaolvasó, egy chipset-eszköz vagy egy alapdriveren
# ragadt VIDEOKÁRTYA azért nem kapta meg a gépen MÁR OTT LÉVŐ gyári drivert, mert az
# osztálya nem volt felsorolva.
#
# MI MARAD KI, ÉS MIÉRT:
#   1) tároló + firmware osztályok (lent): a csomópont pár másodperces eltűnése a FUTÓ
#      rendszert viheti el, a firmware-nél pedig eleve nem driver-cseréről van szó;
#   2) a rendszerlemezt hordozó TELJES eszközlánc, osztálytól függetlenül - lásd
#      _rebind_candidates. Az osztály-tiltás ezt NEM fedi le: a dev gépen a lánc
#      `WD Blue SN580 [DiskDrive] -> NVMe vezérlő [SCSIAdapter] -> PCI Express Root Port
#      [System] -> Root Complex [System] -> ACPI [System]`, tehát a boot NVMe alatti PCIe
#      port System osztályú, és a puszta osztálylista alapján kirúgható lenne;
#   3) típuskódos azonosítójú eszköz (rendszeridőzítő, PCI-híd): ehhez gyári csomag nem
#      létezhet, tehát az újraenumerálás garantáltan ugyanazt az inbox drivert hozná
#      vissza - csak időbe és fölösleges kockázatba kerülne.
#
# AMI TUDATOSAN BENNE MARADT, pedig a Build 274-es futásnál gyanús volt: TPM, USB-vezérlő
# és -gyökérhub, PCIe portok, processzorösszesítő. Ezek a Windows saját busz-driverén
# futnak, ott is maradnak (nincs jobb csomag), a csomópont-eltávolítás pedig nem törli a
# TPM tartalmát (az a `tpm.msc` Clear, nem ez), csak újrafelderítteti az eszközt. A
# gyakorlati ár: az USB-vezérlő kirúgásakor a billentyűzet/egér az újraindításig nem
# működik - ezért mondja ki a felület, hogy ÚJRAINDÍTÁS KELL, és ezért ajánlja fel egyből.
REBIND_BLOCKED_CLASSES = set(STORAGE_RISK_CLASSES) | set(FIRMWARE_RISK_CLASSES)

# FAIL-SAFE: ha a rendszerlemez eszközláncát NEM sikerült felderíteni, a busz-/
# infrastruktúra-osztályokat is kihagyjuk, mert pont ezek visznek a boot-eszközhöz
# (PCIe port, root complex, ACPI csomópont). Ugyanaz az elv, mint a törlési fázis
# BOOT_FALLBACK_PROTECT_CLASSES ága: bizonytalanságban az óvatos ág.
REBIND_BOOT_FALLBACK_CLASSES = {'SYSTEM', 'COMPUTER'}

# A GYÁRTÓT ÉS AZ ESZKÖZT azonosító tokenek. Ezeknek KELL egyezniük ahhoz, hogy két
# hardver-azonosítót ugyanarra az eszközre vonatkozónak tekintsünk. A SUBSYS/REV/COL/MI
# eltérhet (ugyanaz a chip más gépgyártói változatban, illetve a kompozit eszköz
# interfészei), a VEN/DEV (PCI, ACPI) és a VID/PID (USB, HID) viszont nem.
_IDENTITY_PREFIXES = ('VEN_', 'DEV_', 'VID_', 'PID_')


def _identity_tokens(tokens):
    return frozenset(t for t in tokens if t.startswith(_IDENTITY_PREFIXES))


def _rev_tokens(hwid):
    """Egy hardver-azonosító REV_ tokenjei (halmaz)."""
    t = _hwid_tokens(hwid)
    return {x for x in (t[1] if t else ()) if x.startswith('REV_')}


def dev_rev_tokens(hwids):
    """Az ESZKÖZ összes azonosítójából kigyűjtött REV_ tokenek. Tiszta függvény."""
    out = set()
    for h in hwids or []:
        out |= _rev_tokens(h)
    return out


def rev_conflict(inf_id, dev_revs):
    """Ellentmond-e egy INF-azonosító REVÍZIÓJA az eszköz ismert revízióinak?

    >>> A `SUBSYS`/`REV` "eltérhet" FELTEVÉS A REV-RE TÉVES - terepen mérve. <<<
    (2026-09-21, Dell Latitude 5480, Build 326.) Ez a modul eddig azt írta, hogy a
    gyártó+eszköz tokenek egyezése után "a `SUBSYS`/`REV` eltérés még belefér". A SUBSYS-ra
    ez igaz (ugyanaz a chip más gépgyártó gépében), a REV-re NEM: az USB/PCI revízió az
    eszköz hardver-változata, amihez a gyártó külön INF-szekciót ír. A napló:

        eszköz : USB\\VID_0BDA&PID_8153&REV_31FD      (Realtek USB GbE)
        INF    : USB\\VID_0BDA&PID_8153&REV_32FD      (rtump64arm64sta.inf)
        [REBIND] Egyezés: Realtek USB GbE Family Controller [USB\\VID_0BDA&PID_8153] <- ...

    A párosítás azért mondott egyezést, mert az eszköz REV NÉLKÜLI (kompatibilis)
    azonosítóját hasonlította az INF specifikus azonosítójához, és halmazként
    `{VID,PID} <= {VID,PID,REV_32FD}`. A revízió viszont ütközik: a `31FD` nem `32FD`.
    Következmény a naplóban: a kör eltávolította az eszköz csomópontját és
    újratelepítette a ROSSZ revíziójú INF-et, a Windows (helyesen) nem kötötte rá
    (`[GENERIC] ... a gyári csomag felment, de az eszköz a Windows driverén maradt`),
    és mindez egy fölösleges újraindításba került.

    A SZABÁLY SZŰK, hogy a bevált eseteket ne rontsa el: csak akkor ellentmondás, ha
    MINDKÉT oldal közöl revíziót, és nincs közös. Ha az INF általánosabb (nincs REV-je),
    az a legitim részhalmaz-eset, és marad egyezés - ez a leggyakoribb alak. Regresszió-
    tesztelve a dokumentált terepi esetekre (R9 200 `ven+dev+rev`, amdafd `ven+cc`, USB
    kompozit `&MI_00`, ACPI pontos egyezés)."""
    if not dev_revs:
        return False                       # az eszköz nem közöl revíziót: nincs mit ütköztetni
    inf_revs = _rev_tokens(inf_id)
    if not inf_revs:
        return False                       # az INF általánosabb: legitim részhalmaz-eset
    return not (inf_revs & dev_revs)


def _strict_hwid_match(inf_id, dev_hwid):
    """SZIGORÚ azonosító-egyezés (a laza `_hwid_matches` helyett - lásd
    _staged_vendor_inf_for indoklását: a laza változat terepen Intel GPS-drivert húzott
    egy USB kompozit eszközre, és a gomb ezután kiszedte a tapipadot)."""
    a, b = _hwid_tokens(inf_id), _hwid_tokens(dev_hwid)
    if not a or not b or a[0] != b[0]:          # busz-előtag nélkül / eltérő buszon: nem
        return False
    ia, ib = _identity_tokens(a[1]), _identity_tokens(b[1])
    if not ia or not ib:
        # Nincs VEN/DEV-szerű tagja valamelyiknek (pl. `ACPI\LEN009B`): csak a teljes
        # tokenkészlet AZONOSSÁGÁT fogadjuk el - részhalmaz itt vaktalálat lenne.
        return a[1] == b[1]
    if ia != ib:
        return False
    # A HID-KOLLEKCIÓ LÁNCA (&COL..) HALMAZKÉNT LÁTHATATLAN - UGYANAZ A SZABÁLY, MINT A
    # `wu_core._hwid_matches`-BEN (2026-09-21, terepen mérve, HP EliteDesk + Alps).
    #
    # A COL-szabály 2026-09-03-án BEKERÜLT a laza `_hwid_matches`-be, de EBBŐL, a
    # SZIGORÚBBNAK szánt párjából KIMARADT - a projekt legrégebbi visszatérő hibája
    # (duplikált logika, aminek az egyik példánya lemarad). A mérés:
    #
    #   INF    : HID\VID_044E&PID_1212&COL02            {VID_044E, PID_1212, COL02}
    #   eszköz : HID\VID_044E&PID_1212&COL02&COL04      {VID_044E, PID_1212, COL02, COL04}
    #
    # A `<=` részhalmaz-szabály szerint ez EGYEZÉS, pedig két KÜLÖN csomópont: az INF a
    # touchpad-kollekciót deklarálja, az eszköz annak egy GYEREK-kollekciója. Emiatt az
    # újrakötés-kör négy csomópontot (`&COL01..COL04`) fölöslegesen eltávolított, majd
    # kikényszerített egy újraindítást - a naplóban `[REBIND] Egyezés: ... <- apvhid.inf`
    # négyszer, `2. lépés - a csomópont eltávolítása` négyszer.
    #
    # A COL-lánc SORREND és DARABSZÁM szerint azonosít; rá csak a PONTOS egyezés jó.
    if ([t for t in _hwid_token_seq(inf_id) if t.startswith('COL')]
            != [t for t in _hwid_token_seq(dev_hwid) if t.startswith('COL')]):
        return False
    # AZ USB-INTERFÉSZ (&MI_xx) IS PONTOS EGYEZÉST KÉR (2026-09-27, terepen mérve,
    # ASRock B450M, Build 339). Ugyanaz a hiba, mint a COL-láncnál, csak az USB kompozit
    # eszközön: a gyerek-interfésznek szóló INF (`USB\VID_1532&PID_00B9&MI_02`, Razer)
    # a SZÜLŐ kompatibilis azonosítójára (`USB\VID_1532&PID_00B9`) részhalmazként
    # "illett", ezért a záró kör a szülőt rúgta meg - egy újraindításért, eredmény
    # nélkül, mert a Windows egy interfész-INF-et soha nem köt a szülőre (annak az
    # `usb.inf` a helyes drivere). A gyerek-csomópont viszont a SAJÁT `&MI_02`
    # azonosítójával továbbra is pontosan illeszkedik, tehát ha a gyári driver a
    # gyereken nem fut, a kör azt köti újra - a CÉL (minden eszköz gyári driveren)
    # változatlan, csak a rossz eszköz megrúgása marad el.
    if ([t for t in _hwid_token_seq(inf_id) if t.startswith('MI_')]
            != [t for t in _hwid_token_seq(dev_hwid) if t.startswith('MI_')]):
        return False
    # A gyártó+eszköz egyezik; a többi tag (SUBSYS/REV/MI) egyik irányban bővebb lehet.
    return a[1] <= b[1] or b[1] <= a[1]


class GuiRebindMixin:
    """Eszköz-újrakötés: automatikusan (AutoFix záró köre) és kézzel (gomb)."""

    # ------------------------------------------------------------------
    # KÖZÖS MAG - ezt hívja az AutoFix regresszió-javítója ÉS a kézi gomb is
    # ------------------------------------------------------------------
    def _rebind_device(self, pnp, inf_path, dev_name, dev_class, task_id, verify=True, allow_remove=True):
        """Egy eszköz visszakötése a stage-elt gyári driverre.

        Visszatérés: 'fixed' | 'needs_reboot' | 'removed' | 'kept' | 'failed'.

        A LÉPCSŐK ÉS AZ INDOKLÁSUK (terepen mérve, ThinkPad T580):
          1) a csomag újratelepítése (`pnputil /add-driver ... /install`) - ez önmagában
             sokszor NEM vált kötést, mert a Windows a meglévő drivert elég jónak látja;
          2) a csomópont ELTÁVOLÍTÁSA (`/remove-device`) + `/scan-devices` - néha elég;
          3) ha nem: ÚJRAINDÍTÁS. **Ez a lényeg.** A technikus terepen az SSD ki-be
             pakolásával javította meg a tapipadot, és annak a hatása nem a csomópont
             eltávolítása volt, hanem hogy UTÁNA A GÉP ÚJRAINDULT és a Windows a teljes
             eszközfát nulláról derítette fel. A Build 273-as futás ezt be is bizonyította:
             a `/remove-device` + `/scan-devices` páros 8 eszközből NULLÁT kötött vissza -
             mert újraindítás nélkül a PnP nem építi újra a köteléket.
             Ezért az eltávolítás után `needs_reboot`-ot adunk vissza: a csomópont ilyenkor
             már NINCS meg, tehát a következő induláskor a Windows frissen felderíti - ez a
             lemez visszadugásának pontos megfelelője.

        `allow_remove=False` (2026-12-22): csak az 1) lépcső. A regresszió-javítás hívja így, mert utána
        nem mindig jön újraindítás, és a rendszerlemez láncát sem ellenőrzi.

        A tárolóvezérlőket/lemezeket SOSEM távolítjuk el: ott a csomópont eltűnése a futó
        rendszert viheti el. Beviteli/egyéb eszköznél ez ártalmatlan."""
        add_out = ''
        if inf_path:
            logging.info(f"[REBIND] 1. lépés - újratelepítés: {dev_name} <- {inf_path}")
            res = self._run(['pnputil', '/add-driver', inf_path, '/install'],
                            timeout=600, ok_codes=(0, 259, 3010))
            add_out = getattr(res, 'stdout', '') or ''
            self._run(['pnputil', '/scan-devices'], timeout=300)
            if self._device_on_vendor_driver(pnp):
                logging.warning(f"[REBIND] SIKER (újratelepítéssel): {dev_name}")
                return 'fixed'

        if not allow_remove:
            logging.info(f"[REBIND] {dev_name}: az újratelepítés nem kötött rá - eltávolítás ezen a ponton nincs.")
            return 'failed'
        # A CHIPSET-INF SZÁNDÉKOSAN RÉGI DÁTUMA (2026-12-23, HP 830 G8; 2026-11-17, ASUS X421EA): az Intel az
        # elnevező INF-jeit 1968-ra dátumozza, hogy a Windows működő driverével szemben mindig veszítsenek. Ha
        # a pnputil a SAJÁT példányra ki is mondja, hogy marad a mostani driver, az eltávolítás és az
        # újraindítás ugyanezt adná vissza. Más csomagra ez NEM igaz (T580 tapipad): ott megy a 2) lépcső.
        if (('up-to-date', (pnp or '').strip().upper()) in _pnputil_device_lines(add_out)
                and inf_is_placeholder(_read_text_best_effort(inf_path))):
            logging.info(f"[REBIND] {dev_name}: a csomag ({inf_path}) szándékosan régi dátumú elnevező INF, a pnputil "
                         f"szerint a Windows a mostani drivert tartja - eltávolítás és újraindítás nincs.")
            return 'kept'
        cls = (dev_class or '').strip().upper()
        if cls in STORAGE_RISK_CLASSES or cls in FIRMWARE_RISK_CLASSES:
            logging.info(f"[REBIND] {dev_name} [{cls}]: tároló/firmware - eltávolítás KIHAGYVA "
                         f"(a csomópont eltűnése a futó rendszert vinné).")
            return 'failed'

        logging.warning(f"[REBIND] 2. lépés - a csomópont eltávolítása: {dev_name} [{pnp}]")
        self.emit('task_progress', {'task': task_id, 'log': f'   🔄 {dev_name}: eszköz eltávolítása, hogy a Windows újra felderítse...'})
        rem = self._run(['pnputil', '/remove-device', pnp], timeout=300, ok_codes=(0, 1, 3010))
        removed = getattr(rem, 'returncode', 1) in (0, 3010)
        if not removed:
            # A /remove-device csak Win10 1903-tól létezik; régebbin a letiltás/
            # engedélyezés páros a megfelelője.
            logging.info(f"[REBIND] A /remove-device nem elérhető (rc={getattr(rem, 'returncode', '?')}) "
                         f"- letiltás/engedélyezés jön.")
            # A verdikt a visszaolvasott állapot: a szkript 0-val végzett akkor is, ha a letiltás
            # meg sem történt, vagy az eszköz LETILTVA maradt (2026-12-28).
            ps = (f"$id='{_ps_quote(pnp)}'; "
                  "try { Disable-PnpDevice -InstanceId $id -Confirm:$false -EA Stop } catch { 'DVFAIL'; exit }; "
                  "Start-Sleep -Seconds 3; "
                  "foreach ($i in 1..2) { Enable-PnpDevice -InstanceId $id -Confirm:$false -EA SilentlyContinue; "
                  "Start-Sleep -Seconds 1; "
                  "$p = \"$((Get-PnpDevice -InstanceId $id -EA SilentlyContinue).Problem)\"; "
                  "if ($p -notmatch 'DISABLED|^22$') { 'DVOK'; exit } }; 'DVOFF'")
            r2 = self._run(["powershell", "-NoProfile", "-Command", ps], timeout=300)
            r2_out = getattr(r2, 'stdout', '') or ''
            removed = 'DVOK' in r2_out
            if 'DVOFF' in r2_out:
                logging.error(f"[REBIND] {dev_name} LETILTVA maradt [{pnp}].")
                self.emit('task_progress', {'task': task_id, 'log':
                          f'   ❌ {dev_name} LETILTVA maradt - engedélyezd az Eszközkezelőben (jobb klikk → Eszköz engedélyezése).'})
        if not verify:
            # KÖTEGELT MÓD: a felderítés + ellenőrzés a KÖR VÉGÉN, egyszer fut le mindenkire
            # (lásd `_rebind_sweep`). Itt csak annyit mondunk, hogy a csomópont eltűnt-e.
            return 'removed' if removed else 'failed'
        self._run(['pnputil', '/scan-devices'], timeout=300)
        time.sleep(REBIND_SETTLE_SECONDS)
        if self._device_on_vendor_driver(pnp):
            logging.warning(f"[REBIND] SIKER (újrafelderítéssel): {dev_name}")
            return 'fixed'
        if removed:
            # A csomópont eltűnt, de a futó rendszerben nem épült újra a kötés. Az
            # újraindítás ezt oldja meg - ekkor derül fel az eszköz nulláról.
            logging.warning(f"[REBIND] {dev_name}: eltávolítva, a kötés ÚJRAINDÍTÁS után épül fel.")
            return 'needs_reboot'
        logging.error(f"[REBIND] NEM SIKERÜLT és eltávolítani sem lehetett: {dev_name}")
        return 'failed'

    def _device_on_vendor_driver(self, pnp):
        """Gyári (nem Windows-alap) driveren fut-e most az eszköz?"""
        info = (self._get_installed_driver_info() or {}).get(pnp) or {}
        return bool(info) and not _is_inbox_driver(info)

    def _rebind_boot_chain_ids(self):
        """A rendszerlemezt hordozó eszközlánc PnP-azonosítói (nagybetűsen).

        Ugyanaz a felderítés, amit a törlési fázis is használ (`_collect_boot_path_protection`),
        csak itt nem az INF-ek, hanem maguk az ESZKÖZÖK kellenek: ezeknek a csomópontját
        nem szedjük ki. Az osztály-tiltás erre nem elég - a boot-lánc felső fele System
        osztályú (PCIe port, root complex, ACPI).

        Ha a felderítés nem sikerül, ÜRES helyett None-t adunk vissza, és a hívó ilyenkor
        fail-safe módon a tároló-osztályok mellett a busz-osztályokat is békén hagyja.
        Ugyanaz a logika, mint a törlésnél: egy nem bootoló gép visszafordíthatatlan."""
        try:
            _infs, chain, detected = _collect_boot_path_protection(self._run)
        except Exception as e:
            logging.warning(f"[REBIND] A boot-lánc felderítése hibára futott: {e}")
            return None
        if not detected:
            return None
        ids = {str(c.get('Id') or '').strip().upper() for c in (chain or []) if c.get('Id')}
        logging.info(f"[REBIND] A rendszerlemez eszközlánca ({len(ids)} eszköz) ki van zárva "
                     f"az újraenumerálásból: {sorted(ids)}")
        return ids

    def _rebind_candidates(self, devices, inst, boot_ids=None):
        """Mely eszközöket érdemes újra felderíttetni a Windowszal?

        MIÉRT NEM AZ INF-EKBŐL DOLGOZUNK (élő méréssel bizonyítva a T580 lemezén):
        az `extract_inf_hardware_ids` csak az ALÁHÚZÁST tartalmazó azonosítókat tartja meg,
        ezért a `synpd.inf`-ből kiolvasott 16 azonosító közt NINCS ott az `ACPI\\LEN009B` -
        vagyis a csomag-INF alapján épp azt a tapipadot NEM találtuk volna meg, ami miatt
        az egész funkció készült. Ugyanez a laza illesztés viszont a `hdbusext.inf`-et
        ráhúzta a HD Audio vezérlőre. Az INF-alapú párosítás tehát rossz alapon állt:
        egyszerre volt vak és túl bőkezű.
        [2026-09-26: a VAKSÁG fele JAVÍTVA - az `extract_inf_hardware_ids` azóta az ACPI rövid
        alakját (`ACPI\\LEN009B`, `ACPI\\AMDIF030`) is kiolvassa, élőben mérve az AMD GPIO
        csomagján (0 -> 2 azonosító). Az alábbi döntés (a Windows válasszon, ne mi) ettől
        változatlanul helyes; a `_staged_vendor_inf_for` szigorú párosítása viszont most már
        az ACPI-eszközökhöz is megtalálja a stage-elt gyári csomagot.]

        AMIT HELYETTE CSINÁLUNK - pontosan az, ami a lemez ki-be pakolásakor történik:
        nem mi választunk csomagot, hanem ELTÁVOLÍTJUK a csomópontot, és az újraindítás
        után a WINDOWS választ drivert nulláról, a saját rangsorolásával. Ez nem tud
        rosszabb állapotot előidézni: ha nincs jobb driver, ugyanazt az alapdrivert köti
        vissza, mint eddig.

        Kiket veszünk be: Windows-ALAPDRIVEREN futó, GYÁRTÓ-KÓDOS azonosítójú eszközök -
        osztálytól FÜGGETLENÜL (explicit user decision, 2026-08-25).
        Kiket nem: tároló/firmware osztály, a rendszerlemez eszközlánca, és a típuskódos
        azonosítójú eszközök. Az indoklás a REBIND_BLOCKED_CLASSES-nél.

        `boot_ids`: a boot-lánc eszköz-azonosítói; None = a felderítés nem sikerült,
        ilyenkor fail-safe módon a busz-osztályokat is kihagyjuk (egy nem bootoló gép
        visszafordíthatatlan, egy inbox driveren maradt PCIe port nem az)."""
        out = []
        dropped = {}
        for d in devices or []:
            info = inst.get((d.get('pnp_id') or '').upper())     # a kulcsok nagybetűsek
            if not info or not _is_inbox_driver(info):
                continue                      # gyári driveren fut - nincs dolgunk vele
            cls = (d.get('pclass') or '').strip().upper()
            if cls in REBIND_BLOCKED_CLASSES:
                dropped['tároló/firmware'] = dropped.get('tároló/firmware', 0) + 1
                continue
            if boot_ids is None and cls in REBIND_BOOT_FALLBACK_CLASSES:
                dropped['boot-lánc ismeretlen (fail-safe)'] = dropped.get('boot-lánc ismeretlen (fail-safe)', 0) + 1
                continue
            if boot_ids and (d.get('pnp_id') or '').strip().upper() in boot_ids:
                dropped['a rendszerlemez láncán van'] = dropped.get('a rendszerlemez láncán van', 0) + 1
                logging.info(f"[REBIND] Kihagyva (rendszerlemez lánca): {d.get('name')} [{cls}]")
                continue
            hwids = [h for h in (d.get('all_hwids') or []) if h and is_specific_hwid(h)]
            if not hwids:
                dropped['csak típuskódos azonosító'] = dropped.get('csak típuskódos azonosító', 0) + 1
                continue
            out.append((d, info))
        # Egy összegző sor - a terepi kérdés ("miért nem rúgta meg X-et?") csak ebből
        # válaszolható meg, viszont eszközönként naplózni már zajos lenne (lásd Rule 0).
        if dropped:
            logging.info("[REBIND] Alapdriveres eszközök kizárva az újraenumerálásból: "
                         + ", ".join(f"{k}={v}" for k, v in sorted(dropped.items())))
        return out

    def _rebind_pkg_ids(self, orig_inf):
        """(INF útvonala, a benne szereplő hardver-azonosítók) egy stage-elt csomaghoz.

        Futásonként cache-el (`_rebind_pkg_cache`), mert ugyanazt a néhány INF-et minden
        egyes eszköz-jelölt újra beolvastatná. A cache-t a kör indulása üríti, hogy egy
        közben települt csomag ne maradjon ki."""
        cache = getattr(self, '_rebind_pkg_cache', None)
        if cache is None:
            cache = self._rebind_pkg_cache = {}
        if orig_inf in cache:
            return cache[orig_inf]
        path = driverstore_package_inf(orig_inf)
        ids = []
        if path:
            try:
                ids = extract_inf_hardware_ids(_read_text_best_effort(path))
            except Exception as e:
                logging.debug(f"[REBIND] A(z) {orig_inf} INF nem olvasható: {e}")
                path = None
        cache[orig_inf] = (path, ids)
        return path, ids

    def _staged_vendor_inf_for(self, dev, third_party):
        """Van-e a DriverStore-ban olyan STAGE-ELT gyári csomag, ami EZT az eszközt állítja?

        SZIGORÚ EGYEZÉS, és ez nem óvatoskodás - terepen (T580, Build 273) a laza illesztés
        aktívan KÁRT OKOZOTT. A `_hwid_matches` token-részhalmaz szabálya általános
        eszközökre teljesen oda nem való csomagokat húzott rá:

            USB kompozit eszköz          -> intelgnssdriver.inf   (Intel GPS-driver)
            Intel USB 3.0 vezérlő        -> appleusbvhci.inf      (Apple USB)
            USB kompozit eszköz          -> rtlejf.inf            (Realtek kártyaolvasó)

        A gomb ezután `remove-device`-szal kiszedte ezeket az eszközöket (köztük a tapipad
        HID-gyerekeit), és nem tudta visszakötni őket - vagyis pont azt rontotta el, aminek
        a javítására való. Két szabály zárja ki ezt:

          1) MINDKÉT oldalnak KONKRÉT, gyártó-kódos azonosítónak kell lennie
             (`is_specific_hwid`). Egy `USB\\COMPOSITE`, `USB\\CLASS_03` vagy `*PNP0F13`
             típuskódra bármely gyártó csomagja "illeszkedne" - ezekre soha nem lépünk.
          2) PONTOS token-egyezés kell, nem részhalmaz: az INF-ben szereplő azonosító
             tokenkészletének AZONOSNAK kell lennie az eszközével, vagy az eszközének kell
             bővebbnek lennie ugyanazon a buszon úgy, hogy a gyártó+eszköz (VEN/DEV, VID/PID)
             tokenek mind egyeznek. Így a `SUBSYS` eltérés még belefér (ugyanaz a chip más
             gépgyártó gépében), egy másik gyártó csomagja viszont nem.
          3) A REVÍZIÓ NEM ÜTKÖZHET (`rev_conflict`, 2026-09-21, terepen mérve): ha az INF
             és az eszköz is közöl `REV_`-et, de más értékkel, az MÁS hardver-változat.
             A régi szöveg itt azt állította, hogy "a SUBSYS/REV eltérés még belefér" - a
             REV-re ez téves volt, és egy Realtek USB LAN-adapternél kárt is okozott.

        Visszatérés: (INF útvonala, eredeti INF-név) vagy (None, '').

        A csomagok INF-jeit CSOMAGONKÉNT EGYSZER olvassuk be (`_rebind_pkg_ids`): mióta a
        kör minden alapdriveres eszközre kiterjed, ez a metódus eszközönként fut le, és
        cache nélkül a beolvasás a jelöltek számával szorzódna (a dev gépen 62 jelölt x 19
        csomag = ~1200 fájlbeolvasás ugyanabból a néhány INF-ből)."""
        hwids = [h for h in (dev.get('all_hwids') or []) if h and is_specific_hwid(h)]
        if not hwids:
            return None, ''
        # AZ ESZKÖZ ISMERT REVÍZIÓI - a REV-ütközés kizárásához (lásd `rev_conflict`).
        # Az ÖSSZES azonosítóból gyűjtjük, mert a párosítás alább egy REV NÉLKÜLI
        # (kompatibilis) azonosítón is egyezhet, és pont ott csúszott be terepen egy
        # másik revízió INF-je.
        dev_revs = dev_rev_tokens(dev.get('all_hwids'))
        for pkg in third_party or []:
            orig = (pkg.get('original') or '').strip()
            if not orig:
                continue
            # KIEGÉSZÍTŐ (Extension) INF SOSEM LESZ AZ ESZKÖZ DRIVERE (2026-11-17, terepen
            # mérve, Dell OptiPlex 5050 + MSI MS-7B61): a Windows a fő driver MELLÉ tölti
            # be, tehát az eszköz a `hdaudbus.inf`/`input.inf`-en marad, bármennyiszer
            # derítjük fel. A `hdbusext.inf` (Intel HD Audio) és az `unifying_receiver.inf`
            # (Logitech) miatt a kör mindkét gépen eltávolította a HD Audio vezérlőt és a
            # USB beviteli eszközt, majd egy újraindítást kényszerített - eredmény nélkül
            # (a pnputil már előtte "up-to-date"-et írt rájuk).
            if (pkg.get('class') or '').strip().lower() == 'extension':
                continue
            path, ids = self._rebind_pkg_ids(orig)
            if not path:
                continue
            for inf_id in ids:
                if not is_specific_hwid(inf_id):
                    continue
                for hw in hwids:
                    if not _strict_hwid_match(inf_id, hw):
                        continue
                    # A REV-ütközést CSAK egy egyébként illeszkedő párra nézzük (és csak
                    # ilyenkor naplózzuk). 2026-09-27, terepen mérve: a pár ELŐTT futó
                    # ellenőrzés MINDEN idegen INF-azonosítóra (USB-egér vs. PCI-s Realtek
                    # NIC INF) írt egy DEBUG-sort - egyetlen záró körben 70 015 sort, 3 mp
                    # alatt, ami a teljes 15 MB-os naplót teleírta, és a lánc TELJES
                    # történetét kitolta a rotációból.
                    if rev_conflict(inf_id, dev_revs):
                        logging.debug(f"[REBIND] Kihagyva (MÁS hardver-revízió): {dev.get('name')} "
                                      f"{sorted(dev_revs)} <- {orig} [{inf_id}]")
                        break
                    logging.info(f"[REBIND] Egyezés: {dev.get('name')} [{hw}] <- {orig} [{inf_id}]")
                    return path, orig
        return None, ''

    # ------------------------------------------------------------------
    # A KÖR MAGJA - ezt hívja a KÉZI GOMB és az AUTOFIX ZÁRÓ KÖRE is
    # ------------------------------------------------------------------
    def _rebind_sweep(self, task_id):
        """Minden alapdriveres eszköz újra felderíttetése. Visszatérés: (fixed, failed, pending).

        Csak `task_progress`-t emittál - a `task_start`/`task_complete`/újraindítás a hívóé,
        mert a gomb és a lánc ezekben különbözik (a gomb saját taskként fut és a végén
        magától újraindít, a lánc az 'autofix' csatornán jelent és a saját ütemezett
        újraindítását használja). A DÖNTÉSI LOGIKA viszont közös - ha két példányban élne,
        a gomb és a lánc előbb-utóbb más eszközöket kötne újra, és a terepi jelentésből
        nem lehetne megmondani, melyik futott."""
        fixed, failed, pending = 0, [], []
        # Amiknek a csomópontját eltávolítottuk: a verdiktjük a kör VÉGÉN, egyetlen
        # kötegelt felderítéssel + lekérdezéssel dől el (lásd a ciklus utáni blokkot).
        removed_devs = []
        self._rebind_pkg_cache = {}           # friss kör = friss INF-olvasás
        self.emit('task_progress', {'task': task_id, 'log': 'Eszközök és telepített driverek felmérése...', 'indeterminate': True})
        # Egy elbukott lekérdezés nem "✅ nincs teendő" / "egyikhez sincs csomag" (3. elv):
        # kivétel - a kézi gomb task_error-t ad, a lánc záró köre "nem futott le"-t mond.
        pnp_data = query_pnp_devices(self._run)
        if pnp_data is None:
            raise Exception('a Windows eszközlistája nem kérdezhető le (WMI nem válaszolt)')
        devices = _filter_wu_scan_devices(pnp_data)
        inst = self._get_installed_driver_info() or {}
        why = []
        third_party = [d for d in (self._get_third_party_drivers(why) or []) if d.get('original')]
        if why and not third_party:
            raise Exception(f'a driver-lista nem kérdezhető le ({why[0]})')
        self.emit('task_progress', {'task': task_id, 'log': f'{len(devices)} eszköz, {len(third_party)} gyári driver-csomag a gépen.'})

        # A rendszerlemez eszközlánca osztálytól függetlenül kimarad (a lánc felső fele
        # System osztályú, oda az osztály-tiltás nem ér el).
        boot_ids = self._rebind_boot_chain_ids()
        candidates = self._rebind_candidates(devices, inst, boot_ids)
        logging.info(f"[REBIND] {len(candidates)} jelölt: Windows-alapdriveren fut, "
                     f"gyártó-kódos azonosítóval, nem tároló/firmware, nem a boot-láncon.")
        for d, info in candidates:
            logging.info(f"[REBIND]   jelölt: {d.get('name')} [{d.get('pclass')}] "
                         f"most: {info.get('inf')} ({info.get('provider')})")

        # A csomagot NEM mi választjuk ki (lásd _rebind_candidates indoklását): eltávolítjuk
        # a csomópontot, és a Windows dönt az újraindítás után. Ha van szigorúan az eszközhöz
        # köthető stage-elt gyári csomag, azt előbb megpróbáljuk telepíteni - hátha reboot
        # nélkül is megoldódik. De ez csak gyorsítás, nem feltétel.
        todo, with_pkg = [], 0
        for d, info in candidates:
            path, orig = self._staged_vendor_inf_for(d, third_party)
            if path:
                with_pkg += 1
            todo.append((d, info, path, orig or '(a Windows választ)'))
        # SZŰKÍTÉS: csak az az eszköz kerül sorra, amihez VAN gyári csomag a gépen.
        # A többinél a Windowsnak nincs miből jobbat választania, tehát garantáltan
        # ugyanazt az inbox drivert kötné vissza - idő és kockázat, nulla nyereséggel
        # (lásd REBIND_ONLY_WITH_PACKAGE indoklását a fájl tetején).
        if REBIND_ONLY_WITH_PACKAGE:
            skipped = [t for t in todo if not t[2]]
            todo = [t for t in todo if t[2]]
            if skipped:
                logging.info(f"[REBIND] {len(skipped)} eszköz kihagyva (nincs hozzá gyári csomag a "
                             f"gépen, az újraenumerálás ugyanazt az inbox drivert adná vissza): "
                             f"{[ (d.get('name') or d.get('pnp_id')) for d, _i, _p, _o in skipped ]}")
        if not todo:
            if REBIND_ONLY_WITH_PACKAGE and with_pkg == 0 and candidates:
                # FONTOS KÜLÖNBSÉG: nem az van, hogy minden rendben - hanem az, hogy
                # amihez csomag kellene, ahhoz nincs csomag a gépen. Ezt ki kell mondani,
                # különben a technikus "✅ nincs teendő"-nek olvasná.
                self.emit('task_progress', {'task': task_id, 'log': f'\nℹ️ {len(candidates)} eszköz fut Windows-alapdriveren, de egyikhez sincs gyári csomag a gépen - az újra-felderítés ugyanazt adná vissza, ezért kihagyjuk.'})
                # A korábbi sor tételes listát és gyári drivert ígért: a záró jelentés viszont ezeket (PS/2
                # billentyűzet, USB-elosztó, TPM) helyesen nem sorolja fel (2026-12-23, Lenovo 20Q1).
                self.emit('task_progress', {'task': task_id, 'log': '   Ez nem hiba: a legtöbb ilyen eszköznek (billentyűzet, USB-elosztó, busz) a Windows saját drivere a helyes.'
                                            + (' Amelyiknél gyári driver kellene, azt a záró jelentés név szerint kiírja.' if task_id == 'autofix' else '')})
                return 0, [], []
            self.emit('task_progress', {'task': task_id, 'log': '\n✅ Nincs olyan eszköz, ami Windows-alapdriveren futna és amit érdemes lenne újra felderíttetni.'})
            return 0, [], []

        # PONTOS SZÖVEG: a lista két külön dolgot tartalmaz, és a régi egymondatos
        # "N eszközhöz VAN gyári driver a gépen" MINDKETTŐRE ezt állította - akkor is, ha
        # egyetlen eszközhöz sem volt csomag. A technikus ebből azt olvasta ki, hogy N
        # drivert fog visszakapni, holott a többségnél a Windows ugyanazt az inbox drivert
        # köti majd vissza (ami nem hiba, csak nem javulás).
        # Szám után egyes szám (2026-09-27): a régi "1 eszközhöz ... futnak - ezeket"
        # nyelvtanilag hibás volt, és egyetlen eszköznél pont ez az alak jön ki.
        self.emit('task_progress', {'task': task_id, 'log': f'\n🔧 {len(todo)} eszköz a Windows alapdriverén fut, pedig VAN hozzá gyári csomag a gépen - újra felderíttetjük, hogy a gyári csomag rákössön:'})
        if REBIND_ONLY_WITH_PACKAGE and len(candidates) > len(todo):
            self.emit('task_progress', {'task': task_id, 'log': f'   • további {len(candidates) - len(todo)} db alapdriveres eszközhöz nincs csomag a gépen - azokat NEM bántjuk, mert a Windows úgyis ugyanazt adná vissza (a záró jelentés felsorolja őket).'})
        for i, (d, info, path, orig) in enumerate(todo, 1):
            if self._cancel_flag:
                break
            name = d.get('name') or d.get('pnp_id')
            self.emit('task_progress', {'task': task_id, 'log': f'\n({i}/{len(todo)}) {name}\n   most: {info.get("inf")} ({info.get("provider")}) → gyári: {orig}',
                                        'current': i, 'total': len(todo)})
            # KÖTEGELT ELLENŐRZÉS (verify=False). Az eltávolítás UTÁNI, eszközönkénti
            # `/scan-devices` + 5 mp várakozás + TELJES WMI-kiíratás mérhetően soha nem
            # talál semmit: terepen 26 eszközből 0 (2026-08-31, T14), korábban 8-ból 0
            # (Build 273, T580) - a kötés a futó rendszerben nem épül újra, csak az
            # újraindításnál. Eszközönként ~10 mp-be került, összesen 4-5 percbe.
            # A verdiktet ezért a kör VÉGÉN, egyetlen felderítéssel + egyetlen
            # lekérdezéssel hozzuk meg - a kimenet ugyanaz, a kerülő marad el.
            state = self._rebind_device(d.get('pnp_id'), path, name, d.get('pclass'),
                                        task_id, verify=False)
            if state == 'fixed':
                # Az ÚJRATELEPÍTÉSI ág sikere (ott a kötés menet közben is felépülhet, ezt
                # az ellenőrzést szándékosan meghagytuk) - itt már nem kell újra kérdezni.
                fixed += 1
                self.emit('task_progress', {'task': task_id, 'log': '   ✅ Sikerült - a gyári driver újratelepítéssel felkötött.'})
            elif state == 'kept':
                self.emit('task_progress', {'task': task_id, 'log': f'   ℹ️ Marad a Windows drivere ({info.get("inf")}): a gyári csomag dátuma szándékosan régi, a Windows a sajátját tartja jobbnak. Nincs teendő.'})
            elif state == 'removed':
                removed_devs.append((d, name))
                self.emit('task_progress', {'task': task_id, 'log': '   🔄 Eltávolítva - a Windows az ÚJRAINDÍTÁS után deríti fel újra (ez a lemez visszadugásának megfelelője).'})
            else:
                failed.append(name)
                self.emit('task_progress', {'task': task_id, 'log': '   ❌ Nem sikerült - az eszköz a Windows alapdriverén marad.'})

        # EGYETLEN záró felderítés + EGYETLEN állapot-lekérdezés az összes eltávolítottra.
        # Ritka, de nem lehetetlen, hogy a Windows menet közben mégis felköt egyet; ha igen,
        # itt kiderül, és nem a "vár az újraindításra" listán marad.
        if removed_devs:
            self._run(['pnputil', '/scan-devices'], timeout=300)
            time.sleep(REBIND_SETTLE_SECONDS)
            after_all = {}
            try:
                after_all = self._get_installed_driver_info() or {}
            except Exception as e:
                # Nem baj: ilyenkor mindenkit "újraindításra vár"-ként kezelünk, ami a
                # mért valóság (0/26, 0/8) - és az újraindítás úgyis jön.
                logging.warning(f"[REBIND] A záró állapot-lekérdezés nem sikerült: {e}")
            for d, name in removed_devs:
                info = after_all.get((d.get('pnp_id') or '').upper()) or {}     # a kulcsok nagybetűsek
                if info and not _is_inbox_driver(info):
                    fixed += 1
                    logging.warning(f"[REBIND] SIKER (újrafelderítéssel): {name} -> {info.get('inf')}")
                    self.emit('task_progress', {'task': task_id, 'log': f'   ✅ {name}: mégis felkötött a gyári driverre ({info.get("inf")}).'})
                else:
                    pending.append(name)
        logging.info(f"[REBIND] Kör vége: {fixed} azonnal visszakötve, {len(pending)} újraindításra vár, "
                     f"{len(failed)} sikertelen.")
        return fixed, failed, pending

    # ------------------------------------------------------------------
    # KÉZI GOMB
    # ------------------------------------------------------------------
    def rescan_and_rebind_drivers(self, auto_reboot=True):
        """KÉZI ÚJRASCANNELÉS: MINDEN Windows-alapdriveren futó eszközt újra felderíttetünk
        a Windowszal - kivéve a tárolót, a firmware-t és a rendszerlemez eszközláncát.

        Ez a gomb arra való, amit a technikus eddig az SSD ki-be pakolásával oldott meg.
        Ha van a gépen az eszközhöz illő gyári csomag, azzal jön vissza; ha nincs, ugyanazt
        az inbox drivert kapja (nem lesz rosszabb).

        `auto_reboot`: a kör végén magától újraindul-e a gép. Alapból IGEN, mert a kör a
        beviteli eszközöket (USB-vezérlő, hubok, HID) is érintheti, tehát utána kattintani
        már nem biztos, hogy lehet - a hozzájárulást a felület előre kéri."""
        logging.info(f"[API] rescan_and_rebind_drivers(auto_reboot={auto_reboot}) - kézi eszköz-újrakötés")
        if self.target_os_path:
            self.emit('toast', {'message': '❌ Offline módban nem elérhető!', 'type': 'error'})
            return

        def worker():
            task = 'rebind'
            self.emit('task_start', {'task': task, 'title': 'Eszközök újrakötése a gyári driverekre'})
            try:
                fixed, failed, pending = self._rebind_sweep(task)
                if not fixed and not failed and not pending:
                    if self._cancel_flag:
                        self.emit('task_complete', {'task': task, 'status': '❗ Megszakítva - egy eszközhöz sem nyúltunk'})
                        return
                    self.emit('task_progress', {'task': task, 'log': 'Ha valamelyik eszköz mégis rosszul működik, ahhoz a gépen NINCS gyári driver - a "Driver Keresés és Telepítés" menüben kereshetsz hozzá.'})
                    self.emit('task_complete', {'task': task, 'status': '✅ Nincs javítanivaló'})
                    return

                self.emit('task_progress', {'task': task, 'log': f'\n📊 Kész: {fixed} eszköz azonnal visszakötve.'})
                if failed:
                    self.emit('task_progress', {'task': task, 'log': f'⚠️ {len(failed)} eszközt nem sikerült: {", ".join(failed[:6])}'})
                    self.emit('task_progress', {'task': task, 'log': '👉 Ezek a Windows alapdriverén maradnak, működnek tovább. Ha valamelyik rosszul megy, keress hozzá drivert a "Driver Keresés és Telepítés" menüben.'})
                if pending:
                    # EZT KI KELL MONDANI ÉS FEL KELL AJÁNLANI: a csomópontok már NINCSENEK
                    # meg, tehát ezek az eszközök AZ ÚJRAINDÍTÁSIG nem működnek. Enélkül a
                    # technikus egy elrontott gépet venne át - pontosan az a hiba, ami a
                    # Build 273-as futásban megtörtént.
                    self.emit('task_progress', {'task': task, 'log': f'\n🔄 {len(pending)} eszköz ÚJRAINDÍTÁST igényel: {", ".join(pending[:6])}'})
                    self.emit('task_progress', {'task': task, 'log': '❗ FONTOS: ezek az eszközök az újraindításig NEM működnek - a Windows ekkor deríti fel őket újra, és ekkor kapják meg a gyári drivert. Pontosan ez történik akkor is, amikor kihúzod és visszadugod a lemezt.'})
                parts = [f'{n} {k}' for n, k in ((fixed, 'azonnal javítva'), (len(pending), 'újraindítás után kész'),
                                                 (len(failed), 'nem sikerült')) if n]
                head = ('❗ Megszakítva' if self._cancel_flag else '❌ Nem sikerült' if not fixed and not pending
                        else '⚠️ Részben kész' if failed else '✅ Kész')
                # A VISSZASZÁMLÁLÁS A LEZÁRÁS ELŐTT fut (2026-12-28): a `task_complete` után a
                # felületen nincs Mégse gomb, tehát az újraindítást nem lehetett megállítani, és a
                # „lista elavult” ellenőrzés a leállás közben indított volna egy DISM-et.
                reboot = bool(pending) and auto_reboot and self._rebind_countdown(task)
                if pending and not reboot:
                    head = '❗ ÚJRAINDÍTÁS KELL'
                self.emit('task_complete', {'task': task, 'status': f"{head}: {', '.join(parts)}"
                                            + (' - a gép most újraindul' if reboot else ''),
                                            'success': fixed, 'fail': len(failed),
                                            'need_reboot': bool(pending), 'reboot': reboot})
                if reboot:
                    self._rebind_reboot(task)
                elif pending and not auto_reboot:
                    self.emit('ask_reboot', None)
            except Exception as e:
                logging.error(f"[REBIND] Hiba a kézi újrakötésben: {e}", exc_info=True)
                self.emit('task_error', {'task': task, 'error': str(e)})

        self._safe_thread('rebind', worker)

    def _rebind_countdown(self, task):
        """A sweep utáni újraindítás visszaszámlálása. Igaz = mehet, hamis = megszakították.

        MIÉRT NEM ELÉG ITT A "Szeretnéd újraindítani?" KÉRDÉS (2026-08-25): amióta a kör
        minden alapdriveres eszközre kiterjed, a jelöltek közt ott van az USB-állomásvezérlő
        és a gyökérhubok is - azok csomópontja nélkül pedig A BILLENTYŰZET ÉS AZ EGÉR IS
        HALOTT az újraindításig. A régi folyamat pont ekkor kérdezett rá egy gombos ablakkal,
        amire a technikus már nem tudott volna kattintani. A hozzájárulást ezért a felület
        ELŐRE kéri (lásd ui.html: rebindDrivers), itt már csak visszaszámolunk és megyünk.
        Interaktív módban (auto_reboot=False) a hívó a régi kérdést teszi fel."""
        logging.warning("[REBIND] Automatikus újraindítás: a kör beviteli eszközöket is "
                        "érinthetett, kézi megerősítésre nem lehet számítani.")
        self.emit('task_progress', {'task': task, 'log': f'\n🔄 A gép {REBIND_REBOOT_GRACE_SECONDS} másodperc múlva ÚJRAINDUL, hogy a Windows felderítse az eszközöket.'})
        for left in range(REBIND_REBOOT_GRACE_SECONDS, 0, -1):
            if self._cancel_flag:
                self.emit('task_progress', {'task': task, 'log': '⏹️ Megszakítva - az újraindítás elmarad. FONTOS: az érintett eszközök addig NEM működnek, amíg kézzel újra nem indítod a gépet!'})
                logging.warning("[REBIND] Az automatikus újraindítást a felhasználó megszakította.")
                return False
            if left % 5 == 0 or left <= 3:
                self.emit('task_progress', {'task': task, 'log': f'   {left}...'})
            try:
                time.sleep(1)
            except KeyboardInterrupt:        # CLI: a Ctrl+C is Mégse, és a figyelmeztetés kell
                self._cancel_flag = True
        return True

    def _rebind_reboot(self, task):
        logging.warning("[REBIND] Újraindítás: shutdown /r /t 0 /f")
        res = self._run(['shutdown', '/r', '/t', '0', '/f'], ok_codes=(0, 1115, 1190))
        if getattr(res, 'returncode', 0) not in (0, 1115, 1190):
            # Az eszközök az újraindításig nem működnek - ezt nem szabad elhallgatni.
            logging.error(f"[REBIND] A gép NEM indult újra (shutdown kód: {res.returncode}).")
            self.emit('task_progress', {'task': task, 'log':
                      f'❌ A gép NEM indult újra (kód: {res.returncode}). Indítsd újra KÉZZEL, addig az eltávolított eszközök nem működnek!'})
            self.emit('toast', {'type': 'error', 'message':
                      '❌ Az automatikus újraindítás nem sikerült - indítsd újra a gépet kézzel!'})
