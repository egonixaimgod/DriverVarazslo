"""DriverVarázsló GUI - Rendszer Riport (PDF) nézet: HTML hardver-riport generálás
S.M.A.R.T. adatokkal (a teljes adatgyűjtés + HTML-generálás: app/report_core.py).

NAPLÓZÁS (2026-08-26, explicit user decision: "naplózzon mindent"): ez a nézet korábban
EGYETLEN sort írt a naplóba a belépéskor, aztán semmit a sikerig/hibáig. Terepen két gépen
"lefagyott" - és a logból nem lehetett megmondani, HOL, mert nem volt mit megmondani.

A fagyás oka: a S.M.A.R.T. adatokhoz a `smartctl` kell, amit a program SZÜKSÉG ESETÉN LETÖLT (akkor egy
621 MB-os közös csomagban volt, 2026-10-30 óta saját, pár MB-os csomag).

Ezért minden fázis naplózódik ÉS a felületre is kimegy, a letöltés pedig MB-os haladást
mutat. A visszatérési érték alakja változatlan ({'success','path'}), hogy a ui.html
szerződése ne törjön."""

# === AUTO-IMPORTS ===
import os
import time
import logging
import traceback
from app import dlprogress_core, report_core
from app.common import DownloadCancelled
# === /AUTO-IMPORTS ===


class GuiReportMixin:
    """Rendszer Riport (PDF) nézet: HTML hardver-riport generálás S.M.A.R.T. adatokkal. A DriverToolApi része (összerakás: app/gui/api.py)."""

    def _report_progress_cb(self, task_id):
        """A csomagletöltés haladása a folyamatablakba (a bolti nyomtatás is ezt használja).

        MIÉRT KELL: e nélkül a letöltés néma percekben telik el, és a technikus jogosan hiszi
        azt, hogy a program lefagyott (terepen két gépen pontosan ez történt)."""
        return dlprogress_core.task(self.emit, task_id)

    def get_report_defaults(self):
        """A riport-kártya alapállapota: USB-s lemezről fut-e a Windows. Ha igen, a
        "teszt-SSD" pipa alapból bepipálva jelenik meg (2026-09-25, explicit user decision).

        Csak a DETEKTÁLT USB kapcsolja be: ha a rendszerlemez nem azonosítható, a pipa KI
        marad - egy tévesen bepipált kapcsoló az ügyfél saját lemezét venné ki a riportból."""
        disk = report_core.find_system_disk(self._run)
        usb = report_core.system_disk_is_usb(disk)
        logging.info(f"[REPORT] Alapállapot: a futó Windows lemeze "
                     f"{'USB-s -> a teszt-SSD pipa BEPIPÁLVA' if usb else ('nem USB-s' if usb is False else 'nem azonosítható')}"
                     f"{(' (' + disk.get('model', '') + ', busz=' + disk.get('bus', '') + ')') if disk else ''}")
        return {'system_disk_usb': bool(usb), 'system_disk_known': usb is not None,
                'model': (disk or {}).get('model') or '', 'bus': (disk or {}).get('bus') or ''}

    def get_last_report(self):
        """A kezdőlap „legutóbbi riport” sora: {'path','when','model'} vagy None."""
        return report_core.last_report()

    def generate_system_report(self, note=None, skip_system_disk=False):
        """Rendszer Riport generálása. Visszatérés: {'success': True, 'path': <html>}.

        Szinkron marad (a ui.html a visszatérési értékből veszi az útvonalat), de minden
        fázist naplóz és a felületre is kiír - lásd a modul fejlécét.

        skip_system_disk: a futó Windows lemeze (a szerviz USB-s teszt-SSD-je) nem kerül
        a riport háttértárai közé (2026-09-24, explicit user decision).

        A „Folyamat Leállítása” gomb (2026-12-29-ig itt hatástalan volt) a letöltést azonnal, a gyűjtést
        a következő lekérdezésnél állítja meg: {'success': False, 'cancelled': True}, riport nem marad."""
        task = 'report'
        self._cancel_flag = False    # nem `_safe_thread`-en fut: egy korábbi feladat megszakítása maradhatott benne

        def cancelled():
            logging.info("[REPORT] Megszakítva - nem készült riport.")
            self.emit('task_complete', {'task': task, 'status': '⚠️ Megszakítva, nem készült riport.'})
            return {'success': False, 'cancelled': True}

        def run(cmd, **k):
            if self._check_cancel():
                raise DownloadCancelled('megszakítva')
            return self._run(cmd, **k)

        skip_system_disk = bool(skip_system_disk)
        logging.info(f"[REPORT] === Rendszer Riport generálás INDUL (megjegyzés: "
                     f"{'igen' if note else 'nem'}, rendszerlemez kihagyása: "
                     f"{'IGEN' if skip_system_disk else 'nem'}) ===")
        t_all = time.monotonic()
        self.emit('task_start', {'task': task, 'title': 'Rendszer Riport készítése'})
        try:
            # 1) S.M.A.R.T. eszköz (smartctl)
            self.emit('task_progress', {'task': task, 'log': '🔧 Diagnosztikai eszközök ellenőrzése (S.M.A.R.T. olvasáshoz)...', 'indeterminate': True})
            logging.info("[REPORT] 1/4 - a smartctl csomag ellenőrzése/letöltése...")
            t0 = time.monotonic()
            stress_dir = self._download_stresstools(progress=self._report_progress_cb(task), keys=['smartctl'], cancelled=self._check_cancel)
            logging.info(f"[REPORT] 1/4 kész: csomag-mappa={stress_dir!r} ({time.monotonic() - t0:.1f}s)")

            if self._check_cancel():
                return cancelled()
            t0 = time.monotonic()
            smartctl_exe = report_core.find_smartctl(stress_dir)
            if smartctl_exe:
                logging.info(f"[REPORT] 2/4 - smartctl megvan: {smartctl_exe} ({time.monotonic() - t0:.1f}s)")
                self.emit('task_progress', {'task': task, 'log': '✅ S.M.A.R.T. olvasó megvan.'})
            else:
                # NEM végzetes: a riport S.M.A.R.T. adatok nélkül is elkészül. De ki KELL
                # mondani, különben a hiányzó lemez-adatok némán tűnnek el a riportból.
                logging.warning(f"[REPORT] 2/4 - a smartctl NEM található a(z) {stress_dir!r} mappában - "
                                f"a riport S.M.A.R.T. adatok NÉLKÜL készül el.")
                self.emit('task_progress', {'task': task, 'log': '⚠️ A S.M.A.R.T. olvasó nem található - a riport a lemez-egészség adatai nélkül készül.'})

            # 2) Adatgyűjtés + HTML. Ez a leghosszabb szakasz (WMI-lekérdezések, smartctl
            # futtatás lemezenként), gyenge gépen 1-2 perc is lehet.
            self.emit('task_progress', {'task': task, 'log': '🔎 Hardver-adatok begyűjtése és a riport összeállítása (gyengébb gépen 1-2 perc)...', 'indeterminate': True})
            logging.info("[REPORT] 3/4 - adatgyűjtés + HTML-generálás indul...")
            t0 = time.monotonic()
            info = {}
            final_path = report_core.generate_system_report(run, smartctl_exe, note,
                                                            skip_system_disk=skip_system_disk, report=info,
                                                            cancelled=self._check_cancel)
            gen_s = time.monotonic() - t0
            # Ami gond vagy hiányzik, azt a technikus a lap előtt itt is lássa
            for n in info.get('disk_notes') or []:
                self.emit('task_progress', {'task': task, 'log': f'💾⚠️ Lemez: {n}'})
            for n in info.get('missing') or []:
                self.emit('task_progress', {'task': task, 'log': f'⚠️ A Windows nem adta meg: {n} - a lapon „Ismeretlen” áll. Készítsd el újra a riportot.'})
            for n in info.get('external_disks') or []:
                self.emit('task_progress', {'task': task, 'log': f'🔌 USB-n bedugott lemez, nem kerül a lapra: {n}'})
            for n in info.get('battery_notes') or []:
                self.emit('task_progress', {'task': task, 'log': f'🔋⚠️ Akku: {n}'})
            if skip_system_disk:
                # Ha nem tudtuk azonosítani, NEM hagytunk ki semmit - ezt ki kell mondani,
                # különben a technikus azt hinné, a riportban nincs benne a teszt-SSD.
                if info.get('system_disk_unknown'):
                    self.emit('task_progress', {'task': task, 'log': '⚠️ A futó rendszer lemezét nem sikerült azonosítani - a riport minden háttértárat tartalmaz.'})
                elif info.get('excluded_disks'):
                    for d in info['excluded_disks']:
                        self.emit('task_progress', {'task': task, 'log': f'🧪 Kihagyva a riportból (a futó rendszer lemeze): {d}'})
                elif smartctl_exe:
                    self.emit('task_progress', {'task': task, 'log': '⚠️ A futó rendszer lemeze nem szerepelt a S.M.A.R.T. listában - nem kellett kihagyni semmit.'})
            try:
                size_kb = os.path.getsize(final_path) / 1024.0
            except Exception:
                size_kb = -1
            logging.info(f"[REPORT] 3/4 kész: {final_path} ({size_kb:.0f} KB, {gen_s:.1f}s)")

            # A "Bolti nyomtatóval nyomtatás" gomb (print_via_store_printer) ebből
            # tudja, melyik fájlt kell kinyomtatnia - nem kér újra útvonalat a UI-tól.
            self._last_report_path = final_path
            logging.info(f"[REPORT] 4/4 - kész. Teljes idő: {time.monotonic() - t_all:.1f}s")
            self.emit('task_progress', {'task': task, 'log': f'✅ Riport elkészült: {final_path}'})
            self.emit('task_complete', {'task': task, 'status': '✅ Riport elkészült'})
            return {'success': True, 'path': final_path}
        except DownloadCancelled:
            return cancelled()
        except Exception as e:
            logging.error(f"[REPORT] HIBA a riport generálásánál ({time.monotonic() - t_all:.1f}s után): {e}")
            logging.error(traceback.format_exc())
            self.emit('task_error', {'task': task, 'error': str(e)})
            raise Exception(str(e))
