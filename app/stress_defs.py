"""Stabilitás Teszt konstansok: eszközlista, kill-lista, dialógus-kattintási szekvenciák,
Linpack prompt-script, RAM-opciók, energiagazdálkodási beállítás-lista."""

# === AUTO-IMPORTS ===
from app.ramtest_core import RAMTEST_TOOLS
# === /AUTO-IMPORTS ===



# Stress Teszt / Szervíz Programok: egyenként is indítható programok, kulcs ->
# (megjelenített név, a stresstools.zip-ben keresett fájlnév-változatok). Egy fájlnév-
# bejegyzés lehet pontos név VAGY fnmatch-minta ('*'/'?' joker, pl. a GPU-Z exe-je
# verziószámot hordoz a nevében: GPU-Z.2.68.0.exe) - lásd _find_stress_tool_exes.
# Egy eszköz jelenléte a ZIP-től függ - ha nincs benne, a keresés futásidőben
# "nem található" hibát ad, ami nem kódhiba.
STRESS_TOOLS = {
    'furmark': ('FurMark', ['furmark.exe']),
    'prime95': ('Prime95', ['prime95.exe']),
    'linpack': ('Linpack Xtreme', ['linpackxtreme.exe', 'linpack.exe']),
    # A lista SORRENDJE itt prioritás: a 64 bites verziót preferáljuk, a 32 bites csak
    # akkor indul, ha nincs 64 bites az extracted mappában (lásd _find_stress_tool_exes).
    'hwinfo': ('HWiNFO64', ['hwinfo64.exe', 'hwinfo32.exe']),
    # 2026-10-26: a RAM TEST programjai egyenként is indíthatók (kártya).
    **RAMTEST_TOOLS,
    # 2026-10-30, Szervízprogramok könyvtára (explicit user decision): a többi program a
    # Sergei Strelec WinPE csomagjaiból jön, egyenként (app/toollib_core.py: forrás és
    # csomag). Kikerült: NVIDIA Profile Inspector (a GPU-Z, a ZenTimings és 2026-12-23-án a
    # Thaiphoon Burner a felhasználó kérésére visszakerült, a régi zipből).
    'hdsentinel': ('HD Sentinel', ['hdsentinel.exe']),
    'cpuz': ('CPU-Z', ['cpuz_x64.exe', 'cpuz.exe']),
    'gpuz': ('GPU-Z', ['gpu-z*.exe', 'gpuz*.exe']),
    'zentimings': ('ZenTimings', ['zentimings.exe']),
    'thaiphoon': ('Thaiphoon Burner', ['thaiphoon.exe']),
    'aida64': ('AIDA64', ['aida64.exe']),
    'occt': ('OCCT', ['occt.exe']),
    'ismylcdok': ('IsMyLcdOK', ['ismylcdok_x64.exe', 'ismylcdok.exe']),
    'dismpp': ('Dism++', ['dism++x64.exe']),
    'partitionwizard': ('MiniTool Partition Wizard', ['partitionwizard.exe']),
    'macrium': ('Macrium Reflect 8', ['peagent.exe']),
    'treesize': ('TreeSize', ['treesize.exe']),
    'teracopy': ('TeraCopy', ['teracopy*.exe']),
    'totalcmd': ('Total Commander', ['tcrun64.exe']),
    'rustdesk': ('RustDesk', ['rustdesk*.exe']),
    'bluescreenview': ('BlueScreenView', ['bluescreenview.exe']),
    'wlu': ('Windows Login Unlocker', ['wlu_x64.exe', 'wlu_x86.exe']),
}

# Amelyik eszköz indításakor érdemes a képernyő-kikapcsolást/alvó módot letiltani
# (_lock_power_for_stress): a hosszan futó terhelők és monitorok. A gyors infó-eszközöknél
# (CPU-Z, GPU-Z, ZenTimings, Profile Inspector) NEM nyúlunk az energiagazdálkodáshoz -
# feleslegesen tiltaná le az alvó módot a program következő indításáig.
STRESS_POWER_LOCK_KEYS = ['furmark', 'prime95', 'linpack', 'hwinfo', 'hdsentinel', 'tm5', 'ycruncher', 'hcimemtest', 'occt']

# Egy automatizálási lépés időkorlátja másodpercben: ennyit várunk egy dialógus/gomb
# megjelenésére (_find_pid_window_with_child_text), a Linpack konzolablakára és minden
# egyes konzol-promptjára (_auto_answer_console). Korábban 60 mp volt, de terepen egy
# ERŐS gépen is mértünk már 56 mp-et (FurMark GO gomb, 4 program egyszerre indult) - egy
# lassú, dual-core + HDD-s gépen ez simán túlcsúszik a 60 mp-en, és az automatizálás
# feladta, a program ott ült a beállító képernyőjén. A 180 mp-nek nincs hátránya: ez csak
# FELSŐ korlát, normál esetben a lépések pár mp alatt teljesülnek, a várakozás pedig
# esemény-vezérelt (pollozás), nem fix késleltetés.
STRESS_STEP_TIMEOUT = 180

# Konzolos program (Linpack) prompt-várásának ABSZOLÚT plafonja. A STRESS_STEP_TIMEOUT ott
# a "mozdulatlanság" mérőórája: minden képernyő-változásnál újraindul, mert amíg a konzol
# rajzol, addig a program dolgozik. Terepen (friss/klónozott Win11 24H2+, 2026-07) a Linpack
# az induláskor észlelte, hogy hiányzik a WMIC (opcionális feature lett), és DISM-mel maga
# telepítette - a százalékos csík percekig kúszott, a fix 180 mp lejárt, és az automatizálás
# feladta egy tökéletesen dolgozó program alatt. Ez a plafon csak a VALÓDI végtelen
# várakozást vágja el (pl. egy magától pörgő kimenet, ami sosem ér promptig).
CONSOLE_PROMPT_MAX_WAIT = 900

# "A konzol egy BILLENTYŰRE vár, de nem arra a promptra, amit mi keresünk" eset feloldása
# (_auto_answer_console). Ugyanabból a terepi futásból: a Linpack a hiányzó WMIC miatt egy
# "Press any key to continue . . ." sorral állt meg MÉG A MENÜ ELŐTT, és onnantól semmi nem
# történt - a mi scriptünk a 'select an action' promptra várt, ami sosem jött volna el
# magától. Ha a képernyő CONSOLE_UNBLOCK_AFTER mp-ig mozdulatlan ÉS az utolsó sorok egy
# ilyen "nyomj egy gombot" markert mutatnak (ami nem a most várt prompt), küldünk egy
# Entert - pontosan azt, amit a felhasználó tenne. Legfeljebb CONSOLE_UNBLOCK_MAX-szor, hogy
# egy félreértett képernyőn se kezdjünk vaktában billentyűket szórni.
CONSOLE_UNBLOCK_MARKERS = ('press any key', 'nyomjon meg egy', 'nyomj meg egy')
CONSOLE_UNBLOCK_AFTER = 15
CONSOLE_UNBLOCK_MAX = 3

# Meddig várjuk az ablak-elrendezésnél, hogy egy program a betöltő/elemző képernyője helyett
# a VALÓDI főablakát mutassa (_find_main_window_for_pid), és mely címek árulkodnak arról,
# hogy még csak az átmeneti splash van kint. Terepen (2026-07) a HWiNFO64 a szenzor-
# felderítés alatt (~20-60 mp) csak egy "Elemzés..." dialógust mutat, a főablaka pedig még
# láthatatlan: az egyik futásnál emiatt EGYÁLTALÁN nem találtunk ablakot ("nem található
# ablak a pozicionáláshoz"), a másiknál pedig a program a kis "Elemzés..." dialógust
# helyezte a jobb-alsó negyedbe a szenzor-ablak helyett.
STRESS_MAIN_WINDOW_WAIT = 90
STRESS_SPLASH_TITLE_MARKERS = ('elemzés', 'analy', 'betölt', 'loading', 'please wait',
                               'starting', 'indítás...')

# A "CPU + Memória + GPU teszt" (korábban "Stress teszt indítása") gomb (start_stress_tests - az egyetlen AUTOMATIZÁLT út:
# dialógus-nyomkodás + 4 részre osztott ablak-elrendezés) csak ezeket a valódi
# terhelés-generáló teszteket indítja - a többi program (HD Sentinel, CPU-Z, GPU-Z,
# ZenTimings, NVIDIA Profile Inspector) csak egyenként (start_stress_tool) érhető el,
# ott viszont SEMMILYEN automatizálás nincs (kifejezett felhasználói kérés).
STRESS_TOOLS_BULK = ['furmark', 'prime95', 'linpack', 'hwinfo']

# Ezek EGYENKÉNT is 1:1 a tömeges indítás beállításaival indulnak (STRESS_TOOL_ARGS,
# STRESS_CLICK_SEQUENCES, Linpack menü), a portable csomagból; ablak-elrendezés nélkül
# (explicit user decision, 2026-11-03: "100%ig UGYAN AZOKKAL a beallitasokkal"). A fenti
# "egyenként nincs automatizálás" csak a többi programra igaz.
STRESS_SINGLE_AS_BULK = ['furmark', 'prime95', 'linpack']

# ---------------------------------------------------------------------------
# PARANCSSORI KAPCSOLÓK A TÖMEGES INDÍTÁSHOZ (explicit felhasználói kérés, 2026-07-31)
# ---------------------------------------------------------------------------
# A "CPU + Memória + GPU teszt" (start_stress_tests) és a STRESS_SINGLE_AS_BULK programjainak egyenkénti
# indítása (start_stress_tool, 2026-11-03) használja. A Benchmark nézet FurMark-kártyája (launch_bench_tool)
# kapcsoló nélkül indít: ott a felhasználó maga állít be mindent.
#
# FurMark: 4K + 8x MSAA + Xtreme burn-in, vagyis a lehető legdurvább terhelés.
#
# A FELBONTÁS ITT SZÁNDÉKOSAN NAGYOBB, MINT A BENCHMARKNÁL (1024x768) - ne "egységesítsd"
# vissza. Mérve (2026-07-31, lásd a benchmark_defs.py mérési blokkját): az ablakos FurMark a
# képernyőnél nagyobb képet nem renderel, a kért 4K-ból egy 1080p monitoron ~1924x1061 lesz.
# A BENCHMARKNÁL ez végzetes lenne, mert ott a gépeket kell összehasonlítani, és így a
# monitor méretétől függne az eredmény - ezért ott kicsi, mindenhol elférő méret kell.
# ITT viszont nincs mit összehasonlítani, csak égetni: a "vágja a saját kijelzőjéhez"
# viselkedés éppen azt jelenti, hogy minden gépen a lehető LEGNAGYOBB képet rendereli.
# A mintavétel (MSAA) ezért jön a benchmark_defs-ből, a méret viszont itt van megadva.
# AMIBEN MÉG KÜLÖNBÖZIK a benchmark parancsától, és mindkettő szándékos:
#   - /run_mode=2 (stability test / burn-in) a /benchmark helyett, és NINCS /max_time:
#     a stressz-teszt addig fut, amíg a felhasználó le nem állítja (nincs időkorlát).
#   - NINCS /log_score: a stressz-futás nem mérés, és nem szabad beleírnia a FurMark
#     pontszám-fájljába, amit a Benchmark nézet parseol (a benchmark ugyan mtime szerint
#     szűr, de a legtisztább, ha ide nem is kerül bejegyzés).
# ELLENŐRIZENDŐ ÉLESBEN: a Geeks3D dokumentáció szerint a /max_time alapértéke 60000 ms, de
# az a BENCHMARK hossza; a README szerint a burn-in "runs until the user presses the ESC key".
# Ha a terepen mégis leállna magától kb. egy perc után, akkor kell ide egy explicit
# "végtelen" kapcsoló (a program saját startup_options.xml-jében ez a
# time_based_benchmark="0" + max_time="0" páros).
from app.benchmark_defs import FURMARK_MSAA as _FM_MSAA

# A stressz-teszt FurMark felbontása: 4K-t kérünk, hogy minden gépen a kijelzője adta
# maximumot rendereljen (lásd a fenti indoklást - ez NEM a benchmark felbontása).
STRESS_FURMARK_WIDTH = 3840
STRESS_FURMARK_HEIGHT = 2160

STRESS_TOOL_ARGS = {
    'furmark': ['/nogui', '/run_mode=2',
                f'/width={STRESS_FURMARK_WIDTH}', f'/height={STRESS_FURMARK_HEIGHT}',
                f'/msaa={_FM_MSAA}', '/xtreme_burning',
                '/disable_catalyst_warning', '/nomenubar'],
}

# A felületen megjelenő leírás a tömeges indításhoz (egy forrásból, mint a benchmarknál).
STRESS_FURMARK_LABEL = (f'{STRESS_FURMARK_WIDTH}×{STRESS_FURMARK_HEIGHT} · {_FM_MSAA}× MSAA · '
                        f'Xtreme burn-in · időkorlát nélkül')

# A "Minden teszt bezárása" (stop_stress_tests) által név szerint is kilövendő programok -
# biztonsági háló arra az esetre, ha egy folyamatot nem az általunk eltárolt PID-fa alól
# indítottak (pl. UAC 'runas' út, ahol nincs PID-ünk, vagy kézzel indított példány). A
# Linpack tényleges terhelő motorja (linpack_amd64/intel64) és az opcionális HWMonitor a
# Linpack.exe gyerekfolyamatai - a PID-fa kilövése normál esetben elviszi őket, ez itt
# csak tartalék.
STRESS_KILL_IMAGES = [
    'furmark.exe', 'prime95.exe',
    'linpack.exe', 'linpackxtreme.exe', 'linpack_amd64.exe', 'linpack_intel64.exe',
    'linpack_amd32.exe', 'linpack_intel32.exe', 'HWMonitor_x64.exe',
    'hwinfo64.exe', 'hwinfo32.exe',
    'hdsentinel.exe', 'hdsentinel_x64.exe', 'hdsentinel64.exe',
    # A taskkill /IM elfogadja a '*' jokert - a CPU-Z exe-neve verziófüggő lehet.
    'cpuz*', 'gpu-z*', 'zentimings.exe', 'occt.exe', 'Thaiphoon.exe',
    # RAM TEST (app/gui/ramtest.py) - a "Minden teszt bezárása" ezeket is lelövi.
    'TM5.exe', 'y-cruncher.exe', 'memtest.exe',
]


# Új indítás ELŐTT bezárt, már futó példányok (2026-12-24). A piros gombnál a saját négy programja:
# egy második megnyomásnál különben minden duplán futna. A RAM TEST-nél minden, ami a memóriát vagy a
# CPU-t foglalja: mellettük csak a maradék RAM-ot tesztelné, és a hiba oka sem lenne egyértelmű. A
# HWiNFO ott maradhat (csak figyel).
STRESS_PRE_KILL_IMAGES = ['furmark.exe', 'prime95.exe', 'linpack*', 'hwinfo64.exe', 'hwinfo32.exe']
RAMTEST_PRE_KILL_IMAGES = ['furmark.exe', 'prime95.exe', 'linpack*', 'occt.exe', 'cinebench*', 'heaven*',
                           'TM5.exe', 'y-cruncher.exe', 'memtest.exe']

# Ami a Linpack konzolján azt jelenti, hogy a teszt nem fut (terepen, 2026-10-30): (szövegrészlet, magyarázat).
LINPACK_STOPPED_MARKERS = [('not enough memory', 'nem kapott elég memóriát'),
                           ('hardware failure detected', 'hibát jelzett (Hardware failure detected)')]


# Linpack Xtreme RAM-választó menüjének opciói (a program konzolos menüjéből, sorrendben):
# (menüpont szám, GB). Az automatizálás a rendszer teljes RAM-jához a legnagyobb ide illő
# (<= a ténylegesen meglévő RAM) opciót választja - lásd _pick_linpack_ram_option().
LINPACK_RAM_OPTIONS = [(1, 2), (2, 4), (3, 6), (4, 8), (5, 10), (6, 14), (7, 30)]


# GUI programok indítás utáni, egymást követő dialógusablakainak automatikus végignyomkodása
# (lásd _auto_click_sequence). Egy lépés lehet egyetlen felirat, alternatívák listája
# (localizált feliratokhoz - pl. HWiNFO a rendszer nyelvén jelenik meg, "Indítás" vagy "Start"),
# vagy egy dict az alábbi kulcsokkal:
#   'labels':        felirat(ok), amelyik gombot meg kell nyomni
#   'skip_if_found': ha a keresés közben nem a 'labels', hanem ezek egyike kerül elő, a lépés
#                    kattintás nélkül KIMARAD - a Prime95 miatt kell: a GIMPS üdvözlő ("Just
#                    Stress Testing") CSAK a legelső indításkor jelenik meg, a gomb megnyomása
#                    után a prime.txt-be írt StressTester=1 miatt minden további indítás
#                    egyből a "Run a Torture Test" dialógussal (Small FFTs rádiógomb) kezdődik
#   'optional':      ha a lépés dialógusa a saját timeoutján belül nem jelenik meg, az NEM
#                    hiba - a lépés kimarad, a sorozat nem szakad meg
#   'timeout':       a lépés saját keresési időkorlátja mp-ben (alapértelmezés: STRESS_STEP_TIMEOUT)
#   'exact':         csak TELJES felirat-egyezés számít (rövid feliratoknál - 'OK', 'Igen' -
#                    véd a részleges hamis találatoktól, pl. 'ventilátorok' vége 'ok')
STRESS_CLICK_SEQUENCES = {
    # FurMark: a tömeges indítás 2026-07-31 óta /nogui-val megy (lásd STRESS_TOOL_ARGS), tehát
    # NINCS beállító-ablak, amin a 'GPU stress test' gombot kellene megnyomni - az a lépés
    # kikerült. A "*** CAUTION ***" figyelmeztetés OPCIONÁLIS lépésként bent marad: a Benchmark
    # nézet /nogui-s futásai alapján fel sem jön (különben ott sem születne pontszám felügyelet
    # nélkül), de ha egy FurMark-verzió mégis kirakja, ne álljon meg tőle a stressz-teszt. Rövid
    # időkorláttal, hogy a hiánya ne késleltesse az ablakrendezést.
    'furmark': [{'labels': ['GO'], 'optional': True, 'timeout': 20, 'exact': True}],
    'prime95': [
        # A skip_if_found a torture-dialógust ismeri fel (a Small FFTs rádiógomb rajta van).
        {'labels': ['Just Stress Testing'], 'skip_if_found': ['small ffts (tests l1/l2/l3']},  # GIMPS üdvözlő (csak első indításkor)
        # SMALL FFTs (2026-10-30, explicit user decision; a 2026-10-26-i Blend visszavonva): a
        # Blend a RAM ~87%-át kérte (`TortureMem`), és a Linpack kétszer "not enough memory"-val
        # állt le, egy 14 GB / 40 GB-os elosztással is (a Linpack a menüje UTÁN foglal, a Prime95
        # addigra elvitte). A Small FFTs a gyorsítótárban dolgozik: maximális CPU-hő, a memóriát
        # a Linpack és a RAM TEST teszteli.
        'small ffts (tests l1/l2/l3',  # torture test típus rádiógomb
        'OK',
    ],
    'hwinfo': [
        ['Indítás', 'Start'],  # a HWiNFO64.INI SensorsOnly=1 már kiválasztja a módot
        # Indítás után a HWiNFO még feldobhat egy ablakot: terepen (debug leltárból
        # azonosítva) ez a "HWiNFO® 64 Update" frissítés-értesítő volt, aminek a gombja
        # 'Bezárás'/'Close' - de más megerősítő popup (OK/Igen/Yes gombbal) is előfordulhat.
        # Ha 20 mp-en belül megjelenik ezek egyike, lenyomjuk; ha nem, a lépés hang nélkül
        # kimarad. (Az INI-be írt CheckForUpdate=0 elvileg magát az update-ablakot is
        # letiltja - ez a lépés a biztonsági háló, ha az INI-kulcsot nem venné figyelembe.)
        {'labels': ['OK', 'Igen', 'Yes', 'Bezárás', 'Close'], 'optional': True, 'timeout': 20, 'exact': True},
    ],
}

# A HWiNFO KÉSŐN (a fenti 20 mp után, a szenzor-felderítés végén) feldobott ablakai, amiket az
# elrendezés közben is megnyomunk (_press_late_popup). A „Bezárás/Close” csak a frissítés-értesítőn
# számít (címe terepen: "HWiNFO® 64 Update", a CheckForUpdate=0 ellenére is feljött): a szenzor-ablakon
# lévő azonos feliratú gomb magát a figyelőt zárná be.
HWINFO_POPUP_LABELS = ['OK', 'Igen', 'Yes']
HWINFO_UPDATE_LABELS = ['Bezárás', 'Close']
HWINFO_UPDATE_TITLES = ('update', 'friss')

# A Linpack Xtreme v1.1.8 indító-batch-e (a Linpack.exe futás közben a %TEMP%-be bontja ki)
# az elején `wmic os get version`-nel ellenőrzi a WMIC-et, és ha nincs (Win11 24H2+: opcionális
# szolgáltatás lett), "Required Windows component WMIC not found" + pause, utána
# `DISM /Online /Add-Capability /CapabilityName:WMIC~~~~` a WU-ról, bukásnál újra és újra.
# Ez a terepen percekig tartott, vagy el sem készült. A batch a `wmic`-et név szerint hívja,
# és a Linpack mappája a Linpack folyamat PATH-jának ELEJÉN áll (_prepare_linpack_wmic) -> a
# mellé írt wmic.cmd MINDIG ezt a pótlékot futtatja (akkor is, ha a gépen van valódi WMIC:
# így minden gépen ugyanaz az út), telepítés, internet és várakozás nélkül. A szálszámot a batch THREADS*CPUS-ként számolja, ezért a pótlék a valódi
# WMIC-hez hasonlóan foglalatonként ad értéket (CIM); csak a CIM-lekérdezés bukásakor esik
# vissza a %NUMBER_OF_PROCESSORS% (összes szál) + 1 foglalat párra.
LINPACK_WMIC_SHIM = r'''@echo off
rem DriverVarazslo: WMIC-potlek a Linpack Xtreme inditojahoz (app/stress_defs.py, LINPACK_WMIC_SHIM).
rem A Linpack batch-e csak ezt a 4 lekerdezest hasznalja: os get version, cpu get NumberOfCores,
rem computersystem get NumberOfProcessors, cpu get NumberOfLogicalProcessors.
setlocal
if /i "%~1"=="os" (echo Version& ver& exit /b 0)
set "WCLASS="
if /i "%~1"=="cpu" set "WCLASS=Win32_Processor"
if /i "%~1"=="computersystem" set "WCLASS=Win32_ComputerSystem"
if not defined WCLASS exit /b 1
echo %~3
powershell -NoProfile -NonInteractive -Command "Get-CimInstance %WCLASS% -ErrorAction Stop | ForEach-Object { $_.%~3 }" 2>nul && exit /b 0
if /i "%~3"=="NumberOfProcessors" (echo 1) else (echo %NUMBER_OF_PROCESSORS%)
'''
LINPACK_WMIC_SHIM_NAME = 'wmic.cmd'

# A Linpack Xtreme v1.1.8 konzolos stressz-teszt menüjének (valódi gépen, a konzol
# képernyőpufferét kiolvasva ÉS a Linpack.exe-be csomagolt .bat forrását elemezve
# ellenőrzött) prompt-sorrendje: (prompt-részlet, válasz, kell-e Enter) hármasok.
# Az automatizálás (_auto_answer_console) minden válasz elküldése ELŐTT megvárja, hogy a
# hozzá tartozó prompt ténylegesen megjelenjen a konzol képernyőjén - vakon, fix időzítéssel
# gépelve egy leterhelt gépen (ahol a menü több mp késéssel jön elő) a válaszok rossz
# prompthoz érkeznek, és a teszt el sem indul.
#
# A "kell-e Enter" flag NEM opcionális finomság: a Linpack indítója egy .bat, amiben a
# menük/kérdések 'choice' paranccsal olvasnak (EGYETLEN billentyű, Enter nélkül), a
# futásszám viszont 'set /p'-vel (teljes sor Enterrel). Ha egy choice-os menünek Enterrel
# együtt küldjük a választ, a choice csak a billentyűt fogyasztja el, az Enter a konzol
# pufferében marad, és a következő 'set /p' üres sorként olvassa be -> a batch
# "if %RUNS% LSS 1" sora szintaktikai hibává válik, a cmd az EGÉSZ szkriptet megszakítja,
# és a Linpack ablaka szó nélkül eltűnik ~1 mp-cel a RAM-válasz után (valós gépen
# bizonyított, sokáig érthetetlen "összeomlás"). A RAM-opció válasza futásidőben kerül a
# listába (lásd _build_linpack_console_script). Üres válasz = csak Enter.
LINPACK_PROMPT_SCRIPT = [
    ('select an action', '2', False),            # főmenü (choice): 2 = Stress Test
    ('amount of ram', None, False),              # RAM-menü (choice): futásidőben kiválasztott opciószám
    ('number of times to run', '10000', True),   # futásszám (set /p!): gyakorlatilag "amíg le nem állítják"
    ('all available threads', 'Y', False),       # choice: minden szál használata
    ('disable sleep mode', 'N', False),          # choice: alvó módot az app maga tiltja (_lock_power_for_stress)
    ('hwmonitor', 'N', False),                   # choice: CPUID HWMonitor nem kell, fut a HWiNFO
    ('press any key', '', True),                 # pause: Enter, ezután indul a teszt
]



# Stabilitás Teszt közben letiltandó energiagazdálkodási beállítások (powercfg alias-ok -
# ezek a kulcsszavak nyelvfüggetlenek, minden Windows-nyelven ugyanígy kell megadni őket).
# SUB_VIDEO/VIDEOIDLE = kijelző kikapcsolása, SUB_SLEEP/STANDBYIDLE = alvó mód,
# SUB_SLEEP/HIBERNATEIDLE = hibernálás.
STRESS_POWER_SETTINGS = [('SUB_VIDEO', 'VIDEOIDLE'), ('SUB_SLEEP', 'STANDBYIDLE'), ('SUB_SLEEP', 'HIBERNATEIDLE')]
STRESS_POWER_REG_KEY = r"SOFTWARE\DriverVarazslo\StressPowerBackup"
