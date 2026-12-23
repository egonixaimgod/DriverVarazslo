"""Benchmark - KÖZÖS mag: a stresstools.zip-be csomagolt benchmark exe-k megkeresése,
a gép hardver-adatainak begyűjtése (CPU/alaplap/RAM/GPU) a felhő-ranglistához, a végpont
beállításának tárolása, és a ranglista felhő-oldali le-/feltöltése.

A felhő-oldal egy egyszerű HTTP protokoll (Google Apps Script webalkalmazás vagy más
backend, lásd benchmark_leaderboard_setup.md): GET -> teljes ranglista JSON tömbként,
POST (JSON body) -> egy gép eredményének beszúrása/frissítése a machine_id alapján.

Fontos: a hálózati hívások a friss-Windows tanúsítvány-fallbackkel mennek (ugyanaz az elv,
mint a stresstools/block.bat letöltéseknél): CSAK CERTIFICATE_VERIFY_FAILED esetén esünk
vissza PowerShell (schannel) Invoke-WebRequest-re, a tanúsítvány-ellenőrzés ott is TELJES
értékű - ez NEM ellenőrzés-megkerülés."""

# === AUTO-IMPORTS ===
import os
import json
import logging
import fnmatch
import hashlib
import unicodedata
import winreg
from app.common import _ps_quote
from app.benchmark_defs import BENCH_TOOLS
from app.benchmark_defs import BENCHMARK_API_URL_DEFAULT
from app.report_core import physical_gpus
# === /AUTO-IMPORTS ===


def find_bench_tool_exes(stress_dir, keys):
    """Megkeresi a kicsomagolt stresstools mappában a megadott BENCH_TOOLS kulcsokhoz
    tartozó exe-ket (os.walk-kal, tetszőleges almappa-mélységben). A STRESS-oldali
    _find_stress_tool_exes párja, de a BENCH_TOOLS listával. Visszaad: {key: útvonal|None}.
    Egy kulcson belül a filenames-lista SORRENDJE prioritás (a legkorábbi találat nyer)."""
    candidates = {key: {} for key in keys}
    if not stress_dir or not os.path.isdir(stress_dir):
        return {key: None for key in keys}
    for root, dirs, files in os.walk(stress_dir):
        for file in files:
            fl = file.lower()
            for key in keys:
                for idx, pattern in enumerate(BENCH_TOOLS[key][1]):
                    if '*' in pattern or '?' in pattern:
                        matched = fnmatch.fnmatch(fl, pattern)
                    else:
                        matched = (fl == pattern)
                    if matched and idx not in candidates[key]:
                        candidates[key][idx] = os.path.join(root, file)
    return {key: (candidates[key][min(candidates[key])] if candidates[key] else None) for key in keys}


# ============================================================================
# Automata benchmark-futtatás: parancs-építők + pontszám-parserek (tiszta függvények,
# a gui/benchmark.py run_benchmark_suite-je hívja őket; offline is tesztelhetők)
# ============================================================================
def build_cinebench_cmd(exe_path):
    """A Cinebench parancssori multi-core futtatásának teljes parancsa. A CLI-módban a
    Cinebench NEM nyit ablakot: a stdout-ra írja a folyamatot és a végén a "CB <pont>"
    sort, majd kilép - a hívó a stdout-ot fájlba irányítja és a parse_cinebench_output-tal
    olvassa ki a pontszámot."""
    from app.benchmark_defs import CINEBENCH_CLI_ARGS
    return [exe_path] + list(CINEBENCH_CLI_ARGS)


def parse_cinebench_output(text):
    """A Cinebench CLI stdout-jából a multi-core pontszám kiolvasása. A kimenet végén
    (R20/R23 azonos) egy "CB <float>" sor áll - az UTOLSÓ ilyet vesszük (a futás közben
    részpontszám is előfordulhat). None, ha nincs értelmezhető pontszám - a hívó ebből
    tudja, hogy a futás nem adott eredményt."""
    if not text:
        logging.warning("[BENCHMARK] Cinebench: üres kimenet - nincs pontszám.")
        return None
    matches = _re.findall(r'\bCB\s+([0-9]+(?:[.,][0-9]+)?)', text)
    if not matches:
        tail = text.strip()[-400:]
        logging.warning(f"[BENCHMARK] Cinebench: nem található 'CB <pont>' sor a kimenetben. "
                        f"A kimenet vége: {tail!r}")
        return None
    score = float(matches[-1].replace(',', '.'))
    logging.info(f"[BENCHMARK] Cinebench pontszám kiolvasva: {score} "
                 f"({len(matches)} 'CB' sorból az utolsó)")
    return score


def build_furmark_cmd(exe_path, width=None, height=None, frames=None):
    """A FurMark 1.x parancssori benchmark-futtatás teljes parancsa (/nogui /benchmark
    /max_time /width /height /msaa /xtreme_burning /log_score ... - a beállítások mind a
    benchmark_defs.py-ban).

    A `width`/`height` az ABLAKKERET-KOMPENZÁCIÓHOZ írja felül a névleges ablakméretet: a
    FurMark a kliens-területre renderel, tehát a kért méretnél kisebb kép jön ki, és a
    különbséget (keret + címsor) gépenként külön kell ráhagyni, hogy mindenhol pontosan a
    névleges felbontás renderelődjön. Alapesetben (None) a névleges méret megy.

    `frames`: idő helyett ennyi képkockáig mér (gyenge kártya, `FURMARK_PRECISE_BELOW_FRAMES`);
    a terhelés ugyanaz, csak a megállás feltétele más."""
    from app.benchmark_defs import FURMARK_CLI_ARGS, FURMARK_BENCH_WIDTH, FURMARK_BENCH_HEIGHT
    args = list(FURMARK_CLI_ARGS)
    if width and width != FURMARK_BENCH_WIDTH:
        args = [f'/width={width}' if a.startswith('/width=') else a for a in args]
    if height and height != FURMARK_BENCH_HEIGHT:
        args = [f'/height={height}' if a.startswith('/height=') else a for a in args]
    if frames:
        args = [f'/max_frames={frames}' if a.startswith('/max_time=') else a for a in args]
    return [exe_path] + args


def parse_resolution(res_str):
    """Egy '1002x712' alakú felbontás-szöveg -> (1002, 712), vagy None, ha nem értelmezhető.
    A FurMark score-fájljának [Resolution=...] mezőjéhez (parse_furmark_scores)."""
    if not res_str:
        return None
    m = _re.match(r'^\s*(\d+)\s*[xX*]\s*(\d+)\s*$', str(res_str))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def furmark_frame_delta(req_w, req_h, actual_res, max_dx, max_dy):
    """Az ablakkeret + címsor mérete: a KÉRT ablakméret és a TÉNYLEGESEN renderelt felbontás
    különbsége. Ennyivel kell nagyobb ablakot kérni, hogy a névleges felbontás jöjjön ki.
    Élőben mért értékek: 22x56 px egy 125%-ra skálázott gépen, 16x39 px egy 100%-oson - épp
    ezért gépfüggő, és épp ezért kell tanulni, nem beégetni.

    None-t ad, ha az érték nem hihető keretméret:
      - nem értelmezhető a felbontás,
      - a tényleges NAGYOBB a kértnél (elvileg lehetetlen),
      - a különbség a korlátok fölött van - az már nem keret, hanem CSONKULÁS. Ezt tanulásként
        elfogadva a következő futás még nagyobb ablakot kérne, ami még jobban csonkulna: a
        hívó ilyenkor inkább feladja a kompenzációt, mint hogy elszabaduljon."""
    actual = parse_resolution(actual_res)
    if not actual:
        return None
    dx, dy = req_w - actual[0], req_h - actual[1]
    if dx < 0 or dy < 0:
        logging.warning(f"[BENCHMARK] FurMark keretméret: a renderelt felbontás NAGYOBB a kértnél "
                        f"(kért {req_w}x{req_h}, tényleges {actual_res}) - nem tanulunk belőle.")
        return None
    if dx > max_dx or dy > max_dy:
        logging.warning(f"[BENCHMARK] FurMark keretméret: a különbség ({dx}x{dy}) túl nagy egy "
                        f"ablakkerethez (korlát {max_dx}x{max_dy}) - ez csonkulás, nem keret "
                        f"(kért {req_w}x{req_h}, tényleges {actual_res}); nem tanulunk belőle.")
        return None
    return dx, dy


def plan_furmark_size(nominal_w, nominal_h, delta, work_area=None):
    """A KÖVETKEZŐ FurMark futás ablakmérete. Visszaad: (szélesség, magasság, kompenzált-e).

    Ha ismerjük a gép keretméretét (`delta`), akkor annyival nagyobb ablakot kérünk, hogy a
    kliens-terület pontosan a névleges felbontás legyen. Ha a kompenzált ablak már nem férne
    bele a munkaterületbe (`work_area`), NEM kompenzálunk: ott a kép úgyis csonkulna, és a
    csonkított eredmény rosszabb, mint a névleges kérés. `work_area=None` = nem tudjuk,
    elfér-e -> a kompenzáció megy, a futás utáni [Resolution=..] ellenőrzés úgyis kiszűri."""
    if not delta or (delta[0] == 0 and delta[1] == 0):
        return nominal_w, nominal_h, False
    w, h = nominal_w + delta[0], nominal_h + delta[1]
    if work_area and (w > work_area[0] or h > work_area[1]):
        logging.warning(f"[BENCHMARK] FurMark keret-kompenzáció kihagyva: a kompenzált ablak "
                        f"({w}x{h}) nem fér bele a munkaterületbe ({work_area[0]}x{work_area[1]}) - "
                        f"a névleges {nominal_w}x{nominal_h} megy, a renderelt kép kisebb lesz.")
        return nominal_w, nominal_h, False
    return w, h, True


def furmark_score_sizes(exe_dir):
    """A FurMark mappájában lévő score-fájlok mérete: {útvonal: bájt}. A futás ELŐTT kell elmenteni, mert a
    fájl bővülő napló: csak ami utána íródott bele, az a mostani futásé (`read_new_furmark_scores`)."""
    try:
        paths = [os.path.join(exe_dir, fn) for fn in os.listdir(exe_dir)
                 if fn.lower().endswith('.txt') and 'score' in fn.lower()]
        return {p: os.path.getsize(p) for p in paths}
    except OSError as e:
        logging.warning(f"[BENCHMARK] FurMark score-fájl keresési hiba ({exe_dir}): {e}")
        return {}


def read_new_furmark_scores(exe_dir, before):
    """Amit a MOSTANI futás írt a score-fájlba, vagy None. A régi változat a fájl idejét nézte 5 mp
    ráhagyással: ha egy futás összeomlott, az előző (pár mp-es) futás sorát olvasta be újra (2026-12-23)."""
    for path, size in furmark_score_sizes(exe_dir).items():
        old = before.get(path, 0)
        if size == old:
            continue
        try:
            with open(path, 'rb') as fh:
                fh.seek(old if size > old else 0)       # kisebb lett: újrakezdett fájl
                text = fh.read().decode('utf-8', 'replace')
        except OSError as e:
            logging.error(f"[BENCHMARK] FurMark score-fájl olvasási hiba ({path}): {e}")
            return None
        logging.info(f"[BENCHMARK] FurMark eredmény-sor: {text.strip()[-400:]!r}")
        return text
    logging.warning(f"[BENCHMARK] A mostani FurMark futás nem írt eredményt (score-fájlok: {before}).")
    return None


def parse_furmark_scores(text):
    """A FurMark score-fájl (append-napló) UTOLSÓ bejegyzéséből az FPS (és a pontszám)
    kiolvasása. A fájlformátum ERŐSEN verziófüggő, ezért több mintát próbálunk, mindig az
    utolsó találatot véve. Visszaad: {'fps', 'score', 'resolution', 'mode', 'msaa', 'renderer'}
    vagy None, ha semmi értelmezhető nincs a szövegben. A 'renderer' az a kártya, amelyik
    TÉNYLEGESEN rajzolt (két GPU-s gépen nem biztos, hogy az, amelyiket mérni akartuk).

    Az 'msaa' azért kell, mert 2026-07-31 óta 8x MSAA-val mérünk: egy régi kártyán/driveren a
    kért mintavétel CSENDBEN lejjebb eshet, és akkor az az FPS nem hasonlítható a többihez.
    A hívó ezt összeveti a kért értékkel és eltérésnél WARNING-ot ír (a torzítás sosem néma).

    Formátumok (a sorrend prioritás):
      1. FurMark 1.39.x (TEREPEN MÉRT, 2026-07-29 - ez NEM ír sem 'FPS', sem 'points' szót,
         emiatt bukott el az első kiadás és jelent meg 'a FurMark nem indult el'-ként):
           AMD Radeon RX 6500 XT - [FRAMES=618] - [TIME_MS=10000] - [Resolution=1898x1024]
           - [MSAA=0X] - [Mode=Windowed] - GPU Temp Max=... - FurMark 1.39.3.0 - [Date=...]
         Innen az FPS SZÁMÍTOTT érték: FRAMES / (TIME_MS / 1000). /max_frames módban ugyanez
         fordított sorrendben, valódi eltelt idővel: [TIME_MS=10650] - [Frames=12].
      2. Klasszikus 1.x: "... 3162 points (FPS: 52) ..." vagy "... 3162 points (52 FPS, ...)".
      3. Külön mezők: "FPS: 52" / "52 FPS" és "Score: 3162".
    """
    if not text:
        logging.warning("[BENCHMARK] FurMark: üres score-fájl tartalom.")
        return None
    fps = None
    score = None
    resolution = None
    mode = None
    msaa = None

    # Az 1.39-es sor minden mezője EGY futásé: csak az utolsó ilyen sort nézzük, különben egy hiányzó
    # mező helyére egy korábbi futásé kerülne.
    rows = [ln for ln in text.splitlines() if _re.search(r'\[\s*FRAMES\s*=', ln, _re.IGNORECASE)]
    if rows:
        text = rows[-1]
    renderer = text.split(' - [')[0].split('/PCIe')[0].strip() or None if rows and ' - [' in text else None

    res_m = _re.findall(r'\[\s*Resolution\s*=\s*([0-9]+x[0-9]+)', text, _re.IGNORECASE)
    if res_m:
        resolution = res_m[-1]
    mode_m = _re.findall(r'\[\s*Mode\s*=\s*([A-Za-z]+)', text, _re.IGNORECASE)
    if mode_m:
        mode = mode_m[-1]
    # "[MSAA=8X]" - a záró X elhagyható, mert verziónként hol van, hol nincs.
    msaa_m = _re.findall(r'\[\s*MSAA\s*=\s*(\d+)\s*X?\s*\]', text, _re.IGNORECASE)
    if msaa_m:
        msaa = int(msaa_m[-1])

    # 1) FurMark 1.39.x: [FRAMES=..] + [TIME_MS=..] -> az FPS-t nekünk kell kiszámolni.
    fr = _re.findall(r'\[\s*FRAMES\s*=\s*(\d+)\s*\]', text, _re.IGNORECASE)
    tm = _re.findall(r'\[\s*TIME_MS\s*=\s*(\d+)\s*\]', text, _re.IGNORECASE)
    if fr and tm and int(tm[-1]) > 0:
        frames, time_ms = int(fr[-1]), int(tm[-1])
        score = frames                      # a FurMark "pontszáma" maga a képkockaszám
        fps = frames * 1000.0 / time_ms
        fps = round(fps, 1 if fps >= 30 else 3)
        logging.info(f"[BENCHMARK] FurMark (1.39-es formátum): FRAMES={frames}, TIME_MS={time_ms} "
                     f"-> FPS={fps}, felbontás={resolution}, MSAA={msaa}, mód={mode}, kártya={renderer!r}")
        return {'fps': fps, 'score': score, 'resolution': resolution, 'mode': mode, 'msaa': msaa,
                'renderer': renderer}

    # 2) A klasszikus 1.x sorok - a FurMark verziónként KÉTFÉLE sorrendet is írt:
    #    "... 3162 points (FPS: 52) ..."  ÉS  "... 3162 points (52 FPS, 60000 ms) ..."
    combo = _re.findall(r'(\d+)\s*points?\s*\(\s*FPS\s*[:=]?\s*(\d+)', text, _re.IGNORECASE)
    if combo:
        score, fps = int(combo[-1][0]), int(combo[-1][1])
    else:
        combo2 = _re.findall(r'(\d+)\s*points?\s*\(\s*(\d+)\s*FPS', text, _re.IGNORECASE)
        if combo2:
            score, fps = int(combo2[-1][0]), int(combo2[-1][1])
    if fps is None:
        # 3) Külön mezők (más verziók): "FPS: 52" vagy "52 FPS", "Score: 3162"
        fps_m = _re.findall(r'\bFPS\s*[:=]\s*(\d+)', text, _re.IGNORECASE)
        if not fps_m:
            fps_m = _re.findall(r'\b(\d+)\s*FPS\b', text, _re.IGNORECASE)
        if fps_m:
            fps = int(fps_m[-1])
    if score is None:
        score_m = _re.findall(r'\bScore\s*[:=]\s*(\d+)', text, _re.IGNORECASE)
        if score_m:
            score = int(score_m[-1])
    if fps is None and score is None:
        tail = text.strip()[-400:]
        logging.warning(f"[BENCHMARK] FurMark: sem FPS, sem Score, sem FRAMES/TIME_MS nem olvasható ki. "
                        f"A fájl vége: {tail!r}")
        return None
    logging.info(f"[BENCHMARK] FurMark eredmény kiolvasva: FPS={fps}, Score={score}, "
                 f"felbontás={resolution}, MSAA={msaa}, mód={mode}")
    return {'fps': fps, 'score': score, 'resolution': resolution, 'mode': mode, 'msaa': msaa,
            'renderer': renderer}


# ============================================================================
# Összehasonlítható-e az eredmény? (2026-12-23, a felhasználó célja: *„mindig minden esetben
# ugyanaz a terhelés fusson minden gépen, így a kapott fps univerzálisan összehasonlítható”*)
# ============================================================================
def is_integrated_gpu(name):
    """Processzorba épített grafika-e a név alapján. Ismeretlen névre False (nem állítunk semmit)."""
    n = _re.sub(r'\((?:R|TM)\)', '', name or '', flags=_re.I)
    if _re.search(r'\bIntel\b', n, _re.I):
        return not _re.search(r'\bArc\s+(?:Pro\s+)?[AB]\d{2,3}\b', n, _re.I)
    # AMD: „Radeon Graphics”, „Radeon 780M Graphics”, „Radeon R7 Graphics”, „Radeon (RX) Vega 3–11 Graphics”;
    # a „Radeon RX 460 Graphics” és a „Radeon RX Vega” (56/64) külön kártya.
    return bool(_re.search(r'\bRadeon\s+(?:R[2-7]\s+|\d{3}M\s+|(?:RX\s+)?Vega\s+(?:[3-9]|1[01])\s+)?Graphics\s*$', n, _re.I))


def parse_nvidia_smi(text):
    """Az `nvidia-smi --query-gpu=… --format=csv,noheader,nounits` első értelmezhető sora:
    {mező: szöveg} a `NVIDIA_SMI_FIELDS` szerint, vagy None (hibaüzenet, üres kimenet)."""
    from app.benchmark_defs import NVIDIA_SMI_FIELDS
    for line in (text or '').splitlines():
        parts = [p.strip() for p in line.split(',')]
        if len(parts) == len(NVIDIA_SMI_FIELDS):
            return dict(zip(NVIDIA_SMI_FIELDS, parts))
    return None


def _power_limits(nv):
    """(mostani, gyári) teljesítménykorlát wattban, vagy None (laptopon a kártya nem adja meg)."""
    try:
        return float(nv['power.limit']), float(nv['power.default_limit'])
    except (KeyError, TypeError, ValueError):
        return None


def screen_fits(work_area, delta=None):
    """Kifér-e a kerettel együtt a 1024x768-as FurMark-kép a munkaterületre? None = nem tudjuk."""
    from app.benchmark_defs import FURMARK_BENCH_WIDTH, FURMARK_BENCH_HEIGHT
    if not work_area:
        return None
    dx, dy = delta or (0, 0)
    return FURMARK_BENCH_WIDTH + dx <= work_area[0] and FURMARK_BENCH_HEIGHT + dy <= work_area[1]


def upload_blockers(res, gpus=(), battery=None, refresh_rates=()):
    """Ami miatt az eredmény NEM tölthető fel a ranglistára: magyar mondatok listája (üres = feltölthető).
    Explicit user decision, 2026-12-23: *„ne lehessen csalni sehogy sem! ne lehessen feltölteni ha nem tud teljes
    értékű normális benchmark lefutni egy 1024-es ablakban”*. Ezért itt az is kizár, amit nem tudunk ellenőrizni
    (kiíratlan képméret vagy élsimítás). `res`: a `_run_furmark_capture` eredménye. Tiszta függvény."""
    from app.benchmark_defs import (FURMARK_BENCH_WIDTH, FURMARK_BENCH_HEIGHT, FURMARK_MSAA,
                                    FURMARK_CAP_TOLERANCE, FURMARK_MIN_COMPARABLE_RUNS)
    out = []
    kell = f'{FURMARK_BENCH_WIDTH}×{FURMARK_BENCH_HEIGHT}'
    renderer, size = res.get('renderer'), res.get('resolution')
    if renderer and is_integrated_gpu(renderer) and any(not is_integrated_gpu(g) for g in gpus):
        out.append(f'A FurMark a beépített grafikán futott ({renderer}), nem a videokártyán. Asztali gépen dugd a '
                   f'monitort a videokártyába, laptopon a Grafikai beállításokban állítsd a FurMarkot nagy '
                   f'teljesítményre, és mérj újra.')
    if not size:
        out.append('A FurMark nem írta ki a kép méretét, ezért nem ellenőrizhető, hogy a teljes kép futott-e. Mérj újra.')
    elif size != kell.replace('×', 'x') and res.get('screen_too_small'):
        out.append(f'Nagyobb felbontás kell: a FurMark {kell}-as képe nem fért ki a kijelzőre, csak '
                   f'{size.replace("x", "×")} lett belőle. Állítsd a képernyőt 1920×1080-ra, vagy köss rá egy Full HD '
                   f'monitort, és mérj újra.')
    elif size != kell.replace('×', 'x'):
        out.append(f'A kép {size.replace("x", "×")} méretű lett {kell} helyett, ezért az FPS nem ugyanahhoz a '
                   f'terheléshez tartozik. Mérj újra.')
    elif res.get('exact_runs') is not None and res['exact_runs'] < FURMARK_MIN_COMPARABLE_RUNS:
        out.append('A FurMark mérései közül csak egy futott le rendesen, a többi leállt vagy nem adott eredményt, '
                   'ezért a szám nem megbízható. Nézd meg a videokártyát és a driverét, és mérj újra.')
    if res.get('msaa') is None:
        out.append('A FurMark nem írta ki az élsimítást, ezért nem ellenőrizhető a terhelés. Mérj újra.')
    elif res['msaa'] != FURMARK_MSAA:
        out.append(f'A videokártya {res["msaa"]}× élsimítással futtatta a kért {FURMARK_MSAA}× helyett, ezért az FPS '
                   f'nem ugyanahhoz a terheléshez tartozik.')
    if battery:
        out.append('A gép akkumulátorról ment, ilyenkor a processzor és a videokártya is visszafogja magát. '
                   'Dugd rá a töltőt, és mérj újra.')
    fps = [f for f in res.get('all_fps') or [] if f]
    if len(fps) > 1 and max(fps) - min(fps) <= max(fps) * FURMARK_CAP_TOLERANCE:
        hz = next((h for h in refresh_rates if h and abs(max(fps) / h - 1) <= FURMARK_CAP_TOLERANCE), None)
        if hz:
            out.append(f'Az FPS pontosan a monitor képfrissítése ({hz:.0f} Hz), ezért valószínűleg V-Sync vagy '
                       f'FPS-korlát fogta vissza. Kapcsold ki a videokártya vezérlőpultjában, és mérj újra.')
    return out


def benchmark_warnings(res, gpus=(), battery=None, refresh_rates=(), nv=None):
    """Minden, amiről a technikusnak tudnia kell: a feltöltést kizáró okok (`upload_blockers`) és a lehúzott
    NVIDIA teljesítménykorlát. Az utóbbi csak figyelmeztet: a terhelés teljes, a kártya lassabbra van állítva
    (laptopon ezt a gyártó is teheti, ott nem lehetne feloldani)."""
    out = upload_blockers(res, gpus, battery, refresh_rates)
    limits = _power_limits(nv) if nv else None
    if limits and limits[0] < limits[1] * 0.97:
        out.append(f'A videokártya teljesítménykorlátja {limits[0]:.0f} W a gyári {limits[1]:.0f} W helyett '
                   f'(pl. MSI Afterburner), ezért lassabb egy gyári beállítású kártyánál.')
    return out


def order_gpus_by_measured(gpu_text, renderer):
    """A ranglista videokártya-szövegében a MÉRT kártya kerül előre; ismeretlen névnél változatlan."""
    names = [g for g in (gpu_text or '').split(', ') if g]
    measured = _clean_gpu(renderer or '').lower()
    return ', '.join(sorted(names, key=lambda g: g.lower() != measured))


# ============================================================================
# "Minden program bezárása a mérés előtt" (a benchmark indítása előtt megkérdezve)
# ============================================================================
def build_close_apps_ps(protected, skip_ids, wait_s):
    """A látható főablakkal rendelkező felhasználói programokat UDVARIASAN bezáró
    PowerShell-szkript. `protected`: kisbetűs folyamatnevek, amelyekhez nem nyúlunk;
    `skip_ids`: további kihagyandó PID-ek (a saját folyamatunk és gyerekei); `wait_s`:
    ennyit várunk a WM_CLOSE után, mielőtt megnézzük, mi maradt nyitva.

    A szkript CloseMainWindow()-t hív (WM_CLOSE), NEM Stop-Process-t: ez ugyanaz, mintha
    a felhasználó az ablak X gombjára kattintana, tehát egy mentetlen dokumentum esetén a
    program rákérdez és NYITVA marad - a munka nem vész el.

    A szűrő feltétele NEM csak `MainWindowHandle -ne 0`, hanem NEM ÜRES `MainWindowTitle`
    is (élő száraz próbán mérve, 2026-07-29): a puszta ablak-leíróra szűrve a lista a
    dev gépen tartalmazta az **svchost.exe**-t (van ablak-leírója, de nincs címe) - egy
    Windows szolgáltatás-gazdának küldött WM_CLOSE szolgáltatást állíthat le. Valódi,
    felhasználói programnak MINDIG van ablakcíme, tehát a cím megléte a helyes szűrő.

    Kimenet (soronként):
      TRY:<név>|<ablakcím>   - próbáltuk bezárni
      CLOSED:<név>           - a várakozás után már nem fut
      STAYED:<név>           - még mindig fut (mentetlen munka / rákérdezett)
      DONE                   - a szkript végigfutott
    """
    prot = ','.join("'" + str(p).replace("'", "''").lower() + "'" for p in protected) or "''"
    skips = ','.join(str(int(i)) for i in skip_ids) or '0'
    return f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
$protect = @({prot})
$skipIds = @({skips})
$targets = @(Get-Process | Where-Object {{
    $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -and $_.Id -ne $PID -and
    ($skipIds -notcontains $_.Id) -and
    ($protect -notcontains $_.ProcessName.ToLower())
}})
foreach ($p in $targets) {{
    $null = $p.CloseMainWindow()
    Write-Output ("TRY:" + $p.ProcessName + "|" + $p.MainWindowTitle)
}}
if ($targets.Count -gt 0) {{ Start-Sleep -Seconds {int(wait_s)} }}
foreach ($p in $targets) {{
    $q = Get-Process -Id $p.Id
    if ($q) {{ Write-Output ("STAYED:" + $p.ProcessName) }}
    else {{ Write-Output ("CLOSED:" + $p.ProcessName) }}
}}
Write-Output "DONE"
"""


def build_find_bench_tools_ps(patterns):
    """A már futó stressz-/benchmark programokat MEGKERESŐ (nem ölő) PowerShell-szkript.
    `patterns`: kisbetűs folyamatnév-minták, '*' jokerrel (a -like operátorhoz).

    Kimenet soronként: 'FOUND:<név>|<pid>', a végén 'DONE'.

    Két dolog itt szándékos, mindkettő terepen szerzett tapasztalat:
      - `$ErrorActionPreference = 'SilentlyContinue'` + `exit 0`: a Get-Process nem
        rendszergazdaként NEM-TERMINÁLÓ hibákat dob a nem olvasható folyamatokra, amitől a
        szkript kilépési kódja 1 lesz, HOLOTT a lista rendben elkészült (élőben mérve:
        returncode=1, miközben a keresés hibátlanul lefutott). Kilépési kódra hagyatkozva
        a hívó eldobná a jó eredményt.
      - a keresés és az ölés SZÉT van választva: a szkript csak listáz, a kilövés a
        Python-oldalon megy taskkill-lel, folyamatonként külön - így minden egyes kilőtt
        folyamat NÉV SZERINT bekerül a debug logba (destruktív lépés)."""
    pats = ','.join("'" + str(p).replace("'", "''").lower() + "'" for p in patterns) or "''"
    return f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
$pats = @({pats})
foreach ($p in @(Get-Process)) {{
    $n = $p.ProcessName.ToLower()
    foreach ($pat in $pats) {{
        if ($n -like $pat) {{ Write-Output ("FOUND:" + $p.ProcessName + "|" + $p.Id); break }}
    }}
}}
Write-Output "DONE"
exit 0
"""


def parse_find_bench_tools_output(text, skip_pids=()):
    """A build_find_bench_tools_ps kimenetének feldolgozása. Visszaad:
    {'found': [(név, pid)], 'ok': bool}. A `skip_pids`-ben megadott folyamatok kimaradnak
    (a saját folyamatunk). Az 'ok' a DONE sor megléte - enélkül a lista hiányos lehet."""
    found, done = [], False
    skip = {int(p) for p in skip_pids}
    for line in (text or '').splitlines():
        line = line.strip()
        if line.startswith('FOUND:'):
            name, _, pid = line[6:].partition('|')
            if pid.strip().isdigit() and int(pid) not in skip:
                found.append((name, int(pid)))
        elif line == 'DONE':
            done = True
    return {'found': found, 'ok': done}


def parse_close_apps_output(text):
    """A build_close_apps_ps kimenetének feldolgozása. Visszaad:
    {'attempted': [(név, ablakcím)], 'closed': [név], 'stayed': [név], 'ok': bool}
    Az 'ok' azt jelzi, hogy a szkript végigfutott (DONE sor) - enélkül a lista hiányos
    lehet, és a hívó ezt jelzi is a felhasználónak."""
    attempted, closed, stayed = [], [], []
    done = False
    for line in (text or '').splitlines():
        line = line.strip()
        if line.startswith('TRY:'):
            body = line[4:]
            name, _, title = body.partition('|')
            attempted.append((name, title))
        elif line.startswith('CLOSED:'):
            closed.append(line[7:])
        elif line.startswith('STAYED:'):
            stayed.append(line[7:])
        elif line == 'DONE':
            done = True
    return {'attempted': attempted, 'closed': closed, 'stayed': stayed, 'ok': done}


def get_machine_id():
    """Stabil HARDVER-azonosító: a Windows MachineGuid-ja (a registry 64 bites nézetéből,
    hogy 32 bites Pythonból is a valódi értéket kapjuk); ha nem olvasható, a gépnévre esünk
    vissza. FIGYELEM: ez már NEM önmagában a ranglista-sor kulcsa - a felhőbe küldött
    machine_id a machine_row_id() által képzett (gép + ranglista-név) összetett kulcs, lásd
    ott, hogy miért."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            guid, _ = winreg.QueryValueEx(key, "MachineGuid")
            if guid:
                return str(guid)
    except Exception as e:
        logging.debug(f"[BENCHMARK] MachineGuid olvasási hiba (gépnévre esünk vissza): {e}")
    return os.environ.get('COMPUTERNAME', 'PC')


# A sor-azonosítóban a névből képzett, olvasható rész hossz-korlátja (a felhő-táblázatban
# ez csak azonosító, nem megjelenített szöveg - a megjelenő név a machine_name mező).
_ROW_ID_NAME_MAX = 40


def machine_row_id(machine_guid, display_name):
    """A ranglista-SOR azonosítója: a gép hardver-azonosítója ÉS a beírt ranglista-név
    együtt. A felhő-oldal erre a mezőre (machine_id) upsertel, tehát EZ dönti el, mi
    számít "ugyanannak a bejegyzésnek".

    Miért nem a puszta MachineGuid (TEREPEN BEJÖTT HIBA, 2026-07-30): ugyanazon a gépen két
    futás KÉT KÜLÖNBÖZŐ névvel a régi sort NÉMÁN felülírta, holott a szerviz szándéka az
    volt, hogy mindkettő fent legyen (előtte/utána mérés, két konfiguráció) - és a
    felülírt pontszám a felhőben visszaszerezhetetlen. Az összetett kulccsal: UGYANAZ a
    név -> a saját sorát frissíti (egy elrontott mérés javítható marad), MÁS név -> új sor.
    Ráadásul KLÓNOZOTT Windowsokon (a szerviz szokása) több fizikai gép ugyanazt a
    MachineGuid-ot hordozza, tehát a puszta GUID ott is némán egymásra írta volna
    különböző gépek eredményeit.

    A kulcs formája: "<guid>|<olvasható-név-szelet>-<6 hexa a névből>". Az olvasható rész
    azért van, mert a táblázatot ember is olvassa; a hexa-lezárás azért, mert a szeletelés
    és az ékezet-lebontás után két KÜLÖNBÖZŐ név is azonos szeletet adhatna (pl. "Gép 1" és
    "gep-1"), az pedig újra néma felülírás lenne. A név előbb normalizálódik (kisbetűs,
    összevont szóközök), így egy elütés nélküli újrafutás - más kis/nagybetűvel vagy
    záró szóközzel - ugyanazt a kulcsot adja, tehát tényleg frissít."""
    guid = str(machine_guid or '').strip() or os.environ.get('COMPUTERNAME', 'PC')
    norm = _re.sub(r'\s+', ' ', str(display_name or '').strip()).lower()
    if not norm:
        logging.info(f"[BENCHMARK] Ranglista-sor azonosító: {guid!r} (nincs megadott név, "
                     "csak a gép-azonosító a kulcs)")
        return guid
    # Ékezet-lebontás (ő/ű is: NFKD -> alap betű + kombináló jel), majd a jelek eldobása.
    ascii_name = ''.join(c for c in unicodedata.normalize('NFKD', norm)
                         if not unicodedata.combining(c))
    slug = _re.sub(r'[^0-9a-z]+', '-', ascii_name).strip('-')[:_ROW_ID_NAME_MAX].strip('-')
    digest = hashlib.sha1(norm.encode('utf-8')).hexdigest()[:6]
    row_id = f"{guid}|{slug}-{digest}" if slug else f"{guid}|{digest}"
    logging.info(f"[BENCHMARK] Ranglista-sor azonosító: {row_id!r} "
                 f"(gép={guid!r}, név={display_name!r} -> normalizált={norm!r})")
    return row_id


# OEM-alapértékek, amiket nem érdemes megjeleníteni (a report_core-ban is szűrt lista).
_OEM_JUNK = {"to be filled by o.e.m.", "default string", "system manufacturer",
             "system product name", "not applicable", "", "none", "o.e.m."}

# Win32_PhysicalMemory.SMBIOSMemoryType -> DDR-generáció (a gépnév "16GB DDR4" formájához).
_DDR_TYPES = {20: 'DDR', 21: 'DDR2', 24: 'DDR3', 26: 'DDR4', 34: 'DDR5', 35: 'DDR5'}

import re as _re


def _clean_cpu(name):
    """A processzornevet olvashatóbbá tisztítja a ranglista-névhez: leszedi a (R)/(TM)
    jelöléseket, a "CPU"/"Processor" szavakat és a záró "@ 3.20GHz" órajelet, a többszörös
    szóközöket összevonja. Pl. "Intel(R) Core(TM) i5-6500 CPU @ 3.20GHz" -> "Intel Core i5-6500",
    "AMD Ryzen 5 5600 6-Core Processor" -> "AMD Ryzen 5 5600 6-Core"."""
    if not name:
        return ''
    n = _re.sub(r'\((?:R|TM|tm|r)\)', '', name)
    n = _re.sub(r'\s*@.*$', '', n)                    # "@ 3.20GHz" és utána minden
    n = _re.sub(r'\bCPU\b', '', n, flags=_re.I)
    n = _re.sub(r'\bProcessor\b', '', n, flags=_re.I)
    n = _re.sub(r'\s+', ' ', n).strip(' -')
    return n


def _clean_gpu(name):
    """A videokártya-nevet rövidíti a ranglista-névhez: leszedi az "NVIDIA GeForce"/"NVIDIA"
    előtagot és a (R)/(TM) jelöléseket. Pl. "NVIDIA GeForce RTX 5080" -> "RTX 5080",
    "Intel(R) HD Graphics 530" -> "Intel HD Graphics 530". A több GPU-t vessző választja."""
    if not name:
        return ''
    parts = []
    for one in name.split(','):
        g = _re.sub(r'\((?:R|TM|tm|r)\)', '', one)
        g = _re.sub(r'NVIDIA GeForce ', '', g)
        g = _re.sub(r'NVIDIA ', '', g)
        g = _re.sub(r'\s+', ' ', g).strip()
        if g:
            parts.append(g)
    return ', '.join(parts)


def gather_machine_specs(run):
    """A ranglistához szükséges hardver-adatok: CPU, alaplap, memória (összes GB + sebesség
    + modulszám), videokártya(k). WMI/CIM lekérdezéssel, PowerShellen keresztül. A `run` a
    hívó subprocess-wrappere (self._run). Visszaad egy dict-et a felhő-sor mezőivel."""
    ps_script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$d = @{}
try { $d.CPU = (Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name) } catch {}
try {
    $bb = Get-CimInstance Win32_BaseBoard | Select-Object -First 1
    $d.BOARDMAN = $bb.Manufacturer
    $d.BOARDPROD = $bb.Product
} catch {}
try {
    $ram = @(Get-CimInstance Win32_PhysicalMemory)
    if ($ram.Count -gt 0) {
        $tot = ($ram | Measure-Object -Property Capacity -Sum).Sum
        $d.RAMGB = [math]::Round($tot / 1GB)
        $d.RAMSPEED = ($ram | Select-Object -First 1 -ExpandProperty Speed)
        $d.RAMCOUNT = $ram.Count
        $d.RAMTYPE = ($ram | Select-Object -First 1 -ExpandProperty SMBIOSMemoryType)
    }
} catch {}
try {
    $d.GPUS = @(Get-CimInstance Win32_VideoController | Where-Object {
        $_.Name -and $_.Name -notmatch 'Microsoft Basic|Remote Display|Virtual|Parsec|Meta |DisplayLink|IddCx'
    } | Select-Object Name, PNPDeviceID, ConfigManagerErrorCode)
} catch {}
$d | ConvertTo-Json -Compress -Depth 3
"""
    data = {}
    try:
        res = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script], encoding='utf-8')
        if res and res.stdout and res.stdout.strip():
            data = json.loads(res.stdout.strip())
    except Exception as e:
        logging.error(f"[BENCHMARK] Hardver-lekérdezés hiba: {e}")

    cpu = _clean_cpu((data.get('CPU') or '').strip()) or 'Ismeretlen processzor'

    man = (data.get('BOARDMAN') or '').strip()
    prod = (data.get('BOARDPROD') or '').strip()
    if man.lower() in _OEM_JUNK:
        man = ''
    if prod.lower() in _OEM_JUNK:
        prod = ''
    board = (man + ' ' + prod).strip() or 'Ismeretlen alaplap'

    ram_gb = data.get('RAMGB')
    ram_speed = data.get('RAMSPEED')
    ram_count = data.get('RAMCOUNT')
    ddr = _DDR_TYPES.get(data.get('RAMTYPE'))
    if ram_gb:
        ram = f"{ram_gb} GB"
        if ram_speed:
            ram += f" {ram_speed} MHz"
        if ram_count:
            ram += f" ({ram_count} modul)"
        # Rövid forma a gépnévhez: "16GB DDR4"
        ram_short = f"{ram_gb}GB" + (f" {ddr}" if ddr else "")
    else:
        ram = 'Ismeretlen memória'
        ram_short = ''

    # Csak a valódi (PCI) kártyák: a ranglistán „JZFSDisplayDriver Device, RTX 3080” állt (2026-12-23).
    gpus = data.get('GPUS') or []
    gpus = [g['Name'].strip() for g in physical_gpus([gpus] if isinstance(gpus, dict) else gpus)]
    gpu = _clean_gpu(', '.join(gpus)) or 'Ismeretlen videokártya'

    # A gép "neve" a ranglistában: proci / RAM / videokártya (a Windows gépnév - pl. "16065"
    # - semmitmondó lenne). A machine_id (a dedup kulcsa) továbbra is a MachineGuid.
    name_parts = [p for p in [cpu, ram_short, gpu] if p and not p.startswith('Ismeretlen')]
    machine_name = ' / '.join(name_parts) if name_parts else os.environ.get('COMPUTERNAME', 'PC')

    return {
        'cpu': cpu,
        'motherboard': board,
        'ram': ram,
        'gpu': gpu,
        'gpus': gpus,
        'machine_id': get_machine_id(),
        'machine_name': machine_name,
    }


# ============================================================================
# Végpont
# ============================================================================
def resolve_endpoint():
    """A felhő-ranglista végpont URL-je - fixen a programba drótozva (benchmark_defs.py:
    BENCHMARK_API_URL_DEFAULT). Szándékosan nincs futásidejű felülírás/beállítás: minden
    exébe alapból ugyanaz a végpont kerül, módosítani a forrásban (benchmark_defs.py) lehet.
    Üres string, ha nincs beállítva (a nézet ilyenkor "nincs beállítva" állapotot mutat)."""
    return BENCHMARK_API_URL_DEFAULT


# ============================================================================
# HTTP (friss-Windows tanúsítvány-fallbackkel)
# ============================================================================
def _http_via_powershell(run, url, method, body):
    """CSAK a CERTIFICATE_VERIFY_FAILED-ágon hívjuk (friss Windows, hiányos gyökértár):
    PowerShell (schannel) Invoke-WebRequest, TELJES tanúsítvány-ellenőrzéssel. POST esetén
    a JSON body-t ideiglenes fájlba írjuk és -InFile-lal küldjük (így semmilyen idézőjel/
    speciális karakter nem törheti meg a generált parancsot)."""
    tls = "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; "
    tmp = None
    try:
        if method == 'POST':
            import tempfile
            tf = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
            tf.write(body or '')
            tf.close()
            tmp = tf.name
            ps = ("$ProgressPreference='SilentlyContinue'; " + tls +
                  f"(Invoke-WebRequest -Uri '{_ps_quote(url)}' -Method Post -InFile '{_ps_quote(tmp)}' "
                  "-ContentType 'application/json' -UseBasicParsing).Content")
        else:
            ps = ("$ProgressPreference='SilentlyContinue'; " + tls +
                  f"(Invoke-WebRequest -Uri '{_ps_quote(url)}' -UseBasicParsing).Content")
        res = run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', ps], timeout=40)
        if not res or res.returncode != 0:
            raise Exception("A PowerShell (schannel) HTTP hívás sikertelen.")
        return res.stdout or ''
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except Exception as e:
                logging.debug(f"[BENCHMARK] ideiglenes POST-fájl törlése sikertelen: {e}")


def _http_request(run, url, method='GET', body=None, timeout=25):
    """HTTP kérés a ranglista-végponthoz. Elsőként Python urllib (teljes SSL-ellenőrzés);
    CSAK CERTIFICATE_VERIFY_FAILED esetén esünk vissza PowerShell (schannel) hívásra."""
    import urllib.request
    import urllib.error
    import ssl
    ctx = ssl.create_default_context()
    headers = {'User-Agent': 'DriverVarazslo', 'Content-Type': 'application/json'}
    data = body.encode('utf-8') if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
            return resp.read().decode('utf-8', errors='replace')
    except (urllib.error.URLError, ssl.SSLError) as e:
        # MINDEN TLS-hibára a schannel-tartalék (CLAUDE.md 8.; a közös letöltő szabálya) -
        # eddig csak a CERTIFICATE_VERIFY_FAILED-re, így egy régi Windows UNEXPECTED_EOF-ja
        # a napló-feltöltést és a ranglistát is elvitte (2026-10-12).
        from app import common
        if not common._should_try_ps_download(e):
            raise
        logging.warning(f"[BENCHMARK] Python SSL/TLS hiba ({e}) - "
                        "áttérés PowerShell (schannel) hívásra, teljes tanúsítvány-ellenőrzéssel...")
        return _http_via_powershell(run, url, method, body)


def fetch_leaderboard(run):
    """A teljes ranglista lekérése a felhőből. Visszaad egy dict-et:
      {'configured': bool, 'entries': [...], 'error': str|None}
    'configured' False, ha nincs beállítva a végpont (a nézet ilyenkor beállítást kér)."""
    url = resolve_endpoint()
    if not url:
        return {'configured': False, 'entries': []}
    try:
        txt = _http_request(run, url, 'GET')
        if not (txt and txt.strip()):
            raise Exception('a ranglista-végpont üres választ adott')   # nem "üres ranglista"
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            entries = parsed.get('entries', []) or []
        elif isinstance(parsed, list):
            entries = parsed
        else:
            entries = []
        return {'configured': True, 'entries': entries}
    except Exception as e:
        logging.error(f"[BENCHMARK] Ranglista lekérés hiba: {e}")
        return {'configured': True, 'entries': [], 'error': str(e)}


def upload_result(run, entry):
    """Egy gép eredményének feltöltése a felhő-ranglistára (POST). A felhő-oldal a
    machine_id alapján upsertel. Hibánál kivételt dob."""
    url = resolve_endpoint()
    if not url:
        raise Exception("A felhő-ranglista végpont nincs beállítva (add meg a Benchmark nézet ⚙️ beállításánál).")
    body = json.dumps(entry, ensure_ascii=False)
    txt = _http_request(run, url, 'POST', body=body)
    # NEM-JSON / ÜRES VÁLASZ = HIBA (2026-10-12): az Apps Script hibánál HTML-oldalt ad,
    # a régi `{}` ebből "feltöltve"-t csinált (ugyanaz, mint a napló-feltöltésnél).
    try:
        resp = json.loads(txt) if txt and txt.strip() else None
    except ValueError:
        resp = None
    if not isinstance(resp, dict):
        raise Exception("A szerver válasza nem értelmezhető" + (f": {(txt or '')[:120]}" if txt else " (üres válasz)"))
    if resp.get('ok') is False:
        raise Exception(resp.get('error') or "A szerver hibát jelzett a feltöltéskor.")
    return True
