"""Az „Operációs rendszer” nézet átnézése (2026-12-29): elhalasztott WU-befejezés, catroot2,
BitLocker minden meghajtón, energiaséma visszaolvasva és vissza, licenc-állapot, Office-eltávolítás
a Microsoft eszköze nélkül, block.bat. Hálózat, registry és valódi művelet nélkül."""
import json
import logging
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from types import SimpleNamespace
from unittest import mock

from app import (bitlocker_core as bl, blockscript_core as bs, powerplan_core as pp, winact_core as wa,
                 wusettings_core as wc)
from app.gui import bitlocker as gbl, powerplan as gpp, winact as gwa, wu as guiwu

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(os.path.dirname(HERE), 'ui.html')


def _res(out='', rc=0, err=''):
    return SimpleNamespace(stdout=out, stderr=err, returncode=rc)


class Quiet(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.tmp = tempfile.mkdtemp(prefix='dv_os_')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def patch(self, obj, name, val):
        p = mock.patch.object(obj, name, val)
        p.start()
        self.addCleanup(p.stop)


class Api(guiwu.GuiWuMixin, gbl.GuiBitlockerMixin, gpp.GuiPowerPlanMixin, gwa.GuiWinActMixin):
    target_os_path = None

    def __init__(self, run=None):
        self.events, self.cmds, self._cancel_flag = [], [], False
        self._fake = run

    def emit(self, ev, data=None):
        self.events.append((ev, data or {}))

    def _run(self, cmd, **k):
        self.cmds.append(cmd)
        return self._fake(cmd, **k) if self._fake else _res(f'ARGS={guiwu.WU_FINISH_FLAG}\n')

    def _safe_thread(self, name, fn):
        fn()

    def last(self):
        return [d.get('status') for e, d in self.events if e == 'task_complete'][-1]

    def text(self):
        return '\n'.join(str(d.get('log') or d.get('message') or '') for _, d in self.events)


REP = {'services_ok': True, 'problems': [], 'cache': {'ok': True}, 'reboot_reasons': [], 'carry': [],
       'catroot2_failed': None}


class WuPendingTest(Quiet):
    """Egy elhalasztott újraindítás után megnyomott másik gomb: a régi kérés nem írhatja vissza magát."""

    def setUp(self):
        super().setUp()
        self.patch(wc, '_pending_path', lambda: os.path.join(self.tmp, 'wu_pending.json'))
        self.patch(wc, 'wu_reboot_flags', lambda: [])
        self.patch(wc, 'read_effective_state', lambda: None)
        self.patch(guiwu.time, 'sleep', lambda s: None)
        self.state = {'paused_until': None, 'exclude_drivers': False}
        self.patch(wc, 'desired_state', lambda: dict(self.state))

    def test_az_ujabb_gomb_felulirja_a_varakozo_kerest(self):
        wc.save_pending('10 év szünet', {'paused_until': '2036-12-26T10:00:00Z', 'exclude_drivers': True},
                        carry=['a DISM nem sikerült'])
        Api()._wu_conclude('resume_wu', 'WU szüneteltetés feloldása', dict(REP), finishing=False)
        p = wc.load_pending()
        self.assertIsNotNone(p, 'a félbemaradt újraindítás befejezése nem veszhet el')
        self.assertIsNone(p['paused_until'])
        self.assertFalse(p['exclude_drivers'])
        self.assertEqual(p['carry'], ['a DISM nem sikerült'])

    def test_a_hatralevo_ujrainditast_kimondja(self):
        wc.save_pending('X', {'paused_until': None, 'exclude_drivers': True})
        w = Api()
        w._wu_conclude('resume_wu', 'Y', dict(REP), finishing=False)
        self.assertIn('újraindítás', w.last())

    def test_varakozo_keres_nelkul_nem_keletkezik(self):
        w = Api()
        w._wu_conclude('resume_wu', 'Y', dict(REP), finishing=False)
        self.assertIsNone(wc.load_pending())
        self.assertTrue(w.last().startswith('✅'))

    def test_ket_elhalasztott_gomb_hibaja_osszeadodik(self):
        w = Api()
        w._cancel_flag = True
        why = dict(REP, reboot_reasons=['winsock'])
        w._wu_conclude('fix_win11_upgrade', 'A', dict(why, carry=['a DISM nem sikerült'], catroot2_failed=True),
                       finishing=False)
        w._wu_conclude('pause_wu', 'B', dict(why, carry=['a winsock reset nem sikerült']), finishing=False)
        p = wc.load_pending()
        self.assertEqual(p['carry'], ['a DISM nem sikerült', 'a winsock reset nem sikerült'])
        self.assertTrue(p['catroot2'])

    def test_a_kozben_sikerult_teljes_reset_torli_a_regi_hibat(self):
        wc.save_pending('A', self.state, carry=['a DISM nem sikerült', wc.WINSOCK_FAILED], catroot2=True)
        wc.save_pending('B', self.state, carry=[], catroot2=False)          # teljes reset, minden sikerült
        self.assertEqual((wc.load_pending()['carry'], wc.load_pending()['catroot2']), (['a DISM nem sikerült'], False))

    def test_a_fix_eldobja_a_varakozo_kerest(self):
        wc.save_pending('X', {'paused_until': None, 'exclude_drivers': False})
        w = Api()
        w._wu_drop_pending('az 1 kattintásos fix indul')
        self.assertIsNone(wc.load_pending())
        self.assertTrue(any('Unregister-ScheduledTask' in str(c) and guiwu.WU_FINISH_TASK in str(c) for c in w.cmds))
        w.cmds.clear()
        w._wu_drop_pending('újra')
        self.assertEqual(w.cmds, [], 'várakozó kérés nélkül nem indít semmit')

    def test_a_fix_az_elso_ujrainditas_elott_eldobja(self):
        src = open(os.path.join(os.path.dirname(HERE), 'app', 'gui', 'autofix.py'), encoding='utf-8').read()
        body = src[src.index('    def run_autofix('):]
        self.assertLess(body.index('_wu_drop_pending('), body.index('self._autofix_clock_gate('),
                        'a két bejelentkezéskori feladat egyszerre indulna, és az egyik „már fut”-tal kilép')


class WuFullResetTest(Quiet):
    def setUp(self):
        super().setUp()
        self.sys32 = os.path.join(self.tmp, 'System32')
        os.makedirs(os.path.join(self.sys32, 'catroot2'))
        mock_env = mock.patch.dict(os.environ, {'SYSTEMROOT': self.tmp})
        mock_env.start()
        self.addCleanup(mock_env.stop)
        self.patch(wc, 'purge_software_distribution',
                   lambda run, root=None: {'ok': True, 'moved': 1, 'locked': [], 'bg_delete': True})
        self.patch(wc.time, 'sleep', lambda s: None)
        self.cmds, self.logs, self.dll_rc, self.winsock_rc = [], [], {}, 0

    def run_(self, cmd, **k):
        txt = cmd if isinstance(cmd, str) else ' '.join(map(str, cmd))
        self.cmds.append(txt)
        if 'Stop-Service' in txt:
            return _res('STOP|cryptsvc|OK\nDEPS|AppIDSvc')
        if 'Start-Service' in txt:
            return _res('\n'.join(f'START|{n}|Running' for n in ('cryptsvc', 'bits', 'wuauserv', 'UsoSvc', 'AppIDSvc')))
        if txt.startswith('regsvr32'):
            return _res(rc=next((v for k_, v in self.dll_rc.items() if k_ in txt), 0))
        return _res(rc=self.winsock_rc if 'winsock' in txt else 0)

    def go(self, **k):
        return wc.repair_wu(self.run_, self.logs.append, **k)

    def test_a_kozben_ujraindult_cryptsvc_miatt_ujraprobalja(self):
        real, tries = os.rename, []

        def rename(a, b):
            tries.append(a)
            if len(tries) == 1:
                raise PermissionError(13, 'A hozzáférés megtagadva', a, 5, b)
            return real(a, b)
        with mock.patch.object(wc.os, 'rename', rename):
            rep = self.go(full_reset=True)
        self.assertEqual(len(tries), 2)
        self.assertEqual(rep['problems'], [])
        self.assertFalse(rep['catroot2_failed'])
        # közvetlenül az átnevezés előtt újra le kell állítani: magától visszaindul
        self.assertGreaterEqual(sum("'cryptsvc'" in c and 'Stop-Service' in c for c in self.cmds), 2)

    def test_a_bennmaradt_regi_mentes_nem_akadalyozza(self):
        os.makedirs(os.path.join(self.sys32, 'catroot2.bak'))
        with mock.patch.object(wc.shutil, 'rmtree', lambda *a, **k: None):     # nem törölhető
            rep = self.go(full_reset=True)
        self.assertEqual(rep['problems'], [])
        self.assertFalse(os.path.exists(os.path.join(self.sys32, 'catroot2')))

    def test_a_regi_mentesek_nem_gyulnek(self):
        for n in ('catroot2.bak', 'catroot2.bak2'):
            os.makedirs(os.path.join(self.sys32, n))
        self.go(full_reset=True)
        self.assertEqual(sorted(os.listdir(self.sys32)), ['catroot2.bak'])

    def test_bukott_catroot2_az_ujrainditas_utan_ujra_sorra_kerul(self):
        self.patch(wc, '_pending_path', lambda: os.path.join(self.tmp, 'wu_pending.json'))
        self.patch(wc, 'wu_reboot_flags', lambda: [])
        self.patch(wc, 'read_effective_state', lambda: None)
        self.patch(wc, 'desired_state', lambda: {'paused_until': None, 'exclude_drivers': False})
        self.patch(wc, 'reassert_pending', lambda *a: True)
        self.patch(guiwu.time, 'sleep', lambda s: None)
        w = Api(self.run_)
        w._wu_register_finish = lambda: True
        with mock.patch.object(wc.os, 'rename', side_effect=PermissionError(13, 'x', 'a', 5, 'b')):
            w._wu_action('restart_wu', 'X', lambda log: (True, 'ok'), full_reset=True)
        self.assertTrue(wc.load_pending()['catroot2'])
        w.finish_wu_after_reboot()                                # most már átnevezhető
        self.assertFalse(os.path.exists(os.path.join(self.sys32, 'catroot2')))
        self.assertTrue(w.last().startswith('✅'), w.last())
        self.assertFalse(any('regsvr32' in c or 'winsock' in c for c in self.cmds[-6:]),
                         'a befejezés nem csinál új teljes resetet')

    def test_ujrainditas_utan_is_bukott_catroot2_nem_kesz(self):
        self.patch(wc, '_pending_path', lambda: os.path.join(self.tmp, 'wu_pending.json'))
        self.patch(wc, 'wu_reboot_flags', lambda: [])
        self.patch(wc, 'read_effective_state', lambda: None)
        self.patch(wc, 'desired_state', lambda: {'paused_until': None, 'exclude_drivers': False})
        self.patch(wc, 'reassert_pending', lambda *a: True)
        wc.save_pending('X', wc.desired_state(), catroot2=True)
        w = Api(self.run_)
        with mock.patch.object(wc.os, 'rename', side_effect=PermissionError(13, 'x', 'a', 5, 'b')):
            w.finish_wu_after_reboot()
        self.assertTrue(w.last().startswith('⚠️'), w.last())
        self.assertIn('catroot2', w.last())

    def test_bukott_winsock_atmegy_az_ujrainditason(self):
        self.winsock_rc = 1
        rep = self.go(full_reset=True)
        self.assertTrue(any('winsock' in c for c in rep['carry']))

    def test_a_dll_sor_az_igazat_mondja(self):
        for n in ('wuaueng.dll', 'wuapi.dll', 'wups.dll'):
            open(os.path.join(self.sys32, n), 'w').close()
        self.dll_rc = {'wuaueng': 4, 'wups.dll': 5}
        self.go(full_reset=True)
        line = next(l for l in self.logs if 'DLL' in l)
        self.assertIn('1 újraregisztrálva', line)
        self.assertIn('wups.dll', line)
        self.assertNotIn('✅', line)


def _vol(mount='C:', typ=0, status=1, prot=1, lock=0, pct=100, auto='', stored='', gb=476):
    return f'VOL|{mount}|{typ}|{status}|{prot}|{lock}|{pct}|{auto}|{stored}|{gb}'


class BitLockerStatusTest(Quiet):
    def st(self, *lines, rc=0):
        return bl.get_bitlocker_status(lambda *a, **k: _res('\n'.join(lines), rc))

    def test_felfuggesztett_vedelem_nem_aktiv(self):
        # Új laptop helyi fiókkal: titkosított, de a kulcs nyíltan a lemezen van.
        s = self.st(_vol(prot=0), 'VEGE')
        v = s['volumes'][0]
        self.assertEqual(v['state'], 'suspended')
        self.assertNotIn('aktív', v['text'].lower())
        self.assertTrue(v['can_disable'])

    def test_az_adatmeghajto_is_latszik(self):
        s = self.st(_vol(status=0, prot=0, pct=0), _vol('D:', 1), 'VEGE')
        self.assertEqual([(v['mount'], v['state']) for v in s['volumes']], [('C:', 'off'), ('D:', 'on')])
        self.assertIn('D:', s['status'])
        self.assertEqual(s['color'], 'warning')

    def test_a_zarolt_meghajto_nem_kikapcsolt(self):
        # Zárolt kötetnél a Windows nem ad állapotot: az üres mező nem 0 (= nincs titkosítva).
        v = self.st(_vol(status=0, prot=0, pct=0), _vol('E:', 1, status='', prot=2, lock=1, pct=''), 'VEGE')['volumes'][1]
        self.assertEqual(v['state'], 'locked')
        self.assertFalse(v['can_disable'])

    def test_dekodolas_a_hatralevot_mondja(self):
        s = self.st(_vol(status=3, prot=0, pct=63), 'VEGE')
        self.assertIn('63', s['volumes'][0]['text'])
        self.assertTrue(s['busy'])
        self.assertEqual(s['percent'], 63)

    def test_nincs_valasz_nem_kikapcsolt(self):
        for lines in ((), ('HIBA|Access denied', 'VEGE')):
            s = self.st(*lines)
            self.assertEqual(s['color'], 'unknown')
            self.assertNotIn('Nincs titkosítva', s['status'])
        self.assertIn('Access denied', s['status'])

    def test_betujel_nelkuli_titkositatlan_kotet_kimarad(self):
        s = self.st(_vol(status=0, prot=0, pct=0), _vol('\\\\?\\Volume{ab}\\', 1, status=0, prot=0, pct=0), 'VEGE')
        self.assertEqual(len(s['volumes']), 1)

    def test_a_valodi_powershell_ertelmezi(self):
        # A Windows PowerShell futtatja a VALÓDI szkriptet egy csonkolt Get-BitLockerVolume-mal.
        ps = shutil.which('powershell')
        if not ps:
            self.skipTest('nincs PowerShell')
        stub = ("function Get-BitLockerVolume { [CmdletBinding()] param($MountPoint) "
                "[pscustomobject]@{MountPoint='C:';VolumeType=0;VolumeStatus=1;ProtectionStatus=1;LockStatus=0;"
                "EncryptionPercentage=100;AutoUnlockEnabled=$null;AutoUnlockKeyStored=$true;CapacityGB=475.7}; "
                "[pscustomobject]@{MountPoint='E:';VolumeType=1;VolumeStatus=$null;ProtectionStatus=2;LockStatus=1;"
                "EncryptionPercentage=$null;AutoUnlockEnabled=$null;AutoUnlockKeyStored=$null;CapacityGB=0}; "
                "Write-Error 'kartyaolvaso' };\n")
        out = subprocess.run([ps, '-NoProfile', '-Command', stub + bl.BITLOCKER_STATUS_PS], capture_output=True,
                             text=True, encoding='utf-8', timeout=60).stdout
        s = bl.get_bitlocker_status(lambda *a, **k: _res(out))
        self.assertEqual([(v['mount'], v['state']) for v in s['volumes']], [('C:', 'on'), ('E:', 'locked')], out)
        self.assertTrue(s['volumes'][0]['auto_keys'])


class BitLockerDisableTest(Quiet):
    def go(self, states, mount=None, rc=0):
        """states: a sorban visszaolvasott állapotok; visszaadja (eredmény, kiadott parancsok)."""
        it, cmds = iter(states), []

        def run(cmd, **k):
            txt = cmd[-1]
            if 'Disable-BitLocker' in txt or 'Clear-BitLockerAutoUnlock' in txt:
                cmds.append(txt)
                return _res(rc=rc, err='hiba' if rc else '')
            return _res(next(it) + '\nVEGE')
        return bl.disable_bitlocker(run, mount), cmds

    def test_elindult_dekodolas(self):
        (ok, why), cmds = self.go([_vol(), _vol(status=3, prot=0, pct=99)])
        self.assertEqual((ok, why), (True, ''))
        self.assertIn("'C:'", cmds[0])

    def test_valtozatlan_allapot_nem_siker(self):
        (ok, why), _ = self.go([_vol(), _vol()])
        self.assertFalse(ok)
        self.assertIn('nem változott', why)

    def test_masik_meghajto_is_kikapcsolhato(self):
        c = _vol(status=0, prot=0, pct=0)
        (ok, _), cmds = self.go([c + '\n' + _vol('D:', 1), c + '\n' + _vol('D:', 1, status=3)], 'D:')
        self.assertTrue(ok)
        self.assertIn("'D:'", cmds[0])

    def test_elobb_az_adatmeghajto(self):
        # A Disable-BitLocker a C:-n megtagadná: a D: automatikus feloldó-kulcsa rajta van. A kulcsot
        # törölni TILOS (a D: a helyreállítási kulcsát kérné) - a sorrendet mondjuk ki.
        (ok, why), cmds = self.go([_vol(stored=1) + '\n' + _vol('D:', 1, auto=1)])
        self.assertFalse(ok)
        self.assertIn('D:', why)
        self.assertEqual(cmds, [])

    def test_meg_dekodolo_adatmeghajtonal_is_var(self):
        (ok, _), cmds = self.go([_vol(stored=1) + '\n' + _vol('D:', 1, status=3, prot=0, pct=40, auto=1)])
        self.assertFalse(ok)
        self.assertEqual(cmds, [])

    def test_arva_kulcsot_torli_es_kikapcsol(self):
        (ok, _), cmds = self.go([_vol(stored=1) + '\n' + _vol('D:', 1, status=0, prot=0, pct=0),
                                 _vol(status=3, prot=0, pct=99)])
        self.assertTrue(ok)
        self.assertIn('Clear-BitLockerAutoUnlock', cmds[0])
        self.assertIn('Disable-BitLocker', cmds[-1])

    def test_nem_letezo_meghajto_es_rossz_parameter(self):
        for m in ("Z:", "C:'; Remove-Item x", 'C'):
            (ok, _), cmds = self.go([_vol()], m)
            self.assertFalse(ok, m)
            self.assertEqual(cmds, [])

    def test_a_gomb_a_meghajtot_adja_at(self):
        w = Api()
        with mock.patch.object(gbl.bitlocker_core, 'disable_bitlocker', return_value=(True, '')) as d, \
                mock.patch.object(gbl.bitlocker_core, 'get_bitlocker_status', return_value={'status': 'x'}), \
                mock.patch.object(gbl.time, 'sleep', lambda s: None):
            w.disable_bitlocker('D:')
        self.assertEqual(d.call_args[0][1], 'D:')
        self.assertIn('D:', w.last())


class BitLockerCliTest(Quiet):
    """A CLI ugyanazt a listát mutatja, és azt a meghajtót kapcsolja ki, amit kiválasztottak."""

    def go(self, *lines, pick=None, yes=True):
        from app.cli import menu
        off, said = [], []
        ui = SimpleNamespace(kv=lambda k, v: said.append(f'{k} {v}'), warn=said.append, info=said.append,
                             menu=lambda items, **k: (said.extend(i[1] for i in items), pick)[1],
                             confirm=lambda q, d: (said.append(q), yes)[1])
        api = SimpleNamespace(get_bitlocker_status=lambda: bl.get_bitlocker_status(lambda *a, **k: _res('\n'.join(lines))),
                              disable_bitlocker=off.append)
        with mock.patch.object(menu, 'ui', ui):
            menu._bitlocker_flow(api)
        return off, '\n'.join(said)

    def test_valasztott_meghajto(self):
        off, said = self.go(_vol(), _vol('D:', 1), 'VEGE', pick='2')
        self.assertEqual(off, ['D:'])
        self.assertIn('D:', said)
        self.assertEqual(self.go(_vol(), _vol('D:', 1), 'VEGE', pick='0')[0], [])
        self.assertEqual(self.go(_vol(), 'VEGE', yes=False)[0], [])

    def test_nincs_mit_kikapcsolni_vagy_nem_olvashato(self):
        self.assertEqual(self.go(_vol(status=0, prot=0, pct=0), 'VEGE')[0], [])
        off, said = self.go('HIBA|Access denied', 'VEGE')
        self.assertEqual(off, [])
        self.assertIn('Access denied', said)

    def test_akadalynal_kiirja_a_sorrendet(self):
        off, said = self.go(_vol(stored=1), _vol('D:', 1, auto=1), 'VEGE')
        self.assertEqual(off, ['D:'])
        self.assertIn('Előbb a(z) D:', said)


class PowerFake:
    """A powercfg ÁLLAPOTTAL: ami aktív lett, azt olvassa vissza."""

    def __init__(self, active=pp.BALANCED_GUID, missing=(), stubborn=False, dc=None):
        self.active, self.missing, self.stubborn, self.dc = active, set(missing), stubborn, dc or {}
        self.vals, self.cmds = {}, []

    def __call__(self, cmd, **k):
        self.cmds.append(cmd)
        op = cmd[1]
        if op == '/getactivescheme':
            return _res(f'Power Scheme GUID: {self.active}  (x)')
        if op == '/setactive':
            if cmd[2] == 'SCHEME_CURRENT':
                return _res()
            if cmd[2] in self.missing:
                return _res(rc=1)
            if not self.stubborn:
                self.active = cmd[2]
            return _res()
        if op == '/duplicatescheme':
            new = cmd[3] if len(cmd) > 3 else '99999999-8888-7777-6666-555555555555'
            self.missing.discard(new)
            return _res(f'Power Scheme GUID: {new}  (x)')
        if op in ('/setacvalueindex', '/setdcvalueindex'):
            self.vals[(op, cmd[4])] = int(cmd[5])
            return _res()
        if op == '/qh':
            ac = self.vals.get(('/setacvalueindex', cmd[4]), 0)
            dc = self.dc.get(cmd[4], self.vals.get(('/setdcvalueindex', cmd[4]), 0))
            return _res(f'Current AC Power Setting Index: 0x{ac:08x}\nCurrent DC Power Setting Index: 0x{dc:08x}')
        return _res()


class PowerPlanTest(Quiet):
    def test_a_makacs_sema_nem_siker(self):
        # Házirend / gyártói energiakezelő: a /setactive 0-t ad, a séma mégis a régi.
        logs = []
        res = pp.apply_performance_plan(PowerFake(stubborn=True), logs.append)
        self.assertFalse(res['ok'])
        self.assertTrue(logs)

    def test_akkus_elteres_latszik(self):
        res = pp.apply_performance_plan(PowerFake(dc={'PROCTHROTTLEMIN': 5}))
        self.assertTrue(res['ok'])
        self.assertIn('processzor minimális állapota (akkumulátoron)', res['failed'])

    def test_a_hianyzo_sema_masolata_nem_szaporodik(self):
        f = PowerFake(missing=[pp.HIGH_PERFORMANCE_GUID, pp.HIGH_PERFORMANCE_COPY_GUID])
        for _ in range(3):
            self.assertTrue(pp.apply_performance_plan(f)['ok'])
            self.assertTrue(pp.restore_balanced_plan(f)['ok'])
        self.assertEqual(sum(c[1] == '/duplicatescheme' for c in f.cmds), 1)

    def test_sajat_azonosito_nelkul_is_letrejon(self):
        # Ha a Windows a megadott azonosítót nem fogadja el, a fix akkor is kapjon teljesítmény-sémát.
        f = PowerFake(missing=[pp.HIGH_PERFORMANCE_GUID, pp.HIGH_PERFORMANCE_COPY_GUID])
        run = lambda cmd, **k: _res(rc=1) if cmd[1] == '/duplicatescheme' and len(cmd) > 3 else f(cmd, **k)
        self.assertTrue(pp.apply_performance_plan(run)['ok'])

    def test_vissza_kiegyensulyozottra(self):
        f = PowerFake(active=pp.HIGH_PERFORMANCE_GUID)
        w = Api(f)
        w.apply_balanced_mode()
        self.assertEqual(f.active, pp.BALANCED_GUID)
        self.assertTrue(w.last().startswith('✅'))
        self.assertEqual([d for e, d in w.events if e == 'power_plan_status'][-1]['kind'], 'balanced')

    def test_vissza_bukasa_nem_siker(self):
        w = Api(PowerFake(active=pp.HIGH_PERFORMANCE_GUID, stubborn=True))
        w.apply_balanced_mode()
        self.assertTrue(w.last().startswith('❌'), w.last())

    def test_a_masolat_is_teljesitmeny_sema(self):
        self.assertEqual(Api(PowerFake(active=pp.HIGH_PERFORMANCE_COPY_GUID)).get_power_plan_status()['kind'],
                         'performance')


WIN = {'OemKey': 'AAAAA-BBBBB-CCCCC-DDDDD-EEEEE', 'Queried': 1, 'Name': 'Windows(R), Professional edition',
       'Status': 1, 'ProductKeyChannel': 'OEM:DM', 'PartialKey': 'EEEEE', 'OsCaption': 'Microsoft Windows 11 Pro'}


class ActivationStatusTest(Quiet):
    def win(self, **over):
        d = {k: v for k, v in dict(WIN, **over).items() if v is not Ellipsis}
        return wa.collect_windows_activation(lambda *a, **k: _res(json.dumps(d)))

    def test_nem_olvashato_gyari_kulcs_nem_nincs(self):
        w = wa.collect_windows_activation(lambda *a, **k: _res('', 1))
        self.assertFalse(w['oem_known'])
        plan = Api()._winact_plan(w)
        self.assertFalse(plan['ready'], 'gyári gépre KMS-kulcs kerülne')
        self.assertNotIn('NINCS gyári kulcs', plan['text'])

    def test_gyari_kulcs_nelkuli_gep_valtozatlan(self):
        w = self.win(OemKey='')
        self.assertTrue(w['oem_known'])
        self.assertTrue(Api()._winact_plan(w)['ready'])

    def test_kulcs_nelkuli_windows_kimondja(self):
        w = self.win(Status=..., Name=..., PartialKey=..., ProductKeyChannel=...)
        self.assertIn('termékkulcs', w['status_text'])
        self.assertEqual(w['status_color'], 'error')

    def test_a_kiegeszito_licenc_nem_a_windows_licence(self):
        # Az ESU kiegészítő ugyanazzal az ApplicationId-vel jön; az első sor nem biztos, hogy a Windows.
        self.assertIn('LicenseIsAddon', wa.WINDOWS_STATUS_PS)
        ps = shutil.which('powershell')
        if not ps:
            self.skipTest('nincs PowerShell')
        stub = ("function Get-CimInstance { [CmdletBinding()] param([Parameter(Position=0)]$ClassName,$Filter) "
                "if ($ClassName -eq 'SoftwareLicensingProduct') { "
                "[pscustomobject]@{Name='ESU';LicenseStatus=0;LicenseIsAddon=$true;PartialProductKey='XXXXX'}; "
                "[pscustomobject]@{Name='Windows Pro';LicenseStatus=1;LicenseIsAddon=$false;PartialProductKey='EEEEE'} } "
                "elseif ($ClassName -eq 'SoftwareLicensingService') { [pscustomobject]@{OA3xOriginalProductKey='K'} } };\n")
        out = subprocess.run([ps, '-NoProfile', '-Command', stub + wa.WINDOWS_STATUS_PS], capture_output=True,
                             text=True, encoding='utf-8', timeout=60).stdout
        w = wa.collect_windows_activation(lambda *a, **k: _res(out))
        self.assertEqual((w['edition'], w['activated'], w['oem_key']), ('Windows Pro', True, 'K'), out)

    def test_bukott_office_lekerdezes_nem_nincs_office(self):
        self.patch(wa, 'find_ospp', lambda run=None: None)
        self.assertTrue(wa.collect_office_activation(lambda *a, **k: _res('', 1, 'hiba'))['error'])
        self.assertFalse(wa.collect_office_activation(lambda *a, **k: _res('', 0))['error'])


class OfficeWithoutGetHelpTest(Quiet):
    """Net nélkül vagy halott Microsoft-linknél a Windows saját eltávolítója akkor is elvégzi a munkát."""

    def go(self, download):
        items = [('Microsoft Office LTSC 2024', 'C2R /uninstall')]
        cmds, logs = [], []

        def run(cmd, **k):
            cmds.append(cmd)
            if cmd == 'C2R /uninstall':
                items.clear()
            return _res()
        self.patch(wa, '_app_data_dir', lambda: self.tmp)
        self.patch(wa, 'download_with_cert_fallback', download)
        ok, text = wa.remove_office(run, logs.append, installed=lambda: list(items),
                                    deep_clean=lambda *a, **k: [])
        return ok, text, cmds, '\n'.join(logs)

    def test_utana_a_nezet_friss_allapotot_kap(self):
        w = Api()
        w.get_activation_status = lambda: {'friss': 1}
        with mock.patch.object(gwa.winact_core, 'remove_office', return_value=(True, 'kész')):
            w.remove_office()
        self.assertIn(('activation_status', {'friss': 1}), w.events)

    def test_letoltes_nelkul(self):
        def dl(*a, **k):
            raise OSError('nincs net')
        ok, text, cmds, logs = self.go(dl)
        self.assertTrue(ok, text)
        self.assertIn('C2R /uninstall', cmds)
        self.assertIn('nincs net', logs)

    def test_nem_zip(self):
        def dl(run_fn, url, dest, **k):
            open(dest, 'w').write('<html>')
        ok, text, cmds, _ = self.go(dl)
        self.assertTrue(ok, text)
        self.assertIn('C2R /uninstall', cmds)

    def test_ures_csomag(self):
        def dl(run_fn, url, dest, **k):
            with zipfile.ZipFile(dest, 'w') as z:
                z.writestr('olvass.txt', 'x')
        self.assertTrue(self.go(dl)[0])


class BlockScriptTest(Quiet):
    def go(self, data):
        self.patch(bs, '_app_data_dir', lambda: self.tmp)

        def dl(run_fn, url, dest, **k):
            open(dest, 'wb').write(data)
            return dest
        self.patch(bs, 'download_with_cert_fallback', dl)
        return bs._download_block_script(None)

    def test_a_jo_script_marad(self):
        p = self.go(b'@echo off\r\nnetsh advfirewall firewall add rule name="x"\r\n')
        self.assertTrue(os.path.isfile(p))

    def test_egy_weblap_nem_block_bat(self):
        with self.assertRaises(RuntimeError):
            self.go(b'<!DOCTYPE html><html>Bejelentkezes a wifire</html>')
        self.assertEqual(os.listdir(self.tmp), [], 'a rossz fájl nem maradhat ott')


class ViewTest(unittest.TestCase):
    def test_a_felulet_harness(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('nincs node')
        r = subprocess.run([node, os.path.join(HERE, 'os_view_harness.js'), UI], capture_output=True, text=True,
                           encoding='utf-8', timeout=60)
        self.assertIn('MINDEN OK', r.stdout, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
