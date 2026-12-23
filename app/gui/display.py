"""DriverVarázsló GUI - Kijelző & Színkezelés nézet.

2026-09-22-ÉN TELJESEN ÚJRAÍRVA (explicit user decision: *"a kijelző & színkezelés tabot
TELJESEN alakítsd át, legyen professzionális de egyszerű és átlátható"*). Amit a nézet tud:
  - HDR ki/be és ACM ("Automatically manage color for apps") ki/be kijelzőnként;
  - az ACM TARTÓS kikapcsolása (zár: minden bejelentkezéskor ellenőriz és kikapcsol);
  - a profil-betöltés tiltása - tiltáskor minden profil lekerül a kijelzőkről, a gamma
    azonnal lineáris;
  - ICC-profil aktiválása SDR- és HDR-módra, VALÓS IDŐBEN (a gamma azonnal betöltődik),
    és kiírja, melyik profilon fut épp a kijelző - a Windows saját válaszából;
  - profilok telepítése, törlése, és a teljes gyári visszaállítás előnézettel.

A logika az app/colormgmt_core.py-ban (profil/ACM/gyári) és az app/display_core.py-ban
(monitor/HDR/EDID/gamma-olvasás) van; ez a mixin csak szálat kezel és megjelenít.
MINDEN művelet után a teljes állapotot FRISSEN olvassuk vissza és küldjük a nézetnek - a
felület soha nem "feltételezi" egy kapcsolás eredményét.
"""

# === AUTO-IMPORTS ===
import logging
import threading
import subprocess
import time
from app import display_core
from app import colormgmt_core
# === /AUTO-IMPORTS ===


# A Windows saját színkezelő/HDR felületei (link-out). Csak NÉVVEL felsorolt parancs indul,
# a nézetből érkező kulcs soha nem lesz parancs.
WINDOWS_COLOR_TOOLS = {
    'colorcpl': ('Színkezelés (vezérlőpult)', ['colorcpl.exe']),
    'hdr_settings': ('Windows HDR-beállítások', ['cmd', '/c', 'start', '', 'ms-settings:display-hdr']),
    'display_settings': ('Kijelző-beállítások', ['cmd', '/c', 'start', '', 'ms-settings:display']),
    'dccw': ('Kijelzőkalibráló varázsló', ['dccw.exe']),
    'hdr_calibration': ('Windows HDR Calibration (Store)',
                        ['cmd', '/c', 'start', '', 'ms-windows-store://pdp/?productid=9N7F2SM5D1LR']),
}


_DISPLAY_ACTION_LOCK = threading.Lock()


def _ident(d):
    """Egy kijelző azonossága: a DisplayConfig adapter-LUID + target id."""
    return (d.get('adapter_low'), d.get('adapter_high'), d.get('target_id'))


class GuiDisplayMixin:
    """Kijelző & Színkezelés nézet. A DriverToolApi része (összerakás: app/gui/api.py)."""

    # ------------------------------------------------------------------
    # Állapot
    # ------------------------------------------------------------------
    def _collect_display_state(self):
        """A nézet TELJES állapota egy dict-ben. Minden alrész külön try-ban: egy hibás
        EDID vagy olvashatatlan profil nem viheti el az egész nézetet."""
        st = {'displays': [], 'library': [], 'profile_dir': '', 'calibration': None,
              'registered': None, 'broken': 0, 'orphans': None, 'acm_guard': None,      # None = még nem / nem olvasható
              'acm_guard_last': '', 'profile_guard': None, 'profile_guard_last': '', 'modern_api': colormgmt_core._API_ADD is not None, 'errors': []}
        try:
            st['displays'] = display_core.enumerate_displays()
        except Exception as e:
            logging.error(f"[DISPLAY] Kijelzők felderítése sikertelen: {e}", exc_info=True)
            st['errors'].append(f'Kijelzők felderítése: {e}')
        assocs = []
        try:
            assocs = colormgmt_core.all_associations()
        except Exception as e:
            logging.error(f"[DISPLAY] Társítások olvasása sikertelen: {e}", exc_info=True)
            st['errors'].append(f'Társítások: {e}')
        for d in st['displays']:
            try:
                d['profiles'] = colormgmt_core.display_profiles(d, assocs)
            except Exception as e:
                logging.error(f"[DISPLAY] {d.get('name')} profiljai nem olvashatók: {e}", exc_info=True)
                d['profiles'] = {'sdr': [], 'hdr': [], 'active_sdr': None, 'active_hdr': None}
        try:
            st['orphans'] = [{'root': a['root'], 'instance': a['instance'],
                              'slot': 'HDR' if a['hdr'] else 'SDR', 'profiles': a['profiles']}
                             for a in colormgmt_core.orphan_associations(st['displays'], assocs)]
        except Exception as e:
            logging.warning(f"[DISPLAY] Árva társítások felmérése sikertelen: {e}", exc_info=True)
            st['errors'].append(f'A régi profil-társítások nem olvashatók: {e}')
        try:
            st['profile_dir'], st['library'] = colormgmt_core.list_library()
        except Exception as e:
            logging.error(f"[DISPLAY] Profilkönyvtár olvasása sikertelen: {e}", exc_info=True)
            st['errors'].append(f'Profilkönyvtár: {e}')
        try:
            st['calibration'] = display_core.calibration_management()
        except Exception as e:
            logging.warning(f"[DISPLAY] Profil-betöltés állapota nem olvasható: {e}", exc_info=True)
            st['errors'].append(f'A profil-betöltés állapota nem olvasható: {e}')
        try:
            st['registered'] = display_core.registered_profiles_report()
            st['broken'] = sum(1 for r in st['registered'] if r['missing'])
        except Exception as e:
            logging.warning(f"[DISPLAY] Regisztrált profilok nem olvashatók: {e}", exc_info=True)
            st['errors'].append(f'A regisztrált profilok nem olvashatók: {e}')
        try:
            # None = nem kérdezhető le (nem „nincs zár”) - a nézet ezt külön kiírja.
            st['acm_guard'] = colormgmt_core.acm_guard_installed(self._run)
            # A hiányos vagy régi zár javítása (2026-11-29, 2026-12-23) - munkamenetenként egyszer.
            if st['acm_guard'] and not getattr(self, '_acm_guard_upgrade_done', False):
                self._acm_guard_upgrade_done = True
                colormgmt_core.refresh_guard(self._run, colormgmt_core.ACM_GUARD)
            st['acm_guard_last'] = colormgmt_core.acm_guard_last_line()
            st['profile_guard'] = colormgmt_core.guard_installed(self._run, colormgmt_core.PROFILE_GUARD)
            if st['profile_guard'] and not getattr(self, '_profile_guard_upgrade_done', False):
                self._profile_guard_upgrade_done = True
                colormgmt_core.refresh_guard(self._run, colormgmt_core.PROFILE_GUARD)
            st['profile_guard_last'] = colormgmt_core.guard_last_line(colormgmt_core.PROFILE_GUARD)
        except Exception as e:
            logging.warning(f"[DISPLAY] A zárak állapota nem olvasható: {e}", exc_info=True)
            st['errors'].append(f'A bejelentkezéskori zárak állapota nem olvasható: {e}')
        logging.info(f"[DISPLAY] Állapot: {len(st['displays'])} kijelző, "
                     # Az ÁLLAPOT (HDR/ACM be-ki) és a PROFIL külön nevet kap, és a nyers Windows-érték
                     # is kimegy: 2026-09-22-én egy "HDR=-" mezőről nem derült ki, hogy az a HDR-profil
                     # volt, és a félreolvasott HDR-bit csak a nyers értékből látszott (lásd CLAUDE.md).
                     + '; '.join(f"{d.get('name')}: mód={(d.get('hdr') or {}).get('mode') or '?'} "
                                 f"HDR-állapot={'BE' if (d.get('hdr') or {}).get('enabled') else 'KI'} "
                                 f"ACM-állapot={'BE' if (d.get('hdr') or {}).get('wcg_enabled') else 'KI'} "
                                 f"SDR-profil={d['profiles'].get('active_sdr') or '-'} "
                                 f"HDR-profil={d['profiles'].get('active_hdr') or '-'} "
                                 f"[nyers:{(d.get('hdr') or {}).get('raw', '')}]"
                                 for d in st['displays'])
                     + f" | profil-betöltés={st['calibration']}, profil-zár={st.get('profile_guard')}, ACM-zár={st['acm_guard']}, "
                       f"árva={'?' if st['orphans'] is None else len(st['orphans'])}, törött regisztráció={st['broken']}")
        return st

    def _emit_display_state(self):
        # CSAK A LEGFRISSEBB BEOLVASÁS MEHET KI (2026-10-12, a 2. review-kör): a nézet
        # megnyitásakori beolvasás és egy kapcsolás (HDR/ACM/profil) utáni friss beolvasás
        # párhuzamosan fut; ha a régebbi ér be később, a kapcsolás ELŐTTI állapotot mutatná
        # (a HDR-kapcsoló visszaugrana), és a `_display_ident` is a régi listára állna.
        self._disp_gen = getattr(self, '_disp_gen', 0) + 1
        gen = self._disp_gen
        try:
            st = self._collect_display_state()
            # Az ACM-zár a nézet megnyitásakor is érvényesül: ha a Windows közben
            # visszakapcsolta (új monitor, frissítés), itt és most kikapcsoljuk - névvel.
            # (Elavult beolvasásból nem: közben feloldhatták a zárat.)
            if st.get('acm_guard') and gen == self._disp_gen:
                fixed, failed = colormgmt_core.enforce_acm_off(st['displays'], 'ACM-zár')
                if fixed:
                    self.emit('toast', {'message': f"🔒 Az automatikus színkezelés visszakapcsolt ezen: "
                                                   f"{', '.join(fixed)} - a zár kikapcsolta.", 'type': 'warning'})
                    st = self._collect_display_state()
                if failed:
                    st['errors'].append('Az automatikus színkezelés tartósan le van tiltva, de ezen a kijelzőn nem '
                                        f"kapcsolható ki: {', '.join(failed)}")
            if gen != self._disp_gen:
                logging.info(f"[DISPLAY] A #{gen} beolvasás elavult (azóta #{self._disp_gen} indult) - nem jelenik meg.")
                return
            # A nézet sorszáma -> a kijelző azonossága, ahogy a nézet LÁTJA (_fresh_display).
            self._display_ident = {d.get('index'): _ident(d) for d in st['displays']}
            self.emit('display_info', st)
        except Exception as e:
            logging.error(f"[DISPLAY] Állapot-frissítés hiba: {e}", exc_info=True)
            if gen == self._disp_gen:
                self.emit('display_info', {'displays': [], 'library': [], 'errors': [str(e)]})

    def load_display_info(self):
        """A nézet betöltése háttérszálon -> 'display_info'. Szándékosan nem megy át a
        _task_busy kapun: csak olvas (ugyanaz az elv, mint a load_drivers-nél)."""
        logging.info("[API] load_display_info()")
        threading.Thread(target=self._emit_display_state, daemon=True, name="display-load").start()

    def _display_action(self, name, fn):
        """Közös keret minden műveletnek: szál, hibakezelés, a végén FRISS állapot."""
        def worker():
            try:
                # EGYSZERRE EGY művelet: két gyors kattintás (HDR, majd ACM) eddig két szálon,
                # sorrend nélkül hívta ugyanazt a kijelzőt.
                with _DISPLAY_ACTION_LOCK:
                    fn()
            except Exception as e:
                logging.error(f"[DISPLAY] {name} hiba: {e}", exc_info=True)
                self.emit('toast', {'message': f'❌ Hiba ({name}): {e}', 'type': 'error'})
            finally:
                self._emit_display_state()
        threading.Thread(target=worker, daemon=True, name=f"display-{name}").start()

    def _fresh_display(self, index):
        """A nézet sorszámához tartozó FRISS kijelző-rekord (a monitor közben lecsatlakozhatott).
        Az egyeztetés az AZONOSSÁG szerint megy (adapter + target), nem a sorszám szerint: ha
        közben egy új monitor a többi elé sorolódik, ugyanaz a sorszám már egy másikat jelent."""
        want = getattr(self, '_display_ident', {}).get(int(index))
        for d in display_core.enumerate_displays():
            if (_ident(d) == want) if want else (d.get('index') == int(index)):
                return d
        self.emit('toast', {'message': '❌ Ez a kijelző már nem elérhető - frissítsd a nézetet!',
                            'type': 'error'})
        return None

    def _display_target(self, d):
        """A kapcsoláshoz kellő (LUID, target), vagy (None, None) + üzenet: némán elnyelt
        kattintás nem lehet."""
        aid, tid = display_core.find_display_target(d['adapter_low'], d['adapter_high'], d['target_id'])
        if aid is None:
            self.emit('toast', {'message': f"❌ {d['name']} már nem elérhető - semmi nem változott.", 'type': 'error'})
        return aid, tid

    # ------------------------------------------------------------------
    # HDR és ACM
    # ------------------------------------------------------------------
    def set_display_hdr(self, index, enable):
        logging.info(f"[API] set_display_hdr(index={index}, enable={enable})")

        def run():
            d = self._fresh_display(index)
            if not d:
                return
            aid, tid = self._display_target(d)
            if aid is None:
                return
            ok, st = display_core.set_hdr(aid, tid, bool(enable))
            if ok:
                self.emit('toast', {'message': f"✅ HDR {'bekapcsolva' if enable else 'kikapcsolva'}: "
                                               f"{d['name']} ({st.get('bits') or '?'} bit)", 'type': 'success'})
            else:
                self.emit('toast', {'message': '❌ A HDR átkapcsolása nem sikerült - egyes kijelzők csak a '
                                               'Windows beállításaiból engedik.', 'type': 'error'})
            time.sleep(1.5)     # a kijelző újra-egyeztet, a kép 1-2 mp-re elsötétülhet
            if ok:
                g = colormgmt_core.gamma_after_hdr(d, bool(enable), self._run)
                if g and not g[0]:
                    self.emit('toast', {'message': f"⚠️ {d['name']}: a gamma-tábla nem állt a módhoz: {g[1]}",
                                        'type': 'warning'})
        self._display_action('hdr', run)

    def set_display_acm(self, index, enable):
        """Az "Automatically manage color for apps" (ACM) ki/be egy kijelzőn."""
        logging.info(f"[API] set_display_acm(index={index}, enable={enable})")

        def run():
            d = self._fresh_display(index)
            if not d:
                return
            # A zár mellett a nézet frissítése azonnal visszakapcsolná: a „✅ BE” hazugság lenne.
            if enable and colormgmt_core.acm_guard_installed(self._run):
                self.emit('toast', {'message': '⛔ Az automatikus színkezelés tartósan le van tiltva - előbb '
                                               'engedélyezd a rendszerszintű beállításoknál.', 'type': 'warning'})
                return
            aid, tid = self._display_target(d)
            if aid is None:
                return
            ok, st = display_core.set_acm(aid, tid, bool(enable))
            if not ok and st.get('enabled'):
                self.emit('toast', {'message': f"ℹ️ {d['name']} HDR módban van - ott az automatikus színkezelés "
                                               f"nem kapcsolható (HDR-ben a Windows mindig színkezelt).",
                                    'type': 'warning'})
            elif ok:
                self.emit('toast', {'message': f"✅ Automatikus színkezelés {'BE' if enable else 'KI'}: "
                                               f"{d['name']}.", 'type': 'success'})
            else:
                self.emit('toast', {'message': '❌ Az automatikus színkezelés nem kapcsolható ezen a kijelzőn '
                                               '(Windows 11 24H2+ és támogató kijelző kell).', 'type': 'error'})
        self._display_action('acm', run)

    def set_acm_lock(self, enabled):
        """Az ACM TARTÓS kikapcsolása (zár) vagy a zár feloldása."""
        logging.info(f"[API] set_acm_lock(enabled={enabled})")

        def run():
            if enabled:
                ok, msg = colormgmt_core.install_acm_guard(self._run)
                if not ok:
                    self.emit('toast', {'message': f'❌ A zár nem telepíthető: {msg}', 'type': 'error'})
                    return
                fixed, failed = colormgmt_core.enforce_acm_off(display_core.enumerate_displays(), 'ACM-zár bekapcsolása')
                if failed:
                    self.emit('toast', {'message': f"⚠️ A zár felkerült, de ezen a kijelzőn MOST nem sikerült "
                                                   f"kikapcsolni: {', '.join(failed)}.", 'type': 'warning'})
                    return
                self.emit('toast', {'message': '🔒 Automatikus színkezelés TARTÓSAN kikapcsolva'
                                               + (f" (most kikapcsolva: {', '.join(fixed)})" if fixed else '')
                                               + ' - minden bejelentkezéskor ellenőrizzük.', 'type': 'success'})
            else:
                ok = colormgmt_core.remove_acm_guard(self._run)
                self.emit('toast', {'message': '✅ Automatikus színkezelés ENGEDÉLYEZVE - a Windows dönt, '
                                               'kijelzőnként kézzel is kapcsolhatod.'
                                    if ok else '❌ A zár nem távolítható el (részletek a naplóban).',
                                    'type': 'success' if ok else 'error'})
        self._display_action('acm-lock', run)

    # ------------------------------------------------------------------
    # Profil-betöltés és profilok
    # ------------------------------------------------------------------
    def set_profile_loading(self, enabled):
        logging.info(f"[API] set_profile_loading(enabled={enabled})")

        def run():
            res = colormgmt_core.set_profile_loading(bool(enabled), self._run, display_core.enumerate_displays())
            if not res['ok']:
                self.emit('toast', {'message': '❌ A profil-betöltés nem állítható át (részletek a naplóban).',
                                    'type': 'error'})
            elif enabled:
                self.emit('toast', {'message': '✅ Profil-betöltés ENGEDÉLYEZVE (a bejelentkezéskori zár lekerült) - '
                                               'most már aktiválhatsz profilt.'
                                    if res['guard_ok'] else '⚠️ Profil-betöltés engedélyezve, de a zár feladata NEM '
                                    'távolítható el (részletek a naplóban).',
                                    'type': 'success' if res['guard_ok'] else 'warning'})
            else:
                bad = [g[0] for g in res['gamma'] if not g[1]]
                guard = ('minden bejelentkezéskor újra leszedi a profilokat' if res['guard_ok']
                         else f"⚠️ a bejelentkezéskori zár NEM települt: {res['guard_msg']}")
                left = (f" ⚠️ {len(res['left'])} társítás NEM törölhető (részletek a naplóban)"
                        if res['left'] else '')
                self.emit('toast', {'message': f"🔒 Profil-betöltés LETILTVA - {len(res['removed'])} profil-társítás "
                                               f"leszedve{left}, a gamma lineáris"
                                               + (f" (NEM sikerült: {', '.join(bad)})" if bad else '')
                                               + f'; {guard}.',
                                    'type': 'warning' if bad or left or not res['guard_ok'] else 'success'})
        self._display_action('profile-loading', run)

    def activate_color_profile(self, index, slot, profile_file):
        """Profil aktiválása egy kijelzőn ('sdr' vagy 'hdr' módra). Üres profilnév =
        a mód profiljának levétele (Windows alapértelmezés)."""
        hdr = str(slot).lower() == 'hdr'
        logging.info(f"[API] activate_color_profile(index={index}, slot={slot}, profil={profile_file!r})")

        def run():
            d = self._fresh_display(index)
            if not d:
                return
            label = 'HDR' if hdr else 'SDR'
            if not profile_file:
                r = colormgmt_core.clear_slot(d, hdr)
                if not r['ok']:
                    self.emit('toast', {'message': f"❌ A levétel nem sikerült: {r['error']}", 'type': 'error'})
                elif not r['gamma_ok']:
                    self.emit('toast', {'message': f"⚠️ {label}-profil levéve: {d['name']}, de a gamma-tábla nem "
                                                   f"állt vissza: {r['gamma']}", 'type': 'warning'})
                else:
                    self.emit('toast', {'message': f"✅ {label}-profil levéve: {d['name']} - Windows alapértelmezés"
                                                   + (f" ({r['gamma']})" if r['gamma'] else '') + '.', 'type': 'success'})
                return
            if display_core.calibration_management() == 0:
                self.emit('toast', {'message': '🔒 A profil-betöltés le van tiltva - előbb engedélyezd!',
                                    'type': 'warning'})
                return
            r = colormgmt_core.activate_profile(d, profile_file, hdr, self._run)
            if not r['ok']:
                self.emit('toast', {'message': f"❌ Az aktiválás nem sikerült: {r.get('error') or 'ismeretlen hiba'}",
                                    'type': 'error'})
                return
            tail = ''
            if hdr:
                tail = (' A HDR-profil HDR módban érvényes.' if (d.get('hdr') or {}).get('enabled')
                        else ' A HDR-profil a HDR bekapcsolásakor lép életbe.')
            elif r.get('gamma'):
                tail = f" Gamma: {r['gamma']}."
            good = r['verified'] and r.get('gamma_ok', True)
            self.emit('toast', {'message': (f"{'✅' if good else '⚠️'} „{profile_file}” aktív ({label}): {d['name']}.{tail}"
                                            if r['verified'] else
                                            f"⚠️ „{profile_file}” beállítva ({label}): {d['name']}, de a Windows nem "
                                            f"igazolta vissza - bejelentkezés után nézd meg újra.{tail}"),
                                'type': 'success' if good else 'warning'})
        self._display_action('profile-activate', run)

    def reset_display_gamma(self, index):
        """A kijelző gamma-táblája azonnal lineárisra (a betöltött korrekció eldobása)."""
        logging.info(f"[API] reset_display_gamma(index={index})")

        def run():
            d = self._fresh_display(index)
            if not d:
                return
            ok, msg = colormgmt_core.reset_gamma(d.get('gdi_name', ''), 'kézi visszaállítás')
            self.emit('toast', {'message': f"✅ Gamma lineáris: {d['name']}." if ok else f'❌ {msg}',
                                'type': 'success' if ok else 'error'})
        self._display_action('gamma-reset', run)

    def install_icc_profile(self):
        logging.info("[API] install_icc_profile()")

        def run():
            path = self.select_file('Válassz ICC/ICM színprofilt', 'Színprofil (*.icc;*.icm)')
            if not path:
                return
            ok, res = colormgmt_core.install_profile(path)
            self.emit('toast', {'message': f'✅ Profil telepítve: {res} - most már aktiválható.' if ok
                                else f'❌ {res}', 'type': 'success' if ok else 'error'})
        self._display_action('icc-install', run)

    def uninstall_icc_profile(self, profile_file):
        logging.info(f"[API] uninstall_icc_profile({profile_file!r})")

        def run():
            ok, msg = colormgmt_core.delete_profile(profile_file, display_core.enumerate_displays())
            if ok and msg:
                self.emit('toast', {'message': f'⚠️ „{profile_file}” törölve, de {msg}', 'type': 'warning'})
                return
            self.emit('toast', {'message': f'✅ „{profile_file}” törölve (minden kijelzőről is leszedve).'
                                if ok else f'❌ Nem sikerült törölni: {msg}', 'type': 'success' if ok else 'error'})
        self._display_action('icc-delete', run)

    def repair_color_registration(self):
        """Törött regisztrációk + árva társítások eltávolítása."""
        logging.info("[API] repair_color_registration()")

        def run():
            removed, errors = display_core.repair_registered_profiles(colormgmt_core.REGISTERED_DEFAULTS)
            orphans, left = colormgmt_core.remove_orphans(display_core.enumerate_displays())
            errors += [f'nem törölhető társítás: {x}' for x in left]
            n = len(removed) + len(orphans)
            if errors:
                self.emit('toast', {'message': f'❌ Nem minden javítható ({len(errors)} maradt): {errors[0]}', 'type': 'error'})
            else:
                self.emit('toast', {'message': f'✅ {n} hibás bejegyzés javítva.' if n
                                    else 'ℹ️ Nem volt javítanivaló.', 'type': 'success' if n else 'info'})
        self._display_action('repair', run)

    # ------------------------------------------------------------------
    # Gyári visszaállítás
    # ------------------------------------------------------------------
    def get_color_reset_preview(self):
        """SZINKRON: a gyári visszaállítás pontos előnézete a megerősítő ablakhoz."""
        logging.info("[API] get_color_reset_preview()")
        try:
            return colormgmt_core.factory_reset_plan(self._run, display_core.enumerate_displays())
        except Exception as e:
            logging.error(f"[DISPLAY] Előnézet hiba: {e}", exc_info=True)
            return {'error': str(e)}

    def factory_reset_colors(self, delete_printer_profiles=True):
        logging.info(f"[API] factory_reset_colors(delete_printer_profiles={delete_printer_profiles})")

        def run():
            # Az ablak gombjai az eredményig le vannak tiltva: kivételnél is mennie KELL válasznak.
            try:
                res = colormgmt_core.factory_reset(self._run, display_core.enumerate_displays(),
                                                   bool(delete_printer_profiles))
            except Exception as e:
                logging.error(f"[DISPLAY] Gyári visszaállítás hiba: {e}", exc_info=True)
                res = {'done': [], 'errors': [f'A visszaállítás megszakadt: {e}']}
            self.emit('color_reset_result', res)
            if res['errors']:
                self.emit('toast', {'message': f"⚠️ Gyári visszaállítás: {len(res['errors'])} hiba.", 'type': 'warning'})
            else:
                self.emit('toast', {'message': '✅ Minden színbeállítás gyári állapotban. A teljes hatáshoz '
                                               'jelentkezz ki és be (vagy indítsd újra a gépet).', 'type': 'success'})
        self._display_action('factory-reset', run)

    # ------------------------------------------------------------------
    # Kiugrás a Windows saját felületeire
    # ------------------------------------------------------------------
    def open_windows_color_tool(self, key):
        info = WINDOWS_COLOR_TOOLS.get(key)
        if not info:
            logging.warning(f"[DISPLAY] Ismeretlen Windows-eszköz kulcs: {key!r}")
            self.emit('toast', {'message': '❌ Ismeretlen beállító felület.', 'type': 'error'})
            return
        label, cmd = info
        logging.info(f"[DISPLAY] [CMD] Popen futtatása ({label}): {subprocess.list2cmdline(cmd)}")
        try:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            self.emit('toast', {'message': f'✅ {label} megnyitva.', 'type': 'success'})
        except Exception as e:
            logging.error(f"[DISPLAY] {label} indítása sikertelen: {e}")
            self.emit('toast', {'message': f'❌ Nem sikerült megnyitni ({label}): {e}', 'type': 'error'})

    def open_color_profile_folder(self):
        try:
            path = display_core.color_directory()
            logging.info(f"[DISPLAY] Színprofil-mappa megnyitása: {path}")
            subprocess.Popen(['explorer.exe', path], stdin=subprocess.DEVNULL)
        except Exception as e:
            logging.error(f"[DISPLAY] A színprofil-mappa megnyitása sikertelen: {e}")
            self.emit('toast', {'message': f'❌ Nem sikerült megnyitni a mappát: {e}', 'type': 'error'})
