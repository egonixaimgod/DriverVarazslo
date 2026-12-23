"""Letöltések kijelzése - KÖZÖS mag (2026-12-23, explicit user decision: *„lássam hogy történik
letöltés … hol tart mennyivel tölt mennyit tölt mit tölt”*, *„ezt mindenhol ahol ilyen van”*).

Minden letöltés egy `DownloadMeter`-t kap folyamatjelzőnek. A mérő számolja a százalékot, a
sebességet és a hátralévő időt, ritkítja a küldést, és két helyre írhat:
- `card(emit, név)`: a képernyő sarkában álló kártya (`dl_progress` esemény, ui.html: `onDlProgress`),
  ablak és kattintás nélkül - az egyenkénti indításhoz tilos folyamatablakot nyitni;
- `task(emit, feladat)`: a már nyitott folyamatablak sávja (`task_progress`).

Egy letöltés szakaszai (`PHASES`): a nem mérhetők is ki vannak írva (`note`), különben a
kattintás és az első bájt között (Drive-jelszó, fájl-azonosító: mérve 4-5 mp) semmi nem látszik."""

# === AUTO-IMPORTS ===
import itertools
import logging
import time
# === /AUTO-IMPORTS ===

MB = 1048576
MIN_GAP_S = 0.4          # ennél sűrűbben nem küldünk (a letöltő 256 KB-onként hív)
SPEED_WINDOW_S = 3.0     # a kiírt sebesség az utolsó ennyi másodpercé, nem a teljes átlag

PHASES = {
    'check': '🔎 {}: megvan-e már a gépen...',
    'wait': '⏳ {}: várakozás egy másik letöltésre...',
    'connect': '🌐 {}: kapcsolódás...',
    'download': '⬇️ {} letöltése',
    'extract': '📦 {} kicsomagolása',
    'verify': '🔎 {}: a kicsomagolt fájlok ellenőrzése...',
}

_ids = itertools.count(1)


def _hu(value):
    return f'{value:.1f}'.replace('.', ',')


class DownloadMeter:
    """Hívható folyamatjelző: `meter(szakasz, kész, összes)`, ahol a szakasz 'download' (bájt, az
    összes lehet None) vagy 'extract' (fájldarab). `begin`: új csomag kezdődik; `note`: nem mérhető
    szakasz; `close`: vége (kötelező, `finally`-ben). Soha nem dob: a kijelzés hibája nem állíthatja
    meg a letöltést."""

    def __init__(self, name, sink, clock=time.monotonic):
        self.id = next(_ids)
        self.name = name
        self._fixed_name = bool(name)     # a hívó nevezte el: a csomag neve nem írja felül
        self._sink, self._clock = sink, clock
        self._idx = self._count = 0
        self._samples = []                # (idő, bájt): a sebességhez
        self._sent_at = None
        self._phase = ''
        self._t0 = None
        self._closed = False

    def begin(self, name, idx=1, count=1):
        if not self._fixed_name:
            self.name = name
        self._idx, self._count = (idx, count) if count > 1 else (0, 0)
        self._samples, self._t0, self._phase = [], None, ''

    def note(self, phase):
        self._send(phase, 0, 0)

    def __call__(self, phase, done, total):
        now = self._clock()
        if phase == 'download':
            self._sample(now, done)
        final = bool(total) and done >= total
        if phase == self._phase and not final and self._sent_at is not None and now - self._sent_at < MIN_GAP_S:
            return
        self._send(phase, done, total)
        if phase == 'download' and final:
            spent = now - self._t0
            logging.info(f"[LETOLTES] {self.name}: {_hu(done / MB)} MB, {_hu(spent)} mp"
                         + (f", {_hu(done / MB / spent)} MB/s" if spent > 0.1 else ''))

    def close(self):
        if not self._closed:
            self._closed = True
            self._emit({'active': False, 'id': self.id})

    def _sample(self, now, done):
        if self._t0 is None:
            self._t0 = now
        self._samples.append((now, done))
        # Az ablakból kiesettek közül a legfrissebb marad: ritka, nagy daraboknál (Drive-szkript,
        # 4 MB / ~8 mp) is van mihez mérni.
        while len(self._samples) > 2 and now - self._samples[1][0] >= SPEED_WINDOW_S:
            self._samples.pop(0)

    def _speed(self):
        if len(self._samples) < 2:
            return None
        (t0, b0), (t1, b1) = self._samples[0], self._samples[-1]
        return (b1 - b0) / (t1 - t0) if t1 - t0 >= 0.5 and b1 > b0 else None

    def _send(self, phase, done, total):
        self._phase, self._sent_at = phase, self._clock()
        speed = self._speed() if phase == 'download' else None
        self._emit({
            'active': True, 'id': self.id, 'name': self.name, 'phase': phase,
            'done': done, 'total': total or 0,
            'percent': int(done * 100 / total) if total else None,
            'speed': speed,
            'eta': (total - done) / speed if speed and total else None,
            'idx': self._idx, 'count': self._count})

    def _emit(self, payload):
        try:
            self._sink(payload)
        except Exception as e:
            logging.debug(f"[LETOLTES] A kijelzés hibára futott (a letöltés megy tovább): {e}")


def status_text(p, amount=True):
    """Egy állapot egy sorban (folyamatablak, CLI). `amount`: a MB-számláló is kerüljön bele (a
    folyamatablak külön jelvényben mutatja)."""
    text = PHASES[p['phase']].format(p['name'] or 'Program')
    if p['count']:
        icon, rest = text.split(' ', 1)
        text = f"{icon} {p['idx']}/{p['count']} · {rest}"
    if p['phase'] == 'download':
        if amount or not p['total']:
            text += f" · {_hu(p['done'] / MB)}" + (f" / {_hu(p['total'] / MB)}" if p['total'] else '') + ' MB'
        if p['speed']:
            text += f" · {_hu(p['speed'] / MB)} MB/s"
    return text


def task_sink(emit, task_name):
    """A mérő állapota a nyitott folyamatablak sávjára."""
    def sink(p):
        if not p['active']:
            return
        data = {'task': task_name, 'status': status_text(p, amount=False)}
        if p['total']:
            data.update(current=p['done'], total=p['total'])
            if p['phase'] == 'download':
                data['unit'] = 'bytes'     # a folyamatablak ebből tudja, hogy nem „lépés”
        else:
            data['indeterminate'] = True
        emit('task_progress', data)
    return sink


def card(emit, name):
    """Folyamatjelző a sarokban álló letöltés-kártyára."""
    return DownloadMeter(name, lambda p: emit('dl_progress', p))


def task(emit, task_name, name=''):
    """Folyamatjelző egy futó folyamatablakba; név nélkül a csomagok neve látszik."""
    return DownloadMeter(name, task_sink(emit, task_name))


def begin(progress, name, idx=1, count=1):
    """`begin` a folyamatjelzőn, ha ismeri (egy sima függvény is lehet folyamatjelző)."""
    if hasattr(progress, 'begin'):
        progress.begin(name, idx, count)


def note(progress, phase):
    if hasattr(progress, 'note'):
        progress.note(phase)


def copy_stream(src, dst, progress=None, total=None, chunk=262144):
    """`shutil.copyfileobj` haladásjelzéssel: `progress(kész, összes)`. Visszatér a bájtok számával."""
    done = 0
    while True:
        data = src.read(chunk)
        if not data:
            return done
        dst.write(data)
        done += len(data)
        if progress:
            progress(done, total)
