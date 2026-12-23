"""Az otthoni gép első fixe, Build 476 (2026-12-23, ASRock B450M Pro4, RTX 5070, 10 perc 5 mp).

1. Az MSI Afterburner automatikus indítása a fix után KIKAPCSOLVA maradt: egy FUTÓ feladat a letiltás után is
   `State=Running` (élőben mérve, `Settings.Enabled=False` mellett), a program ezt sikertelen tiltásnak vette, nem
   jegyezte fel, ezért a végén nem is kapcsolta vissza.
2. A kikapcsolt PS4-kontroller párosítása lekerült, ami szándékos (HidBth 4: „Initial connection to Bluetooth HID device failed. The
   device has been removed as a personal or paired device”), a záró jelentés viszont
   hibának írta, és újraindítást kért.
3. Az ACM-zár feladata megvolt, a szkriptje nem: a felület „él”-nek mutatta, pedig nem csinált semmit.

A generált szkriptek VALÓDI PowerShellben futnak, csonkolt feladat- és folyamat-parancsokkal."""
import json
import html
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401
from tests.catalog_stub import quiet
from tests.test_clock import _ChainCase
from app import bluetooth_core as bt, colormgmt_core as cm, overlay_core, vendorupd_core as vu
from app.common import CommandResult

STUB = r"""
$script:dvTasks = @{}
function AddT($path, $name, $exe, $enabled, $running) { $script:dvTasks[$path + $name] = [pscustomobject]@{ TaskPath=$path; TaskName=$name
  Actions=@([pscustomobject]@{Execute=$exe}); Settings=[pscustomobject]@{Enabled=$enabled}; Run=$running } }
function Get-ScheduledTask { [CmdletBinding()] param($TaskName, $TaskPath)
  foreach ($x in @($script:dvTasks.Values)) { if ($TaskName -and ($x.TaskPath + $x.TaskName) -ne ($TaskPath + $TaskName)) { continue }
    $s = if ($x.Run) { 'Running' } elseif ($x.Settings.Enabled) { 'Ready' } else { 'Disabled' }
    $x | Add-Member -NotePropertyName State -NotePropertyValue $s -Force -PassThru } }
function Disable-ScheduledTask { [CmdletBinding()] param($TaskName, $TaskPath) $script:dvTasks[$TaskPath + $TaskName].Settings.Enabled = $false }
function Enable-ScheduledTask { [CmdletBinding()] param($TaskName, $TaskPath) if (-not $script:deny) { $script:dvTasks[$TaskPath + $TaskName].Settings.Enabled = $true } }
function Get-Process { }
function Stop-Process { throw 'nem fut' }
function Get-ItemProperty { }
function Get-CimInstance { }
function Start-Sleep { }
"""
AB = "AddT '\\' 'MSIAfterburner' 'C:\\Program Files (x86)\\MSI Afterburner\\MSIAfterburner.exe' "


def ps_runner(setup):
    def run(cmd, **_k):
        r = subprocess.run(['powershell', '-NoProfile', '-Command', '-'], input=STUB + setup + '\n' + cmd[-1] + '\n\n',
                           capture_output=True, text=True, timeout=60)
        return CommandResult(r.returncode, r.stdout, r.stderr)
    return run


class RunningTaskTest(unittest.TestCase):
    def setUp(self):
        quiet()
        self.dir = tempfile.mkdtemp(prefix='dv_ab_')
        self.path = os.path.join(self.dir, 'allapot.json')

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def disable(self, setup):
        return overlay_core.fix_disable(ps_runner(setup), self.path, exists=lambda p: True)

    def saved(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path, encoding='utf-8') as f:
            return json.load(f)['tasks']

    def test_futo_feladat_letiltasa_feljegyezve(self):
        r = self.disable(AB + '$true $true')
        self.assertEqual(r['problems'], [])
        self.assertEqual(self.saved(), ['\\MSIAfterburner'])

    def test_amit_a_felhasznalo_tiltott_le_azt_nem_jegyzi(self):
        """Fut, de már le volt tiltva: a fix végén sem kapcsolhatjuk be."""
        r = self.disable(AB + '$false $true')
        self.assertEqual((r['problems'], self.saved()), ([], []))

    def test_visszakapcsolas(self):
        for running in ('$false', '$true'):
            with open(self.path, 'w', encoding='utf-8') as f:
                json.dump({'tasks': ['\\MSIAfterburner']}, f)
            r = overlay_core.fix_restore(ps_runner(AB + '$false ' + running), self.path)
            self.assertEqual((r['restored'], r['problems']), (['\\MSIAfterburner'], []))
            self.assertFalse(os.path.exists(self.path))

    def test_ami_letiltva_maradt_az_nem_siker_akkor_sem_ha_fut(self):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({'tasks': ['\\MSIAfterburner']}, f)
        r = overlay_core.fix_restore(ps_runner('$script:deny = $true\n' + AB + '$false $true'), self.path)
        self.assertEqual((r['restored'], len(r['problems'])), ([], 1))
        self.assertTrue(os.path.exists(self.path))

    def test_lenovo_vantage_ugyanigy(self):
        d = '\\Lenovo\\Vantage\\Schedule\\'
        exe = 'C:\\Program Files (x86)\\Lenovo\\VantageService\\4.3.50.0\\ScheduleEventAction.exe'
        run = ps_runner(f"AddT '{d}' 'Weekly' '{exe}' $true $true\nAddT '{d}' 'Kezzel' '{exe}' $false $true")
        r = vu.fix_disable(run, self.path, exists=lambda p: True)
        self.assertEqual((r['changed'], r['problems']), (['Weekly'], []))
        self.assertEqual(self.saved(), [d + 'Weekly'])
        r = vu.fix_restore(ps_runner(f"$script:deny = $true\nAddT '{d}' 'Weekly' '{exe}' $false $true"), self.path)
        self.assertEqual((r['restored'], len(r['problems'])), ([], 1))


PAD = [{'id': 'BTHENUM\\Dev_8430951E43C0\\8&2de26ef3&0&BluetoothDevice_8430951E43C0', 'name': 'Wireless Controller'},
       {'id': 'BTHENUM\\{00001200-0000-1000-8000-00805f9b34fb}_VID&0002054c_PID&09cc\\8&2de26ef3&0&8430951E43C0_C00000000',
        'name': 'Device Identification Service'},
       {'id': 'BTHENUM\\{00001124-0000-1000-8000-00805f9b34fb}_VID&0002054c_PID&09cc\\8&2de26ef3&0&8430951E43C0_C00000000',
        'name': 'Bluetooth HID Device'}]
LE = {'id': 'BTHLEDEVICE\\{00001812-0000-1000-8000-00805f9b34fb}_Dev_VID&02045e_PID&0b13_REV&0509_d52c42b1345b\\9&1&0&0010',
      'name': 'Bluetooth Low Energy GATT compliant HID device'}
PAD_HID = {'id': 'HID\\{00001124-0000-1000-8000-00805f9b34fb}_VID&0002054c_PID&09cc\\9&1&0&0000', 'name': 'HID-compliant game controller'}
NIC = {'id': 'PCI\\VEN_10EC&DEV_8168\\1', 'name': 'Realtek PCIe GbE Family Controller'}


class LostPairingTest(_ChainCase):
    def report(self, gone, paired):
        c = self.chain(('ok', 0.0))
        with mock.patch('app.win32.enumerate_device_nodes', return_value=[]), \
                mock.patch.object(bt, 'paired_addresses', return_value=paired):
            c._emit_broken_since(gone)
        return c.text()

    def test_a_lekerult_parositas_nem_hiba(self):
        """Explicit user decision, 2026-12-23: *„egyáltalán nem probléma … SŐT ez a lényege”*."""
        t = self.report(PAD, {'3b9ed7071c80'})
        self.assertIn('ℹ️ Lekerült a Bluetooth-párosítása: Wireless Controller', t)
        self.assertNotIn('Device Identification Service', t)
        self.assertIn('párosítsd újra', t)
        self.assertNotIn('⚠️', t)
        self.assertNotIn('TEENDŐ', t)
        self.assertIn('✅ Minden más hardvereszköz', t)

    def test_a_parositas_megvan_vagy_nem_tudjuk(self):
        for paired in ({'8430951e43c0'}, None):
            t = self.report(PAD, paired)
            self.assertNotIn('Lekerült', t)
            self.assertIn('kapcsold be', t)

    def test_a_tobbi_eszkoz_teendoje_marad(self):
        t = self.report(PAD + [NIC], set())
        self.assertIn('⚠️ 1 eszköz a fix ELŐTT', t)
        self.assertNotIn('Minden más hardvereszköz', t)
        self.assertIn('Realtek PCIe GbE Family Controller - nincs meg a gépben', t)
        self.assertIn('indítsd újra a gépet', t)
        self.assertIn('párosítsd újra', t)

    def test_cim_kinyerese(self):
        got, rest = bt.split_lost_devices(PAD + [PAD_HID, LE, NIC])
        self.assertEqual(got, [('8430951e43c0', 'Wireless Controller'), ('d52c42b1345b', LE['name'])])
        self.assertEqual(rest, [NIC])
        self.assertEqual(bt.split_lost_devices([PAD_HID]), ([], [PAD_HID]))    # nincs mihez kötni: nem tűnhet el


class GuardScriptMissingTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def refresh(self, with_script):
        d = tempfile.mkdtemp(prefix='dv_guard_')
        self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.object(cm, '_guard_dir', return_value=d), \
                mock.patch.object(cm, 'install_guard', return_value=(True, 'ok')) as ig:
            path = cm.guard_script_path(cm.ACM_GUARD)
            if with_script:
                with open(path, 'w', encoding='utf-8-sig', newline='\r\n') as fh:
                    fh.write(cm.guard_script_text(cm.ACM_GUARD))
            exe, args = cm.guard_action(path)
            run = mock.Mock(return_value=CommandResult(
                0, f'<Command>{exe}</Command><Arguments>{html.escape(args)}</Arguments>', ''))
            return cm.refresh_guard(run, cm.ACM_GUARD), ig.call_count

    def test_hianyzo_szkript_ujra_felkerul(self):
        self.assertEqual(self.refresh(False), (True, 1))

    def test_ep_zarhoz_nem_nyul(self):
        self.assertEqual(self.refresh(True), (False, 0))


if __name__ == '__main__':
    unittest.main()
