"""A driver-alkalmazások (Microsoft Store) folyamatsávja, 2026-12-23, explicit user decision:
„lenne az ablakon belül egy kis progress bar ami 1-100% ig megy … real time latom h mennyi a
letoltesi sebesseg hanyadik appnal tart … es csak utana lenne kész a fix".

A Store telepítési sorát egy külön, csak olvasó PowerShell figyeli (`StoreQueueMonitor`); a
telepítés útja (winget, tartalékként AppInstallManager) változatlan. Itt a figyelő sorait a teszt
adja, PowerShell nem indul."""

import contextlib
import logging
import subprocess
import sys
import types
import unittest
from unittest import mock

from app import storeapps_core as sc
from app.gui import autofix as af
from tests.test_clock import _ChainCase, _LastLeg

RTK = 'RealtekSemiconductorCorp.RealtekAudioControl_dt26b99r8h8gj'
DOLBY = 'DolbyLaboratories.DolbyAudioPremium_rz1tebttyb220'
MB = 1024 * 1024


@contextlib.contextmanager
def quiet():
    prev = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        yield
    finally:
        logging.disable(prev)


def rec(pfn=RTK, pid='9P2B8MCSVPLN', state='Downloading', pct=0, done=0, size=0):
    return {'pfn': pfn.lower(), 'pid': pid.upper(), 'state': state, 'pct': pct, 'bytes': done, 'size': size}


class QueueLineTest(unittest.TestCase):
    def test_a_sor_minden_mezoje(self):
        self.assertEqual(sc.parse_queue_line(f'Q|{RTK}|9P2B8MCSVPLN|Downloading|42|8388608|20971520'),
                         rec(pct=42, done=8 * MB, size=20 * MB))

    def test_serult_sor_nem_dob(self):
        for s in ('', 'Q|a|b', 'Q|a|b|Downloading|x|y|z', 'hiba: valami', 'T|123'):
            self.assertIsNone(sc.parse_queue_line(s))

    def test_a_figyelo_szkript_csak_olvas(self):
        ps = sc.build_store_queue_ps(4242)
        for tiltott in ('StartAppInstall', 'StartProductInstall', 'SearchForAllUpdates', 'UpdateAppBy',
                        '.Cancel(', '.Pause(', '.Restart(', 'Remove-'):
            self.assertNotIn(tiltott, ps)
        self.assertIn('AppInstallItems', ps)
        self.assertIn('BytesDownloaded', ps)
        self.assertIn('4242', ps)       # a program kilépése után magától leáll

    @unittest.skipUnless(sys.platform == 'win32', 'csak Windowson')
    def test_a_generalt_powershell_ertelmezheto(self):
        ps = sc.build_store_queue_ps(1)
        chk = ("$e=$null; [void][System.Management.Automation.PSParser]::Tokenize([Console]::In.ReadToEnd(),"
               "[ref]$e); 'HIBA=' + $e.Count")
        out = subprocess.run(['powershell', '-NoProfile', '-Command', chk], input=ps, capture_output=True,
                             text=True, timeout=60).stdout
        self.assertIn('HIBA=0', out)


class ProgressMathTest(unittest.TestCase):
    def setUp(self):
        self.out = []
        self.p = sc.StoreProgress(self.out.append)

    def test_a_teljes_szazalek_az_osszes_alkalmazasra_szol(self):
        self.p.begin(4)
        self.p.app(1, 'Realtek Audio Control', RTK, '9P2B8MCSVPLN')
        self.p.tick(0, [rec(pct=50, done=10 * MB, size=20 * MB)])
        self.assertEqual((self.out[-1]['pct'], self.out[-1]['idx'], self.out[-1]['total']), (12, 1, 4))
        self.p.app_done()
        self.p.app(2, 'Dolby', DOLBY, 'X')
        self.assertEqual((self.out[-1]['pct'], self.out[-1]['idx'], self.out[-1]['name']), (25, 2, 'Dolby'))

    def test_sebesseg_a_letoltott_bajtokbol(self):
        self.p.begin(1)
        self.p.app(1, 'Realtek', RTK, '9P2B8MCSVPLN')
        for i in range(4):
            self.p.tick(i * 1000, [rec(pct=10 * i, done=i * 5 * MB, size=60 * MB)])
        last = self.out[-1]
        self.assertEqual(last['speed'], 5 * MB)
        self.assertEqual((last['bytes'], last['size']), (15 * MB, 60 * MB))
        self.assertEqual(last['state'], 'letöltés')

    def test_megallt_letoltesnel_nem_marad_kint_a_regi_sebesseg(self):
        self.p.begin(1)
        self.p.app(1, 'Realtek', RTK, '9P2B8MCSVPLN')
        for i in range(3):
            self.p.tick(i * 1000, [rec(done=i * 5 * MB, size=60 * MB)])
        for i in range(3, 12):
            self.p.tick(i * 1000, [rec(done=10 * MB, size=60 * MB)])
        self.assertEqual(self.out[-1]['speed'], 0)

    def test_telepites_kozben_nincs_sebesseg(self):
        self.p.begin(1)
        self.p.app(1, 'Realtek', RTK, '9P2B8MCSVPLN')
        self.p.tick(0, [rec(done=1 * MB, size=60 * MB)])
        self.p.tick(1000, [rec(state='Installing', pct=90, done=60 * MB, size=60 * MB)])
        self.assertIsNone(self.out[-1]['speed'])
        self.assertEqual(self.out[-1]['state'], 'telepítés')

    def test_sosem_lep_vissza_es_a_vege_elott_nem_100(self):
        self.p.begin(1)
        self.p.app(1, 'Realtek', RTK, '9P2B8MCSVPLN')
        for i, pct in enumerate((10, 60, 0, 30, 100)):
            self.p.tick(i * 1000, [rec(pct=pct)])
        sav = [o['pct'] for o in self.out]
        self.assertEqual(sav, sorted(sav))
        self.assertLess(sav[-1], 100)
        self.p.finish(1, [])
        self.assertEqual((self.out[-1]['pct'], self.out[-1]['done']), (100, True))

    def test_mas_alkalmazas_a_sorban_nem_szamit(self):
        self.p.begin(2)
        self.p.app(1, 'Realtek', RTK, '9P2B8MCSVPLN')
        self.p.tick(0, [rec(pfn='Microsoft.XboxApp_8wekyb3d8bbwe', pid='ZZ', pct=80, done=MB, size=MB)])
        self.assertEqual((self.out[-1]['pct'], self.out[-1]['speed']), (1, None))

    def test_a_valtozatlan_allapotot_nem_kuldi_ujra(self):
        self.p.begin(1)
        self.p.app(1, 'Realtek', RTK, '9P2B8MCSVPLN')
        for i in range(30):
            self.p.tick(i * 1000, [rec(state='Pending')])
        self.assertLess(len(self.out), 5)


class _Monitor:
    """A figyelő csonkja: `sor` = az egymás utáni lekérdezések állapota (None = már nincs a sorban)."""

    def __init__(self, sor):
        self.sor, self.on_tick, self.stopped = list(sor), None, False

    def __call__(self, on_tick):
        self.on_tick = on_tick
        return self

    def start(self):
        pass

    def stop(self):
        self.stopped = True

    def item(self, pfn, pid):
        r = self.sor[0] if self.sor else None
        if len(self.sor) > 1:
            self.sor.pop(0)
        return r


class SyncTest(unittest.TestCase):
    """A teljes szinkron: két kért alkalmazás, az egyik fent van, a másik hiányzik."""

    def run_sync(self, winget, after, monitor=None, before=None, fallback=('fail', 'Error 0x80070002'),
                 lookup=None):
        log, prog = [], []
        req = {p.lower(): {'pfn': p, 'min_version': '1.0.0.0', 'infs': ['oem2.inf']} for p in (RTK, DOLBY)}
        ids = {RTK: ('9P2B8MCSVPLN', 'Realtek Audio Control'), DOLBY: ('9NBLGGH4', 'Dolby Audio Premium')}
        lista = [before if before is not None else {DOLBY.lower(): '3.0.0.0'}, after]
        with mock.patch.object(sc, 'collect_required_store_apps', return_value=req), \
                mock.patch.object(sc, 'installed_store_apps', side_effect=lambda run: lista.pop(0)), \
                mock.patch.object(sc, 'lookup_store_product', side_effect=lookup or (lambda pfn, f: ids[pfn])), \
                mock.patch.object(sc, 'install_via_winget', side_effect=winget), \
                mock.patch.object(sc, 'install_via_appinstaller', return_value=fallback) as api, \
                mock.patch.object(sc.time, 'sleep'), quiet():
            rep = sc.sync_driver_store_apps(lambda *a, **k: None, log.append, ['oem2.inf'], None,
                                            on_progress=prog.append, monitor_factory=monitor)
        return rep, log, prog, api

    def test_a_felulet_vegig_latja_hol_tart(self):
        ok = {RTK.lower(): '2.0.0.0', DOLBY.lower(): '3.0.0.0'}
        rep, _log, prog, _api = self.run_sync(lambda run, pid: ('ok', ''), ok, _Monitor([None]))
        self.assertEqual({(p['idx'], p['total']) for p in prog if p['idx']}, {(1, 2), (2, 2)})
        self.assertEqual((prog[-1]['pct'], prog[-1]['done'], prog[-1]['ok'], prog[-1]['failed']),
                         (100, True, 2, []))
        self.assertEqual(len(rep['installed']), 1)

    def test_a_vegen_a_hianyzot_megnevezi(self):
        _rep, _log, prog, _api = self.run_sync(lambda run, pid: ('fail', 'rc=5'), {DOLBY.lower(): '3.0.0.0'},
                                               _Monitor([None]))
        self.assertEqual((prog[-1]['ok'], prog[-1]['failed']), (1, ['Realtek Audio Control']))

    def test_ami_meg_toltodik_azt_kivarja(self):
        """A winget 10 perc után feladja, de a Store a háttérben tovább tölt: nem indítunk mellé
        második telepítést, hanem megvárjuk."""
        mon = _Monitor([rec(pct=40, done=4 * MB), rec(pct=70, done=7 * MB), rec(state='Installing', pct=95), None])
        ok = {RTK.lower(): '2.0.0.0', DOLBY.lower(): '3.0.0.0'}
        rep, log, _prog, api = self.run_sync(lambda run, pid: ('fail', 'rc=124') if pid == '9P2B8MCSVPLN' else ('ok', ''),
                                             ok, mon)
        api.assert_not_called()
        self.assertEqual([e['pfn'] for e in rep['installed']], [RTK])
        self.assertTrue(any('tovább' in s for s in log))
        self.assertTrue(mon.stopped)

    def test_a_beragadt_letoltest_nem_varja_orokke(self):
        mon = _Monitor([rec(state='Pending')])
        ora = iter(range(0, 10 ** 7, 30))
        with mock.patch.object(sc.time, 'monotonic', side_effect=lambda: next(ora)):
            rep, log, _prog, _api = self.run_sync(lambda run, pid: ('fail', 'rc=124'), {DOLBY.lower(): '3.0.0.0'}, mon)
        self.assertEqual([e['pfn'] for e in rep['failed']], [RTK])

    def test_a_figyelo_hibaja_nem_viszi_el_a_telepitest(self):
        def rossz(_on_tick):
            raise OSError('nem indul')
        ok = {RTK.lower(): '2.0.0.0', DOLBY.lower(): '3.0.0.0'}
        rep, _log, prog, _api = self.run_sync(lambda run, pid: ('ok', ''), ok, rossz)
        self.assertEqual(len(rep['installed']) + len(rep['ok']), 2)
        self.assertEqual(prog[-1]['pct'], 100)

    def test_elbukott_kereses_nem_nincs_ilyen_alkalmazas(self):
        """3. elv: ha a Store katalógusa nem válaszolt, nem állítjuk, hogy nincs benne."""
        _rep, log, _prog, _api = self.run_sync(lambda run, pid: ('ok', ''), {DOLBY.lower(): '3.0.0.0'}, _Monitor([None]),
                                               lookup=lambda pfn, f: (None, None))
        sor = next(s for s in log if 'Realtek' in s)
        self.assertIn('nem válaszolt', sor)
        self.assertNotIn('nem található', sor)


class LookupTest(unittest.TestCase):
    def test_halozati_hibara_ujraprobal_es_kulon_jelzi(self):
        valasz = [OSError('getaddrinfo failed'),
                  '{"Products":[{"ProductId":"9P2B8MCSVPLN","LocalizedProperties":[{"ProductTitle":"Realtek"}]}]}']

        def fetch(_url):
            v = valasz.pop(0)
            if isinstance(v, Exception):
                raise v
            return v
        with mock.patch.object(sc.time, 'sleep'), quiet():
            self.assertEqual(sc.lookup_store_product(RTK, fetch), ('9P2B8MCSVPLN', 'Realtek'))
            self.assertEqual(sc.lookup_store_product(RTK, mock.Mock(side_effect=OSError('x'))), (None, None))
            self.assertEqual(sc.lookup_store_product(RTK, lambda u: '{"Products":[]}'), (None, ''))


class _OrderLeg(_LastLeg):
    store_report = None

    def _sync_driver_store_apps(self, task_id, update_all=False):
        self.__dict__.setdefault('sorrend', []).append('store')
        return self.store_report

    def _emit_autofix_summary(self, chain_total, **kw):
        self.__dict__.setdefault('sorrend', []).append('osszefoglalo')


class FixWaitsForStoreTest(_ChainCase):
    """A fix csak a driver-alkalmazások UTÁN mondja ki, hogy kész."""

    def close(self, report):
        class Leg(_OrderLeg):
            store_report = report
        c = self.chain(('ok', 0.0), cls=Leg, resume_mode=True, no_wu_pause=False)
        c._autofix_stats_set('settle_done', True)
        c._autofix_stats_set('rebind_done', True)
        self.pause.return_value = '2036-11-21T10:00:00Z'
        with mock.patch.object(af.dupdrivers_core, 'auto_cleanup_duplicates'):
            c.run_autofix()
        return c

    def vege(self, c):
        return next(d for ev, d in reversed(c.emitted) if ev == 'task_complete')

    def test_elobb_az_alkalmazasok_utana_az_osszefoglalo(self):
        c = self.close({'required': [], 'failed': [], 'ok': [], 'installed': [], 'unverified': False})
        self.assertEqual(c.sorrend, ['store', 'osszefoglalo'])
        self.assertEqual(self.vege(c)['status'], 'Teljesen befejezve')

    def test_hianyzo_alkalmazasnal_nem_hibatlan(self):
        c = self.close({'required': [{}], 'failed': [{'title': 'Realtek Audio Control'}], 'ok': [],
                        'installed': [], 'unverified': False})
        self.assertIn('Realtek Audio Control', self.vege(c)['status'])
        szoveg = '\n'.join(str(d.get('log')) for ev, d in c.emitted if ev == 'task_progress')
        self.assertNotIn('SIKERESEN BEFEJEZŐDÖTT', szoveg)


class GuiWiringTest(unittest.TestCase):
    def test_a_felulet_megkapja_a_savot(self):
        from app.gui.storeapps import GuiStoreAppsMixin

        class G(GuiStoreAppsMixin):
            target_os_path = None

            def __init__(self):
                self.events = []

            def emit(self, ev, d=None):
                self.events.append((ev, d))

            _run = _check_cancel = lambda self, *a, **k: None
            _driver_infs_for_store_apps = lambda self, *a: {'oem2.inf'}
            _store_present_hwids = lambda self, **k: None

        def fake(run, log, infs, fetch, **kw):
            kw['on_progress']({'pct': 42, 'idx': 1, 'total': 2})
            self.assertIs(kw['monitor_factory'], sc.StoreQueueMonitor)
            return {'required': [], 'ok': [], 'installed': [], 'failed': [], 'unverified': False}
        g = G()
        with mock.patch.object(sc, 'sync_driver_store_apps', side_effect=fake), quiet():
            g._sync_driver_store_apps('autofix')
        self.assertIn(('store_progress', {'pct': 42, 'idx': 1, 'total': 2, 'task': 'autofix'}), g.events)

    def test_a_masodpercenkenti_allapot_nem_tolti_a_naplot(self):
        from app.gui.base import GuiBaseMixin
        b = types.SimpleNamespace(_window=None)
        with self.assertNoLogs(level='DEBUG'):
            GuiBaseMixin.emit(b, 'store_progress', {'pct': 5, 'state': 'letöltés'})


if __name__ == '__main__':
    unittest.main()
