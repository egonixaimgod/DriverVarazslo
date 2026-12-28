"""DriverVarázsló GUI - Rendszer karbantartás, 1. szakasz: takarítás.
A közös logika (kategóriák, törlés, mérés): app/tempclean_core.py. A 2. szakasz (javítás,
lemez-ellenőrzés, optimalizálás): app/gui/sysrepair.py."""

# === AUTO-IMPORTS ===
import logging
import shutil
import threading
from app import tempclean_core as tc
from app.win32 import file_privileges
# === /AUTO-IMPORTS ===

BROWSER_KEYS = ('browser_cache', 'browser_cookies')


class GuiTempCleanMixin:
    """A Rendszer karbantartás nézet takarító része. A DriverToolApi része (app/gui/api.py)."""

    _tc_scanning = False
    # A legutóbbi takarítás a futó program saját fájljait is elvitte: újraindítás kell (a CLI olvassa).
    _tempclean_restart = False

    def scan_temp_sizes(self):
        """A méret-előnézet háttérszálon -> 'tempclean_sizes' esemény. Csak olvas, ezért nem megy át
        a _task_busy kapun. Futó felmérés vagy takarítás mellett nem indul másik: annak a végén
        úgyis friss méret jön."""
        if self._tc_scanning or self._task_busy == 'tempclean':
            logging.info("[TEMPCLEAN] Méret-felmérés nem indul: már fut egy felmérés vagy a takarítás.")
            return False
        self._tc_scanning = True

        def worker():
            try:
                res = tc.measure_categories(self.sys_drive)
            except Exception as e:
                logging.error(f"[TEMPCLEAN] Méret-felmérés hiba: {e}", exc_info=True)
                res = {'sizes': {}, 'disk': {}, 'error': str(e) or e.__class__.__name__}
            finally:
                self._tc_scanning = False
            self.emit('tempclean_sizes', res)
        threading.Thread(target=worker, daemon=True, name="tempclean-scan").start()
        return True

    def _disk_free(self):
        try:
            return shutil.disk_usage(self.sys_drive).free
        except OSError as e:
            logging.warning(f"[TEMPCLEAN] A szabad hely nem kérdezhető le: {e}")
            return None

    def clean_temp_files(self, options=None):
        """A bejelölt kategóriák takarítása ({kulcs: bool}; ami hiányzik, az az alapértéke szerint).
        Csak a futó Windowson: egy másik lemezen lévő rendszer %TEMP%-je nem egyértelmű."""
        if self.target_os_path:
            self.emit('toast', {'message': '❌ Hiba: Ez a funkció csak Élő (Online) rendszeren működik!', 'type': 'error'})
            return
        opts = options or {}
        chosen = tc.run_order([c for c in tc.categories(self.sys_drive) if opts.get(c['key'], c['default'])])
        logging.info(f"[TEMPCLEAN] Takarítás kérve: {[c['key'] for c in chosen]}")
        if not chosen:
            self.emit('toast', {'message': '⚠️ Nincs kiválasztva egyetlen törlendő kategória sem!', 'type': 'warning'})
            return
        self._tempclean_restart = False
        self._safe_thread('tempclean', lambda: self._tempclean_worker(chosen))

    def _tempclean_worker(self, chosen):
        def say(msg, **kw):
            self.emit('task_progress', {'task': 'tempclean', 'log': msg, **kw})

        self.emit('task_start', {'task': 'tempclean', 'title': 'Rendszer karbantartás'})
        own = tc.own_runtime_files()
        free_before = self._disk_free()
        say('📏 Méretek felmérése...', indeterminate=True)
        sizes = tc.measure_categories(self.sys_drive)['sizes']
        total = {'freed': 0, 'removed': 0, 'failed': 0, 'expected': sum(
            (sizes.get(c['key']) or {}).get('bytes') or 0 for c in chosen if not c['special']), 'done': 0}
        warnings = []
        with file_privileges():
            for c in chosen:
                if self._check_cancel():
                    break
                name = c['label'].split(' ', 1)[1]
                try:
                    if c['key'] == 'recycle_bin':
                        self._tempclean_recycle_bin(say, total, warnings)
                    elif c['key'] == 'component_cleanup':
                        self._tempclean_components(say, warnings)
                    else:
                        self._tempclean_folders(c, name, say, total, warnings)
                except Exception as e:
                    logging.error(f"[TEMPCLEAN] {c['key']}: váratlan hiba: {e}", exc_info=True)
                    warnings.append(f'{name}: hiba')
                    say(f'  ❌ Hiba: {e}')
                total['done'] += 0 if c['special'] else (sizes.get(c['key']) or {}).get('bytes') or 0

        cancelled = self._check_cancel()
        free_after = self._disk_free()
        self._tempclean_restart = bool(tc.own_runtime_missing(own))
        self._tempclean_report(say, total, warnings, cancelled, free_before, free_after)
        try:
            self.emit('tempclean_sizes', tc.measure_categories(self.sys_drive))
        except Exception as e:
            logging.warning(f"[TEMPCLEAN] A takarítás utáni méret-felmérés hibára futott: {e}", exc_info=True)

    def _tempclean_folders(self, c, name, say, total, warnings):
        """Egy mappás kategória: szolgáltatás le, célok törlése, szolgáltatás vissza (mindig)."""
        say(f'🧹 {name}...', indeterminate=not total['expected'])
        base = total['done']

        def on_progress(freed, _removed):
            if total['expected']:
                pct = min(99, int((base + got['freed'] + freed) * 100 / total['expected']))
                self.emit('task_progress', {'task': 'tempclean', 'current': pct, 'total': 100, 'unit': 'percent',
                                            'status': f'{name} törlése'})
        got = {'freed': 0, 'removed': 0, 'failed': 0, 'unreadable': 0}
        found = False
        running = tc.stop_services(self._run, c['services'])
        if running is None:
            say(f'  ⚠️ A szolgáltatások ({", ".join(c["services"])}) állapota nem kérdezhető le: futás közben törlök, '
                'amit fognak, az kimarad.')
        try:
            for t in c['targets']:
                if self._check_cancel():
                    break
                if t['kind'] == 'tree':
                    r = tc.remove_tree(self._run, t['path'], self._check_cancel, on_progress)
                else:
                    r = tc.clean_target(t, self._check_cancel, on_progress)
                if r['refused']:
                    warnings.append(f'{name}: {t["path"]} kihagyva')
                    say(f'  ⚠️ Nem törlöm: {t["path"]} - {r["refused"]}.')
                    continue
                found = found or not r['missing']
                for k in got:
                    got[k] += r[k]
        finally:
            bad = tc.start_services(self._run, running) if running else []
            if bad:
                warnings.append(f'nem indult vissza: {", ".join(bad)}')
                say(f'  ⚠️ NEM indult vissza: {", ".join(bad)} - indítsd el kézzel (services.msc), vagy indítsd újra a gépet.')
        for k in ('freed', 'removed', 'failed'):
            total[k] += got[k]
        if got['removed']:
            say(f'  ✅ {got["removed"]} fájl törölve ({tc._fmt_bytes(got["freed"])}).')
        elif not got['failed'] and not got['unreadable']:
            say('  ℹ️ Üres volt.' if found else '  ℹ️ Ezen a gépen nincs ilyen.')
        if got['failed']:
            if c['key'] in BROWSER_KEYS:
                warnings.append(f'{name}: fut a böngésző')
                say(f'  ⚠️ {got["failed"]} fájl kimaradt, mert a böngésző fogja: zárd be, és futtasd újra.')
            elif c['key'] == 'windows_old':
                warnings.append('az előző Windows egy része megmaradt')
                say(f'  ⚠️ {got["failed"]} elem nem törölhető, a mappa egy része megmaradt.')
            else:
                say(f'  ℹ️ {got["failed"]} fájl kimaradt: épp használatban van, vagy a Windows nem engedi törölni.')
        if got['unreadable']:
            warnings.append(f'{name}: nem olvasható mappa')
            say(f'  ⚠️ {got["unreadable"]} mappa nem olvasható, a tartalma megmaradt.')

    def _tempclean_recycle_bin(self, say, total, warnings):
        say('🗑️ Lomtár ürítése...', indeterminate=True)
        r = tc.empty_recycle_bin()
        total['freed'] += r['freed']
        total['removed'] += r['items'] if r['state'] == 'ok' else 0
        if r['state'] == 'already':
            say('  ℹ️ Üres volt.')
        elif r['state'] == 'ok':
            say(f'  ✅ Kiürítve: {r["items"]} elem ({tc._fmt_bytes(r["freed"])}).')
        elif r['state'] == 'partial':
            warnings.append('a Lomtár nem ürült ki teljesen')
            say('  ⚠️ Az ürítés után sem üres: egy fájl valószínűleg használatban van.')
        else:
            warnings.append('a Lomtár nem ellenőrizhető')
            say('  ⚠️ A Windows nem mondja meg, hogy a Lomtár kiürült-e: nézd meg az asztalon.')

    def _tempclean_components(self, say, warnings):
        say('🧩 Régi frissítések maradékának törlése (DISM), 5-20 perc. A gép nem fagyott le; ezt a lépést a '
            'Leállítás gomb is kivárja...', indeterminate=True)
        ok, msg = tc.run_component_cleanup(self._run)
        if ok:
            say('  ✅ Kész' + (f': {msg}.' if msg else '.'))
        else:
            warnings.append('a régi frissítések törlése nem sikerült')
            say(f'  ⚠️ Nem sikerült: {msg}.')

    def _tempclean_report(self, say, total, warnings, cancelled, before, after):
        freed = tc._fmt_bytes(total['freed'])
        say('\n📊 ÖSSZEFOGLALÓ')
        say(f'✅ Törölve: {total["removed"]} fájl ({freed}).' if total['removed'] else 'ℹ️ Nem törlődött fájl.')
        disk = f'{tc._fmt_bytes(before)} → {tc._fmt_bytes(after)}' if None not in (before, after) else ''
        if disk:
            say(f'💽 Szabad hely a(z) {str(self.sys_drive)[:2]} meghajtón: {disk}')
        if total['failed']:
            say(f'ℹ️ Kimaradt: {total["failed"]} (épp használatban volt; ez normális).')
        for w in warnings:
            say(f'⚠️ {w[0].upper() + w[1:]}.')
        if self._tempclean_restart:
            say('🔄 Az ideiglenes fájlokkal a futó program saját fájljai is törlődtek, ezért a program újraindul, '
                'ha bezárod ezt az ablakot.')
        done = f'törölve: {freed}' if total['removed'] else 'nem volt mit törölni'
        if cancelled:
            status = f'❗ Megszakítva · eddig {done}'
        elif warnings:
            status = f'⚠️ Kész, de nem minden sikerült · {done}'
        else:
            status = f'✅ Kész · {done}' + (f' · szabad hely: {tc._fmt_bytes(after)}' if disk else '')
        logging.info(f"[TEMPCLEAN] {status} | {total}, szabad hely {before} -> {after}, "
                     f"figyelmeztetések: {warnings}, újraindítás kell: {self._tempclean_restart}")
        self.emit('task_complete', {'task': 'tempclean', 'status': status, 'restart': self._tempclean_restart})
