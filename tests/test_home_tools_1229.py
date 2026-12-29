"""Kezdőlap (riport, bolti nyomtatás) és Szervizprogramok könyvtára (2026-12-29, sorról sorra átnézve):
a riporton csak mért adat áll, a nyomtató-takarítás visszaolvas, a telepítés megszakítható, az
eltávolítót kivárjuk, és egy program egyszerre csak egyszer indul."""
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from app import common, toollib_core
from app import report_core as rc
from app.common import CMD_TIMEOUT_RETURNCODE
from app.gui import toolsinstall
from app.gui.stress import GuiStressMixin
from app.gui.toolsinstall import GuiToolsInstallMixin

GB = 1024 ** 3


def _res(stdout='', code=0, stderr=''):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=code)


def _attr(i, name, value=100, raw=0, string=None):
    return {'id': i, 'name': name, 'value': value, 'raw': {'value': raw, 'string': string or str(raw)}}


def ata(rotation=None, passed=True, attrs=(), **kw):
    d = {'model_name': 'TESZT DISK', 'serial_number': 'SN12345678', 'device': {'protocol': 'ATA'},
         'user_capacity': {'bytes': 500 * GB}, 'smart_status': {'passed': passed},
         'ata_smart_attributes': {'table': list(attrs)}}
    if rotation is not None:
        d['rotation_rate'] = rotation
    d.update(kw)
    return d


def nvme(log, passed=True, **kw):
    d = {'model_name': 'TESZT NVME', 'serial_number': 'NV12345678', 'device': {'protocol': 'NVMe'},
         'user_capacity': {'bytes': 500 * GB}, 'smart_status': {'passed': passed},
         'nvme_smart_health_information_log': log}
    d.update(kw)
    return d


class DiskConditionTest(unittest.TestCase):
    """A lapra csak mért adat kerül: a rossz szektoros HDD 2026-12-29-ig „❤️ 100% ⚡ 100%” volt."""

    def cond(self, info):
        r = rc.smart_row(info, '/dev/sda')
        return r['Health'], r['Cls'], r['Problems']

    def test_hibas_szektoros_hdd_nem_100_szazalek(self):
        h, cls, problems = self.cond(ata(5400, attrs=[
            _attr(5, 'Reallocated_Sector_Ct', 98, 24), _attr(197, 'Current_Pending_Sector', 100, 8),
            _attr(198, 'Offline_Uncorrectable', 100, 0)]))
        self.assertNotIn('100%', h)
        self.assertIn('24 áthelyezett', h)
        self.assertIn('8 olvashatatlan', h)
        self.assertEqual(cls, 'health-Unhealthy')
        self.assertEqual(len(problems), 2)

    def test_csak_athelyezett_szektor_sarga(self):
        h, cls, _p = self.cond(ata(7200, attrs=[_attr(5, 'Reallocated_Sector_Ct', 100, 2), _attr(197, 'Current_Pending_Sector')]))
        self.assertEqual((h, cls), ('2 áthelyezett szektor', 'health-Warning'))

    def test_ep_hdd_szoveggel_nem_szazalekkal(self):
        h, cls, p = self.cond(ata(5400, attrs=[_attr(5, 'Reallocated_Sector_Ct'), _attr(197, 'Current_Pending_Sector'),
                                              _attr(231, 'Temperature_Celsius', 64, 36)]))
        self.assertEqual((h, cls, p), ('Rendben, nincs hibás szektor', 'health-Healthy', []))

    def test_szektor_adat_nelkul_nem_allit_szektort(self):
        self.assertEqual(self.cond(ata(5400))[0], 'Rendben (S.M.A.R.T.)')

    def test_bukott_smart(self):
        h, cls, _p = self.cond(ata(5400, passed=False))
        self.assertEqual((h, cls), ('HIBÁS (S.M.A.R.T.)', 'health-Unhealthy'))

    def test_ssd_kopasa_nev_szerint(self):
        for name, i in (('SSD_Life_Left', 231), ('Percent_Lifetime_Remain', 202), ('Media_Wearout_Indicator', 233),
                        ('Remaining_Lifetime_Perc', 169)):
            self.assertEqual(self.cond(ata(0, attrs=[_attr(i, name, 91, 9)]))[0], '91%', name)
        self.assertEqual(self.cond(ata(0, model_name='Samsung SSD 860 EVO', attrs=[_attr(177, 'Wear_Leveling_Count', 88, 200)]))[0], '88%')

    def test_mas_jelentesu_attributum_nem_elettartam(self):
        # A 231/233 azonosító más gyártónál mást jelent (hőfok, kiírt GB): a név dönt.
        h = self.cond(ata(0, attrs=[_attr(233, 'Flash_Writes_GiB', 0, 1234), _attr(231, 'Temperature_Celsius', 60, 40),
                                    _attr(177, 'Wear_Leveling_Count', 100, 5)]))[0]
        self.assertEqual(h, 'Rendben (S.M.A.R.T.)')

    def test_nvme_tullepett_elettartam_nem_negativ(self):
        h, cls, p = self.cond(nvme({'percentage_used': 137, 'critical_warning': 0}))
        self.assertTrue(h.startswith('0%'), h)
        self.assertEqual(cls, 'health-Unhealthy')
        self.assertTrue(p)

    def test_nvme_kritikus_jelzesek(self):
        h, cls, p = self.cond(nvme({'percentage_used': 3, 'critical_warning': 8, 'available_spare': 2,
                                    'available_spare_threshold': 10, 'media_errors': 5}, passed=False))
        self.assertEqual(cls, 'health-Unhealthy')
        self.assertIn('HIBÁS', h)
        self.assertTrue(any('csak olvasható' in x for x in p) and any('tartalék' in x for x in p), p)

    def test_nvme_ep(self):
        self.assertEqual(self.cond(nvme({'percentage_used': 3, 'critical_warning': 0, 'available_spare': 100,
                                         'available_spare_threshold': 10, 'media_errors': 0})), ('97%', 'health-Healthy', []))

    def test_forgas_nelkuli_adat_nem_ssd(self):
        self.assertEqual(rc.smart_row(ata(None), '/dev/sda')['Type'], 'SATA')
        self.assertEqual(rc.smart_row(ata(0), '/dev/sda')['Type'], 'SATA SSD')
        self.assertEqual(rc.smart_row(ata(5400), '/dev/sda')['Type'], 'SATA HDD (5400 RPM)')

    def test_windows_adat_hdd_kopasa_nem_100(self):
        win = lambda **k: rc.windows_disk_rows([dict({'Number': 1, 'Model': 'X', 'Bus': 'RAID', 'Size': GB, 'Health': 'Healthy'}, **k)], [])[0]
        self.assertEqual(win(Media='HDD', Wear=0)['Health'], 'Rendben (Windows)')
        self.assertEqual(win(Media='SSD', Wear=0)['Health'], 'Rendben (Windows)')      # a 0 itt „nem mért” is lehet
        self.assertEqual(win(Media='SSD', Wear=0, Bus='NVMe')['Health'], '100%')
        self.assertEqual(win(Media='SSD', Wear=7)['Health'], '93%')
        self.assertEqual(win(Media='HDD', Health='Warning')['Health'], 'Figyelmeztetés (Windows)')


class DiskCollectTest(unittest.TestCase):
    def run_with(self, disks, slow=()):
        scan = json.dumps({'devices': [{'name': n, 'type': 'ata'} for n in disks]})
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw))
            if '--scan' in cmd:
                return _res(scan)
            name = next(c for c in cmd if str(c).startswith('/dev/'))
            if name in slow:
                return _res('', CMD_TIMEOUT_RETURNCODE, 'IDŐTÚLLÉPÉS')
            v = disks[name]
            return _res(v if isinstance(v, str) else json.dumps(v))
        return run, calls

    def test_egy_ertelmezhetetlen_lemez_nem_viszi_el_a_tobbit(self):
        run, _c = self.run_with({'/dev/sda': ata(5400, user_capacity='rossz'), '/dev/sdb': nvme({'percentage_used': 1})})
        with mock.patch.object(rc.time, 'sleep'):
            rows = rc._collect_smart_data(run, 'smartctl.exe')
        self.assertIn('TESZT NVME', [r['Name'] for r in rows])

    def test_nem_valaszolo_lemez_idokorlattal_es_oszinten(self):
        run, calls = self.run_with({'/dev/sda': ata(5400)}, slow={'/dev/sda'})
        info = {}
        with mock.patch.object(rc.time, 'sleep'):
            rows = rc._collect_smart_data(run, 'smartctl.exe', report=info)
        self.assertEqual(rows, [])
        self.assertTrue(all(kw.get('timeout') for _cmd, kw in calls), 'minden smartctl-hívás időkorlátos')
        self.assertEqual(len([1 for c, _k in calls if '-a' in c]), 1, 'időtúllépés után nincs még egy kör')
        row = rc.windows_disk_rows([{'Number': 0, 'Model': 'WD', 'Media': 'HDD', 'Bus': 'SATA', 'Size': GB, 'Health': 'Healthy'}],
                                   rows, report=info)[0]
        self.assertNotIn('Rendben', row['Health'])
        self.assertEqual(row['Cls'], 'health-Unhealthy')

    def test_bedugott_pendrive_nem_a_gep_resze(self):
        # Terep: Lenovo 83DH, bedugott 1 GB-os Kingston pendrive a riporton.
        run, _c = self.run_with({'/dev/sda': nvme({'percentage_used': 1}), '/dev/sdb': ata(None, model_name='Kingston DT')})
        win = [{'Number': 0, 'Bus': 'NVMe', 'Boot': True}, {'Number': 1, 'Bus': 'USB', 'Model': 'Kingston DT'}]
        info = {}
        rows = rc._collect_smart_data(run, 'smartctl.exe', win_disks=win, report=info)
        self.assertEqual([r['Name'] for r in rows], ['TESZT NVME'])
        self.assertEqual(info['external_disks'], ['Kingston DT'])

    def test_usb_rendszerlemez_kipipalas_nelkul_marad(self):
        run, _c = self.run_with({'/dev/sda': ata(0, model_name='TESZT-SSD')})
        rows = rc._collect_smart_data(run, 'smartctl.exe', win_disks=[{'Number': 0, 'Bus': 'USB', 'Boot': True}])
        self.assertEqual([r['Name'] for r in rows], ['TESZT-SSD'])


class RamTest(unittest.TestCase):
    def test_smbios_kodok(self):
        for code, name in {15: 'SDRAM', 18: 'DDR', 19: 'DDR2', 20: 'DDR2', 24: 'DDR3', 26: 'DDR4', 28: 'LPDDR2', 29: 'LPDDR3',
                           30: 'LPDDR4', 34: 'DDR5', 35: 'LPDDR5'}.items():
            self.assertEqual(rc.ram_type_name(code), name, code)
        self.assertIsNone(rc.ram_type_name(2))

    def test_osszes_memoria_a_modulok_osszege(self):
        mods = [{'Capacity': str(8 * GB)}, {'Capacity': 8 * GB}]
        self.assertEqual(rc.ram_total_text(mods, 15.7 * GB), '16 GB')
        self.assertEqual(rc.ram_total_text([{'Capacity': None}], int(15.7 * GB)), '15.7 GB')   # nincs modul-adat
        self.assertEqual(rc.ram_total_text([], None), 'Ismeretlen')
        self.assertEqual(rc.ram_total_text([{'Capacity': 4 * GB}], 7.8 * GB), '7.8 GB')        # hiányos modul-lista


class MachineTitleTest(unittest.TestCase):
    def test_nevek(self):
        t = lambda man, mod, prod=None, **bb: rc.machine_title({'Manufacturer': man, 'Model': mod}, bb, prod)
        self.assertEqual(t('HP', 'HP EliteDesk 800 G2 SFF', ''), 'HP EliteDesk 800 G2 SFF')
        self.assertEqual(t('LENOVO', '20Q1S1VF00', 'ThinkPad T14 Gen 1'), 'LENOVO ThinkPad T14 Gen 1 (20Q1S1VF00)')
        self.assertEqual(t('Dell Inc.', 'Dell G15 5530'), 'Dell G15 5530')
        self.assertEqual(t('To Be Filled By O.E.M.', 'To Be Filled By O.E.M.', Manufacturer='ASRock', Product='B450M Pro4'), 'ASRock B450M Pro4')
        self.assertEqual(t(None, None), 'Ismeretlen gép')


class WholeReportTest(unittest.TestCase):
    HW = {'CS': json.dumps({'Manufacturer': 'LENOVO', 'Model': '20Q1'}), 'CPU': json.dumps({'Name': 'i5', 'NumberOfCores': 4}),
          'RAM': json.dumps([{'Capacity': 8 * GB, 'SMBIOSMemoryType': 26}]), 'RAMTotal': json.dumps({'TotalPhysicalMemory': 8 * GB}),
          'OS': json.dumps({'Caption': 'Windows 11 Pro', 'OSArchitecture': '64 bites'}),
          'GPU': json.dumps([{'Name': 'Intel UHD', 'PNPDeviceID': 'PCI\\VEN_8086'}])}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        p = mock.patch.object(rc, '_app_data_dir', lambda: self.dir)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.dir, True)
        q = mock.patch.object(rc, '_is_portable', lambda: False)
        q.start()
        self.addCleanup(q.stop)

    def runner(self, hw_out):
        outs = list(hw_out)
        self.timeouts = []

        def run(cmd, **kw):
            self.timeouts.append(kw.get('timeout'))
            s = ' '.join(map(str, cmd))
            if 'Win32_OperatingSystem' in s:
                return _res(outs.pop(0))
            if 'Get-PhysicalDisk' in s:
                return _res(json.dumps([{'Number': 0, 'Model': 'WD', 'Media': 'HDD', 'Bus': 'SATA', 'Size': GB, 'Health': 'Healthy'}]))
            return _res('[]')
        return run

    def html(self, hw_out, **kw):
        with mock.patch.object(rc.time, 'sleep'):
            path = rc.generate_system_report(self.runner(hw_out), **kw)
        with open(path, encoding='utf-8') as f:
            return f.read()

    def test_nincs_kitalalt_teljesitmeny(self):
        html = self.html([json.dumps(self.HW)])
        self.assertNotIn('Telj.', html)
        self.assertNotIn('⚡', html)
        self.assertIn('Rendben (Windows)', html)
        self.assertTrue(all(self.timeouts), f'minden lekérdezés időkorlátos: {self.timeouts}')

    def test_ures_hardver_valasz_ujraprobal_majd_erthetoen_bukik(self):
        self.assertIn('LENOVO', self.html(['', json.dumps(self.HW)]))
        with self.assertRaises(Exception) as cm:
            self.html(['', '{"CS": '])
        self.assertIn('hardver', str(cm.exception))
        self.assertNotIn('Expecting', str(cm.exception))

    def test_megszakitaskor_az_elozo_riport_marad(self):
        old = self.html([json.dumps(self.HW)])
        with self.assertRaises(common.DownloadCancelled):
            self.html([json.dumps(self.HW)], note='uj', cancelled=lambda: True)
        with open(rc.report_path(), encoding='utf-8') as f:
            self.assertEqual(f.read(), old)

    def test_hianyzo_resz_ki_van_mondva(self):
        info = {}
        hw = {k: v for k, v in self.HW.items() if k != 'CPU'}
        self.html([json.dumps(hw), json.dumps(hw)], report=info)
        self.assertEqual(info['missing'], ['processzor'])

    def test_legutobbi_riport(self):
        self.assertIsNone(rc.last_report())
        self.html([json.dumps(self.HW)])
        r = rc.last_report()
        self.assertEqual(r['model'], 'LENOVO 20Q1')
        self.assertTrue(os.path.exists(r['path']) and r['when'])


# ---------------------------------------------------------------- bolti nyomtatás
class _Win:
    """Egy Windows nyomtatási alrendszere: nyomtatók, portok, driverek, driver-tár és a sor."""
    HP = b'[Version]\r\nCatalogFile=hpc1320u.cat\r\n'

    def __init__(self, tmp):
        self.root = os.path.join(tmp, 'Windows')
        os.makedirs(os.path.join(self.root, 'INF'))
        self.inf = os.path.join(tmp, 'hpc1320u.inf')
        self._put(self.inf, self.HP)
        self._put(self.oem(1), b'mas csomag')
        self.printers, self.ports, self.drivers = {}, {}, set()
        self.fail, self.cmds, self.jobs = set(), [], [[]]
        self.pnputil_text, self.busy_inf, self.port_busy = 'Az illesztőprogram-csomag hozzáadása sikeres.', 0, 0

    @staticmethod
    def _put(path, data):
        with open(path, 'wb') as f:
            f.write(data)

    def oem(self, n):
        return os.path.join(self.root, 'INF', f'oem{n}.inf')

    def run(self, cmd, **kw):
        from app import storeprint_core as sp
        s = ' '.join(map(str, cmd))
        self.cmds.append(s)
        if not kw.get('timeout'):
            raise AssertionError('időkorlát nélküli parancs: ' + s[:120])
        if '/add-driver' in s:
            if 'stage' in self.fail:
                return _res('Nem sikerült hozzáadni az illesztőprogram-csomagot.', 2)
            if not os.path.exists(self.oem(7)):
                shutil.copy(self.inf, self.oem(7))
            return _res(self.pnputil_text, 5 if 'kod5' in self.fail else 0)
        if '/delete-driver' in s:
            if self.busy_inf:
                self.busy_inf -= 1
                return _res('Failed to delete driver package: használja', 0xE000023D)
            os.remove(self.oem(int(s.split('oem')[1].split('.')[0])))
            return _res('Driver package deleted successfully.')
        if 'Win32_PrintJob' in s:
            jobs = self.jobs.pop(0) if len(self.jobs) > 1 else self.jobs[0]
            return _res('ERR|baj') if jobs is None else _res(json.dumps(jobs))
        if s.startswith('net ') or s.startswith('sc ') or 'Service' in s:
            return _res('')
        if 'Get-PrinterDriver |' in s and 'by_ip' in s:
            if 'state' in self.fail:
                return _res('', CMD_TIMEOUT_RETURNCODE)
            port = next((n for n, ip in self.ports.items() if ip == sp.STORE_PRINTER_IP), None)
            return _res(json.dumps({'by_ip': next((n for n, p in self.printers.items() if p == port), '') if port else '',
                                    'port': sp.STORE_PRINTER_PORT_NAME in self.ports, 'printer': sp.STORE_PRINTER_NAME in self.printers,
                                    'ref': '', 'driver': sp.STORE_PRINTER_HP_DRIVER_NAME in self.drivers}))
        if 'Add-PrinterDriver' in s:
            if 'drv' in self.fail:
                return _res('', 1, 'nem megy')
            self.drivers.add(sp.STORE_PRINTER_HP_DRIVER_NAME)
            return _res('')
        if 'Add-PrinterPort' in s:
            out = ''
            if sp.STORE_PRINTER_PORT_NAME not in self.ports:
                self.ports[sp.STORE_PRINTER_PORT_NAME] = sp.STORE_PRINTER_IP
                out += 'ADDED|port\n'
            if 'printer' in self.fail:
                return _res(out, 1, 'Add-Printer hiba')
            self.printers[sp.STORE_PRINTER_NAME] = sp.STORE_PRINTER_PORT_NAME
            return _res(out + 'ADDED|printer\n')
        if 'Remove-Printer' in s:
            if 'remove' in self.fail:
                return _res('LEFT|printer\nLEFT|port\nLEFT|driver\nDONE')
            if 'remove_dead' in self.fail:
                return _res('', CMD_TIMEOUT_RETURNCODE)
            self.printers.pop(sp.STORE_PRINTER_NAME, None)
            left = []
            if "Remove-PrinterPort" in s:
                if self.port_busy:
                    self.port_busy -= 1
                    left.append('LEFT|port')
                else:
                    self.ports.pop(sp.STORE_PRINTER_PORT_NAME, None)
            if 'Remove-PrinterDriver' in s:
                self.drivers.discard(sp.STORE_PRINTER_HP_DRIVER_NAME)
            return _res('\n'.join(left + ['DONE']))
        if 'sumatra' in s.lower():
            return _res('', 1 if 'sumatra' in self.fail else 0)
        raise AssertionError('nem várt parancs: ' + s[:200])


class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


JOB = {'printer': 'Microstore Bolti Nyomtató', 'id': 9, 'doc': 'Rendszer_Riport', 'mask': 0x10, 'age': 3}


class StorePrintTest(unittest.TestCase):
    def setUp(self):
        from app import storeprint_core as sp
        from app.gui import storeprint
        self.sp = sp
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.win = _Win(self.tmp)
        self.report = os.path.join(self.tmp, 'Rendszer_Riport_X.html')
        _Win._put(self.report, b'<html></html>')
        now = [0.0]

        def sleep(n):
            now[0] += n
        for p in (mock.patch.object(sp, '_app_data_dir', lambda: self.tmp), mock.patch.object(sp, '_win_dir', lambda: self.win.root),
                  mock.patch.object(sp, 'sleep', sleep), mock.patch.object(sp, 'monotonic', lambda: now[0]),
                  mock.patch('app.drivers_core.set_service_state', lambda *a, **k: True),
                  mock.patch.object(storeprint.socket, 'create_connection', self.connect)):
            p.start()
            self.addCleanup(p.stop)
        self.online = True

        class P(storeprint.GuiStorePrintMixin):
            _last_report_path = self.report
            events, error, cancel_at = [], None, None

            def emit(s, ev, data=None):
                s.events.append((ev, data or {}))
                if s.cancel_at and s.cancel_at in str(data):
                    s.cancelled = True

            cancelled = False

            def _check_cancel(s):
                return s.cancelled

            def _run(s, cmd, **kw):
                return self.win.run(cmd, **kw)

            def _safe_thread(s, name, fn):
                try:
                    fn()
                except Exception as e:
                    s.error = str(e)

            def _download_stresstools(s, progress=None, keys=(), **kw):
                return self.tmp

            def _report_pdf_one_page(s, report, pdf):
                _Win._put(pdf, b'%PDF')
                return 1

            def _find_sumatra_exe(s, d):
                return os.path.join(d, 'SumatraPDF.exe')
        P.events = []
        self.p = P()

    def connect(self, *a, **k):
        if not self.online:
            raise OSError('nincs')
        return _Conn()

    def text(self):
        return '\n'.join(str(d.get('log') or d.get('status') or d.get('message') or '') for _e, d in self.p.events) + '\n' + str(self.p.error or '')

    def clean(self):
        w = self.win
        return not w.printers and not w.ports and not w.drivers and not os.path.exists(w.oem(7)) and not os.path.exists(self.sp.marker_path())

    def test_magyar_pnputil_mellett_is_nyomtat_es_tisztan_hagy(self):
        self.p.print_via_store_printer()
        self.assertIsNone(self.p.error, self.text())
        self.assertIn('✅ Riport kinyomtatva', self.text())
        self.assertTrue(self.clean(), self.win.cmds)

    def test_mar_fent_levo_drivert_nem_torli(self):
        shutil.copy(self.win.inf, self.win.oem(3))
        self.p.print_via_store_printer()
        self.assertIsNone(self.p.error, self.text())
        self.assertTrue(os.path.exists(self.win.oem(3)))
        self.assertFalse(any('/delete-driver' in c for c in self.win.cmds))

    def test_felbeszakadt_felvetel_is_kitakarit(self):
        for fail in ('printer', 'drv', 'stage'):
            with self.subTest(fail):
                self.win.fail = {fail}
                self.p.print_via_store_printer()
                self.assertTrue(self.p.error)
                self.assertTrue(self.clean(), (self.win.printers, self.win.ports, self.win.drivers))

    def test_sikertelen_takaritas_nem_pipa_es_legkozelebb_leszedi(self):
        self.win.fail = {'remove'}
        self.p.print_via_store_printer()
        self.assertNotIn('✅ A bolti nyomtató', self.text())
        self.assertIn('bent maradt', self.text())
        self.assertTrue(os.path.exists(self.sp.marker_path()))
        # legközelebb: a „már fel van véve” nyomtató a MIÉNK, tehát a végén lekerül - akkor is, ha a nyomtató nem érhető el
        self.win.fail, self.online = set(), False
        self.p.print_via_store_printer()
        self.assertTrue(self.clean(), self.win.cmds[-4:])

    def test_nem_valaszolo_takaritas_nem_pipa(self):
        self.win.fail = {'remove_dead'}
        self.p.print_via_store_printer()
        self.assertNotIn('✅ A bolti nyomtató', self.text())
        self.assertTrue(os.path.exists(self.sp.marker_path()))

    def test_foglalt_port_es_driver_ujraprobalva(self):
        self.win.port_busy, self.win.busy_inf = 1, 1
        self.p.print_via_store_printer()
        self.assertTrue(self.clean(), self.text())

    def test_a_bolt_sajat_nyomtatojat_nem_bantja(self):
        self.win.ports['IP_x'] = self.sp.STORE_PRINTER_IP
        self.win.printers['BOLT hp'] = 'IP_x'
        self.p.print_via_store_printer()
        self.assertIsNone(self.p.error, self.text())
        self.assertEqual(self.win.printers, {'BOLT hp': 'IP_x'})
        self.assertFalse(any('Remove-' in c or '/add-driver' in c for c in self.win.cmds))

    def test_papirhiany_nem_kinyomtatva(self):
        self.win.jobs = [[], [dict(JOB, mask=0x40)]]
        self.p.print_via_store_printer()
        self.assertIn('kifogyott a papír', self.text())
        self.assertNotIn('✅ Riport kinyomtatva', self.text())
        self.assertIn('NEM', self.p.error)
        self.assertTrue(self.clean())

    def test_papir_potlasa_utan_siker(self):
        self.win.jobs = [[], [dict(JOB, mask=0x40)], [dict(JOB, mask=0x10)], []]
        self.p.print_via_store_printer()
        self.assertIn('✅ Riport kinyomtatva', self.text())

    def test_bolti_gepen_a_sorban_marad(self):
        self.win.ports['IP_x'] = self.sp.STORE_PRINTER_IP
        self.win.printers['BOLT hp'] = 'IP_x'
        self.win.jobs = [[dict(JOB, printer='BOLT hp', id=1, mask=0x80)], [dict(JOB, printer='BOLT hp', id=1, mask=0x80), dict(JOB, printer='BOLT hp', mask=0x20)]]
        self.p.print_via_store_printer()
        self.assertIsNone(self.p.error)
        self.assertIn('nem érhető el', self.text())
        self.assertNotIn('✅ Riport kinyomtatva', self.text())

    def test_nem_lekerdezheto_sor_nem_siker(self):
        self.win.jobs = [None]
        self.p.print_via_store_printer()
        self.assertNotIn('✅ Riport kinyomtatva', self.text())
        self.assertIn('nem kérdezhető le', self.text())

    def test_megse_a_nyomtatas_elott(self):
        self.p.cancel_at = 'driver előkészítése'
        self.p.print_via_store_printer()
        self.assertFalse(any('sumatra' in c.lower() for c in self.win.cmds))
        self.assertIn('Megszakítva', self.text())
        self.assertTrue(self.clean())

    def test_nem_lekerdezheto_nyomtatolista_mellett_is_tiszta(self):
        self.win.fail = {'state'}
        self.p.print_via_store_printer()
        self.assertIsNone(self.p.error, self.text())
        self.assertFalse(self.win.printers or self.win.ports, self.win.cmds)

    def test_legutobbi_riport_a_lemezrol(self):
        self.p._last_report_path = None
        self.p.print_via_store_printer()
        self.assertFalse(self.win.cmds)
        with mock.patch.object(rc, 'last_report', return_value={'path': self.report, 'when': 'x', 'model': 'y'}):
            self.p.print_via_store_printer(True)
        self.assertIn('✅ Riport kinyomtatva', self.text())


class _Lib(GuiToolsInstallMixin, GuiStressMixin):
    """A programkönyvtár eldobható Program Files alatt; semmi valódi folyamat és letöltés."""
    vendor = None

    def __init__(self, tmp):
        self.tmp, self.events, self.cmds = tmp, [], []
        self._cancel_flag, self._stress_pids, self.on_run, self.procs = False, {}, None, []

    def emit(self, ev, data):
        self.events.append((ev, data))

    def _safe_thread(self, name, fn):
        self._cancel_flag = False
        fn()

    def _check_cancel(self):
        return self._cancel_flag

    def _tool_install_record_path(self):
        return os.path.join(self.tmp, 'installed_tools.json')

    def _tool_vendor_uninstaller(self, folder):
        return self.vendor

    def _create_desktop_shortcut(self, name, exe):
        p = os.path.join(os.environ['PUBLIC'], 'Desktop', name + '.lnk')
        open(p, 'w').close()
        return p

    def _run(self, cmd, **k):
        self.cmds.append(cmd)
        if self.on_run:
            self.on_run(cmd)
        return _res('\n'.join(self.procs))

    def text(self):
        return '\n'.join(str(d.get('log') or d.get('status') or d.get('message') or d.get('error') or '') for _e, d in self.events)

    def last(self):
        return [d for e, d in self.events if e in ('task_complete', 'task_error')][-1]


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pf, self.pf86, pub = (os.path.join(self.tmp, d) for d in ('pf', 'pf86', 'pub'))
        for d in (self.pf, self.pf86, os.path.join(pub, 'Desktop')):
            os.makedirs(d)
        env = mock.patch.dict(os.environ, {'ProgramFiles(x86)': self.pf86, 'ProgramFiles': self.pf, 'PUBLIC': pub})
        env.start()
        self.addCleanup(env.stop)
        self.pub = pub
        self.api = _Lib(self.tmp)
        self.now = 0.0
        for name, fn in (('sleep', self._sleep), ('monotonic', lambda: self.now)):
            p = mock.patch.object(toolsinstall, name, fn, create=True)
            p.start()
            self.addCleanup(p.stop)

    def _sleep(self, s):
        self.now += s

    def _touch(self, *parts):
        p = os.path.join(*parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, 'w').close()
        return p

    def _package(self, folder, exe):
        root = os.path.join(self.tmp, 'cache')
        self._touch(root, folder, exe)
        self.api._download_stresstools = lambda **kw: root

    # --- törlés ---
    def test_a_gyartoi_eltavolito_a_hatterben_fejezi_be(self):
        # Az NSIS/RustDesk eltávolítója egy másolatban fut tovább, és azonnal visszatér.
        exe = self._touch(self.pf, 'RustDesk', 'rustdesk.exe')
        lnk = self._touch(self.pub, 'Desktop', 'RustDesk.lnk')
        self.api.vendor = ('RustDesk', 'uninstall.exe /S')
        real = self._sleep
        toolsinstall.sleep = lambda s: (real(s), self.now >= 8 and os.path.exists(exe) and shutil.rmtree(os.path.dirname(exe)))
        self.api.uninstall_service_tools(['rustdesk'])
        self.assertIn('✅', self.api.last()['status'], self.api.text())
        self.assertFalse(os.path.exists(lnk), 'az asztali parancsikon a semmibe mutat')

    def test_a_gyartoi_eltavolitora_nem_var_orokke(self):
        self._touch(self.pf, 'RustDesk', 'rustdesk.exe')
        self.api.vendor = ('RustDesk', 'uninstall.exe /S')
        self.api.uninstall_service_tools(['rustdesk'])
        self.assertLessEqual(self.now, 200)
        self.assertNotIn('✅', self.api.last()['status'])
        self.assertIn('fent van', self.api.text())

    def test_megse_a_torlesnel(self):
        a = self._touch(self.pf, 'FurMark', 'FurMark.exe')
        b = self._touch(self.pf, 'CPU-Z', 'cpuz_x64.exe')
        real = self.api.emit

        def emit(ev, data):
            real(ev, data)
            if '✅ FurMark' in str(data.get('log', '')):
                self.api._cancel_flag = True
        self.api.emit = emit
        self.api.uninstall_service_tools(['furmark', 'cpuz'])
        self.assertFalse(os.path.exists(a))
        self.assertTrue(os.path.exists(b), 'a Mégse után is törölt')
        status = self.api.last()['status']
        self.assertIn('Megszakítva', status)
        self.assertIn('CPU-Z', status)

    def test_mi_tortenik_torleskor(self):
        self._touch(self.pf, 'FurMark', 'FurMark.exe')
        cpuz = self._touch(self.pf86, 'CPU-Z', 'cpuz_x64.exe')
        self._touch(self.pf86, 'TeraCopy', 'TeraCopy.exe')
        self._touch(self.pf86, 'Prime95', 'prime95.exe')
        self._touch(self.pf86, 'Prime95', toollib_core.MANIFEST_NAME)
        with open(self.api._tool_install_record_path(), 'w', encoding='utf-8') as f:
            json.dump({'cpuz': {'exe': cpuz, 'dir': os.path.dirname(cpuz), 'lnk': ''}}, f)
        self.api._tool_vendor_uninstaller = lambda folder: ('TeraCopy', 'x.exe') if 'TeraCopy' in folder else None
        plan = {p['key']: p for p in self.api.get_tool_removal_plan(['furmark', 'cpuz', 'teracopy', 'prime95', 'gpuz'])}
        self.assertEqual({k: p['kind'] for k, p in plan.items()},
                         {'furmark': 'foreign', 'cpuz': 'own', 'teracopy': 'vendor', 'prime95': 'own', 'gpuz': 'none'})
        self.assertEqual(plan['furmark']['path'], os.path.join(self.pf, 'FurMark'))

    def test_a_torles_kerdese_kimondja_mi_torlodik(self):
        self._touch(self.pf, 'FurMark', 'FurMark.exe')
        self._touch(self.pf86, 'Prime95', 'prime95.exe')
        self._touch(self.pf86, 'Prime95', toollib_core.MANIFEST_NAME)
        d = self.api.describe_tool_removal(['furmark', 'prime95', 'gpuz'])
        self.assertEqual(d['count'], 2)
        own, foreign = d['text'].split('⚠️')
        self.assertIn(os.path.join(self.pf86, 'Prime95'), own)
        self.assertIn(os.path.join(self.pf, 'FurMark'), foreign)
        self.assertIn('TELJES', foreign)
        self.assertNotIn('TELJES', own)
        self.assertIn('GPU-Z', d['text'])
        self.assertEqual(self.api.describe_tool_removal(['gpuz'])['count'], 0)

    def test_a_kartya_tudja_mi_van_letoltve_es_mekkora(self):
        root = os.path.join(self.tmp, 'cache')
        with mock.patch.object(toollib_core, 'cache_root', lambda *a: root), \
                mock.patch.object(toollib_core, 'package_ready', lambda r, p: p == 'cpuz'):
            st = self.api.get_service_tools_status()
        self.assertTrue(st['cpuz']['cached'])
        self.assertFalse(st['gpuz']['cached'])
        self.assertEqual([k for k, v in st.items() if not v['mb'] > 0], [], 'hiányzó csomagméret')

    # --- telepítés ---
    def test_megse_a_telepitesnel(self):
        self._package('FurMark', 'FurMark.exe')
        one = self.api._install_one_tool

        def install(key, *a, **k):
            out = one(key, *a, **k)
            self.api._cancel_flag = True
            return out
        self.api._install_one_tool = install
        self.api.install_service_tools(['furmark', 'cpuz'])
        status = self.api.last()['status']
        self.assertIn('Megszakítva', status)
        self.assertIn('1 program telepítve', status)
        self.assertIn('CPU-Z', status)
        self.assertNotIn('❌', self.api.text())

    def test_megse_letoltes_kozben(self):
        class Resp(io.BytesIO):
            headers = {'Content-Length': str(40 * 262144)}
        seen = []

        def cb(done, total):
            seen.append(done)
            if len(seen) == 3:
                raise common.DownloadCancelled('megszakítva')
        dest = os.path.join(self.tmp, 'x.zip')
        with mock.patch('urllib.request.urlopen', return_value=Resp(b'x' * (40 * 262144))):
            with self.assertRaises(common.DownloadCancelled):
                common.download_with_cert_fallback(None, 'https://x', dest, progress_cb=cb)
        self.assertEqual(len(seen), 3)
        self.assertFalse(os.path.exists(dest), 'a félkész fájl ottmaradt')

    def test_futo_programra_nem_masol_ra(self):
        self._package('FurMark', 'FurMark.exe')
        exe = self._touch(self.pf86, 'FurMark', 'FurMark.exe')
        self.api.procs = ['77|' + exe]
        self.api.install_service_tools(['furmark'])
        self.assertIn('fut', self.api.text())
        self.assertIn('FurMark.exe', self.api.text())
        self.assertNotIn('✅', self.api.last()['status'])
        self.assertFalse([c for c in self.api.cmds if 'taskkill' in c], 'telepítéskor nem lövünk le semmit')

    def test_a_masolasi_hiba_olvashato(self):
        self._package('FurMark', 'FurMark.exe')
        errs = [('a%d' % i, 'b%d' % i, '[WinError 32] A fájl foglalt') for i in range(40)]
        with mock.patch.object(toolsinstall.shutil, 'copytree', side_effect=shutil.Error(errs)):
            self.api.install_service_tools(['furmark'])
        line = next(l for l in self.api.text().split('\n') if '❌ FurMark' in l)
        self.assertLess(len(line), 300)
        self.assertIn('40', line)

    def test_a_nyilvantartas_irasa_nem_hagy_csonkot(self):
        self.api._save_tool_install_records({'cpuz': {'exe': 'x'}})
        with mock.patch.object(toolsinstall.json, 'dump', side_effect=OSError('tele a lemez')):
            self.api._save_tool_install_records({'gpuz': {'exe': 'y'}})
        self.assertEqual(self.api._load_tool_install_records(), {'cpuz': {'exe': 'x'}})

    # --- indítás ---
    def test_dupla_kattintas_egyszer_indit(self):
        exe = self._touch(self.tmp, 'cache', 'CPU-Z', 'cpuz_x64.exe')
        launched, workers = [], []
        self.api._download_stresstools = lambda **kw: os.path.join(self.tmp, 'cache')
        self.api._launch_stress_exe = lambda *a, **k: launched.append(a) or 1234
        with mock.patch('app.gui.stress.threading.Thread', side_effect=lambda target, **k: workers.append(target) or mock.Mock()):
            self.api.start_stress_tool('cpuz')
            self.api.start_stress_tool('cpuz')       # az első még ellenőriz/letölt
            for w in workers:
                w()
            self.assertEqual(len(launched), 1, exe)
            self.api.start_stress_tool('cpuz')       # elindult: egy második példány szándékos
            workers[-1]()
        self.assertEqual(len(launched), 2)
        states = [(d['key'], d['busy']) for e, d in self.api.events if e == 'tool_starting']
        self.assertEqual(states, [('cpuz', True), ('cpuz', False)] * 2)

    def test_hibas_inditas_utan_ujra_indithato(self):
        self.api._toollib_last_error = 'nincs net'
        self.api._download_stresstools = lambda **kw: None
        with mock.patch('app.gui.stress.threading.Thread') as T:
            for _ in range(2):
                self.api.start_stress_tool('cpuz')
                T.call_args.kwargs['target']()
        self.assertEqual(T.call_count, 2)
        self.assertEqual(self.api.text().count('nincs net'), 2)

    def test_szerviz_helyesiras(self):
        import re
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        bad = []
        for rel in ['ui.html', 'README.md'] + [os.path.join(d, f) for d in ('app', 'app/gui', 'app/cli')
                                              for f in os.listdir(os.path.join(root, d)) if f.endswith('.py')]:
            with open(os.path.join(root, rel), encoding='utf-8') as f:
                bad += [f'{rel}:{n}' for n, l in enumerate(f, 1) if re.search('szervíz', l, re.I)]
        self.assertEqual(bad, [], 'helyesen: szerviz')


class ReportCancelTest(unittest.TestCase):
    """A folyamatablak „Leállítás” gombja a riportnál is működik; egy régi megszakítás nem ragad át."""

    def _run(self, press_at):
        from app.gui.report import GuiReportMixin
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, 'r.html')
        test = self

        class R(GuiReportMixin):
            _cancel_flag, _last_report_path = True, 'regi.html'     # egy KORÁBBI feladat megszakítása

            def __init__(s):
                s.events, s.cmds = [], []

            def emit(s, ev, data):
                s.events.append((ev, data))

            def _check_cancel(s):
                return s._cancel_flag

            def _run(s, cmd, **k):
                s.cmds.append(cmd)
                return _res()

            def _download_stresstools(s, **kw):
                test.assertFalse(s._cancel_flag, 'a régi megszakítás a riportot is leállítaná')
                if press_at == 'download':
                    s._cancel_flag = True
                return None

        api = R()

        def generate(run, exe, note, skip_system_disk=False, report=None, cancelled=None):
            run(['elso'])
            if press_at == 'collect':
                api._cancel_flag = True
            try:
                run(['masodik'])
            except Exception:
                pass        # a gyűjtő lemezenként elnyeli a hibát, a riport hiányosan elkészülne
            if cancelled():
                raise common.DownloadCancelled('megszakítva')
            open(path, 'w').close()
            return path
        with mock.patch('app.gui.report.report_core.generate_system_report', generate), \
                mock.patch('app.gui.report.report_core.find_smartctl', lambda d: None):
            out = api.generate_system_report('x')
        return api, out, path

    def test_megszakitas(self):
        for at, cmds in (('download', 0), ('collect', 1)):
            api, out, path = self._run(at)
            self.assertFalse(out['success'], at)
            self.assertTrue(out['cancelled'], at)
            self.assertEqual(len(api.cmds), cmds, at)
            self.assertFalse(os.path.exists(path), 'a hiányos riport ottmaradt')
            self.assertEqual(api._last_report_path, 'regi.html')
            self.assertIn('Megszakítva', api.events[-1][1]['status'])

    def test_regi_megszakitas_nem_szamit(self):
        api, out, path = self._run(None)
        self.assertEqual((out['success'], out['path']), (True, path))


class CliTest(unittest.TestCase):
    def test_a_cli_ugyanazt_a_torlesi_kerdest_teszi_fel(self):
        from app.cli import menu
        api = mock.Mock()
        api.get_service_tools_status.return_value = {'cpuz': {'installed': True, 'path': 'P'}}
        api.describe_tool_removal.return_value = {'count': 1, 'text': 'PONTOS LISTA', 'items': []}
        with mock.patch.object(menu, 'ui') as ui:
            ui.pick_indices.return_value = [0]
            ui.confirm.return_value = False
            menu._tools_uninstall(api)
            self.assertIn('PONTOS LISTA', ' '.join(str(c) for c in ui.mock_calls))
        api.uninstall_service_tools.assert_not_called()

    def test_a_legutobbi_riport_a_cli_bol_is_nyomtathato(self):
        from app.cli import menu
        api = mock.Mock(_last_report_path=None)
        api.get_last_report.return_value = {'path': 'r.html', 'when': '2026-12-20 10:00', 'model': 'LENOVO T14'}
        with mock.patch.object(menu, 'ui') as ui:
            ui.confirm.return_value = True
            menu._print_report(api)
            self.assertIn('LENOVO T14', ' '.join(str(c) for c in ui.mock_calls))
        api.print_via_store_printer.assert_called_once_with(True)


class ViewTest(unittest.TestCase):
    def test_a_felulet_harness(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('nincs node')
        here = os.path.dirname(os.path.abspath(__file__))
        r = subprocess.run([node, os.path.join(here, 'home_tools_view_harness.js'), os.path.join(here, '..', 'ui.html')],
                           capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertIn('MINDEN OK', r.stdout, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
