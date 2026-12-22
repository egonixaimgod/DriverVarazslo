"""A lánc 2026-12-22-i átnézése (30 nap terepi naplója, explicit user decision: „csinald meg mindent”).

1. nincs WU-halasztás: amit a WU ad, azonnal felmegy;
2. a több eszközre illő WU-csomag a rászoruló eszközt kapja;
3. félbemaradt keresés / le nem jött csomag után nincs „KÉSZ”;
4. jelszót kérő gépnél figyelmeztetés a fix indítása előtt;
5. a két kiegészítő WU-keresés lábanként egyszer, a fix 10 mp helyett az eszköztelepítési sorra várunk.
Plusz: regresszió-javítás eredeti INF-névvel, beragadt törlés listája, bukott `shutdown`."""
import unittest
from types import SimpleNamespace
from unittest import mock

import tests
from tests.catalog_stub import quiet
from tests.test_clock import _Chain, _ChainCase, _LastLeg, _res
from app import win32, wu_core
from app.gui import autofix as af
from app.gui.hwscan import GuiHwScanMixin

# A Build 339-es B450M-napló esete (WU: 2017-es AMD SMBus), nyers PnP-alakban.
SMB = r'PCI\VEN_1022&DEV_790B&SUBSYS_FFFF1849&REV_61'
SMB_PNP = SMB + r'\3&11583659&0&A0'
RAW_SMB = {'Name': 'AMD SMBus', 'PNPClass': 'System', 'PNPDeviceID': SMB_PNP, 'ConfigManagerErrorCode': 0,
           'HardwareID': [SMB, r'PCI\VEN_1022&DEV_790B&SUBSYS_FFFF1849'], 'CompatibleID': []}
WU_SMB = {'UpdateID': 'u1', 'Title': 'Advanced Micro Devices, Inc - System - 5.12.0.38',
          'HardwareID': r'PCI\VEN_1022&DEV_790B', 'DriverVerDate': '2017-08-30', 'DriverClass': 'OtherHardware'}
INBOX = {'inf': 'machine.inf', 'version': '10.0.19041.1', 'date': '2006-06-21', 'provider': 'Microsoft'}
CAT_SMB = {'hwid': SMB, 'pnp_id': SMB_PNP, 'name': 'AMD SMBus', 'cat_guid': 'g1', 'wu_date': '2026-07-08',
           'wu_title': 'MS Katalógus: Advanced Micro Devices, Inc - System - 2.0.0.29'}


class _Proc:
    returncode = 0

    def wait(self, *a, **k):
        return 0


class _RealScan(_LastLeg):
    """Telepítő láb a VALÓDI _scan_and_install_wu_sync-kel; a külvilág (WMI, WU, katalógus, telepítő) csonk."""

    _si, _nw = None, 0
    _scan_and_install_wu_sync = af.GuiAutofixMixin._scan_and_install_wu_sync
    _reconcile_wu_catalog = staticmethod(GuiHwScanMixin._reconcile_wu_catalog)

    def __init__(self, **k):
        super().__init__(resume_mode=True, **k)
        self.pnp = [RAW_SMB]            # lista = minden kör ezt kapja; None = a lekérdezés bukott
        self.wu = []
        self.inst = {SMB_PNP.upper(): INBOX}
        self.script_ends = True         # False = a PowerShell zárósor nélkül meghalt
        self.outcome = lambda title: [f'OK: {title}']
        self.found, self.dl_failed, self.cat_error, self.cat_installed = [], [], None, 0
        self.searches, self.requested, self.cat_calls = [], [], 0
        self._wu_search_error = ('', '')

    def _query_pnp_devices(self):
        return self.pnp() if callable(self.pnp) else self.pnp

    def _search_wu_api(self, online=True, **k):
        self.searches.append(dict(k, online=online))
        return list(self.wu)

    def _get_installed_driver_info(self):
        return dict(self.inst)

    def _driver_list_checked(self, *a, **k):
        return [], ''

    def _get_third_party_drivers(self, *a, **k):
        return []

    def _catalog_search_collect(self, devs, inst=None):
        self.cat_calls += 1
        self._catalog_unreached = []
        if self.cat_error:
            raise self.cat_error
        return [dict(f) for f in self.found]

    def _install_catalog_sync(self, found, task_id=None):
        self._catalog_dl_failed = [f for f in found if f['name'] in self.dl_failed]
        self._catalog_no_bind = []
        return self.cat_installed, len(self._catalog_dl_failed), False


class _ScanCase(_ChainCase):
    def leg(self, c, closing=False, abort=None):
        """A teljes láb (`run_autofix`) lefuttatása; `closing` = az ülepítő újraindítás és az újrakötés után."""
        def _build(target_uids=(), **k):
            c.requested.append(list(target_uids))
            return 'PS'

        def _lines(proc, run, **k):
            uids = c.requested[-1]
            by_uid = {w['UpdateID']: w['Title'] for w in c.wu}
            yield 'INIT: x'
            yield f'TOTAL: {len(uids)}'
            for u in uids:
                if c.script_ends:                # a legrosszabb eset: még a FOUND sorok előtt halt meg
                    yield f'FOUND: {by_uid[u]}'
                yield from c.outcome(by_uid[u])
                if abort:
                    raise wu_core.WuProcessAborted(abort)
            if c.script_ends:
                yield 'DONE: Sikeres=?, Sikertelen=?'
        if closing:
            c._autofix_stats_set('settle_done', True)
            c._autofix_stats_set('rebind_done', True)
        with mock.patch.object(af, '_build_wu_install_ps', side_effect=_build), \
                mock.patch.object(af, '_iter_process_lines', side_effect=_lines), \
                mock.patch.object(af.subprocess, 'Popen', return_value=_Proc()), \
                mock.patch.object(af, 'is_reboot_pending', return_value=False), \
                mock.patch.object(af.dupdrivers_core, 'auto_cleanup_duplicates'), \
                mock.patch.object(af.time, 'sleep'):
            c.run_autofix()
        self.assertFalse([p for e, p in c.emitted if e == 'task_error'], c.text()[-800:])
        return c

    def scan(self, **attrs):
        c = self.chain(('ok', 0.0), cls=_RealScan)
        c._autofix_stats_clear()                 # az alesetek ugyanabban a mappában futnak
        for k, v in attrs.items():
            setattr(c, k, v)
        return c


class NoWuDeferralTest(_ScanCase):
    """Explicit user decision, 2026-12-22: „inkabb legyen mindenen egy driver” - a WU-csomag nem vár a
    katalógus újabb kiadására (a 2026-09-27-i halasztás visszavonva)."""

    def test_a_wu_csomag_azonnal_felmegy_akkor_is_ha_a_katalogusban_ujabb_van(self):
        c = self.scan(wu=[WU_SMB], found=[CAT_SMB])
        order = []
        real_cat = c._catalog_search_collect
        c._catalog_search_collect = lambda *a, **k: (order.append('katalógus'), real_cat(*a, **k))[1]
        c.outcome = lambda t: (order.append('WU-telepítés'), [f'OK: {t}'])[1]
        self.leg(c)
        self.assertEqual(c.requested[0], ['u1'])
        self.assertEqual(order[0], 'WU-telepítés')
        self.assertNotIn('ÚJABB kiadása kerül fel', c.text())

    def test_nincs_halaszto_kod(self):
        import inspect
        self.assertFalse(hasattr(af.GuiAutofixMixin, '_defer_wu_to_newer_catalog'))
        self.assertNotIn('wu_deferred', inspect.getsource(af))


class WuMatchNeedyDeviceTest(unittest.TestCase):
    """Egy WU-csomag két eszközre illik, az egyiken már fent van: a másik nem maradhat ki."""

    A = {'id': 'a', 'pnp_id': r'PCI\VEN_8086&DEV_15F3&SUBSYS_11111111&REV_03\1', 'name': 'NIC A', 'err_code': 0,
         'all_hwids': [r'PCI\VEN_8086&DEV_15F3&SUBSYS_11111111&REV_03', r'PCI\VEN_8086&DEV_15F3']}
    B = {'id': 'b', 'pnp_id': r'PCI\VEN_8086&DEV_15F3&SUBSYS_22222222&REV_03\2', 'name': 'NIC B', 'err_code': 0,
         'all_hwids': [r'PCI\VEN_8086&DEV_15F3&SUBSYS_22222222&REV_03', r'PCI\VEN_8086&DEV_15F3']}
    WU = {'UpdateID': 'u9', 'Title': 'Intel - Net - 2.1.3.15', 'HardwareID': r'PCI\VEN_8086&DEV_15F3',
          'DriverVerDate': '2023-01-01'}
    CUR = {'version': '2.1.3.15', 'date': '2023-01-01', 'provider': 'Intel', 'inf': 'oem5.inf'}

    def run_match(self, devs, inst):
        with quiet_ctx():
            m = wu_core._match_wu_updates_to_devices([self.WU], devs)
            return wu_core._filter_wu_downgrades(m, {'u9': self.WU}, inst)

    def test_a_raszorulo_eszkoz_kapja_barmilyen_sorrendben(self):
        cases = {'hibakódos': (28, {}),
                 'Windows-alapdriveres': (0, dict(INBOX, inf='netrtwlane.inf')),
                 'régebbi gyári': (0, dict(self.CUR, version='1.0.2.6', date='2020-01-01'))}
        for nev, (err, inst_b) in cases.items():
            b = dict(self.B, err_code=err)
            inst = {self.A['pnp_id'].upper(): self.CUR}
            if inst_b:
                inst[b['pnp_id'].upper()] = inst_b
            for devs in ([self.A, b], [b, self.A]):
                kept, _skipped = self.run_match(devs, inst)
                self.assertEqual([m['device']['name'] for m in kept], ['NIC B'], (nev, [d['name'] for d in devs]))

    def test_ha_mindketton_fent_van_tovabbra_is_kiesik(self):
        inst = {d['pnp_id'].upper(): self.CUR for d in (self.A, self.B)}
        kept, skipped = self.run_match([self.A, self.B], inst)
        self.assertEqual(kept, [])
        self.assertEqual([s['label'] for s in skipped], ['Már telepítve'])

    def test_a_kezi_szken_ugyanazt_a_valasztast_hasznalja(self):
        import inspect
        self.assertIn('wu_match_target_device(', inspect.getsource(GuiHwScanMixin.start_hw_scan))
        b = dict(self.B, err_code=28)
        m = wu_core._match_wu_updates_to_devices([self.WU], [self.A, b])[0]
        dev = wu_core.wu_match_target_device(m, self.WU, {self.A['pnp_id'].upper(): self.CUR})
        self.assertEqual(dev['name'], 'NIC B')


class quiet_ctx:
    def __enter__(self):
        quiet()

    def __exit__(self, *a):
        return False


class IncompleteSearchIsNotDoneTest(_ScanCase):
    """4. elv: ha a keresés vagy a letöltés félbemaradt, a láb nem mondhat „minden driver fent van”-t."""

    def _broken_legs(self):
        yield 'WMI-eszközlista bukott', dict(pnp=lambda it=iter([None] * 9): next(it)), None
        yield 'katalógus-kör kivétel', dict(cat_error=RuntimeError('teszt')), None
        yield '30 perces watchdog', dict(wu=[WU_SMB], outcome=lambda t: []), 'hang'
        yield 'katalógus-csomag nem jött le', dict(found=[CAT_SMB], dl_failed=['AMD SMBus']), None
        yield 'WU-csomag nem jött le', dict(wu=[WU_SMB], outcome=lambda t: [f'FAIL: [LETÖLTÉS HIBA] {t} - 0x80240438']), None
        yield 'WU-csomag nem jött le (kóddal)', dict(wu=[WU_SMB], outcome=lambda t: [f'FAIL: [LETÖLTÉS HIBA kód=4] {t}']), None
        yield 'a telepítő szkript hibára futott', dict(wu=[WU_SMB], outcome=lambda t: ['ERROR: 0x80240438']), None
        yield 'a telepítő szkript zárósor nélkül meghalt', dict(wu=[WU_SMB], outcome=lambda t: [], script_ends=False), None

    def test_ulepito_ujrainditas_elott(self):
        for nev, attrs, abort in self._broken_legs():
            with self.subTest(nev):
                c = self.leg(self.scan(**attrs), abort=abort)
                self.assertNotIn('Minden driver fent van', c.text())
                self.assertIn('a keresés nem volt teljes', c.text())
                self.assertFalse(c._autofix_stats_get('settle_search_complete'))    # a záró láb újrakeres
                for hamis in ('Minden elérhető driver telepítve', 'már telepítettként látja'):
                    self.assertNotIn(hamis, c.text())

    def test_a_zaro_labon(self):
        for nev, attrs, abort in self._broken_legs():
            with self.subTest(nev):
                c = self.leg(self.scan(**attrs), closing=True, abort=abort)
                self.assertNotIn('SIKERESEN BEFEJEZŐDÖTT', c.text())
                self.assertIn('NEM TELJES', c.text())

    def test_hibatlan_kereses_utan_marad_a_siker(self):
        c = self.leg(self.scan())
        self.assertIn('Minden driver fent van', c.text())
        self.assertTrue(c._autofix_stats_get('settle_search_complete'))
        self.assertIn('SIKERESEN BEFEJEZŐDÖTT', self.leg(self.scan(), closing=True).text())

    def test_masodikra_lejott_csomag_nem_hiany(self):
        tries = []

        def outcome(t):
            tries.append(t)
            return [f'FAIL: [LETÖLTÉS HIBA] {t} - időtúllépés'] if len(tries) == 1 else [f'OK: {t}']
        c = self.leg(self.scan(wu=[WU_SMB], outcome=outcome))
        self.assertEqual(len(tries), 2)
        self.assertEqual(getattr(c, '_autofix_search_gaps'), [])

    def test_azonos_cimu_ket_csomag(self):
        # A WU ugyanazt a címet több UpdateID-val is adja (terep: iigd_ext 26.20.100.7262 kétszer).
        masik = dict(WU_SMB, UpdateID='u2', HardwareID=r'PCI\VEN_1022&DEV_790B&SUBSYS_FFFF1849')
        c = self.leg(self.scan(wu=[WU_SMB, masik]))
        self.assertEqual(sorted(c.requested[0]), ['u1', 'u2'])
        self.assertEqual(c._autofix_search_gaps, [])
        # Az egyik felmegy (a WU utána már nem ajánlja), a másik letöltése bukik: nem eshet ki
        # „már sikeresen felment” címkével, és a végén pontosan egy csomag hiányzik.
        valasz = iter(['OK: {}'] + ['FAIL: [LETÖLTÉS HIBA] {} - x'] * 9)
        c = self.scan(wu=[WU_SMB, masik])

        def outcome(t):
            v = next(valasz).format(t)
            if v.startswith('FAIL'):
                c.wu = [masik]
            return [v]
        c.outcome = outcome
        self.leg(c)
        self.assertEqual(c.requested[1], ['u2'])
        self.assertEqual(len(c._autofix_search_gaps), 1)
        self.assertIn('1 Windows Update-csomag', c._autofix_search_gaps[0])

    def test_amit_a_wu_mar_nem_ajanl_az_nem_hiany(self):
        c = self.scan(wu=[WU_SMB])

        def outcome(t):
            c.wu = []                        # a következő keresés már nem ajánlja (közben felment)
            return [f'FAIL: [LETÖLTÉS HIBA] {t} - időtúllépés']
        c.outcome = outcome
        with mock.patch.object(c, '_search_wu_api', side_effect=lambda online=True, **k: list(c.wu)):
            self.leg(c)
        self.assertEqual(c._autofix_search_gaps, [])


class WuExtraQueriesTest(_ScanCase):
    """Az opcionális és az elrejtett driverek külön keresése lábanként EGYSZER fut (mérve: 8,3 + 8,3 mp
    egy 11,3 mp-es alap-keresés mellett; 73 terepi keresésből 73-szor 0 találat). Gyorsítótár nincs benne."""

    def test_csak_az_elso_kor_kerdezi(self):
        uj = dict(RAW_SMB, PNPDeviceID=r'PCI\VEN_1022&DEV_9999\1', HardwareID=[r'PCI\VEN_1022&DEV_9999'], Name='Új')
        rounds = iter([[RAW_SMB], [RAW_SMB, uj], [RAW_SMB, uj], [RAW_SMB, uj], [RAW_SMB, uj]])
        c = self.leg(self.scan(wu=[WU_SMB], pnp=lambda: next(rounds)))
        self.assertGreaterEqual(len(c.searches), 2)
        self.assertTrue(c.searches[0].get('extras', True))
        self.assertTrue(c.searches[0]['online'])
        self.assertTrue(all(s.get('extras') is False for s in c.searches[1:]), c.searches)

    def test_a_keresoszkript(self):
        class W(GuiHwScanMixin):
            def __init__(self):
                self.cmds = []

            def _run(self, cmd, **k):
                self.cmds.append(cmd[-1])
                return SimpleNamespace(stdout='[]', stderr='', returncode=0)
        w = W()
        quiet()
        w._search_wu_api_inner()
        w._search_wu_api_inner(extras=False)
        self.assertTrue(w.cmds[0].startswith('$WuOnline = $true\n$WuExtras = $true\n'))
        self.assertTrue(w.cmds[1].startswith('$WuOnline = $true\n$WuExtras = $false\n'))
        for kriterium in ('BrowseOnly=1")', 'IsHidden=1")'):
            i = w.cmds[1].index(kriterium)
            self.assertIn('if ($WuExtras)', w.cmds[1][:i][-700:], kriterium)

    def test_kihagyott_kereses_nem_allitja_hogy_nincs_elrejtett(self):
        class W(GuiHwScanMixin):
            def _run(self, cmd, **k):
                return SimpleNamespace(stdout='[]', stderr='', returncode=0)
        import logging
        logging.disable(logging.NOTSET)
        self.addCleanup(quiet)
        with self.assertLogs(level='INFO') as cm:
            W()._search_wu_api_inner(extras=False)
        self.assertFalse([l for l in cm.output if 'Elrejtett driver-frissítés nincs' in l])


class PnpSettleWaitTest(_ScanCase):
    """A fix 10 mp helyett az eszköztelepítési sor kiürülésére várunk (felső korláttal)."""

    def wait(self, answers, **k):
        it, slept = iter(answers), []
        r = tests.REAL_WAIT_PNP_IDLE(_wait=lambda ms: next(it), _sleep=slept.append, **k)
        return r, sum(slept)

    def test_ures_sornal_hamar_tovabbmegy(self):
        r, slept = self.wait([0, 0, 0, 0])
        self.assertEqual(r, 'idle')
        self.assertLess(slept, 5)
        self.assertGreaterEqual(slept, 2)                  # a felderítésnek kell egy kis idő

    def test_kozben_indulo_telepitest_kivarja(self):
        # üres, aztán megjelenik egy telepítés: egyetlen „üres” válasz még nem elég
        r, _ = self.wait([0, 258, 258, 258, 0, 0])
        self.assertEqual(r, 'idle')

    def test_beragadt_sornal_felso_korlat(self):
        r, _ = self.wait([258] * 500, max_s=30)
        self.assertEqual(r, 'busy')

    def test_nem_elerheto_fuggveny_nem_tudjuk(self):
        self.assertIsNone(self.wait([0xFFFFFFFF])[0])

    def _slept_in_leg(self, answer):
        slept = []
        c = self.scan()
        with mock.patch.object(win32, 'wait_pnp_idle', return_value=answer):
            with mock.patch.object(af, 'time', wraps=af.time) as t:
                t.sleep.side_effect = slept.append
                t.sleep._mock_wraps = None
                with mock.patch.object(af, '_iter_process_lines'), mock.patch.object(af.dupdrivers_core, 'auto_cleanup_duplicates'):
                    c._scan_and_install_wu_sync()
        return slept

    def test_a_korben_nincs_fix_10_mp(self):
        self.assertNotIn(10, self._slept_in_leg('idle'))
        self.assertIn(10, self._slept_in_leg(None))        # ha a sor nem kérdezhető le: a régi várakozás


class RegressionRepairTest(_ScanCase):
    """Terep (Dóra_PC 2026-11-28, HP 830 G8 11-23): „a(z) oem16.inf csomag nincs stage-elve” - a csomagot
    az oemNN számmal keresték, a DriverStore viszont az eredeti INF-néven ismeri."""

    HDA = r'HDAUDIO\FUNC_01&VEN_10EC&DEV_1220&SUBSYS_18492228&REV_1001\4&1'

    def test_a_pillanatkep_az_eredeti_nevet_es_az_osztalyt_is_tarolja(self):
        c = self.chain(('ok', 0.0))
        c._get_installed_driver_info = lambda: {
            self.HDA.upper(): {'inf': 'oem16.inf', 'provider': 'Realtek', 'version': '6.0.9703.1', 'name': 'Realtek HD Audio'},
            'X': INBOX}
        snap = c._snapshot_vendor_drivers([{'published': 'oem16.inf', 'original': 'HDXAsrok.inf', 'class': 'MEDIA'}], {})
        self.assertEqual(list(snap), [self.HDA.upper()])
        self.assertEqual((snap[self.HDA.upper()]['original'], snap[self.HDA.upper()]['class']), ('HDXAsrok.inf', 'MEDIA'))

    def _repair(self, before, bound=True, path=r'C:\DS\x.inf'):
        c = self.chain(('ok', 0.0))
        state = {'info': INBOX}
        c._get_installed_driver_info = lambda: {self.HDA.upper(): dict(state['info'])}
        c._query_pnp_devices = lambda: []
        c.asked = []

        def run(cmd, **k):
            c.cmds.append(' '.join(cmd))
            if '/add-driver' in cmd and bound:
                state['info'] = {'inf': 'oem40.inf', 'provider': 'Realtek', 'version': '6.0.9703.1'}
            return _res()
        c._run = run
        from app.gui.rebind import GuiRebindMixin
        for name in ('_rebind_device', '_device_on_vendor_driver'):
            setattr(c, name, getattr(GuiRebindMixin, name).__get__(c))
        with mock.patch.object(af, 'driverstore_package_inf', side_effect=lambda n: (c.asked.append(n), path)[1]), \
                mock.patch.object(af.time, 'sleep'):
            out = af.GuiAutofixMixin._fix_driver_regressions(c, {self.HDA.upper(): before})
        return c, out

    B = {'inf': 'oem16.inf', 'original': 'HDXAsrok.inf', 'provider': 'Realtek', 'version': '6.0.9703.1', 'class': 'MEDIA'}

    def test_eredeti_neven_talalja_meg_es_visszakoti(self):
        c, out = self._repair(self.B)
        self.assertEqual(c.asked, ['HDXAsrok.inf'])
        self.assertEqual(out, (1, 0))

    def test_sosem_tavolit_el_eszkozt(self):
        # A záró láb után nincs újraindítás: egy eltávolított eszköz halott maradna. Az eltávolítós kör a
        # záró újrakötés dolga (boot-lánc védelemmel és saját újraindítással).
        c, out = self._repair(self.B, bound=False)
        self.assertEqual([x for x in c.cmds if '/remove-device' in x or 'Disable-PnpDevice' in x], [])
        self.assertEqual(out, (0, 1))

    def test_tarolot_es_firmware_t_akkor_sem_telepit_ha_a_csomag_megvan(self):
        for cls in ('SCSIAdapter', 'HDC', 'Firmware'):
            c, _ = self._repair(dict(self.B, **{'class': cls}))
            self.assertEqual([x for x in c.cmds if 'pnputil' in x], [], cls)
            self.assertTrue(c._health_lost_vendor[0]['intended'], cls)

    def test_hianyzo_csomagnal_az_eredeti_nev_latszik(self):
        c, _ = self._repair(self.B, path=None)
        self.assertIn('HDXAsrok.inf', c.text())


class PendingDeletesTest(_ScanCase):
    """Ismételt beragadásnál a „használatban” csomag is a listán marad, a bukott pedig névvel látszik."""

    def test_semmi_nem_vesz_el(self):
        c = self.chain(('ok', 0.0))
        pk = [{'published': f'oem{i}.inf', 'original': f'p{i}.inf'} for i in range(1, 5)]
        c._autofix_stats_set('pending_deletes', pk)
        c._driver_list_checked = lambda: (pk, '')
        res = {'oem1.inf': 'in_use', 'oem2.inf': 'fail', 'oem3.inf': 'stall'}
        kind = {}

        def delete(run, name, timeout=None):
            r = _res(rc=1)
            kind[id(r)] = res[name]
            c.keep = getattr(c, 'keep', []) + [r]
            return r
        is_ = lambda k: (lambda r: kind.get(id(r)) == k)
        with mock.patch.multiple(af.drivers_core, delete_driver_package=delete, delete_stalled=is_('stall'),
                                 delete_blocked_in_use=is_('in_use'), delete_succeeded=is_('ok')), \
                mock.patch.object(win32, 'enumerate_device_nodes', return_value=[]):
            status, done = af.GuiAutofixMixin._finish_pending_deletes(c)
        self.assertEqual((status, done), ('wedged', 0))
        left = [p['published'] for p in c._autofix_stats_get('pending_deletes')]
        self.assertEqual(sorted(left), ['oem1.inf', 'oem3.inf', 'oem4.inf'])
        self.assertIn('oem2.inf (p2.inf)', c.text())


class ShutdownFailureTest(_ScanCase):
    """A `shutdown` visszatérési kódja: ha a Windows elutasítja, nem állíthatjuk, hogy a gép újraindul."""

    def reboot(self, codes):
        c = self.chain(('ok', 0.0))
        it = iter(codes)
        c._run = lambda cmd, **k: (c.cmds.append(' '.join(cmd)), _res(rc=next(it) if cmd[0] == 'shutdown' else 0))[1]
        c._autofix_clean_dead_filters = lambda *a, **k: True
        with mock.patch.object(af.time, 'sleep'):
            af.GuiAutofixMixin._reboot_or_cancel(c, 'Újraindulás...')
        return c, [x for x in c.cmds if x.startswith('shutdown')]

    def test_siker_egy_hivas(self):
        for rc in (0, 1115, 1190):                          # 1115/1190: már folyamatban van a leállítás
            c, calls = self.reboot([rc])
            self.assertEqual(len(calls), 1, rc)
            self.assertNotIn('NEM indult újra', c.text())

    def test_atmeneti_hiba_utan_ujraprobal(self):
        c, calls = self.reboot([5, 0])
        self.assertEqual(len(calls), 2)
        self.assertNotIn('NEM indult újra', c.text())

    def test_tartos_hibanal_kimondja_es_a_folytatas_megmarad(self):
        c, calls = self.reboot([5] * 9)
        self.assertEqual(len(calls), 3)
        self.assertIn('NEM indult újra', c.text())
        self.assertIn('Indítsd újra kézzel', c.text())
        self.assertFalse([x for x in c.cmds if 'Unregister-ScheduledTask' in x])


class LogonPromptTest(unittest.TestCase):
    """A folytató feladat bejelentkezéskor indul: jelszavas gépen a lánc minden újraindításnál megáll
    (terep: Dóra_PC 2026-11-28, az első újraindítás után 1062 mp-ig nem indult el semmi)."""

    BASE = {'user': 'u', 'auto_logon': False, 'auto_logon_user': '', 'auto_logon_count': None, 'domain': False,
            'internet_identity': False, 'pin': False, 'blank_password': None, 'enabled_users': 1}

    def ask(self, **k):
        from app import logon_core
        return logon_core.decide_logon_prompt(dict(self.BASE, **k))['asks']

    def test_dontesek(self):
        self.assertIs(self.ask(blank_password=False), True)
        self.assertIs(self.ask(pin=True), True)
        self.assertIs(self.ask(internet_identity=True), True)
        self.assertIs(self.ask(domain=True), True)
        self.assertIs(self.ask(blank_password=True), False)
        self.assertIs(self.ask(auto_logon=True, auto_logon_user='U', blank_password=False), False)

    def test_ami_nem_eldontheto_az_nem_allitas(self):
        self.assertIsNone(self.ask())
        self.assertIsNone(self.ask(blank_password=True, enabled_users=2))
        self.assertIsNone(self.ask(blank_password=True, enabled_users=None))
        self.assertIsNone(self.ask(auto_logon=True, auto_logon_user='masik', blank_password=None))
        self.assertIsNone(self.ask(auto_logon=True, auto_logon_user='u', auto_logon_count=1, blank_password=None))

    def test_a_probabelepes_csak_akkor_fut_ha_mas_nem_dont_es_egyszer(self):
        from app import logon_core
        calls = []

        def probe(user):
            calls.append(user)
            return False
        with mock.patch.object(logon_core, '_blank_password_probe', side_effect=probe), \
                mock.patch.object(logon_core, '_read_basic_facts', side_effect=lambda: dict(self.BASE, pin=True)):
            logon_core._cache.clear()
            self.assertIs(logon_core.logon_prompt_state()['asks'], True)
            self.assertEqual(calls, [])
        with mock.patch.object(logon_core, '_blank_password_probe', side_effect=probe), \
                mock.patch.object(logon_core, '_read_basic_facts', side_effect=lambda: dict(self.BASE)):
            logon_core._cache.clear()
            for _ in range(3):
                self.assertIs(logon_core.logon_prompt_state()['asks'], True)
            self.assertEqual(calls, ['u'])                  # egy programfutás = legfeljebb egy próba
        logon_core._cache.clear()

    def test_az_api_hibara_nem_eldonthetot_ad(self):
        from app import logon_core
        quiet()
        with mock.patch.object(logon_core, 'logon_prompt_state', side_effect=OSError('x')):
            st = _Chain().get_autofix_logon_state()
        self.assertIsNone(st['asks'])

    def test_a_felulet_es_a_cli_is_kiirja(self):
        import inspect
        import os
        from app.cli import menu
        with open(os.path.join(tests.ROOT, 'ui.html'), encoding='utf-8') as f:
            ui = f.read()
        self.assertIn('get_autofix_logon_state()', ui)
        self.assertIn('id="mc-logon-warn"', ui)
        self.assertIn('get_autofix_logon_state()', inspect.getsource(menu._menu_autofix))


if __name__ == '__main__':
    unittest.main()
