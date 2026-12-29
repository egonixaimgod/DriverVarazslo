"""DriverVarázsló GUI - BitLocker (Operációs rendszer nézet): minden meghajtó állapota és a
titkosítás kikapcsolása meghajtónként (a közös logika: app/bitlocker_core.py)."""

# === AUTO-IMPORTS ===
import os
import time
import logging
from app import bitlocker_core
# === /AUTO-IMPORTS ===


class GuiBitlockerMixin:
    """BitLocker: állapot + kikapcsolás. A DriverToolApi része (összerakás: app/gui/api.py)."""

    @staticmethod
    def _system_drive_name():
        return (os.environ.get('SystemDrive') or 'C:').upper()

    def get_bitlocker_status(self):
        logging.info("[API] get_bitlocker_status()")
        if self.target_os_path:
            return {'status': 'Offline', 'color': 'unknown', 'volumes': [], 'busy': False}
        return bitlocker_core.get_bitlocker_status(self._run)

    def disable_bitlocker(self, mount=None):
        """mount: 'D:' - None = a rendszermeghajtó."""
        logging.info(f"[API] disable_bitlocker({mount!r})")
        if self.target_os_path:
            self.emit('toast', {'message': '❌ Hiba: Offline módban nem elérhető!', 'type': 'error'})
            return

        def worker():
            name = mount or self._system_drive_name()
            self.emit('task_start', {'task': 'bitlocker', 'title': f'BitLocker kikapcsolása: {name}'})
            self.emit('task_progress', {'task': 'bitlocker', 'log': f'{name} titkosításának kikapcsolása...', 'indeterminate': True})

            ok, err = bitlocker_core.disable_bitlocker(self._run, mount)

            if ok:
                self.emit('task_progress', {'task': 'bitlocker', 'log': (
                    f'✅ {name}: a kikapcsolás elindult.\n'
                    'A Windows a háttérben fejti vissza a meghajtót, ez akár órákig is tarthat. A gép közben '
                    'használható, ki is kapcsolható: onnan folytatja.\n'
                    'Hol tart: Operációs rendszer nézet, BitLocker kártya.')})
                self.emit('task_complete', {'task': 'bitlocker', 'status': f'✅ {name}: a kikapcsolás elindult'})
                time.sleep(2)
            else:
                self.emit('task_progress', {'task': 'bitlocker', 'log': f'❌ {name}: {err}'})
                self.emit('task_complete', {'task': 'bitlocker', 'status': f'❌ {name}: nem kapcsolható ki'})
            self.emit('bitlocker_status', self.get_bitlocker_status())

        self._safe_thread('bitlocker', worker)
