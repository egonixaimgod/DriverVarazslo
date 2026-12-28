"""DriverVarázsló GUI - DriverStore duplikátum-takarítás nézet (a közös logika és a
biztonsági szabályok: app/dupdrivers_core.py)."""

# === AUTO-IMPORTS ===
import logging
import threading
from app import dupdrivers_core
# === /AUTO-IMPORTS ===


class GuiDupDriversMixin:
    """DriverStore duplikátum-takarítás. A DriverToolApi része (összerakás: app/gui/api.py)."""

    def list_duplicate_drivers(self):
        """Duplikátum-csoportok összegyűjtése háttérszálon; eredmény a
        'dup_drivers_loaded' eventben (a csoportosítás és a biztonsági szabályok:
        dupdrivers_core.build_duplicate_groups). Csak a LEGUTÓBBI kérés eredménye megy ki:
        egy törlés utáni frissítés és egy kézi keresés egyszerre is futhat (2026-12-28)."""
        self._dup_gen = gen = getattr(self, '_dup_gen', 0) + 1
        logging.info(f"[API] list_duplicate_drivers() - #{gen}")
        if self.target_os_path:
            self.emit('toast', {'message': '❌ A duplikátum-takarítás csak Élő rendszeren működik!', 'type': 'error'})
            self.emit('dup_drivers_loaded', {'groups': [], 'error': 'offline'})
            return

        def send(payload):
            if gen == self._dup_gen:
                self.emit('dup_drivers_loaded', payload)
            else:
                logging.info(f"[DUPDRV] A #{gen} keresés elavult (azóta: #{self._dup_gen}) - nem jelenik meg.")

        def worker():
            try:
                why = []
                drivers = self._get_third_party_drivers(why)
                if why and not drivers:
                    # Egy elbukott lista nem "nincs duplikátum" (3. elv).
                    send({'groups': [], 'error': f'A driver-lista nem kérdezhető le: {why[0]}'})
                    return
                active_infs = dupdrivers_core.get_active_published_infs(self._run)
                result, deletable = dupdrivers_core.build_duplicate_groups(drivers, active_infs)
                # A CSOPORTOK MEGŐRZÉSE A TÖRLÉSHEZ: a JS csak `oemNN.inf` neveket küld
                # vissza, márpedig a naplóban (és a képernyőn) meg kell nevezni, MI tűnt el
                # - egy oemNN szám semmitmondó és újratelepítéskor átszámozódik. A listát a
                # felület úgyis mindig frissíti törlés előtt, tehát nem avulhat el észrevétlen.
                if gen == self._dup_gen:
                    self._dup_last_groups = result
                # `active_unknown`: nem tudjuk, mi van használatban, ezért minden zárolt. A
                # képernyő ilyenkor nem állíthatja, hogy egy eszköz használja őket (3. elv).
                send({'groups': result, 'deletable': deletable, 'active_unknown': active_infs is None})
            except Exception as e:
                logging.error(f"[DUPDRV] Listázási hiba: {e}", exc_info=True)
                send({'groups': [], 'error': str(e)})

        # Read-only listázás - a load_drivers mintájára nem foglalja a _task_busy-t.
        threading.Thread(target=worker, daemon=True, name="dup-list").start()

    def delete_duplicate_drivers(self, published_names):
        """A kijelölt régi duplikátum-verziók törlése (dupdrivers_core.delete_duplicate_packages).
        Védelem: a lista újra-ellenőrzésre kerül az aktív inf-ek ellen (a felület
        állapota elavulhatott), gyári (nem oemXX) név sosem törlődik."""
        logging.info(f"[API] delete_duplicate_drivers({published_names})")
        if self.target_os_path:
            self.emit('toast', {'message': '❌ A duplikátum-takarítás csak Élő rendszeren működik!', 'type': 'error'})
            return
        names = [str(n).strip() for n in (published_names or []) if str(n).strip().lower().startswith('oem')]
        if not names:
            self.emit('toast', {'message': '⚠️ Nincs törölhető elem kijelölve!', 'type': 'warning'})
            return

        def worker():
            self.emit('task_start', {'task': 'dupclean', 'title': f'Driver-duplikátumok törlése ({len(names)} db)'})
            active_infs = dupdrivers_core.get_active_published_infs(self._run)
            if active_infs is None:
                self.emit('task_progress', {'task': 'dupclean', 'log': '❌ Az aktívan használt driverek listája nem kérdezhető le - biztonsági okból NEM törlünk.'})
                self.emit('task_complete', {'task': 'dupclean', 'status': '❌ Megszakítva (biztonsági ellenőrzés sikertelen)'})
                return
            ok, fail, skipped = dupdrivers_core.delete_duplicate_packages(
                self._run,
                lambda msg: self.emit('task_progress', {'task': 'dupclean', 'log': msg}),
                names, active_infs, self._check_cancel,
                details=dupdrivers_core.duplicate_delete_details(
                    getattr(self, '_dup_last_groups', None)),
                keeps=dupdrivers_core.duplicate_keeps(getattr(self, '_dup_last_groups', None)))
            left = len(names) - ok - fail - skipped
            parts = [f'törölve: {ok}'] + [f'{n} {k}' for n, k in (
                (fail, 'sikertelen'), (skipped, 'kihagyva (használatban)'), (left, 'nem került sorra')) if n]
            head = '❗ Megszakítva' if self._check_cancel() else '⚠️ Nem ment minden' if fail else '✅ Kész'
            logging.info(f"[DUPDRV] Kézi takarítás vége: {head} - {', '.join(parts)}")
            self.emit('task_complete', {'task': 'dupclean', 'status': f"{head} - {', '.join(parts)}",
                                        'success': ok, 'fail': fail})
            # Friss listák: a duplikátum-nézet és a fő driver-lista is változott.
            self.list_duplicate_drivers()

        self._safe_thread('dupclean', worker)
