"""HP EliteBook 830 G8, Build 474 (2026-12-23): beragadt törlés után is kell tiszta lap.

A 71 csomagból a 70. (`oem8.inf`, dptf_cpu.inf) törlése 60 mp-ig nem válaszolt, a fázis `'wedged'` lett, és a
tiszta lap mind a 68 már törölt csomag eszközeire kimaradt - csak a naplóban, a képernyőn nem. Az eszközök az
új drivert a régi beállításaikra kapták (2026-12-16, explicit user decision: *„MINDENT amit töröltünk
újrakötünk utána!”*). Most a lánc-állapotba kerülnek, és a következő láb elején, friss boot után mennek le.

A gép csonk: a `_run` egy kis eszközfát és csomaglistát kezel, a lánc, a törlő és a tiszta lap valódi.
Az eszközök és a csomagok a terepi naplóból valók."""
import unittest
from unittest import mock

from tests.test_clock import _Chain, _ChainCase, _res
from app import devclean_core, win32
from app.common import CMD_TIMEOUT_RETURNCODE
from app.gui import autofix as af

ROOT = 'ACPI\\PNP0A08\\0'
VMD = 'PCI\\VEN_8086&DEV_9A0B&SUBSYS_880D103C&REV_00\\3&11583659&0&70'
AUDIO_BUS = 'PCI\\VEN_8086&DEV_A0C8&SUBSYS_880D103C&REV_20\\3&11583659&0&FB'
REALTEK = 'INTELAUDIO\\FUNC_01&VEN_10EC&DEV_0285&SUBSYS_103C880D&REV_1000\\5&538fb7e&0&0001DIF_000A&UIF_0000'
DPTF_MGR = 'ACPI\\INTC1040\\2&daba3ff&0'
DPTF_CPU = 'PCI\\VEN_8086&DEV_9A03&SUBSYS_880D103C&REV_01\\3&11583659&0&20'
WDT = 'ACPI\\INT3F0D\\4&2c440f60&0'
PACKAGES = [('oem10.inf', 'iastorvd.inf', 'SCSIAdapter'), ('oem11.inf', 'intcaudiobus.inf', 'System'),
            ('oem58.inf', 'hdxssthpbnb.inf', 'MEDIA'), ('oem7.inf', 'dptf_acpi.inf', 'System'),
            ('oem8.inf', 'dptf_cpu.inf', 'System'), ('oem9.inf', 'iccwdt.inf', 'System')]
DEVICES = [(ROOT, '', 'System', 'pci.inf', 'PCI Express Root Complex'),
           (VMD, ROOT, 'SCSIAdapter', 'oem10.inf', 'Intel RST VMD Controller 9A0B'),
           (AUDIO_BUS, ROOT, 'System', 'oem11.inf', 'Intel Smart Sound technológia BUSZ'),
           (REALTEK, AUDIO_BUS, 'MEDIA', 'oem58.inf', 'Realtek(R) Audio'),
           (DPTF_MGR, ROOT, 'System', 'oem7.inf', 'Intel(R) Dynamic Tuning Manager'),
           (DPTF_CPU, ROOT, 'System', 'oem8.inf', 'Intel(R) Dynamic Tuning Processor Participant'),
           (WDT, ROOT, 'System', 'oem9.inf', 'Intel(R) Watchdog Timer Driver')]


class _Gep:
    """A gép: DriverStore + eszközfa. `stall` = csomag, amelynek a törlése ennyiszer (int) vagy mindig (True)
    beragad; `hang_remove` = eszköz-eltávolítás, ami sosem válaszol."""

    def __init__(self, stall=None, hang_remove=False):
        self.pk = {p: {'published': p, 'original': o, 'class': c, 'provider': 'Intel', 'version': '1.0'}
                   for p, o, c in PACKAGES}
        self.nodes = {i: {'id': i, 'parent': par, 'cls': c, 'inf': inf, 'friendly': n, 'desc': n, 'present': True,
                          'problem': 0, 'hwids': [i.rsplit('\\', 1)[0]], 'compat': [], 'first_install': 100}
                      for i, par, c, inf, n in DEVICES}
        self.nodes['GHOST'] = dict(self.nodes[WDT], id='PCI\\GHOST\\1', inf='oem7.inf', present=False)
        self.stall, self.hang_remove = dict(stall or {}), hang_remove
        self.events, self.gone = [], set()

    def tree(self):
        return [dict(n) for k, n in self.nodes.items() if k not in self.gone]

    def reboot(self):
        """Az eltávolított eszközt a Windows újra felismeri; a drivere már nincs meg (Windows-alapdriver)."""
        for i in self.gone:
            self.nodes[i].update(inf='machine.inf', first_install=self.nodes[i]['first_install'] + 1)
        self.gone = set()
        self.events.append('REBOOT')

    def run(self, cmd, **k):
        if not (isinstance(cmd, list) and cmd[0] == 'pnputil'):
            return _res()
        if cmd[1] == '/delete-driver':
            p = cmd[2]
            left = self.stall.get(p)
            if left:
                if left is not True:
                    self.stall[p] = left - 1
                self.events.append(f'BERAGADT {p}')
                return _res('', CMD_TIMEOUT_RETURNCODE)
            self.pk.pop(p, None)
            for n in self.nodes.values():           # /uninstall: az eszköz marad, a drivere nem
                if n['inf'] == p and n['present']:
                    n['inf'] = ''
            self.events.append(f'TÖRLÉS {p}')
            return _res('Driver package deleted successfully.')
        if cmd[1] == '/remove-device':
            self.events.append(f'ELTÁVOLÍTÁS {cmd[2]}')
            if self.hang_remove:
                return _res('', CMD_TIMEOUT_RETURNCODE)
            if cmd[2] not in self.nodes or cmd[2] in self.gone:
                return _res('Failed to remove device', 1)
            self.gone.add(cmd[2])
            return _res('Device removed successfully.')
        return _res()

    def removed(self):
        return {e.split(' ', 1)[1] for e in self.events if e.startswith('ELTÁVOLÍTÁS ')}


class _HpChain(_Chain):
    """A lánc a csonk gépen; a telepítés maga már nem érdekes, csak hogy elkezdődött."""

    gep = None
    installed = 0

    def _run(self, cmd, **k):
        self.cmds.append(' '.join(cmd) if isinstance(cmd, list) else cmd)
        return self.gep.run(cmd, **k)

    def _driver_list_checked(self, *a, **k):
        return [dict(p) for p in self.gep.pk.values()], ''

    def _scan_and_install_wu_sync(self, task_id='autofix'):
        self.gep.events.append('TELEPÍTÉS')
        raise Exception('a teszt itt megáll')

    def _get_installed_driver_info(self):
        return {}

    def _noop(self, *a, **k):
        return None

    _chain_timer_leg_begin = _finish_deferred_inf_cleanup = _set_wu_pause = _disable_wu_sync = _noop
    _rebuild_wifi_driver_step = _noop


class _Case(_ChainCase):
    boot = [{'Id': 'USB\\VID_0000\\1', 'Mode': 'inbox'}]      # a HP a teszt-SSD-ről (USB) futott

    def make(self, gep, **flags):
        c = self.chain(('ok', 0.0), cls=_HpChain, **flags)
        c.gep = gep
        return c

    def patches(self, gep):
        return mock.patch.multiple(
            af, _collect_boot_path_protection=mock.Mock(return_value=(set(), self.boot, True)),
            _is_boot_path_protected=mock.Mock(return_value=False),
            _export_net_driver_backup=mock.Mock(return_value=0), export_drivers_backup=mock.Mock(return_value=(0, 0, 0)),
            collect_driver_usage=mock.Mock(return_value={}), is_reboot_pending=mock.Mock(return_value=True),
            _present_device_ids_by_inf=mock.Mock(return_value={})), \
            mock.patch.object(win32, 'enumerate_device_nodes', side_effect=gep.tree), \
            mock.patch.object(win32, 'wait_pnp_idle', return_value='idle'), mock.patch.object(af.time, 'sleep')

    def in_machine(self, gep, fn):
        a, b, c, d = self.patches(gep)
        with a, b, c, d:
            return fn()

    def delete_leg(self, gep):
        c = self.make(gep)
        state = self.in_machine(gep, c._delete_third_party_sync)
        gep.reboot()
        return c, state

    def install_leg(self, gep):
        """Egy telepítő láb a valódi `run_autofix`-szal; True = a telepítés elkezdődött."""
        before = len([e for e in gep.events if e == 'TELEPÍTÉS'])
        c = self.make(gep, resume_mode=True)
        self.in_machine(gep, c.run_autofix)
        started = len([e for e in gep.events if e == 'TELEPÍTÉS']) > before
        self.assertNotEqual(started, bool(c.reboots), c.text()[-600:])      # vagy telepít, vagy újraindul
        if not started:
            gep.reboot()
        return c, started

    def to_install(self, gep, limit=8):
        legs = []
        for _ in range(limit):
            c, started = self.install_leg(gep)
            legs.append(c)
            if started:
                return legs
        self.fail(f'{limit} láb alatt sem kezdődött el a telepítés: {gep.events}')


class CleanSlateAfterWedgeTest(_Case):
    ALL = {VMD, AUDIO_BUS, REALTEK, DPTF_MGR, DPTF_CPU, WDT}

    def test_a_terepi_eset(self):
        gep = _Gep(stall={'oem8.inf': 1})
        c, state = self.delete_leg(gep)
        self.assertEqual(state, 'wedged')
        self.assertEqual(gep.removed(), set())                         # beragadt veremnél most nem erőltetjük...
        self.assertIn('Tiszta lap: 4 eszköz', c.text())                # ...de a technikus látja, hogy elhalasztva
        self.assertIn('újraindítás utánra', c.text())
        legs = self.to_install(gep)
        self.assertEqual(gep.removed(), self.ALL)
        self.assertEqual(len(legs), 2)                                 # nincs plusz újraindítás a söprésen felül
        self.assertIn('Tiszta lap: 4 eszköz eltávolítása', legs[0].text())
        last_removal = max(i for i, e in enumerate(gep.events) if e.startswith('ELTÁVOLÍTÁS'))
        self.assertIn('REBOOT', gep.events[last_removal:gep.events.index('TELEPÍTÉS')])
        self.assertFalse(legs[-1]._autofix_stats_get('clean_slate_pending'))

    def test_a_nem_jelen_levo_eszkozhoz_nem_nyul(self):
        gep = _Gep(stall={'oem8.inf': 1})
        self.delete_leg(gep)
        self.to_install(gep)
        self.assertNotIn('PCI\\GHOST\\1', gep.removed())

    def test_ismetelt_beragadasnal_sem_vesz_el_semmi(self):
        gep = _Gep(stall={'oem8.inf': 3})                              # a 2. és a 3. lábon is beragad
        self.delete_leg(gep)
        self.to_install(gep)
        self.assertEqual(gep.removed(), self.ALL)

    def test_orokre_beragadt_csomagnal_is_veget_er(self):
        gep = _Gep(stall={'oem8.inf': True})
        self.delete_leg(gep)
        legs = self.to_install(gep)
        self.assertEqual(list(gep.pk), ['oem8.inf'])                   # a mögötte álló oem9 is sorra kerül
        self.assertEqual(gep.removed(), self.ALL - {DPTF_CPU})
        self.assertLessEqual(len(legs), 4)
        self.assertIn('oem8.inf (dptf_cpu.inf)', legs[-2].text())      # név szerint kimondja

    def test_ha_kozben_eltunt_a_maradek_akkor_is_lefut_es_ujraindul(self):
        gep = _Gep(stall={'oem8.inf': 1})
        self.delete_leg(gep)
        gep.pk.clear()
        c, started = self.install_leg(gep)
        self.assertFalse(started)                                      # eltávolított eszközökre nem telepítünk
        self.assertEqual(gep.removed(), {VMD, AUDIO_BUS, REALTEK, DPTF_MGR})

    def test_a_rendszerlemez_lancat_a_kesoi_kor_is_kihagyja(self):
        self.boot = [{'Id': VMD, 'Mode': 'raid'}]
        gep = _Gep(stall={'oem8.inf': 1})
        self.delete_leg(gep)
        self.to_install(gep)
        self.assertEqual(gep.removed(), self.ALL - {VMD})

    def test_beragadas_nelkul_minden_a_regi(self):
        gep = _Gep()
        c, state = self.delete_leg(gep)
        self.assertEqual(state, 'ok')
        self.assertEqual(gep.removed(), self.ALL)
        self.assertFalse(c._autofix_stats_get('clean_slate_pending'))
        self.assertEqual(len(self.to_install(gep)), 1)

    def test_a_kert_wifi_ujraepites_orokre_beragadt_csomagnal_sem_marad_el(self):
        gep = _Gep(stall={'oem8.inf': True})
        c, _ = self.delete_leg(gep)
        c._autofix_stats_set('wifi_rebuild_pending', [{'published': 'oem1.inf', 'original': 'netwtw08.inf'}])
        with mock.patch.object(_HpChain, '_rebuild_wifi_driver_step',
                               side_effect=lambda pkgs, task: gep.events.append('WIFI')):
            legs = self.to_install(gep)
        self.assertEqual(gep.events.count('WIFI'), 1)
        i = gep.events.index('WIFI')
        self.assertIn('REBOOT', gep.events[i:gep.events.index('TELEPÍTÉS')])
        since_boot = gep.events[len(gep.events[:i]) - gep.events[:i][::-1].index('REBOOT'):i]
        self.assertNotIn('BERAGADT oem8.inf', since_boot)              # beragadt veremnél nem nyúlunk a Wi-Fihez
        self.assertLessEqual(len(legs), 5)

    def test_nem_torolheto_maradeknal_nincs_minden_torolve_szoveg(self):
        # a terepi napló: „⚠️ Befejezve: 2/3 maradék driver törölve.”, és rögtön „✅ Minden törlendő driver eltávolítva!”
        gep = _Gep(stall={'oem8.inf': 1})
        self.delete_leg(gep)
        real = gep.run
        gep.run = lambda cmd, **k: (_res('Failed to delete driver package', 5)
                                    if cmd[:3] == ['pnputil', '/delete-driver', 'oem9.inf'] else real(cmd, **k))
        c, _ = self.install_leg(gep)
        self.assertIn('nem törölhető: oem9.inf', c.text())
        self.assertNotIn('Minden törlendő driver eltávolítva', c.text())


class StuckRemoveDeviceTest(unittest.TestCase):
    """Beragadt eszközkezelőnél az eltávolítás sem ér véget: ugyanaz a szabály, mint a törlésnél (2 egymás utáni
    időtúllépés után megáll), különben 55 eszköz × 120 mp lenne."""

    def test_ket_idotullepes_utan_megall_es_kimondja(self):
        gep, seen = _Gep(hang_remove=True), []
        out = devclean_core.remove_devices(gep.run, gep.tree(), [p[0] for p in PACKAGES], set(), True, gep.tree,
                                           log=seen.append)
        self.assertEqual(len(gep.removed()), 2)
        self.assertIn('nem válaszol', out['aborted'])
        self.assertIn('nem válaszol', '\n'.join(seen))


if __name__ == '__main__':
    unittest.main()
