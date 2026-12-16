# Terepi bizonyítékok — Több területet érintő terepi javítási körök

> A CLAUDE.md 2026-10-11 előtti teljes szövegéből **szó szerint áthelyezve**, eredeti sorrendben. A tömör, érvényes szabályok a CLAUDE.md-ben vannak; ha a kettő eltér, a CLAUDE.md a mérvadó, és ezt a fájlt is javítani kell. A szövegben lévő `(#…)` hivatkozások a régi egyfájlos szerkezetre mutatnak: a cél-szekciót `grep`-pel keresd a `docs/terep/` mappában.

### NYOLC JAVÍTÁS EGY 0 HIBÁS LÁNCBÓL — a DÁTUM egy éve elveszett minden magyar gépen (2026-09-21, Build 326, Dell Latitude 5480)

**A lánc kifogástalan volt**, és ezt előre ki kell mondani: 14:21 → 14:47, **8 láb, 32 driver, 0 ERROR, 0 kivétel, 0 időtúllépés**, a végén 0 hibakódos eszköz, `A FOLYAMAT SIKERESEN BEFEJEZŐDÖTT`. A 71 WARNING nagy része a `[DUPDRV]` szándékos, nevesítő naplózása. **Nyolc javítás mégis kijött belőle, és az egyik egy éve némán élt.**

> **A VIZSGÁLAT MENETE, MERT A MÁSODIK KÖR HOZTA A LEGÉRTÉKESEBB LELETET.** Az első átfutás a `WARNING`/`ERROR` sorokat és a képernyőre kiírt üzeneteket nézte — abból jött 1–6. A 7–8. pont viszont csak akkor derült ki, amikor **a lánc DÖNTÉSI sorait** is végigolvastam (`[REBIND]`, `[CATALOG] Döntés:`, `[AUTOFIX-*]`), és **összevetettem őket egymással**: a REV-hiba egyetlen `Egyezés:` sor és egy `[GENERIC] … nem valódi csere` sor EGYÜTT olvasásából látszott, egyik önmagában nem WARNING. Egy naplót tehát nem elég a hibaszintű sorok szerint átnézni — a szomszédos, INFO-szintű döntéseket is egymáshoz kell mérni.

#### 1. A DISM DÁTUMA MINDEN MAGYAR GÉPEN ELVESZETT — a `/English` csak a KULCSSZAVAKAT angolosítja

Ez a legsúlyosabb lelet, és egyetlen naplósor adta meg:

```
Published Name : oem0.inf
Date : 2006. 06. 21.          <- MAGYAR formátum, az ANGOL kulcsszó mellett
Version : 10.0.19041.1806
```

A `_dism_date_to_iso` docstringje kimondta a téves feltevést: *„A `/English` kimenet mindig M/D/YYYY alakú — **a lokalizált formátumokra nem számítunk**, mert minden hívás /English-sel megy"*. **Ez megdőlt.** A DISM a dátumot a **rendszer rövid-dátum mintájával** formázza; élőben mérve ezen a gépen `(Get-Culture)` = `hu-HU`, `ShortDatePattern` = **`yyyy. MM. dd.`**. A régi regex (`\d{1,2}[/.-]\d{1,2}[/.-]\d{4}`) erre nem illeszkedett.

**A KÖVETKEZMÉNY:** a `date` mező **minden magyar Windowson üres volt**, tehát a duplikátum-takarítás *„dátum elsődleges, verzió csak holtversenynél"* szabálya — amit a projekt 2026-07-27 óta az egységes kiadás-rendezésének nevez — **a bolt összes gépén némán verzió-alapú maradt**. Pontosan az a hibaosztály, ami miatt az a szabály született: egy gyártói verziósémaváltásnál a verzió-rendezés a **frissebb** csomagot jelöli meg törölhetőnek. A naplóban ez így látszott (a `[?]` a hiányzó dátum):

```
[DUPDRV] TÖRLENDŐ: oem47.inf (apvhid.inf) Alps v10.0.0.123 [?] - MEGMARAD helyette: oem15.inf v10.0.0.126 [?]
```

**MIÉRT ÉLT EGY ÉVIG: semmi nem jelezte.** A hiányzó dátum csendben a verzió-tagra esett vissza. Ezért a `parse_dism_driver_list` most **egy összegző WARNING-ot** ír (nem csomagonként — hot loop), és megnevezi az értelmezhetetlen nyers alakokat. Ez az a sor, ami ezt egy pillantással megadta volna.

**A PARSER KÉT ALAKOT KEZEL, és a második kétértelmű:** négyjegyű év **elöl** (`2006. 06. 21.`, ISO, `yyyy/MM/dd`) → egyértelmű; év **hátul** (`6/21/2006`, `21.06.2006`) → a hónap/nap sorrend nem olvasható ki, ezért ahol lehet, a számok döntenek (ami >12, az csak nap), a maradékra a szeparátor szokása (`/` → amerikai M/D, `.`/`-` → európai D/M). **A kétértelműség ára nem romló**: a heurisztika determinisztikus, tehát egy csoport minden csomagját ugyanúgy értelmezi, és érvénytelen értékre (`hónap>12`) üres stringet ad — egy rossz dátum rosszabb, mint a hiányzó, mert azt a verzió pótolja. Offline tesztelve **18 alakra** + végponttól végpontig a terepi DISM-blokkal + egy **regresszió-tesztre**: verziósémaváltásnál (`30.0.101.1` [2024] vs `1.0.0.9` [2026]) most a frissebb **dátumú** marad meg.

#### 2. AZ AUTO-UPDATER API-ÁGA FRISS WINDOWSON MINDIG ELBUKOTT

```
[UPDATE] A Releases API nem elérhető (<urlopen error [SSL: CERTIFICATE_VERIFY_FAILED]
         certificate verify failed: unable to get local issuer certificate>) - a raw útra váltunk.
[UPDATE] Update ellenőrzése erről a címről: https://raw.githubusercontent.com/... -> 326   <- EZ SIKERÜLT
```

A 2026-09-17-i `_latest_release()` **csupasz `urllib`** volt — miközben ez a fájl kimondja: *„Minden letöltés a közös letöltőn megy, az auto-updater is… a `fetch_text_with_cert_fallback` az egyetlen helyes út."* A raw ág már akkor is a fallbackre esett, az új API-ág kimaradt.

**Ez nem szélső eset, hanem a TIPIKUS eset:** a CLAUDE.md-ben dokumentált gyök-tanúsítvány-hiány szerint egy frissen telepített Windows tárolójából épp a `github.com`/`api.github.com` lánca (Sectigo/USERTrust) hiányzik, a raw-é (DigiCert) nem — a napló ezt ugyanabban a futásban bizonyítja. Vagyis a 09-17-i *„az API azonnal friss, a raw CDN 5 percig régi"* nyereség **pont azokon a gépeken veszett el, amiken a program dolgozik**.

**Mérve a javítás után** (élő hálózat): a közös letöltő **kiszolgálja** az API-t (89 KB, 26 kiadás, `build-326` elöl — tehát a `User-Agent` sem gond, az `Invoke-WebRequest` ad ilyet), és **szimulált** friss-Windows TLS-hibán a fallback is `build=326`-ot ad.

#### 3. A NYOMTATÓ-JEL NÉMA VOLT A LÁNCBAN — a hívó nem adta át a párosítást

```
[USAGE] A spoolerben van nyomtató-driver, de a hívó nem adott published->original
        párosítást - a nyomtató-jel ebben a körben nem tud megszólalni.        (2×)
```

A 2026-09-18-i nyomtató-jel (a spooler az **eredeti** INF-nevet ismeri, nem az `oemNN.inf`-et) az AutoFix két hívóhelyén nem kapott `packages` listát, tehát a nyomtató-csomagok **„nem használt"-nak látszottak** — épp az a hiba, amit a felhasználó 2026-09-18-án bejelentett, csak a lánc oldalán. A javítás ingyen volt: **mindkét hívónál a csomaglista már be volt töltve** két sorral feljebb.

#### 4. A KÉPERNYŐ 17%-A ISMÉTLŐDŐ „NINCS TEENDŐ" ZAJ VOLT — mérve, nem becsülve

| sor | db | a 538 képernyő-sorból |
|---|---|---|
| `🚫 <eszköz>: a katalógus egyik jelöltje sem támogatja…` | **70** | 13% |
| `🛡️ N tároló/firmware-eszköz kihagyva…` | **22** | 4% |

Mindkettő **lábanként, körönként újra** ment ki, és mindkettő azt mondja, hogy **nincs mit tenni**. A `🚫` egyetlen chipset-eszközre 8-szor, a 2–5. lábon már a `catalog_hwids.json` gyorsítótárból, tehát **új információ nélkül**. A `🛡️`-t a felhasználó a **kézi szkenből** már 2026-09-03-án kivetette (*„senkit se érdekel minek van ott"*), az AutoFix köreiből nem — ugyanaz az „egy döntés, több szöveg" hiba. **Mindkettő a naplóba került**; ami megmarad a képernyőn: a záró jelentés egyszeri, **nevesített** sorai (`🛡️ 4 eszköz … : <nevek>`, `🏭 8 eszköz Windows-alapdriveren maradt`), mert ott a technikus a lánc végén áll.

#### 5. A „gyártói kártyák" SZÖVEG HARMADIK ÉS NEGYEDIK PÉLDÁNYA

```
👉 Ezekhez sem a WU, sem a katalógus nem adott gyári csomagot… (lásd a "Driver Keresés
   és Telepítés" menü gyártói kártyáit).
```

A gyártói link-kártyák **2026-09-02-án (videokártya) és 09-18-án (gép/alaplap) TELJESEN kikerültek** a programból, tehát a szöveg egy nem létező felületi elemhez küldött. Ez ugyanannak a hibaosztálynak a harmadik és negyedik előfordulása (az első kettő a megszüntetett tároló/firmware-jelölőnégyzetre küldő szövegek voltak). **Ökölszabály, immár harmadszor bizonyítva: ha egy döntés megszüntet egy felületi elemet, `grep`-elj rá a TELJES szövegkészletben — egy elemhez több szöveg tartozik.**

#### 6. A HIBAÜZENET A pnputil FEJLÉCE VOLT, NEM A HIBA

```
❌ oem41.inf (iigd_ext.inf Intel Corporation v30.0.101.1069) törlése sikertelen:
   Microsoft PnP Utility
```

A `Microsoft PnP Utility` a pnputil **fejléce**; a valódi ok a következő bekezdésben állt (`Failed to delete driver package: One or more devices are presently installed using the specified INF`, rc=`0xE000023D`). A nyers `stdout[:120]` tehát semmit nem mondott. Új közös segéd: `drivers_core.delete_failure_text` — sorrendben (1) az in-use eset **saját, magyar** szövege, (2) a pnputil `Failed to …` sora, (3) az első nem-fejléc sor. **És ugyanitt derült ki egy önmagával ellentmondó összegzés**: az in-use kimenetel a `fail` számlálóba esett, vagyis a záró sor *„1 sikertelen"*-t írt, miközben a tétel sora azt, hogy *„ez normális"*. Az in-use mostantól a `skipped`-be megy: **ok = törölve, skipped = használatban van, fail = VALÓDI hiba**.

#### 7. A REVÍZIÓ „eltérhet" FELTEVÉS TÉVES VOLT — egy másik hardver-változat INF-jét kötöttük vissza

Ez a napló legfinomabb lelete, és **mérhető kárt okozott**. A rebind kör naplósora:

```
[REBIND] Egyezés: Realtek USB GbE Family Controller [USB\VID_0BDA&PID_8153]
                  <- rtump64arm64sta.inf [USB\VID_0BDA&PID_8153&REV_32FD]
[REBIND] - újratelepítés: ... FileRepository\rtump64arm64sta.inf_amd64_95a87af0abe9c628\...
[GENERIC] Realtek USB GbE Family Controller: a gyári csomag felment, de az eszköz
          a Windows driverén maradt (rtux64w10.inf) - nem valódi csere.
```

Az eszköz valódi azonosítója viszont **`USB\VID_0BDA&PID_8153&REV_31FD`** (a WU-sorból: `usb\vid_0bda&pid_8153&rev_31fd`), az INF-é **`REV_32FD`** — **két külön hardver-revízió**. A `_staged_vendor_inf_for` docstringje kimondta a feltevést: *„Így a `SUBSYS`/`REV` eltérés még belefér"*. A SUBSYS-ra ez **igaz** (ugyanaz a chip más gépgyártó gépében — ezen áll az R9-200 eset), a **REV-re nem**: az az eszköz hardver-változata, amihez a gyártó külön INF-szekciót ír.

**MIÉRT CSÚSZOTT ÁT A SZIGORÚ PÁROSÍTÓN:** a `_strict_hwid_match` **egy** INF-azonosítót **egy** eszköz-azonosítóval hasonlít, és az eszköznek van egy REV **nélküli**, kompatibilis azonosítója is (`USB\VID_0BDA&PID_8153`). Arra halmazként `{VID,PID} ⊆ {VID,PID,REV_32FD}`, tehát részhalmaz-egyezés. A revízió-ellentmondás csak akkor látszik, ha az eszköz **összes** azonosítóját együtt nézzük — ezért a új `rev_conflict` az `all_hwids`-ból gyűjtött REV-halmazzal dolgozik, nem a párral.

**A KÁR, tételesen:** a kör eltávolította egy működő eszköz csomópontját, újratelepítette a **rossz revíziójú** INF-et, a Windows (helyesen) nem kötötte rá, az eszköz a Windows `rtux64w10.inf`-jén maradt — és mindez **egy fölösleges újraindításba** került. A naplóban emellett egy valótlan `Egyezés:` sor áll, ami egy jövőbeli vizsgálatot is félrevezetne.

**A SZABÁLY SZÁNDÉKOSAN SZŰK:** csak akkor ellentmondás, ha **mindkét** oldal közöl revíziót, és **nincs közös**. Ha az INF általánosabb (nincs REV-je), az a legitim részhalmaz-eset — és ez a leggyakoribb alak, tehát a szűkítés nem veszít el valódi egyezést. Regresszió-tesztelve mind a négy dokumentált terepi esetre (R9 200 `ven+dev+rev`, amdafd `ven+cc`, USB kompozit `&MI_00`, ACPI pontos egyezés) + a COL-láncra: **9/9 + 4/4 állítás**, egyik sem változott.

> **⚠️ A 7. PONT JAVÍTÁSA 6 BUILDEN ÁT ELÁRASZTOTTA A NAPLÓT — SAJÁT HIBA (felfedezve 2026-09-27, az első teljes lánc az új kóddal).** A `rev_conflict` ellenőrzést a `_staged_vendor_inf_for` a párosítás ELŐTT futtatta, és **minden** olyan INF-azonosítóra DEBUG-sort írt, aminek más a revíziója, mint az eszközé — akkor is, ha a kettőnek semmi köze egymáshoz (napló: `USB Input Device ['REV_0111'] <- rt640x64.inf [PCI\VEN_10EC&DEV_8225…]`, egy USB-egér vs. egy PCI-s hálókártya INF-je). **Mérve:** a lánc záró újrakötés-köre **3 másodperc alatt 70 015 sort** írt, a 15 MB-os napló (5 MB × 3 fájl) teljesen megtelt, és a **lánc TELJES története kiesett a rotációból** — a naplóban 256 értelmes sor maradt, csak a záró jelentés. A feltöltött Drive-napló is ez az elárasztott fájl. A fejlesztői gép ~730 csomagos DriverStore-ján a régi kód egyetlen körben **945 568** ilyen sort ír, az új **3**-at. **Javítás:** a REV-ütközést csak egy EGYÉBKÉNT ILLESZKEDŐ párra nézzük (és csak akkor naplózzuk); a döntés semmit nem változott (élőben összevetve 133 eszközön: egyetlen eltérő döntés sincs, ami ebből a módosításból jönne). **Mit rontottam el:** az új ellenőrzést egy dupla ciklus BELSŐ ágába tettem, és nem mértem, hányszor fut. **Az ellenőrzés, ami megfogta volna:** egy új naplósor hurokban → egy élő futás, és a sorok MEGSZÁMLÁLÁSA (`grep -c`) — ez a fájl Rule 0-ja szó szerint ezt tiltja („hot loops must NOT log per iteration"), és a szabály már benne volt.

**EGY GYANÚ, AMIT A MÉRÉS ELVETETT:** az INF neve `rtump64**arm64**sta.inf`, ami első pillantásra rossz architektúrának látszik egy x64 gépen. A DriverStore mappaneve viszont **`_amd64_`** — vagyis a Windows amd64-ként stage-elte, tehát az INF tartalmaz amd64 szekciót. **Az INF NEVÉBŐL nem szabad architektúrára következtetni**; a Windows saját verdiktje (a mappanév) a bizonyíték. A valódi ok a revízió volt, nem az architektúra.

#### 8. A „nem létező jelölőnégyzet" HATODIK példánya — ezúttal a NAPLÓBAN

```
[AUTOFIX-CAT] 3 tároló-eszköz kihagyva a katalógus-zárókörből (a fix indításakor nem volt engedélyezve)
```

A 2026-09-07-i kör a **képernyő-szövegeket** javította, a `wu_core.filter_autofix_risky_devices` **naplósorát** nem — a docstringjével és az `allow_*` ág *„A felhasználó ENGEDÉLYEZTE"* WARNING-jával együtt. Ez a sor most annál is fontosabb, mert a 4. pont óta ez a **napló egyetlen** forrása erről a döntésről. Az `allow_*` ág szövege külön is téves volt: oda ma **csak hívási hibával** lehet eljutni (a felületen nincs kapcsoló, a hívók közös kapuja `False`-ot ad), tehát a *„felhasználó engedélyezte"* megfogalmazás épp a hívási hibát fedte volna el — most `FIGYELEM … ez hívási hiba`. Ugyanebben a körben **három elavult komment** is javítva (`wu_core` ×2, `hwscan` ×1), amik még *„a felhasználó jelölőnégyzettel engedélyezheti"*-ként írták le a 2026-09-02 óta rögzített szabályt.

#### AMIT A VIZSGÁLAT KIZÁRT — két lelet, ami IGAZAT mondott

Mindkettőnél kézenfekvő volt a „javítás", és mindkettő téves lett volna:

- **`[PREVIEW] Van Wi-Fi kártya, de EGYETLEN third-party csomag sem illeszkedik rá (védett INF-ek: ['netwtw06.inf'])`** — önmagával ellentmondónak *látszik* (a védett lista nem üres). Valójában a `netwtw06.inf` a **Win10 inbox** Wi-Fi drivere az Intel 8265-höz, tehát tényleg nincs rá third-party csomag; a lánc végén a DUPDRV egy **új, third-party** `netwtw`-t takarított, ami ezt megerősíti.
- **`Microsoft Usbccid intelligenskártya-olvasó (WUDF)` KÉTSZER a health reportban** — a Dell ControlVault (`USB\VID_0A5C&PID_5834`) kompozit eszköz **négy interfésszel** (`MI_00`…`MI_03`), amiből kettő azonos nevű kártyaolvasó. **Két külön eszköz**, a felsorolás helyes.

Ugyanez a szabály, amit a színprofil-visszavonás és a T580-tapipad óta a fájl őriz: **külön kell választani, amit a kód bizonyíthatóan tesz, attól, amit egy tünet sugall.**

### KILENC JAVÍTÁS HÁROM TEREPI NAPLÓBÓL (2026-09-07, Build 301/302 — Lenovo 20LAS25J00, Dell Latitude 5520, ASRock B450M-HDV)

Mindhárom lánc **végigment** (16 / 34 / 16 driver, `A FOLYAMAT SIKERESEN BEFEJEZŐDÖTT`), a naplókban mégis 3 ERROR és 102 WARNING volt. A felhasználó kérésére mind a kilenc lelet javítva. **A közös tanulság: a program szinte mindent JÓL csinált, de több helyen ROSSZ OKOT mondott** — és ez a projektben ugyanolyan súlyos hiba, mint a rossz működés, mert a rossz ok rossz nyomra viszi a következő vizsgálatot.

**1. A záró jelentés NEM LÉTEZŐ jelölőnégyzetre küldött** (`app/gui/autofix.py`, mind a 3 naplóban). A szöveg: *„Ha mégis kellenek, indítsd újra a fixet a megfelelő jelölőnégyzettel."* — csakhogy a tároló/firmware kapcsolók **2026-09-02 óta nem léteznek**. Ez ugyanannak a szövegnek a MÁSODIK példánya volt: a kézi szken `hw-risk-note`-jánál már javítottuk, itt kimaradt. Az új szöveg kimondja, hogy ez a program rögzített szabálya, és a valódi teendőt adja (gyártói oldal, kézzel). **Tanulság: ha egy döntés megszünteti egy felületi elem létezését, `grep`-elj rá a TELJES szövegkészletben — egy elem, több szöveg.**

**2. `⚡ Energiaséma: "KiegyensŁlyozott"` — mojibake a záró jelentésben** (`app/powerplan_core.py`; 2 naplóban, mindkettőnél magyar sémanévvel — a harmadikban angol volt, ezért nem tűnt fel korábban). A `powercfg` **natív exe**, tehát a konzol OEM kódlapján ír (magyar Windowson cp852), a `_run` viszont utf-8-cal dekódol; a `ps_force_utf8` itt szándékosan nem segít, mert az CSAK a PowerShell `-Command` hívásokra vonatkozik. Megoldás: a szöveget visszaadó `powercfg` hívások a Python **`'oem'` kodekjével** futnak (`_run_powercfg_text`), ami pontosan a konzol aktuális kódlapját használja, tehát gépfüggetlen. Élőben mérve: nyers bájt `Teljes\xa1tm\x82nycentrikus` → `'Teljesítménycentrikus'`. A GUID ASCII, azt semmi nem rontotta el — **csak a NÉV volt hibás, a működés végig helyes**. Ha a `run_fn` nem fogad `encoding`-ot (teszt-csonk), a hívás visszaesik a sima útra: a név mojibake marad, de semmi nem törik el.

**3. A DISM „foglalt" hibáját PARZOLÁSI hibaként jelentette** (`app/drivers_core.py`, Lenovo, 2×). A DISM világosan megmondta: `The specified image is currently being serviced by another DISM operation` — a program viszont ezt írta: *„/English hiányzik vagy változott a formátum?"*, és a felület **`0 driver`**-t mutatott. Három javítás: `dism_failure_reason` felismeri az ismert DISM-hibákat (foglalt / nem admin / futó Windowsra mutató `/Image` / rossz útvonal), a foglaltságot `_run_dism_list` **kivárja** (3×4 mp — egy másik DISM tipikusan másodpercek alatt végez, és gyakran a saját másik szálunk az), és ha a lista így is üres marad, a felület **kimondja az okot** (`problems` lista → `drivers_loaded.error`). **Tanulság: az üres eredmény és a sikertelen lekérdezés két különböző dolog, és a felületen sem szabad egyformán kinéznie.**

**4. A watchdog kilőtte az ÉPP FUTÓ Intel Display driver telepítését** (`app/wu_core.py`, Dell). `10:55:18 [TELEPITES] Intel Display (32.0.101.7088)` → `11:25:18 [ERROR] 1800s óta nincs kimenet` → taskkill. A kör 22. és 23. csomagja kimaradt, +30 perc veszteség — és a **következő** körben ugyanaz a csomag **68 másodperc alatt** felment. A némaság ugyanis nem hiba jele: a WU-script a csomagok KÖZÖTT ír sort, telepítés közben nem. A javítás ugyanaz a *stillness clock* elv, ami a stressz-automatizálásban már bevált: a kilövés előtt megnézzük a Windows **saját** driver-naplóját (`setupapi.dev.log` mérete+mtime, `setupapi_progress_signature`), és amíg az változik, a telepítés HALAD → várunk tovább. Védőháló: `WU_HANG_HARD_TIMEOUT` = 90 perc, azon túl akkor is ölünk. **A `progress_probe` alapértelmezése maga a jel-függvény, nem `None`** — így mind a három fogyasztó automatikusan megkapja, és nem fordulhat elő, hogy egy hívási hely lemarad róla. A hosszabbítás nem néma: `on_notice`-on át kiírjuk, hogy a program vár, nem fagyott le.

**5. Öt letöltési próbálkozás 52 MÁSODPERC alatt elégett** (`app/gui/hwscan.py`, Lenovo, 236 MB-os csomag). A hálózat-jóváírás mechanizmusa működött, csak a **leggyakoribb tünetet nem ismerte fel**: a `net_err` mintái közül (`getaddrinfo`, `connection`, …) egyik sem szerepel a saját `csonka letöltés: X/Y byte jött le` üzenetünkben, tehát minden fél letöltés **elégetett** egy próbálkozást. A napló ritmusa ezt mutatta: csonka (nincs jóváírás) → getaddrinfo (jóváírás) → csonka → getaddrinfo → csonka → vége. Két javítás: a csonka letöltés is hálózati hibának számít, ÉS a jóváírás már nem csak a teljesen halott hálózatra jár — mert csonka letöltésnél a `_check_internet` jellemzően SIKERÜL (a vonal „él", csak instabil), tehát épp a valódi eset maradt ki. Instabil vonalnál `CATALOG_DL_UNSTABLE_WAIT` = 20 mp szünet a régi 3 helyett.

**6. A nyomtató-csomagok törlése elbukott, PEDIG a technikus kifejezetten kérte** (`app/drivers_core.py` + `app/gui/autofix.py`, Lenovo 4 db, ASRock 1 db). A naplóban `09:44:45`-kor kikapcsolta a nyomtató-védelmet, tehát törölni akarta őket. A pnputil kimenete két sorban mondja meg, mi történt: `Driver package uninstalled.` + `Failed to delete driver package: Legalább egy olyan eszköz van telepítve jelenleg, amely a megadott INF fájlt használja.` (`0xE000023D`) — vagyis a **`/uninstall` LEFUTOTT**, csak a csomag maradt, mert a nyomtatósort a **Spooler** tartja életben. Megoldás a temp-takarítás bevált mintája szerint: `delete_blocked_in_use` felismeri az esetet, a csomagok egy **második körbe** kerülnek, a Spoolert **egyszer** állítjuk le az egész kötegre, és a visszaindítás **`finally`-ben** van. **Egy Spooler nélkül visszaadott gép nem tud nyomtatni — az sokkal rosszabb, mint egy megmaradt driver-csomag** —, ezért a sikertelen visszaindítást a képernyőn is kimondjuk, a kézi paranccsal együtt. Ez NEM új szűrő a törlésben (amit a CLAUDE.md tilt), hanem épp fordítva: segít törölni azt, amit eddig nem sikerült.

**7. A javíthatatlan regresszió nem került a záró TEENDŐ-listába** (`app/gui/autofix.py`, ASRock). A lánc törölte az `oem6.inf`-et (AMD 24.10.0.1) a `High Definition Audio Controller`-ről, a visszakötés nem sikerült (a csomag már nem volt a gépen), és a program ezt menet közben ki is írta — a végén olvasott `🏭 … Windows-alapdriveren maradt` lista viszont **csak a monitort** tartalmazta. Az ok szerkezeti: a `_health_report_worth_listing` épp az ilyen eszközt szűri ki (nincs hozzá stage-elt csomag), vagyis a legfontosabb sor esett ki. Az elveszett gyári driverek ezért `_note_lost_vendor_driver`-rel gyűlnek, és **MINDIG, szűrő nélkül, külön szekcióban** jelennek meg, a lista ELEJÉN — mert ez az egyetlen kategória, ahol a gép a fix miatt lett rosszabb. Duplikáció ellen a `worth` listából kiesnek. **Tanulság: egy szűrő, ami a „van-e teendő?" kérdésre válaszol, nem alkalmazható arra az esetre, ahol a teendő maga a veszteség.**

**8. A WU-keresés hibakódja elveszett a saját zajában** (`app/gui/hwscan.py` + `app/wu_core.py`, Dell). A stderr-ben ott volt a `0x80240438`, a program viszont ennyit mondott: *„időtúllépés vagy WUA hiba"*. Két külön baj: a `Write-Error` a hibás parancs **kontextusát** is kiírja, ezért a teljes szkript bekerült a naplóba (~30 sor zaj, a lényeg a végén), és a Python oldal nem is kereste a kódot. Javítás: a szkript `[Console]::Error.WriteLine("WUERROR|0x…|üzenet")`-tel ad vissza strukturált hibát (élőben mérve: **9 sor → 1 sor**), a `wu_search_error_text` pedig kiolvassa — a régi, `Write-Error`-os alakból is, hogy a korábbi naplók is elemezhetők maradjanak. **A magyarázat-tábla szándékosan rövid**: csak az szerepel benne, amit a gépen meg is mértünk (`certutil -error`: a WinHTTP-tartomány feloldható, a WU-specifikus `0x8024xxxx` kódokat sem a certutil, sem a .NET nem oldja fel) — a többire a kód + „ez a WU ügynöke, nem a hálózat" megy ki. Kitalált jelentést nem írunk be.

**9. A `_wait_for_internet` iterációnként naplózott** (`app/gui/base.py`). Egy 45 mp-es várakozás ~50 azonos DEBUG sort írt (2 hosztnév × ~24 próba), kétszer egymás után — ez a Rule 0 **saját ellen-szabályába** ütközik („hot loops must NOT log per iteration"). Most csak az ELSŐ próba naplóz soronként (abból derül ki, MI a hiba), a többi `quiet=True`, és a végeredményt a meglévő összefoglaló sorok mondják ki.

**KÉT HIBA, AMIT A SAJÁT TESZTJEIM FOGTAK MEG, mielőtt kiment volna** — mindkettő arra példa, hogy a szintaxis-ellenőrzés kevés: (a) a `wu_search_error_text` táblája SOSEM talált volna, mert a `.upper()` a `0x` előtagot is `0X`-re alakítja (az offline teszt kapta el); (b) a hibakód-formázás `[uint32]($h -band 0xFFFFFFFF)` alakja **elszáll**, mert a PowerShell a `0xFFFFFFFF` literált int32-ként **-1**-nek veszi, így a maszk nem csinál semmit — az élő próba kapta el, és épp azt a kontextus-zajt gyártotta volna vissza, ami miatt a blokk átíródott. A helyes alak a sima `('0x{0:X8}' -f $h)`: a .NET a negatív int32-t is kettes komplemensben formázza.

### HÁROM JAVÍTÁS EGY HIBÁTLAN LÁNCBÓL (2026-09-07, Build 303, ASRock B450M Pro4)

**A lánc maga kifogástalan volt**, és ezt érdemes előre kimondani: 24 perc 52 mp, 5 láb, **15 driver**, **0 ERROR**, 18 WARNING (mind ártalmatlan, egyenként ellenőrizve), a végén **0 hibakódos eszköz**, regresszió nincs, és az alaplapi **hang ÉS LAN is gyári drivert kapott** (`Realtek - MEDIA - 6.0.9136.1`, `Realtek Net 10.79.50.1003`) — a 09-04-i mérés megismételve. A `_catalog_supported_hwids` előszűrő lábanként **12 csomagot zárt ki letöltés nélkül** az RTX 3060-ra, ami önmagában több GB megspórolt forgalom. **A három javítás mégis ebből a naplóból jött: egy hibátlanul lefutó lánc is mondhat valótlant a képernyőn, és írhat használhatatlan naplót.**

**1. A NEM LÉTEZŐ JELÖLŐNÉGYZET HARMADIK ÉS NEGYEDIK PÉLDÁNYA** (`app/gui/autofix.py`, a WU-kör és a katalógus-zárókör `risky_skipped` sorai). A képernyőn: *„🛡️ 5 tároló-eszköz kihagyva **(a fix indításakor nem engedélyezted)**"* — csakhogy a kapcsoló **2026-09-02 óta nem létezik**, tehát nincs mit „nem engedélyezni", és a mondat egy meg nem hozott döntést magyaráz. A lánc **18-szor** írta ki, a 324 folyamatsor **5,5%-a**. Ugyanezt a szöveget a záró jelentésnél és a kézi szken `hw-risk-note` dobozánál 2026-09-07-én **már javítottuk** — ez a kettő kimaradt. **A tanulság szó szerint ugyanaz, amit az aznapi 1. javítás már leírt, és mégis megismétlődött: ha egy döntés megszüntet egy felületi elemet, `grep`-elj rá a TELJES szövegkészletben, mert egy elemhez több szöveg tartozik.** Ugyanebben a körben három elavult **komment** is javítva (`wu_core.py` 2×, `app/gui/hwscan.py` 1×), amik még „a felhasználó által ki nem engedett kockázati kör"-ként írták le azt, ami rögzített programszabály — a fájl eleji 3. szabály szerint az elavult, magabiztos szöveg veszélyesebb, mint a hiányzó.

**2. A NAPLÓ 73%-A HUROKBAN ÍRT `[CALL]` ZAJ VOLT — mérve, nem becsülve** (`app/common.py: _CALL_LOG_EXCLUDE`). A mai 3,4 MB megoszlása:

| függvény | KB | sor | megjegyzés |
|---|---|---|---|
| `_rebind_pkg_ids` | 797 | **4011** | mindössze **20 egyedi INF-re** |
| `_catalog_rows_cache` | 538 | 2236 | a teljes gyorsítótárat vitte visszatérésként |
| `_catalog_find_driver` | 440 | 1002 | a teljes driver-táblát vitte argumentumként (27 027 kar.) |
| `_catalog_fetch_rows` | 260 | 1792 | |
| `_catalog_detail_page` | 255 | 902 | a teljes HTML-t vitte visszatérésként |
| `_catalog_supported_hwids` | 187 | 888 | |
| `_staged_vendor_inf_for` + `_autofix_stats_path` | 71 | 300 | |

**A kár nem elméleti: a napló A LÁNC KÖZBEN fordult át** (21:17:15, a záró újrakötés-kör közepén), és a záró 2 perc **egymaga 1,34 MB**-ot írt — vagyis egy következő futás után ennek a láncnak a törlési fázisa már kiesne a rotációból, épp az a rész, amiből hibát keresünk. A kizárás után ugyanez a napló **3419 KB / 16 346 sor → 871 KB / 5215 sor (−74,5% / −68%)**, az 5 MB-os ablak tehát ~1,5 lánc helyett ~6 láncot tart el.

**A KIZÁRÁS ELŐTT MINDEGYIKNÉL ELLENŐRIZVE, HOGY A DÖNTÉS MEGMARAD** — ez a lépés nem hagyható ki, mert a `_catalog_fetch_rows` kommentje kifejezetten a `[CALL]`-rétegre hivatkozott mint a nulla találat bizonyítékára (az a mondat most javítva). A szűrt naplóban változatlanul ott van: **896** `Keresés:` sor (minden lekérdezett HWID, az eszköz nevével), **52** `Döntés:`, **674** `Gyorsítótárból:`, **256** `KIZÁRVA letöltés előtt`, **76** `[REBIND]`, **239** `Kihagyva`. Vagyis a nyomon követhetőség nem csökkent, csak a zaj tűnt el. **Ha ezek bármelyike eltűnik a kódból, a kizárást is felül kell vizsgálni** — a `_CALL_LOG_EXCLUDE` kommentje ezt tételesen felsorolja.

**EGY DOLGOT VISZONT PÓTOLNI KELLETT: a `[CALL]`-réteg a KIVÉTELEKET is naplózza, teljes veremképpel.** A `_catalog_find_driver` **szálban** fut, és a hívó csak egy egysoros DEBUG üzenetben nyelte el a hibáját (`[CATALOG] Hiba: <név> - <e>`) — vagyis a kizárás önmagában **információt vett volna el, nem csak zajt**, méghozzá pont abban a mintában, ami ennek a projektnek a legdrágább hibája volt (2026-09-01, `NameError: title`: a kivétel elnyelődött, az eszköz se a sikeres, se a sikertelen listára nem került, csak eltűnt). A hívó kivétel-ága ezért **WARNING + `exc_info=True`** lett, az eszköz nevével. Nem hamis riasztás: a hálózati hibákat a `_catalog_fetch_rows` már elkapja, ide csak valódi rendellenesség jut el. Élőben ellenőrizve az EREDETI hibával (`NameError: title` beinjektálva): a WARNING, az eszköz neve és a `Traceback` mind kimegy. **Általános szabály a következő kizáráshoz: mielőtt bármit kiveszel a `[CALL]`-rétegből, nézd meg, hogy a hívója hogyan kezeli a KIVÉTELT — ha elnyeli, előbb azt kell megerősíteni.**

**3. A SPOOLER-LEÁLLÍTÁSOS ÚJRAPRÓBÁLKOZÁS MÉRT HATÁRA — a 09-07-i 6. javítás feltevése NEM általános** (`app/drivers_core.py`, `app/gui/autofix.py`). A mechanizmus szerkezetileg hibátlanul futott (felismerés, egyszeri leállítás a kötegre, `finally`-s visszaindítás — a naplóban `net stop Spooler` → `net start Spooler`, pontosan egyszer), **és mégsem segített**:

```
net stop Spooler -> The Print Spooler service was stopped successfully.
pnputil /delete-driver oem0.inf /uninstall /force
   Driver package uninstalled.
   Failed to delete driver package: One or more devices are presently installed using the specified INF.
```

Az ok: a `prnms009.inf` / `prnms006.inf` csomagot **nem a szolgáltatás fájl-zárolása tartja, hanem a nyomtatósor `SWD\PRINTENUM\{...}` ESZKÖZ-CSOMÓPONTJA**, ami a szolgáltatás leállítása után is bejegyezve marad a PnP-ben. Ez a kettő a Windows saját virtuális nyomtatója (Print to PDF / XPS Document Writer), amit a Windows amúgy is visszatesz — **a megmaradásuk ártalmatlan**. A kör ezért **MARAD** (ahol tényleg a szolgáltatás az akadály, ott megoldja), de a 2. kör bukása mostantól **külön kimenetel**: a napló és a képernyő is kimondja, hogy eszköz-csomópont tartja, nem a szolgáltatás. **NEM megoldás a nyomtatósor-eszköz eltávolítása**: az az ügyfél nyomtatóját venné ki a gépből, amit a technikus nem kért — a nyomtató-védelem egész indoklása pont ez. Offline tesztelve mind a három ágra (2. kör sikeres → nincs magyarázó sor; in-use → van; más hiba → sikertelen-lista igen, magyarázat nem), a terepi napló **szó szerinti** pnputil-kimenetével.

**A ZÁRÓ ÚJRAKÖTÉS + ÚJRAINDÍTÁS SZÁNDÉKOS — NE „OPTIMALIZÁLD" EL (explicit user decision, 2026-09-07).** Ugyanebből a naplóból felvetettem, hogy a kör két **USB kompozit szülőt** (`USB\VID_041E&PID_3274` → `ksusbaud.inf`, `USB\VID_1532&PID_00B9` → `rz00b9dev.inf`) rúgott meg, mindkettőnél `pnputil /add-driver ... /install` → **259 (no-op)**, majd `remove-device` + egy extra újraindítás — miközben a fájl saját szabálya szerint a kompozit szülő helyes drivere az `usb.inf` (a gyári driver a `&MI_xx` gyerekekre megy, ezért létezik a `wu_core.is_composite_parent`), tehát a csomag **nem is köthet rá**. **A felhasználó ezt ismerve döntött úgy, hogy a kör marad, ahogy van**, szó szerint: *„nem felesleges, direkt így akarom hogy ami nem gyári driveren megy még azt kösse újra a program, indítsa újra a gépet, majd miután újraindította egy tiszta lappal… még azért leellenőriz mindent végigmegy mindenen, és ha minden oké akkor mehet a store scan és vége"*. A záró láb tehát **terv szerint** egy tiszta boot utáni teljes ellenőrző kör, nem pazarlás. **Az `is_composite_parent` ezért NEM került be a `rebind.py` jelöltszűrőjébe** — ha egy jövőbeli session ezt „javítani" akarja, ez a bekezdés a válasz.

### NYOLC JAVÍTÁS EGY 0 HIBÁS LÁNCBÓL — amikor a program JÓL DOLGOZIK, de ROSSZUL SZÁMOL BE RÓLA (2026-09-08, Build 304, ASRock B450M Pro4)

**Ez a szekció a projekt egyik legfontosabb tanulságát rögzíti: egy hibátlanul lefutott lánc naplója is tele lehet javítanivalóval — csak nem a működésben, hanem abban, amit a program a technikusnak MOND.** A lánc maga kifogástalan volt: 22:58:22 → 23:12:12, **13 perc 32 mp, 15 driver, 5 újraindítás, 0 ERROR, 0 kivétel, 0 időtúllépés, 0 nem várt visszatérési kód**, a végén 0 hibakódos eszköz, és az alaplapi hang ÉS LAN is gyári drivert kapott. A 14 WARNING mind ismert/ártalmatlan. **Mégis nyolc javítás jött ki belőle**, és közülük az egyiknek valódi működési következménye is volt.

**A KÖZÖS MINTA MIND A NYOLCBAN: a képernyőn megjelenő szöveg nem azt mondta, ami a naplóban történt.** Ez ebben a projektben nem kozmetika — pontosan ezek miatt hitte a technikus korábban azt, hogy *„sose lesz minden naprakész"*, miközben a program jól dolgozott.

**1. A PROGRAM A SAJÁT, SIKERES MUNKÁJÁT JELENTETTE HIÁNYOSSÁGKÉNT.** Ez a legsúlyosabb. A napló ugyanabból a láncból:

```
23:05:38  ✅ High Definition Audio Device telepítve!            (Realtek MEDIA 6.0.9136.1)
23:06:08  ✅ ...: gyári driver működik (eddig Microsoft alapdriver volt).
--- a KÖVETKEZŐ láb, UGYANAZ az eszköz, már a saját nevén ---
23:07:43  [CATALOG] ...: a gép saját kulcsán NINCS ÚJABB (6.0.9136.1 <= telepített 6.0.9136.1)
23:07:52  ⚠️ 1 eszközhöz a Microsoft katalógusában NINCS megfelelő csomag:
          • Realtek High Definition Audio
          Ezekhez a gyártó saját driver-oldaláról kell a driver...
```

Az eszköz **naprakész volt, a helyes ASRock-csomaggal, amit ez a lánc rakott fel rá öt perccel korábban** — a program mégis a gyártói oldalra küldte érte a technikust. A `nosource` ág nem különböztette meg a *„ehhez az eszközhöz nincs gyári driver"* esetet a *„már rajta van a gyári, csak újabb nincs"* esettől, pedig a `drv['inbox_now']` mező ott volt a kezében. **Tanulság: minden „nincs hozzá csomag" állítás előtt fel kell tenni a kérdést, hogy MI VAN MOST AZ ESZKÖZÖN.**

**2. UGYANARRÓL AZ ESZKÖZRŐL KÉT KÉPERNYŐ MÁST MONDOTT.** A `PCI standard ISA bridge` a `machine.inf`-en fut, ami rajta van a `HEALTH_REPORT_SKIP_INFS` listán — vagyis a záró egészségjelentés **szándékosan meg sem említette** (nincs teendő). A katalógus-kör viszont ugyanabban a futásban `⚠️ … NINCS megfelelő csomag … menj a gyártó oldalára` teendőt írt ki rá. Ugyanaz a *„két lista ellentmond egymásnak ugyanarról a gépről"* hiba, amit az AOC-monitor esete után ez a fájl már rögzít. A javítás: a záró figyelmeztetés **ugyanazt a szűrőt** használja, mint az egészségjelentés — `wu_core.no_source_is_actionable` (tiszta függvény, offline tesztelve 7 esetre). **A ki nem írt tételek nem tűnnek el**: a naplóba nevesítve, okkal mennek ki, és a tételes mérleg a képernyőn is felsorolja őket.

**3. „…már felment, de az eszköz nem vette át" — A CSOMAG EL SEM INDULT.** A `↷ 2 csomag kihagyva: egy korábbi körben már felment…` sor **mindkét tétele INF-vétós Realtek-csomag** volt, amit a program letöltés után elvetett — soha nem „ment fel". A `tried_keys` három, gyökeresen különböző esetet gyúrt össze (INF-vétó / nem kötött rá / ebben a láncban már próbáltuk), és a szöveg kettőre valótlan volt. **Ugyanennek a függvénynek a saját kommentje 2026-09-03 óta „valótlan"-nak nevezi ezt a mondatot** a letöltési hiba esetére — csak az INF-vétós ág maradt ki az akkori javításból. Az új szöveg okonként bont (`GuiAutofixMixin._catalog_skip_text`, tiszta staticmethod, offline tesztelve).

**4. ROSSZ DARABSZÁM: csomag ≠ eszköz.** `📎 3 eszközhöz volt ugyan csomag…` alatt **2 eszköz** állt (a hangkártya két külön Realtek-csomaggal). A `len(wrong_pkg)` csomagokat számolt, „eszköz" felirattal — vagyis nagyobbnak mutatta a hiányt, mint amekkora.

**5. A DUPLIKÁTUM-TAKARÍTÁS NEM MONDTA MEG, MIT TÖRÖLT (Rule 0 sértés).** A napló ennyi volt: `[DUPDRV] 2 duplikátum-csoport, 2 törölhető régi verzió` → `pnputil /delete-driver oem5.inf` → `✅ oem5.inf törölve (1/2)`. **Az `oemNN.inf` szám önmagában semmit nem árul el, ráadásul újratelepítéskor átszámozódik** — egy „hova lett a driverem?" bejelentés a naplóból megválaszolhatatlan lett volna. Az adat végig ott volt a `groups`-ban. Mostantól minden törlendő csomag WARNING-gal, **név szerint** megy ki a művelet ELŐTT (eredeti INF, gyártó, verzió, dátum + hogy MI marad meg helyette), és a képernyő-szöveg is megnevezi (`dupdrivers_core.duplicate_delete_details`).

**6. UGYANAZT A CSOMAGOT HATSZOR-HARMINCÖTSZÖR KÉRDEZTÜK LE — és ennek VALÓDI MŰKÖDÉSI KÖVETKEZMÉNYE IS VOLT.** A katalógus egy csomagot több GUID alatt publikál (ezt a fájl az NVIDIA 25 bejegyzésénél már rögzíti), a `rows_by_guid` viszont GUID szerint dedupál, tehát mind külön jelöltként került a letöltés-előtti ellenőrzésbe, **mindegyik saját részletlap-letöltéssel**. **Élőben újramérve** (2026-09-08, ugyanazokon a kulcsokon, amiket a lánc használt):

| kulcs | bejegyzés | tényleges csomag | eddigi lekérdezés | most |
|---|---|---|---|---|
| `PCI\VEN_1022&DEV_148A` (AMD PCI) | **75** | **4** (35×+24×+12×+4×) | 12 (a teljes keret) | **4** |
| `PCI\VEN_10DE&DEV_2504` (RTX 3060) | **50** | **3** (32×+14×+4×) | 12 (a teljes keret) | **3** |

Három baj, és a második **nem pazarlás, hanem helyességi kockázat**: (a) 12 részletlap-letöltés 3-4 tény megtudásához — mérve **24 mp eszközönként, LÁBANKÉNT** (a részletlap 44-86 KB, ~2 mp); (b) **elfogyasztotta a `CATALOG_HWID_PROBE_MAX` = 12 keretet néhány valódi csomagon**: a 75 bejegyzésből az első 12 akár mind ugyanaz a csomag lehetett, a maradék 63 pedig **ellenőrzés nélkül** ment tovább (`maradek`) — vagyis a nyertes lehetett olyan sor, amit meg sem néztünk; (c) 256 naplósor / 52 KB, a legrosszabb **48× szó szerint azonos**.

**A DEDUP KULCSA (cím, dátum), ÉS EZ BIZONYÍTOTTAN BIZTONSÁGOS:** négy csoportban 3-3 testvér-GUID részletlapját összehasonlítva a támogatott-azonosító lista **mindig azonos** volt (5, 5, 15, illetve 70 azonosító) — a lista a **csomag** tulajdonsága, nem a bejegyzésé. A verdikt ezért a testvérekre is érvényes, miközben a sorrend és minden későbbi lépés (URL-feloldás, letöltés) **változatlanul az összes GUID-dal dolgozik**: nem veszítünk jelöltet, csak kérést spórolunk.

**ÉS UGYANEZ A DUPLIKÁCIÓ MÉG HÁROM HELYEN OTT VOLT — a javítás közben derült ki, offline teszttel.** Ha egy jövőbeli session hasonlót javít, ezt a négyes listát nézze végig:
1. **a támogatott-azonosító próba** (a fenti, ez volt a kiindulás);
2. **a holtverseny-döntő `Driver Model` próba** (`CATALOG_MODEL_PROBE_MAX` = 10): a holtverseny definíció szerint azonos dátumú, tehát a csomagot a CÍME azonosítja — az `NVIDIA Display Driver Update (32.0.15.9595)` viszont **32 GUID alatt** áll, vagyis a program akár **10 azonos tartalmú lapot** kérdezett le. Most csomagonként egy;
3. **a tartalék-lista (`alt_candidates`)**: szűretlenül mind a 3 (inbox eszköznél 6) hely kitöltődhetett UGYANANNAK a csomagnak a testvéreivel. A telepítő ezt a letöltési URL alapján felismeri („ugyanarra a csomagra mutat") és nem tölti le kétszer — **de addigra a testvér elvette a helyet a következő VALÓDI jelölt elől**, azaz pont a tartalék-mechanizmus lényege veszett el. Most csomagonként egy tétel;
4. **a bizonyítottan KIZÁRT csomagok visszakerültek tartaléknak.** A tartalék-készlet a teljes `scored` halmazból épül, a hwid-próba `kizart` halmaza viszont lokális volt — vagyis ugyanaz a csomag, amiről az imént bizonyítottuk a gyártó SAJÁT listájával, hogy nem ide való, tartalékként visszajött, és a telepítő **le is töltötte volna** (hangnál 11 MB, videokártyánál 1,2 GB), hogy aztán az INF-vizsgálat még egyszer kimondja ugyanazt. `probe_kizart_guids` most mindkét tartalék-ágat szűri. **Ezt az offline teszt fogta meg, nem én** — a „2) a tartalékok is csak az illeszkedő csomag bejegyzései lehetnek" állítás bukott el rajta.

**ÉLŐ, VÉGPONTTÓL VÉGPONTIG FUTÓ ELLENŐRZÉS** (valódi WMI + valódi katalógus, HP EliteDesk 800 G2, telepítés nélkül) — minden eszköznél MINDEN valódi csomag belefér a keretbe, ami korábban nem volt igaz:

| eszköz | bejegyzés | tényleges csomag | lekérdezés (volt → most) |
|---|---|---|---|
| High Definition Audio hangvezérlő | 25 | 5 | 12 → **5** |
| Chipset SMBus - A123 | 24 | 7 | 12 → **7** |
| PCI Express Root Port #7 | 25 | 4 | 12 → **4** |
| Intel HD Graphics 530 | 22 | 7 | 12 → **7** |

A második futás ugyanezekkel a verdiktekkel **NULLA részletlap-letöltésből** ment le (a `catalog_hwids.json` tárból), a napló végén már nem is volt „kiírva" sor — ez a bizonyíték, hogy a tár fog.

**7. A RÉSZLETLAP-GYORSÍTÓTÁR CSAK MEMÓRIÁBAN ÉLT — a lábak viszont külön folyamatok.** Minden láb újraszedte ugyanazt az 50-70 lapot; a katalógus-zárókörök 74 / 27 / 19 / 14 mp-e szinte teljes egészében ez volt. Új: `catalog_hwids.json` (`CATALOG_HWIDS_TTL` = 7 nap), a `catalog_rows.json` mintájára, ugyanazzal a szabállyal — **csak sikeres, nem üres eredményt teszünk el**: a `None` (a lap nem jött le, vagy nincs rajta ilyen szekció) sosem kerül a tárba, különben egy hálózati hiba tartósan „nem eldönthető"-vé betonozná a csomagot. A raw HTML-t **szándékosan NEM** tároljuk (44-86 KB/GUID, 200 GUID = 10-17 MB), csak a kiparse-olt, apró azonosító-listát.

**8. AZ UPDATER 3× LEFUTOTT SIKERES, EGYÉRTELMŰ VÁLASZ UTÁN IS.** Mérve egy induláson: `22:58:23 Letöltött BUILD_NUMBER: 304, Helyi: 304 → Nincs újabb verzió.` majd ugyanez 22:58:26-kor és 22:58:29-kor → **`check_for_updates -> 6.30s`**. A 3 próbálkozás a Fastly CDN elavult példánya ellen született, de a ciklus a definitív válasz után is továbbment. Az új szabály **megtartja a védőhálót, de az árat nem fizeti**: azonos build → azonnal vissza (ez a nyereség); **kisebb** build a szervertől → gyanús (elavult CDN-példány vagy push előtti helyi verziószám-emelés) → újrapróbálás; hiba/nem parse-olható → újrapróbálás. Offline tesztelve mind a három ágra.

**KÉT ELAVULT, MAGABIZTOS KOMMENT IS JAVÍTVA** (a fájl eleji 3. szabály szerint ez a legveszélyesebb állapot):
- `hwscan.py`: *„az ASRock ugyanis egyáltalán nem publikál a Windows Update-re (ezt a CLAUDE.md már rögzíti)"* — a CLAUDE.md ezt **2026-09-02-én visszavonta**, és ez a napló is cáfolja (`a gyártó ehhez a géptípushoz … 25 csomagot publikál`, és a lánc fel is rakta a helyeset).
- `oemdrivers.py`: *„a gyári chipset-/audio-/LAN-driver EGYETLEN forrása az alaplap gyártójának oldala … terepen: ASRock B450M Pro4, ahol a Realtek hang a generikus hdaudio.inf-jén, a LAN pedig az inbox driveren futott a fix után is"* — **ugyanazon a gépen** újramérve mindkettő gyári drivert kapott (`23:05:38` / `23:05:54`). A kártya marad (a gyártói csomag gyakran frissebb, van hozzá vezérlőpult, és marad néhány eszköz katalógus-csomag nélkül), de **kiegészítésként, nem egyetlen forrásként**.

**AMIT ELLENŐRIZTEM ÉS SZÁNDÉKOSAN NEM JAVÍTOTTAM:** az újrakötés-kör két USB kompozit szülőt rúgott meg (`USB\VID_041E&PID_3274` ← `ksusbaud.inf [...&MI_00]`, `USB\VID_1532&PID_00B9` ← `rz00b9dev.inf [...&MI_02]`), **0/2 kötött vissza**, és a napló bizonyítja is, hogy a driver a GYEREK csomóponton él (`23:12:00 Egyezés: Razer Basilisk V3 X HyperSpeed [...&MI_02]`). A párosítás tehát strukturálisan nem köthet — **de ez a felhasználó kifejezett, 2026-09-07-i döntése**, lásd a fenti szekciót. Nem nyúltam hozzá.

### „SOSE LESZ MINDEN NAPRAKÉSZ" — négy külön hiba egy terepi naplóból (2026-09-03, HP EliteDesk 800 G2, Build 294)

Terepi jelentés: *„olyan mintha hiaba telepitgetnem a drivereket folyamatosan sose tudom azt elérni hogy minden naprakész legyen"*, *„a realtek hangkártya drivert felrakta már a program… mégis folyamatosan ajánlgatja"*, *„kiírja hogy hibás a videokartya driverem code 18 azt mondja telepítsem újra… de most telepitettem fel es mukodik"*. **Négy, egymástól független hiba adta össze ezt az élményt, és mind a négy a naplóból bizonyítható.** Ez a szekció azért részletes, mert mindegyik ugyanabba a hibaosztályba tartozik, amit ez a fájl végig üldöz: **a program némán mást csinált, mint amit magáról állított.**

#### 1. A tartós no-bind tár HALOTT volt — `_device_stem` kétszer futott ugyanazon az értéken

**A hiba.** `_no_bind_record` a MÁR letörzselt azonosítót menti (`{'pnp': k[0]}`, ahol `k[0] = _device_stem(...)`), az olvasó oldal viszont **mégegyszer** lefuttatta rajta. A régi `rsplit('\\', 1)[0]` egy egy-backslashes törzsből a puszta **buszneveet** csinálta:

```
írás   : HDAUDIO\FUNC_01&VEN_10EC&DEV_0221&SUBSYS_103C8054&REV_1001   (törzs, helyes)
olvasás: HDAUDIO                                                       (!!)
keresés: HDAUDIO\FUNC_01&VEN_10EC&DEV_0221&SUBSYS_103C8054&REV_1001   (a teljes pnp_id-ből)
```

A két kulcs **soha** nem egyezett. Élőben mérve a napló `known_no_bind={'PCI': [...]}` sora mutatja: a szótár kulcsa a busznév.

**Amit elrontott — három dolog egyszerre:** (a) a `prev_no_bind` jelölés sosem került fel, tehát a **bizonyítottan nem alkalmazható** csomagot a felület minden szken után **újra ELŐRE BEJELÖLVE** ajánlotta (ez a „folyamatosan ajánlgatja" panasz); (b) a bejegyzések nem deduplikálódtak — a gépen ugyanaz az Intel-bejegyzés **négyszer** szerepelt; (c) a sikeres kötés utáni **kivezetés** sem talált rá semmire, tehát a tár csak hízott, sosem tisztult.

**A javítás:** `_device_stem` az első **két** útvonal-elemet tartja meg, így teljes azonosítóra és törzsre ugyanazt adja — **idempotens**, akárhányszor futtatható.

**A TANULSÁG, ami általánosítható: egy normalizáló függvényt úgy kell megírni, hogy a saját kimenetére alkalmazva ugyanazt adja.** Ha ez nem teljesül, előbb-utóbb valaki kétszer futtatja, és a hiba **néma** lesz — itt egy egész kényelmi funkció halt meg tőle úgy, hogy semmi nem hibázott. A 2026-08-31-i eredeti stem-javítás helyes volt, csak nem gondolta végig, hogy az írás és az olvasás **ugyanazt** a függvényt hívja majd.

#### 2. A felületi előtag beszivárgott az azonosító kulcsba

A megjelenítéshez a katalógus-találat címe elé `MS Katalógus: ` kerül (`_catalog_find_driver`), a tartalék-jelöltek viszont a **nyers** címmel jegyződtek fel. Ugyanaz a csomag így **két kulcson** ült (élőben mérve mindkét változat ott volt a fájlban), tehát a dedup és a maszkolás is kettévált rajta. `_nb_title` most levágja az előtagot minden kulcs-számításnál. **Tanulság: egy megjelenítési előtag soha nem lehet része egy azonosító kulcsnak** — ha a kulcs és a kiírt szöveg ugyanabból a mezőből jön, az előbb-utóbb elválik.

#### 3. A program SAJÁT MAGA rontotta el a videokártyát — Code 18 (a takarítás a PnP-felderítés ELŐTT futott)

A napló, szó szerint:

```
13:20:01  4/9 INF illeszkedik erre a gépre - csak azokat telepítjük:
          ['cui_dch.inf', 'igcc_dch.inf', 'iigd_dch.inf', 'IntcDAud.inf']
13:21:04  ✅ Intel(R) HD Graphics 530 telepítve!
13:21:04  a csomag 4 INF-jéből 2 egyetlen jelen lévő eszközön sem használt
          - kivezetés a DriverStore-ból: ['cui_dch.inf', 'igcc_dch.inf']
13:21:05  pnputil /delete-driver oem21.inf   -> deleted
13:21:05  pnputil /delete-driver oem31.inf   -> deleted
13:21:05  pnputil /scan-devices              <- CSAK EZUTÁN!
```

A `cui_dch.inf` / `igcc_dch.inf` a DCH-driver **kísérő komponensei** (Intel Graphics Control Panel / Command Center). A hozzájuk tartozó `SoftwareComponent` eszköz-csomópontokat a Windows csak a PnP **újra-felderítéskor** hozza létre — a takarítás viszont **azelőtt** futott, tehát „egyetlen jelen lévő eszköz sem használja", és kivezette őket. Két másodperccel később a `/scan-devices` létrehozta a csomópontokat, amiknek addigra **már nem volt csomagjuk** → `Code 18: A drivert újra kell telepíteni`. A felület hibás eszközként jelentette, a technikus újratelepítette, a takarítás megint törölte: **végtelen kör, amit a program hozott létre a semmiből.**

**A javítás:** amit a `select_applicable_infs` kiválasztott, azt a takarítás **soha nem veheti ki** (új `selected_infs` paraméter). Miért ez a helyes szabály és miért nem elég a `/scan-devices` előrehozása: a szűkítés a **jelen lévő eszközök hardver-azonosítói** alapján döntött, tehát a program **már kimondta**, hogy ezek az INF-ek ehhez a géphez valók — ha utána a takarítás mégis kiveszi őket, a program **két helyen mond ellent önmagának**. A takarítás eredeti feladata (Razer-eset: 212 INF-ből 1 kell) ettől nem sérül: ott a szűkítés 1 INF-et választ, tehát nincs is mit kivezetni, a `sel is None` ág (nem eldönthető → csillagos telepítés) pedig változatlanul takarít — és pont az a Razer-eset.

**A TANULSÁG: ha két lépés ugyanarról a dologról hoz döntést, a KÉSŐBBI nem bírálhatja felül a korábbit anélkül, hogy tudná, mit döntött az.** És: **egy „jelen lévő eszköz használja-e?" kérdés csak akkor válaszolható meg, ha a PnP-stack már felderítette az eszközöket** — telepítés után ez nem teljesül.

#### 4. Egy 8 MÁSODPERCES DNS-KIESÉS egy egész telepítési kört vitt el

```
13:15:56  1/3 csonka letöltés: 45 194 494 / 338 956 520 byte jött le
13:16:00  2/3 <urlopen error [Errno 11001] getaddrinfo failed>
13:16:03  3/3 ugyanaz          ->  VÉGLEG sikertelen
```

Három próbálkozás fix 3 másodperces szünetekkel = **hét másodperc**, és pont a kiesés ablakába esett. Ugyanez a kiesés sorban megölte a köteg többi elemét is: **HD Graphics, Management Engine, SMBus, AMT SOL, Alaplap erőforrásai, HD Audio vezérlő** — hat eszköz, egyetlen pillanatnyi hálózati hibából, és a naplóból nézve mind „sikertelen csomag"-nak látszik, pedig a csomagokkal semmi baj nem volt.

**Két javítás, és a második a fontosabb:**

- **A hálózati hiba nem égeti el a próbálkozásokat.** `getaddrinfo`/timeout/kapcsolat-hiba esetén a program a meglévő `_wait_for_internet`-tel **megvárja a hálózatot** (ez DNS-t is ellenőriz — lásd a 2026-09-01-i javítást), és az a kör **nem számít bele** a keretbe. Korlátos: `CATALOG_DL_NET_REFUNDS` = 2 jóváírás, különben egy ingadozó kapcsolat végtelen körbe vinne.
- **A LETÖLTÉSI BUKÁS NEM „MEGPRÓBÁLTUK".** Az AutoFix a `catalog_done` listát **szándékosan a telepítés ELŐTT** írja ki, hogy egy crash után ne kezdjen elölről egy több száz MB-os letöltést — csakhogy egy le sem töltött csomag így ugyanúgy megjelöltnek számított, a lánc **többi lába kihagyta** az eszközt, ráadásul a képernyőn a **valótlan** *„már felment, de az eszköz nem vette át"* szöveggel. `_install_catalog_sync` ezért `_catalog_dl_failed`-be gyűjti a csak-letöltésen-bukott tételeket, és az AutoFix **visszavonja** rájuk a jelölést.

**Amit ez a vizsgálat KIZÁRT, és fontos kimondani:** a letöltési bukás **soha nem** számított sikeresnek, és **soha nem** került a tartós no-bind tárba (a `fail` számlálót növelte és `return`-nel kilépett) — tehát a **kézi szken** mindig újra felajánlotta. A hiba kizárólag a **láncon belüli** kihagyás volt. A felület most ki is mondja: *„Ez NEM azt jelenti, hogy a csomag rossz — le sem jött. A következő szkennelés újra felajánlja."*

**A TANULSÁG: külön kell választani a „bizonyítottuk, hogy nem jó" és a „el sem jutott hozzánk" állapotot.** Egy hálózati hiba nem mond semmit a csomagról, tehát nem hozhat létre tartós következményt. Ugyanez az elv máshol is: a `_check_internet` DNS-javítása, a WU-keresés időkorlátja, a katalógus-lekérdezés gyorsítótára — mind arra épül, hogy **hibás lekérdezést sosem teszünk el.**

#### 5. A tartalék-jelöltek KIKAPCSOLTAK, amint az eszköz gyári drivert kapott

**Ez az a hiba, ami a technikus szavaival így hangzott:** *„felajánlott a program egy realtek drivert, feltelepítettem, működik minden, utána kerestem újra, felajánlotta megint egy realtek drivert"*. A két kör között a **program viselkedése változott meg**, nem a gép:

- **1. kör** — az eszköz még a Windows `hdaudio.inf`-jén ült, tehát lefutott az inbox-ág (`if _is_inbox_driver(inst)`), ami a **legspecifikusabb kulcs felől** sorolta a tartalékokat → megtalálta a géphez való HP-csomagot → felment, működik. ✔
- **2. kör** — az eszköz **most már gyári driveren fut**, tehát `_is_inbox_driver` hamis, és a **tartalék-lista fel sem épült** (`alts` csak az azonos dátumú holtverseny-jelöltekből állt, itt: üres). Maradt a dátum-elsőségű nyertes, ami az **általános kulcsról** jött és **más gépgyártó változata** → INF-vétó → *„mind a(z) 1 katalógus-jelölt INF-je más eszközre való"* → „nincs való csomag". Közben a gép saját `&SUBSYS_103C8054` kulcsán **14 sor** várt, amiket a program soha meg sem nézett.

**A hiba oka egy összegyúrt szabály.** A 2026-08-26-i specifikusság-elsőségű tartalék-lista **két** dolgot csinált egyszerre, és mindkettő az inbox-feltétel mögé került:
- a **specifikusság szerinti sorrend** — ez **univerzálisan helyes**: egy sor, ami a gép saját SUBSYS-kulcsáról jött, definíció szerint ehhez a géphez való;
- a **régebbi kiadás elfogadása** — ez **tényleg csak inbox-eszköznél** helyes, különben visszalépés lenne.

Szétválasztva: gyári driveren futó eszköz is kap tartalékot a saját kulcsáról, de **csak a kiadás-kapun átmenő** (nem régebbi) sorokból. Downgrade így sem történhet, és a „felrakom → újra felajánlja → nem megy" kör megszűnik.

**Ugyanebből a felismerésből jött a másik javítás:** ha a legjobb pontszámú jelöltek **mind** ismerten megbukottak, a régi kód feladta (`if usable and len(usable) != len(cands)` — üres `usable` esetén a `cands` érintetlen maradt, tehát újra a rossz csomag nyert). Most **lejjebb lépünk a `scored` halmazban**, mert az a cél, hogy az eszköz kapjon esélyt — lásd a [minden eszköz kapjon drivert](#minden-eszköz-kapjon-drivert--a-tiltólista-soha-nem-megoldás-explicit-user-decision-2026-09-03) alapelvet.

#### Amit a napló még megmutatott, és nem volt hiba

- **`catOrder is not defined`** — a napló ötször tartalmazza. Ez a [nézet-átépítésnél](#a-driver-keresés-nézet-átépítése--öt-dobozból-egy-lista-2026-09-03) leírt, Build 288 óta élő `ReferenceError`, ami a telepített driverek listáját tüntette el. **Élő terepi megerősítése annak a javításnak** — a hiba nem elméleti volt.
- **`[INTEL] Gyári driver ellenőrzés sikertelen: HTTP 403`** — a napló **öt buildet** ölel át (290-294), és ezek a sorok a **2026-09-02 10:28**-as, Build 290-es futásból valók, tehát a videokártya-gyártói ág törlése ELŐTTRŐL. **Ez a fajta tévedés könnyen elkövethető: egy hosszú naplóban mindig ellenőrizd, MELYIK build írta a sort** (`grep "ELINDITVA (Build"`), mielőtt élő hibaként kezelnéd.
- **`pnputil /delete-driver` visszatérési kód `3758096957`** (0xE000023D) a duplikátum-takarításban: a csomag használatban van, a pnputil elutasítja. Ez a takarítás **tervezett** viselkedése (sima `/delete-driver`, se `/uninstall`, se `/force` — ha bármi használja, marad), nem hiba.

#### A „Kihagyott: N" magyarázata a képernyőn

Terepi kérdés: *„7 telepitendo van 5 sikeres 0 sikertelen a maradek 2 vel mi tortenik ilyenkor?"*. A szám önmagában megválaszolatlan kérdés volt, és a technikus joggal olvasta úgy, hogy „2 driver a levegőben maradt". A kör most kimondja, hogy a kihagyott tétel **nem sikertelen telepítés**: vagy időközben naprakésznek bizonyult, vagy a program bizonyította, hogy a csomag más gépgyártó változata — és hogy a következő szkennelés már **nem is ajánlja fel**, mert feljegyeztük. (Ez utóbbi az 1. hiba javítása nélkül **nem volt igaz** — pont ezért érezte a technikus végtelennek a kört.)

### A 2026-12-03-i naplócsomag (Build 441–447, 7 napló, 4 gép) — három hiba, mind a Lenovo 20X4 láncából

Letöltve a `C:\DriverVarazslo\letoltott_naplok`-ba (Elmúlt 7 nap: 9 napló, ebből 2 nem jött le, lásd lent). A 441/442-es naplók (Lenovo 20S1, a fejlesztő B550-es gépe) a Build 442–445 javításainak alapjai voltak, újat nem hoztak. A Build 447-esek: Lenovo 20X4S3Y400 (1 kattintásos fix, 55 perc 47 mp, „SIKERESEN BEFEJEZŐDÖTT”), Lenovo 80XR és Dell OptiPlex 3080 (kézi szken). A katalógus-korlátozás kezelése mindhármon hibátlan volt (221/232, 129, 216 keresés; 3/15, 0, 12 korlátozott; 0 „nem ellenőrizhető”).

1. **9 Dolby Store-alkalmazás egy gépre** (11:00:10–11:01:45): `[STOREAPP] A használt driverek 13 Store-alkalmazást kérnek: … DolbyLaboratories.DolbyAccess … (oem48.inf)` - mind a 9 Dolby PFN egyetlen INF-ből (WU: „Dolby - Extension - 7.623.439.38”); 8 települt, a „Dolby Audio Premium” már fent volt. Ok: a `parse_inf_store_apps` az INF MINDEN `SoftwareType=2` szakaszát összeszedte; a Windows csak az eszközre illő modell-sor DDInstall-jának `.Software` szakaszában hivatkozott `AddSoftware`-t hajtja végre. Ugyanez mérve a fejlesztői gép NVIDIA INF-jén (`oem12.inf`): a `Section001`-es GPU-k nem kérik a vezérlőpultot, a `Section007`-esek igen. A Dolby INF-et NEM töltöttük le (a katalógusban nincs, csak WU-s); a teszt a szerkezetét követi, a gép azonosítóját (`INTELAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA5090`) a naplóból veszi. Ha a hivatkozási lánc nem oldható fel (nincs `AddSoftware`, vagy egy modell-sor sem illik), a régi „minden szakasz” mód marad.
2. **4 hamis „⚠️ az eszköz most nincs jelen”** (10:30:21, Fortemedia APO / SAMSoft, Realtek Audio Effects / HSA): a szoftverkomponens a katalógus-driver után új példánnyal jött vissza (`SWD\DRIVERENUM\{86F65302-…}#FMSRV&6&33063AE5&0` → `…&6&2E1353CA&0`, a későbbi PnP-listákban mérve). A Build 422-es „egyetlen példány a törzsön” tartalék itt nem működik: a `SWD\DRIVERENUM\` törzsön sok komponens ül. Most a hardver-azonosító (`HardwareID` a WMI-lekérdezésben) is keres. **A teszt egy régebbi hibát is megfogott:** ha a törzsön épp egy MÁSIK komponens az egyetlen, a régi kód azt vette a sajátjának, és ✅-t mondott rá - most a törzs-pár hardver-azonosítója nem mondhat ellent.
3. **3 hamis „nem lehetett eltávolítani”** (10:10:14, `synrawpdo/synsmbdrv/synhidmini.inf`): rc=3758096956 = 0xE000023C (`ERROR_NOT_AN_INSTALLED_OEM_INF`, „A megadott fájl nem egy telepített OEM IMF fájl”) - egy előző Synaptics-csomag eltávolítása magával vitte őket; a későbbi `pnputil /enum-drivers` már csak a katalógusból újra feltett példányokat mutatja. Most `delete_succeeded` ezt a kódot sikernek veszi (a pnputil friss állapotból mondja ki, hogy a csomag nincs fent).

4. **Office-aktiváló: négyszer „✅ Az aktiváló elindult”** (11:17:38, :50, :58, 11:18:25) - a felhasználó szerint a Defender letiltotta. A verdikt csak a segéd `cmd /c start` 0-s kódja volt. Most indítás után 4 mp-cel visszaolvassuk, megvan-e a script (karantén = eltűnik); a 4 mp és az, hogy a Defender itt valóban kivette-e a fájlt, NINCS mérve (a naplóban csak a kicsomagolás utáni állapot látszik: 1 fájl).
5. **A felület bezárása nem volt naplózva** (Lenovo 80XR, 17:43:12): a szken WU-keresése közben a napló utolsó sora a pywebview `Failed to delete user data folder` (ez az ablak bezárásakor jön), 18 mp múlva kézi újraindítás. Valószínűleg bezárták, de a napló ezt nem bizonyítja. Most a `webview.start()` rendes visszatérése `[MAIN] A felület ablaka bezárult` sort ír a futó feladattal.

Tesztek: `tests/test_field_1203.py` (a javítás előtti kódon az 1–4. pont mind a 8 hibás-esetes tesztje elbukik).

**Nem hiba, csak rögzítve:** a Dell OptiPlex szkenje 12-01 16:19 és 12-02 16:04 között állt (a gép elaludt), ébredés után hiba nélkül folytatódott; a WU-telepítés 51 nem kért ajánlatot `⏭`-sorként a képernyőre írt (zaj, nem javítottuk); a Lenovo 80XR két Code 28-as `DEV_5A9C/5A9E` eszközére a katalógus 0 sort adott minden kulcson; a B550-en a `CPMINCORES` (`0cc5b647-…`) `powercfg` értéke „malformed” (AMD asztali), és a jelentés ezt helyesen kihagyta a „Maximumra állítva” listából.

**Dóra_PC (ASRock B550 Phantom Gaming 4, a felhasználó szerint Windows 11 HOME) - „szét lett baszva”** (tünetek a felhasználótól: ledobja a netről; a hangdriver nem jött vissza / rossz jött vissza; egyszer driver-telepítés után nem indult a PUBG). Mérve a két letöltött naplóból (a 11-28 20-33 és a 11-29 15-18 Build 443-as napló nincs meg):
- Fix előtt (11-28 19:41): hang = ASRock-os Realtek teljes csomag (`hdxasrok.inf` 6.0.9618.1 + `hdx_asrokext_avo_rtk.inf` + `realtekapo/service/hsa/asio`); LAN (`PCI\VEN_10EC&DEV_8168&SUBSYS_81681849`) = a Realtek telepítőjének `rt640x64sta.inf` 10.74.1126.2024-e (a program mappája: `C:\Program Files (x86)\Realtek\NICDRV_8169\win10`); GPU = AMD Adrenalin 32.0.21013.1000.
- 3 fix (11-28 19:42 → 20:12-kor a fehér ablaknál megállt; 11-28 20:18 → 20:28 „SIKERES”; 11-29 14:17 → 14:30 „SIKERES”). Mindegyik mindent törölt; vissza: LAN = katalógus `rt640x64.inf` 10.79.50.1003 (a 11-28-i láncokban csak az újraindítás után kötött rá); hang 11-28 = katalógus `hdxasrok.inf` 6.0.9703.1 kiegészítő/APO nélkül, 11-29 = SEMMI (a Build 442 hamis „0 sor”-a) → Microsoft `hdaudio.inf`; GPU = WU 32.0.21030.2001.
- 11-28 20:29 és 11-29 14:18 között KÍVÜLRŐL (nem a program) felkerült az AMD Adrenalin 32.0.21045.29003 teljes csomagja (`amdxe`, `amdfendr`, `u0206089`); a 11-29-i fix ezt törölte, és a WU RÉGEBBI 32.0.21030.2001-ét tette a helyére.
- **A „Home miatt a Windows Update magától rakott fel drivert” feltevést a napló NEM támasztja alá:** mindhárom láncban a törlés + újraindítás után a program saját telepítéséig csak a 3 Microsoft-nyomtatócsomag volt fent (`dism /Get-Drivers` a lábak elején). A lánc UTÁNI időszakra (Home-on a tiltás/szünet betartása) nincs mérés. A kiadás a naplóban nem szerepelt; 2026-12-03 óta a `[PREREQ] Rendszer:` sor kiírja (`EditionID`).
- **Élő katalógus-mérés 2026-12-03** (a hwscan URL-jével): `HDAUDIO\FUNC_01&VEN_10EC&DEV_1220&SUBSYS_18492228` → 16 sor, MIND `Realtek Semiconductor Corp. - MEDIA` (6.0.9549.1 / 9703.1 / 9618.1 / 9136.1 / 9075.1), Extension 0; ugyanez `&REV_1001`-gyel 0 sor; a `…DEV_1220` általános kulcson 40 sor, mind MEDIA; szöveges keresés (`hdx_asrokext`, `ASRock Realtek Extension`, `Realtek Extension 18492228`, `Realtek Semiconductor Corp. - Extension - 6.0.9618.1`) 0 sor. A WU a két naplóban egyetlen Realtek-hang/ASRock-ajánlatot sem adott (az egyetlen Realtek-ajánlat a nem bedugott 8811CU USB Wi-Fi). Vagyis az ASRock hang-kiegészítője (`hdx_asrokext_avo_rtk.inf`) a program két forrásában NINCS meg; a 400 jól sikerült gép (a felhasználó szerint) ettől különbözhet: a Lenovo 20X4-en a WU a gyártó kiegészítőit is hozta.
- **A Discord-tünet és a javítás pontosan (2026-12-04, a felhasználó közlése):** hangcsatornában a Dóra_PC folyamatosan le- és visszacsatlakozott; nála a Discord ablaka „elsötétült, majd visszajött”. Javítás: TeamViewerrel az ASRock honlapjáról a B550 Phantom Gaming 4 HANG- és LAN-drivere (csak ez a kettő), EGYSZERRE felrakva, utána újraindítás → a Discord-hiba megszűnt. Mivel a kettő egyszerre változott, ebből NEM dönthető el, hogy a Discord-hibát a LAN vagy a hang okozta (a villogó, újra-felbukkanó hangkimenet egy hangcsatornát is bonthat; a sötét Discord-ablak a kapcsolat-vesztés „Csatlakozás…” képernyőjére is illik). **Pontosítás a felhasználótól:** „csak a discord lett sötét … akkor esett ki amikor elsötétült” - csak a Discord ablaka (nem az egész képernyő, tehát nem videokártya-driver-újraindulás), és a kiesés pontosan ezzel egy időben. Ez a kapcsolat-vesztés mintája → a Discord-hibát a LEGVALÓSZÍNŰBBEN a LAN okozta. NEM mérve (a Dóra_PC rendszernaplójának link-le/fel eseményei döntenék el). Ellentmondás, ami nyitva marad: a fejlesztői B450M Pro4-en ugyanez a kártya ugyanezzel a `10.79.50.1003`-mal hibátlan.
- **KIMENETEL (2026-12-03, a felhasználó közlése):** TeamViewerrel az ASRock honlapjáról újratelepítette a hang- és a LAN-drivert → „megjavult minden probléma” (hálózati szakadás/Discord, hangpanel; a PUBG-ről külön nem szólt). Vagyis ezen a lapon a WU/katalógus hang- (csupasz MEDIA, kiegészítő nélkül) és LAN-drivere (`rt640x64.inf` 10.79.50.1003) volt a rossz; a pontos ASRock-verziók nincsenek feljegyezve. A gép utolsó (11-29 15:18, Build 443) naplója nem küldhető már el.
- **2026-12-04, a 2 később lejött naplóval (11-28 20-33, 11-29 15-18 Build 443) együtt átnézve:**
  - Az utolsó művelet a 11-29 15:08-as Build 443-as kézi szken volt: a hangra a csupasz `Realtek - MEDIA - 6.0.9703.1` ment fel, kiegészítő nélkül, „✅ gyári driver működik” verdikttel. A hangpanel-hiba tehát a kézi ASRock-telepítésig fennállt.
  - **Ékezet:** a felhasználónév `antal` (profil: `C:\Users\antal`), ékezet csak a gépnévben (`Dóra_PC`) van. A gépnév egyetlen naplózott parancsban sem szerepel; a két naplóban 0 db U+FFFD és 0 `Ã`-torzulás van, kódolási kivétel nincs. A Drive-mappa neve (`Dóra_PC`) helyes. Bizonyíték az ékezet szerepére nincs.
  - **Hálózat:** a program a hálózathoz a LAN-driver cseréjén kívül nem nyúlt (nincs Winsock-reset, nincs `Set-NetAdapter*`, a `netdrv_backup` csak export volt, visszatöltés nem). Az energiaséma (11-29 14:45, „Razer Cortex Power Plan” maradt) csak csökkentette az energiatakarékosságot (PCIe ASPM 0, USB szelektív felfüggesztés 0, USB3 LPM 0). Teljes netkiesést a program egyik futás alatt sem látott. A katalógus-időtúllépés a többi gépen hasonló arányú (Lenovo 80XR 7/142, Lenovo 20X4 4/1071, Dóra_PC 6/996 és 3/828), tehát nem Dóra_PC-jel.
  - **ELLENPÉLDA a „rossz LAN-driver” magyarázatra:** a fejlesztői B450M Pro4-en PONTOSAN ugyanaz a kártya (`PCI\VEN_10EC&DEV_8168&SUBSYS_81681849&REV_15`) ugyanazzal a `10.79.50.1003`-mal fut (EEE/Green Ethernet/Power Saving bekapcsolva), és nem szakad. A Dóra_PC-szakadás oka tehát a driververzió + valami Dóra_PC-specifikus (hálózati eszköz/kábel, más szoftver) lehet - NEM bizonyított. Döntő adat a Dóra_PC rendszernaplójának link-le/fel eseményei lennének.
  - **Hang, a „0 sor” (11-29 14:24, Build 442):** a lap saját kulcsa (`HDAUDIO\FUNC_01&VEN_10EC&DEV_1220&SUBSYS_18492228`) 11-28-án kétszer 16 sort adott, 11-29 14:24-kor 0-t, amit a gyorsítótár 14:27-kor és 14:29-kor továbbadott; ugyanebben a körben 355 gyorsítótárazott 0-s és 34 nem-0 kulcs volt. 15:10-kor (Build 443) és 2026-12-03-án élőben ismét 16 sor. Az általános `…DEV_1220` kulcs 25 sorát (6.0.9977–10016) a letöltés előtti szűrő helyesen zárta ki (291 támogatott azonosító, a `SUBSYS_18492228` nincs köztük).
  - **Hang, a hangeffekt-hivatkozás eredete (2026-12-04, mérve):** a program által telepített csomag (katalógus `4e4f726f-59f3-4352-aa1d-246656909f9a`, `Realtek Semiconductor Corp. - MEDIA - 6.0.9703.1`, 12,9 MB, 190 INF) `HDXAsrok.inf`-jében a Dóra_PC hangkártyájára a `IntcAzAudModel` szakasz vonatkozik (`"Realtek High Definition Audio" = IntcAzAudModel,HDAUDIO\FUNC_01&VEN_10EC&DEV_1220&SUBSYS_18492228`); az INF-ben NINCS `PKEY_FX`/`FX\0`/APO-hivatkozás és nincs `670173E…`. Vagyis a 12-kereso.md-ben rögzített mérés („a végpont FxProperties-e a Realtek APO-ra `{670173E1/E2-…}` mutatott, ami nincs regisztrálva”) a TÖRÖLT csomagok (ASRock-kiegészítő + `realtekapo.inf`) ottmaradt végpont-beállítása; a régi kiegészítő INF-et nem láttuk (nem érhető el), de más forrás nem írhatta. A törlés tehát a végpont-beállításban hivatkozást hagyott egy már nem létező hangeffektre.
  - **A JAVÍTÁS (2026-12-04, explicit user decision: *„Igen javítsuk ki ezt a hibát mindenféleképpen!!!!!”*): `app/audiofx_core.py`.** Előtte élőben mérve a fejlesztői gépen (B450M Pro4, 48 Render+Capture végpont, csak olvasva): az `FxProperties` értékei `{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},0` (REG_SZ, pl. `{DFF21CE2-F70F-11D0-B917-00A0C9223196}` - KS-csomóponttípus, NEM effekt), `…,1/2/3/5/6/7` (REG_SZ, effekt-COM-azonosítók: `{559493DD…}`, `{2EF9BA5B…}`, `{5860E1C5…}` SysFxUI, `{C9453E73…}`/`{13AB3EBD…}` WMALFXGFXDSP, `{FE078F0E…}`), `{d3993a3f-99c2-4402-b5ec-a92a0367664b},5/6/7` (REG_MULTI_SZ, feldolgozási módok, pl. `{C18E2F7E…}` = alapmód, NEM effekt), `{b725f130-…},10` (név), `{9e6136e0-…},100` (SWD-eszköz), `{9c119480-…},7` / `{42f4281e-…},0` (bináris), `{66304228-…},3` (DWORD). A kulcs tulajdonosa SYSTEM; `BUILTIN\Administrators: SetValue, ReadKey`, `NT SERVICE\Audiosrv`/`AudioEndpointBuilder`: SetValue+Delete. A COM-bejegyzés `HKLM\SOFTWARE\Classes\CLSID\{…}\InprocServer32` (a Microsoft-effekteké a System32-ben megvan). **Élő száraz futás a kész kóddal (törlés nélkül):** 48 végpont, 9 effekt-azonosító, mind „ok”, 0 kiveendő, a `,0` és a `{d3993a3f}` egyszer sem lett effekt, 0,00 mp. **Élő törlési próba emelt jogon (UAC, a felhasználó jóváhagyásával), a valódi `clean_dangling_effects`-szel:** egy NEM aktív végpont (`Render\{086b1a49-40ef-4ce1-b574-01b87061dc04}`, DeviceState 536870916, „Digital Audio (HDMI)”) `FxProperties`-ébe kamu `{d04e05a6-…},99 = {DEADBEEF-0000-4000-8000-000000000001}` került; a takarítás pontosan ezt az egyet vette ki (sikertelen 0, nem eldönthető 0), a visszaolvasás szerint eltűnt, és a gép összes többi `FxProperties`-értéke bájtra azonos maradt (előtte/utána pillanatkép). Vagyis a rendszergazda törölheti. **NEM mérve:** egy valódi Dóra_PC-szerű, halott hivatkozású gépen a hang tényleges helyreállása.
  - **Teljes átnézés (2026-12-04, a felhasználó „semmi más hibát nem találsz?” kérdésére), a 21-09 és a 15-18 napló minden WARNING/ERROR, képernyő-⚠️/❌, `[UI-AKCIO]`, indulás-előzmény, WU-keresés, újrakötés, szellemeszköz, Store-szinkron sora:**
    - a program egyszer állt le menet közben (11-28 20:12:18, RTSS - ismert, Build 443); minden más indulás előtt rendes lezárás (lánc-láb vége, frissítés, bezárás);
    - 11-28 második lánc: a WU régi `Advanced Micro Devices - System - 1.0.0.83`-at próbált, `[kód=4]` → „véglegesen kizárt”, mert a katalógus a `PCI\VEN_1022&DEV_1485` kulcsaira a gyorsítótárból hamis „0 sor”-t adott (14 perce, a Build 442-es korlátozás-hiba) - végeredmény helyes (1.0.0.90 fent, a 1.0.0.83 a duplikátum-takarítással törölve);
    - a „TOVÁBBRA IS a Windows driverén … más gépre szabott” ⚠️ (11-28, HD Audio, LAN, PSP, AMD GPIO) hamis riasztás volt: a 15:10-es szken szerint a GPIO 2.2.0.137-en fut, a PSP neve „AMD PSP 11.0 Device” (az AMD INF neve) - Build 443 óta újraindításra váró gépen ℹ️;
    - a 15:10-es (Build 443) szken 12 eszközt hagyott „nem ellenőrizhető”-nek (a visszavont `noResultText`-szabály, Build 444–445 javítja), név szerint kimondva;
    - 11-29 14:30 (Build 442) felment a Store-os „AMD Radeon Software” az asztali Adrenalin mellé (a Build 443 15:13-kor már helyesen kihagyta) - a gépen valószínűleg fent maradt;
    - a 11-29-i Mégse (14:17:40) nem hiba: az előnézet 3 mp alatt kész volt, a dialógus 3 percig kattintás nélkül állt;
    - a gépen 3 párosított Bluetooth-os hangeszköz van (gép-térkép) - ha a Discord ezen ment, a TP-Link BT-driver cseréje is szerepet játszhatott (nem bizonyított);
    - **javítva:** a `[CATALOG_INSTALL] … gyerek-interfészére kötött rá` naplósor hamis volt a LAN-/hangkártyánál: a pnputil a SAJÁT példányra írt telepítést (`installed on device: PCI\VEN_10EC&DEV_8168&SUBSYS_81681849&REV_15\139E6D006B9C000000`), a váltás újraindítás után történt; most `bind_unchanged_note` megkülönbözteti (csak napló, a végeredményt nem érintette).
  - Bluetooth: `rtkfilter.inf` 1.9.1051.3012 (2024-02-26, TP-LINK CORPORATION PTE. LTD.) → katalógus 1.9.1038.3023 (2026-07-30, TP-Link Systems Inc.): dátum szerint újabb, verzióban kisebb; szabályszerű döntés, hatása ismeretlen.
- (Történeti, a kimenetel előtt írva:) Hogy a LAN-szakadást a 10.74 → 10.79.50.1003 csere okozza-e, és a PUBG-hiba mikor/melyik driver mellett jött, NINCS bizonyítva.
- **2026-12-05, REPO-lag (a felhasználó közlése):** a REPO (Steam, online) „full laggolt” a Dóra_PC-n; a játék újraindítása megszüntette. Driver-bizonyíték NEM: a gépen semmit nem mértünk.
- **2026-12-16, mérés: törli-e a `pnputil /remove-device` a törölt driver után megmaradó eszköz-beállításokat?** (a felhasználó kérdése: *„csak a drivert toroljuk attol a beallitasok megmaradhatnak”*; feltétel: *„ha 100%-ig jó megoldás … akkor rakjuk bele”*). Élőben, emelt jogon a fejlesztő gépén, az NVIDIA HDMI-hangon (`HDAUDIO\FUNC_01&VEN_10DE&DEV_00AF…\5&1A09356E&0&0001`), jelölő-értékekkel: `/remove-device` rc=0 → az `Enum\<példány>` kulcs teljesen eltűnt (a `Device Parameters` jelölővel együtt); a `/scan-devices` után a driver-kulcs (`Class\{4d36e96c…}\0002`) UGYANAZZAL a számmal, de a jelölő NÉLKÜL jött vissza (új, tiszta kulcs); az eszköz 15 mp alatt `OK`. A hangvégpontok: a régiek egy része „nincs jelen” (536870916) állapotban MARADT, és ÚJ végpont-GUID-ok keletkeztek (pl. `{03ce52a4…}`, `{83fbce36…}`), vagyis az új példány nem örökli a régi végpont `FxProperties`-ét. A végpont `Properties` kulcsába a jelölőt nem sikerült beírni (csendben elmaradt): ezt az ágat a GUID-csere bizonyítja, nem jelölő. A többi (Realtek, Sound Blaster) végpont érintetlen. **Terepi ellenbizonyíték, hogy a fix mostani törlése (`/delete-driver /uninstall`) NEM távolítja el a csomópontot:** a Dóra_PC halott `FxProperties`-e és a HidHide eszköz-szintű (`Enum\…`) szűrője is túlélte. **~~Döntés: NEM került a termékbe.~~ VISSZAVONVA ugyanaznap (lent: a tiszta lap a termékben).** Az eredeti indoklás: (1) A két ismert maradék-fajtát (`audiofx_core`, `filters_core`) már célzott takarító kezeli, a `remove-device` egyikre sem hoz bizonyított többletet (az osztály-szintű szűrőre nem is hat). (2) A 100%-os feltétel nem teljesül: a chipset-csomagok PCI-hidakat/gyökérportokat is kötnek, egy ilyen csomópont eltávolítása a gyerekeit (akár a rendszerlemez NVMe-jét) is viszi; hálókártyánál új hálózati példány jön (fix IP, hálózati profil elvész). Ezek közül egyiket sem mértük. **Második mérés, gyártói alkalmazással (Razer Basilisk V3 X + Razer Synapse, `USB\VID_1532&PID_00B9&MI_02\7&2D56565&5&0002`, `oem4.inf`):** ugyanaz az eredmény a Windows oldalán (az `Enum` kulcs eltűnt, a driver-kulcs `…\0010` jelölő nélkül jött vissza, a gyerek `HID\…MI_02` billentyűzet-csatoló is visszajött, 15 mp alatt `OK`), a Synapse 5732 beállítás-fájljából (`%LOCALAPPDATA%\Razer`, `%ProgramData%\Razer`) a mérés óta 0 módosult: a gyártói alkalmazás beállításaihoz az eszköz eltávolítása nem nyúl (a Synapse nem futott, az újra-ráírást nem mértük). Ha egyszer mégis kell: csak levél-csomópont (nincs gyereke), nem a boot-láncon, nem tároló/firmware, és előtte ezek mérése.
- **2026-12-16, A TISZTA LAP A TERMÉKBEN (explicit user decision, szó szerint: *„ÍGY VAN minden letezo eszközt amit az 1 katt fix TÖRÖLT azt újrakötünk utána MINDET”*, *„ujrakötjük a halokartyat is minden esetben … a bluetoothot is itt nincs kerdes legyen tiszta clean az egesz gép!!!!!!!!”*; a cél: *„a hardveres rész legyen tiszta es egyenlo a driverek szempontjabol a … szuz windowsszal”*).** A fenti (2) aggály a célzott változatban nem áll: csak az az eszköz kerül bele, aminek a kötött INF-jét a fix MOST törölte (a chipset PCI-hídjai a fejlesztő gépén `pci.inf`/`machine.inf`-en futnak, nem kerülnek bele), és a rendszerlemez lánca példány szerint kimarad. Élő lista a fejlesztő gépén (csak olvasva, `enumerate_device_nodes` + `_collect_boot_path_protection`): 23 third-party driverű eszköz; a lánc (WD SN580 → NVMe-vezérlő → PCIe-port → gyökér) egyik eleme sem third-party. Az első javaslatom („csak gyerek nélküli”) a Realtek-hangot, az NVIDIA-hangot, a GPU-t, a Razert és a Bluetooth-t is kihagyta volna - a gyerekek (hangvégpont, monitor, HID-csatoló) a Windows által újra létrehozott eszközök (mérve: NVIDIA-hang, Razer). A szellemeszköz-takarítás a driver nélkül maradt virtuális (ROOT) eszközöket NEM viszi (`ghost_core`: csak `Present -eq $false`, a ROOT-eszköz jelen lévő marad, hibakóddal) - ezeket a tiszta lap veszi ki. NEM mérve: a teljes lista élő eltávolítása + újraindítás (GPU, chipset, LAN, Bluetooth visszajövetele, a párosítások sorsa); a végső teszt egy valódi fix.

**A 2 le nem jött napló** (Dóra_PC, `2026-11-29_15-18…build443.log.gz` és `2026-11-28_20-33…build442.log.gz`): mindkettő pontosan 120 mp után `The read operation timed out` (`_default_http`, `timeout=120`), a többi 7 napló 2–4 mp alatt jött le. Az ok NINCS megállapítva (a méretük nem látszik a naplóban); kódot nem változtattunk.

### HidHide: a törölt szűrő-driver osztály-bejegyzése vitte el a billentyűzetet (2026-12-05, Build 450, a fejlesztő ASRock B450M Pro4 gépe)

**A tünet:** a felhasználó saját gépén 1 kattintásos fix. A láb (00:05:59) újraindult, a B láb (00:06:44–00:07:57) törölte a 24 third-party csomagot és újraindult; a 3. indulásnál a bejelentkező képernyőn sem a billentyűzet, sem az egér nem működött, a jelszót nem lehetett beírni, a lánc (a folytató feladat bejelentkezéskor indul) megállt. A felhasználó egy másik Windowsra bootolt (ugyanaz a gép, D:/E: lemezek), onnan néztük meg.

**Mért, a fixelt Windows offline regisztrációs adatbázisából (`E:\Windows\System32\config\SYSTEM`, `reg load`, ControlSet001):**
```
{745a17a0-74d3-11d0-b6fe-00a0c90f57da} [HIDClass]      UpperFilters = HidHide
{05f5cfe2-4733-4950-a6bb-07aad01a3a84} [XboxComposite] UpperFilters = HidHide
{d61ca365-5af4-4486-998b-9db4734c6ca3} [XnaComposite]  UpperFilters = HidHide
Services\HidHide -> NEM LÉTEZIK;  E:\Windows\System32\drivers\HidHide.sys -> MEGVAN (2022-06-27)
```
Minden más osztály-szűrő élő szolgáltatásra mutatott (`partmgr`, `EhStorClass`, `kbdclass`, `mouclass`, `ksthunk`, `scfilter`, `volsnap`, `fvevol`, `iorate`, `rdyboost`, `WpdUpFltr`).

**A setupapi (a törlés pillanata, `setupapi.dev.20261205_000747.log`, 00:07:46):** `Delete Driver Package: oem6.inf` → `Unable to stop service 'HidHide'. Error = 0x0000041C` / `Reboot required to stop service 'HidHide'.` / `Deleted service 'HidHide'.` / `Failed to delete driver configuration key 'HidHide_Device'. Error = 0x00000005`. Az osztály `UpperFilters`-éről egy szó sincs: se a pnputil, se a Windows nem takarítja.

**A program látta, de nem vette ki:** a törlés előtti besorolás: `oem6.inf: HASZNÁLATBAN - Jelenlévő eszköz használja: Nefarius HidHide Device; Fut a kernel-szolgáltatása: HidHide; Szűrő-driverként be van jegyezve … hidhide; Egy most is telepített program tette fel: HidHide`.

**Miért most először, ~20 korábbi fix után:** a fixelt Windows `setupapi.dev*.log`-jai (2026-07-28-tól) szerint a HidHide-ot 2026-10-14 20:10-kor rakta fel a Nefarius telepítője (`nefconw.exe --install-driver`); csomag-törlés napra bontva: július 462, augusztus ~267, szeptember ~110, október (14. után) 1, november 0, december 5. 24. A HidHide felkerülése óta ez volt az első fix ezen a Windowson.

**A gép helyreállítása (a másik Windowsból, a felhasználó UAC-jóváhagyásával):** a három `UpperFilters` értékből a halott `HidHide` kivéve (mindhárom egyelemű volt → érték törölve), visszaolvasva üres; hive leválasztva. Utána a fixelt Windows elindult, a lánc végigért.

**A JAVÍTÁS: `app/filters_core.py`** (`clean_dead_class_filters`, tiszta döntés: `select_dead`). Halott = a `Services\<név>` kulcs nincs meg, VAGY `DeleteFlag` = 1. **Élőben mérve emelt jogon (a fejlesztő gépén, kamu szolgáltatással és kamu, eszköz nélküli osztállyal, utána mindkettő eltávolítva):** egy nyitott handle mellett `DeleteService`-szel törölt szolgáltatás kulcsa megmarad, `DeleteFlag = 1` (ez a HidHide helyzete a takarítás pillanatában, mert a driver futott); `_service_state` → `dead`; a kamu osztály `UpperFilters = [DVHalottSzuro, kbdclass]`, `LowerFilters = [DVJeloltSzuro]` → utána `UpperFilters = [kbdclass]`, a `LowerFilters` érték törölve; a gép minden más osztályának szűrő-listája bájtra azonos (előtte/utána pillanatkép); a handle zárása után a kamu szolgáltatás eltűnt. Az osztálykulcs ACL-je: `BUILTIN\Administrators: FullControl`. **A hiányzó `.sys` szándékosan NEM jel** (a HidHide.sys a törlés után is ott volt; egy rosszul olvasott `ImagePath` egy élő `fvevol`/`partmgr` kivételével a gépet indíthatatlanná tenné). Hívók: `_reboot_or_cancel` (minden láncos újraindítás; bukásnál nincs újraindítás), a záró újrakötés két kényszerű újraindítása, a Driverek nézet törlése (élő rendszeren; bukásnál a kért újraindítás elmarad). Tesztek: `tests/test_field_1205.py` (a lánc- és a kézi törlés-tesztek a javítás nélküli `autofix.py`/`drivers.py`-n elbuknak).

~~**NEM mérve / NEM kezelve:** eszköz-szintű (`Enum\…\UpperFilters`) halott szűrő (… az `Enum` kulcsot a rendszergazda nem írhatja közvetlenül); offline lemez törlése (`dism /Image`) utáni takarítás.~~ **VISSZAVONVA ugyanaznap** — a felhasználó: *„ez most kajak félmunkát végzel? … ha offline törlök drivereket egy másik gépen, akkor előfordulhat ez?”*. Igen, előfordulhatott; az „Enum nem írható” állítás mérés nélküli feltételezés volt, és hamis. **Saját hibám:** a hiányzó részt felsoroltam ahelyett, hogy megcsináltam volna (CLAUDE.md 18. fejezet).

**A kiterjesztés (2026-12-05, explicit user decision: *„csinald meg”*):**
- **Mérve:** egy eszközpéldány-kulcs (`Enum\HID\VID_046D&PID_C534&MI_00\8&2dd85851&0&0000`) és az `Enum` gyökér ACL-je: `BUILTIN\Administrators: FullControl` — a rendszergazda írhatja. Az eszköz-szintű szűrő valós példa ezen a gépen: `Enum\USB\VID_0B05&PID_190E\00E04C239987` (ASUS USB-BT500) `LowerFilters = RtkBtFilter` (a csomag törlésekor ez is halottá válhat). A teljes olvasás (17 osztály + 197 eszközpéldány, a `Get-PnpDevice` is 197-et ad) 0,008 mp, nem rendszergazdaként is 0 olvasási hiba.
- **`clean_dead_filters(base=…)`** most az osztályokat ÉS minden `Enum\<busz>\<azonosító>\<példány>` kulcsot nézi; a döntés ugyanaz (`Services\<név>` hiányzik / `DeleteFlag`=1).
- **Másik Windows** (`clean_offline_dead_filters(run, target_root)`): `reg load HKLM\DV_OFFLINE_SYSTEM <lemez>\Windows\System32\config\SYSTEM` → a `Select\Current` vezérlőkészletében ugyanez → `reg unload` (`finally`, 5 próba); egy korábbról ottmaradt betöltést előbb leválaszt; ha nem tölthető be / nem olvasható → `None` + „⚠️ NEM ellenőrizhető” (3. elv). A Driverek nézet a másik Windowsról törlés után ezt hívja (`success > 0`), a futó gépen a `clean_dead_filters`-t; WinPE-ből is.
- **Élő próba emelt jogon (a felhasználó gépén, eldobható adaton, utána minden visszaállítva és visszaolvasva):** (A) futó gép: kamu osztály `UpperFilters=[DVHalott1, kbdclass]` + egy NEM jelenlévő eszköz (`Enum\BTHENUM\{0000111E-…}_LOCALMFG&005D\…`, „Forcell Master Pro”) `LowerFilters=[DVHalott2]` → a takarítás után az osztályban `[kbdclass]`, az eszköz értéke törölve, minden más bejegyzés azonos → RENDBEN. (B) „másik Windows”: a gép SYSTEM-hive-jának másolata (`reg save`, 16 347 136 bájt) a scratchpadben, Windows-lemez szerkezetben, bele kamu osztály + eszköz halott szűrővel → a valódi `clean_offline_dead_filters` → a másolatban csak a két halott név tűnt el, minden más azonos, a futó gép registryje érintetlen, a hive leválasztva → RENDBEN. Az első próba „HIBA”-t írt, de a hiba a próbaszkriptben volt: a Windows az eszköz kulcsát kisbetűvel tárolja (`{0000111e-…}_LOCALMFG&005d`), a PnP-azonosító nagybetűs, és a szkript kis/nagybetű-érzékenyen hasonlított; a termék mindkét esetben helyesen dolgozott.
- **Tesztek (a szűrő-rész):** `tests/test_field_1205.py`: eszköz-szintű bejegyzés (a BT-adapter élő adatával), a másik Windows hive-ja (betöltés, `ControlSet002`, mindig leválaszt, betöltési hiba = `None`), a Driverek nézet a másik Windowsnál az offline függvényt hívja a lemez gyökerével; a hívó-tesztek a javítás nélküli kódon elbuknak.

### Ugyanennek a futásnak (Build 450, 2026-12-05, 00:05–00:51) a teljes átnézése — három további hiba

A lánc végigért (`A FOLYAMAT SIKERESEN BEFEJEZŐDÖTT!` 00:51:53), 11 driver települt, hibakódos eszköz nem maradt, regresszió nincs (`[REGRESSZIO] Nincs olyan eszköz…`), a hangeffekt-takarítás 40 végponton 0 halottat talált. A hardver-driverek a fix előttivel AZONOS verzióval jöttek vissza (a futás első DISM-listája vs. `pnputil /enum-drivers` a végén): `amdgpio2` 2.2.0.137, `amdgpio3` 3.0.5.0, `amdinterface` 2.0.0.29, `amdpcidev` 1.0.0.90, `amdpsp` 5.46.0.0, `nv_dispig` 32.0.16.1088, `nvhda` 1.4.5.7, `hdxasrok` 6.0.9136.1, `rt640x64` 10.79.50.1003, `rtkfilter` 1.9.1038.3001, `rz00b9dev` 6.2.9200.16547; a `voiceclarityep_audio_component` újabb lett (1.0.4.7057 → 1.0.4.55794). A katalógus körönként 12–20-szor korlátozott (233–236 keresés), az ütemező kivárta, „nem ellenőrizhető” kulcs nem maradt. A WU 11 + 7 ajánlata mind elszámolva (elavult / katalógus újabb / telepítve). NEM jöttek vissza (szándékos működés, a „Szoftveres driverek megtartása” ki volt kapcsolva): HidHide, ViGEm, PawnIO, TeamViewer virtuális monitor, PS VR2, Creative USB-hang (nem volt bedugva), az Xbox-szolgáltatás két drivere. A felhasználó kérésére (*„ezt a 3 hibát javítsd ki”*) javítva:

1. **Hamis óra-állítás.** A napló (`[AUTOFIX-IDŐ] … a rendszeróra elállítódott, a rés BECSÜLT értéke 19 mp`) és a záró sor (`… a rendszeróra a lánc közben elállítódott …`) tényként állította, holott az óra-kapu minden láb elején ±3 mp eltérést mért (`[AUTOFIX-ÓRA] mód=leg, állapot=ok, eltérés=3.37`); a 18 perces rés (00:07:57 → 00:25:51, uptime 19 mp) a bejelentkezésnél elakadt gépen, a másik Windowsban töltött idő volt. Az ok nem tudható: most mindkét lehetőséget megnevezi (óraugrás / a gép közben ki volt kapcsolva, többször indult, másik rendszert futtatott). `ClockGapWordingTest`.
2. **„Az eszköz működik” bizonyíték nélkül.** `synthgpdriver.inf` (XBOX, HIDClass, eszköze: „XBOX Synthetic Gamepad Bus”, `SWD\SYNTHETICGAMEPADENUM\SYNTHETICGAMEPAD0`) és `xboxsyntheticdeviceext.inf` (XBOX, Extension) a „gyártó MÁSIK csomagja került fel … az eszköz működik” alá került, mert a gyártónév-egyezés (`XBOX` ~ `Xbox`) a Gaming Services `xvdd.inf`/`gameflt.inf`-jére illett; a drvowner szerint mindkettő az `xboxservice` programé, és a gamepad a fix után NINCS a gépben (`Get-PnpDevice`: „Synthetic Gamepad”, Present=False). Most a törlés előtti pillanatkép csomagonként feljegyzi a jelenlévő eszközök példány-azonosítóit (`device_ids`, az eszközfából) és a programot (`program`, a teljes használat-besorolásból: `collect_driver_usage(full=True)`); a jelentés a programé csomagot és azt, aminek az eszköze sem azonosító, sem név szerint nincs jelen, a „NEM került vissza” csoportba teszi. Az azonosító a név mellett azért kell, mert a név driverenként változhat (egy működő, átnevezett eszköz így nem lesz hamis „eltűnt”). `ReplacedNeedsEvidenceTest`.
3. **A lezáró láb újra keresett.** A 00:35-ös láb teljes kereséssel 0-t talált → ülepítő újraindítás; a 00:44-es láb ugyanazt végigkereste (WU 0 találat, katalógus 236 keresés, 20 korlátozott, ~7,5 perc, 0 eredmény), pedig a kód megjegyzése szerint „a visszatérő láb `settle_done`-t lát, és egyenesen a lezárásra megy” - a döntés a láb VÉGÉN volt, a keresés eredménye pedig nem élte túl az újraindítást. Most az ülepítés `settle_search_complete`-et ír (a keresés teljes volt-e), és a következő láb ennek igaz értékénél nem keres; hiányos keresés után (ott az ülepítő újraindítás egyben újrapróba) igen. `SettleLegNoSecondSearchTest`.

A három javítás tesztjei egy scratch-másolaton, a javítások kikapcsolásával elbuknak (5 teszt), a két őr-teszt (olvashatatlan eszközfa, hiányos keresés) mindkét változaton átmegy. Az eszközfa-olvasók élőben (csak olvasva): 13 `oemNN.inf` jelenlévő eszközzel, 173 jelenlévő példány, a gamepad nincs köztük. **NEM mérve:** egy teljes 1 kattintásos fix-futás ezekkel a javításokkal (a felhasználó buildje után).

