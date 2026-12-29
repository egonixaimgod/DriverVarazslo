"""DriverVarázsló CLI - a teljes szöveges felület (run_cli_mode).

MIÉRT LÉTEZIK EZ TELJES ÉRTÉKŰ FELÜLETKÉNT (explicit user decision, 2026-08-29): a bolt
régi gépein a grafikus felület használhatatlanul lassú - a felhasználó szavaival *"basszus
10 percig gondolkodik hogy mit kene nyomni"* -, mert a WebView2 + .NET réteg ott túl nehéz.
A CLI viszont mindenhol elindul, ahol van cmd. Ezért a CLI NEM "szűkített változat": minden
funkciót tudnia kell, amit a GUI, és közben áttekinthetőnek kell lennie.

HOGYAN: a menü a `CliApi`-t hajtja, ami ugyanazokat a feature-mixineket kapja meg, mint a
GUI (lásd app/cli/api.py és app/cli/bridge.py). Itt tehát NINCS üzleti logika - csak
menüszerkezet, bekérés és az eredmény megjelenítése. Ha egy funkció viselkedését kell
javítani, az a mixinben/`_core`-ban történik, és a GUI-val együtt javul.

AZ ÚJRAINDÍTÁS-LÁNC IS MŰKÖDIK CLI-BŐL: a `--resume-*` kapcsolókkal induló példány NEM a
menüt hozza fel, hanem azonnal folytatja a láncot (lásd lentebb). Az ütemezett feladat a
`--cli` kapcsolót is továbbviszi (app/gui/autofix.py: _schedule_autofix_resume), különben a
folytatás a grafikus felületet indítaná - pont azon a gépen, ahol az nem használható.
"""

# === AUTO-IMPORTS ===
import sys
import logging
import builtins
from app import backup_core
from app import common
from app.cli import console as ui
from app.cli.api import CliApi
from app.wusettings_core import AUTOFIX_WU_PAUSE_DAYS
# === /AUTO-IMPORTS ===


def _install_input_logging():
    """Minden CLI input() hívás (menüválasztás, útvonal-megadás, i/n megerősítés)
    bekerüljön a debug logba [CLI-INPUT]-ként - a GUI-oldali UI-akció logolás párja:
    terepi hibakereséskor e nélkül nem rekonstruálható, mit választott a felhasználó.
    A builtins.input-ot cseréljük, így minden modul beolvasása logolódik, hívóhelyenkénti
    módosítás nélkül. Csak a CLI mód futtatja, és idempotens."""
    real_input = builtins.input
    if getattr(real_input, '_dv_logged', False):
        return
    def _logged_input(prompt=''):
        try:
            val = real_input(prompt)
        except (EOFError, KeyboardInterrupt) as e:
            logging.info(f"[CLI-INPUT] {str(prompt).strip()!r} -> megszakítva ({type(e).__name__})")
            raise
        logging.info(f"[CLI-INPUT] {str(prompt).strip()!r} -> {val!r}")
        return val
    _logged_input._dv_logged = True
    builtins.input = _logged_input


# ---------------------------------------------------------------------------
# KÉPERNYŐ-KERET
# ---------------------------------------------------------------------------

def _log_console_state():
    """A konzol TÉNYLEGES állapota a naplóba, a menü megrajzolása előtt.

    Rule 0: egy "fekete ablak, nem történik semmi" jelentés e nélkül megválaszolhatatlan -
    pontosan ez történt 2026-08-31-én. Amit rögzítünk: van-e konzolablak, mik a szabvány
    handle-ök, milyen objektum a sys.stdout, mi a kódolása, tty-e, és sikerül-e ténylegesen
    ráírni. Az utolsó a döntő: ha az `írás-teszt` hibát ad, a stream nem vezet sehova."""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        out = getattr(sys, 'stdout', None)
        try:
            tty = bool(out and out.isatty())
        except Exception:
            tty = None
        proba = 'OK'
        try:
            out.write('')
            out.flush()
        except Exception as e:
            proba = f'HIBA: {e}'
        logging.info(
            f"[CLI-KONZOL] ablak={bool(k.GetConsoleWindow())} "
            f"stdout={type(out).__name__} kódolás={getattr(out, 'encoding', None)} "
            f"tty={tty} írás-teszt={proba} "
            f"handle(out)={k.GetStdHandle(-11)} handle(in)={k.GetStdHandle(-10)} "
            f"kimeneti-kódlap={k.GetConsoleOutputCP()}")
    except Exception as e:
        logging.warning(f"[CLI-KONZOL] Az állapot lekérdezése nem sikerült: {e}")


def _sync(api, fn, *a, **kw):
    """Egy API-hívás lefuttatása ÉS a közben indított háttérszálak bevárása.

    KÖTELEZŐ minden olyan hívásnál, ami után AZONNAL kiolvassuk az eredményét
    (`_cli_take`): a GUI-mixinek egy része saját szálon dolgozik, és enélkül a menü a
    munka befejezése előtt olvasna - üres listát kapna, ami néma hamis eredmény."""
    return api._cli_sync(lambda: fn(*a, **kw))


def _admin_warning():
    """Ha nem adminként futunk, azt KI KELL MONDANI, és nem egyszer.

    Enélkül a legtöbb funkció némán üres eredményt ad: a `dism /Online /Get-Drivers`
    például `Error: 740`-nel elszáll, a lista pedig 0 driverként jelenik meg - a technikus
    ezt "a gépen nincs driver"-ként olvasná. Pontosan az a hibaosztály, amit ez a projekt
    mindenhol üldöz (néma hamis eredmény)."""
    try:
        from app.common import is_admin
        if is_admin():
            return
    except Exception:
        return
    ui.write('')
    ui.panel('NEM RENDSZERGAZDAKÉNT FUTSZ', [
        'A driver-műveletek (listázás, törlés, telepítés) rendszergazdai jogot igényelnek,',
        'és e nélkül ÜRES eredményt adnak — nem azért, mert nincs mit mutatni.',
        '',
        'Zárd be, és indítsd a programot "Futtatás rendszergazdaként" módon.',
    ], color=ui.RED)


def _header(api, screen=''):
    ui.clear()
    sub = f"Build {common.BUILD_NUMBER}"
    if api.target_os_path:
        sub += f"  ·  OFFLINE CÉL: {api.target_os_path}"
    else:
        sub += "  ·  Jelenlegi rendszer (online)"
    if screen:
        sub += f"  ·  {screen}"
    ui.title('DriverVarázsló  ·  CLI', sub)


def _ask_log_period():
    """A napló-letöltés időszaka (logupload_core.LOG_PERIODS kulcsa). A sorszám mellett a
    nyers kulcs (7/30/365/today/all) is elfogadott; ismeretlen értékre a mag WARNING-ot ír,
    és mindent letölt."""
    v = ui.ask('Időszak (1=Ma, 2=7 nap, 3=30 nap, 4=1 év, 5=Összes)', '2')
    return {'1': 'today', '2': '7', '3': '30', '4': '365', '5': 'all'}.get(v, v)


def _run_screen(api, title_text, fn):
    """Egy művelet lefuttatása saját képernyőn, egységes lezárással."""
    _header(api, title_text)
    api._cli_reset_events()
    try:
        # _cli_sync: a GUI-mixinek egy része saját háttérszálat indít; enélkül a menü a
        # munka befejezése ELŐTT rajzolna eredményt (lásd a bridge magyarázatát).
        api._cli_sync(fn)
    except KeyboardInterrupt:
        ui.warn('Megszakítva.')
    except Exception as e:
        logging.error(f"[CLI] '{title_text}' hibára futott: {e}", exc_info=True)
        ui.err(f"Hiba: {e}")
    ui.pause()


# ---------------------------------------------------------------------------
# 1. DRIVEREK KEZELÉSE
# ---------------------------------------------------------------------------

def _drivers_list(api):
    """A third-party driverek listája. Az "ÖSSZES driver" mód (a Windows sajátjai) 2026-10-13
    óta a CLI-ből is kikerült, ugyanúgy, mint a GUI-ból (explicit user decision)."""
    ui.info('Driverek lekérdezése (dism) — ez 15-50 másodperc is lehet...')
    _sync(api, api.load_drivers)
    data = api._cli_take('drivers_loaded', {})
    drivers = data.get('drivers') or []
    if data.get('error'):
        ui.err(str(data['error']))
    return drivers


def _drivers_usage_info(api, drivers):
    """A teljes válasz: használat + GÉP-TÉRKÉP (`machine`), ugyanabból az egy hívásból,
    mint a GUI-ban. Hibánál/offline üres dict."""
    ui.info('Használat felderítése (eszközök, kernel-szolgáltatások, szűrő-driverek)...')
    info = api.get_driver_usage(drivers) or {}
    if info.get('offline'):
        ui.dim('Offline mód: a futó rendszer állapota nem mond semmit a cél-lemez csomagjairól.')
        return {}
    if info.get('error'):
        ui.warn(f"A használat-felderítés nem futott le: {info['error']}")
        return {}
    usage = info.get('usage') or {}
    c = info.get('counts') or {}
    if usage:
        ui.ok(f"{c.get('active', 0)} csomagot használ MOST a gép · "
              f"{c.get('standby', 0)} nincs bedugva · {c.get('idle', 0)} nem fut · "
              f"{c.get('program', 0)} programhoz tartozik · {c.get('unused', 0)} nem használt")
    if info.get('machine_error'):
        ui.dim(f"A gép felépítése nem rajzolható ki: {info['machine_error']}")
    return info


def _machine_what(machine, d):
    """A "Mire való" szöveg egy csomaghoz (a GUI oszlopának megfelelője)."""
    mi = ((machine or {}).get('packages') or {}).get((d.get('published') or '').lower()) or {}
    return mi.get('what') or d.get('class') or ''


# A három állapot CLI-jele. A GUI-val azonos jelentés, csak szűkebb helyen; ASCII
# tartalékkal, mert a magyar OEM kódlapon a szín-emojik nincsenek meg.
_USAGE_MARK = {
    'active':  (ui.GREEN, '🟢 használatban', '[+] hasznalatban'),
    'standby': (ui.YELLOW, '🟡 nincs bedugva', '[~] nincs bedugva'),
    'idle':    (ui.YELLOW, '🟡 nem fut', '[~] nem fut'),
    'program': (ui.YELLOW, '🟡 programé', '[~] programe'),
    'unused':  (ui.DIM, '⚪ nem használt', '[ ] nem hasznalt'),
    'unknown': (ui.DIM, '❔ ismeretlen', '[?] ismeretlen'),
}


def _usage_cell(usage, d):
    st = ((usage or {}).get((d.get('published') or '').lower()) or {}).get('state', 'unknown')
    color, uni, ascii_ = _USAGE_MARK.get(st, _USAGE_MARK['unknown'])
    return color + (uni if ui.UNICODE else ascii_) + ui.RESET


def _drivers_table(drivers, printer_infs=None, usage=None, machine=None):
    rows = []
    for i, d in enumerate(drivers, 1):
        mark = ''
        if printer_infs and (d.get('published') or '').lower() in printer_infs:
            mark = ui.YELLOW + ('🖨 ' if ui.UNICODE else 'P ') + ui.RESET
        # A gép-térkép megléte esetén az "Osztály" helyén a KONKRÉT eszköz / rendeltetés
        # áll - a Windows-osztály a driver gyártójának besorolása, nem az alkatrészé.
        what = _machine_what(machine, d) if machine else (d.get('class') or '')
        row = [str(i), mark + (d.get('published') or ''), d.get('original') or '',
               d.get('provider') or '', what, d.get('version') or '']
        if usage is not None:
            row.insert(1, _usage_cell(usage, d))
        rows.append(row)
    if usage is not None:
        ui.table(['#', 'Használat', 'Published', 'Eredeti INF', 'Gyártó',
                  'Mire való' if machine else 'Osztály', 'Verzió'],
                 rows, widths=[4, 15, 12, 18, 16, 26 if machine else 12, 12])
    else:
        ui.table(['#', 'Published', 'Eredeti INF', 'Gyártó', 'Osztály', 'Verzió'],
                 rows, widths=[4, 12, 22, 20, 14, 16])


def _drivers_usage_screen(api):
    """A "mi van használatban" képernyő: állapot szerint csoportosítva, INDOKKAL.

    A GUI Driverek nézetének megfelelője. Az indoklás (melyik eszköz, melyik futó
    szolgáltatás) itt is látszik, nem csak a verdikt - egy besorolás, aminek nem
    látszik az oka, a technikus számára ugyanolyan vak, mint a puszta INF-név volt."""
    drivers = _drivers_list(api)
    if not drivers:
        ui.warn('Nincs megjeleníthető driver.')
        return
    info = _drivers_usage_info(api, drivers)
    usage = info.get('usage') or {}
    if not usage:
        return
    machine = info.get('machine')
    if machine:
        _machine_screen(machine, drivers, usage)
        return
    groups = [('active', 'HASZNÁLATBAN — a gép MOST használja', ui.GREEN),
              ('standby', 'NINCS BEDUGVA — van hozzá eszköz/nyomtató, de most nincs csatlakoztatva', ui.YELLOW),
              ('idle', 'NEM FUT — szoftveres driver, a szolgáltatása le van állítva', ui.YELLOW),
              ('program', 'PROGRAMHOZ TARTOZIK — eszköz nélkül, de egy fent lévő program tette fel', ui.YELLOW),
              ('unused', 'NEM HASZNÁLT — semmi nem hivatkozik rá', ui.DIM)]
    for state, title, color in groups:
        items = [d for d in drivers
                 if ((usage.get((d.get('published') or '').lower()) or {}).get('state')) == state]
        if not items:
            continue
        lines = []
        for d in items:
            e = usage.get((d.get('published') or '').lower()) or {}
            lines.append(f"{d.get('original') or d.get('published')}  ({d.get('provider') or '?'})")
            # Az ok BEHÚZVA a csomag alá: ez a lényegi információ, nem a fájlnév.
            for r in (e.get('reasons') or [])[:2]:
                lines.append(f"    {r}")
        ui.write('')
        ui.panel(f"{title}  [{len(items)} db]", lines, color=color)


_MM_SECTION = {
    'parts': 'A GÉP ALKATRÉSZEI',
    'external': 'CSATLAKOZTATOTT ESZKÖZÖK',
    'software': 'SZOFTVERES DRIVEREK — nincs fizikai eszközük',
    'absent': 'A GÉP NYILVÁNTARTJA, DE MOST NINCS BENNE',
    'nodev': 'NINCS HOZZÁ ESZKÖZ A GÉPBEN — a driver-fájl szerint ezekhez lennének',
}


def _machine_screen(machine, drivers, usage):
    """A GÉP FELÉPÍTÉSE a konzolon: alkatrészenként a hozzá tartozó driverek - a GUI
    gép-térképének megfelelője, UGYANABBÓL az adatból (get_driver_usage 'machine').

    A beépített drivert futtató alkatrész (pl. a processzor) is megjelenik egy sorral:
    a technikusnak/ügyfélnek a teljes gépet kell látnia, nem csak a gyári csomagokat."""
    by_pub = {(d.get('published') or '').lower(): d for d in drivers}
    pkgs = machine.get('packages') or {}
    per_slot = {}
    for pub, mi in pkgs.items():
        if pub in by_pub:
            per_slot.setdefault(mi.get('slot'), []).append(by_pub[pub])
    kind = 'laptop' if machine.get('form') == 'laptop' else 'asztali gép'
    ui.write('')
    ui.panel(f"A GÉP FELÉPÍTÉSE — {machine.get('title') or '?'}",
             [f"{kind} · {machine.get('cpu') or '?'}"
              + (f" · alaplap: {machine['board']}" if machine.get('board') and machine.get('board') != machine.get('title') else ''),
              f"(géptípus forrása: {machine.get('form_source') or '?'})"], color=ui.CYAN)
    last_section = None
    for s in machine.get('slots') or []:
        if s.get('section') != last_section:
            last_section = s.get('section')
            ui.write('')
            ui.write(ui.BOLD + '== ' + _MM_SECTION.get(last_section, last_section) + ' ==' + ui.RESET)
        items = per_slot.get(s['key'], [])
        head = f"{s.get('title')}" + (f": {s['name']}" if s.get('name') and s.get('section') not in ('nodev', 'absent') else '')
        if s.get('badge'):
            head += f" ({s['badge']})"
        lines = []
        if not items:
            devs = s.get('devices') or []
            if devs:
                lines.append('Windows beépített driverrel működik: ' + ', '.join(
                    f"{dv['name']} ({dv.get('inf') or '?'})" for dv in devs[:3]))
        order = {'active': 0, 'standby': 1, 'idle': 2, 'program': 3, 'unknown': 4, 'unused': 5}
        def extra(d):
            return bool((pkgs.get((d.get('published') or '').lower()) or {}).get('extra'))
        # A kiegészítők a fő driverek ALATT, behúzva, külön számolva (a GUI `drvCountText` párja).
        items.sort(key=lambda d: (extra(d),
                                  order.get(((usage.get((d.get('published') or '').lower()) or {}).get('state')), 9),
                                  (d.get('published') or '').lower()))
        n_extra = sum(1 for d in items if extra(d))
        count = ' + '.join(([f'{len(items) - n_extra} driver'] if len(items) > n_extra or not n_extra else [])
                           + ([f'{n_extra} kiegészítő'] if n_extra else []))
        for d in items:
            pub = (d.get('published') or '').lower()
            lines.append(f"{'   ' if extra(d) else ''}{_usage_cell(usage, d)}  {d.get('published')}  {pkgs.get(pub, {}).get('what') or ''}"
                         f"  ({d.get('provider') or '?'}, {d.get('version') or '?'})")
        if not lines:
            continue
        ui.write('')
        ui.panel(f"{head}  [{count}]", lines,
                 color=ui.DIM if not items else (ui.YELLOW if s.get('section') in ('nodev', 'absent') else ui.CYAN))


def _menu_drivers(api):
    while True:
        _header(api, 'Driverek kezelése')
        c = ui.menu([
            ('1', 'Third-party driverek listázása', 'Amit a gyártók telepítettek (oemNN.inf)'),
            ('2', 'Driver(ek) törlése', 'Third-party driverek, pipálható listából, nyomtató-szűrővel'),
            ('3', 'Hardver újraszkennelése', 'pnputil /scan-devices — új eszközök felderítése'),
            ('4', 'Szellemeszközök törlése', 'Nem jelenlévő (ghost) eszközök kitakarítása'),
            ('5', 'Driver-duplikátumok takarítása', 'DriverStore: a régi verziók eltávolítása'),
            ('6', 'Eszközök újrakötése a gyári driverre',
             'Ami a Windows alapdriverén ragadt — újraindítással fejeződik be'),
            ('7', 'Mit használ MOST a gép?',
             'Melyik csomag van használatban, és melyikre nem hivatkozik semmi'),
            ('8', 'Bluetooth tiszta lap',
             'MINDEN BT-párosítás és beragadt BT-eszköz törlése, a hibás adapter javítása'),
            ('9', 'Driver(ek) mentése törlés nélkül',
             'A kijelölt csomagok egy mappába - visszarakni: Mentés menü → Driverek visszaállítása'),
        ], back_label='Vissza a főmenübe')
        if c == '0':
            return
        if c == '1':
            _run_screen(api, 'Third-party driverek', lambda: _drivers_table(_drivers_list(api)))
        elif c == '2':
            _run_screen(api, 'Driver törlése', lambda: _delete_drivers_flow(api))
        elif c == '3':
            _run_screen(api, 'Hardver újraszkennelés', lambda: _rescan_hw(api))
        elif c == '4':
            if ui.confirm('Minden olyan eszköz bejegyzése törlődik, ami most nincs a gépben (amit újra '
                          'csatlakoztatsz, azt a Windows újra felismeri). Indulhat?', default=False):
                _run_screen(api, 'Szellemeszközök', lambda: api.delete_ghost_devices())
        elif c == '5':
            _run_screen(api, 'Driver-duplikátumok', lambda: _dupdrivers_flow(api))
        elif c == '6':
            _run_screen(api, 'Eszközök újrakötése', lambda: _rebind_flow(api))
        elif c == '7':
            _run_screen(api, 'Mit használ a gép', lambda: _drivers_usage_screen(api))
        elif c == '8':
            if ui.confirm('MINDEN Bluetooth-párosítás törlődik (fülhallgató, kontroller, BT-egér és '
                          '-billentyűzet is - ezek azonnal lecsatlakoznak), utána újra kell párosítani '
                          'őket. Indulhat?', default=False):
                _run_screen(api, 'Bluetooth tiszta lap', lambda: api.clear_bluetooth_devices())
        elif c == '9':
            _run_screen(api, 'Driver mentése', lambda: _backup_selected_flow(api))


def _backup_selected_flow(api):
    """A GUI „Kijelöltek mentése” gombjának párja (2026-11-25): mentés törlés nélkül."""
    drivers = _drivers_list(api)
    if not drivers:
        ui.warn('Nincs megjeleníthető driver.')
        return
    labels = [f"{d.get('original') or d.get('published')}  ·  {d.get('provider') or '?'}  ·  "
              f"{d.get('version') or '?'}  ({d.get('published')})  —  {d.get('class') or '?'}" for d in drivers]
    idx = ui.pick_indices('Melyik csomagokat mentsem ki?', len(drivers), labels=labels)
    if not idx:
        ui.dim('Nincs kijelölve semmi.')
        return
    dest = api.select_directory('Hova mentsen? (egy létező mappa, pl. E:\\Mentesek)')
    if dest:
        api.backup_selected_drivers([drivers[i].get('published') for i in idx], dest=dest)


def _rescan_hw(api):
    ui.info('pnputil /scan-devices futtatása...')
    res = api._run(['pnputil', '/scan-devices'], timeout=300)
    if res.returncode in (0, 3010):
        ui.ok('Kész - a Windows újra felderítette az eszközöket.')
    else:
        ui.err(f"Az újraszkennelés nem sikerült (kód: {res.returncode}).")
    if res.stdout:
        ui.dim(res.stdout.strip()[:600])


def _delete_drivers_flow(api):
    drivers = _drivers_list(api)
    if not drivers:
        ui.warn('Nincs megjeleníthető driver.')
        return

    # NYOMTATÓ-SZŰRŐ - ugyanaz a felismerés, mint a GUI-ban és az AutoFixben
    # (wu_core.collect_printer_packages). Alapból BE: egy törölt nyomtató-driver a
    # nyomtató nélkül nem telepíthető vissza.
    hide = ui.confirm('Nyomtató-driverek elrejtése (hogy véletlenül se töröld őket)?', True)
    printer_infs = set()
    if hide:
        ui.info('Nyomtató-driverek felderítése...')
        info = api.get_printer_driver_infs(drivers) or {}
        printer_infs = {p.lower() for p in (info.get('published') or [])}
        if info.get('error'):
            # Az elbukott felderítés nem „nincs nyomtató-driver” (3. elv): a listában OTT lehetnek.
            ui.warn(f"A nyomtató-driverek felderítése nem sikerült ({info['error']}) - semmi nincs elrejtve, "
                    'a nyomtató-driverek is a listában vannak. Figyelj, mit jelölsz ki!')
        elif printer_infs:
            ui.ok(f"{len(printer_infs)} nyomtató-driver elrejtve a listáról.")
        else:
            ui.dim('Nem található nyomtató-driver ezen a gépen.')
        drivers = [d for d in drivers if (d.get('published') or '').lower() not in printer_infs]
        if not drivers:
            ui.warn('A szűrés után nem maradt törölhető driver.')
            return

    # HASZNÁLAT SZERINTI SORREND: felül, amit a gép most is használ - ugyanaz a kép,
    # mint a grafikus felületen (ott is ez az alapértelmezett rendezés).
    info = _drivers_usage_info(api, drivers)
    usage = info.get('usage') or {}
    machine = info.get('machine')
    if usage:
        order = {'active': 0, 'standby': 1, 'idle': 2, 'program': 3, 'unknown': 4, 'unused': 5}
        # Ha megvan a gép-térkép, elöl az alkatrész-sorrend (ugyanaz, mint a GUI
        # alapértelmezett csoportosítása), azon belül a használat.
        mpk = (machine or {}).get('packages') or {}
        drivers = sorted(drivers, key=lambda d: (
            (mpk.get((d.get('published') or '').lower()) or {}).get('order', 9999),
            order.get(((usage.get((d.get('published') or '').lower()) or {}).get('state')), 9),
            (d.get('class') or '').lower(), (d.get('published') or '').lower()))

    # PIPÁLHATÓ LISTA (2026-10-13): a sorban ott a használat, a csomag, a gyártó és a "Mire
    # való" - ugyanaz, amit a táblázat mutatott, csak most ki is lehet benne jelölni.
    labels = []
    for d in drivers:
        st = ((usage.get((d.get('published') or '').lower()) or {}).get('state', 'unknown')) if usage else None
        mark = (_USAGE_MARK.get(st, _USAGE_MARK['unknown'])[1] + '  ') if st else ''
        what = _machine_what(machine, d) if machine else (d.get('class') or '')
        labels.append(f"{mark}{d.get('original') or d.get('published')}  ·  {d.get('provider') or '?'}  ·  "
                      f"{d.get('version') or '?'}  ({d.get('published')})" + (f"  —  {what}" if what else ''))
    idx = ui.pick_indices('Melyik csomagokat törlöm?', len(drivers), labels=labels)
    if not idx:
        ui.dim('Nincs kijelölve semmi.')
        return
    to_delete = [drivers[i] for i in idx]
    ui.write('')
    ui.panel('TÖRLENDŐ CSOMAGOK', [f"{d.get('published')}  ({d.get('original')}, {d.get('provider')})"
                                   for d in to_delete], color=ui.RED)
    # HASZNÁLATBAN LÉVŐ CSOMAGOK KÜLÖN, NEVESÍTVE. Nem tiltás (minden drivert lehessen
    # törölni), de a technikusnak látnia kell, mit vesz el a géptől.
    act = [d for d in to_delete
           if ((usage.get((d.get('published') or '').lower()) or {}).get('state')) == 'active']
    if act:
        ui.write('')
        ui.panel('FIGYELEM - EZEKET A GÉP MOST IS HASZNÁLJA',
                 [f"{d.get('original') or d.get('published')}  ->  "
                  f"{(usage.get((d.get('published') or '').lower()) or {}).get('summary', '')}"
                  for d in act]
                 + ['', 'A törlésükkel a hozzájuk tartozó eszköz vagy program működése megszűnhet.'],
                 color=ui.RED)
    # Ugyanaz a három figyelmeztetés, mint a grafikus felület törlés-megerősítőjében (2026-12-28).
    for state, title in (('standby', 'NINCS BEDUGVA - van hozzá eszköz vagy nyomtató, csak most nincs csatlakoztatva'),
                         ('program', 'PROGRAMHOZ TARTOZIK - egy telepített program tette fel, nélküle elromolhat'),
                         ('idle', 'NEM FUT - szoftveres driver, a szolgáltatása most le van állítva')):
        sel = [d for d in to_delete if ((usage.get((d.get('published') or '').lower()) or {}).get('state')) == state]
        if sel:
            ui.write('')
            ui.panel(title, [f"{d.get('original') or d.get('published')}  ->  "
                             f"{(usage.get((d.get('published') or '').lower()) or {}).get('summary', '')}" for d in sel],
                     color=ui.YELLOW)
    # A RENDSZERLEMEZ LÁNCÁN LÉVŐ CSOMAGOK (2026-11-04, a GUI törlés-megerősítőjével azonos):
    # nem tiltás (1. elv), csak a kockázat kimondása - ugyanabból a döntésből, mint a fixé.
    boot = (info.get('boot') or {}).get('packages') or {}
    bsel = [(d, boot[(d.get('published') or '').lower()]) for d in to_delete
            if (d.get('published') or '').lower() in boot]
    crit = [(d, v) for d, v in bsel if v.get('protect')]
    safe = [(d, v) for d, v in bsel if not v.get('protect')]
    if crit:
        ui.write('')
        ui.panel('BOOT-KRITIKUS - NÉLKÜLE A WINDOWS NEM INDUL EL',
                 [f"{d.get('original') or d.get('published')}  ->  {v.get('why')}" for d, v in crit]
                 + ['', 'Ha mégis törlöd: WinPE/Sergei alól a Mentés és visszaállítás → „Kézi törlés előtt” '
                        'mentésből visszarakható.'], color=ui.RED)
    if safe:
        ui.write('')
        ui.panel('A RENDSZERLEMEZ VEZÉRLŐJE - NYUGODTAN TÖRÖLHETŐ',
                 [f"{d.get('original') or d.get('published')}  ->  {v.get('why')}" for d, v in safe], color=ui.GREEN)
    if api.target_os_path:
        ui.dim(f'Törlés előtt a program elmenti a(z) {api.target_os_path} meghajtón lévő Windows összes gyári '
               'driverét ugyanarra a lemezre (visszaállítási pont másik Windowsra nem készíthető) - '
               'visszarakni: Mentés és visszaállítás → Driverek visszaállítása.')
    else:
        ui.dim('Törlés előtt a program elmenti ezeket a csomagokat (DriverVarazslo\\driver_backup_kezi), '
               'és visszaállítási pontot készít - visszarakni: Mentés és visszaállítás → Driverek visszaállítása.')
    if not ui.confirm(f"Biztosan törlöd ezt a {len(to_delete)} csomagot?", False):
        ui.dim('Megszakítva.')
        return
    reboot = ui.confirm('Törlés után újraindítás?', False)
    api.delete_drivers([d.get('published') for d in to_delete], reboot=reboot)


def _dupdrivers_flow(api):
    ui.info('DriverStore duplikátumok keresése...')
    _sync(api, api.list_duplicate_drivers)
    data = api._cli_take('dup_drivers_loaded', {})
    groups = data.get('groups') or []
    if data.get('error'):
        # Egy elbukott lekérdezés NEM "nincs duplikátum" - a GUI is hibát mutat (2026-10-12).
        ui.err('A duplikátumok nem kérdezhetők le: '
               + ('offline módban nem elérhető' if data['error'] == 'offline' else str(data['error'])))
        return
    if not groups:
        ui.ok('Nincs eltávolítható duplikátum.')
        return
    # A mag kulcsai: `dups` (régi verziók, `active` = használatban) és `keep` (a megmaradó). 2026-12-28-ig
    # itt nem létező kulcsok álltak: a CLI egyetlen duplikátumot sem ajánlott fel törlésre.
    if data.get('active_unknown'):
        ui.warn('Nem állapítható meg, melyik régi verziót használja még egy eszköz, ezért most egyik sem '
                'törölhető. Próbáld újra egy újraindítás után.')
        return
    deletable, labels = [], []
    for g in groups:
        keep = g.get('keep') or {}
        for d in (g.get('dups') or []):
            if d.get('active'):
                continue
            deletable.append(d)
            labels.append(f"{g.get('original') or '?'}  ·  régi: {d.get('version') or '?'} ({d.get('date') or '?'})  ·  "
                          f"marad: {keep.get('version') or '?'}  ({d.get('published')})")
    if not deletable:
        ui.ok('Minden régi verziót használ még egy eszköz - nincs mit törölni.')
        return
    idx = ui.pick_indices('Melyik régi csomagokat törlöm?', len(deletable), labels=labels)
    if idx and ui.confirm(f"Törlöd a kijelölt {len(idx)} régi csomagot?", False):
        api.delete_duplicate_drivers([deletable[i].get('published') for i in idx])


def _rebind_flow(api):
    ui.panel('MIT CSINÁL EZ', [
        'Azokat az eszközöket, amik a Windows ALAPDRIVERÉN ragadtak, újra felderítteti',
        'a Windowszal — ha van hozzájuk gyári csomag a gépen, azt kapják meg.',
        '',
        'A tárolóvezérlőket, a lemezt, a firmware-t és a rendszerlemez eszközláncát',
        'NEM érinti. Az USB-vezérlő viszont igen: emiatt a gép a VÉGÉN ÚJRAINDUL.',
    ], color=ui.YELLOW)
    if ui.confirm('Indulhat? (a végén a gép újraindul)', False):
        api.rescan_and_rebind_drivers(True)


# ---------------------------------------------------------------------------
# 2. DRIVER KERESÉS ÉS TELEPÍTÉS
# ---------------------------------------------------------------------------

def _menu_hwscan(api):
    while True:
        _header(api, 'Driver keresés és telepítés')
        found = len(getattr(api, 'hw_updates_pool', []) or [])
        ui.kv('Legutóbbi szken találatai', f"{found} db" if found else 'még nem futott')
        c = ui.menu([
            ('1', 'Driver-keresés indítása', 'Windows Update + Microsoft Update Catalog'),
            ('2', 'Találatok listázása', 'Az előző keresés eredménye'),
            ('3', 'Kijelöltek telepítése', 'A listából számozva'),
            ('4', 'Problémás (hibakódos) eszközök', 'Felsorolás + gyors javítás'),
        ], back_label='Vissza a főmenübe')
        if c == '0':
            return
        if c == '1':
            _run_screen(api, 'Driver-keresés', lambda: _hwscan_flow(api))
        elif c == '2':
            _run_screen(api, 'Találatok', lambda: _hwscan_table(api))
        elif c == '3':
            _run_screen(api, 'Telepítés', lambda: _hwscan_install(api))
        elif c == '4':
            _run_screen(api, 'Problémás eszközök', lambda: _hwscan_problems(api))


def _hwscan_flow(api):
    # GYORS MÓD a kézi szkenben is. A kapcsoló 2026-09-02-án bekerült a GUI-szkenbe és a
    # CLI AutoFixbe, de INNEN kimaradt - vagyis a négy helyből háromban létezett, a
    # negyedikben némán mindig teljes keresés futott. Pontosan az a "duplikált logika,
    # aminek egy példánya lemarad" hiba, amiből ennek a projektnek a legtöbb sebe van.
    use_catalog = ui.confirm('Microsoft Update Catalog keresés is? (nem = GYORS MÓD, gyorsabb, '
                             'de a katalógus-only találatok elvesznek)', True)
    deep = True
    if use_catalog:
        # A kérdés szövege 2026-09-03-ig "Mély keresés" volt - a felhasználó szerint
        # érthetetlen, ráadásul mást sugallt (mélyebb lapozás a katalógusban), mint amit
        # tesz. A belső paraméter neve maradt `deep`; itt azt mondjuk ki, mi történik.
        deep = ui.confirm('A MÁR MŰKÖDŐ gyári driverekhez is keressek újabbat? '
                          '(nem = csak a hiányzó és hibás driverek, gyorsabb)', True)
    ui.write('')
    # TÁROLÓ/FIRMWARE: 2026-09-02 óta nem kérdés, hanem rögzített szabály (lásd
    # app/gui/hwscan.py: start_hw_scan). A CLI is teljes értékű felület, ezért ha ITT
    # megmaradt volna a két kérdés, a kapcsoló csak a grafikus felületről tűnt volna el -
    # a felhasználó kérése viszont az volt, hogy SOHA ne lehessen bekapcsolni.
    ui.dim('Tároló- és firmware-driverek: a program ezekre soha nem keres (rossz tároló-driver')
    ui.dim('után a Windows el sem indul, a firmware-írás pedig visszafordíthatatlan).')
    _sync(api, api.start_hw_scan, deep, False, False, use_catalog)
    res = api._cli_take('hw_scan_result', {})
    ui.write('')
    # A `skipped_risky` mező 2026-09-03-án kikerült a payloadból (a "N tároló-eszköz
    # kihagyva" sor a képernyőről is), ezért az azt kiíró ág is elmaradt innen: egy
    # örökre hamis `if` pont az az élőnek látszó holt kód, amit ez a projekt máshol irt.
    ui.kv('Gép', res.get('machine') or res.get('sys_info') or '-')
    if res.get('dev_count'):
        ui.kv('Megvizsgált eszköz', str(res['dev_count']))
    ui.kv('Forrás', res.get('mode') or '-')
    ui.kv('Eltelt idő', res.get('time') or '-')
    # A szűk eredmény OKA - ugyanazok a figyelmeztetések, mint a grafikus felületen.
    if res.get('catalog_skipped') and res.get('wu_failed'):
        ui.warn('EGYIK FORRÁS SEM FUTOTT LE: a Windows Update nem válaszolt, a katalógus '
                'pedig gyors módban ki volt kapcsolva. Futtasd újra teljes kereséssel!')
    elif res.get('wu_failed'):
        ui.warn('A Windows Update nem válaszolt (időtúllépés) — az eredmény csak a katalógusból van.')
    elif res.get('catalog_skipped'):
        ui.dim('Gyors mód: csak a Windows Update-et kérdeztük meg.')
    unreached = res.get('catalog_unreached') or []
    if unreached:
        # Ugyanaz, mint a grafikus felületen: ezekről NEM tudjuk, hogy naprakészek-e.
        ui.warn(f'{len(unreached)} eszközről nem tudtuk ellenőrizni, van-e újabb driver (a katalógus '
                f'nem válaszolt, vagy a telepített driverek nem voltak lekérdezhetők): {", ".join(unreached[:6])}'
                f'{", ..." if len(unreached) > 6 else ""}. Futtasd újra pár perc múlva.')
    hidden = res.get('wu_hidden') or []
    if hidden:
        ui.warn(f'{len(hidden)} driver-frissítés el van rejtve a Windows Update-ben (valaki letiltotta, '
                f'ezért nem telepítjük): {", ".join(hidden[:5])}{", ..." if len(hidden) > 5 else ""}')
    # A driverek által kért, de hiányzó Store-alkalmazások (ugyanaz, mint a GUI 🛍️ sora).
    store_missing = res.get('store_apps_missing') or []
    if store_missing:
        ui.warn(f'{len(store_missing)} driver-alkalmazás hiányzik a Microsoft Store-ból: '
                + ', '.join(a.get('name', '?') for a in store_missing))
        if ui.confirm('Telepítsem most őket?', True):
            _sync(api, api.install_driver_store_apps)
    _hwscan_table(api, res.get('pool'))
    probs = res.get('problems') or []
    if probs:
        ui.write('')
        ui.warn(f"{len(probs)} problémás eszköz — a menü 4. pontja alatt javíthatók.")


# A kézi telepítés tételes kimenete (hwscan._report_hw_install_items).
_INSTALL_STATE_TEXT = {'ok': '✅ most telepítve', 'already': '✅ már fent volt'}


def _hwscan_table(api, pool=None):
    pool = pool if pool is not None else (getattr(api, 'hw_updates_pool', []) or [])
    if not pool:
        ui.warn('Nincs találat (vagy még nem futott keresés).')
        return
    rows = []
    for i, p in enumerate(pool, 1):
        flags = []
        if p.get('risky'):
            flags.append(ui.RED + 'KOCKÁZATOS' + ui.RESET)
        if p.get('downgrade'):
            flags.append(ui.YELLOW + 'régebbi' + ui.RESET)
        if p.get('generic_ok'):
            flags.append(ui.GREEN + 'gyári csere' + ui.RESET)
        if p.get('prev_no_bind'):
            flags.append(ui.GREY + 'korábban nem kötött' + ui.RESET)
        if p.get('install_state'):
            flags.append(ui.GREEN + _INSTALL_STATE_TEXT[p['install_state']] + ui.RESET)
        rows.append([str(i), p.get('name') or '', p.get('wu_title') or '',
                     p.get('installed_version') or '-', ' '.join(flags)])
    ui.table(['#', 'Eszköz', 'Ajánlott csomag', 'Telepítve', 'Jelzés'],
             rows, widths=[4, 26, 34, 14, 22])
    ui.dim('A "KOCKÁZATOS", a "korábban nem kötött" és a már telepített tételek NINCSENEK előre kijelölve.')


def _hwscan_install(api):
    pool = getattr(api, 'hw_updates_pool', []) or []
    if not pool:
        ui.warn('Előbb futtass egy keresést (1. menüpont).')
        return
    # Az AJÁNLOTT tételek (nem kockázatos, nem régebbi, nem "korábban nem kötött") előre
    # bepipálva - ugyanaz az alapállapot, mint a régi 'ajanlott' alapértelmezés.
    # A most telepített tétel sem (install_state: _report_hw_install_items, 2026-10-21).
    rec = [i for i, p in enumerate(pool)
           if not p.get('risky') and not p.get('downgrade') and not p.get('prev_no_bind')
           and not p.get('install_state')]
    labels = []
    for p in pool:
        flags = [t for k, t in (('risky', 'KOCKÁZATOS'), ('downgrade', 'régebbi'),
                                ('generic_ok', 'gyári csere'), ('prev_no_bind', 'korábban nem kötött')) if p.get(k)]
        if p.get('install_state'):
            flags.append(_INSTALL_STATE_TEXT[p['install_state']])
        labels.append(f"{p.get('name') or '?'}  →  {p.get('wu_title') or '?'}"
                      f"  (most: {p.get('installed_version') or '-'})" + (f"  [{', '.join(flags)}]" if flags else ''))
    ui.dim(f"{len(rec)} ajánlott tétel előre bepipálva.")
    idx = ui.pick_indices('Mit telepítsek?', len(pool), labels=labels, defaults=rec)
    if not idx:
        ui.dim('Nincs kijelölve semmi.')
        return
    risky = [pool[i] for i in idx if pool[i].get('risky')]
    if risky:
        ui.write('')
        ui.panel('KOCKÁZATOS TÉTELEK A KIJELÖLÉSBEN', [
            f"{p.get('name')} — {p.get('risk_label') or 'kockázatos'}" for p in risky],
            color=ui.RED)
        if not ui.confirm('Ezekkel együtt telepítsem?', False):
            idx = [i for i in idx if not pool[i].get('risky')]
    if idx and ui.confirm(f"Telepítés indítása ({len(idx)} tétel)?", True):
        api.install_selected_wu(idx)


def _hwscan_problems(api):
    res = api._cli_take('hw_scan_result', {}) or {}
    probs = res.get('problems') or getattr(api, '_cli_last_problems', []) or []
    if not probs:
        ui.warn('Nincs eltárolt lista — futtass egy keresést (1. menüpont).')
        return
    api._cli_last_problems = probs
    rows = [[str(i), p.get('name') or '', str(p.get('code') or ''), p.get('desc') or '',
             'igen' if p.get('has_fix') else '-'] for i, p in enumerate(probs, 1)]
    ui.table(['#', 'Eszköz', 'Kód', 'Leírás', 'Javítható'], rows, widths=[4, 28, 6, 40, 10])
    # A TEENDŐ IS KIÍRÓDIK, NEM CSAK A HIBAKÓD (2026-09-03, explicit user decision:
    # "ez mit jelent pl h code 24? irja mar le a program h mit kell vele csinalni h
    # eltunjon"). A szöveget a Python adja (hwscan.PNP_ERROR_CODE_REMEDIES), ezért a
    # CLI és a grafikus felület ugyanazt mondja - két külön szöveg előbb-utóbb
    # ellentmondana egymásnak ugyanarról a hibakódról. Táblázat helyett külön blokk:
    # ezek 1-2 mondatos utasítások, egy oszlopba tördelve olvashatatlanok lennének.
    remedies = [p for p in probs if p.get('remedy')]
    if remedies:
        ui.write('')
        for i, p in enumerate(probs, 1):
            if p.get('remedy'):
                ui.write(f"  {i}. {p.get('name')} (Code {p.get('code')})")
                ui.dim(f"     -> {p['remedy']}")
    fixable = [p for p in probs if p.get('has_fix')]
    if not fixable:
        return
    sel = ui.pick_indices('Melyiket javítsam?', len(probs),
                          labels=[f"{p.get('name')} (Code {p.get('code')})" + ('' if p.get('has_fix') else '  — nincs gyors javítás')
                                  for p in probs])
    for i in sel:
        p = probs[i]
        if p.get('has_fix') and p.get('pnp_id'):
            ui.info(f"Javítás: {p.get('name')}")
            api.fix_problem_device(p['pnp_id'], p.get('code'))


# A GYÁRTÓI DRIVER-OLDAL MENÜPONTJA (`_vendor_pages`) ITT VOLT, ÉS TELJESEN KIKERÜLT.
# Két lépésben: 2026-09-02-án a videokártya-gyártói ágak (NVIDIA/AMD/Intel), majd
# 2026-09-18-án a gép/alaplap-gyártói link is (explicit user decision) - a Python-oldal
# (`app/gui/oemdrivers.py`) is törölve. Azért kellett INNEN is kivenni, nem csak a
# grafikus felületről, mert a CLI 2026-08-29 óta TELJES ÉRTÉKŰ felület: itt hagyva a
# funkció az egyik felületen tovább élt volna, a másikon nem.


# ---------------------------------------------------------------------------
# 3. 1 KATTINTÁSOS FIX
# ---------------------------------------------------------------------------

def _menu_autofix(api):
    _header(api, '1 Kattintásos Driver Fix')
    ui.panel('MIT CSINÁL', [
        'Visszaállítási pont, a Gyors Rendszerindítás és a WU-driverek tiltása,',
        'szellemeszközök + MINDEN third-party driver törlése, majd a legfrissebb',
        'driverek telepítése a Windows Update-ről és a Microsoft Update Catalogból —',
        'újraindítás-lánccal.',
        '',
        'A gép a folyamat alatt TÖBBSZÖR ÚJRAINDUL, és magától folytatja a munkát.',
        'Időigény: jellemzően 20-60 perc.',
    ], color=ui.PURPLE)
    ui.write('')

    net = {}
    try:
        net = api.get_autofix_net_state() or {}
    except Exception as e:
        logging.debug(f"[CLI] Hálózat-állapot lekérdezés: {e}")
    if net.get('wifi'):
        ui.warn(f"A gép Wi-Fi-n van ({net.get('ssid') or 'ismeretlen hálózat'}).")
    logon_warn = (api.get_autofix_logon_state() or {}).get('text')
    if logon_warn:
        ui.warn(logon_warn)

    skip_printer = ui.confirm('Nyomtató-driverek MEGTARTÁSA (ne törölje őket)?', True)
    wifi_mode = ui.confirm('Wi-Fi-s telepítés (a Wi-Fi driver védve, hosszabb hálózat-várakozás)?',
                           bool(net.get('wifi')))
    rebuild_wifi = True
    if wifi_mode:
        rebuild_wifi = ui.confirm('A Wi-Fi drivert teljesen újraépítse (törlés + visszatöltés)?', True)
    ui.write('')
    # (A tároló- és firmware-kérdés 2026-09-02-én kikerült: nem választás többé, hanem
    #  rögzített szabály - lásd app/gui/autofix.py: run_autofix.)
    wu_pause = ui.confirm('A végén a Windows Update szüneteltetése ~10 évre? (nem = 1 hét)', True)
    # GYORS MÓD: nemmel a lánc csak a WU Agentből telepít. Alapból IGEN (teljes keresés).
    use_catalog = ui.confirm('Microsoft Update Catalog keresés is? (nem = GYORS MÓD, ~20-25 perccel rövidebb)', True)

    ui.write('')
    ui.panel('ÖSSZEGZÉS — EZ FOG TÖRTÉNNI', [
        f"Nyomtató-driverek megtartása : {'IGEN' if skip_printer else 'nem'}",
        f"Wi-Fi mód                    : {'IGEN' if wifi_mode else 'nem'}"
        + (f" (driver újraépítés: {'igen' if rebuild_wifi else 'nem'})" if wifi_mode else ''),
        f"Tároló-driverek              : tiltva (nem kapcsolható)",
        f"Firmware-frissítések         : tiltva (nem kapcsolható)",
        f"WU szüneteltetés a végén     : {'~10 év' if wu_pause else '1 hét'}",
        f"MS Update Catalog keresés    : {'IGEN' if use_catalog else 'NEM (gyors mód)'}",
    ], color=ui.YELLOW)

    keep = _autofix_keep_packages(api, skip_printer, wifi_mode, rebuild_wifi)
    if not ui.confirm('INDULHAT a fix? (a gép többször újraindul)', False):
        ui.dim('Megszakítva.')
        ui.pause()
        return
    _header(api, '1 Kattintásos Driver Fix — folyamatban')
    api.run_autofix(skip_printer_drivers=skip_printer, wifi_mode=wifi_mode, keep_packages=keep,
                    rebuild_wifi_driver=rebuild_wifi, pause_windows_update=wu_pause,
                    use_catalog=use_catalog)
    ui.pause()


def _autofix_lock(d, skip_printer, wifi_mode, rebuild_wifi, boot_detected):
    """A GUI `delRowForce`-ának párja: (törlődik?, ok) a zárolt soroknál, egyébként None.
    A zárolást a törlési fázis MAGA is betartja (ugyanazok a Python-függvények döntenek) -
    ez csak azt mutatja meg előre, hogy a technikus ne pipálgasson zárolt sort."""
    g = d.get('group')
    if g == 'boot':
        return False, ('a rendszerlemez indítási útvonalán van' if boot_detected
                       else 'a rendszerlemez útja nem deríthető fel - biztonságból minden tároló-driver marad')
    if g == 'wifi' and wifi_mode:
        if rebuild_wifi:
            return True, 'Wi-Fi újraépítés: törlődik, majd azonnal visszatöltődik'
        return False, 'Wi-Fi-s telepítés újraépítés nélkül: marad'
    if g == 'printer' and skip_printer:
        return False, 'nyomtató-megtartás'
    return None


def _autofix_keep_packages(api, skip_printer, wifi_mode, rebuild_wifi):
    """A GUI megerősítő ablakának törlési előnézete a CLI-ben (2026-10-13 előtt hiányzott):
    név szerint mi törlődik, mi zárolt, és csomagonként KIVEHETŐ, ami maradjon. Ugyanaz a
    `get_autofix_delete_preview`, mint a GUI-é. Visszatérés: a `keep_packages` lista."""
    ui.write('')
    ui.busy('Törlési előnézet: eszközhasználat, nyomtató, Wi-Fi, rendszerlemez-lánc…')
    prev = api.get_autofix_delete_preview() or {}
    ui.progress_done()
    rows = prev.get('drivers') or []
    if prev.get('error'):
        ui.warn(f"Az előnézet nem készült el ({prev['error']}). A törlés ettől még ugyanazokkal a "
                f"védelmekkel fut, csak csomagonként nem lehet kivenni semmit.")
        return []
    if not rows:
        ui.ok('Nincs törölhető third-party driver a gépen.')
        return []
    locked, free = [], []
    for d in rows:
        f = _autofix_lock(d, skip_printer, wifi_mode, rebuild_wifi, prev.get('boot_detected'))
        (locked if f else free).append((d, f))
    if locked:
        ui.panel(f"ZÁROLT CSOMAGOK  [{len(locked)} db] - ezekről a kapcsolók / a boot-védelem dönt",
                 [f"{'törlődik' if f[0] else 'MARAD   '}  {d.get('original') or d.get('published')}  —  {f[1]}"
                  for d, f in locked], color=ui.YELLOW)
    # SZOFTVERES DRIVEREK MEGTARTÁSA (2026-11-13, a GUI `mc-keep-software` kapcsolójának
    # párja): a gép-térkép "Szoftveres driverek" kategóriája egy kérdéssel megtartható.
    # Alapból NEM (a fix mindent töröl); a kivétel `reason='software'`-rel utazik.
    keep_soft = []
    mm_pk = (prev.get('machine') or {}).get('packages') or {}
    soft = [(d, f) for d, f in free
            if (mm_pk.get((d.get('published') or '').lower()) or {}).get('slot') == 'software']
    if soft:
        ui.panel(f"SZOFTVERES DRIVEREK  [{len(soft)} db] - alkalmazásokhoz (távelérés, VPN, vírusirtó, "
                 f"virtuális eszközök, RGB-programok, a programok perifériái, pl. kártyaolvasó); "
                 f"a Windows Update NEM hozza vissza őket",
                 [f"{d.get('original') or d.get('published')}  ·  "
                  f"{(mm_pk.get((d.get('published') or '').lower()) or {}).get('what') or d.get('provider') or '?'}"
                  for d, _f in soft], color=ui.CYAN)
        if ui.confirm('Megmaradjanak a szoftveres driverek?', default=False):
            keep_soft = [{'published': d.get('published'), 'original': d.get('original'), 'reason': 'software'}
                         for d, _f in soft]
            soft_ids = {id(d) for d, _f in soft}
            free = [(d, f) for d, f in free if id(d) not in soft_ids]
    elif not prev.get('machine'):
        ui.dim('A gép felépítése nem készült el, ezért a szoftveres drivereket nem lehet felismerni - '
               'a megtartandókat lent pipáld ki kézzel.')
    labels = []
    for d, _f in free:
        st = d.get('usage') or 'unknown'
        dev = ', '.join((d.get('devices') or [])[:2]) or d.get('usage_text') or ''
        labels.append(f"{_USAGE_MARK.get(st, _USAGE_MARK['unknown'])[1]}  {d.get('original') or d.get('published')}"
                      f"  ·  {d.get('provider') or '?'}" + (f"  —  {dev}" if dev else ''))
    ui.write('')
    ui.dim(f"{len(free)} csomag törlődik. Amit itt BEPIPÁLSZ, az MEGMARAD (pl. egy távoli asztali program drivere).")
    picked = ui.pick_indices('Mit hagyjon meg a fix?', len(free), labels=labels) if free else []
    manual = [{'published': free[i][0].get('published'), 'original': free[i][0].get('original'),
               'reason': 'manual'} for i in picked]
    n_del = len(free) - len(manual) + sum(1 for _d, f in locked if f[0])
    ui.info(f"Törlődik: {n_del} csomag · marad: {len(rows) - n_del}"
            + (f" (ebből szoftveres driver: {len(keep_soft)})" if keep_soft else '')
            + (f" (ebből kézzel kivéve: {len(manual)})" if manual else ''))
    return keep_soft + manual


def _autofix_resume(api):
    """A lánc folytatása újraindítás után. NEM a menü jön fel: az ütemezett feladat
    indított minket, a technikus nincs a gép előtt."""
    leg = ('--resume-clockfix' if getattr(api, 'resume_clockfix', False)
           else '--resume-step1' if api.resume_step1 else '--resume-autofix')
    _header(api, 'AutoFix — a lánc folytatása')
    ui.info(f"Az újraindítás utáni folytatás indul ({leg})...")
    logging.info(f"[CLI] AutoFix lánc folytatása CLI módban ({leg}).")
    ui.write('')
    api.run_autofix()
    ui.write('')
    ui.dim('Ez az ablak nyitva marad, hogy lásd az eredményt.')
    ui.pause('Nyomj ENTER-t a bezáráshoz')


# ---------------------------------------------------------------------------
# TOVÁBBI MENÜK
# ---------------------------------------------------------------------------

def _menu_backup(api):
    """Mentés és visszaállítás (2026-11-04-én újraírva, a GUI nézetével azonos lépések)."""
    while True:
        _header(api, 'Mentés és visszaállítás')
        c = ui.menu([
            ('1', 'Driverek mentése', 'Third-party / a Windows saját driverei / mindkettő'),
            ('2', 'Driverek visszaállítása egy mentésből', 'Erre a gépre vagy egy nem induló Windowsra'),
            ('3', 'Rendszer-visszaállítási pont készítése', 'Csak a most futó Windowson (WinPE alól nem)'),
            ('4', 'A Windows saját drivereinek kinyerése egy telepítő-lemezképből', 'install.wim / install.esd'),
            ('5', 'BootFixer.cmd letöltése', 'Ha a Windows a boot miatt nem indul'),
        ], back_label='Vissza a főmenübe')
        if c == '0':
            return
        if c == '1':
            _cli_backup(api)
        elif c == '2':
            _cli_restore(api)
        elif c == '3':
            _run_screen(api, 'Visszaállítási pont', lambda: api.create_restore_point())
        elif c == '4':
            img = api.select_file('Az install.wim / install.esd fájl')
            dest = img and api.select_directory('Hova mentse a kinyert drivereket? (létező mappa)')
            if img and dest:
                _run_screen(api, 'Kinyerés lemezképből', lambda: api.extract_wim(img, dest))
        elif c == '5':
            _run_screen(api, 'BootFixer', lambda: api.download_boot_fixer())


def _ask_offline_windows(api, default=''):
    """Egy másik (nem futó) Windows meghajtójának bekérése és ellenőrzése. {'root','label'} vagy None."""
    p = ui.ask('A nem induló Windows meghajtója (pl. D:\\)', default)
    chk = api.check_restore_target(p) if p else None
    if not chk or not chk.get('ok'):
        ui.err((chk or {}).get('error') or 'Nincs megadva meghajtó.')
        ui.pause()
        return None
    ui.ok(f"Kiválasztva: {chk['root']} {chk.get('label') or ''}")
    return chk


def _cli_backup(api):
    _header(api, 'Driverek mentése')
    source = api.target_os_path
    if not source and backup_core.in_winpe():
        # A futó rendszer itt maga a WinPE: a GUI is a javítandó Windowst kéri (2026-12-28).
        ui.info('A program WinPE alól fut: add meg, melyik lemezen lévő Windows drivereit mentsem.')
        chk = _ask_offline_windows(api)
        if not chk:
            return
        source = chk['root']
    ov = api.get_backup_overview(source) or {}
    sizes = ov.get('sizes') or {}
    ui.kv('Forrás', ov.get('source') or '?')

    def meta(key):
        s = sizes.get(key)
        return f"{s['count']} csomag, kb. {s['mb']:.0f} MB" if s else 'méret nem olvasható'
    tp, win = sizes.get('thirdparty'), sizes.get('windows')
    both = (f"{tp['count'] + win['count']} csomag, kb. {tp['mb'] + win['mb']:.0f} MB" if tp and win
            else 'méret nem olvasható')
    c = ui.menu([
        ('1', 'Csak a third-party driverek (ajánlott)',
         f'Amiket utólag raktak fel (gyártók, WU, programok) - ezeket törli a program. {meta("thirdparty")}'),
        ('2', 'Csak a Windows saját driverei',
         f'Amiket a Windows telepítője hozott - a program soha nem törli őket. {meta("windows")}'),
        ('3', 'Mindkettő (teljes mentés)', both),
    ], back_label='Mégse')
    mode = {'1': 'thirdparty', '2': 'windows', '3': 'all'}.get(c)
    if not mode:
        return
    dest = api.select_directory('Hova mentsen? (egy létező mappa, pl. E:\\Mentesek - lehetőleg ne a javítandó lemez)')
    if dest:
        _run_screen(api, 'Driverek mentése', lambda: api.backup_drivers(mode, dest, source))


def _backup_label(b):
    what = f"{b['count']} csomag" + (f" + Windows saját ({b['win_count']})" if b.get('win_count') else '')
    return f"{b['kind']}  ·  {b['created'] or '?'}  ·  {what}{'  ·  ⚠ HIÁNYOS' if b.get('warning') else ''}  ({b['path']})"


def _cli_restore(api):
    """A GUI sorrendje (2026-12-28): előbb HOVA, mert egy nem induló Windows automatikus mentései a
    saját lemezén vannak, és abból látszik az is, mi hiányzik róla."""
    _header(api, 'Driverek visszaállítása')
    is_pe = backup_core.in_winpe()
    items = [] if is_pe else [('1', 'Erre a gépre', 'A most futó Windowsba (pnputil)')]
    items.append(('2', 'Egy nem induló Windowsra', 'Pl. WinPE / Sergei alól (DISM)'))
    t = ui.menu(items, back_label='Mégse')
    target = None
    if t == '2':
        chk = _ask_offline_windows(api, api.target_os_path or '')
        if not chk:
            return
        target = chk['root']
    elif t != '1':
        return
    auto = api.list_auto_backups(target)
    if auto is None:
        ui.warn('Az automatikus mentések mappája nem olvasható - add meg kézzel a mentés mappáját.')
    src = None
    if auto:
        idx = ui.pick_indices('Automatikus mentés választása (Mégse = másik mappa megadása)',
                              len(auto), labels=[_backup_label(b) for b in auto], single=True)
        src = auto[idx[0]]['path'] if idx else None
    src = src or api.select_directory('A mentés mappája')
    if not src:
        return
    info = api.inspect_backup_folder(src) or {}
    if info.get('choices'):
        idx = ui.pick_indices(info['error'], len(info['choices']),
                              labels=[_backup_label(b) for b in info['choices']], single=True)
        if not idx:
            return
        info = api.inspect_backup_folder(info['choices'][idx[0]]['path']) or {}
    if not info.get('ok'):
        ui.err(info.get('error') or 'A mentés nem olvasható.')
        ui.pause()
        return
    src = info['path']
    pkgs = info.get('packages') or []
    winp = info.get('windows')
    cmp = api.compare_backup(src, target) or {}
    present = cmp.get('present') or {}
    ui.panel('A MENTÉS TARTALMA', [
        f"{info.get('kind')}  ·  {info.get('created') or '?'}" + (f"  ·  {info['win_label']}" if info.get('win_label') else ''),
        f"Third-party csomag: {len(pkgs)} db",
        f"A Windows saját része: {winp['count']} csomag" if winp else 'A Windows saját része: nincs benne',
    ])
    for w in (info.get('warning'), cmp.get('version_warning')):
        if w:
            ui.warn(w)
    chosen = None
    if pkgs:
        labels = [f"{p['inf']}  ·  {p['provider'] or '?'}  ·  {p['cls'] or '?'}  ·  {p['version'] or '?'} ({p['date'] or '?'})"
                  + (f"  -  {p['name']}" if p['name'] else '')
                  + ('  [már fent van]' if present.get(p['dir']) else '') for p in pkgs]
        idx = ui.pick_indices('Melyik third-party drivereket rakja vissza?', len(pkgs), labels=labels,
                              defaults=list(range(len(pkgs))))
        chosen = None if len(idx) == len(pkgs) else [pkgs[i]['dir'] for i in idx]
    include_win = bool(winp) and ui.confirm(
        'A Windows saját drivereiből a HIÁNYZÓ fájlokat is visszamásolja? (a meglévőket nem írja felül)',
        not cmp.get('version_warning'))
    if chosen == [] and not include_win:
        ui.dim('Nincs mit visszaállítani.')
        ui.pause()
        return
    # Alapból csak WinPE alatt igen: ott a javítandó gép maga fut. Egy másik gépre rákötött lemeznél a
    # bcdboot a SZERELŐ gépének boot-sorrendjét is átírja (lásd bcd_core.repair_bcd).
    fix_boot = bool(target) and ui.confirm('Utána a boot-betöltő (BCD) újraírása is? (csak ha a boot is sérült)', is_pe)
    n = len(pkgs) if chosen is None else len(chosen)
    if not ui.confirm(f"Indulhat a visszaállítás? {n} third-party csomag"
                      f"{' + a Windows hiányzó fájljai' if include_win else ''} -> {target or 'erre a gépre'}", True):
        return
    _run_screen(api, 'Driverek visszaállítása',
                lambda: api.restore_drivers(src, target, chosen, include_win, fix_boot))


def _menu_wu(api):
    while True:
        _header(api, 'Windows Update')
        try:
            st = api.check_wu_status() or {}
            ui.kv('Állapot', st.get('status') or '-')
            for ln in st.get('lines') or []:
                ui.info(ln)
        except Exception as e:
            logging.warning(f"[CLI] WU állapot nem olvasható: {e}", exc_info=True)
        ui.info('Minden pont takarít is (beragadt letöltések, gyorsítótár, szolgáltatások), keresést nem indít; '
                'ha kell, 10 mp múlva újraindít, és bejelentkezés után befejezi. Az 1–4. és a 9. pont TELJES reset '
                '(catroot2, WU DLL-ek, winsock) - utána a gép mindig újraindul.')
        c = ui.menu([
            ('1', 'Driver-letiltás + teljes reset', 'A WU ne írja felül a most felrakott drivereket'),
            ('2', 'Driver-engedélyezés + teljes reset', 'Szünet feloldása, driverek engedve'),
            ('3', 'Teljes reset (a driverekhez nem nyúl)', 'A szünet és a driver-beállítás megmarad'),
            ('4', 'Driver-letiltás + teljes reset + 10 év szünet', 'A gép így megy vissza a vevőhöz'),
            ('5', '+1 hét szünet', 'Egy még érvényes szünethez adódik'),
            ('6', 'Szünet N napra', 'Mostantól számítva, 1–3650 nap'),
            ('7', '10 év szünet', 'Csak a szünet, a driver-beállítás változatlan'),
            ('8', 'Szüneteltetés feloldása', 'A driver-letiltás változatlan marad'),
            ('9', 'Win 11 frissítés javítása', 'Beragadt Win 10 → 11 (pl. 0x80070002); WU-szünet, utána Telepítési segéd'),
        ], back_label='Vissza a főmenübe')
        if c == '0' or not c:
            return
        if c == '1':
            _run_screen(api, 'WU driver-letiltás + teljes reset', lambda: api.disable_wu())
        elif c == '2':
            _run_screen(api, 'WU driver-engedélyezés + teljes reset', lambda: api.enable_wu())
        elif c == '3':
            _run_screen(api, 'WU teljes reset', lambda: api.restart_wu())
        elif c == '4':
            _run_screen(api, 'WU driver-letiltás + teljes reset + 10 év szünet', lambda: api.disable_pause_wu())
        elif c == '5':
            _run_screen(api, 'WU szüneteltetés (+1 hét)', lambda: api.pause_wu(7, True))
        elif c == '6':
            raw = ui.ask('Hány napra szüneteltessem? (1–3650)', '30')
            try:
                days = int(raw)
            except (TypeError, ValueError):
                days = 0
            if not 1 <= days <= 3650:
                ui.err('1 és 3650 közötti egész számot adj meg.')
                ui.pause()
                continue
            _run_screen(api, f'WU szüneteltetés ({days} nap)', lambda: api.pause_wu(days, False))
        elif c == '7':
            _run_screen(api, 'WU szüneteltetés (10 év)', lambda: api.pause_wu(AUTOFIX_WU_PAUSE_DAYS, False))
        elif c == '8':
            _run_screen(api, 'WU folytatás', lambda: api.resume_wu())
        elif c == '9':
            deep = ui.confirm('Rendszerfájl-javítás is (DISM /RestoreHealth + sfc /scannow, +15–45 perc)? '
                              'Ritkán kell: a Telepítési segéd a rendszerfájlokat amúgy is lecseréli.', False)
            if ui.confirm('Win 11 frissítés javítása: 10 év WU-szünet (ne fusson párhuzamosan a Telepítési segéddel), '
                          'teljes reset, a félbemaradt telepítő maradékának ($WINDOWS.~BT, $WINDOWS.~WS) törlése, '
                          + ('DISM /RestoreHealth, sfc /scannow, ' if deep else '')
                          + f"majd újraindítás ({'20–60 perc' if deep else 'pár perc'}). A személyes fájlok, "
                          'programok és beállítások megmaradnak, semmi nem formázódik. Utána a Telepítési segéddel '
                          'frissíts. Indulhat?', True):
                _run_screen(api, 'Win 11 frissítés javítása', lambda: api.fix_win11_upgrade(deep))


def _menu_winact(api):
    _header(api, 'Windows & Office aktiválás')
    ui.info('Aktiválási állapot lekérdezése...')
    data = api.get_activation_status() or {}
    if data.get('offline'):
        ui.warn('Offline módban nem elérhető.')
        ui.pause()
        return
    if data.get('error'):
        ui.err(str(data['error']))
        ui.pause()
        return
    w = data.get('windows') or {}
    ui.write('')
    if w.get('oem_key'):
        ui.panel('VAN GYÁRI KULCS A GÉPBEN!', [
            '',
            f"    {ui.BOLD}{ui.WHITE}{w['oem_key']}{ui.RESET}",
            '',
            'Ez a kulcs az alaplapba (BIOS/UEFI) van égetve, újratelepítés után is megmarad.',
            'Ahhoz a Windows-kiadáshoz való (Home vagy Pro), amivel a gépet eladták.',
            'NE cseréld le másik kulcsra!',
        ], color=ui.GREEN)
    elif not w.get('oem_known', True):
        ui.panel('A gyári kulcs most nem olvasható',
                 ['A Windows licenc-szolgáltatása nem válaszolt, nem tudni, van-e kulcs a BIOS-ban.'], color=ui.YELLOW)
    else:
        ui.panel('NINCS gyári kulcs a BIOS-ban',
                 ['Nem gyári Windowsos gép, vagy összerakott konfiguráció.'], color=ui.GREY)
    ui.write('')
    ui.kv('Állapot', w.get('status_text') or '-')
    ui.kv('Windows', (w.get('os_caption') or '-') + (f" (build {w['os_build']})" if w.get('os_build') else ''))
    ui.kv('Licenc típusa', (w.get('channel') or '-') + (f" — {w['channel_text']}" if w.get('channel_text') else ''))
    ui.kv('Telepített kulcs vége', w.get('partial_key') or '-')
    if w.get('kms_host'):
        ui.kv('Beállított KMS-kiszolgáló', w['kms_host'])
    office = (data.get('office') or {}).get('products') or []
    ui.write('')
    if (data.get('office') or {}).get('error'):
        ui.warn(f"Az Office állapota nem olvasható: {data['office']['error']}")
    if office:
        for p in office:
            ui.kv(p.get('name', '')[:40], p.get('status_text') or '-')
            # Sikernél csend, hibánál magyarázat - ugyanaz a szabály, mint a GUI-ban
            # (2026-09-07): egy aktivált terméknél nincs mit indokolni.
            if p.get('status_color') != 'ok' and (p.get('reason_text') or p.get('reason_hex')):
                ui.dim(f"      Ok: {p.get('reason_text') or '—'} {p.get('reason_hex') or ''}".rstrip())
    elif not (data.get('office') or {}).get('error'):
        ui.dim('Nem található licencelt Office (a Microsoft 365 fiókhoz kötött, itt nem látszik).')

    # A "mit fog csinálni a gomb" terv CSAK AKADÁLY esetén jelenik meg (2026-09-07,
    # explicit user decision - a GUI-ban a teljes kártya törölve). Ha nem indulhat, az
    # okot ki KELL írni: a menüpont maga csak annyit mond, hogy "jelenleg nem lehetséges".
    plan = data.get('plan') or {}
    if not plan.get('ready'):
        ui.write('')
        ui.err(plan.get('text') or '')
    # Az Office-aktiváló csomag beállítottsága (2026-09-14). Ugyanaz a szabály, mint
    # fent: ha a művelet nem indulhat, az OKOT ki kell írni - a menüsor "jelenleg nem
    # lehetséges" megjegyzéséből nem derülne ki, hogy mit hova kell beírni.
    oplan = data.get('office_plan') or {}
    if not oplan.get('ready'):
        ui.write('')
        ui.err(oplan.get('text') or '')
    elif oplan.get('mode') == 'list':
        ui.write('')
        ui.warn(oplan.get('text') or '')
    c = ui.menu([
        ('1', 'Windows aktiválása', 'A fenti terv szerint' if plan.get('ready') else 'jelenleg nem lehetséges'),
        ('2', 'Office aktiválása', 'Letöltött aktiváló script futtatása'
            if oplan.get('ready') else 'jelenleg nem lehetséges'),
        ('3', 'Beállított KMS-kiszolgáló törlése', None),
        ('4', 'Windows aktiválás-beállítások megnyitása', None),
        ('5', 'Office teljes eltávolítása', 'Minden verzió, a Microsoft eltávolítójával, kérdés nélkül'),
        ('6', 'Office-ikonok az asztalra', 'A telepített Office-programok, a Start menü nevével és ikonjával'),
    ], back_label='Vissza a főmenübe')
    if c == '1':
        if not plan.get('ready'):
            ui.err('Nincs mivel aktiválni — lásd a fenti üzenetet.')
            ui.pause()
            return
        if w.get('oem_key') and not ui.confirm(
                'A gépbe égetett GYÁRI kulccsal aktiválunk (ez a helyes). Indulhat?', True):
            return
        if w.get('activated') and not ui.confirm('Ez a Windows MÁR aktiválva van. Újraaktiválod?', False):
            return
        _run_screen(api, 'Aktiválás', lambda: api.activate_windows())
    elif c == '2':
        if not oplan.get('ready'):
            ui.err('Az Office-aktiváló csomag nincs beállítva — lásd a fenti üzenetet.')
            ui.pause()
            return
        # NINCS külön megerősítés: a menüpont kiválasztása MAGA a megerősítés (a GUI-ban
        # is a kattintás az - 2026-09-14, explicit user decision). A részletes eredményt
        # viszont ki KELL írni: az `officeact_result` adat-esemény, amit a bridge csak
        # eltárol (a GUI-ban a gomb alatti dobozba megy), tehát a toast önmagában csak
        # annyit mondana, hogy "a részletek a gomb alatt" - ami itt nem létezik.
        _header(api, 'Office aktiválása')
        api._cli_reset_events()
        try:
            api._cli_sync(lambda: api.activate_office())
        except KeyboardInterrupt:
            ui.warn('Megszakítva.')
        except Exception as e:
            logging.error(f"[CLI] Az Office-aktiválás hibára futott: {e}", exc_info=True)
            ui.err(f'Hiba: {e}')
        res = api._cli_take('officeact_result') or {}
        if res.get('text'):
            ui.write('')
            for line in str(res['text']).split('\n'):
                (ui.ok if res.get('ok') else ui.warn)(line) if line.strip() else ui.write('')
        ui.pause()
    elif c == '3':
        _run_screen(api, 'KMS törlése', lambda: api.clear_kms_server())
    elif c == '4':
        api.open_activation_tool('settings')
    elif c == '5':
        bd = ui.confirm('Előtte mentse el a dokumentumokat (C:\\DriverVarazslo\\office_dokumentum_mentes)?', True)
        ks = ui.confirm('Maradjanak a fiókok és beállítások (Outlook-fiókok, programbeállítások)?', True)
        ka = ui.confirm('Maradjon az aktiválás (termékkulcs, licenc, bejelentkezés)?', True)
        rh = ui.confirm('A Windows „Microsoft 365 (Office)” alkalmazását is törölje (csak egy indító)?', False)
        if ui.confirm('MINDEN Office-verzió (a program) és a maradéka lekerül erről a gépről. A felhasználó '
                      'FÁJLJAI (dokumentumok, PDF, sablonok, aláírások, levelek) MIND MEGMARADNAK. '
                      'Zárd be az Office-ablakokat. Indulhat?', False):
            _run_screen(api, 'Office eltávolítása', lambda: api.remove_office(ks, ka, rh, bd))
    elif c == '6':
        r = api.create_office_shortcuts()
        for line in (r.get('text') or '').split('\n'):
            (ui.ok if r.get('ok') else ui.warn)(line)
        ui.pause()


def _menu_display(api):
    """Kijelző & Színkezelés - ugyanazok a műveletek, mint a GUI nézetben (2026-09-22-i
    újraírás), ugyanazon a magon (app/colormgmt_core.py)."""
    while True:
        _header(api, 'Kijelző & Színkezelés')
        ui.info('Kijelzők és színprofilok beolvasása...')
        api._cli_reset_events()
        _sync(api, api.load_display_info)
        data = api._cli_take('display_info', {}) or {}
        mons = data.get('displays') or []
        if not mons:
            ui.warn('Nem sikerült kijelző-adatot olvasni.')
        for e in data.get('errors') or []:
            ui.warn(e)
        for i, m in enumerate(mons, 1):
            hdr = m.get('hdr') or {}
            pr = m.get('profiles') or {}
            lum = (m.get('edid') or {}).get('luminance') or {}
            gamma = m.get('gamma_ramp')
            ui.write('')
            ui.panel(f"{i}. {m.get('name') or m.get('gdi_name') or 'Kijelző'}", [
                f"Csatlakozás    : {m.get('connection') or '-'}"
                + (f"  ·  {m.get('refresh_hz')} Hz" if m.get('refresh_hz') else ''),
                'HDR            : ' + ('BEKAPCSOLVA' if hdr.get('enabled')
                                       else ('kikapcsolva' if hdr.get('supported') else 'nem támogatott')),
                'Autom. színkez.: ' + ('BE' if hdr.get('wcg_enabled')
                                       else ('KI' if hdr.get('wcg_supported') else 'nem elérhető')),
                f"SDR-profil     : {pr.get('active_sdr') or 'nincs (Windows alapértelmezés)'}",
                f"HDR-profil     : {pr.get('active_hdr') or 'nincs (Windows alapértelmezés)'}",
                'Gamma (GPU)    : ' + ('nem olvasható' if not gamma
                                       else ('LINEÁRIS' if gamma.get('linear') else 'MÓDOSÍTOTT')),
                'Csúcsfényerő   : ' + (f"{lum['peak_nits']} nit (a GYÁRTÓ adata, nem mérés)" if lum.get('peak_nits')
                                       else 'a monitor nem adja meg'),
                f"Monitor driver : {m.get('monitor_driver') or '-'}"
                + {True: ' (a Windows általános drivere)', False: ' (gyári)'}.get(m.get('generic_monitor'), ''),
            ])
        ui.write('')
        cal = data.get('calibration')
        ui.kv('Profil-betöltés', ('TARTÓSAN LETILTVA' + {False: ' (a bejelentkezéskori zár HIÁNYZIK)',
                                                         True: ''}.get(data.get('profile_guard'), ' (a zár állapota nem olvasható)'))
              if cal == 0 else 'engedélyezve', label_w=30)
        ui.kv('Automatikus színkezelés', 'TARTÓSAN LETILTVA (bejelentkezéskor kikapcsol)'
              if data.get('acm_guard') else ('nem olvasható' if data.get('acm_guard', False) is None
                                             else 'engedélyezve (a Windows dönt)'), label_w=30)
        if data.get('broken') or data.get('orphans'):
            ui.warn(f"{data.get('broken', 0)} törött regisztráció, {len(data.get('orphans') or [])} árva "
                    f"társítás (a 7. menüpont javítja).")
        c = ui.menu([
            ('1', 'HDR be/ki', None),
            ('2', 'Automatikus színkezelés (ACM) be/ki', None),
            ('3', 'Automatikus színkezelés engedélyezése / tartós letiltása', None),
            ('4', 'Profil-betöltés engedélyezése / tartós letiltása', 'Tiltáskor minden profil lekerül'),
            ('5', 'Színprofil aktiválása / levétele', None),
            ('6', 'Színprofil törlése', None),
            ('7', 'Hibás bejegyzések javítása', None),
            ('8', 'MINDEN színbeállítás GYÁRI visszaállítása', None),
            ('9', 'A Windows saját kijelző- és színkezelő ablakai', None),
            ('10', 'Gamma visszaállítása lineárisra', 'A betöltött gamma-korrekció azonnali eldobása'),
            ('11', 'Színprofil hozzáadása (ICC/ICM fájl)', 'Utána az 5. ponttal aktiválható'),
        ], back_label='Vissza a főmenübe')
        # '0' a vissza (a régi `if not c` a '0'-ra sosem teljesült: a menüből nem lehetett kilépni).
        if c == '0':
            return

        def pick_mon():
            if len(mons) == 1:
                return mons[0]
            i = ui.pick_indices('Melyik kijelző?', len(mons), single=True,
                                labels=[f"{m.get('name') or f'{k}. kijelző'}  ({m.get('connection') or '-'}, "
                                        f"{(m.get('gdi_name') or '').split(chr(92))[-1] or '-'})"
                                        for k, m in enumerate(mons, 1)])
            return mons[i[0]] if i else None

        if c in ('1', '2', '5', '10') and not mons:
            continue
        if c == '1':
            # MINDEN kérdésnél a „Nem” = mégse (2026-12-23). Addig a „Nem” az ELLENKEZŐ műveletet
            # indította el: a 4. pontnál egy Enter tartósan letiltotta a profil-betöltést.
            m = pick_mon()
            if m:
                on = not (m.get('hdr') or {}).get('enabled')
                if ui.confirm('Bekapcsoljam a HDR-t?' if on else 'Kikapcsoljam a HDR-t?', False):
                    _run_screen(api, 'HDR', lambda: api.set_display_hdr(m['index'], on))
        elif c == '2':
            m = pick_mon()
            if m:
                on = not (m.get('hdr') or {}).get('wcg_enabled')
                if ui.confirm(f"{'Bekapcsoljam' if on else 'Kikapcsoljam'} az automatikus színkezelést?", False):
                    _run_screen(api, 'ACM', lambda: api.set_display_acm(m['index'], on))
        elif c == '3':
            locked = bool(data.get('acm_guard'))
            if ui.confirm('Megszüntessem a tartós tiltást? (Utána újra a Windows dönt.)' if locked else
                          'TARTÓSAN letiltsam az automatikus színkezelést? (Most minden kijelzőn kikapcsol, és '
                          'minden bejelentkezéskor újra.)', False):
                _run_screen(api, 'Automatikus színkezelés', lambda: api.set_acm_lock(not locked))
        elif c == '4':
            on = None
            if cal == 0:
                if ui.confirm('Engedélyezzem újra a profil-betöltést?', False):
                    on = True
                elif not data.get('profile_guard') and ui.confirm(
                        'A tiltást tartó bejelentkezéskori zár hiányzik. Telepítsem?', False):
                    on = False
            elif ui.confirm('TARTÓSAN letiltsam a profil-betöltést? (Minden színprofil lekerül minden kijelzőről, '
                            'most és minden bejelentkezéskor.)', False):
                on = False
            if on is not None:
                _run_screen(api, 'Profil-betöltés', lambda: api.set_profile_loading(on))
        elif c == '5':
            m = pick_mon()
            if not m:
                continue
            slot = 'hdr' if ui.confirm('HDR-módra? (Nem = SDR)', False) else 'sdr'
            libs = [p for p in (data.get('library') or []) if p.get('selectable')]
            i = ui.pick_indices('Melyik profil legyen aktív?', len(libs) + 1, single=True,
                                labels=['(nincs - a profil levétele, Windows alapértelmezés)']
                                + [f"{p.get('file')}  ({'HDR' if p.get('hdr') else 'SDR'})" for p in libs])
            if i:
                f = libs[i[0] - 1]['file'] if i[0] else ''
                _run_screen(api, 'Profil', lambda: api.activate_color_profile(m['index'], slot, f))
        elif c == '6':
            libs = data.get('library') or []
            if not libs:
                ui.warn('Nincs színprofil a gépen.')
                ui.pause()
                continue
            i = ui.pick_indices('Melyik fájlt törlöm?', len(libs), single=True,
                                labels=[f"{p.get('file')}  ({'Windows' if p.get('windows') else 'hozzáadott'})"
                                        for p in libs])
            if i and libs[i[0]].get('windows'):
                ui.warn('EZ A WINDOWS SAJÁT, GYÁRI FÁJLJA - a törlése után a Windows színkezelése hiányos lehet, és '
                        'csak a Windows javításával jön vissza.')
            if i and ui.confirm(f"Biztosan törlöd: {libs[i[0]]['file']}?", False):
                f = libs[i[0]]['file']
                _run_screen(api, 'Törlés', lambda: api.uninstall_icc_profile(f))
        elif c == '7':
            _run_screen(api, 'Javítás', lambda: api.repair_color_registration())
        elif c == '8':
            plan = api.get_color_reset_preview() or {'error': 'nincs válasz'}
            if plan.get('error'):
                ui.err(f"Az előnézet nem készült el, a visszaállítás nem indul: {plan['error']}")
                ui.pause()
                continue
            def guard_txt(v):
                return {True: 'igen', False: '-'}.get(v, 'megpróbáljuk (az állapota nem olvasható)')
            ui.write('')
            ui.panel('Gyári visszaállítás - ezt fogja csinálni', [
                f"Profil-társítás törlése : {len(plan.get('associations') or [])}",
                f"Hozzáadott profilfájl   : {len(plan.get('files') or [])}",
                f"Nyomtató-profilfájl     : {len(plan.get('printer_files') or [])}",
                f"HDR kikapcsolása        : {', '.join(plan.get('hdr_on') or []) or '-'}",
                f"ACM kikapcsolása        : {', '.join(plan.get('acm_on') or []) or '-'}",
                f"ACM-zár eltávolítása    : {guard_txt(plan.get('acm_guard'))}",
                f"Profil-zár eltávolítása : {guard_txt(plan.get('profile_guard'))}",
                f"Regisztráció gyárira    : {len(plan.get('registered') or [])}",
                f"Profil-betöltés         : engedélyezés (most: "
                f"{ {0: 'letiltva', 1: 'engedélyezve'}.get(plan.get('calibration'), 'nincs beállítva') })",
                f"Gamma lineárisra        : {', '.join(plan.get('gamma_modified') or []) or '-'}",
                f"Nem csatl. monitor-adat : {len(plan.get('datastore') or [])} érték törlése",
                f"Éjszakai fény törlése   : {'igen' if plan.get('night_light') else '-'}",
                f"Színszűrő kikapcsolása  : {'igen' if plan.get('color_filter') else '-'}",
                f"„Saját beállítás” jelző : {len(plan.get('per_user') or [])} monitor-példányról törölve",
                'Megmarad (Windows gyári): ' + ', '.join(plan.get('kept_windows') or []),
            ])
            if ui.confirm('Biztosan MINDENT visszaállítasz gyárira?', False):
                pr = ui.confirm('A nyomtató-profilokat is töröljem?', True)
                _run_screen(api, 'Gyári visszaállítás', lambda: _color_reset(api, pr))
        elif c == '9':
            from app.gui.display import WINDOWS_COLOR_TOOLS
            keys = list(WINDOWS_COLOR_TOOLS)
            i = ui.pick_indices('Melyiket nyissam meg?', len(keys), single=True,
                                labels=[WINDOWS_COLOR_TOOLS[k][0] for k in keys])
            if i:
                api.open_windows_color_tool(keys[i[0]])
        elif c == '10':
            m = pick_mon()
            if m:
                _run_screen(api, 'Gamma', lambda: api.reset_display_gamma(m['index']))
        elif c == '11':
            _run_screen(api, 'Színprofil hozzáadása', lambda: api.install_icc_profile())


def _color_reset(api, delete_printer_profiles):
    """A gyári visszaállítás + a lépések és a hibák tételesen (a GUI ezt az ablakában mutatja)."""
    _sync(api, api.factory_reset_colors, delete_printer_profiles)
    res = api._cli_take('color_reset_result', {}) or {}
    for line in res.get('done') or []:
        ui.ok(line)
    for line in res.get('errors') or []:
        ui.err(line)


def _menu_stress(api):
    while True:
        _header(api, 'Stress teszt & szervizprogramok')
        c = ui.menu([
            ('1', 'CPU + Memória + GPU stress teszt', 'FurMark + Prime95 Small FFTs + Linpack + HWiNFO, automatikusan'),
            ('2', 'Egy program indítása', 'Szervizprogramok könyvtára: portable, automatizálás nélkül'),
            ('3', 'Futó tesztek leállítása', None),
            ('4', 'Szervizprogramok telepítése', 'Program Files + asztali parancsikon'),
            ('5', 'Benchmark futtatása', 'Cinebench + FurMark, feltöltés a ranglistára'),
            ('6', 'Benchmark-ranglista', 'A bolt felhős ranglistája'),
            ('7', 'Szervizprogramok törlése', 'A Program Files mappa + asztali parancsikon'),
            ('8', 'RAM TEST', 'TM5 → y-cruncher → HCI MemTest egymás után, WHEA-figyeléssel'),
        ], back_label='Vissza a főmenübe')
        if c == '0':
            return
        if c == '1':
            _run_screen(api, 'Stress teszt', lambda: api.start_stress_tests())
        elif c == '2':
            _run_screen(api, 'Program indítása', lambda: _stress_single(api))
        elif c == '3':
            _run_screen(api, 'Leállítás', lambda: api.stop_stress_tests())
        elif c == '4':
            _run_screen(api, 'Telepítés', lambda: _tools_install(api))
        elif c == '5':
            _run_screen(api, 'Benchmark', lambda: _benchmark_flow(api))
        elif c == '6':
            _run_screen(api, 'Ranglista', lambda: _leaderboard(api))
        elif c == '7':
            _run_screen(api, 'Törlés', lambda: _tools_uninstall(api))
        elif c == '8':
            _run_screen(api, 'RAM TEST', lambda: _ram_test(api))


def _ram_test(api):
    modes = api.get_ramtest_modes()
    keys = list(modes)
    sel = ui.pick_indices('Melyik mód?', len(keys), labels=[f"{modes[k]['label']} - {modes[k]['desc']}" for k in keys],
                          single=True)
    if sel:
        api.start_ram_test(keys[sel[0]])


def _toollib_password(api, keys, launch=False):
    """A ☁️ Drive-os (licences) programok jelszava - csak akkor kérdezzük, ha a kijelöltek
    között van még le nem töltött licences program, és a gép még nem jegyezte meg
    (ugyanaz a döntés, mint a GUI-ban: toollib_password_needed)."""
    need = api.toollib_password_needed(keys, launch) or []
    if not need:
        return ''
    ui.dim('Ezek a bolt Google Drive-járól jönnek, jelszó kell (egyszer, a gép megjegyzi): ' + ', '.join(need))
    while True:
        pw = (ui.ask('Jelszó (ugyanaz, mint a naplók letöltésénél; üresen = mégse)', secret=True) or '').strip()
        if not pw:
            return ''
        res = api.toollib_verify_password(pw, keys, launch) or {}
        if res.get('ok'):
            return ''          # megjegyezve - a letöltés azt használja
        if 'jelsz' not in (res.get('error') or '').lower():
            ui.warn('A Drive nem érhető el: ' + (res.get('error') or '?'))
            return ''
        ui.warn('Hibás jelszó, próbáld újra.')


def _tool_label(key):
    from app.stress_defs import STRESS_TOOLS
    from app import toollib_core as tl
    pkg = tl.package_for(key)
    return STRESS_TOOLS[key][0] + ('  (☁️ Drive)' if pkg and tl.package_source(pkg) == tl.SOURCE_DRIVE else '')


def _stress_single(api):
    from app.stress_defs import STRESS_TOOLS
    keys = list(STRESS_TOOLS.keys())
    sel = ui.pick_indices('Melyiket indítsam?', len(keys), labels=[_tool_label(k) for k in keys], single=True)
    if sel:
        key = keys[sel[0]]
        api.start_stress_tool(key, _toollib_password(api, [key], launch=True))


def _tools_install(api):
    status = api.get_service_tools_status() or {}
    if not status:
        ui.warn('Nem sikerült lekérdezni a programlistát.')
        return
    keys = list(status.keys())
    sel = ui.pick_indices('Melyeket telepítsem?', len(keys),
                          labels=[_tool_label(k) + ('  (telepítve)' if status[k].get('installed') else '') for k in keys])
    if sel:
        picked = [keys[i] for i in sel]
        api.install_service_tools(picked, _toollib_password(api, picked))


def _print_report(api):
    """Az ebben a futásban készült riport nyomtatása; ha nincs, a lemezen lévő legutóbbié (rákérdezve: a
    teszt-SSD-n egy másik gépé is lehet)."""
    if api._last_report_path:
        api.print_via_store_printer()
        return
    last = api.get_last_report()
    if not last:
        ui.warn('Még nincs riport ezen a lemezen. Előbb készítsd el (2-es menüpont).')
    elif ui.confirm(f"Legutóbbi riport: {last['model'] or 'ismeretlen gép'}, {last['when']}. Ezt nyomtassam?", True):
        api.print_via_store_printer(True)


def _tools_uninstall(api):
    status = api.get_service_tools_status() or {}
    keys = [k for k, v in status.items() if v.get('installed')]
    if not keys:
        ui.warn('Egyetlen szervizprogram sincs telepítve.')
        return
    sel = ui.pick_indices('Melyeket töröljem?', len(keys),
                          labels=[_tool_label(k) + '  (' + (status[k].get('path') or '') + ')' for k in keys])
    if not sel:
        return
    picked = [keys[i] for i in sel]
    for line in api.describe_tool_removal(picked)['text'].split('\n'):
        ui.info(line)
    if ui.confirm('Törlöd ezeket?', False):
        api.uninstall_service_tools(picked)


def _benchmark_flow(api):
    ui.panel('BENCHMARK', [
        'Cinebench R20 (CPU, több szálon) + FurMark (GPU) automatikus futtatása,',
        'majd az eredmény feltöltése a bolt ranglistájára.',
        'A gép a mérés alatt terhelés alatt lesz, ~2-4 perc.',
    ], color=ui.PURPLE)
    if not ui.confirm('Indulhat?', False):
        return
    _sync(api, api.run_benchmark_suite, ui.confirm('Zárjam be előtte a futó programokat?', True))
    res = api._cli_take('benchmark_auto_result', {}) or {}
    if res:
        ui.kv('Cinebench', res.get('cinebench') or '-')
        ui.kv('FurMark FPS', res.get('furmark') or '-')
        for w in res.get('warnings') or []:
            ui.warn(w)
        if res.get('upload_blocked'):
            ui.err('Ez az eredmény nem tölthető fel a ranglistára (az okát lásd fent).')
            return
        name = ui.ask('Gép neve a ranglistához (üresen = nem töltjük fel)')
        if name:
            api.upload_benchmark_result(name)


def _leaderboard(api):
    """A benchmark-ranglista (a GUI Benchmark nézetének táblázata), ugyanabból a hívásból."""
    ui.busy('Ranglista letöltése…')
    _sync(api, api.fetch_leaderboard)
    data = api._cli_take('leaderboard_data', {}) or {}
    ui.progress_done()
    if not data.get('configured', True):
        ui.warn('A ranglista nincs beállítva ebben a buildben.')
        return
    if data.get('error'):
        ui.err(f"A ranglista nem tölthető le: {data['error']}")
        return

    def num(v):
        try:
            return float(str(v).replace(',', '.'))
        except (TypeError, ValueError):
            return -1.0
    rows = sorted(data.get('entries') or [], key=lambda r: num(r.get('cinebench')), reverse=True)
    ui.table(['#', 'Gép', 'Cinebench R20', 'FurMark FPS', 'Mikor'],
             [[str(i), r.get('machine_name') or '?', r.get('cinebench') or '-',
               r.get('furmark') or r.get('heaven') or '-', str(r.get('ts') or '')[:10]]
              for i, r in enumerate(rows, 1)])


def _menu_maintenance(api):
    while True:
        _header(api, 'Karbantartás')
        c = ui.menu([
            ('1', 'Takarítás', 'Hely felszabadítása a rendszermeghajtón, tételenként'),
            ('2', 'Rendszer riport készítése (HTML)', 'S.M.A.R.T. + hardver, nyomtatható'),
            ('3', 'Riport nyomtatása a bolti nyomtatóra', None),
            ('4', 'BitLocker állapot / kikapcsolás', None),
            ('5', 'BCD boot-javító letöltése (BootFixer.cmd)', 'Csak letöltés, nem futtatja'),
            ('6', 'Net Blokkoló script letöltése (block.bat)', 'Csak letöltés, nem futtatja'),
            ('7', 'Naplók letöltése a szerviz Drive-járól', None),
            ('8', 'Bolti tábla nyomtatás', 'Két gép A5-ös árlapja egy A4-es lapra, a bolti Word-sablonnal'),
            # Ugyanaz a beállítás, mint az 1 kattintásos fix végén (app/gui/powerplan.py).
            ('9', 'Teljesítmény mód (energiaséma)', 'Teljesítménycentrikus séma, a fix végén beállított értékekkel'),
            ('10', 'A gép debug-naplójának törlése', 'A következő futás naplója tisztán olvasható lesz'),
            ('11', 'A gép debug-naplójának feltöltése a Drive-ra', 'Kódot kér'),
            ('12', 'Windows-fájlok javítása (DISM + sfc)', '15-45 perc, internet kell hozzá'),
            ('13', 'Meghajtó ellenőrzése (chkdsk)', 'Pár perc, a gép közben használható'),
            ('14', 'Meghajtó optimalizálása', 'SSD: TRIM, pár mp; merevlemez: töredezettségmentesítés, akár órák'),
        ], back_label='Vissza a főmenübe')
        if c == '0':
            return
        if c == '1':
            api._tempclean_restart = False
            _run_screen(api, 'Takarítás', lambda: _tempclean_flow(api))
            if api._tempclean_restart:
                _tempclean_restart(api)
                if getattr(api, '_cli_quit', False):
                    return
        elif c == '12':
            _run_screen(api, 'Windows-fájlok javítása', api.repair_system_files)
        elif c == '13':
            _run_screen(api, 'Meghajtó ellenőrzése', api.check_system_disk)
        elif c == '14':
            _run_screen(api, 'Meghajtó optimalizálása', api.optimize_system_disk)
        elif c == '2':
            # Ugyanaz az alapállapot, mint a GUI-ban: USB-s rendszerlemeznél alapból IGEN.
            usb = bool((api.get_report_defaults() or {}).get('system_disk_usb'))
            if usb:
                ui.info('A Windows USB-s lemezről fut - a rendszerlemez kihagyása alapból IGEN.')
            _run_screen(api, 'Rendszer riport', lambda: api.generate_system_report(
                ui.ask('Megjegyzés a riportra (nem kötelező)'),
                ui.confirm('Teszt-SSD-ről fut a rendszer? (a futó Windows lemeze kimarad a riportból)', usb)))
        elif c == '3':
            _run_screen(api, 'Bolti nyomtatás', lambda: _print_report(api))
        elif c == '4':
            _run_screen(api, 'BitLocker', lambda: _bitlocker_flow(api))
        elif c == '5':
            _run_screen(api, 'BootFixer', lambda: api.download_boot_fixer())
        elif c == '6':
            _run_screen(api, 'block.bat', lambda: api.download_block_script())
        elif c == '7':
            _run_screen(api, 'Naplók letöltése', lambda: api.download_uploaded_logs(
                ui.ask('Jelszó', secret=True), True, _ask_log_period()))
        elif c == '8':
            _shoplabel_flow(api)
        elif c == '9':
            st = api.get_power_plan_status() or {}
            if st.get('name'):
                ui.info('Jelenlegi energiaséma: ' + st['name'])
            p = ui.menu([
                ('1', 'Teljesítmény mód', 'Magparkolás ki, processzor 100%; laptopon rövidebb akkus üzemidő'),
                ('2', 'Vissza kiegyensúlyozottra', 'A Windows alapbeállítása: csendesebb, hosszabb akkus üzemidő'),
            ], back_label='Vissza')
            if p == '1':
                _run_screen(api, 'Teljesítmény mód', lambda: api.apply_performance_mode())
            elif p == '2':
                _run_screen(api, 'Vissza kiegyensúlyozottra', lambda: api.apply_balanced_mode())
        elif c == '11':
            _run_screen(api, 'Napló feltöltése', lambda: api.upload_debug_log(ui.ask('Kód', secret=True)))
        elif c == '10':
            if ui.confirm('Törlöd a lemez debug-naplóit (a korábban erre a lemezre kötött gépekéit is)? '
                          '(a Drive-ról letöltött naplók maradnak)', False):
                r = api.clear_debug_logs() or {}
                if r.get('success'):
                    ui.ok(f"Napló törölve ({r.get('removed', 0)} fájl, {r.get('mb', 0)} MB).")
                else:
                    ui.err('A napló törlése nem sikerült: ' + ('; '.join(r.get('errors') or []) or 'ismeretlen hiba'))
                ui.pause()


class _ShopLabelQuit(Exception):
    """A technikus a mezők kitöltése közben kilépett."""


def _shoplabel_need(prompt, default=''):
    """Kötelező mező. Üres válasznál (Ctrl+C is) ki lehet lépni: régen a kérdés örökké ismétlődött."""
    while True:
        v = (ui.ask(prompt, default=default) or '').strip()
        if v:
            return v
        if not ui.confirm('Ez a mező kötelező. Folytatod a kitöltést?', True):
            raise _ShopLabelQuit()


def _shoplabel_flow(api):
    try:
        _shoplabel_run(api)
    except _ShopLabelQuit:
        ui.dim('Megszakítva, nem nyomtattam semmit.')
        ui.pause()


def _shoplabel_run(api):
    """Bolti tábla: két gép adatai -> a bolti Word-sablon kitöltése -> nyomtatás a
    kiválasztott (NEM feltétlenül az alapértelmezett) nyomtatóra. Ugyanazt a
    `print_shop_labels`-t hívja, mint a GUI, tehát a két felület nem csúszhat szét."""
    from app import shoplabel_core as sc
    _header(api, 'Bolti tábla nyomtatás')
    info = api.get_shop_label_info() or {}
    if not info.get('word_installed'):
        ui.err('A Microsoft Word nincs telepítve ezen a gépen - a bolti tábla a Worddel nyomtat.')
        ui.pause()
        return
    if not info.get('template_found'):
        ui.err('A bolti tábla sablonja hiányzik a programból.')
        ui.pause()
        return
    printers = info.get('printers') or []
    if not printers:
        ui.err('A nyomtatók listáját nem sikerült lekérdezni, próbáld újra.' if info.get('printers_error')
               else 'Nincs hozzáadott nyomtató a Windowsban.')
        ui.pause()
        return
    machines = []
    ui.dim("A [ ] közt a bolt sémája. Enter = elfogadod; ahol _ áll, amit beírsz, oda kerül; "
           "'='-lel kezdve a teljes értéket írod át; /1, /2 ... a felsorolt sémára vált.")
    for i in (1, 2):
        ui.write('')
        ui.title(f'{i}. gép' + (' (bal oldal)' if i == 1 else ' (jobb oldal)'))
        kind = sc.KIND_LAPTOP if ui.confirm('Laptop? (nem = asztali PC)', True) else sc.KIND_DESKTOP
        m = {'kind': kind, 'values': {}}
        m['name'] = _shoplabel_need(f'Gép neve (pl. {sc.NAME_EXAMPLE})')
        for key, label, _ex in sc.fields_for(kind):
            m['values'][key] = _shoplabel_ask_field(sc, key, label)
        m['price'] = _shoplabel_need(f'Ár Ft-ban (pl. {sc.PRICE_EXAMPLE})')
        # AKCIÓ (2026-10-08): a fenti ár lesz a régi (áthúzva), alá jön az akciós ár.
        m['sale'] = ui.confirm('AKCIÓS? (a fenti ár áthúzva, alatta nagyban az új ár)', False)
        while m['sale'] and not m.get('sale_price'):
            sp = _shoplabel_need(f'Akciós ár Ft-ban (pl. {sc.SALE_PRICE_EXAMPLE})')
            o, n = sc.price_number(m['price']), sc.price_number(sp)
            if o is not None and n is not None and n >= o:
                ui.err(f"Az akciós ár ({sc.format_price(sp)}) nem kisebb a régi árnál ({sc.format_price(m['price'])}).")
                continue
            m['sale_price'] = sp
        # WINDOWS TELEPÍTÉSSEL (2026-10-09): alapból igen, a díj alapból 15 000 Ft.
        m['windows'] = ui.confirm('Windows telepítéssel? (a nagy ár alatt: ár + telepítés díja)', True)
        while m['windows'] and not m.get('windows_fee'):
            fee = (ui.ask(f'A Windows-telepítés díja Ft-ban [Enter = {sc.format_price(sc.WINDOWS_FEE_DEFAULT)}]')
                   or sc.WINDOWS_FEE_DEFAULT)
            if sc.price_number(fee) is None:
                ui.err('A díj szám legyen (pl. 15000).')
                continue
            m['windows_fee'] = fee
        if m['sale'] or m['windows']:
            ui.dim('A táblán: ' + sc.price_label(m))
        machines.append(m)
    ui.write('')
    last = info.get('last_printer') or ''
    labels = [p['name'] + ('  (Windows alapért.)' if p.get('default') else '')
              + ('  (offline)' if p.get('offline') else '') + ('  (eltávolítás alatt)' if p.get('removing') else '')
              + (f"  ({p['stuck']} kész feladat ragadt a sorban)" if p.get('stuck') else '')
              + ('  ← legutóbb' if p['name'] == last else '') for p in printers]
    while True:
        sel = ui.pick_indices('Melyik nyomtatón?', len(printers), labels=labels, single=True)
        if not sel:
            if not ui.confirm('Nincs nyomtató kiválasztva. Újra?', True):
                raise _ShopLabelQuit()
            continue
        p = printers[sel[0]]
        if p.get('stuck') and ui.confirm(f"{p['stuck']} kész feladat ragadt ennek a sorában (a Windows szerint már "
                                         "kinyomtatva). Töröljem őket a sorból?", False):
            c = api.clear_print_queue(p['name'])
            (ui.ok if c['ok'] else ui.err)(c['message'])
            p['stuck'] = 0
        api._cli_reset_events()
        r = _sync(api, api.print_shop_labels, machines, p['name']) or {}
        if not r.get('started'):
            ui.err(r.get('error') or 'A nyomtatás nem indult el.')
        # Az eredményt a mixin toast-ja már kiírta (a bridge konzolra fordítja).
        res = api._cli_take('shoplabel_result') or {}
        if res.get('ok'):
            break
        # Bukás után a két gép adata megmarad: csak a hosszú sorokat kell rövidíteni.
        for x in res.get('long_fields') or []:
            m, key = machines[x['machine'] - 1], x['key']
            old = m['name'] if key == 'name' else m['values'].get(key, '')
            label = 'Gép neve' if key == 'name' else next((lb for k, lb, *_ in sc.FIELDS if k == key), key)
            new = _shoplabel_need(f"{x['machine']}. gép - {label} (kb. {x['max']} karakter fér ki)", default=old)
            if key == 'name':
                m['name'] = new
            else:
                m['values'][key] = new
        if not ui.confirm('Újrapróbálod ugyanezekkel az adatokkal?', bool(res.get('long_fields'))):
            break
    ui.pause()


def _shoplabel_ask_field(sc, key, label):
    """Egy mező bekérése a bolt sémájával (a GUI előtöltésének CLI-párja). A ki nem
    egészített séma (pl. puszta "GB DDR4") nem fogadható el - ugyanaz a szabály, mint a
    `validate_machines`-ben."""
    tpl = sc.PREFILL.get(key, '')
    presets = sc.PRESETS.get(key, [])
    unfilled = sc.unfilled_texts(key)
    extra = ('   ' + ' · '.join(f'/{n} {lab}' for n, (lab, _t) in enumerate(presets, 1))) if presets else ''
    while True:
        raw = ui.ask(f"{label} [{tpl.replace(sc.SLOT, '_')}]{extra}")
        r = raw.strip()
        if r.startswith('/') and r[1:].isdigit() and 1 <= int(r[1:]) <= len(presets):
            tpl = presets[int(r[1:]) - 1][1]
            if sc.SLOT not in tpl:
                return tpl          # kész alapérték, nincs mit kiegészíteni
            continue
        v = sc.apply_template(tpl, raw)
        if v and v.strip() not in unfilled:
            return v
        if not r and not ui.confirm('Ez a sor még nincs kiegészítve. Folytatod a kitöltést?', True):
            raise _ShopLabelQuit()


def _tempclean_flow(api):
    """A kategóriák, a szövegek és a figyelmeztetések UGYANABBÓL a listából jönnek, mint a GUI-ban
    (`tempclean_core.categories`), tehát a két felület nem csúszhat szét. A törlés előtt itt is
    kérdez (2026-12-28-ig a CLI kérdés nélkül ürítette a Lomtárat)."""
    from app import tempclean_core as tc
    ui.info('Méretek felmérése...')
    meas = tc.measure_categories(api.sys_drive)
    sizes, cats = meas['sizes'], tc.categories(api.sys_drive)

    def amount(c):
        v = sizes.get(c['key']) or {}
        if c['key'] == 'component_cleanup':
            return 'futás közben derül ki'
        if v.get('missing'):
            return 'nincs ilyen'
        if v.get('bytes') is None or (v.get('partial') and not v['bytes']):
            return 'nem mérhető'
        return ('min. ' if v.get('partial') else '') + (tc._fmt_bytes(v['bytes']) if v['bytes'] else 'üres')
    free = meas['disk'].get('free')
    if free is not None:
        ui.dim(f'Szabad hely most: {tc._fmt_bytes(free)}. Az előre bepipáltak az ajánlottak; '
               'a mentett jelszavakat a program soha nem törli.')
    sel = ui.pick_indices('Mit töröljön?', len(cats), labels=[f"{c['label']}  ({amount(c)})" for c in cats],
                          defaults=[i for i, c in enumerate(cats) if c['default']])
    if not sel:
        ui.dim('Nincs kijelölve semmi.')
        return
    chosen = [c for i, c in enumerate(cats) if i in sel]
    ui.write('')
    ui.warn('Véglegesen törlöm: ' + ', '.join(c['label'].split(' ', 1)[1] for c in chosen))
    for c in chosen:
        if c['warn']:
            ui.warn(f"{c['label'].split(' ', 1)[1]}: {c['warn']}")
    if not ui.confirm('Mehet?', default=False):
        ui.dim('Nem töröltem semmit.')
        return
    api.clean_temp_files({c['key']: c in chosen for c in cats})


def _tempclean_restart(api):
    """A takarítás a futó program saját fájljait is elvitte: új CLI-ablak indul, ez kilép."""
    if api.restart_app(cli=True).get('success'):
        ui.ok('A program új ablakban újraindul...')
        api._cli_quit = True
    else:
        ui.err('Az újraindítás nem sikerült: zárd be a programot, és indítsd el újra.')
        ui.pause()


def _bitlocker_flow(api):
    st = api.get_bitlocker_status() or {}
    vols = st.get('volumes') or []
    if not vols:
        ui.warn(st.get('status') or 'Az állapot nem olvasható.')
        return
    for v in vols:
        ui.kv(f"{v['mount']}{' (Windows)' if v['system'] else ''}", v['text'])
        if v['blocked']:
            ui.warn(v['blocked'])
    can = [v for v in vols if v['can_disable'] and not v['blocked']]
    if not can:
        ui.info('Nincs most kikapcsolható titkosítás.')
        return
    v = can[0]
    if len(can) > 1:
        c = ui.menu([(str(i), f"{x['mount']} kikapcsolása", x['text']) for i, x in enumerate(can, 1)], back_label='Mégse')
        if not c or c == '0':
            return
        v = can[int(c) - 1]
    if v['note']:
        ui.warn(v['note'])
    if ui.confirm(f"Kikapcsolod a(z) {v['mount']} titkosítását? A visszafejtés órákig tarthat, a gép közben "
                  'használható. Utána a lemez tartalma jelszó nélkül olvasható.', False):
        api.disable_bitlocker(v['mount'])


def _menu_settings(api):
    while True:
        _header(api, 'Beállítások')
        ui.kv('Cél rendszer', api.target_os_path or 'Jelenlegi (élő) rendszer')
        ui.kv('Napló helye', common._app_data_dir() if hasattr(common, '_app_data_dir') else '-')
        c = ui.menu([
            ('1', 'Offline cél kiválasztása', 'Másik lemezen lévő Windows kezelése (WinPE)'),
            ('2', 'Vissza az élő rendszerre', None),
            ('3', 'Programfrissítés keresése', None),
        ], back_label='Vissza a főmenübe')
        if c == '0':
            return
        if c == '1':
            p = ui.ask('A cél Windows mappája (pl. D:\\Windows) vagy a lemez gyökere')
            if p:
                api.apply_target_os(p)
        elif c == '2':
            api.reset_target_os()     # naplóz is (a GUI-ban 2026-11-05 óta nincs globális cél)
            ui.ok('Visszaálltunk az élő rendszerre.')
            ui.pause()
        elif c == '3':
            _run_screen(api, 'Frissítés', lambda: api.check_for_updates_cli())


# ---------------------------------------------------------------------------
# BELÉPÉSI PONT
# ---------------------------------------------------------------------------

def run_cli_mode():
    """A CLI mód belépési pontja - teljes funkcionalitás konzolon."""
    _install_input_logging()

    # AZONNALI ÉLETJEL, MÉG BÁRMILYEN KÉPERNYŐTÖRLÉS ELŐTT.
    # Terepen (2026-08-31) a CLI elindult - a napló szerint a menüig eljutott -, a
    # felhasználó viszont egy ÜRES FEKETE ABLAKOT látott: a kimenet nem jutott ki a
    # konzolra. Ez a sor a legegyszerűbb eszközökkel megy ki (sima print, csak ASCII,
    # semmi szín/keret/törlés), tehát ha EZ látszik, a konzol jó és a hiba feljebb van;
    # ha ez sem, akkor maga a stream-kötés a bűnös. Így a következő hibajelentés
    # eldönti a kérdést ahelyett, hogy megint találgatnánk.
    try:
        print('DriverVarazslo CLI - indul...', flush=True)
    except Exception:
        pass

    _log_console_state()
    logging.info(f"[CLI] CLI mód indul (ANSI={ui.ANSI}, Unicode={ui.UNICODE}, "
                 f"szélesség={ui.width()}).")
    try:
        api = CliApi()
    except Exception as e:
        logging.error(f"[CLI] A CliApi példányosítása elhasalt: {e}", exc_info=True)
        ui.err(f"A program nem tudott elindulni: {e}")
        ui.pause()
        return

    # ÚJRAINDÍTÁS UTÁNI FOLYTATÁS: nem a menü jön fel. Az ütemezett feladat indított
    # minket, a technikus nincs a gép előtt - a láncnak magától kell folytatódnia.
    if getattr(api, 'resume_mode', False) or getattr(api, 'resume_step1', False) or getattr(api, 'resume_clockfix', False):
        _autofix_resume(api)
        return

    # Újraindítás után befejezendő WU-művelet (app/gui/wu.py) - a menü előtt.
    api._resume_wu_trash_delete()
    try:
        if not api.target_os_path and api.wu_finish_pending():
            _run_screen(api, 'Windows Update - befejezés újraindítás után', lambda: api.finish_wu_after_reboot())
    except Exception as e:
        logging.error(f"[CLI] A WU-befejezés hibára futott: {e}", exc_info=True)

    while True:
        _header(api)
        _admin_warning()
        c = ui.menu([
            (None, 'DRIVEREK', None),
            ('1', 'Driverek kezelése', 'Listázás, törlés, szellemeszközök, duplikátumok, újrakötés'),
            ('2', 'Driver keresés és telepítés', 'Windows Update + Microsoft Update Catalog + gyártók'),
            ('3', '1 Kattintásos Driver Fix', 'Teljes rendberakás újraindítás-lánccal'),
            ('4', 'Mentés és visszaállítás', 'Export, visszaállítás, WIM, visszaállítási pont'),
            (None, 'RENDSZER', None),
            ('5', 'Windows Update', 'Driver-frissítések tiltása, szüneteltetés'),
            ('6', 'Windows & Office aktiválás', 'Állapot, gyári kulcs a BIOS-ból, aktiválás'),
            ('7', 'Kijelző & Színkezelés', 'HDR, ICC profilok, gamma'),
            (None, 'ESZKÖZÖK', None),
            ('8', 'Stress teszt, szervizprogramok, benchmark', None),
            ('9', 'Karbantartás', 'Temp, riport, nyomtatás, BitLocker, naplók, scriptek'),
            ('10', 'Beállítások', 'Offline cél, frissítés'),
            ('11', 'Grafikus mód', 'Visszavált az ablakos felületre (ez a konzol bezárul)'),
        ], prompt='Menüpont', back_label='Kilépés')
        if c == '0':
            ui.write('')
            ui.dim('Viszlát!')
            logging.info('[CLI] Kilépés a menüből.')
            api._restore_power_after_stress()   # a kilépés az elindított teszteket is bezárja
            return
        if c == '11':
            if not ui.confirm('Átváltasz grafikus módra? (ez a konzolablak bezárul)', default=True):
                continue
            if api.switch_to_gui_mode().get('success'):
                ui.ok('A grafikus felület indul...')
                logging.info('[CLI] Kilépés: átváltás grafikus módra.')
                return
            ui.err('A grafikus mód indítása nem sikerült - a részletek a naplóban.')
            ui.pause()
            continue
        {
            '1': _menu_drivers, '2': _menu_hwscan, '3': _menu_autofix, '4': _menu_backup,
            '5': _menu_wu, '6': _menu_winact, '7': _menu_display, '8': _menu_stress,
            '9': _menu_maintenance, '10': _menu_settings,
        }[c](api)
        if getattr(api, '_cli_quit', False):
            logging.info('[CLI] Kilépés: a program új példányban indul újra.')
            api._restore_power_after_stress()
            return
