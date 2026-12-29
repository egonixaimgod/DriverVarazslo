"""DriverVarázsló GUI - Szervizprogramok telepítése: a programonkénti csomagokból
(app/toollib_core.py: GitHub vagy a bolt Drive-ja) kiválasztott programok mappájának bemásolása a Program Files (x86) alá + asztali parancsikon készítése.
A telepítések nyilvántartása a <app_data>/installed_tools.json fájlban él - erről tudja a
UI a "Telepítve" jelvényt, és erről tudja a start_stress_tool, hogy a telepített példányt
indítsa a temp-beli portable helyett."""

# === AUTO-IMPORTS ===
import os
import json
import shutil
import logging
import fnmatch
from time import monotonic, sleep
from app.common import _app_data_dir, _ps_quote, DownloadCancelled
from app.stress_defs import STRESS_TOOLS
from app import benchmark_core, dlprogress_core, logupload_core, toollib_core
# === /AUTO-IMPORTS ===

VENDOR_WAIT_SEC = 120    # ennyit várunk, hogy egy a háttérben futó gyártói eltávolító végezzen


def _copy_error_text(e):
    """A `shutil.Error` egy listát visz (minden fájl útja és oka): több száz fájlnál olvashatatlan."""
    items = e.args[0] if isinstance(e, shutil.Error) and e.args and isinstance(e.args[0], list) else None
    if not items:
        return str(e)
    first = items[0]
    return f"{len(items)} fájl nem másolható, az első: {os.path.basename(str(first[1]))} ({str(first[2])[:160]})"


def _copy_replacing(src, dst):
    """`shutil.copy2`, de ha a cél (pl. egy sérült régi fájl, 2026-12-21) nem írható felül,
    előbb töröljük, és újra próbáljuk. Ha a törlés sem megy, a kivétel megy tovább."""
    try:
        return shutil.copy2(src, dst)
    except OSError as e:
        if not os.path.exists(dst):
            raise
        logging.warning(f"[TOOLSINSTALL] A régi fájl nem írható felül ({dst}: {e}) - törlés, majd újra másolás.")
        os.remove(dst)
        return shutil.copy2(src, dst)


class GuiToolsInstallMixin:
    """Szervizprogramok telepítése (Program Files + asztali parancsikon). A DriverToolApi része (összerakás: app/gui/api.py)."""

    def _tools_install_root(self):
        """A telepítési gyökér: Program Files (x86) - kifejezett felhasználói kérés.
        64 bites Windowson mindig létezik; ha mégsem (elméleti eset), a sima Program
        Files-ra esünk vissza."""
        return (os.environ.get('ProgramFiles(x86)')
                or os.environ.get('ProgramFiles')
                or r'C:\Program Files (x86)')

    def _tool_install_record_path(self):
        return os.path.join(_app_data_dir(), 'installed_tools.json')

    def _load_tool_install_records(self):
        try:
            path = self._tool_install_record_path()
            if os.path.exists(path):
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception as e:
            logging.warning(f"[TOOLSINSTALL] installed_tools.json olvasási hiba (üresként kezelve): {e}")
        return {}

    def _save_tool_install_records(self, records):
        path = self._tool_install_record_path()
        try:
            with open(path + '.tmp', 'w', encoding='utf-8') as f:
                json.dump(records, f, ensure_ascii=False, indent=2)
            os.replace(path + '.tmp', path)
        except Exception as e:
            logging.warning(f"[TOOLSINSTALL] installed_tools.json írási hiba: {e}")

    def _tools_scan_roots(self):
        """A Program Files (x86) ÉS a sima Program Files: egy kézzel vagy a gyártó
        telepítőjével feltett program bármelyikben lehet."""
        roots = []
        for r in (self._tools_install_root(), os.environ.get('ProgramFiles')):
            if r and os.path.isdir(r) and os.path.normcase(r) not in [os.path.normcase(x) for x in roots]:
                roots.append(r)
        return roots

    def _scan_installed_tools(self, keys):
        """{kulcs: (exe, mappa)} a nyilvántartás ÉS a lemez alapján. A nyilvántartás
        hiányozhat (törölt C:\\DriverVarazslo, kézi másolás), ezért a Program Files
        gyökerek alatt a mappában lévő exe is számít: <gyökér>\\X\\exe vagy
        <gyökér>\\X\\Y\\exe (mélyebbre nem megyünk, a teljes Program Files bejárása
        lassú). A felismert mappa a nyilvántartásnál a telepítéskori célmappa, egyébként
        az exe saját mappája (így pl. CPUID\\CPU-Z törlése nem viszi a CPUID többi
        programját)."""
        records = self._load_tool_install_records()
        out = {}
        for key in keys:
            rec = records.get(key)
            if rec and rec.get('exe') and os.path.exists(rec['exe']):
                out[key] = (rec['exe'], rec.get('dir') or os.path.dirname(rec['exe']))
        missing = [k for k in keys if k not in out]
        if not missing:
            return out
        best = {}  # kulcs -> (minta-prioritás, exe)
        for root in self._tools_scan_roots():
            try:
                level1 = [e.path for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
            except OSError as e:
                logging.warning(f"[TOOLSINSTALL] {root} nem olvasható: {e}")
                continue
            for d1 in level1:
                try:
                    entries = list(os.scandir(d1))
                except OSError:
                    continue  # pl. WindowsApps: hozzáférés megtagadva - nem a mi programunk
                dirs = [d1] + [e.path for e in entries if e.is_dir(follow_symlinks=False)]
                for d in dirs:
                    try:
                        files = entries if d == d1 else list(os.scandir(d))
                    except OSError:
                        continue
                    for f in files:
                        fl = f.name.lower()
                        if not fl.endswith('.exe'):
                            continue
                        for key in missing:
                            for idx, pattern in enumerate(STRESS_TOOLS[key][1]):
                                if fnmatch.fnmatchcase(fl, pattern) and (key not in best or idx < best[key][0]):
                                    best[key] = (idx, f.path)
        for key, (_, exe) in best.items():
            out[key] = (exe, os.path.dirname(exe))
            logging.info(f"[TOOLSINSTALL] {STRESS_TOOLS[key][0]}: nyilvántartás nélkül, a lemezen felismerve: {exe}")
        return out

    def _find_installed_tool_exe(self, key):
        """A telepített program exe-je (nyilvántartás vagy a Program Files alatti mappa),
        különben None, és a hívó visszaesik a portable útra."""
        hit = self._scan_installed_tools([key]).get(key)
        return hit[0] if hit else None

    def get_service_tools_status(self):
        """Szinkron UI-hívás minden STRESS_TOOLS-beli programra, a program-kártyák állapotsorához:
        {kulcs: {'installed': bool, 'path': mappa, 'cached': le van-e töltve, 'mb': a csomag mérete}}."""
        found, root = self._scan_installed_tools(list(STRESS_TOOLS)), toollib_core.cache_root()
        out = {}
        for key in STRESS_TOOLS:
            pkg = toollib_core.package_for(key)
            out[key] = {'installed': key in found, 'path': found[key][1] if key in found else None,
                        'cached': bool(pkg) and toollib_core.package_ready(root, pkg), 'mb': toollib_core.PACKAGE_MB.get(pkg, 0)}
        return out

    def get_tool_removal_plan(self, keys):
        """Mi történik a kijelöltekkel törléskor - a megerősítő ablak ezt írja ki (GUI és CLI):
        [{key, name, path, kind}], ahol kind: 'own' (a mi másolatunk), 'vendor' (gyártói telepítés, a saját
        eltávolítója indul), 'foreign' (a Program Files alatt találtuk, nem mi tettük fel: a TELJES mappája
        törlődik), 'none' (nincs telepítve)."""
        keys = [k for k in (keys or []) if k in STRESS_TOOLS]
        found, records, plan = self._scan_installed_tools(keys), self._load_tool_install_records(), []
        for key in keys:
            exe, folder = found.get(key) or ('', '')
            if not exe:
                kind = 'none'
            elif self._tool_vendor_uninstaller(folder):
                kind = 'vendor'
            else:
                rec_exe = (records.get(key) or {}).get('exe') or ''
                ours = os.path.normcase(rec_exe) == os.path.normcase(exe) or self._our_install_dir(key, exe)
                kind = 'own' if ours else 'foreign'
            plan.append({'key': key, 'name': STRESS_TOOLS[key][0], 'path': folder, 'kind': kind})
        logging.info(f"[TOOLSINSTALL] Törlési terv: {[(p['key'], p['kind'], p['path']) for p in plan]}")
        return plan

    def describe_tool_removal(self, keys):
        """A törlés megerősítő ablakának szövege (GUI és CLI): {'count': ennyi van fent, 'text': ..., 'items': terv}."""
        plan = self.get_tool_removal_plan(keys)
        parts = []
        for kind, head in (('own', '🗑️ A programmal telepítve: a mappa és az asztali parancsikon törlődik'),
                           ('vendor', '🏭 A gyártó telepítőjével került fel: a saját eltávolítója indul el'),
                           ('foreign', '⚠️ Nem ez a program tette fel: a TELJES mappa törlődik, mindennel, ami benne van'),
                           ('none', 'ℹ️ Nincs telepítve, kimarad')):
            rows = [p for p in plan if p['kind'] == kind]
            if rows:
                parts.append(head + ':\n' + '\n'.join(f"• {p['name']}" + (f" ({p['path']})" if p['path'] else '') for p in rows))
        return {'count': sum(p['kind'] != 'none' for p in plan), 'text': '\n\n'.join(parts), 'items': plan}

    def _toollib_drive_keys(self, keys, launch):
        """A kijelöltek közül a még le nem töltött Drive-os (licences) programok kulcsai.
        `launch=True` (egyenkénti indítás): a telepített program nem töltődik le - kivéve, ha
        sérült (2026-12-21: azt újratelepítjük, ill. a letöltött példány indul helyette).
        A letöltött csomag is csak akkor számít meglévőnek, ha ép (`package_intact`)."""
        root = toollib_core.cache_root()
        keys = [k for k in (keys or []) if k in STRESS_TOOLS]
        drive = [k for k in keys
                 if toollib_core.package_for(k)
                 and toollib_core.package_source(toollib_core.package_for(k)) == toollib_core.SOURCE_DRIVE]
        installed = self._scan_installed_tools(drive) if (launch and drive) else {}
        return [k for k in drive
                if not (k in installed and not self._installed_tool_problem(k, installed[k][0])[0])
                and not toollib_core.package_intact(root, toollib_core.package_for(k))[0]]

    def _toollib_check_password(self, password, key):
        """A jelszó próbája a Drive-nál egy kért csomagon. Visszatérés: (jó-e, hiba)."""
        url = benchmark_core.resolve_endpoint()
        fid, err = toollib_core.drive_file_id(
            lambda payload: logupload_core._post(self._run, url, payload), password, toollib_core.package_for(key))
        return bool(fid), err

    def toollib_password_needed(self, keys, launch=False):
        """Szinkron UI-hívás: a kijelölt programok közül melyekhez kell MOST jelszó (a
        megjelenített nevük). Csak akkor kérjük (explicit user decision, 2026-10-30), ha
        van köztük még le nem töltött Drive-os (licences) program, és nincs JÓ megjegyzett
        jelszó. A megjegyzett jelszót a Drive-nál ellenőrizzük: ha azóta megváltozott
        (Build 400, a felhasználó gépén: "hibás jelszó", és sehol nem lehetett újat
        beírni), elfelejtjük, és újra kérdezünk."""
        need = self._toollib_drive_keys(keys, launch)
        if need:
            saved = toollib_core.load_password()
            if saved:
                ok, err = self._toollib_check_password(saved, need[0])
                if ok:
                    need = []
                elif 'jelsz' in (err or '').lower():
                    logging.warning("[TOOLLIB] A megjegyzett Drive-jelszót a szerver elutasította "
                                    "(megváltozott?) - elfelejtjük, újra kérdezünk.")
                    toollib_core.forget_password()
                else:
                    # Nem a jelszóval van baj (nincs net, szerver-hiba): a letöltés majd
                    # kiírja az okát; egy új jelszó bekérése itt semmit nem oldana meg.
                    logging.warning(f"[TOOLLIB] A megjegyzett jelszó nem ellenőrizhető: {err}")
                    need = []
        out = [STRESS_TOOLS[k][0] for k in need]
        logging.info(f"[TOOLLIB] Jelszó kell ezekhez: {out or 'egyikhez sem'}")
        return out

    def toollib_verify_password(self, password, keys, launch=False):
        """Szinkron UI-hívás: a beírt jelszó ellenőrzése a Drive-nál, MIELŐTT bármi
        elindul. Jó jelszót azonnal megjegyzünk. Visszatérés: {'ok': bool, 'error': str}."""
        need = self._toollib_drive_keys(keys, launch)
        if not need:
            return {'ok': True, 'error': ''}
        ok, err = self._toollib_check_password(password, need[0])
        if ok:
            toollib_core.save_password(password)
        else:
            logging.warning(f"[TOOLLIB] A beírt jelszót a szerver nem fogadta el: {err}")
        return {'ok': ok, 'error': err or ''}

    def get_toollib_password_saved(self):
        """Szinkron UI-hívás: van-e megjegyzett Drive-jelszó ezen a gépen (a Windows
        Hitelesítőadat-kezelőjében; app/toollib_core.py)."""
        return bool(toollib_core.load_password())

    def forget_toollib_password(self):
        """A megjegyzett Drive-jelszó törlése. True, ha már nincs elmentve."""
        return toollib_core.forget_password()

    def uninstall_service_tools(self, keys):
        """A kiválasztott programok eltávolítása: a mappájuk törlése a Program Files
        alól, az asztali parancsikonjuk törlése, a nyilvántartás frissítése. A verdikt a
        visszaolvasás (az exe eltűnt-e); egy futó program zárolt fájljai miatt a törlés
        félbe is maradhat - azt kiírjuk."""
        logging.info(f"[API] uninstall_service_tools({keys})")
        keys = [k for k in (keys or []) if k in STRESS_TOOLS]
        if not keys:
            self.emit('toast', {'message': '⚠️ Nincs kiválasztott program a törléshez!', 'type': 'warning'})
            return

        def worker():
            try:
                self.emit('task_start', {'task': 'toolsinstall', 'title': 'Szervizprogramok Törlése'})
                found = self._scan_installed_tools(keys)
                records = self._load_tool_install_records()
                ok_count, fail_count, skip_count = self._uninstall_tools_sync(keys, found, records)
                left = [STRESS_TOOLS[k][0] for k in keys[ok_count + fail_count + skip_count:]]
                if left:
                    self.emit('task_complete', {'task': 'toolsinstall', 'status': f'🛑 Megszakítva: {ok_count} program törölve'
                                                + (f', {fail_count} nem sikerült' if fail_count else '') + f'. Nem nyúltam hozzá: {", ".join(left)}.'})
                elif ok_count == 0 and fail_count == 0:
                    self.emit('task_complete', {'task': 'toolsinstall', 'status': 'ℹ️ Egyik kijelölt program sem volt telepítve.'})
                elif fail_count == 0:
                    self.emit('task_complete', {'task': 'toolsinstall', 'status': f'✅ {ok_count} program törölve' + (f', {skip_count} nem volt telepítve.' if skip_count else '.')})
                else:
                    self.emit('task_complete', {'task': 'toolsinstall', 'status': f'⚠️ {ok_count} program törölve, {fail_count} törlése nem sikerült (fut még? részletek a fenti naplóban).'})
            except Exception as e:
                logging.error(f"[TOOLSINSTALL] uninstall_service_tools hiba: {e}", exc_info=True)
                self.emit('task_error', {'task': 'toolsinstall', 'error': f'Hiba: {str(e)}'})

        self._safe_thread('toolsinstall', worker)

    def _tool_vendor_uninstaller(self, folder):
        """Ha a mappát egy GYÁRTÓI telepítő tette fel (egy Windows-eltávolító bejegyzés erre a
        mappára mutat): (programnév, eltávolító-parancs, a csendes alak előnyben), különben None
        - akkor a mi Program Files-másolatunk. 2026-12-05: a gyártói TeamViewer mappáját a gomb
        egyszerűen kivágta; a futó szolgáltatás bent maradt, az eltávolítója viszont törlődött."""
        from app import drvowner_core
        want = os.path.normcase(os.path.abspath(folder)).rstrip('\\')
        for e in drvowner_core._read_uninstall_entries():
            cmd = e.get('quiet') or e.get('uninstall')
            if not cmd:
                continue
            for c in (e.get('location'), os.path.dirname(drvowner_core._exe_of(e.get('uninstall') or ''))):
                if c and os.path.normcase(os.path.abspath(c)).rstrip('\\') == want:
                    return e.get('name'), cmd
        return None

    def _stop_processes_in(self, folder):
        """A mappából futó folyamatok leállítása a törlés előtt (zárolt fájl nélkül töröl).

        2026-12-05, SAJÁT HIBA: az első változat a mappát idézőjel nélkül tette a PowerShell-
        szűrőbe, a szűrő üres lett, és emelt jogon a gép MINDEN folyamatát leállította (a gép
        újraindult). Most a szűrés itt, Pythonban megy, csak egy Program Files ALATTI
        programmappára, és csak a pontosan onnan futó folyamatokat állítjuk le, PID szerint."""
        prefix = os.path.normcase(os.path.abspath(folder)).rstrip('\\') + '\\'
        roots = [os.path.normcase(os.path.abspath(r)).rstrip('\\') + '\\' for r in self._tools_scan_roots()]
        if not any(prefix.startswith(r) and len(prefix) > len(r) for r in roots):
            logging.error(f"[TOOLSINSTALL] Folyamat-leállítás megtagadva: {folder} nem egy Program Files alatti programmappa.")
            return []
        hits = self._processes_in(folder)
        for pid, name in hits:
            logging.warning(f"[TOOLSINSTALL] Leállítás a törlés előtt: {name} (PID {pid}, {folder})")
            self._run(['taskkill', '/F', '/PID', pid], ok_codes=(0, 128))
        return [name for _, name in hits]

    def _processes_in(self, folder):
        """[(pid, név)]: a mappából MOST futó folyamatok."""
        prefix = os.path.normcase(os.path.abspath(folder)).rstrip('\\') + '\\'
        res = self._run(['powershell', '-NoProfile', '-Command',
                         'Get-Process | Where-Object { $_.Path } | ForEach-Object { "$($_.Id)|$($_.Path)" }'],
                        timeout=60)
        hits = []
        for ln in (getattr(res, 'stdout', '') or '').splitlines():
            pid, _, path = ln.strip().partition('|')
            if pid.isdigit() and path and os.path.normcase(path).startswith(prefix):
                hits.append((pid, os.path.basename(path)))
        return hits

    def _wait_vendor_uninstall(self, exe, display_name):
        """Sok eltávolító (NSIS, RustDesk) egy másolatában dolgozik tovább, és azonnal visszatér: a mappa csak
        másodpercekkel később tűnik el. True, ha a program eltűnt."""
        start, said = monotonic(), False
        while os.path.exists(exe):
            if self._check_cancel() or monotonic() - start >= VENDOR_WAIT_SEC:
                logging.warning(f"[TOOLSINSTALL] {display_name}: {monotonic() - start:.0f} mp után is fent van ({exe}).")
                return False
            if not said and monotonic() - start >= 3:
                said = True
                self.emit('task_progress', {'task': 'toolsinstall', 'log': f'⏳ {display_name}: az eltávolító még dolgozik, várok rá (legfeljebb {VENDOR_WAIT_SEC // 60} percet)...'})
            sleep(1)
        logging.info(f"[TOOLSINSTALL] {display_name}: eltűnt ({monotonic() - start:.0f} mp).")
        return True

    def _remove_tool_shortcuts(self, key, records):
        """A program asztali parancsikonjainak törlése. Visszatérés: a hibák."""
        desktop = os.path.join(os.environ.get('PUBLIC', r'C:\Users\Public'), 'Desktop')
        errors = []
        for lnk in {(records.get(key) or {}).get('lnk'), os.path.join(desktop, f"{STRESS_TOOLS[key][0]}.lnk")}:
            if lnk and os.path.exists(lnk):
                logging.info(f"[TOOLSINSTALL] {STRESS_TOOLS[key][0]}: parancsikon törlése: {lnk}")
                try:
                    os.remove(lnk)
                except OSError as e:
                    errors.append(f"{lnk}: {e}")
        return errors

    def _uninstall_tools_sync(self, keys, found, records):
        """A törlés magja (a worker és a teszt hívja). Visszaad: (ok, hiba, kihagyott); megszakításkor az
        összegük kisebb a kértnél (a `keys` végéhez nem nyúltunk)."""
        roots = [os.path.normcase(os.path.abspath(r)) for r in self._tools_scan_roots()]
        ok_count = fail_count = skip_count = 0
        for n, key in enumerate(keys):
            if n and self._check_cancel():
                break
            display_name = STRESS_TOOLS[key][0]
            hit = found.get(key)
            if not hit:
                skip_count += 1
                self.emit('task_progress', {'task': 'toolsinstall', 'log': f'ℹ️ {display_name}: nincs telepítve, kihagyva.'})
                continue
            exe, folder = hit
            folder_n = os.path.normcase(os.path.abspath(folder))
            # Csak a Program Files gyökerek ALATTI mappát töröljük, magát a gyökeret soha.
            if folder_n in roots or not any(folder_n.startswith(r + os.sep) for r in roots):
                fail_count += 1
                logging.error(f"[TOOLSINSTALL] {display_name}: a mappa nem a Program Files alatt van, nem töröljük: {folder}")
                self.emit('task_progress', {'task': 'toolsinstall', 'log': f'❌ {display_name}: a mappa ({folder}) nem a Program Files alatt van, nem töröltem.'})
                continue
            vendor = self._tool_vendor_uninstaller(folder)
            if vendor:
                # Gyártói telepítés: a SAJÁT eltávolítója viszi le (szolgáltatással, bejegyzéssel együtt).
                name, cmd = vendor
                logging.warning(f"[TOOLSINSTALL] {display_name}: gyártói telepítés ({name}) - a saját eltávolítója indul: {cmd}")
                self.emit('task_progress', {'task': 'toolsinstall', 'log': f'🗑️ {display_name}: a gyártó telepítőjével került fel - a saját eltávolítója indul (ha ablakot nyit, kövesd)...'})
                res = self._run(cmd, timeout=1800, ok_codes=(0, 1641, 3010))
                # Hibakódnál (pl. a technikus az eltávolító ablakában Mégsét nyomott) nincs mire várni.
                if os.path.exists(exe) and not (getattr(res, 'returncode', None) == 0 and self._wait_vendor_uninstall(exe, display_name)):
                    fail_count += 1
                    self.emit('task_progress', {'task': 'toolsinstall', 'log': f'❌ {display_name}: a saját eltávolítója után is fent van (megszakítottad, vagy újraindítás kell).'})
                    continue
                lnk_errors = self._remove_tool_shortcuts(key, records)
                if lnk_errors:
                    self.emit('task_progress', {'task': 'toolsinstall', 'log': f'⚠️ {display_name}: az asztali parancsikon nem törölhető ({lnk_errors[0]}).'})
                records.pop(key, None)
                self._save_tool_install_records(records)
                ok_count += 1
                self.emit('task_progress', {'task': 'toolsinstall', 'log': f'✅ {display_name} eltávolítva (a saját eltávolítójával).'})
                continue
            logging.info(f"[TOOLSINSTALL] {display_name}: törlés: {folder}")
            self.emit('task_progress', {'task': 'toolsinstall', 'log': f'🗑️ {display_name}: {folder} törlése...'})
            stopped = self._stop_processes_in(folder)
            if stopped:
                self.emit('task_progress', {'task': 'toolsinstall', 'log': f'   ⏹️ futott, leállítva: {", ".join(stopped)}'})
            errors = []
            shutil.rmtree(folder, onerror=lambda fn, p, ei: errors.append(f"{p}: {ei[1]}"))
            errors += self._remove_tool_shortcuts(key, records)
            # VERDIKT: a visszaolvasás - ami bent maradt, az NEM „törölve” (4. elv).
            if os.path.exists(exe) or os.path.exists(folder):
                fail_count += 1
                logging.error(f"[TOOLSINSTALL] {display_name}: a törlés után is maradt ({folder}); hibák: {errors[:5]}")
                self.emit('task_progress', {'task': 'toolsinstall', 'log': f'❌ {display_name}: nem sikerült teljesen törölni, {len(errors)} fájl bent maradt ({errors[0] if errors else folder}).'})
                continue
            records.pop(key, None)
            self._save_tool_install_records(records)
            ok_count += 1
            self.emit('task_progress', {'task': 'toolsinstall', 'log': f'✅ {display_name} törölve (mappa + parancsikon).'})
        return ok_count, fail_count, skip_count

    def _tool_source_root(self, stress_dir, exe_path):
        """A programhoz tartozó, TELJES egészében átmásolandó forrásmappa a kicsomagolt
        csomagon belül. A ZIP-ben minden program a saját legfelső szintű mappájában él
        (CPU-Z, FurMark, ...), de a ZIP egy 'stresstools' gyökérmappát is tartalmazhat
        (a jelenlegi kiadás így épül) - azt átugorjuk. Ha az exe váratlanul közvetlenül
        a gyökérben lenne, None-t adunk vissza (a hívó ilyenkor csak magát az exe-t
        másolja egy saját nevű mappába, nehogy a TELJES csomagot telepítse)."""
        rel_parts = os.path.relpath(exe_path, stress_dir).split(os.sep)
        dir_parts = rel_parts[:-1]
        base = stress_dir
        if dir_parts and dir_parts[0].lower() == 'stresstools':
            base = os.path.join(base, dir_parts[0])
            dir_parts = dir_parts[1:]
        if not dir_parts:
            return None
        return os.path.join(base, dir_parts[0])

    def _create_desktop_shortcut(self, lnk_name, target_exe):
        """Parancsikon a KÖZÖS (Public) Asztalra - admin jogon futunk, és így minden
        felhasználói fióknál megjelenik. A .lnk-t a WScript.Shell COM objektummal
        készítjük PowerShellből (Pythonból nincs beépített .lnk-írás)."""
        desktop = os.path.join(os.environ.get('PUBLIC', r'C:\Users\Public'), 'Desktop')
        os.makedirs(desktop, exist_ok=True)
        lnk_path = os.path.join(desktop, f"{lnk_name}.lnk")
        ps_cmd = (
            "$ws = New-Object -ComObject WScript.Shell; "
            f"$lnk = $ws.CreateShortcut('{_ps_quote(lnk_path)}'); "
            f"$lnk.TargetPath = '{_ps_quote(target_exe)}'; "
            f"$lnk.WorkingDirectory = '{_ps_quote(os.path.dirname(target_exe))}'; "
            f"$lnk.IconLocation = '{_ps_quote(target_exe)},0'; "
            "$lnk.Save()"
        )
        res = self._run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', ps_cmd])
        if res is None or res.returncode != 0 or not os.path.exists(lnk_path):
            raise Exception("a parancsikon létrehozása nem sikerült")
        return lnk_path

    def _install_one_tool(self, key, password='', dl_progress=None, report=None, cancelled=None):
        """Egy program telepítése: ép csomag (a letöltő ellenőrzi, a sérültet újra letölti), a
        program mappájának másolása a Program Files (x86) alá, VISSZAOLVASÁS, parancsikon,
        nyilvántartás. Visszatér (célmappa, exe); hibánál kivétel. Újratelepítésnél a fájlokat
        felülírjuk, de idegen fájlt nem törlünk (copytree dirs_exist_ok).

        2026-12-21 (terep: Z690, Build 463): a sérült csomagot másolta be, és "✅ telepítve"-t
        írt. Most a ✅ csak a bemásolt példány ellenőrzése után jár (a csomag ellenőrző listája
        a programmal együtt átmegy, `toollib_core.check_dir`)."""
        display_name = STRESS_TOOLS[key][0]
        report = report or (lambda msg: None)
        report(f'🌐 {display_name}: csomag előkészítése...')
        stress_dir = self._download_stresstools(progress=dl_progress, keys=[key], password=password, cancelled=cancelled)
        if cancelled and cancelled():
            raise DownloadCancelled('megszakítva')
        if not stress_dir:
            raise Exception(f"a letöltés nem sikerült - {self._toollib_last_error}")
        src_exe = self._find_stress_tool_exes(stress_dir, [key]).get(key)
        if not src_exe or not os.path.exists(src_exe):
            raise Exception("nem található a csomagban")

        report(f'📂 {display_name}: másolás a Program Files (x86) alá...')
        install_root = self._tools_install_root()
        src_root = self._tool_source_root(stress_dir, src_exe)
        if src_root:
            dest_dir = os.path.join(install_root, os.path.basename(src_root))
            logging.info(f"[TOOLSINSTALL] {display_name}: másolás {src_root} -> {dest_dir}")
            running = self._processes_in(dest_dir) if os.path.isdir(dest_dir) else []
            if running:
                raise Exception(f"a telepített példánya épp fut ({', '.join(sorted({n for _, n in running}))}) - zárd be, és próbáld újra")
            try:
                shutil.copytree(src_root, dest_dir, dirs_exist_ok=True, copy_function=_copy_replacing)
            except shutil.Error as e:
                logging.error(f"[TOOLSINSTALL] {display_name}: másolási hibák: {str(e)[:2000]}")
                raise Exception(_copy_error_text(e)) from e
            dest_exe = os.path.join(dest_dir, os.path.relpath(src_exe, src_root))
        else:
            # Az exe közvetlenül a csomag gyökerében volt (nem várt eset) -
            # csak magát a fájlt másoljuk egy saját nevű mappába.
            dest_dir = os.path.join(install_root, display_name)
            os.makedirs(dest_dir, exist_ok=True)
            dest_exe = os.path.join(dest_dir, os.path.basename(src_exe))
            logging.info(f"[TOOLSINSTALL] {display_name}: másolás {src_exe} -> {dest_exe}")
            _copy_replacing(src_exe, dest_exe)

        if not os.path.exists(dest_exe):
            raise Exception(f"a másolás után nem található az exe: {dest_exe}")
        problems = toollib_core.check_dir(dest_dir) if src_root else None
        if problems is None:
            err = toollib_core.file_unreadable(dest_exe)
            problems = [err] if err else []
        if problems:
            raise Exception(f"a bemásolt példány hibás ({toollib_core.summarize(problems)}) - a lemez hibás "
                            f"lehet (chkdsk C: /f), vagy a vírusirtó vette ki/zárolta a fájlt")
        logging.info(f"[TOOLSINSTALL] {display_name}: a bemásolt példány visszaolvasva, ép.")

        if key == 'hwinfo':
            # Az automatizált stress-teszt futás SensorsOnly INI-je ne
            # kerüljön be a telepített példányba - telepítve a felhasználó
            # maga választ módot induláskor.
            try:
                ini_path = os.path.join(os.path.dirname(dest_exe), "HWiNFO64.INI")
                if os.path.exists(ini_path):
                    with open(ini_path, 'r') as f:
                        content = f.read()
                    if content == "[Settings]\nSensorsOnly=1\nCheckForUpdate=0\n":
                        os.remove(ini_path)
            except Exception as e:
                logging.debug(f"[TOOLSINSTALL] HWiNFO64.INI takarítása kihagyva: {e}")

        report(f'🔗 {display_name}: asztali parancsikon készítése...')
        lnk_path = self._create_desktop_shortcut(display_name, dest_exe)
        records = self._load_tool_install_records()
        records[key] = {'dir': dest_dir, 'exe': dest_exe, 'lnk': lnk_path}
        self._save_tool_install_records(records)
        return dest_dir, dest_exe

    def _our_install_dir(self, key, exe):
        """A telepített példány mappája, ha a MI másolatunk (a csomag jelzője vagy ellenőrző
        listája ott van: a telepítés a csomag teljes mappáját másolja), különben None (gyártói
        telepítés vagy kézi másolat - ahhoz nem nyúlunk)."""
        rec = self._load_tool_install_records().get(key) or {}
        cands = [rec.get('dir'), os.path.dirname(exe), os.path.dirname(os.path.dirname(exe))]
        for d in cands:
            if d and (os.path.exists(os.path.join(d, toollib_core.MANIFEST_NAME))
                      or os.path.exists(os.path.join(d, toollib_core.MARKER_NAME))):
                return d
        return None

    def _installed_tool_problem(self, key, exe):
        """A telepített példány ellenőrzése: (hiba vagy '', a mi mappánk vagy None). Ellenőrző
        listával minden fájl összevetve; nélküle (régebbi build másolata, gyártói telepítés)
        csak az, hogy az exe végig olvasható-e."""
        ours = self._our_install_dir(key, exe)
        problems = toollib_core.check_dir(ours) if ours else None
        if problems is None:
            err = toollib_core.file_unreadable(exe)
            problems = [err] if err else []
        return toollib_core.summarize(problems), ours

    def _checked_installed_exe(self, key, exe, password=''):
        """Indítás előtt (2026-12-21, explicit user decision: *„inditas vagy letoltes gombra
        ellenorizze … es ha serult telepitse ujra … automatikusan”*): ép példány -> az exe.
        Sérült SAJÁT másolat -> magától újratelepítjük (ellenőrzött csomagból) és az új exét
        adjuk vissza; hibánál kivétel. Sérült gyártói telepítés -> None: a hívó a letöltött
        (portable) példányt indítja, a gyártói telepítéshez nem nyúlunk."""
        display_name = STRESS_TOOLS[key][0]
        problem, ours = self._installed_tool_problem(key, exe)
        if not problem:
            return exe
        if not ours:
            logging.warning(f"[TOOLSINSTALL] {display_name}: a (nem általunk) telepített példány sérült: "
                            f"{problem} - nem nyúlunk hozzá, a letöltött példány indul.")
            self.emit('toast', {'message': f'⚠️ {display_name}: a gépre telepített példány sérült, helyette a '
                                           f'letöltött indul (a telepítettet töröld és tedd fel újra).',
                                'type': 'warning'})
            return None
        logging.warning(f"[TOOLSINSTALL] {display_name}: a telepített példány SÉRÜLT ({problem}) - "
                        f"automatikus újratelepítés: {ours}")
        self.emit('toast', {'message': f'🔧 {display_name}: a telepített példány sérült, újratelepítem...',
                            'type': 'warning'})
        letoltes = dlprogress_core.card(self.emit, display_name)
        try:
            _, new_exe = self._install_one_tool(key, password, dl_progress=letoltes)
        finally:
            letoltes.close()
        logging.info(f"[TOOLSINSTALL] {display_name}: újratelepítve, ép: {new_exe}")
        return new_exe

    def install_service_tools(self, keys, password=''):
        """A kiválasztott programok telepítése (`_install_one_tool` programonként): ép csomag
        (a sérült/ellenőrizhetetlen csomagot a letöltő magától újra letölti; a Drive-on
        lévőkhöz `password` kell), másolás a Program Files (x86) alá, visszaolvasás, asztali
        parancsikon, nyilvántartás-frissítés."""
        logging.info(f"[API] install_service_tools({keys})")
        keys = [k for k in (keys or []) if k in STRESS_TOOLS]
        if not keys:
            self.emit('toast', {'message': '⚠️ Nincs kiválasztott program a telepítéshez!', 'type': 'warning'})
            return

        def worker():
            try:
                self.emit('task_start', {'task': 'toolsinstall', 'title': 'Szervizprogramok Telepítése'})
                self.emit('task_progress', {'task': 'toolsinstall', 'log': '🌐 Programok előkészítése (letöltés, ha nincs meg ép példány)...', 'indeterminate': True})

                dl_progress = self._task_dl_progress('toolsinstall')   # közös a stresszel/RAM TEST-tel
                report = lambda msg: self.emit('task_progress', {'task': 'toolsinstall', 'log': msg})
                ok_count = 0
                fail_count = 0

                left = []
                for n, key in enumerate(keys):
                    display_name, _ = STRESS_TOOLS[key]
                    if self._check_cancel():
                        left = [STRESS_TOOLS[k][0] for k in keys[n:]]
                        break
                    try:
                        # Programonként: egy elbukott (pl. jelszó nélküli Drive-os) letöltés
                        # nem viheti el a többi program telepítését.
                        dest_dir, _ = self._install_one_tool(key, password, dl_progress, report, self._check_cancel)
                        ok_count += 1
                        self.emit('task_progress', {'task': 'toolsinstall', 'log': f'✅ {display_name} telepítve: {dest_dir}'})
                    except DownloadCancelled:
                        left = [STRESS_TOOLS[k][0] for k in keys[n:]]
                        break
                    except Exception as tool_err:
                        fail_count += 1
                        logging.error(f"[TOOLSINSTALL] {display_name} telepítési hiba: {tool_err}")
                        self.emit('task_progress', {'task': 'toolsinstall', 'log': f'❌ {display_name}: telepítési hiba - {tool_err}'})

                if left:
                    logging.info(f"[TOOLSINSTALL] Megszakítva: {ok_count} kész, {fail_count} hibás, kimaradt: {left}")
                    self.emit('task_complete', {'task': 'toolsinstall', 'status': f'🛑 Megszakítva: {ok_count} program telepítve'
                                                + (f', {fail_count} sikertelen' if fail_count else '') + f'. Kimaradt: {", ".join(left)}.'})
                elif fail_count == 0:
                    self.emit('task_complete', {'task': 'toolsinstall', 'status': f'✅ {ok_count} program telepítve, a parancsikonok kint vannak az Asztalon.'})
                elif ok_count > 0:
                    self.emit('task_complete', {'task': 'toolsinstall', 'status': f'⚠️ {ok_count} program telepítve, {fail_count} sikertelen (részletek a fenti naplóban).'})
                else:
                    self.emit('task_complete', {'task': 'toolsinstall', 'status': '❌ Egyetlen program telepítése sem sikerült.'})
            except Exception as e:
                logging.error(f"[TOOLSINSTALL] install_service_tools hiba: {e}", exc_info=True)
                self.emit('task_error', {'task': 'toolsinstall', 'error': f'Hiba: {str(e)}'})

        self._safe_thread('toolsinstall', worker)
