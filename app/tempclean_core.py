"""Rendszer karbantartás - a takarítás közös magja (a GUI, a CLI és a tesztek is ezt hívják):
kategóriák, méret-felmérés, törlés, Lomtár, komponenstár, szolgáltatások.

A KIJELÖLT MAPPA TARTALMÁT MINDEN ESETBEN TÖRLI - ITT SOHA NEM LEHET KIVÉTEL-LISTA (explicit user
decision, 2026-09-22; CLAUDE.md 1. elv). Ami a képernyőn ki van pipálva, az megy; ami nincs, az marad.

Ami NEM kivétel, hanem a cél pontos meghatározása:
  - a mappa-LINK (junction/symlink) maga törlődik, a célja nem: az nem a takarított mappa tartalma;
  - gyökér, `C:\\Windows`, felhasználói profil és hasonló mappa nem lehet cél (`refuse_reason`): ha a
    %TEMP% egy ilyenre mutat, az elállítódott változó, nem ideiglenes mappa;
  - a böngészőknél NÉV SZERINT csak a gyorsítótár (és külön pipára a süti-fájl) a cél. A mentett
    jelszavakhoz, az előzményekhez és a könyvjelzőkhöz ez a modul soha nem nyúl.

2026-12-28: teljes átírás (explicit user decision: *„ujra is alkothatod az egesz page-t"*). A korábbi
mérések és döntések: docs/terep/funkciok.md (grep: `Rendszer karbantartás`)."""

# === AUTO-IMPORTS ===
import ctypes
import ctypes.wintypes
import glob
import logging
import os
import re
import shutil
import stat
import sys
import time
from app.common import CMD_TIMEOUT_RETURNCODE
from app.win32 import _SHQUERYRBINFO, file_privileges
# === /AUTO-IMPORTS ===


FILE_ATTRIBUTE_DIRECTORY = 0x10
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
ERROR_DIR_NOT_EMPTY = 145
# Ennyi kihagyott fájl NEVÉT naplózzuk mintának kategóriánként (a teljes lista ezres is lehet).
FAILED_SAMPLE_MAX = 8
# A komponenstár-takarítás (DISM) felső időkorlátja - lassú, merevlemezes gépen fél óránál is több.
COMPONENT_CLEANUP_TIMEOUT = 3600
# Ennyi másodpercenként szól vissza a törlés a haladásról (a felület sávja ebből megy).
PROGRESS_EVERY = 0.4
SERVICE_START_WAIT = 12


# ---------------------------------------------------------------- segédek
def _fmt_bytes(n):
    """Bájt -> emberi olvasható méret (KB/MB/GB)."""
    n = float(max(n or 0, 0))
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f"{int(n)} B" if unit == 'B' else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _long_path(path):
    """A `\\\\?\\` előtagos alak: így a 260 karakteres MAX_PATH korlát nem érvényes.
    TEREPEN (2026-11-03, ASUS Vivobook, Win10, `LongPathsEnabled` nélkül): a WU-gyorsítótár
    735 729 fájljának útvonala hosszabb volt 260 karakternél, és minden sima `os.remove` /
    `rmtree` `WinError 3`-mal (útvonal nem található) bukott. Mérve a fejlesztői gépen: az
    előtagos útvonallal 618 karakteres fájl is törölhető/listázható."""
    p = os.path.abspath(path)
    if p.startswith('\\\\?\\'):
        return p
    if p.startswith('\\\\'):
        return '\\\\?\\UNC\\' + p[2:]
    return '\\\\?\\' + p


def _disp(path):
    """A naplóba / képernyőre az előtag nélküli alak kerül."""
    if path.startswith('\\\\?\\UNC\\'):
        return '\\\\' + path[8:]
    return path[4:] if path.startswith('\\\\?\\') else path


def _norm(path):
    return os.path.normcase(os.path.abspath(path)).rstrip('\\')


def refuse_reason(path):
    """Miért nem lehet ez a mappa takarítási cél, vagy '' ha lehet.

    A törlő minden célja átmegy rajta. A %TEMP% egy átállítható változó: ha `C:\\`-re, a
    `C:\\Windows`-ra vagy a felhasználó mappájára mutat, a „mappa tartalmának törlése" a gépet vinné el.
    A saját hiba, amiből ez a szabály lett: egy üres szűrő a gép minden folyamatát leállította
    (2026-12-05, CLAUDE.md 18. fejezet)."""
    if not path or not str(path).strip():
        return 'üres útvonal'
    if not os.path.isabs(path) or not os.path.splitdrive(path)[0]:
        return 'nem teljes útvonal'
    env = os.environ.get
    prof = env('USERPROFILE') or ''
    protected = [env('SystemRoot') or r'C:\Windows', env('ProgramData'), env('ProgramFiles'),
                 env('ProgramFiles(x86)'), env('APPDATA'), env('LOCALAPPDATA'), env('OneDrive'), prof]
    protected.append(os.path.join(protected[0], 'System32'))
    if prof:
        protected += [os.path.join(prof, d) for d in
                      ('Desktop', 'Documents', 'Downloads', 'Pictures', 'Videos', 'Music')]
    for cand in {_norm(path), _norm(os.path.realpath(path))}:
        if len(cand) <= 2:
            return 'egy meghajtó gyökere'
        for p in protected:
            if p and (_norm(p) == cand or _norm(p).startswith(cand + '\\')):
                return f'a(z) {p} mappa is benne van'
    return ''


def _exists(path):
    """Megvan-e: True / False / None (nincs jogunk megnézni - ez nem „nincs")."""
    try:
        os.lstat(_long_path(path))
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None


# ---------------------------------------------------------------- törlés
def _remove_file(path):
    """Egy fájl törlése; írásvédett fájlnál a védelmet levéve újrapróbálja."""
    try:
        os.remove(path)
        return True
    except PermissionError:
        try:
            os.chmod(path, stat.S_IWRITE)
            os.remove(path)
            return True
        except OSError:
            return False
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _remove_dir(path):
    """Egy üres mappa (vagy mappa-link) törlése. True = nincs többé, None = nem üres."""
    for retry in (False, True):
        try:
            if retry:
                os.chmod(path, stat.S_IWRITE)      # az írásvédett mappát a Windows sem törli
            os.rmdir(path)
            return True
        except FileNotFoundError:
            return True
        except PermissionError:
            continue
        except OSError as e:
            return None if getattr(e, 'winerror', 0) == ERROR_DIR_NOT_EMPTY else False
    return False


def _new_state():
    return {'freed': 0, 'removed': 0, 'failed': 0, 'unreadable': 0, 'samples': [], 'cancelled': False}


def _sample(st, text):
    if len(st['samples']) < FAILED_SAMPLE_MAX:
        st['samples'].append(text)


def _delete_contents(folder, st, cancel_check=None, on_progress=None):
    """Egy mappa TARTALMÁNAK törlése, alulról felfelé, fájlonként: a zárolt fájl kimarad, a többi
    törlődik (2026-09-22: a régi, almappánkénti `rmtree` egyetlen zárolt fájl miatt az egész almappát
    bent hagyta). Saját verem, nem rekurzió: egy nagyon mély mappa sem akaszthatja meg. A fájl
    adatai (méret, link-e) a mappalistából jönnek, nem fájlonkénti külön lekérdezésből."""
    def open_dir(p):
        try:
            with os.scandir(p) as it:
                return list(it)
        except FileNotFoundError:
            return []
        except OSError as e:
            st['unreadable'] += 1
            _sample(st, f'{_disp(p)} (nem olvasható: {e.__class__.__name__})')
            return None

    root = open_dir(folder)
    if root is None:
        return
    last = time.monotonic()
    stack = [(folder, iter(root))]
    while stack:
        cur, entries = stack[-1]
        e = next(entries, None)
        if e is None:
            stack.pop()
            # A gyökér marad (a mappa tartalmát töröljük, nem a mappát). Nem üres = zárolt fájl maradt
            # benne, vagy épp most írt bele valaki: a fájl-szint már megszámolta.
            if stack and _remove_dir(cur) is False:
                st['failed'] += 1
                _sample(st, _disp(cur))
            continue
        if cancel_check and cancel_check():
            st['cancelled'] = True
            return
        try:
            info = e.stat(follow_symlinks=False)
            attrs, size = info.st_file_attributes, info.st_size
        except FileNotFoundError:
            continue
        except OSError:
            attrs, size = 0, 0
        is_dir = bool(attrs & FILE_ATTRIBUTE_DIRECTORY)
        if is_dir and not attrs & FILE_ATTRIBUTE_REPARSE_POINT:
            sub = open_dir(e.path)
            if sub is not None:
                stack.append((e.path, iter(sub)))
            continue
        # A link maga törlődik, a célja érintetlen.
        ok = _remove_dir(e.path) if is_dir else _remove_file(e.path)
        if ok:
            if not is_dir:
                st['freed'] += size
                st['removed'] += 1
        else:
            st['failed'] += 1
            _sample(st, _disp(e.path))
        if on_progress and time.monotonic() - last >= PROGRESS_EVERY:
            last = time.monotonic()
            on_progress(st['freed'], st['removed'])


def clean_target(target, cancel_check=None, on_progress=None):
    """Egy cél törlése. `target`: {'path', 'kind'}; kind: 'contents' (a mappa tartalma), 'tree' (a mappa
    maga is), 'file' (egy fájl, a `sidecars` csak akkor megy, ha a főfájl már törlődött).
    Visszaad: az állapot-szótár + 'refused' (ok-szöveg, ha a cél elutasítva) és 'missing'."""
    st = _new_state()
    path, kind = target.get('path'), target.get('kind', 'contents')
    st['refused'] = refuse_reason(path)
    st['missing'] = False
    if st['refused']:
        logging.error(f"[TEMPCLEAN] Cél ELUTASÍTVA: {path!r} - {st['refused']}")
        return st
    there = _exists(path)
    if there is not True:
        st['missing'] = there is False
        st['unreadable'] = int(there is None)
        logging.info(f"[TEMPCLEAN] {path}: {'nincs ilyen' if st['missing'] else 'NEM ELÉRHETŐ (nincs jogunk hozzá)'}")
        return st
    logging.warning(f"[TEMPCLEAN] Törlés indul ({kind}): {path}")
    if kind == 'file':
        # Süti-adatbázis: ha a böngésző fogja, a naplófájljához sem nyúlunk (félbe ne maradjon).
        for i, p in enumerate([path] + list(target.get('sidecars') or [])):
            try:
                size = os.path.getsize(_long_path(p))
            except OSError:
                continue
            if _remove_file(_long_path(p)):
                st['freed'] += size
                st['removed'] += 1
            else:
                st['failed'] += 1
                _sample(st, p)
                if i == 0:
                    break
    else:
        root = _long_path(path)
        if os.lstat(root).st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT:
            # A cél maga is link (pl. másik meghajtóra tett TEMP): a tartalma kell, nem a link.
            root = _long_path(os.path.realpath(path))
        _delete_contents(root, st, cancel_check, on_progress)
        if kind == 'tree' and not st['cancelled'] and _remove_dir(root) is False:
            st['failed'] += 1
            _sample(st, path)
    logging.info(f"[TEMPCLEAN] {path}: {st['removed']} fájl törölve ({_fmt_bytes(st['freed'])}), "
                 f"{st['failed']} kimaradt, {st['unreadable']} nem olvasható mappa"
                 f"{' (MEGSZAKÍTVA)' if st['cancelled'] else ''}"
                 + (f" - minta: {st['samples']}" if st['samples'] else ''))
    return st


def has_links(folder):
    """Van-e a mappában (bármilyen mélyen) mappa- vagy fájl-link. Olvashatatlan almappa = igen."""
    stack = [_long_path(folder)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    attrs = e.stat(follow_symlinks=False).st_file_attributes
                    if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                        return True
                    if attrs & FILE_ATTRIBUTE_DIRECTORY:
                        stack.append(e.path)
        except OSError:
            return True
    return False


def remove_tree(run, path, cancel_check=None, on_progress=None):
    """Egy egész mappa törlése akkor is, ha más a tulajdonosa (`Windows.old`, `$WINDOWS.~BT`). Előbb a
    rendszergazda mentési/visszaállítási jogával, ami semminek nem írja át a jogait. Csak ha így is maradt
    valami, ÉS nincs benne link, akkor `takeown` + `icacls`: ezek ÁTMENNEK a linken (mérve 2026-12-28), és
    egy régi Windows linkjei az élő `C:\\Users`-re mutatnak. A `takeown` `/D` nélkül: a válaszbetű
    nyelvfüggő. Visszaad: mint a `clean_target`."""
    target = {'path': path, 'kind': 'tree'}
    with file_privileges():
        st = clean_target(target, cancel_check, on_progress)
        if st['cancelled'] or st['refused'] or _exists(path) is False:
            return st
        if has_links(path):
            logging.warning(f"[TEMPCLEAN] {path}: maradt benne link vagy olvashatatlan mappa - jog-átvétel nélkül hagyjuk.")
            return st
        logging.warning(f"[TEMPCLEAN] {path} a törlés után is megvan - tulajdonjog és jog átvétele, újra.")
        run(['takeown', '/F', path, '/R', '/A'], timeout=900, ok_codes=(0, 1))
        run(['icacls', path, '/grant', '*S-1-5-32-544:F', '/T', '/C', '/Q'], timeout=900, ok_codes=(0, 1))
        again = clean_target(target, cancel_check)
    for k in ('freed', 'removed'):
        again[k] += st[k]
    return again


# ---------------------------------------------------------------- méret
def folder_size(folder):
    """(bájt, fájl) egy mappa teljes tartalmára. Linket nem követ. Ha a mappa vagy egy almappája NEM
    OLVASHATÓ, a hiányzó rész nem 0: a gyökérnél (None, None), almappánál a harmadik érték True
    (a méret ilyenkor „legalább")."""
    tot = n = 0
    partial = False
    stack = [_long_path(folder)]
    first = True
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        s = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if s.st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                    if s.st_file_attributes & FILE_ATTRIBUTE_DIRECTORY:
                        stack.append(e.path)
                    else:
                        tot += s.st_size
                        n += 1
        except OSError:
            if first:
                return None, None, True
            partial = True
        first = False
    return tot, n, partial


def _target_size(t):
    if t.get('kind') == 'file':
        tot = 0
        for p in [t['path']] + list(t.get('sidecars') or []):
            try:
                tot += os.path.getsize(_long_path(p))
            except OSError:
                pass
        return tot, 1, False
    return folder_size(t['path'])


def _recycle_bin_info():
    """(bájt, elemszám) a Lomtárról, vagy (None, None) ha nem kérdezhető le."""
    try:
        info = _SHQUERYRBINFO()
        info.cbSize = ctypes.sizeof(_SHQUERYRBINFO)
        hr = ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
        if hr == 0:
            return info.i64Size, info.i64NumItems
        logging.warning(f"[TEMPCLEAN] A Lomtár nem kérdezhető le (0x{hr & 0xFFFFFFFF:08X}).")
    except Exception as e:
        logging.warning(f"[TEMPCLEAN] SHQueryRecycleBinW hiba: {e}")
    return None, None


def empty_recycle_bin():
    """A Lomtár ürítése, VISSZAOLVASÁSSAL. Visszaad: {'freed', 'items', 'state'}; state:
    'already' (bizonyítottan üres volt), 'ok' (utána 0 elem), 'partial', 'unknown' (nem kérdezhető le,
    2026-12-28-ig ez is „már üres volt"-ként jelent meg)."""
    size, items = _recycle_bin_info()
    if items == 0:
        logging.info("[TEMPCLEAN] A Lomtár már üres volt.")
        return {'freed': 0, 'items': 0, 'state': 'already'}
    logging.warning(f"[TEMPCLEAN] Lomtár ÜRÍTÉSE: {items if items is not None else '?'} elem, {_fmt_bytes(size)}")
    try:
        ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x1 | 0x2 | 0x4)
    except Exception as e:
        logging.warning(f"[TEMPCLEAN] SHEmptyRecycleBinW hiba: {e}")
    after_size, after_items = _recycle_bin_info()
    state = 'unknown' if after_items is None else 'ok' if after_items == 0 else 'partial'
    if state != 'ok':
        logging.warning(f"[TEMPCLEAN] A Lomtár ürítés után: {after_items} elem ({state}).")
    freed = max(0, (size or 0) - (after_size or 0)) if state != 'unknown' else 0
    return {'freed': freed, 'items': items or 0, 'state': state}


# ---------------------------------------------------------------- böngészők
# (név, az adatmappa helye, maga az adatmappa is profil-e). A Local az Opera gyorsítótára, a Roaming a többi.
_CHROMIUM = (
    ('Chrome', 'LOCALAPPDATA', r'Google\Chrome\User Data', False),
    ('Edge', 'LOCALAPPDATA', r'Microsoft\Edge\User Data', False),
    ('Brave', 'LOCALAPPDATA', r'BraveSoftware\Brave-Browser\User Data', False),
    ('Vivaldi', 'LOCALAPPDATA', r'Vivaldi\User Data', False),
    ('Opera', 'LOCALAPPDATA', r'Opera Software\Opera Stable', True),
    ('Opera', 'APPDATA', r'Opera Software\Opera Stable', True),
    ('Opera GX', 'LOCALAPPDATA', r'Opera Software\Opera GX Stable', True),
    ('Opera GX', 'APPDATA', r'Opera Software\Opera GX Stable', True),
)
# CSAK ezek a nevek. Minden más (Login Data, Web Data, History, Bookmarks, Local Storage…) marad.
_PROFILE_CACHES = ('Cache', 'Code Cache', 'GPUCache', 'DawnCache', 'DawnGraphiteCache', 'DawnWebGPUCache')
_SHARED_CACHES = ('ShaderCache', 'GrShaderCache', 'GraphiteDawnCache', 'GPUPersistentCache')


def _chromium_profiles():
    """(böngésző, adatmappa, [profil-mappák]) minden telepített Chromium-alapú böngészőhöz."""
    for name, var, rel, self_profile in _CHROMIUM:
        root = os.environ.get(var)
        base = os.path.join(root, rel) if root else ''
        if not base or not os.path.isdir(base):
            continue
        profs = [base] if self_profile else []
        for pat in ('Default', 'Profile *', 'Guest Profile'):
            profs += [p for p in glob.glob(os.path.join(glob.escape(base), pat)) if os.path.isdir(p)]
        yield name, base, profs


def _firefox_profiles(var):
    root = os.environ.get(var)
    return [p for p in glob.glob(os.path.join(glob.escape(root), 'Mozilla', 'Firefox', 'Profiles', '*'))
            if os.path.isdir(p)] if root else []


def _browser_cache_targets():
    out = []
    for name, base, profs in _chromium_profiles():
        out += [(name, os.path.join(p, sub)) for p in profs for sub in _PROFILE_CACHES]
        out += [(name, os.path.join(base, sub)) for sub in _SHARED_CACHES]
    out += [('Firefox', os.path.join(p, 'cache2')) for p in _firefox_profiles('LOCALAPPDATA')]
    return [{'path': p, 'kind': 'contents', 'app': n} for n, p in out if os.path.isdir(p)]


def _browser_cookie_targets():
    """CSAK a süti-adatbázisok (ezekben vannak a weboldalas belépések). A jelszavak külön fájlban
    vannak (`Login Data`, `key4.db`, `logins.json`), azokhoz nem nyúlunk."""
    out = []
    for name, _base, profs in _chromium_profiles():
        for p in profs:
            for f in (os.path.join(p, 'Network', 'Cookies'), os.path.join(p, 'Cookies')):
                if os.path.isfile(f):
                    out.append({'path': f, 'kind': 'file', 'app': name, 'sidecars': [f + '-journal']})
    for p in _firefox_profiles('APPDATA'):
        f = os.path.join(p, 'cookies.sqlite')
        if os.path.isfile(f):
            out.append({'path': f, 'kind': 'file', 'app': 'Firefox', 'sidecars': [f + '-wal', f + '-shm']})
    return out


# ---------------------------------------------------------------- kategóriák
def _temp_folders():
    """A felhasználó ideiglenes mappái: a %TEMP%, a %TMP% és a gyári hely. NEM a
    `tempfile.gettempdir()`: az egy nem írható %TEMP% mellett a `C:\\TEMP`-re, végül az AKTUÁLIS
    munkamappára esik vissza, és annak a tartalmát törölnénk."""
    env = os.environ.get
    out = {}       # a valódi (8.3-as rövid névtől és linktől mentes) hely -> az útvonal
    for p in (env('TEMP'), env('TMP'), os.path.join(env('LOCALAPPDATA') or '', 'Temp') if env('LOCALAPPDATA') else ''):
        if not p or not p.strip():
            continue
        real = _norm(os.path.realpath(p))
        if any(real == x or real.startswith(x + '\\') for x in out):
            continue
        out = {x: y for x, y in out.items() if not x.startswith(real + '\\')}
        out[real] = p
    return list(out.values())


def _crash_dump_targets(win, local):
    out = [os.path.join(win, 'Minidump'), os.path.join(win, 'LiveKernelReports')]
    if local:
        out.insert(0, os.path.join(local, 'CrashDumps'))
    return [_dir(p) for p in out] + [{'path': os.path.join(win, 'MEMORY.DMP'), 'kind': 'file'}]


def _dir(path):
    return {'path': path, 'kind': 'contents'}


def categories(sys_drive):
    """MINDEN kategória EGY helyen (a GUI lapja, a CLI és a törlés is ebből megy). Mezők:
    key, group ('alap' | 'extra' | 'bongeszo'), label, desc (egy mondat: mi ez), default,
    targets (lásd `clean_target`), services (a törlés idejére leállítandó), special (külön lépés),
    warn (piros figyelmeztetés: a képernyőn a pipánál ÉS a megerősítő kérdésben is megjelenik).

    A `user_temp` szándékosan az utolsó törölt mappa, lásd `run_order`."""
    root = (sys_drive or 'C:').rstrip('\\/') + '\\'
    win = os.path.join(root, 'Windows')
    env = os.environ.get
    local, prof = env('LOCALAPPDATA') or '', env('USERPROFILE') or ''
    low = os.path.join(prof, 'AppData', 'LocalLow') if prof else ''
    wer = [os.path.join(root, 'ProgramData', 'Microsoft', 'Windows', 'WER')]
    if local:
        wer.append(os.path.join(local, 'Microsoft', 'Windows', 'WER'))
    shader = []
    if local:
        shader += [os.path.join(local, 'D3DSCache')]
        shader += [os.path.join(local, 'NVIDIA', d) for d in ('DXCache', 'GLCache')]
        shader += [os.path.join(local, 'AMD', d) for d in ('DxCache', 'DxcCache', 'Dx9Cache', 'GLCache', 'OglCache', 'VkCache')]
    if low:
        shader += [os.path.join(low, 'NVIDIA', 'PerDriverVersion', d) for d in ('DXCache', 'GLCache')]
        shader += [os.path.join(low, 'Intel', 'ShaderCache')]
    old = sorted(p for p in glob.glob(os.path.join(root, 'Windows.old*'))
                 if os.path.isdir(p) and re.fullmatch(r'Windows\.old([.(]\d+\)?)?', os.path.basename(p), re.I))
    old += [os.path.join(root, d) for d in ('$WINDOWS.~BT', '$WINDOWS.~WS')]
    explorer = os.path.join(local, 'Microsoft', 'Windows', 'Explorer') if local else ''
    thumbs = [p for pat in ('thumbcache_*', 'iconcache_*')
              for p in glob.glob(os.path.join(glob.escape(explorer), pat))] if explorer else []

    def cat(key, group, label, desc, targets=(), default=False, services=(), special=False, warn=''):
        return {'key': key, 'group': group, 'label': label, 'desc': desc, 'default': default,
                'targets': list(targets), 'services': list(services), 'special': special, 'warn': warn}
    return [
        # Alapból bepipálva: explicit user decision, 2026-11-23 (a két TEMP, a WU-gyorsítótár, a Lomtár).
        cat('user_temp', 'alap', '👤 Ideiglenes fájlok (felhasználó)',
            'A %TEMP% mappa: programok és telepítők hátrahagyott szemete.',
            [_dir(p) for p in _temp_folders()], default=True),
        cat('windows_temp', 'alap', '🖥️ Ideiglenes fájlok (Windows)',
            'A C:\\Windows\\Temp mappa.', [_dir(os.path.join(win, 'Temp'))], default=True),
        cat('wu_cache', 'alap', '🔄 Windows Update letöltések',
            'Már letöltött frissítés-csomagok. Ha kell, a Windows újra letölti.',
            [_dir(os.path.join(win, 'SoftwareDistribution', 'Download'))], default=True, services=('wuauserv', 'bits')),
        cat('recycle_bin', 'alap', '🗑️ Lomtár', 'Minden meghajtó Lomtára. Végleges törlés.', default=True, special=True),

        cat('windows_old', 'extra', '📁 Előző Windows (Windows.old)',
            'A frissítés vagy újratelepítés előtti rendszer, és a félbemaradt frissítés maradéka. Sokszor 10-30 GB.',
            [{'path': p, 'kind': 'tree'} for p in old],
            warn='Utána nem lehet visszaállni az előző Windowsra. Ha a gép formázás nélkül lett újratelepítve, '
                 'a tulajdonos RÉGI FÁJLJAI is ebben vannak (Windows.old\\Users): előbb nézd meg!'),
        cat('component_cleanup', 'extra', '🧩 Régi frissítések maradéka',
            'A lecserélt Windows-összetevők törlése (DISM), 5-20 perc.', special=True),
        cat('delivery_opt', 'extra', '📦 Frissítés-megosztás gyorsítótára',
            'A Windows ebből ad át frissítést más gépeknek (Delivery Optimization).',
            [_dir(os.path.join(win, 'ServiceProfiles', 'NetworkService', 'AppData', 'Local', 'Microsoft', 'Windows',
                               'DeliveryOptimization', 'Cache')),
             _dir(os.path.join(win, 'SoftwareDistribution', 'DeliveryOptimization'))], services=('DoSvc',)),
        cat('shader_cache', 'extra', '🎮 Grafikus gyorsítótár',
            'DirectX-, NVIDIA-, AMD- és Intel-shaderek. A játékok első indulása utána lassabb.',
            [_dir(p) for p in shader]),
        cat('thumbnail_cache', 'extra', '🖼️ Bélyegképek és ikonok',
            'A Windows Intéző újra elkészíti. Amit épp használ, az kijelentkezés után törölhető.',
            [{'path': p, 'kind': 'file'} for p in thumbs]),
        cat('inet_cache', 'extra', '🌍 Internet Explorer és Office webes gyorsítótár',
            'Az INetCache mappa, benne az Outlookból megnyitott mellékletek ideiglenes példányai.',
            [_dir(os.path.join(local, 'Microsoft', 'Windows', 'INetCache'))] if local else [],
            warn='Ha valaki egy Outlookból megnyitott mellékletben dolgozott, és nem mentette máshová, az a '
                 'módosítása elvész.'),
        cat('wer', 'extra', '⚠️ Hibajelentések', 'Régi programhiba-jelentések (Windows Error Reporting).',
            [_dir(os.path.join(b, d)) for b in wer for d in ('ReportQueue', 'ReportArchive', 'Temp')]),
        cat('crash_dumps', 'extra', '💥 Összeomlás-dumpok (kék halál is)',
            'Minidump, MEMORY.DMP és a programok dumpjai. Ha kék halált keresel, előbb nézd meg őket.',
            _crash_dump_targets(win, local)),
        cat('cbs_logs', 'extra', '📜 Windows telepítési naplók', 'A CBS- és a DISM-napló. Csak hibakereséshez kell.',
            [_dir(os.path.join(win, 'Logs', d)) for d in ('CBS', 'DISM')]),

        # A BÖNGÉSZŐK SOHA nincsenek alapból bepipálva (explicit user decision, 2026-12-28: *„a chrome
        # jelszavakat meg ezeket meg veletlen se tudjam törölni … alapbol sose legyne bepipalva"*).
        cat('browser_cache', 'bongeszo', '🌐 Böngésző-gyorsítótár',
            'Csak az ideiglenes képek és oldalak. Nem jelentkeztet ki sehonnan. A böngészőt előbb zárd be.',
            _browser_cache_targets()),
        cat('browser_cookies', 'bongeszo', '🍪 Sütik és bejelentkezések',
            'A weboldalak sütijei. A böngészőt előbb zárd be, különben nem törölhetők.',
            _browser_cookie_targets(),
            warn='MINDENHOVA ÚJRA BE KELL JELENTKEZNI: Gmail, Facebook, bank, webáruházak, minden weboldal, '
                 'minden böngészőben. A mentett jelszavak megmaradnak.'),
    ]


def run_order(cats):
    """A futás sorrendje: a felhasználói TEMP az utolsó. A futó exe kicsomagolt fájljai is ott vannak
    (`_MEI…`): mérve (2026-12-28) a `base_library.zip`, az SSL-modul és a `ui.html` törölhető a futó
    program alól, és onnantól egy később betöltött modul hibára fut. Így minden más lépés (a
    szolgáltatások visszaindítása is) még ép programmal megy le."""
    return [c for c in cats if c['key'] != 'user_temp'] + [c for c in cats if c['key'] == 'user_temp']


def measure_categories(sys_drive):
    """A méret-előnézet: {'sizes': {kulcs: {bytes, files, partial, missing, apps}}, 'disk': {free, total}}.
    `bytes` None = nem olvasható (vagy, a komponenstárnál, csak futáskor derül ki); `missing` = ezen a
    gépen nincs ilyen mappa."""
    sizes = {}
    t0 = time.monotonic()
    with file_privileges():
        for c in categories(sys_drive):
            key = c['key']
            if key == 'recycle_bin':
                b, n = _recycle_bin_info()
                sizes[key] = {'bytes': b, 'files': n}
                continue
            if c['special']:
                sizes[key] = {'bytes': None, 'files': None}
                continue
            b = n = 0
            partial = found = unreadable = False
            apps = []
            for t in c['targets']:
                there = _exists(t['path'])
                if there is False or refuse_reason(t['path']):
                    continue
                found = True
                if there is None:
                    unreadable = True
                    continue
                x, y, p = _target_size(t)
                if x is None:
                    unreadable = True
                    continue
                b, n, partial = b + x, n + y, partial or p
                if t.get('app') and t['app'] not in apps:
                    apps.append(t['app'])
            if unreadable and not b:
                b = n = None
            sizes[key] = {'bytes': b, 'files': n, 'partial': partial or unreadable, 'missing': not found, 'apps': apps}
    try:
        du = shutil.disk_usage(sys_drive)
        disk = {'free': du.free, 'total': du.total}
    except OSError as e:
        logging.warning(f"[TEMPCLEAN] A szabad hely nem kérdezhető le ({sys_drive}): {e}")
        disk = {'free': None, 'total': None}
    logging.info(f"[TEMPCLEAN] Méret-felmérés ({time.monotonic() - t0:.1f} mp): " + ', '.join(
        f"{k}={'nincs' if v.get('missing') else '?' if v['bytes'] is None else _fmt_bytes(v['bytes'])}"
        for k, v in sizes.items()) + f" | szabad hely: {_fmt_bytes(disk['free']) if disk['free'] is not None else '?'}")
    return {'sizes': sizes, 'disk': disk}


# ---------------------------------------------------------------- komponenstár, szolgáltatások
def run_component_cleanup(run):
    """A komponenstár (WinSxS) takarítása: `DISM /Online /Cleanup-Image /StartComponentCleanup`.
    SZÁNDÉKOSAN /ResetBase NÉLKÜL: az minden telepített frissítést eltávolíthatatlanná tenne.
    Visszaad: (ok, üzenet)."""
    from app.drivers_core import dism_failure_reason
    logging.warning("[TEMPCLEAN] Komponenstár-takarítás INDUL (DISM /StartComponentCleanup).")
    res = run(['dism', '/English', '/Online', '/Cleanup-Image', '/StartComponentCleanup'],
              timeout=COMPONENT_CLEANUP_TIMEOUT)
    rc = getattr(res, 'returncode', -1)
    out = (getattr(res, 'stdout', '') or '')
    ok = rc in (0, 3010) and 'successfully' in out.lower()
    logging.info(f"[TEMPCLEAN] Komponenstár-takarítás vége: rc={rc}, ok={ok}")
    if ok:
        return True, 'a gép újraindításakor fejeződik be' if rc == 3010 else ''
    if rc == CMD_TIMEOUT_RETURNCODE:
        return False, f'{COMPONENT_CLEANUP_TIMEOUT // 60} perc alatt nem ért végig; újraindítás után próbáld újra'
    if '0x800f0806' in out.lower():
        return False, 'egy korábbi frissítés újraindításra vár; indítsd újra a gépet, és próbáld újra'
    lines = [ln.strip() for ln in out.replace('\r', '\n').splitlines() if ln.strip() and '%' not in ln]
    return False, dism_failure_reason(out) or ' '.join(lines[-2:])[-200:] or f'kód: {rc}'


def _ps_names(names):
    return ','.join("'" + n.replace("'", "''") + "'" for n in names)


def stop_services(run, names):
    """A szolgáltatások leállítása a törlés idejére. Visszaad: a leállítás ELŐTT futók listája (a futó
    függőikkel együtt; csak ezek indulnak vissza), vagy None, ha az állapot nem volt lekérdezhető - akkor
    SEMMIT nem állít le. (2026-12-28-ig a válasz nélküli lekérdezés „egyik sem futott"-nak számított, és a
    leállított szolgáltatások úgy maradtak.)"""
    if not names:
        return []
    ps = (f"foreach($n in @({_ps_names(names)})) {{ $s=Get-Service -Name $n -ErrorAction SilentlyContinue; if($s) {{ "
          "if($s.Status -eq 'Running') { 'RUNNING:'+$n; $s.DependentServices | Where-Object { $_.Status -eq 'Running' } | "
          "ForEach-Object { 'RUNNING:'+$_.Name } } } }; 'ASKED'")
    res = run(['powershell', '-NoProfile', '-Command', ps], timeout=60)
    lines = [ln.strip() for ln in (getattr(res, 'stdout', '') or '').splitlines()]
    if 'ASKED' not in lines:
        logging.error(f"[TEMPCLEAN] A szolgáltatások állapota nem kérdezhető le ({names}) - egyiket sem állítjuk le.")
        return None
    running = list(dict.fromkeys(ln[8:] for ln in lines if ln.startswith('RUNNING:') and ln[8:]))
    if not running:
        logging.info(f"[TEMPCLEAN] Szolgáltatások: {names} - egyik sem futott.")
        return []
    logging.warning(f"[TEMPCLEAN] Szolgáltatások LEÁLLÍTÁSA: {running}")
    run(['powershell', '-NoProfile', '-Command',
         f"Stop-Service -Name @({_ps_names(running)}) -Force -ErrorAction SilentlyContinue"], timeout=90)
    return running


def start_services(run, names):
    """A korábban futó szolgáltatások visszaindítása, VISSZAOLVASÁSSAL. Visszaad: azok listája,
    amelyek NEM futnak utána (üres = minden rendben)."""
    if not names:
        return []
    ps = (f"$l=@({_ps_names(names)}); foreach($n in $l) {{ Start-Service -Name $n -ErrorAction SilentlyContinue }}; "
          f"$t=(Get-Date).AddSeconds({SERVICE_START_WAIT}); do {{ $bad=@($l | Where-Object {{ "
          "(Get-Service -Name $_ -ErrorAction SilentlyContinue).Status -ne 'Running' }); "
          "if($bad.Count) { Start-Sleep -Milliseconds 500 } } while($bad.Count -and (Get-Date) -lt $t); "
          "$bad | ForEach-Object { 'NOTRUNNING:'+$_ }; 'ASKED'")
    res = run(['powershell', '-NoProfile', '-Command', ps], timeout=120)
    lines = [ln.strip() for ln in (getattr(res, 'stdout', '') or '').splitlines()]
    bad = [ln[11:] for ln in lines if ln.startswith('NOTRUNNING:')] if 'ASKED' in lines else list(names)
    (logging.error if bad else logging.info)(
        f"[TEMPCLEAN] Szolgáltatások visszaindítva: {names}" + (f" - NEM FUT / nem ellenőrizhető: {bad}" if bad else ''))
    return bad


# ---------------------------------------------------------------- a saját futó programunk
def own_runtime_files(root=None):
    """A futó exe kicsomagolt fájljai (a %TEMP%-ben, `_MEI…`), vagy None, ha nem exéből fut."""
    root = root or (getattr(sys, '_MEIPASS', None) if getattr(sys, 'frozen', False) else None)
    if not root:
        return None
    return {os.path.join(d, f) for d, _s, files in os.walk(root) for f in files}


def own_runtime_missing(before):
    """Hány fájlunkat vitte el a TEMP ürítése. Nem kivétel-lista: a törlés ezeket is viszi, a program
    ilyenkor kimondja, és újraindul (egy hiányzó SSL-modullal vagy tábla-sablonnal nem dolgozhat tovább)."""
    gone = [p for p in (before or ()) if not os.path.exists(p)]
    if gone:
        logging.warning(f"[TEMPCLEAN] A takarítás a futó program {len(gone)} fájlját is törölte "
                        f"(pl. {[os.path.basename(p) for p in gone[:5]]}) - újraindítás kell.")
    return len(gone)
