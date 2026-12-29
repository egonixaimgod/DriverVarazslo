"""DriverVarázsló GUI - Stress Teszt & Szervizprogramok: eszközök letöltése/indítása/leállítása,
energiagazdálkodás-zár. (A telepítés-funkció külön fájlban: app/gui/toolsinstall.py.)"""

# === AUTO-IMPORTS ===
import ctypes
import ctypes.wintypes
import fnmatch
import os
import subprocess
import threading
import time
import logging
import traceback
import winreg
import math
from app.common import _app_data_dir, DownloadCancelled
from app.common import download_with_cert_fallback
from app import benchmark_core, dlprogress_core, logupload_core, toollib_core
from app.benchmark_core import build_find_bench_tools_ps
from app.benchmark_core import parse_find_bench_tools_output
from app.powerplan_core import parse_setting_indexes
from app.powerplan_core import read_active_scheme
from app.stress_defs import LINPACK_STOPPED_MARKERS
from app.stress_defs import LINPACK_PROMPT_SCRIPT
from app.stress_defs import LINPACK_RAM_OPTIONS
from app.stress_defs import LINPACK_WMIC_SHIM
from app.stress_defs import LINPACK_WMIC_SHIM_NAME
from app.stress_defs import STRESS_CLICK_SEQUENCES
from app.stress_defs import STRESS_KILL_IMAGES
from app.stress_defs import STRESS_POWER_LOCK_KEYS
from app.stress_defs import STRESS_POWER_REG_KEY
from app.stress_defs import STRESS_POWER_SETTINGS
from app.stress_defs import STRESS_PRE_KILL_IMAGES
from app.stress_defs import STRESS_TOOLS
from app.stress_defs import STRESS_TOOLS_BULK
from app.stress_defs import STRESS_SINGLE_AS_BULK
from app.stress_defs import STRESS_TOOL_ARGS
from app.stress_defs import STRESS_FURMARK_LABEL
from app.win32 import HeldProcess
from app.win32 import SEE_MASK_NOCLOSEPROCESS
from app.win32 import SW_SHOWNORMAL
from app.win32 import _MEMORYSTATUSEX
from app.win32 import _SHELLEXECUTEINFOW
from app.win32 import process_running
# === /AUTO-IMPORTS ===


class GuiStressMixin:
    """Stress Teszt & Szervizprogramok: eszközök letöltése/indítása/leállítása, energiagazdálkodás-zár. A DriverToolApi része (összerakás: app/gui/api.py)."""

    # ================================================================
    # STABILITÁS TESZT - energiagazdálkodás (képernyő/alvó mód letiltása közben)
    # ================================================================
    def _query_power_setting(self, subgroup, setting, scheme='SCHEME_CURRENT'):
        """(ac_másodperc, dc_másodperc) lekérdezése egy powercfg alias-párra.

        A SUB_VIDEO/VIDEOIDLE stb. alias-kulcsszavak nyelvfüggetlenek, de a `powercfg
        /query` kimenetének felirat-szövegei lokalizáltak lehetnek - ezért nem szöveges
        mintára illesztünk, hanem a hexa értékeket POZÍCIÓ szerint vesszük: az UTOLSÓ kettő
        az AC és a DC (`powerplan_core.parse_setting_indexes`, közös).

        2026-10-12-ig az ELSŐ kettőt vettük - az viszont a "Minimum/Maximum Possible
        Setting" (élőben mérve: 0x00000000 és 0xffffffff), így egy stressz-teszt után a
        "visszaállítás" AC=0-t (soha) és DC=0xffffffff-et írt: a kijelző nem kapcsolt ki,
        a gép nem aludt el, tartósan."""
        try:
            res = self._run(['powercfg', '/query', scheme, subgroup, setting])
            ac, dc = parse_setting_indexes(res.stdout or '')
            if ac is not None:
                return ac, dc
            logging.warning(f"[STRESS_POWER] A(z) {subgroup}/{setting} értéke nem olvasható ki - nem mentjük.")
        except Exception as e:
            logging.warning(f"[STRESS_POWER] Lekérdezési hiba ({subgroup}/{setting}): {e}")
        return None, None

    def _set_power_setting(self, subgroup, setting, ac_seconds, dc_seconds, scheme='SCHEME_CURRENT'):
        self._run(['powercfg', '/setacvalueindex', scheme, subgroup, setting, str(ac_seconds)])
        self._run(['powercfg', '/setdcvalueindex', scheme, subgroup, setting, str(dc_seconds)])

    def _read_power_backup(self):
        """A registrybe mentett eredeti értékek ({név: érték}), vagy None, ha nincs mentés."""
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, STRESS_POWER_REG_KEY, 0, winreg.KEY_READ) as key:
                values, i = {}, 0
                while True:
                    try:
                        name, value, _ = winreg.EnumValue(key, i)
                    except OSError:
                        return values
                    values[name] = value
                    i += 1
        except FileNotFoundError:
            return None

    def _lock_power_for_stress(self):
        """Letiltja a kijelző kikapcsolását és az alvó/hibernálás módot (AC és DC is), amíg
        a stressz-teszt programok futnak - enélkül a gép/kijelző elalhatna egy hosszú, több
        órás stabilitás-teszt közben. Az EREDETI értékeket (csak ha még nincs korábbi
        mentés) elmentjük a registrybe, hogy leállításkor, kilépéskor vagy a program
        legközelebbi indításakor (_restore_power_after_stress) visszaállíthassuk őket.

        2026-12-24 óta a séma azonosítója is a mentésben van: az 1 kattintásos fix közben
        sémát vált, és a régi kód a mentett értékeket az ÉPPEN aktív (másik) sémába írta
        vissza, az eredeti pedig örökre „soha” maradt. Amit nem tudtunk kiolvasni, azt nem
        is nullázzuk, mert nem lenne mit visszaállítani."""
        try:
            scheme = read_active_scheme(self._run)[0] or 'SCHEME_CURRENT'
            saved = self._read_power_backup()
            if saved is not None and saved.get('SCHEME', scheme) != scheme:
                logging.info(f"[STRESS_POWER] A mentés egy másik energiasémáé ({saved.get('SCHEME')}), az aktív {scheme}: "
                             f"előbb visszaállítjuk, utána az újat mentjük.")
                self._restore_power_after_stress()
                saved = self._read_power_backup()
            if saved is None:
                saved = {'SCHEME': scheme}
                for subgroup, setting in STRESS_POWER_SETTINGS:
                    ac, dc = self._query_power_setting(subgroup, setting, scheme)
                    if ac is not None and dc is not None:
                        saved[f'{subgroup}_{setting}_AC'], saved[f'{subgroup}_{setting}_DC'] = ac, dc
                with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, STRESS_POWER_REG_KEY, 0, winreg.KEY_WRITE) as key:
                    for name, value in saved.items():
                        winreg.SetValueEx(key, name, 0, winreg.REG_SZ if name == 'SCHEME' else winreg.REG_DWORD, value)
                logging.info(f"[STRESS_POWER] Eredeti energiagazdálkodási beállítások elmentve: {saved}")

            for subgroup, setting in STRESS_POWER_SETTINGS:
                if f'{subgroup}_{setting}_AC' in saved and f'{subgroup}_{setting}_DC' in saved:
                    self._set_power_setting(subgroup, setting, 0, 0, scheme)
                else:
                    logging.warning(f"[STRESS_POWER] {subgroup}/{setting}: az eredeti értéke nem ismert, ezért nem nyúlunk hozzá.")
            self._run(['powercfg', '/setactive', 'SCHEME_CURRENT'])
            logging.info("[STRESS_POWER] Képernyő-kikapcsolás és alvó mód letiltva a stressz teszt idejére.")
        except Exception as e:
            logging.warning(f"[STRESS_POWER] Letiltási hiba: {e}")

    def _restore_power_after_stress(self):
        """Leállításkor, kilépéskor és a program indulásakor hívva: ha elmentettük az eredeti
        energiagazdálkodási értékeket, visszaállítjuk őket ABBA a sémába, amelyikből jöttek,
        majd töröljük a mentést, hogy egy következő stressz teszt friss eredeti állapotot
        mentsen el (ne egy már egyszer nullázott értéket)."""
        try:
            values = self._read_power_backup()
            if values is None:
                return
            scheme = values.get('SCHEME', 'SCHEME_CURRENT')   # 2026-12-24 előtti mentésben nincs
            restored_any = False
            for subgroup, setting in STRESS_POWER_SETTINGS:
                ac = values.get(f'{subgroup}_{setting}_AC')
                dc = values.get(f'{subgroup}_{setting}_DC')
                if (ac, dc) == (0, 0xFFFFFFFF):
                    # Egy 2026-10-12 előtti build HIBÁS mentése (a "Minimum/Maximum Possible
                    # Setting" került el AC/DC helyett, lásd _query_power_setting) - ezt nem írjuk
                    # vissza, a jelenlegi érték marad.
                    logging.warning(f"[STRESS_POWER] A(z) {subgroup}/{setting} mentett értéke egy régi build "
                                    f"hibás mentése (0 / 0xFFFFFFFF) - nem állítjuk vissza, kézzel ellenőrizendő "
                                    f"(Energiagazdálkodási beállítások).")
                    continue
                if ac is not None and dc is not None:
                    self._set_power_setting(subgroup, setting, ac, dc, scheme)
                    restored_any = True
            if restored_any:
                self._run(['powercfg', '/setactive', 'SCHEME_CURRENT'])
                logging.info("[STRESS_POWER] Eredeti energiagazdálkodási beállítások visszaállítva.")

            try:
                winreg.DeleteKey(winreg.HKEY_LOCAL_MACHINE, STRESS_POWER_REG_KEY)
            except Exception as e:
                logging.debug(f"[STRESS_POWER] Mentett powercfg-kulcs törlése kihagyva (nem is létezett?): {e}")
        except Exception as e:
            logging.warning(f"[STRESS_POWER] Visszaállítási hiba: {e}")

    def _running_stress_tools(self, keys):
        """Az általunk indított, a `keys`-ben lévő programok közül amelyik még fut. Amiről nem
        tudjuk (nincs PID-je, vagy nem kérdezhető le), az futónak számít."""
        return [k for k, pid in self._stress_pids.items()
                if k in keys and pid and (pid < 0 or process_running(pid) is not False)]

    def _restore_power_if_idle(self):
        """Energia-zár feloldása, ha már egyetlen olyan program sem fut, ami miatt kellett."""
        running = self._running_stress_tools(STRESS_POWER_LOCK_KEYS)
        if running:
            logging.info(f"[STRESS_POWER] A zár marad, még fut: {', '.join(running)}")
        else:
            self._restore_power_after_stress()

    # ================================================================
    # Futó tesztprogramok: PID-ek tartása, keresése, leállítása
    # ================================================================
    def _hold_process(self, pid, obj):
        """Nyitva tartja a folyamat handle-jét (Popen / HeldProcess), hogy a Windows ne adja ki újra
        a PID-et: egy későbbi `taskkill /PID` így nem lőhet le idegen programot."""
        if getattr(self, '_stress_held', None) is None:
            self._stress_held = {}
        self._stress_held[pid] = obj

    def _release_process(self, pid):
        (getattr(self, '_stress_held', None) or {}).pop(pid, None)

    def _heavy_test_blocked(self, task):
        """True + látható hiba a `task` folyamatablakában, ha más feladat vagy a benchmark fut (egy
        toasttól a már megnyitott ablak örökre várna)."""
        busy = getattr(self, '_task_busy', None)
        if not busy and getattr(self, '_bench_auto_running', False):
            busy = 'benchmark'
        if not busy:
            return False
        logging.warning(f"[STRESSTOOLS] {task} elutasítva: már fut: {busy}")
        self.emit('task_error', {'task': task, 'error': f'Már fut egy másik művelet ({busy}), várd meg, amíg befejeződik!'})
        return True

    def _find_running_tools(self, patterns):
        """A megadott képnevek (`x.exe`, `x*`) futó példányai: [(név, pid)], vagy None, ha a lista nem
        olvasható ki (ez NEM azt jelenti, hogy semmi nem fut)."""
        names = [p.lower().removesuffix('.exe') for p in patterns]
        res = self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command',
                         build_find_bench_tools_ps(names)], timeout=60)
        parsed = parse_find_bench_tools_output(res.stdout or '', skip_pids=[os.getpid()])
        if not parsed['ok']:
            logging.warning(f"[STRESSTOOLS] A futó programok listája nem olvasható (kód: {res.returncode}): "
                            f"{(res.stdout or '')[-200:]!r}")
            return None
        return parsed['found']

    def _kill_running_tools(self, patterns, tag='STRESSTOOLS'):
        """A minták futó példányainak leállítása PID szerint. Visszaad: a leállítani kért nevek."""
        found = self._find_running_tools(patterns) or []
        for name, pid in found:
            logging.info(f"[{tag}] Már futó program leállítása: {name} (pid={pid})")
            self._run(['taskkill', '/F', '/T', '/PID', str(pid)], ok_codes=(0, 128))
        return sorted({name for name, _pid in found})

    def _find_stress_tool_exes(self, stress_dir, keys):
        """Megkeresi a kicsomagolt mappában a megadott STRESS_TOOLS kulcsokhoz tartozó
        exe-ket. Egy kulcson belül a STRESS_TOOLS[key][1] filenames-lista SORRENDJE
        prioritást jelent (pl. HWiNFO-nál előbb a 64, majd a 32 bites) - ezért nem az
        os.walk bejárási sorrendjében elsőként talált fájlt fogadjuk el, hanem a teljes
        bejárás után, kulcsonként, a legmagasabb prioritású (legkorábbi) filenames-
        bejegyzést választjuk ki az összes ténylegesen megtalált jelölt közül.
        Egy filenames-bejegyzés lehet pontos fájlnév vagy fnmatch-minta ('*'/'?') -
        utóbbi a verziószámot a nevükben hordozó exe-khez kell (pl. GPU-Z.2.68.0.exe)."""
        candidates = {key: {} for key in keys}
        for root, dirs, files in os.walk(stress_dir):
            for file in files:
                fl = file.lower()
                for key in keys:
                    for idx, pattern in enumerate(STRESS_TOOLS[key][1]):
                        if '*' in pattern or '?' in pattern:
                            matched = fnmatch.fnmatch(fl, pattern)
                        else:
                            matched = (fl == pattern)
                        if matched and idx not in candidates[key]:
                            candidates[key][idx] = os.path.join(root, file)

        found = {}
        for key in keys:
            found[key] = candidates[key][min(candidates[key])] if candidates[key] else None
        return found

    def _get_ram_gb(self):
        """(teljes, szabad) fizikai RAM GB-ban. A teljes felfelé kerekítve - a Windows a
        ténylegesen jelentett bájtszámot mindig a "reklámozott" kapacitás alatt adja
        vissza a hardver számára fenntartott tartomány miatt, pl. egy 8GB-os gép gyakran
        ~7.85 GB-ot jelent - felkerekítve ez helyesen 8-cá válik. A szabad érték kerekítés
        nélküli (tört GB). Hiba esetén (None, None)."""
        try:
            ctypes.windll.kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
            ctypes.windll.kernel32.GlobalMemoryStatusEx.restype = ctypes.wintypes.BOOL
            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return math.ceil(stat.ullTotalPhys / (1024 ** 3)), stat.ullAvailPhys / (1024 ** 3)
        except Exception as e:
            logging.warning(f"[STRESSTOOLS] RAM lekérdezési hiba: {e}")
        return None, None

    def _pick_linpack_ram_option(self, total_gb, avail_gb=None):
        """A LINPACK_RAM_OPTIONS közül a legnagyobb olyan opciót választja, ami a rendszer
        TELJES RAM-jába ("total_gb") belefér, ÉS - ha ismert - az éppen SZABAD memóriába
        ("avail_gb") is, ~1.5GB tartalékot hagyva. Az utóbbi korlát fontos: egy 12GB-os
        gépen a teljes RAM alapján "beleférne" a 10GB-os opció, de ha a Windows + a többi
        épp induló stressz-program mellett csak ~6GB szabad, a 10GB-os allokáció az egész
        gépet lapozásba fojtaná, és egyik teszt sem futna használhatóan."""
        if not total_gb:
            return 4  # ismeretlen RAM esetén biztonságos alapértelmezés (8GB opció)
        cap = total_gb
        if avail_gb:
            cap = min(cap, avail_gb - 1.5)
        best = LINPACK_RAM_OPTIONS[0][0]
        for opt_num, gb in LINPACK_RAM_OPTIONS:
            if gb <= cap:
                best = opt_num
        return best

    def _build_linpack_console_script(self):
        """Összeállítja a Linpack Xtreme konzolos indító menüjéhez tartozó (prompt-részlet,
        válasz) párokat a LINPACK_PROMPT_SCRIPT alapján, a RAM-menü válaszát a gép teljes
        ÉS szabad memóriájához illő opcióra cserélve (lásd _pick_linpack_ram_option)."""
        total_gb, avail_gb = self._get_ram_gb()
        ram_option = self._pick_linpack_ram_option(total_gb, avail_gb)
        avail_txt = f"{avail_gb:.1f}" if avail_gb else "?"
        logging.info(f"[STRESSTOOLS] Linpack RAM-automatizálás: teljes RAM={total_gb} GB, szabad={avail_txt} GB -> {ram_option}. opció")
        return [(prompt, str(ram_option) if answer is None else answer, needs_enter)
                for prompt, answer, needs_enter in LINPACK_PROMPT_SCRIPT]

    def _prepare_linpack_wmic(self, exe):
        """A Linpack mappájába írja a WMIC-pótlékot (LINPACK_WMIC_SHIM, lásd ott, miért), és
        visszaadja a Linpack folyamat környezetét: a mappája a PATH ELEJÉN. Csak a munkamappára
        nem építhetünk: ha a NoDefaultCurrentDirectoryInExePath be van állítva, a cmd nem keres
        ott (mérve). Minden indításkor újraírja, hogy egy régebbi változat ne maradjon ott.
        None = a pótlék nem írható ki, az örökölt környezet marad."""
        folder = os.path.dirname(exe)
        path = os.path.join(folder, LINPACK_WMIC_SHIM_NAME)
        real = os.path.exists(os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'wbem', 'WMIC.exe'))
        try:
            with open(path, 'w', encoding='ascii', newline='\r\n') as f:
                f.write(LINPACK_WMIC_SHIM)
        except Exception as e:
            logging.warning(f"[STRESSTOOLS] A Linpack WMIC-pótléka nem írható ki ({path}): {e} - "
                            f"a rendszer WMIC-je {'megvan' if real else 'HIÁNYZIK, a Linpack a saját DISM-telepítésébe kezd'}.")
            return None
        logging.info(f"[STRESSTOOLS] Linpack WMIC-pótlék kiírva: {path}, a mappa a Linpack PATH-jának elején "
                     f"(a rendszer saját WMIC-je {'megvan' if real else 'HIÁNYZIK'}; a Linpack mindkét esetben a pótlékot használja).")
        return dict(os.environ, PATH=folder + os.pathsep + os.environ.get('PATH', ''))

    def _launch_stress_exe(self, exe, display_name, console_script=None, click_sequence=None, thread_sink=None,
                           result_sink=None, result_key=None, args=None):
        """Egy stressz-teszt/monitor .exe elindítása, UAC-elutasítás (WinError 740, pl.
        HWiNFO64.exe requireAdministrator manifestje) esetén ShellExecuteExW-es 'runas'
        újrapróbálással. Visszaadási érték:
          - PID (pozitív int), ha sikerült elindítani és ismerjük a PID-jét - ez a normál
            (nem emelt) eset ÉS a 'runas' eset is: utóbbinál ShellExecuteExW-et
            SEE_MASK_NOCLOSEPROCESS maszkkal hívjuk (a sima ShellExecuteW nem adna vissza
            semmilyen handle-t/PID-et), a kapott hProcess-ből GetProcessId-vel kinyerjük a
            valódi PID-et, ugyanúgy, mint a nem emelt ágon,
          - -1, ha sikerült indítani 'runas'-sal, de a ShellExecuteExW mégsem adott vissza
            process handle-t (pl. AppCompat-tükrözés zajlik) - ilyenkor sem az ablak
            automatikus pozicionálása (lásd _position_stress_windows), sem a
            console_script/click_sequence automatizálás nem tud lefutni (nincs PID-ünk),
          - None, ha nem sikerült elindítani (az elutasított UAC-prompt is ez).
        A folyamat handle-je nyitva marad (_hold_process), amíg a teszteket be nem zárják.
        console_script: opcionális (prompt, válasz) párlista (pl. Linpack menüjéhez) - ha
        meg van adva, egy háttérszálon _auto_answer_console navigálja végig a program
        konzolos menüjét (lásd ott, miért SendInput-tal, nem stdin-átirányítással).
        click_sequence: opcionális lista (pl. FurMark: ['GPU stress test', 'GO'] - a
        beállító-ablak gombja, majd a rákövetkező figyelmeztető dialógus gombja) - ha meg
        van adva, egy háttérszálon _auto_click_sequence sorban megkeresi és BM_CLICK
        üzenettel megnyomja az egymás után megjelenő ablakok/dialógusok gombjait. Egy
        lépés lehet egyetlen felirat vagy alternatívák listája (localizált szövegekhez).
        A 'runas' ágon is lefut, amíg van valódi PID-ünk (lásd fent) - csak a ritka
        handle-hiány esetén marad ki.
        thread_sink: opcionális lista - ha meg van adva, az elindított automatizálási
        háttérszál belekerül, hogy a hívó (start_stress_tests) bevárhassa a dialógus-
        nyomkodás végét, MIELŐTT az ablakokat rendezné/minimalizálná.
        result_sink/result_key: opcionális dict + kulcs - az automatizálási szál
        befejezésekor result_sink[result_key] = True/False kerül bele (végigment-e a
        teljes kattintás-/gépelés-sorozat), ebből tudja a start_stress_tests a záró
        összegzésben kimutatni, melyik programnál kellhet kézi beállítás.
        args: opcionális parancssori kapcsolók listája (STRESS_TOOL_ARGS - jelenleg a
        FurMark 4K/8x MSAA/Xtreme burn-in indítása a tömeges úton). CSAK a tömeges indítás
        adja meg; az egyenkénti indítás szándékosan kapcsoló nélkül futtat, hogy a
        felhasználó maga állíthasson be mindent."""
        def _run_automation_safely(func, *args):
            # A háttérszál céljának védőrétege - ha bármi a try/except-eken KÍVÜL dobna
            # kivételt (pl. egy elgépelés egy jövőbeli módosításban), az itt látszódjon a
            # logban teljes traceback-kel, ne csendben tűnjön el egy daemon szálban.
            ok = False
            try:
                ok = bool(func(*args))
            except Exception as e:
                logging.error(f"[STRESSTOOLS-DEBUG] Automatizálási háttérszál ELSZÁLLT ({func.__name__}, args={args}): {e}")
                logging.error(traceback.format_exc())
            finally:
                if result_sink is not None and result_key is not None:
                    result_sink[result_key] = ok

        # A lenti 'runas'-ág (740) ezt az env-et nem kapja meg; a program emelt jogon fut, így a Linpack a Popen-ágon indul.
        env = self._prepare_linpack_wmic(exe) if os.path.basename(exe).lower() in STRESS_TOOLS['linpack'][1] else None
        cmd = [exe] + list(args or [])
        try:
            proc = subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_CONSOLE, cwd=os.path.dirname(exe), env=env)
            self._hold_process(proc.pid, proc)
            logging.info(f"[STRESSTOOLS] Elindítva: {display_name} ({subprocess.list2cmdline(cmd)}), pid={proc.pid}")
            auto_thread = None
            if console_script:
                auto_thread = threading.Thread(target=_run_automation_safely, args=(self._auto_answer_console, proc.pid, console_script), daemon=True, name=f"auto:{display_name}")
            elif click_sequence:
                auto_thread = threading.Thread(target=_run_automation_safely, args=(self._auto_click_sequence, proc.pid, click_sequence), daemon=True, name=f"auto:{display_name}")
            if auto_thread:
                auto_thread.start()
                if thread_sink is not None:
                    thread_sink.append(auto_thread)
            return proc.pid
        except OSError as e:
            if getattr(e, 'winerror', None) == 740:
                # ERROR_ELEVATION_REQUIRED - az exe manifestje requireAdministrator (pl.
                # HWiNFO64.exe), sima Popen nem tudja elindítani. ShellExecuteExW-et
                # SEE_MASK_NOCLOSEPROCESS maszkkal hívjuk (sima ShellExecuteW nem adna
                # vissza semmilyen handle-t/PID-et) - a kapott hProcess-ből GetProcessId-vel
                # kinyerjük a VALÓDI PID-et, hogy az indító-dialógus automatizálás (
                # console_script/click_sequence) ugyanúgy tudjon futni rá, mint egy nem
                # emelt szintű indításnál. Korábban itt sima ShellExecuteW volt és -1-et
                # adtunk vissza (nincs PID) - emiatt a HWiNFO-nál sosem indult el az
                # automata kattintás-szekvencia, a felhasználónak kézzel kellett nyomnia az
                # "Indítás" gombot.
                try:
                    sei = _SHELLEXECUTEINFOW()
                    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
                    sei.fMask = SEE_MASK_NOCLOSEPROCESS
                    sei.hwnd = None
                    sei.lpVerb = "runas"
                    sei.lpFile = exe
                    # A parancssori kapcsolók az emelt ágon is kellenek, különben a FurMark
                    # itt beállítások nélkül, a saját alapértelmezésével indulna el.
                    sei.lpParameters = subprocess.list2cmdline(list(args)) if args else None
                    sei.lpDirectory = os.path.dirname(exe)
                    sei.nShow = SW_SHOWNORMAL
                    sei.hInstApp = None

                    ok = ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei))
                    if not ok:
                        logging.error(f"[STRESSTOOLS] Indítási hiba (Admin) - {display_name} ({exe}): a ShellExecuteExW nem indította el (pl. elutasított UAC-prompt).")
                        return None
                    if not sei.hProcess:
                        logging.warning(f"[STRESSTOOLS] Elindítva (Admin): {display_name} ({exe}) - ShellExecuteExW nem adott vissza process handle-t (pl. AppCompat-tükrözés zajlik), automatizálás kimarad.")
                        return -1

                    real_pid = ctypes.windll.kernel32.GetProcessId(sei.hProcess)
                    self._hold_process(real_pid, HeldProcess(sei.hProcess))
                    logging.info(f"[STRESSTOOLS] Elindítva (Admin): {display_name} ({exe}), pid={real_pid}")

                    auto_thread = None
                    if console_script:
                        auto_thread = threading.Thread(target=_run_automation_safely, args=(self._auto_answer_console, real_pid, console_script), daemon=True, name=f"auto:{display_name}")
                    elif click_sequence:
                        auto_thread = threading.Thread(target=_run_automation_safely, args=(self._auto_click_sequence, real_pid, click_sequence), daemon=True, name=f"auto:{display_name}")
                    if auto_thread:
                        auto_thread.start()
                        if thread_sink is not None:
                            thread_sink.append(auto_thread)
                    return real_pid if real_pid else -1
                except Exception as e2:
                    logging.error(f"[STRESSTOOLS] Indítási hiba (Admin) - {display_name}: {e2}")
                    return None
            logging.error(f"[STRESSTOOLS] Indítási hiba - {display_name}: {e}")
            return None
        except Exception as e:
            logging.error(f"[STRESSTOOLS] Indítási hiba - {display_name}: {e}")
            return None

    def _download_stresstools(self, progress=None, keys=(), password='', before_download=None, cancelled=None):
        """A kért programok csomagjainak letöltése + kicsomagolása a közös gyökér alá
        (`toollib_core.cache_root`), csomagonként cache-elve. Visszatér a gyökérrel (a
        fájlkeresők - `_find_stress_tool_exes`, `find_bench_tool_exes`, `find_smartctl`,
        `_find_sumatra_exe` - ezt járják be), vagy None-nal, ha egy kért csomag nem jött le.

        2026-10-30 óta CSOMAGONKÉNT (explicit user decision): a régi 621 MB-os
        stresstools.zip helyett minden program saját zipje; `keys` a program-kulcsok
        (lásd `toollib_core.packages_for`). `password`: a Drive-on lévő (licences)
        csomagokhoz kell, a naplók letöltésével azonos jelszó; üresen a gépen megjegyzett
        jelszó megy, és egy beírt jelszót a sikeres Drive-letöltés után megjegyzünk.

        progress: opcionális callback(fázis, kész, összes) - fázis 'download' (bájtok, az
        összes lehet None) vagy 'extract' (fájldarab); egy `dlprogress_core.DownloadMeter` a
        program nevét és a nem mérhető szakaszokat is megkapja (`begin`/`note`). Az
        utolsó hiba oka a `self._toollib_last_error`-ban (a hívó ebből ír üzenetet).

        2026-12-21 óta a már letöltött csomagot is ELLENŐRIZZÜK (`toollib_core.package_intact`:
        minden fájl végigolvasva, a ZIP-ből készült ellenőrző listával összevetve); a sérült
        vagy ellenőrizhetetlen csomag magától újra letöltődik. `before_download`: opcionális
        callback({csomag: ok}), egyszer, a letöltés ELŐTT (a hívó ebből ír üzenetet).
        `cancelled`: opcionális, True = Mégse, a letöltés azonnal megáll (2026-12-29). Csak futó
        FELADATBÓL add át: az egyenkénti indításnál a megszakítás-jelző egy régi feladaté lehet."""
        import zipfile
        root = toollib_core.cache_root()
        pkgs = toollib_core.packages_for(keys)
        self._toollib_last_error = ''
        if not pkgs:
            self._toollib_last_error = 'nincs megadva letöltendő program'
            logging.error(f"[TOOLLIB] _download_stresstools: nincs csomag a kulcsokhoz ({keys!r})")
            return None
        dlprogress_core.begin(progress, toollib_core.PACKAGES[pkgs[0]][1])
        dlprogress_core.note(progress, 'check')
        status = {p: toollib_core.package_intact(root, p) for p in pkgs}
        missing = [p for p in pkgs if not status[p][0]]
        if not missing:
            return root
        logging.info("[TOOLLIB] Letöltendő csomagok: " + ', '.join(f"{p} ({status[p][1]})" for p in missing))
        if before_download:
            try:
                before_download({p: status[p][1] for p in missing})
            except Exception as cb_err:
                logging.warning(f"[TOOLLIB] before_download callback hiba (figyelmen kívül hagyva): {cb_err}")
        # Egyszerre több út is idekerülhet (egyenkénti indítás, telepítés): a lock nélkül
        # két szál ugyanabba a mappába csomagolna ki párhuzamosan.
        if self._stresstools_download_lock.locked():
            dlprogress_core.note(progress, 'wait')
        with self._stresstools_download_lock:
            self._remove_legacy_stresstools()
            toollib_core.sweep_damaged(root)
            os.makedirs(root, exist_ok=True)
            for n, pkg in enumerate(missing, 1):
                if cancelled and cancelled():
                    self._toollib_last_error = 'megszakítva'
                    return None
                dlprogress_core.begin(progress, toollib_core.PACKAGES[pkg][1], n, len(missing))
                if toollib_core.package_intact(root, pkg, log=False)[0]:
                    continue   # amíg a lockra vártunk, egy másik szál letöltötte
                dlprogress_core.note(progress, 'connect')
                zip_path = os.path.join(os.path.dirname(root), 'DV_' + toollib_core.zip_name(pkg))
                dest = toollib_core.package_dir(root, pkg)
                drive_post = drive_pw = None
                try:
                    if toollib_core.package_source(pkg) == toollib_core.SOURCE_DRIVE:
                        endpoint = benchmark_core.resolve_endpoint()
                        drive_post = lambda payload: logupload_core._post(self._run, endpoint, payload)
                        # Ha most nem írtak be jelszót, a gépen megjegyzett jelszó megy.
                        drive_pw = password or toollib_core.load_password()
                        fid, err = toollib_core.drive_file_id(drive_post, drive_pw, pkg)
                        if err:
                            if not password and 'jelsz' in err.lower():
                                # A megjegyzett jelszó már nem jó: ne ragadjon be, a következő
                                # próbánál a felület újra kérdez.
                                toollib_core.forget_password()
                            raise Exception(f"Drive: {err}")
                        url = toollib_core.drive_url(fid)
                    else:
                        url = toollib_core.github_url(pkg)
                    logging.info(f"[TOOLLIB] Csomag letöltése: {pkg} ({toollib_core.package_source(pkg)}) -> {dest}")
                    def dl_cb(done, total):
                        if cancelled and cancelled():
                            raise DownloadCancelled('megszakítva')
                        if progress:
                            progress('download', done, total)
                    try:
                        download_with_cert_fallback(self._run, url, zip_path, timeout=60, ps_timeout=600,
                                                    log_tag='TOOLLIB', progress_cb=dl_cb)
                        direct_ok = zipfile.is_zipfile(zip_path)
                        direct_err = '' if direct_ok else 'a letöltött fájl nem zip'
                    except DownloadCancelled:
                        raise
                    except Exception as dl_err:
                        if not drive_post:
                            raise
                        direct_ok, direct_err = False, str(dl_err)
                    if not direct_ok and drive_post:
                        # A Google megjelölte/nem osztja meg a fájlt (2026-11-10, hdsentinel.zip:
                        # HTTP 404) -> a szkripten át, darabokban, megosztás nélkül.
                        logging.warning(f"[TOOLLIB] {pkg}: a közvetlen Drive-letöltés nem ment ({direct_err}) "
                                        f"- darabolt letöltés a szkripten át.")
                        toollib_core.drive_download_chunks(drive_post, drive_pw, pkg, zip_path, dl_cb)
                    if not zipfile.is_zipfile(zip_path):
                        # A Drive megosztás nélkül egy HTML bejelentkező-oldalt ad 200-zal.
                        raise Exception("a letöltött fájl nem zip (Drive-on: a fájl nincs megosztva?)")
                    # A régi (félbemaradt/sérült) mappa NEM maradhat: a sérült fájlokra a
                    # kicsomagolás nem mindig tud ráírni (2026-12-21).
                    toollib_core.discard_dir(dest)
                    entries = {}
                    with zipfile.ZipFile(zip_path, 'r') as zf:
                        members = zf.infolist()
                        for i, member in enumerate(members):
                            out = zf.extract(member, dest)
                            if not member.is_dir():
                                entries[os.path.relpath(out, dest)] = (member.file_size, member.CRC)
                            if progress:
                                try:
                                    progress('extract', i + 1, len(members))
                                except Exception as cb_err:
                                    logging.debug(f"[TOOLLIB] extract progress hiba (figyelmen kívül hagyva): {cb_err}")
                    # Visszaolvasás: a kicsomagolt fájlok egyeznek-e a ZIP-pel. Csak ép csomag
                    # kap "kész" jelzőt.
                    dlprogress_core.note(progress, 'verify')
                    toollib_core.write_manifest(dest, entries)
                    problems = toollib_core.check_dir(dest)
                    if problems:
                        raise Exception(f"a kicsomagolt fájlok ellenőrzése nem sikerült "
                                        f"({toollib_core.summarize(problems)}) - a lemez hibás lehet "
                                        f"(chkdsk C: /f), vagy a vírusirtó vette ki/zárolta a fájlt")
                    toollib_core.mark_package_ready(root, pkg)
                    logging.info(f"[TOOLLIB] {pkg}: kész ({len(members)} fájl).")
                    if password and toollib_core.package_source(pkg) == toollib_core.SOURCE_DRIVE:
                        # A jelszó bizonyítottan jó (a Drive kiadta a fájlt): megjegyezzük.
                        toollib_core.save_password(password)
                except Exception as e:
                    self._toollib_last_error = f"{toollib_core.PACKAGES[pkg][1]}: {e}"
                    logging.error(f"[TOOLLIB] {pkg} letöltése/kicsomagolása nem sikerült: {e}")
                    return None
                finally:
                    # A zipet mindig töröljük - tele lemeznél (terepen látott [Errno 28]) a
                    # maradvány foglalná a helyet a következő próba elől.
                    try:
                        if os.path.exists(zip_path):
                            os.remove(zip_path)
                    except OSError as rm_err:
                        logging.warning(f"[TOOLLIB] A letöltött zip nem törölhető ({zip_path}): {rm_err}")
        return root

    def _download_notice(self, display_name):
        """`before_download` callback az egyenkénti indításhoz: egy toast, ha a meglévő példány
        sérült / ellenőrizhetetlen. Az első letöltésről a letöltés-kártya szól (2026-12-23)."""
        def notice(reasons):
            if any(r != 'nincs letöltve' for r in reasons.values()):
                self.emit('toast', {'type': 'warning', 'message':
                          f'🔧 {display_name}: a letöltött példány sérült vagy nem ellenőrizhető, újra letöltöm...'})
        return notice

    def _remove_legacy_stresstools(self):
        """A régi, egy-zipes cache (`DriverVarázsló_Stress`, kicsomagolva ~1,3 GB) törlése:
        az új buildek már nem használják. Csak a saját régi mappánkat töröljük."""
        legacy = os.path.join(os.path.dirname(toollib_core.cache_root()), toollib_core.LEGACY_CACHE_DIRNAME)
        if os.path.isdir(legacy):
            logging.info(f"[TOOLLIB] A régi stresstools-cache törlése: {legacy}")
            shutil_errors = []
            import shutil
            shutil.rmtree(legacy, onerror=lambda fn, p, ei: shutil_errors.append(f"{p}: {ei[1]}"))
            if shutil_errors:
                logging.warning(f"[TOOLLIB] A régi cache egy része bent maradt ({len(shutil_errors)} fájl): {shutil_errors[:3]}")

    def _task_dl_progress(self, task):
        """A csomagletöltés állapota a nyitott folyamatablakba: melyik program, hányadik, mennyi
        jött le, milyen gyorsan (közös mérő: `dlprogress_core`)."""
        return dlprogress_core.task(self.emit, task)

    def _ascii_tool_copy(self, exe):
        """A TestMem5 ANSI fájl-API-kkal dolgozik (CreateFileA, GetPrivateProfileStringA):
        ékezetes útvonalról ("...\\Temp\\DriverVarázsló_Stress\\...") nem találja a saját
        konfigját ("The configuration file specified on the command line was not found",
        terepen, Build 395). Ezért a mappáját a csupa ASCII <SystemDrive>\\DriverVarazslo alá
        másoljuk, és onnan indítjuk. ASCII útvonalnál (pl. telepített példány) nincs másolás."""
        if exe.isascii():
            return exe
        import shutil
        src = os.path.dirname(exe)
        dst = os.path.join(_app_data_dir(), os.path.basename(src))
        logging.info(f"[STRESSTOOLS] Nem ASCII útvonal, a program átmásolva: {src} -> {dst}")
        shutil.copytree(src, dst, dirs_exist_ok=True)
        return os.path.join(dst, os.path.basename(exe))

    def _stress_problem(self, key, pid):
        """Miért nem fut a már elindított teszt: rövid szöveg, vagy '' (fut, illetve nem eldönthető)."""
        if pid > 0 and process_running(pid) is False:
            return 'időközben kilépett'
        if key == 'linpack' and pid > 0:
            screen = (self._read_console_screen(pid) or '').lower()
            for marker, reason in LINPACK_STOPPED_MARKERS:
                if marker in screen:
                    return reason
        return ''

    def start_stress_tests(self):
        logging.info("[API] start_stress_tests()")
        if self._heavy_test_blocked('stress'):
            return
        self._stress_stop_requested = False

        def worker():
            pid_map = {}
            try:
                self.emit('task_start', {'task': 'stress', 'title': 'CPU + Memória + GPU teszt'})
                self._lock_power_for_stress()
                self.emit('task_progress', {'task': 'stress', 'log': '🌐 Tesztprogramok ellenőrzése, a hiányzók letöltése...', 'indeterminate': True})

                stress_dir = self._download_stresstools(progress=self._task_dl_progress('stress'), keys=STRESS_TOOLS_BULK)
                if not stress_dir:
                    raise Exception(f"a tesztprogramok letöltése nem sikerült: {self._toollib_last_error}")

                if not self._check_cancel():
                    closed = self._kill_running_tools(STRESS_PRE_KILL_IMAGES)
                    if closed:
                        self.emit('task_progress', {'task': 'stress', 'log': f'🧹 A már futó példányok bezárva, hogy semmi ne fusson duplán: {", ".join(closed)}'})
                    self.emit('task_progress', {'task': 'stress', 'log': '🔥 Programok rászabadítása a gépre...'})

                # Csak a STRESS_TOOLS_BULK-ban felsorolt (valódi terhelés-generáló) programok -
                # a HD Sentinel monitor kifejezett kérésre nincs benne a tömeges indításban.
                found = self._find_stress_tool_exes(stress_dir, STRESS_TOOLS_BULK)

                launched = 0
                auto_threads = []
                auto_results = {}  # kulcs -> végigment-e az automatizálás (a záró összegzéshez)
                for i, key in enumerate(STRESS_TOOLS_BULK):
                    if self._check_cancel():
                        break
                    display_name, _ = STRESS_TOOLS[key]
                    exe = found[key]
                    if exe and os.path.exists(exe):
                        if key == 'hwinfo':
                            try:
                                # CheckForUpdate=0: az indítás után felugró "HWiNFO Update"
                                # értesítő letiltása (ha a kulcsot nem venné figyelembe, a
                                # kattintás-szekvencia opcionális Bezárás-lépése a háló).
                                ini_path = os.path.join(os.path.dirname(exe), "HWiNFO64.INI")
                                with open(ini_path, "w") as f:
                                    f.write("[Settings]\nSensorsOnly=1\nCheckForUpdate=0\n")
                            except Exception as e:
                                logging.debug(f"[STRESSTOOLS] HWiNFO64.INI írása sikertelen (az update-értesítőt a kattintás-szekvencia kezeli): {e}")
                        console_script = self._build_linpack_console_script() if key == 'linpack' else None
                        click_sequence = STRESS_CLICK_SEQUENCES.get(key)
                        # Parancssori kapcsolók CSAK a tömeges úton (STRESS_TOOL_ARGS) - jelenleg
                        # a FurMark indul velük 4K / 8x MSAA / Xtreme burn-in, időkorlát nélkül.
                        tool_args = STRESS_TOOL_ARGS.get(key)
                        pid = self._launch_stress_exe(exe, display_name, console_script=console_script, click_sequence=click_sequence,
                                                      thread_sink=auto_threads, result_sink=auto_results, result_key=key,
                                                      args=tool_args)
                        if pid:
                            launched += 1
                            pid_map[key] = pid
                            self._stress_pids[key] = pid  # stop_stress_tests innen tudja, mit kell kilőni
                            if self._stress_stop_requested and pid > 0:
                                # Az „Összes teszt bezárása” épp ez alatt az indítás alatt jött: a
                                # leállító erről a PID-ről még nem tudhatott.
                                logging.info(f"[STRESSTOOLS] {display_name} (pid={pid}) a bezárás kérése közben indult el - leállítjuk.")
                                self._run(['taskkill', '/PID', str(pid), '/T', '/F'], ok_codes=(0, 128))
                                break
                            beall = f' ({STRESS_FURMARK_LABEL})' if key == 'furmark' else ''
                            self.emit('task_progress', {'task': 'stress', 'log': f'✅ Elindítva: {display_name}{beall}'})
                            if console_script:
                                self.emit('task_progress', {'task': 'stress', 'log': '  🤖 Linpack menü automatikus kitöltése elindult (RAM-választás + megerősítések).'})
                            if click_sequence:
                                self.emit('task_progress', {'task': 'stress', 'log': '  🤖 Indító dialógusok automatikus végignyomkodása elindult.'})
                        else:
                            self.emit('task_progress', {'task': 'stress', 'log': f'❌ Hiba indításnál: {display_name}'})
                    else:
                        self.emit('task_progress', {'task': 'stress', 'log': f'⚠️ Nem található a ZIP-ben: {display_name}'})
                    # Egymás után, ne egyszerre indítsuk a 4 programot - ha mind egy pillanatban
                    # próbál elindulni (GPU/CPU detektálás, ablak-létrehozás egyszerre), a gép
                    # erősen leterhelődhet, és ez akár fél perces késéseket okozhat a dialógusok
                    # megjelenésében (ezt debug logban is megfigyeltük).
                    if i < len(STRESS_TOOLS_BULK) - 1:
                        for _ in range(3):
                            if self._check_cancel():
                                break
                            time.sleep(1)

                # Az automatizálási háttérszálak (dialógus-nyomkodás, Linpack menü-kitöltés)
                # VÉGÉT várjuk meg, korábban itt fix 30 mp várakozás volt - az terepen az
                # automatizálás közepén sütött el: a _minimize_other_windows pont a még meg
                # nem válaszolt dialógusokat tette tálcára, a FurMark render-ablaka pedig még
                # nem is létezett, amikor a pozicionálás lefutott. A plafon (600 mp) csak
                # végszükség-fék, lassú (dual-core + HDD) gépekre méretezve: worst case a
                # Linpack minden promptja a STRESS_STEP_TIMEOUT-ig várhat; normál esetben a
                # szálak pár tíz mp alatt végeznek, egy elakadt lépés pedig a saját
                # timeoutja után magától feladja.
                still_running = []
                if launched > 0 and not self._check_cancel():
                    self.emit('task_progress', {'task': 'stress', 'log': '\n⏳ Várakozás, amíg az indító dialógusok automatikus végignyomkodása befejeződik...'})
                    join_deadline = time.monotonic() + 600
                    waited = 0
                    while time.monotonic() < join_deadline and any(t.is_alive() for t in auto_threads):
                        if self._check_cancel():
                            break
                        time.sleep(1)
                        waited += 1
                        if waited % 15 == 0:
                            running_names = [t.name.replace('auto:', '') for t in auto_threads if t.is_alive()]
                            self.emit('task_progress', {'task': 'stress', 'log': f'  ⏳ Még folyamatban: {", ".join(running_names)}...'})
                    still_running = [t.name.replace('auto:', '') for t in auto_threads if t.is_alive()]
                    if self._check_cancel():
                        self.emit('task_progress', {'task': 'stress', 'log': '❗ Ablak-elrendezés kihagyva (megszakítva).'})
                    elif still_running:
                        # Futó nyomkodás közben TILOS rendezni/minimalizálni: a fókusz-lopás
                        # pont a Linpack gépelését törné el, a minimalizálás pedig a még meg
                        # nem válaszolt dialógusokat tüntetné el (a régi fix-30 mp-es időzítő
                        # pont ezt a hibát okozta terepen). Ha a plafonig sem végeztek, a
                        # rendezés marad ki - az a kisebbik rossz.
                        self.emit('task_progress', {'task': 'stress', 'log': f'⚠️ Az automatikus nyomkodás nem fejeződött be nála: {", ".join(still_running)} - ablak-elrendezés kihagyva, nehogy a nyomkodás közben rendezzünk.'})
                    else:
                        # Rövid türelmi idő az UTOLSÓ kattintás után létrejövő végleges ablakoknak
                        # (pl. a FurMark render-ablaka a GO megnyomása után pár mp-cel jelenik
                        # meg). Rövid lehet: az automatizálási szálak a saját utolsó kattintásuk
                        # HATÁSÁT is bevárják (_verify_final_click), tehát mire ideérünk, a
                        # dialógusok bizonyítottan bezárultak - ez csak a fő ablakok megjelenési
                        # ideje, a felhasználói elvárás pedig az, hogy a nyomkodás után AZONNAL
                        # jöjjön a rendezés.
                        for _ in range(3):
                            if self._check_cancel():
                                break
                            time.sleep(1)
                        self.emit('task_progress', {'task': 'stress', 'log': '📐 Ablakok elrendezése...'})
                        self._position_stress_windows(pid_map, task_id='stress')

                # Záró összegzés: az elindult, de végig nem automatizált programokat név
                # szerint kimutatjuk - korábban a "Minden teszt elindult" csak a process-
                # indulást nézte, és egy dialógusán ottragadt program is sikernek látszott.
                if self._check_cancel():
                    fut = [STRESS_TOOLS[k][0] for k in self._running_stress_tools(pid_map)]
                    status = '🛑 Megszakítva.'
                    if self._stress_stop_requested:
                        status = '🛑 Megszakítva, a tesztprogramok bezárása folyamatban.'
                    elif fut:
                        status += f' Még fut: {", ".join(fut)} - az „Összes teszt bezárása” gomb állítja le.'
                    logging.info(f"[STRESSTOOLS] A tömeges indítás megszakítva; elindult: {list(pid_map)}, még fut: {fut}")
                    self.emit('task_complete', {'task': 'stress', 'status': status})
                    if not fut:
                        self._restore_power_if_idle()
                    return

                # A tényleges állapot dönt, nem az indítás: egy közben kilépett vagy leállt teszt nem siker.
                problems = {k: self._stress_problem(k, pid) for k, pid in pid_map.items()}
                problems = {k: why for k, why in problems.items() if why}
                for k, why in problems.items():
                    logging.warning(f"[STRESSTOOLS] {STRESS_TOOLS[k][0]} nem fut: {why} (pid={pid_map[k]})")
                    self.emit('task_progress', {'task': 'stress', 'log': f'❌ {STRESS_TOOLS[k][0]}: {why}.'})
                auto_failed = [STRESS_TOOLS[k][0] for k in STRESS_TOOLS_BULK
                               if k in pid_map and k not in problems and not auto_results.get(k)]
                if launched == len(STRESS_TOOLS_BULK) and not auto_failed and not problems:
                     self.emit('task_complete', {'task': 'stress', 'status': '👀 Mind a 4 teszt elindult, az indító beállítások automatikusan kitöltve. Égjen!'})
                elif launched > 0:
                     status = f'⚠️ {launched}/{len(STRESS_TOOLS_BULK)} program indult el.'
                     if problems:
                         status += ' Nem fut: ' + ', '.join(f'{STRESS_TOOLS[k][0]} ({why})' for k, why in problems.items()) + '.'
                     if auto_failed:
                         status += f' Kézi beállítás kellhet: {", ".join(auto_failed)} (az automatikus nyomkodás nem futott végig - részletek a naplóban).'
                     self.emit('task_complete', {'task': 'stress', 'status': status})
                else:
                     self.emit('task_complete', {'task': 'stress', 'status': '❌ Egyetlen program sem indult el.'})
                     self._restore_power_if_idle()

            except Exception as e:
                logging.error(f"[STRESSTOOLS] Stressz teszt hiba: {e}", exc_info=True)
                self.emit('task_error', {'task': 'stress', 'error': f'Hiba: {str(e)}'})
                if not pid_map:
                    self._restore_power_if_idle()

        self._safe_thread('stress', worker)

    def start_stress_tool(self, name, password=''):
        """Egyetlen szerviz-/teszt program elindítása (a Stress Teszt nézet program-
        kártyái hívják). Tudatosan NEM megy át a task_start/progress-modal rendszeren -
        egy gombnyomásra csendben induljon el, csak toast + (első letöltésnél) a sarokban
        álló letöltés-kártya ('dl_progress', app/dlprogress_core.py) tájékoztat.

        KIVÉTEL (explicit user decision, 2026-11-03): a STRESS_SINGLE_AS_BULK programjai
        (FurMark, Prime95, Linpack) 1:1 a tömeges indítás beállításaival indulnak (kapcsolók,
        kattintás-sorozat, Linpack menü), mindig a portable csomagból; ablak-elrendezés nincs.

        A többi programnál SZÁNDÉKOSAN NINCS SEMMILYEN AUTOMATIZÁLÁS (kifejezett
        felhasználói kérés, 2026-07): se dialógus-nyomkodás, se Linpack menü-kitöltés,
        se HWiNFO INI-írás, se ablak-pozicionálás - a program a saját beállító
        képernyőjével indul, mindent a felhasználó állít be. Az automatizált út KIZÁRÓLAG
        a start_stress_tests ("CPU + Memória + GPU teszt" (korábban "Stress teszt indítása") gomb). Ha a program korábban
        telepítésre került (install_service_tools), a telepített példány indul - így nem
        kell hozzá a temp-beli csomag (se letöltés); egyébként portable módban, a
        letöltött csomagból fut."""
        logging.info(f"[API] start_stress_tool({name})")
        info = STRESS_TOOLS.get(name)
        if not info:
            self.emit('toast', {'message': f'❌ Ismeretlen program: {name}', 'type': 'error'})
            return
        display_name, _ = info
        # Dupla kattintás (2026-12-29): amíg az első a csomagot ellenőrzi vagy letölti, a gomb csendben volt, és
        # a második kattintás két példányt indított. Az indulás UTÁN egy második példány szándékos (HCI MemTest).
        starting = self.__dict__.setdefault('_tools_starting', set())
        if name in starting:
            logging.info(f"[STRESSTOOLS] {display_name}: már indul, a második kattintás kihagyva.")
            self.emit('toast', {'message': f'⏳ {display_name} már indul, várj egy pillanatot.', 'type': 'info'})
            return
        starting.add(name)
        self.emit('tool_starting', {'key': name, 'busy': True})

        def ready():
            if name in starting:
                starting.discard(name)
                self.emit('tool_starting', {'key': name, 'busy': False})

        def worker():
            elindult = False
            try:
                # Infó-eszközöknél (CPU-Z, GPU-Z...) nem nyúlunk az energiagazdálkodáshoz.
                if name in STRESS_POWER_LOCK_KEYS:
                    self._lock_power_for_stress()

                # Telepített példány előnyben: nincs letöltés, a Program Files alól indul.
                # Kivétel a STRESS_SINGLE_AS_BULK: ugyanaz a portable példány kell, mint a
                # tömeges úton, különben egy más verzió/prime.txt más beállítással futna.
                exe_path = None if name in STRESS_SINGLE_AS_BULK else self._find_installed_tool_exe(name)
                if exe_path:
                    # 2026-12-21: a telepített példány is ellenőrizve indul; a sérült saját
                    # másolatot magától újratelepíti (`_checked_installed_exe`).
                    exe_path = self._checked_installed_exe(name, exe_path, password)
                if exe_path:
                    logging.info(f"[STRESSTOOLS] {display_name}: telepített példány indul: {exe_path}")
                else:
                    letoltes = dlprogress_core.card(self.emit, display_name)
                    try:
                        stress_dir = self._download_stresstools(progress=letoltes, keys=[name], password=password,
                                                                before_download=self._download_notice(display_name))
                    finally:
                        letoltes.close()
                    if not stress_dir:
                        self.emit('toast', {'message': f'❌ {display_name} letöltése nem sikerült: {self._toollib_last_error}', 'type': 'error'})
                        return

                    exe_path = self._find_stress_tool_exes(stress_dir, [name])[name]

                    if not exe_path or not os.path.exists(exe_path):
                        self.emit('toast', {'message': f'⚠️ {display_name} nem található a letöltött csomagban!', 'type': 'warning'})
                        return
                    if name == 'tm5':
                        exe_path = self._ascii_tool_copy(exe_path)

                    if name == 'hwinfo':
                        # Ha egy korábbi automatizált futás (start_stress_tests) beírta a
                        # SensorsOnly=1 INI-t a portable mappába, azt itt eltávolítjuk -
                        # egyenkénti indításnál a felhasználó maga választ módot. Csak a
                        # PONTOSAN általunk írt tartalmat töröljük, kézzel átírt INI-hez
                        # nem nyúlunk.
                        try:
                            ini_path = os.path.join(os.path.dirname(exe_path), "HWiNFO64.INI")
                            if os.path.exists(ini_path):
                                with open(ini_path, "r") as f:
                                    content = f.read()
                                if content == "[Settings]\nSensorsOnly=1\nCheckForUpdate=0\n":
                                    os.remove(ini_path)
                                    logging.info("[STRESSTOOLS] Automatizált futásból maradt HWiNFO64.INI eltávolítva (egyenkénti indítás, teljes kontroll a felhasználónál).")
                        except Exception as e:
                            logging.debug(f"[STRESSTOOLS] HWiNFO64.INI ellenőrzése/törlése sikertelen: {e}")

                if name in STRESS_SINGLE_AS_BULK:
                    # 1:1 a tömeges indítás beállításai (explicit user decision, 2026-11-03):
                    # ugyanaz a kapcsoló, kattintás-sorozat és Linpack menü-kitöltés.
                    auto_threads, auto_results = [], {}
                    logging.info(f"[STRESSTOOLS] {display_name}: egyenkénti indítás a tömeges teszt beállításaival.")
                    pid = self._launch_stress_exe(
                        exe_path, display_name,
                        console_script=self._build_linpack_console_script() if name == 'linpack' else None,
                        click_sequence=STRESS_CLICK_SEQUENCES.get(name), thread_sink=auto_threads,
                        result_sink=auto_results, result_key=name, args=STRESS_TOOL_ARGS.get(name))
                else:
                    auto_threads, auto_results = [], {}
                    pid = self._launch_stress_exe(exe_path, display_name)
                ready()
                if pid:
                    elindult = True
                    self._stress_pids[name] = pid  # stop_stress_tests innen tudja, mit kell kilőni (-1: nincs PID-je)
                    beall = f' ({STRESS_FURMARK_LABEL})' if name == 'furmark' else ''
                    self.emit('toast', {'message': f'✅ {display_name} elindítva{beall}!', 'type': 'success'})
                    for t in auto_threads:
                        t.join(600)  # ugyanaz a végszükség-plafon, mint a tömeges úton
                    if auto_threads and not auto_results.get(name):
                        logging.warning(f"[STRESSTOOLS] {display_name}: az automatikus beállítás nem futott végig (egyenkénti indítás).")
                        self.emit('toast', {'message': f'⚠️ {display_name}: az automatikus beállítás nem futott végig, kézi beállítás kellhet (részletek a naplóban).', 'type': 'warning'})
                else:
                    self.emit('toast', {'message': f'❌ Hiba a(z) {display_name} indításakor!', 'type': 'error'})
            except Exception as e:
                logging.error(f"[STRESSTOOLS] start_stress_tool hiba ({name}): {e}", exc_info=True)
                self.emit('toast', {'message': f'❌ Hiba: {e}', 'type': 'error'})
            finally:
                ready()
                # Terep (Z690, 2026-12-21): a Linpack `WinError 1392`-vel el sem indult, a képernyő
                # és az alvás mégis letiltva maradt.
                if not elindult and name in STRESS_POWER_LOCK_KEYS:
                    self._restore_power_if_idle()

        threading.Thread(target=worker, daemon=True, name="stress-tool").start()

    def stop_stress_tests(self):
        """Az ÖSSZES futó stressz-teszt/monitor program azonnali bezárása (a Stabilitás
        Teszt nézet és a stressz-folyamat modal piros gombja hívja). Két rétegben öl:
        (1) az általunk indított, eltárolt PID-ek teljes folyamatfája (taskkill /T - ez a
        Linpack cmd+linpack_engine gyerekeit is elviszi), (2) biztonsági hálóként a jól
        ismert programnevek szerint is (STRESS_KILL_IMAGES - pl. UAC 'runas' úton indított
        példány, ahol nincs PID-ünk). Végül visszaállítja a stressz-teszt által letiltott
        energiagazdálkodási beállításokat (képernyő-kikapcsolás/alvás), hiszen a tesztnek
        vége. Szándékosan nem megy át a _task_busy kapun: egy még futó (pl. ablakrendezésre
        váró) stressz-task mellett is azonnal működnie kell. A verdikt a visszaolvasás: ami
        3 kör után is fut, azt név szerint kiírjuk."""
        logging.info("[API] stop_stress_tests()")
        self._stress_stop_requested = True
        if self._task_busy in ('stress', 'ramtest'):
            # A futó láncnak is meg kell állnia, különben a következő programot indítaná.
            logging.info(f"[STRESSTOOLS] Futó feladat ({self._task_busy}): megszakítás kérve a bezárással együtt.")
            self._cancel_flag = True

        def worker():
            try:
                # ok_codes=(0, 128): a 128 a taskkill "nincs ilyen futó folyamat" kódja -
                # teljesen várt eset (a felhasználó közben bezárta a programot, vagy egy
                # korábbi, már befejezett indításból - pl. a Benchmark nézet Heaven-je -
                # maradt itt a PID). E nélkül minden leállítás WARNING-okat szórt a logba,
                # amitől a valódi anomáliák nehezebben szúrnak szemet.
                for key, pid in list(self._stress_pids.items()):
                    if pid and pid > 0:
                        self._run(['taskkill', '/PID', str(pid), '/T', '/F'], ok_codes=(0, 128))
                self._stress_pids, self._stress_held = {}, {}
                # Egyetlen taskkill hívás az összes ismert programnévre (a taskkill több
                # /IM kapcsolót is elfogad) - a "nem fut ilyen" esetek várható, ártalmatlan
                # hibakódot adnak, ezért nem egyenként hívjuk és nem is ellenőrizzük.
                image_args = []
                for image in STRESS_KILL_IMAGES:
                    image_args += ['/IM', image]
                self._run(['taskkill', '/F', '/T'] + image_args, ok_codes=(0, 128))
                left = None
                for kor in range(3):
                    if kor:
                        time.sleep(1)   # a leállás eltarthat egy pillanatig, vagy közben indult valami
                    left = self._find_running_tools(STRESS_KILL_IMAGES)
                    if not left:
                        break
                    for image, pid in left:
                        logging.info(f"[STRESSTOOLS] Még fut: {image} (pid={pid}) - leállítás ({kor + 1}. kör)")
                        self._run(['taskkill', '/F', '/T', '/PID', str(pid)], ok_codes=(0, 128))
                else:
                    left = self._find_running_tools(STRESS_KILL_IMAGES)
                try:
                    self._restore_power_after_stress()
                except Exception as e:
                    logging.warning(f"[STRESSTOOLS] Energiagazdálkodás visszaállítási hiba a leállítás után: {e}")
                if left:
                    names = ', '.join(sorted({image for image, _pid in left}))
                    logging.warning(f"[STRESSTOOLS] A bezárás után is fut: {left}")
                    self.emit('toast', {'message': f'⚠️ Nem sikerült bezárni: {names}. Zárd be kézzel.', 'type': 'warning'})
                elif left is None:
                    self.emit('toast', {'message': '⚠️ A tesztprogramok leállítása megtörtént, de nem ellenőrizhető, hogy mindegyik bezárult-e.', 'type': 'warning'})
                else:
                    logging.info("[STRESSTOOLS] Minden stressz-teszt program bezárva (stop_stress_tests, visszaolvasva).")
                    self.emit('toast', {'message': '🛑 Minden stressz-teszt program bezárva.', 'type': 'success'})
            except Exception as e:
                logging.error(f"[STRESSTOOLS] stop_stress_tests hiba: {e}", exc_info=True)
                self.emit('toast', {'message': f'❌ Hiba a tesztek bezárásakor: {e}', 'type': 'error'})

        threading.Thread(target=worker, daemon=True, name="stress-stop").start()
