"""DriverVarázsló GUI - Benchmark: 1 kattintásos, AUTOMATA benchmark-futtatás (Cinebench R20
multi-core -> FurMark GPU) a közös stresstools.zip-ből, automatikus pontszám-kiolvasással,
a gép hardver-adatainak felismerésével és a felhő-ranglista le-/feltöltésével.

A pontszám-bevitel 2026-07-29-től AUTOMATIKUS (explicit felhasználói döntés, a korábbi kézi
beírást leváltva): a Cinebench parancssori módban fut (g_CinebenchCpuXTest=true), a pontszámot
a stdout-jából olvassuk ki ("CB <pont>" sor), majd magától kilép; a FurMark /nogui /benchmark
/log_score módban fut fix ideig, az FPS-t a score-fájljából olvassuk ki. A felhasználótól
EGYETLEN dolgot kérünk, a futás legvégén: a gép ranglista-nevét - beírás után az eredmény
magától feltöltődik. A Heaven (kézi) indítása megmaradt az egyenkénti indító kártyán, de a
ranglista GPU-oszlopa a FurMark FPS lett (a felhő-sorban 'furmark' mező; kompatibilitásból
a régi 'heaven' oszlopba is ugyanez kerül, így a meglévő Google-táblázat séma változatlanul
működik)."""

# === AUTO-IMPORTS ===
import os
import time
import json
import subprocess
import threading
import logging
import tempfile
from datetime import datetime
from app import common
from app import dlprogress_core
from app import toollib_core
from app.common import _app_data_dir
from app.win32 import get_work_area
from app.win32 import on_battery
from app.display_core import active_refresh_rates
from app.benchmark_defs import BENCH_TOOLS
from app.benchmark_defs import CINEBENCH_TIMEOUT_S
from app.benchmark_defs import FURMARK_BENCH_TIME_MS
from app.benchmark_defs import FURMARK_BENCH_WIDTH
from app.benchmark_defs import FURMARK_BENCH_HEIGHT
from app.benchmark_defs import FURMARK_EXIT_GRACE_S
from app.benchmark_defs import FURMARK_MSAA
from app.benchmark_defs import FURMARK_BENCH_RUNS
from app.benchmark_defs import FURMARK_BENCH_MAX_EXTRA_RUNS
from app.benchmark_defs import FURMARK_MIN_COMPARABLE_RUNS
from app.benchmark_defs import FURMARK_PRECISE_BELOW_FRAMES
from app.benchmark_defs import NVIDIA_SMI_FIELDS
from app.benchmark_defs import NVIDIA_SMI_SAMPLE_AT_S
from app.benchmark_defs import FURMARK_FRAME_DELTA_FILE
from app.benchmark_defs import FURMARK_FRAME_DELTA_MAX_X
from app.benchmark_defs import FURMARK_FRAME_DELTA_MAX_Y
from app.benchmark_defs import BENCH_PRE_KILL_IMAGES
from app.benchmark_defs import CINEBENCH_SETTINGS_LABEL
from app.benchmark_defs import FURMARK_SETTINGS_LABEL
from app.benchmark_defs import CLOSE_APPS_PROTECTED
from app.benchmark_defs import CLOSE_APPS_WAIT_S
from app.benchmark_core import build_close_apps_ps
from app.benchmark_core import build_find_bench_tools_ps
from app.benchmark_core import parse_find_bench_tools_output
from app.benchmark_core import furmark_frame_delta
from app.benchmark_core import plan_furmark_size
from app.benchmark_core import parse_close_apps_output
from app.benchmark_core import find_bench_tool_exes
from app.benchmark_core import gather_machine_specs
from app.benchmark_core import machine_row_id
from app.benchmark_core import build_cinebench_cmd
from app.benchmark_core import parse_cinebench_output
from app.benchmark_core import build_furmark_cmd
from app.benchmark_core import furmark_score_sizes
from app.benchmark_core import read_new_furmark_scores
from app.benchmark_core import parse_nvidia_smi
from app.benchmark_core import benchmark_warnings
from app.benchmark_core import screen_fits
from app.benchmark_core import upload_blockers
from app.benchmark_core import order_gpus_by_measured
from app.benchmark_core import parse_furmark_scores
from app.benchmark_core import fetch_leaderboard as core_fetch_leaderboard
from app.benchmark_core import upload_result as core_upload_result
# === /AUTO-IMPORTS ===


class _BenchCancelled(Exception):
    """A felhasználó megszakította az automata benchmark-futtatást (cancel_benchmark_run)."""


class _BenchAbort(Exception):
    """Az automata futtatás egy lépése nem adott eredményt - a hibaüzenet a felhasználónak szól."""


class GuiBenchmarkMixin:
    """Benchmark nézet: automata benchmark-futtatás pontszám-kiolvasással, benchmark-programok
    egyenkénti portable indítása, hardver-felismerés, felhő-ranglista. A DriverToolApi része
    (összerakás: app/gui/api.py)."""

    def get_benchmark_settings(self):
        """A benchmark BEÁLLÍTÁSAI a nézet számára (szinkron hívás, a nézet betöltésekor).
        A felület ebből írja ki, hogy pontosan mivel fut a mérés - EGY forrásból
        (benchmark_defs.py), hogy a kijelzett és a ténylegesen futtatott beállítás soha ne
        csúszhasson szét. A 'furmark_cmd' a valódi parancssor, hogy a szerviz szemmel is
        ellenőrizhesse (a felületen tooltipként jelenik meg)."""
        return {
            'cinebench': CINEBENCH_SETTINGS_LABEL,
            'furmark': FURMARK_SETTINGS_LABEL,
            'furmark_short': f'{FURMARK_BENCH_WIDTH}×{FURMARK_BENCH_HEIGHT} · {FURMARK_MSAA}× MSAA',
            'furmark_seconds': FURMARK_BENCH_TIME_MS // 1000,
            # A futásszám is a felületre megy: 1 bemelegítő + a mérőfutások, tehát a nézeten
            # kiírt "10 mp" magában félrevezető lenne (a GPU-teszt ennek a többszöröse).
            'furmark_runs': FURMARK_BENCH_RUNS,
            'furmark_cmd': 'FurMark.exe ' + ' '.join(build_furmark_cmd('')[1:]),
        }

    def load_machine_specs(self):
        """A gép hardver-adatainak (CPU/alaplap/RAM/GPU) felismerése háttérszálon, majd
        a 'machine_specs' eseménnyel a nézetbe küldve. Az eredményt cache-eljük
        (self._bench_specs), hogy a feltöltés ne kérdezze le újra."""
        def worker():
            try:
                specs = gather_machine_specs(self._run)
                self._bench_specs = specs
                self.emit('machine_specs', specs)
            except Exception as e:
                logging.error(f"[BENCHMARK] Hardver-felismerés hiba: {e}")
                self.emit('machine_specs', {
                    'cpu': 'Ismeretlen', 'motherboard': 'Ismeretlen', 'ram': 'Ismeretlen',
                    'gpu': 'Ismeretlen', 'machine_id': '',
                    'machine_name': os.environ.get('COMPUTERNAME', 'PC')})
        threading.Thread(target=worker, daemon=True, name="bench-specs").start()

    def _ensure_bench_exe(self, name):
        """Biztosítja, hogy a megadott benchmark exe elérhető legyen: letölti/kicsomagolja a
        stresstools.zip-et (ha kell), és megkeresi benne az exe-t. Ha nincs meg (pl. régi,
        benchmark nélküli cache maradt a gépen), a markert törölve EGYSZER kényszerít friss
        letöltést. Visszaad: az exe teljes útvonala, vagy None (a hibát toastként jelzi)."""
        display_name = BENCH_TOOLS[name][0]
        pkg = toollib_core.package_for(name)
        letoltes = dlprogress_core.card(self.emit, display_name)
        try:
            stress_dir = self._download_stresstools(progress=letoltes, keys=[name],
                                                    before_download=self._download_notice(display_name))
        finally:
            letoltes.close()
        if not stress_dir:
            self.emit('toast', {'message': f'❌ {display_name} letöltése nem sikerült: {self._toollib_last_error}', 'type': 'error'})
            return None

        exe_path = find_bench_tool_exes(stress_dir, [name])[name]
        if not exe_path or not os.path.exists(exe_path):
            self.emit('toast', {'message': f'⚠️ {display_name} nem található a letöltött csomagban ({toollib_core.zip_name(pkg)})!', 'type': 'warning'})
            return None
        return exe_path

    def launch_bench_tool(self, name):
        """Egy benchmark program (cinebench/heaven/furmark) EGYENKÉNTI, portable indítása a
        stresstools.zip-ből. SZÁNDÉKOSAN semmilyen automatizálás: a program csak elindul,
        a felhasználó maga állít be és futtat mindent (a lenti "egyenkénti indítás"
        kártyák hívják). Az automatizált, pontszám-kiolvasós futtatás a run_benchmark_suite."""
        logging.info(f"[API] launch_bench_tool({name})")
        info = BENCH_TOOLS.get(name)
        if not info:
            self.emit('toast', {'message': f'❌ Ismeretlen benchmark: {name}', 'type': 'error'})
            return
        display_name, _ = info

        def worker():
            try:
                exe_path = self._ensure_bench_exe(name)
                if not exe_path:
                    return
                pid = self._launch_stress_exe(exe_path, display_name)
                if pid:
                    if pid > 0:
                        self._stress_pids[name] = pid  # stop_stress_tests innen tudja, mit kell kilőni
                    self.emit('toast', {'message': f'✅ {display_name} elindítva!', 'type': 'success'})
                else:
                    self.emit('toast', {'message': f'❌ Hiba a(z) {display_name} indításakor!', 'type': 'error'})
            except Exception as e:
                logging.error(f"[BENCHMARK] launch_bench_tool hiba ({name}): {e}")
                self.emit('toast', {'message': f'❌ Hiba: {e}', 'type': 'error'})

        threading.Thread(target=worker, daemon=True, name="bench-tool").start()

    # ------------------------------------------------------------------
    # Automata (1 kattintásos) benchmark-futtatás
    # ------------------------------------------------------------------
    def cancel_benchmark_run(self):
        """Az automata benchmark-futtatás megszakítása: a jelzőt beállítjuk, a futó
        benchmark-folyamatot a várakozó ciklus (_bench_wait_process) löki ki."""
        logging.warning("[BENCHMARK] A felhasználó megszakította az automata benchmark-futtatást.")
        self._bench_cancel = True
        self.emit('toast', {'message': '⏹ Benchmark megszakítása...', 'type': 'info'})

    def _close_running_apps_sync(self):
        """A futó felhasználói programok UDVARIAS bezárása a mérés előtt (a benchmark
        indításakor feltett kérdésre adott igenlő válasz után). WM_CLOSE-t küld, nem öl -
        a mentetlen munkájú programok rákérdeznek és nyitva maradnak, azokat jelentjük.
        Minden érintett folyamatot NÉV SZERINT logolunk (destruktív-jellegű lépés).
        Visszaad: (bezárt darabszám, nyitva maradt nevek listája)."""
        skip_ids = [os.getpid()]
        script = build_close_apps_ps(CLOSE_APPS_PROTECTED, skip_ids, CLOSE_APPS_WAIT_S)
        logging.warning(f"[BENCHMARK] Futó programok bezárása (WM_CLOSE, védett lista: "
                        f"{len(CLOSE_APPS_PROTECTED)} név, kihagyott PID-ek: {skip_ids})...")
        res = self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script],
                        timeout=CLOSE_APPS_WAIT_S + 60)
        if not res or res.returncode != 0:
            logging.warning(f"[BENCHMARK] A programbezáró szkript nem futott le rendben "
                            f"(returncode={getattr(res, 'returncode', None)}) - a mérés így is folytatódik.")
            return 0, []
        parsed = parse_close_apps_output(res.stdout or '')
        for name, title in parsed['attempted']:
            logging.warning(f"[BENCHMARK] Bezárás kérve: {name} - '{title}'")
        if parsed['closed']:
            logging.info(f"[BENCHMARK] Bezárt programok ({len(parsed['closed'])}): {parsed['closed']}")
        if parsed['stayed']:
            logging.warning(f"[BENCHMARK] NYITVA maradt (valószínűleg mentetlen munka miatt rákérdezett): "
                            f"{parsed['stayed']}")
        if not parsed['ok']:
            logging.warning("[BENCHMARK] A programbezáró szkript nem írt DONE sort - a lista hiányos lehet.")
        return len(parsed['closed']), parsed['stayed']

    def _bench_kill_pid(self, pid, label):
        """Egy benchmark-folyamat (és gyerekfolyamatai) kilövése taskkill-lel. A 128-as kód
        (nincs ilyen folyamat - pl. magától már kilépett) várt kimenet, nem hiba."""
        logging.warning(f"[BENCHMARK] {label} folyamat kilövése (pid={pid})...")
        self._run(['taskkill', '/F', '/T', '/PID', str(pid)], ok_codes=(0, 128))

    def _bench_wait_process(self, proc, timeout_s, label, on_tick=None):
        """Egy elindított benchmark-folyamat megvárása megszakítás-figyeléssel: 1 mp-enként
        ellenőrzi a kilépést, a cancel-jelzőt és az időkorlátot (monotonic órával). SZÁNDÉKOSAN
        nem logol iterációnként (forró ciklus). Kimenet: 'exit' (magától kilépett) vagy
        'timeout' (az időkorlát után kilőttük); megszakításkor _BenchCancelled-et dob (a
        folyamatot előbb kilőve). `on_tick(eltelt_mp)`: körönként meghívva, amíg fut."""
        start = time.monotonic()
        logging.info(f"[BENCHMARK] Várakozás a(z) {label} folyamatra (pid={proc.pid}, plafon={timeout_s:.0f} mp)...")
        while True:
            if proc.poll() is not None:
                logging.info(f"[BENCHMARK] {label} kilépett (returncode={proc.returncode}, "
                             f"{time.monotonic() - start:.1f} mp).")
                return 'exit'
            if self._bench_cancel:
                self._bench_kill_pid(proc.pid, label)
                raise _BenchCancelled()
            if time.monotonic() - start > timeout_s:
                logging.warning(f"[BENCHMARK] {label} nem lépett ki {timeout_s:.0f} mp alatt - kilövés.")
                self._bench_kill_pid(proc.pid, label)
                return 'timeout'
            if on_tick:
                on_tick(time.monotonic() - start)
            time.sleep(1)

    def _run_cinebench_capture(self, exe_path):
        """A Cinebench multi-core teszt parancssori futtatása + a pontszám kiolvasása.
        A stdout fájlba megy (PIPE-nál a megtelő puffer beragaszthatná a folyamatot), a
        CLI-mód ablak nélkül fut és a teszt végén magától kilép. Visszaad: pontszám (float)
        vagy None."""
        cmd = build_cinebench_cmd(exe_path)
        out_path = os.path.join(tempfile.gettempdir(), 'dv_cinebench_out.txt')
        logging.info(f"[BENCHMARK] [CMD] Popen futtatása: {subprocess.list2cmdline(cmd)} (stdout -> {out_path})")
        with open(out_path, 'wb') as out_fh:
            proc = subprocess.Popen(cmd, stdout=out_fh, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, cwd=os.path.dirname(exe_path),
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            self._stress_pids['cinebench'] = proc.pid  # stop_stress_tests biztonsági hálója
            try:
                self._bench_wait_process(proc, CINEBENCH_TIMEOUT_S, 'Cinebench')
            finally:
                self._stress_pids.pop('cinebench', None)
        try:
            with open(out_path, 'r', encoding='utf-8', errors='replace') as fh:
                text = fh.read()
        except OSError as e:
            logging.error(f"[BENCHMARK] Cinebench kimeneti fájl olvasási hiba: {e}")
            return None
        return parse_cinebench_output(text)

    # ------------------------------------------------------------------
    # FurMark: ablakkeret-kompenzáció (gépenként megjegyezve)
    # ------------------------------------------------------------------
    # Cél: a RENDERELT kép minden gépen pontosan a névleges felbontás legyen - lásd a
    # benchmark_defs.py mért adatait (a keret 125% DPI-n 22x56 px, 100%-on 16x39 px, tehát
    # kompenzáció nélkül a magasabb DPI-jű gép kisebb képet renderel és ingyen kap FPS-t).
    def _furmark_delta_path(self):
        return os.path.join(_app_data_dir(), FURMARK_FRAME_DELTA_FILE)

    def _furmark_delta_load(self):
        """A gépre korábban megtanult ablakkeret-méret beolvasása -> (dx, dy) vagy None.
        Hibánál None: kompenzáció nélkül is van eredmény, csak kisebb képen."""
        try:
            with open(self._furmark_delta_path(), 'r', encoding='utf-8') as fh:
                data = json.load(fh)
            dx, dy = int(data['dx']), int(data['dy'])
        except Exception as e:
            logging.debug(f"[BENCHMARK] {FURMARK_FRAME_DELTA_FILE} nem olvasható: {e}")
            return None
        if not (0 <= dx <= FURMARK_FRAME_DELTA_MAX_X and 0 <= dy <= FURMARK_FRAME_DELTA_MAX_Y):
            logging.warning(f"[BENCHMARK] A mentett FurMark keretméret ({dx}x{dy}) a hihetőségi "
                            f"korlátokon kívül van - eldobva, újratanuljuk.")
            return None
        # A mentett érték a NÉVLEGES mérethez tartozik; ha a beállítás azóta változott, a keret
        # attól még ugyanaz (képpontban mért ablakkeret), tehát nem kell eldobni.
        logging.info(f"[BENCHMARK] FurMark ablakkeret a géphez mentve: {dx}x{dy} képpont - a mérőfutás "
                     f"{FURMARK_BENCH_WIDTH + dx}x{FURMARK_BENCH_HEIGHT + dy}-es ablakot kér, hogy "
                     f"pontosan {FURMARK_BENCH_WIDTH}x{FURMARK_BENCH_HEIGHT} renderelődjön.")
        return dx, dy

    def _furmark_delta_save(self, dx, dy):
        """A megtanult ablakkeret-méret mentése a gépre. Hibája nem állítja meg a mérést,
        csak a következő futás fogja újratanulni."""
        try:
            with open(self._furmark_delta_path(), 'w', encoding='utf-8') as fh:
                json.dump({'dx': dx, 'dy': dy, 'nominal': f'{FURMARK_BENCH_WIDTH}x{FURMARK_BENCH_HEIGHT}',
                           'learned': datetime.now().strftime('%Y-%m-%d %H:%M')}, fh)
            logging.info(f"[BENCHMARK] FurMark ablakkeret megtanulva és elmentve: {dx}x{dy} képpont "
                         f"({self._furmark_delta_path()}).")
        except Exception as e:
            logging.warning(f"[BENCHMARK] A FurMark keretméret mentése nem sikerült: {e}")

    def _nvidia_sampler(self):
        """(figyelő, eredmény-dict) az nvidia-smi egyszeri lekérdezéséhez egy FurMark-futás közepén; NVIDIA
        driver nélkül (None, {}). A teljes sor a naplóba megy: ebből látszik, ha egy kártyát a teljesítmény-
        korlátja, az órajele vagy a hőfoka tesz lassabbá a többi ugyanolyannál."""
        exe = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'nvidia-smi.exe')
        if not os.path.exists(exe):
            return None, {}
        out = {}

        def tick(elapsed):
            if elapsed < NVIDIA_SMI_SAMPLE_AT_S or 'sample' in out:
                return
            res = self._run([exe, '--query-gpu=' + ','.join(NVIDIA_SMI_FIELDS), '--format=csv,noheader,nounits'],
                            timeout=8)
            out['sample'] = parse_nvidia_smi(getattr(res, 'stdout', '') or '')
            logging.info(f"[BENCHMARK] Az NVIDIA kártya állapota a FurMark alatt: {out['sample'] or 'nem olvasható'}")
        return tick, out

    def _run_furmark_once(self, exe_path, width, height, frames=None, on_tick=None):
        """EGY FurMark mérőfutás a megadott ablakmérettel + az eredmény kiolvasása a
        /log_score által írt score-fájlból. Egyes FurMark-verziók a benchmark után
        eredmény-ablakot hagynak fenn - a türelmi idő után a folyamatot kilőjük, a
        score-fájl ilyenkor már kint van. `frames`: idő helyett ennyi képkockáig (gyenge
        kártya). Visszaad: a parse_furmark_scores dict-je kiegészítve a kért mérettel
        ('req_w'/'req_h') és azzal, hogy képkocka szerint mért-e ('precise'), vagy None."""
        exe_dir = os.path.dirname(exe_path)
        before = furmark_score_sizes(exe_dir)
        cmd = build_furmark_cmd(exe_path, width, height, frames)
        logging.info(f"[BENCHMARK] [CMD] Popen futtatása: {subprocess.list2cmdline(cmd)}")
        proc = subprocess.Popen(cmd, cwd=exe_dir, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._stress_pids['furmark'] = proc.pid  # stop_stress_tests biztonsági hálója
        try:
            outcome = self._bench_wait_process(
                proc, FURMARK_BENCH_TIME_MS / 1000 + FURMARK_EXIT_GRACE_S, 'FurMark', on_tick)
        finally:
            self._stress_pids.pop('furmark', None)
        if outcome == 'timeout':
            logging.info("[BENCHMARK] FurMark kilőve a türelmi idő után (ismert viselkedés: "
                         "eredmény-ablak maradhat fenn) - a score-fájlt így is megnézzük.")
        text = read_new_furmark_scores(exe_dir, before)
        res = parse_furmark_scores(text) if text else None
        if not res:
            return None
        res['req_w'], res['req_h'], res['precise'] = width, height, bool(frames)
        return res

    def _run_furmark_capture(self, exe_path, progress=None):
        """A FurMark GPU-mérés: FURMARK_BENCH_RUNS teljes hosszú futás, és a MAGASABB FPS
        számít (lásd a benchmark_defs.py indoklását - terepen mérve az ELSŐ futás ~28%-kal
        alacsonyabb lett a hideg cache/shader-fordítás/Defender miatt, míg a bemelegedett
        gép szórása 1.1%). Csak az AZONOS, névleges felbontáson renderelt eredmények
        versenyeznek egymással - a gép legelső mérésénél az első futás még a névleges
        ABLAKMÉRETET kéri (abból tanuljuk meg az ablakkeretet), tehát kisebb képen készül és
        nem indulhat; ilyenkor egy PÓT-FUTÁS pótolja a hiányzó összehasonlítást.
        Gyenge kártyán (`FURMARK_PRECISE_BELOW_FRAMES`) az első után képkocka szerint mérünk.
        Visszaad: a nyertes futás dict-je ('fps', 'resolution', 'msaa', 'renderer'…) az összes
        versenyző futás FPS-ével ('all_fps') és az nvidia-smi mintával ('nvidia'), vagy None."""
        nominal = (FURMARK_BENCH_WIDTH, FURMARK_BENCH_HEIGHT)
        nominal_str = f'{nominal[0]}x{nominal[1]}'
        delta = self._furmark_delta_load()
        work_area = get_work_area()
        wa_txt = f"{work_area[0]}x{work_area[1]} px" if work_area else "ismeretlen"
        logging.info(f"[BENCHMARK] FurMark mérés indul: {FURMARK_BENCH_RUNS} futás, a jobbik FPS "
                     f"számít (névleges kép {nominal_str}, {FURMARK_MSAA}x MSAA, Xtreme burn-in, "
                     f"munkaterület: {wa_txt}).")
        results = []
        give_up_compensation = False
        relearned = False
        run_no = 0
        last_frames = None
        sampler, nvidia = self._nvidia_sampler()
        while True:
            run_no += 1
            if run_no > FURMARK_BENCH_RUNS:
                # PÓT-FUTÁS: a tervezett futások lementek, de nincs elég ÖSSZEMÉRHETŐ (névleges
                # felbontású) eredmény - tipikusan a gép legelső mérésénél, ahol az első futás
                # még a keret megtanulására ment el (lásd FURMARK_BENCH_MAX_EXTRA_RUNS).
                exact_n = sum(1 for r in results if r.get('exact'))
                if exact_n >= FURMARK_MIN_COMPARABLE_RUNS or give_up_compensation:
                    break
                if run_no > FURMARK_BENCH_RUNS + FURMARK_BENCH_MAX_EXTRA_RUNS:
                    logging.warning(f"[BENCHMARK] Csak {exact_n} névleges felbontású FurMark eredmény "
                                    f"van {run_no - 1} futásból, és a pót-futások elfogytak - a meglévő "
                                    f"eredményekkel dolgozunk.")
                    break
                logging.info(f"[BENCHMARK] PÓT-FUTÁS indul ({run_no}.): eddig csak {exact_n} eredmény "
                             f"készült a névleges {nominal_str} felbontáson (a többi a keret "
                             f"megtanulására ment el), így nincs mit összehasonlítani.")
            if progress:
                progress(run_no, max(FURMARK_BENCH_RUNS, run_no))
            w, h, compensated = plan_furmark_size(
                nominal[0], nominal[1], None if give_up_compensation else delta, work_area)
            frames = max(last_frames, 1) if last_frames is not None \
                and last_frames < FURMARK_PRECISE_BELOW_FRAMES else None
            res = self._run_furmark_once(exe_path, w, h, frames, sampler if run_no == 1 else None)
            if not res:
                logging.warning(f"[BENCHMARK] A(z) {run_no}. FurMark futás nem adott értelmezhető "
                                f"eredményt - a többi futás eredménye számít.")
                continue
            actual = res.get('resolution')
            last_frames = res.get('score')
            res['exact'] = (actual == nominal_str)
            results.append(res)
            logging.info(f"[BENCHMARK] FurMark {run_no}/{max(FURMARK_BENCH_RUNS, run_no)}. futás: "
                         f"{res.get('fps')} FPS ({res.get('score')} képkocka), kért ablak {w}x{h}, "
                         f"renderelt {actual}, MSAA={res.get('msaa')}"
                         f"{' - NÉVLEGES felbontás' if res['exact'] else ''}.")
            # A kért mintavétel nem mindig a kapott: kevés VRAM-ú/régi kártyán a driver
            # csendben lejjebb veheti a 8x MSAA-t, és akkor az az FPS nem hasonlítható a
            # többi gépéhez. A score-fájl megmondja - némán nem mehet el mellette.
            if res.get('msaa') is not None and res['msaa'] != FURMARK_MSAA:
                logging.warning(f"[BENCHMARK] A FurMark NEM a kért mintavétellel futott "
                                f"(kért {FURMARK_MSAA}x MSAA, tényleges {res['msaa']}x) - a kártya/"
                                f"driver lejjebb vette. Az eredmény emiatt nem teljesen "
                                f"összemérhető más gépekével.")
            if res['exact']:
                if delta is None:
                    # A kért ablakméret pont a névleges képet adta: ezen a gépen nincs mit
                    # kompenzálni (0x0) - mentjük, hogy ne tanuljuk újra minden mérésnél.
                    delta = (0, 0)
                    self._furmark_delta_save(0, 0)
                continue
            # Nem a névleges felbontás jött ki - vagy még nem ismerjük a keretet (ilyenkor most
            # tanuljuk meg), vagy már kompenzáltunk és MÉGSEM stimmel: utóbbi azt jelenti, hogy
            # a kép csonkult (kis kijelző), és a további kompenzáció csak rontana rajta.
            if compensated and not relearned:
                # A MENTETT KERET EGY MÁSIK GÉPÉ VAGY MONITORÉ (2026-12-23): a bolt teszt-SSD-je gépről gépre
                # vándorol, a keret viszont a kijelző nagyításától függ. Egyszer újratanuljuk ebből a
                # futásból; a régi kód itt feladta, és a mérés végig rossz képméreten ment.
                fresh = furmark_frame_delta(w, h, actual, FURMARK_FRAME_DELTA_MAX_X, FURMARK_FRAME_DELTA_MAX_Y)
                if fresh and fresh != delta:
                    logging.warning(f"[BENCHMARK] A mentett ablakkeret ({delta[0]}x{delta[1]}) nem ehhez a géphez/"
                                    f"kijelzőhöz tartozik (kért {w}x{h}, renderelt {actual}) - újratanulva: "
                                    f"{fresh[0]}x{fresh[1]}.")
                    relearned, delta = True, fresh
                    self._furmark_delta_save(*fresh)
                    continue
            if compensated:
                logging.warning(f"[BENCHMARK] A kompenzált ablak ({w}x{h}) ELLENÉRE sem a névleges "
                                f"felbontás renderelődött ({actual}) - a kép a képernyőhöz csonkult. "
                                f"A további futásokban nincs kompenzáció, az FPS emiatt nem teljesen "
                                f"összemérhető más gépekével.")
                give_up_compensation = True
                continue
            if work_area and (w > work_area[0] or h > work_area[1]):
                # A kért ablak eleve nem fér ki a képernyőre: a különbség biztosan CSONKULÁS,
                # nem ablakkeret - ebből tanulva a következő futás még nagyobb ablakot kérne.
                logging.warning(f"[BENCHMARK] A kért ablak ({w}x{h}) nem fér bele a munkaterületbe "
                                f"({work_area[0]}x{work_area[1]}), a renderelt {actual} tehát csonkított - "
                                f"nem tanulunk belőle keretméretet, és nem is kompenzálunk ezen a gépen.")
                give_up_compensation = True
                continue
            learned = furmark_frame_delta(w, h, actual, FURMARK_FRAME_DELTA_MAX_X,
                                          FURMARK_FRAME_DELTA_MAX_Y)
            if learned and learned != delta:
                logging.info(f"[BENCHMARK] FurMark ablakkeret kiszámolva ebből a futásból: kért "
                             f"{w}x{h}, renderelt {actual} -> keret {learned[0]}x{learned[1]} képpont. "
                             f"A következő futás ekkora ráhagyással indul.")
                delta = learned
                self._furmark_delta_save(*learned)
            elif not learned:
                give_up_compensation = True
        if not results:
            logging.error("[BENCHMARK] Egyik FurMark futás sem adott értelmezhető eredményt.")
            return None
        # A NÉVLEGES felbontáson renderelt eredmények versenyeznek egymással; ha ilyen nincs
        # (pl. kis kijelzőn csonkul a kép), akkor a meglévők közül a legjobb - egy csonkított
        # szám is jobb, mint a semmi (ez a "soha ne maradjon eredmény nélkül" alapelv).
        exact = [r for r in results if r.get('exact')]
        pool = exact or results
        # A képkocka szerint mért eredmény pontosabb, az egész képkockára kerekítettel nem versenyez.
        pool = [r for r in pool if r.get('precise')] or pool
        best = max(pool, key=lambda r: r.get('fps') or 0)
        all_fps = [f"{r.get('fps')} FPS @ {r.get('resolution')} / {r.get('msaa')}x MSAA"
                   for r in results]
        spread = ''
        fps_vals = [r.get('fps') for r in pool if r.get('fps')]
        if len(fps_vals) > 1 and max(fps_vals) > 0:
            spread = f", eltérés {100.0 * (max(fps_vals) - min(fps_vals)) / max(fps_vals):.1f}%"
        logging.info(f"[BENCHMARK] FurMark döntés: {len(results)} futásból "
                     f"[{', '.join(all_fps)}] -> a legjobb NÉVLEGES felbontású számít: "
                     f"{best.get('fps')} FPS @ {best.get('resolution')}{spread}.")
        actual = best.get('resolution')
        if actual and actual != nominal_str:
            # Ez a régi, terepen bevált figyelmeztetés: ha a VÉGSŐ eredmény nem a névleges
            # felbontáson készült, a gép FPS-e nem hasonlítható össze a többiével, és ezt
            # csak innen lehet észrevenni.
            logging.warning(f"[BENCHMARK] A FurMark NEM a kért felbontáson futott "
                            f"(kért: {nominal_str}, tényleges: {actual}, MSAA: {best.get('msaa')}, "
                            f"mód: {best.get('mode')}) - vagy a kliens-terület kisebb a kért ablaknál "
                            f"(ablakkeret + címsor), vagy a Windows/a driver levágta a kért méretet. "
                            f"Az FPS emiatt nem teljesen összemérhető más gépekével.")
        # Nem fér ki: a kész kép kisebb, ÉS a kerettel együtt nem is férhetett ki. Ha a kijelző mérete nem
        # olvasható, a csonkult kép (nem magyarázható kerettel) a bizonyíték.
        fits = screen_fits(work_area, delta)
        too_small = actual != nominal_str and (fits is False or (fits is None and give_up_compensation))
        return {**best, 'all_fps': fps_vals, 'nvidia': nvidia.get('sample'), 'exact_runs': len(exact),
                'screen_too_small': too_small}

    def _kill_running_bench_tools(self):
        """A mérés ELŐTT: a már futó stressz-/benchmark programok kilövése. Terepen mérve
        (2026-07-30) egy kézzel indított FurMark mellett a Cinebench 11 mp után, pontszám
        nélkül lépett ki - egy másik program terhelése alatt a mérés érvénytelen.
        Az udvarias programbezárás (_close_running_apps_sync) ezeket nem éri el
        megbízhatóan, és nincs is mit menteni bennük, ezért itt taskkill megy.
        Minden érintett folyamatot NÉV SZERINT logolunk, MIELŐTT hozzányúlnánk.
        Visszaad: a kilőtt folyamatok neveinek listája."""
        script = build_find_bench_tools_ps(BENCH_PRE_KILL_IMAGES)
        res = self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script],
                        timeout=60)
        if not res:
            logging.warning("[BENCHMARK] A futó stressz-programok lekérdezése nem futott le - "
                            "a mérés így is folytatódik.")
            return []
        parsed = parse_find_bench_tools_output(res.stdout or '', skip_pids=[os.getpid()])
        if not parsed['ok']:
            logging.warning(f"[BENCHMARK] A stressz-program kereső szkript nem írt DONE sort "
                            f"(returncode={res.returncode}) - a lista hiányos lehet.")
        found = parsed['found']
        if not found:
            logging.info("[BENCHMARK] Nem fut stressz-/benchmark program - tiszta gépen mérünk.")
            return []
        logging.warning(f"[BENCHMARK] MÁR FUT {len(found)} stressz-/benchmark program, ezek "
                        f"érvénytelenné tennék a mérést - kilövés: "
                        f"{[f'{n} (pid={p})' for n, p in found]}")
        for name, pid in found:
            self._run(['taskkill', '/F', '/T', '/PID', str(pid)], ok_codes=(0, 128))
        return [n for n, _ in found]

    def run_benchmark_suite(self, close_apps=False):
        """A "Benchmark futtatása" gomb: TELJESEN AUTOMATA, 1 kattintásos futtatás
        (explicit felhasználói kérés, 2026-07-29 - az AutoFix mintájára):
        0) ha `close_apps` (a nézet indításkor rákérdez): a futó felhasználói programok
           udvarias bezárása, hogy tiszta gépen mérjünk,
        1) programcsomag biztosítása (letöltés, ha kell) + hardver-felismerés,
        2) Cinebench multi-core teszt parancssorból, a pontszám kiolvasása a kimenetéből
           (a folyamat a teszt végén magától kilép - nem kell kézzel bezárni),
        3) FurMark GPU-benchmark fix ideig (/nogui /benchmark /log_score), az FPS
           kiolvasása a score-fájlból,
        4) az eredmény a 'benchmark_auto_result' eseménnyel a nézetbe kerül, ami EGYETLEN
           dolgot kér: a gép ranglista-nevét - beírás után upload_benchmark_result tölt fel.
        A folyamat állapotát a 'benchmark_progress' események viszik a nézet lépés-sávjára;
        a futás a cancel_benchmark_run-nal szakítható meg. Az egyenkénti indító kártyák
        (launch_bench_tool) ettől függetlenül automatizálás NÉLKÜL működnek."""
        logging.info(f"[API] run_benchmark_suite(close_apps={close_apps})")
        if getattr(self, '_bench_auto_running', False):
            self.emit('toast', {'message': '⏳ A benchmark már fut - várd meg a végét (vagy szakítsd meg)!', 'type': 'warning'})
            return
        self._bench_auto_running = True
        self._bench_cancel = False
        self._bench_result = None      # a régi szám egy félbeszakadt mérés után sem tölthető fel

        def progress(step, status, text=''):
            self.emit('benchmark_progress', {'step': step, 'status': status, 'text': text})

        def worker():
            power_locked = False
            t0 = time.monotonic()
            try:
                # --- 0/a) Futó programok bezárása (ha a felhasználó kérte) ---
                if close_apps:
                    progress('close', 'run', 'Futó programok bezárása...')
                    closed_n, stayed = self._close_running_apps_sync()
                    if stayed:
                        progress('close', 'done', f'{closed_n} bezárva · {len(stayed)} nyitva maradt '
                                                  f'({", ".join(stayed[:3])}{"…" if len(stayed) > 3 else ""})')
                        self.emit('toast', {'message': f'ℹ️ {len(stayed)} program nyitva maradt (valószínűleg mentetlen munka miatt rákérdezett): '
                                                       f'{", ".join(stayed[:4])}', 'type': 'info'})
                    else:
                        progress('close', 'done', f'{closed_n} program bezárva.')
                else:
                    progress('close', 'done', 'Kihagyva (a gép így is mérhető).')
                # A már futó stressz-/benchmark programok kilövése FÜGGETLENÜL attól, kérte-e
                # a felhasználó a programbezárást: ezek nem a felhasználó munkája, viszont a
                # jelenlétük érvénytelenné teszi a mérést (terepen: egy kézzel indított
                # FurMark mellett a Cinebench pontszám nélkül lépett ki).
                killed = self._kill_running_bench_tools()
                if killed:
                    self.emit('toast', {'message': f'ℹ️ Már futó teszt-program leállítva a mérés előtt: '
                                                   f'{", ".join(killed[:4])}', 'type': 'info'})
                if self._bench_cancel:
                    raise _BenchCancelled()

                # --- 0/b) Előkészítés: programcsomag + hardver-adatok ---
                progress('prep', 'run', 'Programcsomag ellenőrzése (első alkalommal letöltés)...')
                cb_exe = self._ensure_bench_exe('cinebench')
                if not cb_exe:
                    raise _BenchAbort('A Cinebench nem található a programcsomagban.')
                fm_exe = self._ensure_bench_exe('furmark')
                if not fm_exe:
                    raise _BenchAbort('A FurMark nem található a programcsomagban.')
                if self._bench_cancel:
                    raise _BenchCancelled()
                specs = getattr(self, '_bench_specs', None)
                if not specs:
                    specs = gather_machine_specs(self._run)
                    self._bench_specs = specs
                    self.emit('machine_specs', specs)
                # Alvó mód/képernyő-kikapcsolás tiltása a futás idejére (a Cinebench alatt
                # percekig nincs felhasználói input - egy alvó gép a teszt közepén megállna).
                self._lock_power_for_stress()
                power_locked = True
                battery = on_battery()
                logging.info(f"[BENCHMARK] Akkumulátorról megy: {battery}")
                if battery:
                    self.emit('toast', {'message': '🔋 A gép akkumulátorról megy, így lassabb lesz az eredmény. '
                                                   'Dugd rá a töltőt!', 'type': 'warning'})
                if screen_fits(get_work_area()) is False:
                    logging.warning(f"[BENCHMARK] A FurMark képe nem fog kiférni (munkaterület: {get_work_area()}) - az eredmény nem lesz feltölthető.")
                    self.emit('toast', {'message': f'🖥️ Nagyobb felbontás kell: a FurMark {FURMARK_BENCH_WIDTH}×{FURMARK_BENCH_HEIGHT}-as '
                                                   'képe nem fér ki erre a kijelzőre. A mérés lefut, de az eredmény '
                                                   'nem tölthető fel a ranglistára.', 'type': 'warning'})
                progress('prep', 'done', 'Programok készen, energiagazdálkodás zárolva.')

                # --- 1) Cinebench multi-thread ---
                progress('cinebench', 'run', f'{CINEBENCH_SETTINGS_LABEL} — fut '
                                             f'(több perc is lehet, a gép közben teljes terhelésen)...')
                cb_score = self._run_cinebench_capture(cb_exe)
                if self._bench_cancel:
                    raise _BenchCancelled()
                if cb_score is None:
                    raise _BenchAbort('A Cinebench nem adott ki pontszámot (részletek a debug logban).')
                progress('cinebench', 'done', f'{cb_score:g} pont · {CINEBENCH_SETTINGS_LABEL}')

                # --- 2) FurMark GPU (két futás, a jobbik számít) ---
                progress('furmark', 'run', f'{FURMARK_SETTINGS_LABEL} — fut...')

                def fm_progress(run_no, run_total):
                    progress('furmark', 'run', f'{FURMARK_SETTINGS_LABEL} — {run_no}/{run_total}. '
                                               f'mérés fut (a jobbik eredmény számít)...')

                fm = self._run_furmark_capture(fm_exe, progress=fm_progress)
                if self._bench_cancel:
                    raise _BenchCancelled()
                if not fm or fm.get('fps') is None:
                    raise _BenchAbort('A FurMark nem írt ki FPS-eredményt (részletek a debug logban).')
                fm_fps = fm['fps'] if fm['fps'] >= 30 else round(fm['fps'], 2)
                self._bench_renderer = fm.get('renderer')
                korulmeny = (specs.get('gpus') or [], battery or on_battery(), active_refresh_rates())
                blockers = upload_blockers(fm, *korulmeny)
                warnings = benchmark_warnings(fm, *korulmeny, fm.get('nvidia'))
                for w in warnings:
                    logging.warning(f"[BENCHMARK] {'NEM TÖLTHETŐ FEL' if w in blockers else 'Figyelmeztetés'}: {w}")
                # A ténylegesen renderelt felbontást mutatjuk (nem a kértet): ha a Windows
                # levágta az ablakot, a szerviz LÁSSA, hogy nem a szabvány beállítás futott.
                shown_res = (fm.get('resolution') or f'{FURMARK_BENCH_WIDTH}x{FURMARK_BENCH_HEIGHT}').replace('x', '×')
                shown_msaa = FURMARK_MSAA if fm.get('msaa') is None else fm['msaa']
                progress('furmark', 'done', f'{fm_fps} FPS · {shown_res} · {shown_msaa}× MSAA')

                # --- 3) Eredmény a nézetnek: már csak a gép nevét kell beírni ---
                elapsed = time.monotonic() - t0
                logging.info(f"[BENCHMARK] Automata futtatás kész ({elapsed:.0f} mp): "
                             f"Cinebench={cb_score}, FurMark={fm_fps} FPS")
                self._bench_result = {'cinebench': cb_score, 'furmark': fm_fps, 'blockers': blockers}
                if blockers:
                    progress('result', 'error', 'Az eredmény nem tölthető fel a ranglistára.')
                else:
                    progress('result', 'run', 'Már csak a gép nevét kell beírni!')
                self.emit('benchmark_auto_result', {
                    'ok': True, 'cinebench': cb_score, 'furmark': fm_fps,
                    'cinebench_settings': CINEBENCH_SETTINGS_LABEL,
                    'furmark_settings': f'{shown_res} · {shown_msaa}× MSAA · '
                                        f'{FURMARK_BENCH_TIME_MS // 1000} mp',
                    'warnings': warnings, 'upload_blocked': bool(blockers),
                    'suggested_name': specs.get('machine_name', '')})
                if blockers:
                    self.emit('toast', {'message': f'⛔ A benchmark lefutott, de nem tölthető fel a ranglistára. {blockers[0]}', 'type': 'warning'})
                else:
                    self.emit('toast', {'message': '🏁 Benchmark kész! Írd be a gép nevét, és megy fel a ranglistára.', 'type': 'success'})
            except _BenchCancelled:
                logging.warning("[BENCHMARK] Automata futtatás MEGSZAKÍTVA a felhasználó által.")
                progress('result', 'error', 'A futtatás megszakítva.')
                self.emit('benchmark_auto_result', {'ok': False, 'cancelled': True})
                self.emit('toast', {'message': '⏹ Benchmark megszakítva.', 'type': 'info'})
            except _BenchAbort as e:
                logging.error(f"[BENCHMARK] Automata futtatás sikertelen: {e}")
                progress('result', 'error', str(e))
                self.emit('benchmark_auto_result', {'ok': False, 'error': str(e)})
                self.emit('toast', {'message': f'❌ {e}', 'type': 'error'})
            except Exception as e:
                logging.error(f"[BENCHMARK] run_benchmark_suite váratlan hiba: {e}", exc_info=True)
                progress('result', 'error', f'Váratlan hiba: {e}')
                self.emit('benchmark_auto_result', {'ok': False, 'error': str(e)})
                self.emit('toast', {'message': f'❌ Hiba a benchmark futtatásakor: {e}', 'type': 'error'})
            finally:
                if power_locked:
                    # A stressz-tesztek mentés/visszaállítás párját használjuk: ha közben
                    # NEM fut másik stressz-teszt, az eredeti energia-beállítások azonnal
                    # visszaállnak (a mentett kulcs törlődik, mint app-induláskor).
                    if not self._stress_pids:
                        self._restore_power_after_stress()
                    else:
                        logging.info("[BENCHMARK] Energia-visszaállítás kihagyva: más stressz-program fut "
                                     "(a stop_stress_tests / következő indulás állítja vissza).")
                self._bench_auto_running = False

        threading.Thread(target=worker, daemon=True, name="bench-suite").start()

    # ------------------------------------------------------------------
    # Felhő-ranglista
    # ------------------------------------------------------------------
    def fetch_leaderboard(self):
        """A felhő-ranglista lekérése háttérszálon, majd a 'leaderboard_data' eseménnyel
        a nézetbe küldve (a hálózati hívás lassú lehet, ezért nem szinkron visszatérés)."""
        def worker():
            data = core_fetch_leaderboard(self._run)
            self.emit('leaderboard_data', data)
        threading.Thread(target=worker, daemon=True, name="bench-lb").start()

    def _bench_existing_row(self, row_id, hw_id):
        """Megnézi - LEGJOBB SZÁNDÉK szerint, hibára némán -, hogy a most induló feltöltés
        MEGLÉVŐ sort frissít-e vagy ÚJat hoz létre, és ezt naplózza. Ez a mező, amit a
        felhő upsertel, tehát pontosan itt dőlt el a terepen bejött néma felülírás - a
        naplóban ezután látszik, melyik eset történt, milyen pontszámokat írunk át.
        Visszaad: a meglévő sor dict-je, vagy None. A feltöltést semmilyen hibája nem
        akadályozhatja meg (ezért fog el mindent)."""
        try:
            data = core_fetch_leaderboard(self._run)
            entries = data.get('entries') or []
            found = None
            for row in entries:
                if str(row.get('machine_id') or '') == row_id:
                    found = row
                    break
            if found is not None:
                logging.info(f"[BENCHMARK] A feltöltés MEGLÉVŐ sort ír át: "
                             f"név={found.get('machine_name')!r}, cinebench={found.get('cinebench')!r}, "
                             f"furmark={(found.get('furmark') or found.get('heaven'))!r}, "
                             f"ts={found.get('ts')!r} (azonosító={row_id!r})")
            else:
                logging.info(f"[BENCHMARK] A feltöltés ÚJ sort hoz létre (azonosító={row_id!r}); "
                             f"a ranglistán most {len(entries)} sor van, egyiket sem írjuk felül.")
            # Régi, CSAK GUID-alapú sor ugyanerről a gépről: a kulcs-formátum váltása előtt
            # feltöltött bejegyzés. Nem bántjuk (nem tudjuk, melyik névhez tartozott), de
            # naplózzuk, mert a táblázatban ez marad ott duplikátumnak.
            if hw_id:
                for row in entries:
                    if str(row.get('machine_id') or '') == str(hw_id):
                        logging.warning(f"[BENCHMARK] A ranglistán van egy RÉGI, csak gép-azonosítós sor "
                                        f"ugyanerről a gépről (név={row.get('machine_name')!r}, "
                                        f"ts={row.get('ts')!r}) - ezt már nem írjuk át, a táblázatban "
                                        "kézzel törölhető, ha nem kell.")
                        break
            return found
        except Exception as e:
            logging.warning(f"[BENCHMARK] A meglévő ranglista-sor ellenőrzése nem sikerült ({e}) - "
                            "a feltöltés ettől függetlenül megy tovább.")
            return None

    def upload_benchmark_result(self, name=None):
        """A gép MOST mért benchmark-eredményének feltöltése a felhő-ranglistára. A pontszám a program saját
        mérése (`_bench_result`), a felület csak a nevet adja; mérés nélkül, vagy ha a mérés nem teljes értékű
        (`upload_blockers`), nincs feltöltés (explicit user decision, 2026-12-23). A (cache-elt vagy
        frissen felismert) hardver-adatokhoz csatolja az automata futtatás pontszámait,
        POST-tal feltölti (upsert a machine_id-re), majd frissíti a ranglistát a nézetben.
        A `name` a felhasználó által megadott gépnév (a ranglistán ez jelenik meg); ha üres,
        a felismert 'proci / RAM / videokártya' összetett név a tartalék. A GPU-eredmény a
        'furmark' mezőbe kerül, és KOMPATIBILITÁSBÓL a régi 'heaven' oszlopba is ugyanez
        íródik - így a meglévő felhő-táblázat sémáját nem kell átalakítani."""
        result = getattr(self, '_bench_result', None)
        if not result or result['blockers']:
            ok = result['blockers'][0] if result else 'Előbb futtasd le a benchmarkot.'
            logging.warning(f"[BENCHMARK] Feltöltés MEGTAGADVA: {ok}")
            self.emit('toast', {'message': f'⛔ Nem tölthető fel a ranglistára. {ok}', 'type': 'error'})
            self.emit('benchmark_upload_result', {'ok': False})
            return
        cinebench_score, furmark_fps = result['cinebench'], result['furmark']

        def worker():
            try:
                specs = getattr(self, '_bench_specs', None) or gather_machine_specs(self._run)
                self._bench_specs = specs
                display_name = (name or '').strip() or specs.get('machine_name', 'PC')
                # A felhő a machine_id-re upsertel, ezért a KULCS a gép + a beírt név együtt
                # (machine_row_id): más névvel ugyanarról a gépről ÚJ sor lesz, nem felülírás
                # (2026-07-30, terepen bejött adatvesztés). A puszta hardver-azonosítót külön
                # mezőben (hw_id) is elküldjük - ha a táblázatban nincs ilyen oszlop, a
                # felhő-oldal egyszerűen eldobja (mint a 'furmark' mezőt is).
                hw_id = specs.get('machine_id', '')
                row_id = machine_row_id(hw_id, display_name)
                existing = self._bench_existing_row(row_id, hw_id)
                entry = {
                    'machine_id': row_id,
                    'hw_id': hw_id,
                    'machine_name': display_name,
                    'cpu': specs.get('cpu', ''),
                    'motherboard': specs.get('motherboard', ''),
                    'ram': specs.get('ram', ''),
                    'gpu': order_gpus_by_measured(specs.get('gpu', ''), getattr(self, '_bench_renderer', None)),
                    'cinebench': cinebench_score if cinebench_score is not None else '',
                    'furmark': furmark_fps if furmark_fps is not None else '',
                    'heaven': furmark_fps if furmark_fps is not None else '',
                    'ts': datetime.now().strftime('%Y-%m-%d %H:%M'),
                    'build': common.BUILD_NUMBER,
                }
                logging.info(f"[BENCHMARK] Feltöltés a ranglistára: name={display_name!r}, "
                             f"cinebench={cinebench_score}, furmark={furmark_fps}, "
                             f"azonosító={row_id!r} ({'meglévő sor frissítése' if existing else 'új sor'})")
                core_upload_result(self._run, entry)
                # A visszajelzés megmondja, FRISSÍTÉS volt-e vagy új sor: így a szerviz azonnal
                # látja, ha egy korábbi mérését írta át (ugyanazzal a névtel), nem utólag.
                if existing:
                    msg = (f"🔄 A(z) „{display_name}” nevű meglévő eredmény FRISSÍTVE a ranglistán "
                           "(ugyanaz a gép + ugyanaz a név).")
                else:
                    msg = '🏆 Eredmény sikeresen feltöltve a ranglistára (új sor)!'
                self.emit('toast', {'message': msg, 'type': 'success'})
                # Siker: a nézet bezárja a futtató panelt + visszaállítja a gombot.
                self.emit('benchmark_upload_result', {'ok': True})
                # A frissített ranglista automatikus visszaküldése a nézetbe. KÜLÖN try:
                # a feltöltés ekkor MÁR SIKERÜLT, egy elbukó újraolvasás nem jelenthető
                # "Feltöltési hiba"-ként (a szerviz újratöltene egy már feltöltött mérést).
                try:
                    self.emit('leaderboard_data', core_fetch_leaderboard(self._run))
                except Exception as e:
                    logging.warning(f"[BENCHMARK] A feltöltés SIKERÜLT, de a ranglista újraolvasása "
                                    f"nem ({e}) - a nézet a 🔄 gombbal frissíthető.")
            except Exception as e:
                logging.error(f"[BENCHMARK] Feltöltés hiba: {e}")
                self.emit('toast', {'message': f'❌ Feltöltési hiba: {e}', 'type': 'error'})
                # Hiba: a gomb visszaáll, az eredmény-kártya NYITVA marad (a pontok megmaradnak).
                self.emit('benchmark_upload_result', {'ok': False})
        threading.Thread(target=worker, daemon=True, name="bench-upload").start()
