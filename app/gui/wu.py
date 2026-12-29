"""DriverVarázsló GUI - Windows Update (Operációs rendszer nézet): driver-push tiltás/
engedélyezés, szüneteltetés (1 hét / N nap / 10 év), feloldás, szolgáltatás-javítás.
A közös logika: app/wusettings_core.py.

2026-11-03 (explicit user decision): MINDEN gomb ugyanazon a folyamaton megy át
(`_wu_action`): a kért beállítás beírása + visszaolvasása -> a közös WU-javítás
(szolgáltatások le, beragadt szemét kiürítése, szolgáltatások vissza; keresést SOHA nem
indít) -> verdikt a visszaolvasott beállításból (ezt használja a WU és a Beállítások oldal).
Ha a program SAJÁT művelete újraindítást igényel (zárolt gyorsítótár, beragadt
szolgáltatás, winsock reset): kiírja, hogy 10 mp múlva újraindítja a gépet, bejelentkezés
után egy ütemezett feladat elindítja, és a `finish_wu_after_reboot` befejezi + ellenőrzi.
A vezénylő PolicyState-je NEM verdikt (2026-11-03 terepen hamis „még nem vette át”-ot adott)."""

# === AUTO-IMPORTS ===
import os
import sys
import shutil
import time
import logging
from app import wusettings_core
from app.common import _app_exe_path, logon_task_ps
# === /AUTO-IMPORTS ===

WU_FINISH_TASK = 'DriverVarazsloWuFinish'
WU_FINISH_FLAG = '--wu-finish'
WU_REBOOT_COUNTDOWN = 10          # mp, a Mégse gomb addig megfogja


class GuiWuMixin:
    """Windows Update nézet. A DriverToolApi része (összerakás: app/gui/api.py)."""

    def _set_wu_pause(self, pause=True):
        wusettings_core.set_wu_pause(self._run, pause)

    # ================================================================
    # ÁLLAPOT
    # ================================================================
    def check_wu_status(self):
        """Az állapot a Windows Update által HASZNÁLT beállításokból jön (UX\\Settings szünet +
        a driver-házirend) - ugyanez látszik a Beállítások > Windows Update oldalon, és a WU
        keresése ezt tartja be (mérve 2026-09-27). A vezénylő belső PolicyState-je csak a
        naplóba kerül: 2026-11-03-án terepen (ASUS, 30 napos szünet) a Windows a szünetet
        mutatta és betartotta, a PolicyState mégis újraindítások után is a régit őrizte - a rá
        épülő „még nem vette át” kiírás hamis volt. Visszatérés: {status, color, lines[]}."""
        logging.info("[API] check_wu_status()")
        if self.target_os_path:
            return {'status': 'Offline (Nem olvasható)', 'color': 'unknown', 'lines': []}
        try:
            st = wusettings_core.read_wu_status(self._run)
            logging.info(f"[WU_STATUS] (csak tájékoztató) vezénylő PolicyState: {st['effective']}")
            pending = wusettings_core.load_pending()
            lines = []

            pu = (st['paused_until'] or '')[:10]
            lines.append(f"⏸️ Szüneteltetés: {'szüneteltetve ' + pu + '-ig' if pu else 'nincs szüneteltetve'}")
            if st['policy_disabled'] and st['search_disabled']:
                drv = 'LETILTVA (WU-ajánlat és eszköztelepítés is)'
            elif st['policy_disabled']:
                drv = 'részben letiltva (csak a WU-ajánlat; az eszköztelepítés a WU-ról keres)'
            elif st['search_disabled']:
                drv = 'részben letiltva (csak az eszköztelepítés; a WU ajánlhat drivert)'
            else:
                drv = 'engedélyezve'
            lines.append(f'🧩 Driver-frissítés: {drv}')
            for r in st['reboot_flags']:
                lines.append(f'ℹ️ {r[0].upper() + r[1:]} (a Windows saját frissítése; a program gombjai ettől működnek)')
            if pending:
                lines.append(f"⏳ Újraindításra vár: {pending.get('action', 'WU-művelet')} "
                             f"(bejelentkezés után a program magától befejezi)")
            # A nézet két csempéje + ami azokon felül mondanivaló (2026-12-29: ugyanaz az állapot
            # háromszor állt a képernyőn).
            full, none = st['policy_disabled'] and st['search_disabled'], not (st['policy_disabled'] or st['search_disabled'])
            extra = {'pause': 'Szüneteltetve' if pu else 'Fut',
                     'pause_sub': f"{pu.replace('-', '.')}-ig nem frissít" if pu else 'a frissítések jöhetnek',
                     'paused': bool(pu),
                     'drivers': 'Letiltva' if full else 'Engedélyezve' if none else 'Részben letiltva',
                     'drivers_sub': ('a WU nem cserél drivert' if full else 'a WU felülírhatja a drivereket' if none
                                     else drv.split('(', 1)[-1].rstrip(')')),
                     'drivers_off': bool(full), 'notes': lines[2:]}
            short = 'LETILTVA' if full else 'engedélyezve' if none else 'részben letiltva'
            if st['service_disabled']:
                result = {'status': 'Windows Update szolgáltatás LETILTVA (services.msc)', 'color': 'disabled'}
            elif pu:
                result = {'status': f'SZÜNETELTETVE {pu}-ig · Driverek: {short}',
                          'color': 'warning'}
            else:
                color = 'disabled' if st['policy_disabled'] else 'enabled'
                result = {'status': f'Fut · Driver-frissítés: {short}',
                          'color': color}
            if st['service_disabled']:
                extra.update(pause='Letiltva', pause_sub='a szolgáltatás ki van kapcsolva (services.msc)')
            result.update(extra)
            result['lines'] = lines
            # A CLI régi kulcsa.
            result['pause_status'] = lines[0]
            logging.info(f"[WU_STATUS] {result['status']} | {' | '.join(lines)}")
            return result
        except Exception as e:
            logging.error(f"[WU_STATUS] Hiba: {e}", exc_info=True)
            return {'status': 'Ismeretlen (az állapot nem olvasható)', 'color': 'unknown', 'lines': []}

    # ================================================================
    # A KÖZÖS GOMB-FOLYAMAT
    # ================================================================
    def _wu_offline_refused(self):
        if self.target_os_path:
            self.emit('toast', {'message': '❌ A Windows Update beállítások csak élő rendszeren módosíthatók!',
                                'type': 'error'})
            return True
        return False

    def _wu_action(self, task, title, apply_fn, full_reset=False, after_fn=None):
        """apply_fn(log) -> (ok, szöveg): a kért beállítás beírása, visszaolvasva.
        after_fn(log) -> [problémák]: plusz lépések a javítás UTÁN (Win 11 gomb); a hibáik az
        újraindítás utáni jelentésbe is átkerülnek (különben a visszaszámlálás alatt elvesznének)."""
        def worker():
            log = lambda m: self.emit('task_progress', {'task': task, 'log': m})
            self.emit('task_start', {'task': task, 'title': title})
            self.emit('task_progress', {'task': task, 'log': f'{title}...', 'indeterminate': True})
            logging.info(f"[WU] {title}: indul")
            ok, text = apply_fn(log)
            if not ok:
                logging.error(f"[WU] {title}: a beállítás NEM íródott be: {text}")
                self.emit('task_complete', {'task': task, 'status': f'❌ {text}'})
                return
            log(text)
            rep = wusettings_core.repair_wu(self._run, log, full_reset=full_reset)
            if after_fn:
                extra = after_fn(log)
                rep = dict(rep, carry=list(rep.get('carry') or []) + extra, problems=list(rep['problems']) + extra)
            self._wu_conclude(task, title, rep, finishing=False)
        self._safe_thread(task, worker)

    def _wu_conclude(self, task, title, rep, finishing):
        """A verdikt: a visszaolvasott beállítás (amit a Windows Update használ) + a javítás
        eredménye. Újraindítás CSAK akkor, ha a program saját művelete igényli (zárolt
        gyorsítótár, beragadt szolgáltatás, winsock reset) -> 10 mp-es visszaszámlálás +
        befejező feladat; újraindítás után nincs újabb újraindítás, csak őszinte jelentés.
        A Windows saját „újraindítás kell” jelzője (egy félbemaradt frissítésnél tartós lehet)
        csak tájékoztatás - különben minden gombnyomás újraindítana."""
        log = lambda m: self.emit('task_progress', {'task': task, 'log': m})
        desired = wusettings_core.desired_state()
        reasons = list(rep['reboot_reasons'])
        state_txt = wusettings_core.describe_state(desired)
        flags = wusettings_core.wu_reboot_flags()
        logging.info(f"[WU] {title}: beállítva={desired}, vezénylő PolicyState (tájékoztató)="
                     f"{wusettings_core.read_effective_state()}, újraindítás oka={reasons}, "
                     f"Windows-jelzők={flags}, problémák={rep['problems']}")
        for f in flags:
            log(f'ℹ️ {f[0].upper() + f[1:]} - ez a Windows saját frissítéséé, a beállítást nem akadályozza.')

        if not reasons or finishing:
            if finishing:
                self._wu_unregister_finish()
                wusettings_core.clear_pending()
            if reasons:
                for r in reasons:
                    log(f'⚠️ {r}')
                log('⚠️ Az újraindítás után sem állt helyre minden - a fenti tételeket nézd meg (a napló is tartalmazza).')
                status = f'⚠️ Nem minden állt helyre · beállítás: {state_txt}'
            elif rep['problems']:
                status = f"⚠️ A beállítás életben ({state_txt}), de: {'; '.join(rep['problems'])}"
            else:
                status = f'✅ Kész · {state_txt}'
            # Egy korábban elhalasztott újraindítás még hátravan: a befejezése a MOSTANI kérést
            # tartsa fenn, ne az akkorit írja vissza (2026-12-29).
            if not finishing and wusettings_core.load_pending():
                try:
                    wusettings_core.save_pending(title, desired, carry=rep.get('carry'),
                                                 catroot2=rep.get('catroot2_failed'))
                    status += ' · a korábban elhalasztott újraindítás még hátravan'
                except Exception as e:
                    logging.error(f"[WU] A várakozó kérés nem frissíthető, törlöm: {e}", exc_info=True)
                    self._wu_drop_pending('nem frissíthető')
            log(status)
            self.emit('task_complete', {'task': task, 'status': status})
            return

        for r in reasons:
            log(f'🔁 Újraindítás kell: {r}')
        try:
            wusettings_core.save_pending(title, desired, carry=rep.get('carry'), catroot2=rep.get('catroot2_failed'))
            registered = self._wu_register_finish()
        except Exception as e:
            logging.error(f"[WU] A befejezés nem ütemezhető: {e}", exc_info=True)
            registered = False
        if not registered:
            status = ('⚠️ Újraindítás kell, de az automatikus befejezés nem ütemezhető - indítsd újra a gépet '
                      'kézzel, utána nyisd meg a programot: indításkor befejezi.')
            log(status)
            self.emit('task_complete', {'task': task, 'status': status})
            return
        log(f'🔁 A gép {WU_REBOOT_COUNTDOWN} másodperc múlva ÚJRAINDUL. Bejelentkezés után a program magától '
            f'elindul, befejezi és ellenőrzi. (Mégse: „Folyamat Leállítása”, CLI-ben Ctrl+C.)')
        for i in range(WU_REBOOT_COUNTDOWN * 2):
            if getattr(self, '_cancel_flag', False):
                log('❗ Újraindítás megszakítva. A beállítás a következő újraindításkor lép életbe; '
                    'bejelentkezés után a program magától befejezi.')
                self.emit('task_complete', {'task': task, 'status': '⏸️ Újraindítás elhalasztva - a következő újraindítás után fejeződik be'})
                return
            if i % 2 == 0:
                self.emit('task_progress', {'task': task, 'status': f'🔁 Újraindítás {WU_REBOOT_COUNTDOWN - i // 2} mp múlva...'})
            time.sleep(0.5)
        logging.warning(f"[WU] {title}: újraindítás (shutdown /r /t 0 /f), ok: {reasons}")
        self.emit('task_complete', {'task': task, 'status': '🔁 Újraindítás...'})
        self._run(['shutdown', '/r', '/t', '0', '/f'])

    def _wu_register_finish(self):
        """A bejelentkezéskori befejező feladat (a fix láncáéval azonos beállításokkal),
        visszaolvasva. Ideiglenes mappából futó exét a Public mappába másol (mint a fix)."""
        flag = WU_FINISH_FLAG + (' --cli' if '--cli' in sys.argv else '')
        exe_path = _app_exe_path()
        if os.environ.get('TEMP', '!!').lower() in exe_path.lower():
            try:
                safe = os.path.join(os.environ.get('PUBLIC', r'C:\Users\Public'),
                                    'DriverVarazslo_Resume.exe' if getattr(sys, 'frozen', False) else 'DriverVarazslo_Resume.py')
                shutil.copy2(exe_path, safe)
                exe_path = safe
            except Exception as e:
                logging.error(f"[WU] Biztonsági másolat a Public mappába sikertelen: {e}")
        if getattr(sys, 'frozen', False):
            exec_path, args = exe_path, flag
        else:
            exec_path, args = sys.executable, f'"{exe_path}" {flag}'
        res = self._run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                         logon_task_ps(WU_FINISH_TASK, exec_path, args)], ok_codes=(0, 1))
        out = getattr(res, 'stdout', '') or ''
        ok = any(ln.strip().startswith('ARGS=') and flag in ln for ln in out.splitlines())
        if ok:
            logging.info(f"[WU] A befejező feladat ({WU_FINISH_TASK}) regisztrálva: {args}")
        else:
            logging.error(f"[WU] A befejező feladat NEM regisztrálható (kód={getattr(res, 'returncode', None)}): {out.strip()[:400]}")
        return ok

    def _wu_unregister_finish(self):
        self._run(["powershell", "-NoProfile", "-Command",
                   f'Unregister-ScheduledTask -TaskName "{WU_FINISH_TASK}" -Confirm:$false -ErrorAction SilentlyContinue'],
                  ok_codes=(0, 1))

    def _wu_drop_pending(self, why):
        """A befejezésre váró WU-művelet eldobása. A fix indulásakor kötelező: a lánc maga állítja be
        a WU-t, a két bejelentkezéskori feladat pedig egyszerre indulna, és amelyik előbb megnyílik, az
        a másikat „már fut” ablakkal megállítja - a lánc is megállhatna (2026-12-29)."""
        p = wusettings_core.load_pending()
        if not p:
            return
        logging.warning(f"[WU_PENDING] A várakozó WU-művelet eldobva ({why}): {p}")
        self._wu_unregister_finish()
        wusettings_core.clear_pending()

    def _resume_wu_trash_delete(self):
        """Indításkor (GUI és CLI): a félbehagyott háttér-törlés folytatása. Soha nem dob."""
        if self.target_os_path:
            return
        try:
            wusettings_core.resume_trash_delete(self._run)
        except Exception as e:
            logging.warning(f"[INIT] A félretett WU-gyorsítótár háttér-törlése nem indult: {e}", exc_info=True)

    def wu_finish_pending(self):
        """Indításkor: van-e újraindítás után befejezendő WU-művelet (és tényleg volt-e
        azóta újraindítás). Nem eldönthető uptime-nál is befejezzük (a befejezés nem árt)."""
        p = wusettings_core.load_pending()
        if not p:
            return False
        rb = wusettings_core.rebooted_since(p.get('saved_at'))
        logging.info(f"[WU_PENDING] Befejezésre váró WU-művelet: {p.get('action')} | újraindult azóta: {rb}")
        return rb is not False

    def finish_wu_after_reboot(self):
        """Újraindítás után: a beállítás újra-ellenőrzése (ha elveszett, újra beírjuk), a
        megmaradt szemét takarítása, majd a verdikt. Újraindítást NEM kér."""
        logging.info("[API] finish_wu_after_reboot()")
        pending = wusettings_core.load_pending()
        if not pending:
            self._wu_unregister_finish()
            return False
        task = 'wu_finish'
        title = f"WU befejezése újraindítás után - {pending.get('action', '')}"

        def worker():
            log = lambda m: self.emit('task_progress', {'task': task, 'log': m})
            self.emit('task_start', {'task': task, 'title': title})
            self.emit('task_progress', {'task': task, 'log': 'A kért beállítás ellenőrzése...', 'indeterminate': True})
            if not wusettings_core.reassert_pending(self._run, pending, log):
                log('⚠️ A kért beállítás nem írható vissza (lásd a naplót).')
            rep = wusettings_core.repair_wu(self._run, log, catroot2=bool(pending.get('catroot2')))
            carry = [f'újraindítás előtt: {c}' for c in pending.get('carry') or []]
            for c in carry:
                log(f'⚠️ {c[0].upper() + c[1:]}')
            rep = dict(rep, problems=carry + list(rep['problems']))
            self._wu_conclude(task, title, rep, finishing=True)
        self._safe_thread(task, worker)
        return True

    # ================================================================
    # GOMBOK
    # A négy gyorsgomb (2026-11-23, explicit user decision: *„ezeket használom sokat”*) mind
    # TELJES resetet csinál (full_reset: catroot2, DLL-ek, winsock -> újraindítás):
    # disable_wu, enable_wu, restart_wu (a driverekhez nem nyúl), disable_pause_wu (+10 év).
    # ================================================================
    def _wu_disable_drivers(self):
        ok = wusettings_core.set_wu_driver_policy(self._run, disabled=True)
        return ok, ('✅ Driver-frissítés letiltása beírva (ExcludeWUDriversInQualityUpdate=1, SearchOrderConfig=0).'
                    if ok else 'A driver-letiltás NEM íródott be (visszaolvasva eltér) - fut a program rendszergazdaként?')

    def disable_wu(self):
        logging.info("[API] disable_wu()")
        if self._wu_offline_refused():
            return
        self._wu_action('disable_wu', 'WU driver-letiltás + teljes reset',
                        lambda log: self._wu_disable_drivers(), full_reset=True)

    def disable_pause_wu(self):
        logging.info("[API] disable_pause_wu()")
        if self._wu_offline_refused():
            return
        days = wusettings_core.WU_PAUSE_MAX_DAYS

        def apply(log):
            ok, text = self._wu_disable_drivers()
            if not ok:
                return ok, text
            log(text)
            end = wusettings_core.pause_for_days(days, False)
            return (end is not None,
                    f'✅ Szünet beírva: {end[:10]}-ig' if end else 'A 10 éves szünet NEM íródott be (lásd a naplót).')
        self._wu_action('disable_pause_wu', 'WU driver-letiltás + teljes reset + 10 év szünet', apply, full_reset=True)

    def enable_wu(self):
        logging.info("[API] enable_wu()")
        if self._wu_offline_refused():
            return

        def apply(log):
            unpaused = wusettings_core.remove_pause()
            drv = wusettings_core.set_wu_driver_policy(self._run, disabled=False)
            ok = unpaused and drv
            return ok, ('✅ Szünet feloldva, driver-frissítés engedélyezve.' if ok
                        else 'A szünet feloldása / a driver-engedélyezés NEM íródott be (lásd a naplót).')
        self._wu_action('enable_wu', 'WU driver-engedélyezés + teljes reset', apply, full_reset=True)

    def restart_wu(self):
        logging.info("[API] restart_wu()")
        if self._wu_offline_refused():
            return

        def apply(log):
            st = wusettings_core.describe_state(wusettings_core.desired_state())
            return True, f'ℹ️ A driver- és a szünet-beállítás változatlan marad ({st}); frissítés-keresés NEM indul.'
        self._wu_action('restart_wu', 'WU teljes reset (a driverekhez nem nyúl)', apply, full_reset=True)

    def fix_win11_upgrade(self, deep=False):
        """„Win 11 frissítés javítása” (2026-11-23, explicit user decision; terep: ThinkPad T14,
        a Win 10 -> 11 funkciófrissítés 0x80070002-vel bukott). 10 év WU-szünet (a frissítést a
        technikus a Telepítési segéddel csinálja, közben a WU ne kezdjen bele a sajátjába) ->
        teljes WU-reset -> telepítő-maradék (+ ha `deep`: DISM, sfc) -> újraindítás. A
        driver-beállításhoz és a személyes fájlokhoz nem nyúl."""
        deep = bool(deep)
        logging.info(f"[API] fix_win11_upgrade(deep={deep})")
        if self._wu_offline_refused():
            return

        def apply(log):
            end = wusettings_core.pause_for_days(wusettings_core.WU_PAUSE_MAX_DAYS, False)
            return (end is not None,
                    f'✅ WU-szünet beírva {end[:10]}-ig (közben a Windows Update nem kezd bele a saját '
                    f'frissítésébe); a driver-beállítás változatlan.' if end
                    else 'A WU-szünet NEM íródott be (lásd a naplót).')

        def after(log):
            return wusettings_core.repair_feature_update(
                self._run, log, check_cancel=lambda: getattr(self, '_cancel_flag', False), deep=deep)
        self._wu_action('fix_win11_upgrade', 'Win 11 frissítés javítása', apply, full_reset=True, after_fn=after)

    def pause_wu(self, days, extend=None):
        """days: 1..3650. extend=None: a 7 napos gomb a meglévő szünethez ad (halmozható),
        minden más mostantól számol."""
        logging.info(f"[API] pause_wu(days={days}, extend={extend})")
        if self._wu_offline_refused():
            return
        try:
            days = int(days)
        except (TypeError, ValueError):
            days = 0
        if not 1 <= days <= wusettings_core.WU_PAUSE_MAX_DAYS:
            self.emit('toast', {'message': f'❌ A napok száma 1 és {wusettings_core.WU_PAUSE_MAX_DAYS} között legyen!',
                                'type': 'error'})
            return
        if extend is None:
            extend = days == 7

        def apply(log):
            end = wusettings_core.pause_for_days(days, extend)
            return (end is not None,
                    f'✅ Szünet beírva: {end[:10]}-ig' if end else 'A szünet NEM íródott be (lásd a naplót).')
        self._wu_action('pause_wu', f'WU szüneteltetés ({days} nap)', apply)

    def resume_wu(self):
        logging.info("[API] resume_wu()")
        if self._wu_offline_refused():
            return

        def apply(log):
            ok = wusettings_core.remove_pause()
            return ok, ('✅ Szünet törölve (a driver-beállítás változatlan).' if ok
                        else 'A szünet NEM törölhető (lásd a naplót).')
        self._wu_action('resume_wu', 'WU szüneteltetés feloldása', apply)
