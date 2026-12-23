"""Szellemeszköz-törlés: MINDEN nem jelenlévő eszköz megy (2026-12-23, explicit user decision: *„igen töröld ezeket is”*).

A `System`, `Net` és `SoftwareDevice` osztályt a szkript 2026-06-23 óta némán kihagyta, indoklás nélkül. Az egyetlen
kivétel a „Nyomtató-driverek megtartása” pipa: a hálózati nyomtató eszköze is ilyen osztályú lehet.

A generált szkript VALÓDI PowerShellben fut, de a `Get-PnpDevice` és a `Start-Process` csonk: a gép eszközeihez nem
nyúl. Az eszközök egy valódi gép eszközfájából valók (a nyomtató kitalált)."""
import subprocess
import unittest
from unittest import mock

from tests.catalog_stub import quiet
from tests.test_clock import _Chain
from app import ghost_core, win32
from app.gui import autofix as af
from app.wu_core import AUTOFIX_PRINTER_SKIP_CLASSES

NONE = '00000000-0000-0000-ffff-ffffffffffff'
PRN = '4d2b3f10-0a52-11ee-9f3a-7cd30a1b2c3d'
WAN = 'SWD\\MSRRAS\\MS_PPTPMINIPORT'
RADIO = 'SWD\\RADIO\\BLUETOOTH_001A7DDA7113'
HDA = 'PCI\\VEN_10DE&DEV_228E&SUBSYS_881D1043&REV_A1\\4&1FC990D7&0&0119'
MOUSE = "HID\\VID_1532&PID_00B9&MI_02\\8&227CC4F6&1&0000'x"           # aposztróf: az idézést is próbálja
LIVE = 'PCI\\VEN_10EC&DEV_8168&SUBSYS_81681849&REV_15\\CF64CEC28570000000'
QUEUE = 'SWD\\PRINTENUM\\{79E89C2A-F43C-4FA3-9877-DADC4459E8CD}'
WSD = 'SWD\\DAFWSDPROVIDER\\URN:UUID:4D2B3F10-0A52-11EE-9F3A-7CD30A1B2C3D'
DEVICES = [(WAN, 'Net', False, NONE), (RADIO, 'SoftwareDevice', False, NONE), (HDA, 'System', False, NONE),
           (MOUSE, 'HIDClass', False, 'b1'), (LIVE, 'Net', True, 'b2'), (QUEUE, 'PrintQueue', False, PRN),
           (WSD, 'SoftwareDevice', False, PRN)]
NODES = [{'id': i, 'cls': c, 'present': p, 'container': k, 'friendly': i, 'desc': i} for i, c, p, k in DEVICES]


def run_script(script, fail=(), gone=()):
    """A szkript a csonkokkal; vissza: (sorok, amire az eltávolítás elindult)."""
    q = lambda s: "'" + s.replace("'", "''") + "'"
    rows = ',\n'.join(f"[pscustomobject]@{{InstanceId={q(i)};PNPDeviceID={q(i)};Name={q(i)};PNPClass={q(c)};"
                      f"Present=${str(p).lower()}}}" for i, c, p, _k in DEVICES)
    stub = (f"$script:devs = @({rows})\n"
            f"$script:failIds = @({','.join(map(q, fail)) or q('-')})\n$script:goneIds = @({','.join(map(q, gone)) or q('-')})\n"
            "function Get-PnpDevice { [CmdletBinding()] param([switch]$PresentOnly, $InstanceId)\n"
            " if ($InstanceId) { $script:devs | Where-Object { $_.InstanceId -eq $InstanceId -and $script:goneIds -notcontains $_.InstanceId } }\n"
            " else { $script:devs } }\n"
            "function Start-Process { [CmdletBinding()] param($FilePath, $ArgumentList, [switch]$NoNewWindow, [switch]$PassThru,"
            " $RedirectStandardOutput, $RedirectStandardError)\n"
            " $id = $ArgumentList[1].Trim('\"'); Write-Host \"KILL: $id\"\n"
            " $o = [pscustomobject]@{Handle=1; ExitCode=0}\n"
            " if ($script:failIds -contains $id) { $o.ExitCode = 1 }\n"
            " $o | Add-Member ScriptMethod WaitForExit { param($ms) $true }\n"
            " $o | Add-Member ScriptMethod Dispose { }; $o }\n")
    out = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', stub + script], text=True,
                         encoding='utf-8', capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    lines = [x.strip() for x in out.stdout.splitlines() if x.strip()]
    return lines, [x[6:] for x in lines if x.startswith('KILL: ')]


class GhostScriptTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def test_minden_szellem_megy_a_jelenlevo_nem(self):
        lines, killed = run_script(ghost_core.build_ghost_ps())
        self.assertEqual(sorted(killed), sorted(i for i, _c, p, _k in DEVICES if not p))
        self.assertIn('TOTAL: 6', lines)

    def test_nyomtato_pipa_a_halozati_nyomtato_eszkozet_is_vedi(self):
        keep = ghost_core.printer_ghost_ids(NODES, AUTOFIX_PRINTER_SKIP_CLASSES)
        self.assertEqual(keep, [WSD])
        lines, killed = run_script(ghost_core.build_ghost_ps(AUTOFIX_PRINTER_SKIP_CLASSES, keep))
        self.assertEqual(sorted(killed), sorted([WAN, RADIO, HDA, MOUSE]))
        self.assertIn('SKIPPED: 2', lines)

    def test_a_szulovel_egyutt_eltunt_eszkoz_nem_sikertelen(self):
        lines, _ = run_script(ghost_core.build_ghost_ps(), fail=[WAN, HDA], gone=[WAN])
        self.assertIn(f'OK: {WAN}', lines)            # a pnputil hibát adott, de az eszköz már nincs meg
        self.assertIn(f'FAIL: {HDA}', lines)          # ez tényleg bent maradt
        self.assertIn('DONE: Törölve: 5 / 6', lines)


class ChainCallTest(unittest.TestCase):
    def setUp(self):
        quiet()

    def _script(self, skip, nodes):
        c, seen = _Chain(), []
        c._si = c._nw = None

        def popen(cmd, **k):
            seen.append(cmd[-1])
            return mock.Mock(stdout=iter(['DONE: Törölve: 0 / 0\n']), returncode=0, pid=1)
        with mock.patch.object(af.subprocess, 'Popen', side_effect=popen), \
                mock.patch.object(win32, 'enumerate_device_nodes', side_effect=nodes):
            c._delete_ghost_devices_sync(skip_classes=skip)
        return seen[0], c.text()

    def test_a_lanc_atadja_a_nyomtato_eszkozeit(self):
        script, _ = self._script(AUTOFIX_PRINTER_SKIP_CLASSES, lambda: NODES)
        self.assertIn(WSD, script)
        self.assertNotIn("-ne 'SoftwareDevice'", script)

    def test_pipa_nelkul_nincs_kivetel(self):
        script, _ = self._script(None, lambda: self.fail('nem kell eszközfa'))
        self.assertNotIn(WSD, script)

    def test_olvashatatlan_eszkozfa_eseten_a_dontes_ervenyes_marad_es_kimondja(self):
        def broken():
            raise OSError('CR=13')
        script, text = self._script(AUTOFIX_PRINTER_SKIP_CLASSES, broken)
        self.assertIn("-ne 'SoftwareDevice'", script)
        self.assertIn('szoftveres szellemeszközök', text)


if __name__ == '__main__':
    unittest.main()
