"""DriverVarázsló GUI - Rendszer karbantartás, 2. szakasz: Windows-fájlok javítása (DISM + sfc),
a rendszermeghajtó ellenőrzése (chkdsk /scan) és optimalizálása (TRIM / töredezettségmentesítés).
2026-12-28, explicit user decision (*„ujra is alkothatod az egesz page-t"*). Mag: app/sysrepair_core.py."""

# === AUTO-IMPORTS ===
import logging
import subprocess
import threading
import time
from app import sysrepair_core as sr
from app import wusettings_core
from app.common import CMD_TIMEOUT_RETURNCODE, CommandResult, ps_force_utf8
# === /AUTO-IMPORTS ===


class GuiSysRepairMixin:
    """A Rendszer karbantartás nézet javító része. A DriverToolApi része (app/gui/api.py)."""

    def _sysrepair_start(self, task, title, worker):
        """Közös indítás: csak a futó Windowson, egy feladat egyszerre."""
        if self.target_os_path:
            self.emit('toast', {'message': '❌ Hiba: Ez a funkció csak Élő (Online) rendszeren működik!', 'type': 'error'})
            return

        def say(msg, **kw):
            self.emit('task_progress', {'task': task, 'log': msg, **kw})

        def run():
            self.emit('task_start', {'task': task, 'title': title})
            status = worker(say)
            logging.info(f"[SYSREPAIR] {task}: {status}")
            self.emit('task_complete', {'task': task, 'status': status})
        self._safe_thread(task, run)

    def _run_stoppable(self, cmd, *, timeout, encoding='utf-8'):
        """Parancs, amit a Leállítás gomb azonnal megállít (a `_run` a végéig vár). Csak olyanhoz, ami
        félbehagyható: a DISM és az sfc NEM ilyen. Az eredmény alakja a `_run`-é."""
        cmd, _utf8 = ps_force_utf8(cmd)
        logging.info(f"[CMD] Indítás (leállítható): {' '.join(cmd)[:300]}")
        t0 = time.monotonic()
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding=encoding, errors='replace', startupinfo=self._si, creationflags=self._nw)
        over, late = threading.Event(), threading.Event()

        def kill():
            self._run(['taskkill', '/F', '/T', '/PID', str(p.pid)], ok_codes=(0, 128))

        def watch():
            while not over.wait(0.3):
                if self._cancel_flag or time.monotonic() - t0 > timeout:
                    if not self._cancel_flag:
                        late.set()
                    logging.warning(f"[CMD] Leállítás ({'időtúllépés' if late.is_set() else 'Mégse'}): PID {p.pid}")
                    kill()
                    return
        threading.Thread(target=watch, daemon=True, name='sysrepair-watch').start()
        try:
            out = p.communicate()[0]
        finally:
            over.set()
            if p.poll() is None:       # a CLI-ben a Ctrl+C kivételként jön
                kill()
        rc = CMD_TIMEOUT_RETURNCODE if late.is_set() else p.returncode
        logging.info(f"[CMD] Vége: kód={rc} ({time.monotonic() - t0:.1f}s) | {(out or '').strip()[-1500:]}")
        return CommandResult(rc, out or '', '')

    def repair_system_files(self):
        """A Windows saját fájljainak javítása: DISM /RestoreHealth, majd sfc /scannow."""
        def worker(say):
            problems = []
            for name, step in (('DISM', wusettings_core.dism_restore_health), ('sfc', wusettings_core.run_sfc)):
                if self._check_cancel():
                    say(f'⏹️ Megszakítva - kimarad: {name}.')
                    return '❗ Megszakítva'
                self.emit('task_progress', {'task': 'sysrepair', 'indeterminate': True, 'status': f'{name} fut'})
                problems += step(self._run, say)
            if problems:
                for p in problems:
                    say(f'⚠️ {p[0].upper() + p[1:]}')
                return '⚠️ Lefutott, de nem minden lépés sikerült (részletek fent)'
            return '✅ Lefutott: a Windows összetevői rendben, az sfc eredménye fent olvasható'
        self._sysrepair_start('sysrepair', 'Windows-fájlok javítása', worker)

    def check_system_disk(self):
        """A rendszermeghajtó fájlrendszerének ellenőrzése a futó Windows alatt."""
        drive = str(self.sys_drive)[:2]

        def worker(say):
            say(f'🔎 A(z) {drive} meghajtó ellenőrzése (chkdsk /scan), pár perc; a gép közben használható...', indeterminate=True)
            r = sr.check_volume(self._run_stoppable, drive)
            if self._check_cancel():
                return '❗ Megszakítva'
            if r['text']:
                say(f'  ℹ️ A chkdsk szerint: {r["text"]}')
            if r['state'] == 'ok':
                return f'✅ A(z) {drive} meghajtón nincs fájlrendszer-hiba'
            if r['state'] == 'fixed':
                return f'✅ A(z) {drive} meghajtón volt hiba, a chkdsk kijavította'
            if r['state'] == 'errors':
                say(f'👉 TEENDŐ: ha hibát talált, mentsd ki a fontos fájlokat, futtasd rendszergazdai parancssorban: '
                    f'chkdsk {drive} /spotfix, majd indítsd újra a gépet. A meghajtó állapotát (S.M.A.R.T.) a gépriport mutatja.')
                return f'⚠️ A(z) {drive} meghajtón maradt hiba, vagy nem volt ellenőrizhető (a chkdsk üzenete fent)'
            return ('⚠️ Az ellenőrzés egy óra alatt nem ért végig' if r['state'] == 'timeout'
                    else f'⚠️ Nem eldönthető: a chkdsk {r["rc"]} kóddal végzett (az üzenete fent)')
        self._sysrepair_start('diskcheck', 'Meghajtó ellenőrzése', worker)

    def optimize_system_disk(self):
        """A rendszermeghajtó optimalizálása (SSD: TRIM, merevlemez: töredezettségmentesítés)."""
        drive = str(self.sys_drive)[:2]

        def worker(say):
            say(f'⚡ A(z) {drive} meghajtó optimalizálása: SSD-nél pár másodperc, merevlemeznél akár órák...', indeterminate=True)
            ok, msg = sr.optimize_volume(self._run_stoppable, drive)
            if self._check_cancel():
                say('ℹ️ Lehet, hogy a Windows a háttérben még befejezi; a gép közben használható.')
                return '❗ Megszakítva'
            if ok:
                return f'✅ A(z) {drive} meghajtó optimalizálva'
            say(f'  ⚠️ {msg}')
            return f'⚠️ A(z) {drive} meghajtó optimalizálása nem sikerült'
        self._sysrepair_start('diskopt', 'Meghajtó optimalizálása', worker)
