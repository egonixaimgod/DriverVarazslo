"""DriverVarázsló GUI - Mentés és Visszaállítás nézet (2026-11-04-én újraírva).

Driver-mentés (third-party / a Windows saját driverei / mindkettő), visszaállítás egy
mentésből erre a gépre vagy egy nem induló Windowsra, a Windows saját drivereinek
kinyerése egy telepítő-lemezképből, visszaállítási pont. A logika EGY példányban az
`app/backup_core.py`-ban van, ez a fájl csak a felület (és a CLI) kapuja: mappát kér,
szálat indít, és a haladást a folyamatablakba küldi."""

# === AUTO-IMPORTS ===
import logging
from app import backup_core
from app import drivers_core
# === /AUTO-IMPORTS ===


class GuiBackupMixin:
    """Mentés és Visszaállítás nézet. A DriverToolApi része (összerakás: app/gui/api.py)."""

    def _bk_logger(self, task):
        """A mag `log` callbackja: a sor a folyamatablakba megy, a DISM folyamatjelzője
        (`[===  42.0%  ]`) és a sor eleji számláló (`backup_core.progress_count`) pedig a sávra."""
        def log(msg):
            msg = str(msg)
            pct = backup_core.progress_percent(msg)
            if pct is not None:
                self.emit('task_progress', {'task': task, 'current': int(pct), 'total': 100, 'unit': 'percent'})
                return
            ev = {'task': task, 'log': msg}
            count = backup_core.progress_count(msg)
            if count:
                ev.update({'current': count[0], 'total': count[1], 'counter': f'{count[0]} / {count[1]}'})
            self.emit('task_progress', ev)
        return log

    # ------------------------------------------------------------------ áttekintés
    def get_backup_overview(self, source=None):
        """A nézet induló adatai: honnan ment a program, mekkora a két rész, és milyen
        automatikus mentések vannak ezen a lemezen. `source`: a mentés forrása, amit a GUI a
        nézetben választ (None/'' = ez a gép; 2026-11-05 óta nincs globális „másik lemez” sáv).
        A CLI nem küldi, ott a globális cél dönt."""
        target = source or self.target_os_path
        logging.info(f"[API] get_backup_overview() - cél: {target or 'élő rendszer'}")
        try:
            sizes = backup_core.store_overview(target)
        except Exception as e:
            logging.error(f"[BACKUP] A driver-tár áttekintése elbukott: {e}", exc_info=True)
            sizes = None
        auto = self.list_auto_backups(target)
        return {'source': backup_core.describe_source(target), 'offline': bool(target),
                'target_root': backup_core.target_root(target) if target else '',
                'is_pe': backup_core.in_winpe(),
                'sizes': sizes, 'auto_backups': auto}

    # ---------------------------------------------------------------------- mentés
    def backup_drivers(self, mode, dest=None, source=None):
        """Mentés indítása. `mode`: 'thirdparty' | 'windows' | 'all'; `dest`: a célmappa
        (None = mappaválasztó); `source`: melyik Windowsról (None = ez a gép, a CLI-ben a
        globális cél). A mentés ezen belül egy új, dátumozott mappába kerül."""
        logging.info(f"[API] backup_drivers(mode={mode!r}, dest={dest!r}, source={source!r})")
        if mode not in backup_core.BACKUP_MODES:
            self.emit('toast', {'message': f'Ismeretlen mentés-fajta: {mode}', 'type': 'error'})
            return
        dest = dest or self.select_directory('Hova mentsem a drivereket?')
        if not dest:
            logging.info("[BACKUP] Mégse - nincs célmappa")
            return
        target = source or self.target_os_path

        def worker():
            what = backup_core.BACKUP_MODES[mode][1]
            self.emit('task_start', {'task': 'backup', 'title': f'Driver-mentés: {what}'})
            r = backup_core.backup_drivers(self._run, self._bk_logger('backup'), self._check_cancel,
                                           dest, target, mode, self._si, self._nw)
            self._bk_complete(r)
        self._safe_thread('backup', worker)

    def backup_selected_drivers(self, published_names, list_target=None, dest=None):
        """A Driverek kezelése nézet „Kijelöltek mentése” gombja (2026-11-25, explicit user
        decision: ne kelljen az összeset kimenteni, ha egy kell). `list_target`: a lista
        lemeze ('' = ez a gép; egy oemNN.inf szám lemezenként mást jelent, ezért a mentés
        OTT fut, ahonnan a lista jött); a CLI nem küldi, ott a globális cél dönt.
        `dest` None = mappaválasztó."""
        names = [n for n in (published_names or []) if n]
        target = self.target_os_path if list_target is None else (list_target or None)
        logging.info(f"[API] backup_selected_drivers({names}, lemez: {target or 'élő rendszer'}, dest={dest!r})")
        if not names:
            self.emit('toast', {'message': 'Nincs kijelölt driver.', 'type': 'error'})
            return
        dest = dest or self.select_directory('Hova mentsem a kijelölt drivereket?')
        if not dest:
            logging.info("[BACKUP] Mégse - nincs célmappa")
            return

        def worker():
            self.emit('task_start', {'task': 'backup', 'title': f'Driver-mentés: {len(names)} kijelölt driver'
                                     + (f' – OFFLINE: {target}' if target else '')})
            r = backup_core.backup_selected_drivers(self._run, self._bk_logger('backup'), self._check_cancel,
                                                    dest, target, names)
            self._bk_complete(r, '\nVisszarakni: Mentés és Visszaállítás → 2. Driverek visszaállítása → '
                                 '„Mentés mappájának kiválasztása…” → ez a mappa.' if r.get('tp_count') else '')
        self._safe_thread('backup', worker)

    def _bk_complete(self, r, hint=''):
        """Egy mentés (`backup_core.backup_drivers` / `backup_selected_drivers`) zárása a felületen."""
        st = r['status']
        if st == 'ok':
            status = f'✅ Mentés kész ({r["size_mb"]:.0f} MB): {r["folder"]}'
        elif st == 'partial':
            status = f'⚠️ A mentés hiányos ({r["size_mb"]:.0f} MB): {r["folder"]}'
        elif st == 'cancelled':
            status = '❗ Megszakítva - a félkész mentés félbemaradtként megjelölve'
        elif st == 'no_space':
            status = '❌ Nincs elég hely a célmeghajtón'
        elif st == 'nothing':
            status = 'ℹ️ Ezen a Windowson nincs third-party driver - nem készült mentés'
        else:
            status = '❌ A mentés nem sikerült'
        log = '\n' + ('\n'.join('⚠️ ' + p for p in r['problems']) if r['problems'] else '') + hint
        self.emit('task_complete', {'task': 'backup', 'status': status, 'log': log,
                                    'folder': r.get('folder')})

    # ---------------------------------------------------------------- visszaállítás
    def inspect_backup_folder(self, path=None):
        """Egy mentés tartalma a felületnek (melyik csomagok, van-e Windows-rész).
        `path` None = mappaválasztó. Mégse esetén None."""
        path = path or self.select_directory('Válaszd ki a mentés mappáját')
        if not path:
            return None
        logging.info(f"[API] inspect_backup_folder({path!r})")
        info = backup_core.inspect_backup(path)
        logging.info(f"[RESTORE] {path}: ok={info['ok']}, {info['kind'] or info['error']}, "
                     f"{len(info['packages'])} csomag, windows={bool(info['windows'])}, "
                     f"figyelmeztetés: {info['warning'] or '-'}, választható mentések: {len(info['choices'])}")
        return info

    def compare_backup(self, path, target=None):
        """Mi van MOST is fent a mentés csomagjaiból a célon (None = ez a gép), és más verziójú-e
        a Windows? {'present': {csomag-mappa: bool} | None, 'version_warning': szöveg}. None = hiba."""
        try:
            info = backup_core.inspect_backup(path)
            out = backup_core.compare_with_target(info, target) if info['ok'] else None
        except Exception as e:
            logging.error(f"[RESTORE] A mentés és a cél összevetése elbukott ({path!r}, {target!r}): {e}", exc_info=True)
            return None
        have = (out or {}).get('present')
        logging.info(f"[API] compare_backup({path!r}, {target!r}): " + (
            'nem olvasható' if have is None else f'{sum(have.values())}/{len(have)} csomag már fent van')
            + (f"; {out['version_warning']}" if out and out['version_warning'] else ''))
        return out

    def list_auto_backups(self, root=None):
        """Egy lemez automatikus mentései (fix, kézi törlés). `root` None = ez a gép. A
        visszaállítás a kiválasztott cél lemezét kéri: egy nem induló Windows mentései annak a
        lemezén vannak. None = nem olvasható (az nem „nincs mentés”, a felület külön írja ki)."""
        try:
            out = backup_core.list_auto_backups(root or None)
        except Exception as e:
            logging.error(f"[BACKUP] Az automatikus mentések listája elbukott ({root!r}): {e}", exc_info=True)
            return None
        logging.info(f"[API] list_auto_backups({root!r}) -> {len(out)} db")
        return out

    def check_restore_target(self, path=None):
        """Egy másik (nem futó) Windows meghajtójának ellenőrzése: a visszaállítás célja, a
        mentés forrása és a Driverek nézet „Másik Windows” választója is ezt hívja.
        `path` None = mappaválasztó."""
        path = path or self.select_directory('Válaszd ki a másik Windows meghajtóját')
        if not path:
            return None
        root = backup_core.resolve_offline_root(path)
        problem = backup_core.offline_target_problem(root)
        logging.info(f"[API] check_restore_target({path!r}) -> {root}: {problem or 'rendben'}")
        return {'ok': not problem, 'root': root, 'error': problem,
                'label': '' if problem else backup_core.describe_windows(root)}

    def restore_drivers(self, source, target=None, packages=None, include_windows=True, fix_boot=True):
        """Visszaállítás a `source` mentésből. `target` None = erre a gépre, különben egy nem
        induló Windows meghajtója; `packages` = a kiválasztott csomag-mappák (None = mind)."""
        logging.info(f"[API] restore_drivers(source={source!r}, target={target!r}, "
                     f"packages={'mind' if packages is None else len(packages)}, "
                     f"windows={include_windows}, boot={fix_boot})")
        if target is None and backup_core.in_winpe():
            self.emit('toast', {'message': 'WinPE alatt nincs „erre a gépre” visszaállítás - válaszd ki a nem induló Windows meghajtóját.', 'type': 'error'})
            return

        def worker():
            where = f'→ {target}' if target else '→ erre a gépre'
            self.emit('task_start', {'task': 'restore', 'title': f'Driver-visszaállítás {where}'})
            try:
                r = backup_core.restore_drivers(self._run, self._bk_logger('restore'), self._check_cancel,
                                                self._si, self._nw, source, target, packages,
                                                include_windows, fix_boot)
            finally:
                # A pnputil/DISM itt Popen-nel fut, nem a `_run`-on: a csomaglista gyorsítótárát
                # nekünk kell eldobni, különben a Driverek nézet a régi listát mutatná.
                drivers_core.drop_driver_list_cache(self)
            status, log = self._restore_summary(r, bool(target))
            self.emit('task_complete', {'task': 'restore', 'status': status, 'log': log})
        self._safe_thread('restore', worker)

    @staticmethod
    def _restore_summary(r, offline):
        """A visszaállítás záró sora és a részletei a `backup_core.restore_drivers` eredményéből."""
        parts = []
        if r['tp_total']:
            parts.append(f'{r["tp_done"]}/{r["tp_total"]} third-party csomag fent van')
        if r['windows']:
            parts.append({'copied': 'a Windows hiányzó driver-fájljai visszamásolva',
                          'nothing': 'a Windows saját driverei közül semmi nem hiányzott',
                          'failed': 'a Windows saját fájljainak másolása HIBÁS'}[r['windows']])
        if r['boot'] is not None:
            parts.append('boot-betöltő újraírva' if r['boot'] else 'a boot-betöltő javítása NEM sikerült')
        what = ', '.join(parts)
        st = r['status']
        if st == 'ok':
            status = f'✅ Visszaállítás kész: {what}'
        elif st == 'errors':
            status = f'⚠️ Visszaállítás hibákkal: {what}'
        elif st == 'cancelled':
            status = '❗ Megszakítva' + (f' - eddig: {what}' if what else '')
        else:
            return '❌ A visszaállítás nem indult el', ''
        log = [f'❌ {p}' for p in r['tp_failed']]
        if r['in_use'] is not None:
            rest = r['tp_done'] - r['in_use']
            log.append(f'ℹ️ A visszarakott csomagokból {r["in_use"]} db hajt most egy eszközt.' + (
                f' A többi {rest} a driver-tárban van: nincs hozzá eszköz a gépben, vagy a Windows '
                f'jobb/újabb drivert talált hozzá.' if rest > 0 else ''))
        if st != 'cancelled':
            if offline:
                log.append('➡️ Indítsd el a gépet a javított Windowsról.')
            elif r['reboot']:
                log.append('➡️ A befejezéshez INDÍTSD ÚJRA a gépet: egy driver cseréje csak akkor fejeződik be.')
        return status, ('\n' + '\n'.join(log)) if log else ''

    # ------------------------------------------------------- telepítő-lemezképből
    def extract_wim(self, image=None, dest=None, target=None):
        """A Windows saját drivereinek kinyerése egy `install.wim` / `install.esd` fájlból
        (a neve a régi, mert a CLI és a felület így hívja). None = fájl-/mappaválasztó. `target`: a
        nézetben kiválasztott másik Windows meghajtója - WinPE alatt az ideiglenes fájlok oda mennek."""
        logging.info(f"[API] extract_wim(image={image!r}, dest={dest!r}, target={target!r})")
        image = image or self.select_file('Válaszd ki az install.wim vagy install.esd fájlt',
                                          'Windows lemezkép (*.wim;*.esd)')
        if not image:
            return
        dest = dest or self.select_directory('Hova mentsem a kinyert drivereket?')
        if not dest:
            return
        target = target or self.target_os_path

        def worker():
            self.emit('task_start', {'task': 'wim', 'title': 'Windows-driverek kinyerése lemezképből'})
            r = backup_core.extract_windows_drivers(self._run, self._bk_logger('wim'), self._check_cancel,
                                                    image, dest, target, self._si, self._nw)
            st = r['status']
            if st == 'ok':
                status = f'✅ {r["count"]} Windows-csomag kinyerve ({r["size_mb"]:.0f} MB): {r["folder"]}'
            elif st == 'partial':
                status = f'⚠️ Hiányos kinyerés ({r["count"]} csomag): {r["folder"]}'
            elif st == 'cancelled':
                status = '❗ Megszakítva'
            else:
                status = f'❌ Nem sikerült: {r["error"]}'
            self.emit('task_complete', {'task': 'wim', 'status': status, 'folder': r.get('folder'),
                                        'log': f'\n⚠️ {r["error"]}' if st == 'partial' else ''})
        self._safe_thread('wim', worker)

    # --------------------------------------------------------- visszaállítási pont
    def create_restore_point(self):
        logging.info("[API] create_restore_point()")
        if self.target_os_path or backup_core.in_winpe():
            self.emit('toast', {'message': '❌ Visszaállítási pont csak a most futó Windowsról készíthető (WinPE alól és másik lemezre nem).', 'type': 'error'})
            return

        def worker():
            self.emit('task_start', {'task': 'rp', 'title': 'Visszaállítási pont'})
            status, desc = backup_core.create_restore_point(
                self._run,
                lambda msg: self.emit('task_progress', {'task': 'rp', 'log': msg, 'indeterminate': True}))
            text = {'ok': f'✅ Visszaállítási pont létrehozva: {desc}',
                    'ok_unverified': '⚠️ A visszaállítási pont létrehozása elindult, de még nem látszik a listában',
                    'enable_failed': '❌ A rendszervédelem nem kapcsolható be ezen a gépen'}.get(
                status, '❌ A visszaállítási pont nem jött létre')
            self.emit('task_complete', {'task': 'rp', 'status': text})
        self._safe_thread('rp', worker)
