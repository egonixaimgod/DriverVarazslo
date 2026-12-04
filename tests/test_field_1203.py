"""2026-12-03-án letöltött terepi naplók (Build 447). A bemenetek a naplóból szó szerint.

1. Lenovo 20X4 (1 kattintásos fix): a Dolby Extension INF (WU, „Dolby - Extension -
   7.623.439.38”) modellenként más-más Dolby Store-alkalmazást kér; a program mind a 9-et
   feltette, a gépre csak a „Dolby Audio Premium” illett (az már fent volt). Ugyanez az
   NVIDIA INF-ben: a Section001-es GPU-k NEM kérik a vezérlőpultot, a Section007-esek igen.
2. Ugyanott: a katalógusból feltett szoftverkomponens-driverek után a komponens új példány-
   azonosítóval jelent meg (SWD\\DRIVERENUM\\{86F65302-…}#FMSRV&6&33063AE5&0 -> &6&2E1353CA&0),
   és 4 hamis „az eszköz most nincs jelen (kihúzták?)” jött."""

import json
import unittest
from unittest import mock

from tests.catalog_stub import quiet
from app import storeapps_core
from app.gui.hwscan import GuiHwScanMixin
from app.common import CommandResult

# A Dolby Extension INF szerkezete (modell-sor -> DDInstall -> .Software -> AddSoftware), a gép
# saját azonosítójával (a naplóból: INTELAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA5090).
DOLBY_INF = r"""
[Version]
Class = Extension

[Manufacturer]
%Dolby% = DAX3, NTamd64.10.0...19041

[DAX3.NTamd64.10.0...19041]
%Desc% = DAX3_Premium, INTELAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA5090
%Desc% = DAX3_Atmos, INTELAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA22E0
%Desc% = DAX3_Gaming, INTELAUDIO\FUNC_01&VEN_10EC&DEV_0287&SUBSYS_17AA3820

[DAX3_Premium.NT]
[DAX3_Premium.NT.Software]
AddSoftware = DolbyAudioPremium, , Premium_Install

[DAX3_Atmos.NT]
[DAX3_Atmos.NT.Software]
AddSoftware = DolbyAtmos, , Atmos_Install
AddSoftware = DolbyAccess, , Access_Install

[DAX3_Gaming.NT]
[DAX3_Gaming.NT.Software]
AddSoftware = DolbyAtmosforGaming, , Gaming_Install

[Premium_Install]
SoftwareType = 2
SoftwareID = pfn://DolbyLaboratories.DolbyAudioPremium_rz1tebttyb220

[Atmos_Install]
SoftwareType = 2
SoftwareID = pfn://DolbyLaboratories.DolbyAtmos_rz1tebttyb220

[Access_Install]
SoftwareType = 2
SoftwareID = pfn://DolbyLaboratories.DolbyAccess_rz1tebttyb220

[Gaming_Install]
SoftwareType = 2
SoftwareID = pfn://DolbyLaboratories.DolbyAtmosforGaming_rz1tebttyb220
"""

# Az NVIDIA INF (oem12.inf, 2026-12-03, a fejlesztői gépről) idevágó sorai szó szerint.
NVIDIA_INF = r"""
[Manufacturer]
%NVIDIA_A% = NVIDIA_Devices,NTamd64.10.0...17134,NTamd64.10.0...26200

[NVIDIA_Devices.NTamd64.10.0...17134]
%NVIDIA_DEV.1E07.1435.10DE% = Section001, PCI\VEN_10DE&DEV_1E07&SUBSYS_143510DE
%NVIDIA_DEV.1E30%           = Section007, PCI\VEN_10DE&DEV_1E30

[Section001.Software]
AddSoftware = NVIDIA CoInstaller Display.Driver, 0, nv_software_install64

[Section007.Software]
AddSoftware = NVIDIA CoInstaller Display.Driver, 0, nv_software_install64
AddSoftware = NVIDIACorp.NVIDIAControlPanel, 0, nv_store_software_CPL_install64

[nv_software_install64]
SoftwareType = 1
SoftwareBinary = %13%\NvContainerSetup.exe

[nv_store_software_CPL_install64]
SoftwareType = 2
SoftwareID = pfn://NVIDIACorp.NVIDIAControlPanel_56jybvy8sckqj
SoftwareVersion = 8.1.944.0
"""

LENOVO_AUDIO = [r'INTELAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA5090&REV_1000',
                r'INTELAUDIO\FUNC_01&VEN_10EC&DEV_0257&SUBSYS_17AA5090']


def _pfns(apps):
    return sorted(a['pfn'] for a in apps)


class StoreAppPerDeviceTest(unittest.TestCase):
    def test_dolby_csak_a_gepre_illo_alkalmazas(self):
        self.assertEqual(_pfns(storeapps_core.parse_inf_store_apps(DOLBY_INF, [LENOVO_AUDIO])),
                         ['DolbyLaboratories.DolbyAudioPremium_rz1tebttyb220'])

    def test_nvidia_section001_nem_ker_vezerlopultot(self):
        self.assertEqual(storeapps_core.parse_inf_store_apps(
            NVIDIA_INF, [[r'PCI\VEN_10DE&DEV_1E07&SUBSYS_143510DE&REV_A1', r'PCI\VEN_10DE&DEV_1E07&SUBSYS_143510DE']]), [])

    def test_nvidia_section007_keri(self):
        self.assertEqual(_pfns(storeapps_core.parse_inf_store_apps(
            NVIDIA_INF, [[r'PCI\VEN_10DE&DEV_1E30&SUBSYS_12BA10DE&REV_A1', r'PCI\VEN_10DE&DEV_1E30']])),
            ['NVIDIACorp.NVIDIAControlPanel_56jybvy8sckqj'])

    def test_eszkoz_nelkul_vagy_ha_semmi_nem_illik_a_regi_mod(self):
        # Nem dönthető el -> minden kért alkalmazás (a régi viselkedés), nem csendes üres lista.
        self.assertEqual(len(storeapps_core.parse_inf_store_apps(DOLBY_INF)), 4)
        self.assertEqual(len(storeapps_core.parse_inf_store_apps(DOLBY_INF, [[r'PCI\VEN_1234&DEV_5678']])), 4)


class SoftwareComponentNewInstanceTest(unittest.TestCase):
    OLD = r'SWD\DRIVERENUM\{86F65302-34A5-441C-8E16-C05C2D9E6151}#FMSRV&6&33063AE5&0'
    NEW = r'SWD\DRIVERENUM\{86F65302-34A5-441C-8E16-C05C2D9E6151}#FMSRV&6&2E1353CA&0'

    def _run_verify(self, present):
        quiet()
        new = self.NEW

        class S(GuiHwScanMixin):
            target_os_path = None

            def __init__(self):
                self.log = []

            def emit(self, ev, data=None):
                if isinstance(data, dict) and data.get('log'):
                    self.log.append(data['log'])

            def _run(self, cmd, **k):
                return CommandResult(0, json.dumps(present), '')

            def _get_installed_driver_info(self):
                return {new: {'version': '0.1.1.156', 'date': '2026-07-26', 'provider': 'Fortemedia', 'inf': 'oem63.inf'}}

        s = S()
        with mock.patch('app.gui.hwscan.time.sleep'):
            rolled = s._verify_generic_replacements([({'name': 'Fortemedia APO Control Service',
                                                       'hwid': r'SWC\VEN_1319&SID_0001', 'pnp_id': self.OLD},
                                                      ['oem63.inf'])])
        return rolled, '\n'.join(s.log)

    def test_uj_peldany_a_hardver_azonositoval_megvan(self):
        # A SWD\DRIVERENUM törzsön több komponens ül -> a törzs nem azonosít; a HWID igen.
        present = [{'PNPDeviceID': self.NEW, 'ConfigManagerErrorCode': 0, 'HardwareID': [r'SWC\VEN_1319&SID_0001']},
                   {'PNPDeviceID': r'SWD\DRIVERENUM\{5B3B2B1F-0000-0000-0000-000000000000}#RTKHSA&6&1&0',
                    'ConfigManagerErrorCode': 0, 'HardwareID': [r'SWC\VEN_10EC&HID_0001']}]
        rolled, text = self._run_verify(present)
        self.assertEqual(rolled, 0)
        self.assertNotIn('nincs jelen', text)
        self.assertIn('gyári driver működik', text)

    def test_ha_tenyleg_nincs_jelen_tovabbra_is_jelzi(self):
        present = [{'PNPDeviceID': r'SWD\DRIVERENUM\{5B3B2B1F-0000-0000-0000-000000000000}#RTKHSA&6&1&0',
                    'ConfigManagerErrorCode': 0, 'HardwareID': r'SWC\VEN_10EC&HID_0001'}]
        rolled, text = self._run_verify(present)
        self.assertIn('nincs jelen', text)


class AlreadyGoneDeleteTest(unittest.TestCase):
    """10:10:14 - oem44.inf (synsmbdrv.inf): a csomag a synrawpdo.inf eltávolításával már lekerült,
    a pnputil 0xE000023C-t adott -> "nem lehetett eltávolítani" volt a képernyőn."""
    OUT = ('Microsoft PnP Utility\n\nIgnoring /force when used with /uninstall to delete driver package.\n'
           'Driver package uninstalled.\nFailed to delete driver package: A megadott fájl nem egy telepített OEM IMF fájl.\n')

    def test_mar_nincs_fent_az_siker(self):
        from app import drivers_core
        quiet()
        self.assertTrue(drivers_core.delete_succeeded(CommandResult(3758096956, self.OUT, '')))

    def test_hasznalatban_tovabbra_is_bukas(self):
        from app import drivers_core
        out = ('Driver package uninstalled.\nFailed to delete driver package: Legalább egy olyan eszköz van '
               'telepítve jelenleg, amely a megadott INF fájlt használja.\n')
        self.assertFalse(drivers_core.delete_succeeded(CommandResult(3758096957, out, '')))


class OfficeActivatorBlockedTest(unittest.TestCase):
    """11:17:38-11:18:25 - négy kattintás, mind „✅ Az aktiváló elindult”; a Defender letiltotta
    (a felhasználó szerint). A segéd cmd kódja 0 volt, a verdikt csak ebből jött."""

    def _run(self, defender_removes):
        import os
        import tempfile
        import shutil
        from app import winact_core
        from app.gui.winact import GuiWinActMixin
        quiet()
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bat = os.path.join(tmp, 'mas.cmd')
        open(bat, 'w').close()

        def launch(path):
            if defender_removes:
                os.remove(path)

        class S(GuiWinActMixin):
            target_os_path = None

            def __init__(self):
                self.ev = []

            def emit(self, ev, data=None):
                self.ev.append((ev, data))

            def _safe_thread(self, name, fn):
                fn()

            def _stress_dl_progress_emitter(self, label):
                return None

            def _run(self, *a, **k):
                return CommandResult(0, '', '')

        s = S()
        with mock.patch.object(winact_core, 'office_activator_plan',
                               return_value={'ready': True, 'mode': 'run', 'url': 'u', 'bat': 'mas.cmd', 'text': ''}), \
                mock.patch.object(winact_core, 'download_office_activator', return_value=(tmp, ['mas.cmd'])), \
                mock.patch.object(winact_core, 'launch_activator_bat', side_effect=launch), \
                mock.patch('time.sleep'):
            s.activate_office()
        return [d for e, d in s.ev if e == 'officeact_result'][0]

    def test_eltunt_script_nem_siker(self):
        res = self._run(defender_removes=True)
        self.assertFalse(res['ok'])
        self.assertIn('vírusirtó', res['text'])

    def test_helyen_maradt_script_elindult(self):
        self.assertTrue(self._run(defender_removes=False)['ok'])


if __name__ == '__main__':
    unittest.main()
