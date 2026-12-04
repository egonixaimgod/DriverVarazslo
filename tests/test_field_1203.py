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
from tests.test_clock import _ChainCase, _LastLeg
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


FXP = '{d04e05a6-594b-4fb6-a80d-01af5eed7d1d}'
MODES = '{d3993a3f-99c2-4402-b5ec-a92a0367664b}'
# A Realtek-effekt azonosítója a 12-kereso.md-ben csonkolva áll ({670173E1/E2-78CF-11E5-…}); a vége
# itt kitöltés. A többi azonosító és minden értéknév/-típus a fejlesztői gépről, élőben mérve.
RTK_SFX = '{670173E1-78CF-11E5-B65D-0050568A3F8A}'
RTK_MFX = '{670173E2-78CF-11E5-B65D-0050568A3F8A}'
MS_UI = '{5860E1C5-F95C-4a7a-8EC8-8AEF24F379A1}'
MS_SFX = '{C9453E73-8C5C-4463-9984-AF8BAB2F5447}'
HEADPHONE_NODE = '{DFF21CE2-F70F-11D0-B917-00A0C9223196}'
DEFAULT_MODE = '{C18E2F7E-933D-4965-B7D1-1EEF228D2AF3}'


def _dora_endpoint():
    return {'flow': 'Render', 'endpoint': '{0.0.0.00000000}.{aaaa}', 'label': 'Hangszórók - Realtek(R) Audio',
            'values': [(FXP + ',0', 'sz', HEADPHONE_NODE),           # csatlakozó-típus: SOHA nem effekt
                       (FXP + ',3', 'sz', MS_UI),                    # él (Microsoft)
                       (FXP + ',5', 'sz', RTK_SFX),                  # a törölt Realtek-effekt
                       (FXP + ',6', 'sz', RTK_MFX),
                       (MODES + ',5', 'multi', [DEFAULT_MODE]),      # feldolgozási mód: SOHA
                       ('{b725f130-47ef-101a-a5f1-02608c9eebac},10', 'sz', 'Realtek Audio Effects')]}


class DanglingAudioEffectTest(unittest.TestCase):
    """Dóra_PC (ASRock B550): a törölt ASRock-hangcsomag effektjére a hangkimenet beállítása tovább
    mutatott (12-kereso.md, a korábbi élő mérés); a felrakott csupasz Realtek-driver INF-je
    (HDXAsrok.inf 6.0.9703.1) egyetlen effektre sem hivatkozik (2026-12-04, letöltve, mérve)."""

    STATE = {MS_UI.upper(): 'ok', RTK_SFX: 'missing', RTK_MFX: 'missing'}

    def _sel(self, eps, state=None, mentioned=()):
        from app import audiofx_core
        st = {audiofx_core._norm_guid(k): v for k, v in (state or self.STATE).items()}
        return audiofx_core.select_dangling(eps, st, set(mentioned))

    def test_csak_a_halott_effekt_megy_a_csatlakozo_es_a_mod_marad(self):
        remove, unknown = self._sel([_dora_endpoint()])
        self.assertEqual(sorted(r['name'] for r in remove), [FXP + ',5', FXP + ',6'])
        self.assertEqual(unknown, [])

    def test_fent_levo_csomag_altal_emlitett_effekt_marad(self):
        remove, _ = self._sel([_dora_endpoint()], mentioned={RTK_SFX, RTK_MFX})
        self.assertEqual(remove, [])

    def test_nem_eldontheto_marad(self):
        remove, unknown = self._sel([_dora_endpoint()], state={MS_UI: 'ok', RTK_SFX: None, RTK_MFX: 'missing'})
        self.assertEqual([r['name'] for r in remove], [FXP + ',6'])
        self.assertEqual([u['name'] for u in unknown], [FXP + ',5'])

    def test_lista_csak_akkor_megy_ha_minden_eleme_halott(self):
        ep = {'flow': 'Render', 'endpoint': 'x', 'label': '',
              'values': [(FXP + ',13', 'multi', [RTK_SFX, RTK_MFX]), (FXP + ',14', 'multi', [RTK_SFX, MS_SFX])]}
        remove, _ = self._sel([ep], state={RTK_SFX: 'missing', RTK_MFX: 'missing', MS_SFX: 'ok'})
        self.assertEqual([r['name'] for r in remove], [FXP + ',13'])

    def test_inf_emlites_utf16_es_kapcsos_zarojel_nelkul(self):
        import os
        import shutil
        import tempfile
        from app import audiofx_core
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, 'oem12.inf'), 'wb') as f:
            f.write('[Strings]\r\nAPO_CLSID = "670173e1-78cf-11e5-b65d-0050568a3f8a"\r\n'.encode('utf-16-le'))
        with open(os.path.join(d, 'oem13.inf'), 'w', encoding='ascii') as f:
            f.write('nincs benne semmi\n')
        self.assertEqual(audiofx_core._inf_mentions({RTK_SFX, RTK_MFX}, d), {RTK_SFX})

    def _clean(self, readback_keeps=False):
        from app import audiofx_core
        deleted, lines = [], []
        reads = []

        def read():
            reads.append(1)
            ep = _dora_endpoint()
            if len(reads) > 1 and not readback_keeps:
                ep['values'] = [v for v in ep['values'] if v[0] not in (FXP + ',5', FXP + ',6')]
            return [ep]

        with mock.patch.object(audiofx_core, '_read_endpoints', read), \
                mock.patch.object(audiofx_core, '_com_state', lambda g: self.STATE.get(g, 'ok') if g != MS_UI.upper() else 'ok'), \
                mock.patch.object(audiofx_core, '_inf_mentions', lambda gs, d=None: set()), \
                mock.patch.object(audiofx_core, '_delete_value', lambda f, e, n: deleted.append(n)):
            quiet()
            rep = audiofx_core.clean_dangling_effects(log=lines.append)
        return rep, deleted, '\n'.join(lines)

    def test_torles_es_visszaolvasas(self):
        rep, deleted, text = self._clean()
        self.assertEqual(sorted(deleted), [FXP + ',5', FXP + ',6'])
        self.assertEqual(len(rep['removed']), 2)
        self.assertIn('Hangszórók - Realtek(R) Audio', text)
        self.assertNotIn('NEM sikerült', text)

    def test_ha_a_visszaolvasas_szerint_ott_maradt_nem_hamis_siker(self):
        rep, deleted, text = self._clean(readback_keeps=True)
        self.assertEqual(rep['removed'], [])
        self.assertEqual(len(rep['failed']), 2)
        self.assertIn('NEM sikerült kivenni', text)
        self.assertNotIn('hivatkozás kivéve', text)

    def test_semmi_teendo_eseten_nem_ir_ki_semmit(self):
        from app import audiofx_core
        lines = []
        with mock.patch.object(audiofx_core, '_read_endpoints', lambda: []):
            quiet()
            rep = audiofx_core.clean_dangling_effects(log=lines.append)
        self.assertEqual((rep['removed'], rep['failed'], lines), ([], [], []))


class BindUnchangedNoteTest(unittest.TestCase):
    """Dóra_PC 11-28 20:09:31: a pnputil a hálókártya SAJÁT példányára írt telepítést, a kártya a
    váltást újraindítás után végezte el - a napló mégis "gyerek-interfész"-t írt (hamis indoklás)."""
    NIC = r'PCI\VEN_10EC&DEV_8168&SUBSYS_81681849&REV_15\139E6D006B9C000000'
    OUT = ('Microsoft PnP Utility\n\nAdding driver package:  rt640x64.inf\nDriver package added successfully.\n'
           'Published Name:         oem14.inf\nDriver package installed on device: '
           r'PCI\VEN_10EC&DEV_8168&SUBSYS_81681849&REV_15\139E6D006B9C000000' '\n\n'
           'Total driver packages:  1\nAdded driver packages:  1\n')

    def test_sajat_peldany_nem_gyerek_interfesz(self):
        from app.gui.hwscan import bind_unchanged_note
        t = bind_unchanged_note('Realtek PCIe GbE Family Controller', 'rtcx21x64.inf', self.NIC, self.OUT)
        self.assertIn('SAJÁT példányára', t)
        self.assertIn('újraindítás után', t)
        self.assertNotIn('gyerek-interfész', t)

    def test_kompozit_usb_gyereke_marad_a_regi_szoveg(self):
        from app.gui.hwscan import bind_unchanged_note
        out = 'Driver package installed on device: USB\\VID_041E&PID_3274&MI_00\\7&887C350&4&0000\n'
        t = bind_unchanged_note('Sound Blaster Play! 4', 'usb.inf', r'USB\VID_041E&PID_3274\5&ABC&0&1', out)
        self.assertIn('gyerek-interfészére', t)


class ManualDeleteRunsAudioCleanupTest(unittest.TestCase):
    """A Driverek nézet törlése is befejezi a törlést (1. elv: minden törlő funkció) - de csak
    az ÉLŐ rendszeren: egy másik Windows-lemez törlésekor a futó gép hangbeállítása nem tartozik rá."""

    def _delete(self, offline):
        from tests.test_delete_truth import _Host, _res
        from app.gui import drivers as gdrv
        from app import audiofx_core

        class D(_Host, gdrv.GuiDriversMixin):
            pass

        d = D(lambda cmd, **k: _res('', 0))
        d.target_os_path = r'D:\\' if offline else None
        with mock.patch.object(audiofx_core, 'clean_dangling_effects', return_value={}) as m, \
                mock.patch('app.gui.drivers.time.sleep'):
            quiet()
            d.delete_drivers(['oem7.inf'])
        return m.call_count

    def test_elo_rendszeren_lefut(self):
        self.assertEqual(self._delete(offline=False), 1)

    def test_offline_lemeznel_nem(self):
        self.assertEqual(self._delete(offline=True), 0)


class SettleRunsAudioCleanupTest(_ChainCase):
    """A lánc a lezáró újraindítás ELŐTT takarít (utána a hangszolgáltatás tisztán indul)."""

    def test_lezaro_ag_hivja_az_ujrainditas_elott(self):
        from app import audiofx_core
        c = self.chain(('ok', 0.0), cls=_LastLeg, resume_mode=True)
        seen = []
        with mock.patch.object(audiofx_core, 'clean_dangling_effects',
                               side_effect=lambda log=None, **k: seen.append(len(c.reboots)) or {}):
            c.run_autofix()
        self.assertEqual(seen, [0])           # pontosan egyszer, és még az újraindítás előtt
        self.assertEqual(len(c.reboots), 1)


if __name__ == '__main__':
    unittest.main()
