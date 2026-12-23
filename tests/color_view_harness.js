// A Kijelző & Színkezelés nézet (ui.html) meghajtása DOM-csonkkal: a nézet teljes, VALÓDI szkript-blokkja fut.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
const a = html.indexOf('/* ========== KIJELZŐ & SZÍNKEZELÉS'), b = html.indexOf('/* ========== BITLOCKER', a);
if (a < 0 || b < 0) throw new Error('nincs meg a nézet szkript-blokkja');
class El {
  constructor() { this.innerHTML = ''; this.textContent = ''; this.style = {}; this.disabled = false; this.checked = true; this.value = ''; this._c = new Set(); }
  get classList() { const c = this._c; return { add: x => c.add(x), remove: x => c.delete(x), contains: x => c.has(x), toggle: (x, on) => { on ? c.add(x) : c.delete(x); } }; }
}
const els = {};
const document = { getElementById: id => (id === 'cmr-printer' ? null : els[id] || (els[id] = new El())) };
const calls = [], toasts = [];
let previews = [];
const api = () => new Proxy({}, { get: (_t, name) => (...args) => {
  calls.push([name, ...args]);
  if (name !== 'get_color_reset_preview') return Promise.resolve();
  let res; const p = new Promise(r => { res = r; }); previews.push(res); return p;
} });
const src = html.slice(a, b) + '\nreturn {renderDisplayInfo, cmSelect, cmMon, cmDetToggle, cmToggleHdr, openColorReset, closeColorReset, cmDoReset, cmShowResetResult, cmSetBusy};';
const V = new Function('document', 'api', 'toast', 'showConfirm', 'setTimeout', 'clearTimeout', src)(
  document, api, (m, t) => toasts.push([m, t]), () => Promise.resolve(true), () => 0, () => {});

let bad = 0;
const ok = (c, msg) => { if (!c) { bad++; console.log('HIBA: ' + msg); } };
const H = o => Object.assign({ supported: true, enabled: false, wcg_supported: true, wcg_enabled: false, bits: 10, encoding: 'RGB', mode: 'SDR' }, o);
const M = (index, name, target, o) => Object.assign({ index, name, gdi_name: '\\\\.\\DISPLAY' + (index + 1), connection: 'DisplayPort', adapter: 'RTX', adapter_low: 1, adapter_high: 0,
  target_id: target, hdr: H(), profiles: { sdr: [], hdr: [], active_sdr: null, active_hdr: null }, monitor_driver: 'x', generic_monitor: true, primary: index === 0 }, o);
const LIB = [{ file: 'a.icm', desc: 'A profil', kind: 'monitor', selectable: true, hdr: false }, { file: 'h.icm', desc: 'H profil', kind: 'monitor', selectable: true, hdr: true }];
const show = (displays, o) => { V.renderDisplayInfo(Object.assign({ displays, library: LIB, registered: [], orphans: [], errors: [], calibration: 1, acm_guard: false, profile_guard: false }, o)); return els['cm-monitor'].innerHTML; };
const slot = (h, key) => { const s = h.split(/<div class="cm-slot(?: live)?">/).slice(1).filter(x => x.includes('id="cm-sel-' + key + '"')); return s[0] || ''; };

(async function () {
  show([M(0, 'A', 5), M(1, 'B', 6)]);
  V.cmSelect(1);
  show([M(0, 'UJ', 4), M(1, 'A', 5), M(2, 'B', 6)]);
  ok(V.cmMon().name === 'B', 'egy közben bedugott monitor után másik kijelző lett kiválasztva: ' + V.cmMon().name);
  show([M(0, 'A', 5)]);
  ok(V.cmMon().name === 'A', 'a kihúzott kijelző helyett nem az elsődleges jött');

  let h = show([M(0, 'A', 5, { hdr: H({ supported: false, enabled: true }) })]);
  ok(/checked onchange="cmToggleHdr/.test(h), 'a bekapcsolt HDR nem kapcsolható ki, ha a kijelző nem jelez támogatást');
  h = show([M(0, 'A', 5, { hdr: H({ supported: false }) })]);
  ok(/disabled onchange="cmToggleHdr/.test(h), 'a nem támogatott HDR kapcsolója nincs letiltva');

  h = show([M(0, 'A', 5, { hdr: H({ wcg_enabled: true, mode: 'WCG' }), profiles: { active_sdr: 'a.icm', active_hdr: 'h.icm' } })]);
  ok(slot(h, 'sdr').includes('MOST EZ HAT') && !slot(h, 'hdr').includes('MOST EZ HAT'), 'ACM módban nem az SDR-hely az élő');
  ok(/Ezen a profilon fut<\/div><div class="cm-now-v">A profil/.test(h), 'ACM módban nem az SDR-profil a futó');
  h = show([M(0, 'A', 5, { hdr: H({ enabled: true, mode: 'HDR' }), profiles: { active_sdr: 'a.icm', active_hdr: 'h.icm' } })]);
  ok(slot(h, 'hdr').includes('MOST EZ HAT') && !slot(h, 'sdr').includes('MOST EZ HAT'), 'HDR módban nem a HDR-hely az élő');

  h = show([M(0, 'A', 5, { profiles: { active_sdr: 'eltunt.icm', active_hdr: null } })]);
  ok(slot(h, 'sdr').includes('— válassz profilt —'), 'hiányzó fájlú aktív profilnál a lista egy másik profilt mutat kiválasztottnak');
  h = show([M(0, 'A', 5, { profiles: { active_sdr: 'a.icm', active_hdr: null } })]);
  ok(!slot(h, 'sdr').includes('— válassz profilt —') && /value="a\.icm" selected/.test(slot(h, 'sdr')), 'az aktív profil nincs kiválasztva');

  ok(!/monitor-driver<\/span>/.test(show([M(0, 'A', 5, { generic_monitor: null })])), 'ismeretlen driver-eredetnél is jelvény látszik');
  ok(show([M(0, 'A', 5, { generic_monitor: false })]).includes('gyári monitor-driver'), 'hiányzik a gyári jelvény');

  ok(!/<details[^>]* open/.test(show([M(0, 'A', 5)])), 'a részletek alapból nyitva');
  V.cmDetToggle({ open: true });
  ok(/<details[^>]* open/.test(show([M(0, 'A', 5)])), 'a részletek egy művelet után becsukódnak');

  show([M(0, 'P2414H', 5), M(1, 'P2414H', 6), M(2, 'AOC', 7)]);
  let t = els['cm-mon-tabs'].innerHTML;
  ok(t.includes('DISPLAY1') && t.includes('DISPLAY2') && !t.includes('DISPLAY3'), 'két egyforma monitor nem különböztethető meg');

  show([M(0, 'A', 5)], { acm_guard: null });
  ok(!els['cm-system'].innerHTML.includes('✅ AUTOMATIKUS SZÍNKEZELÉS ENGEDÉLYEZVE'), 'olvashatatlan zár-állapotból „engedélyezve” lett');
  ok(!els['cm-system'].innerHTML.includes('A Windows dönt'), 'olvashatatlan zár-állapotnál is azt írja, hogy a Windows dönt');
  show([M(0, 'A', 5)], { calibration: 0, profile_guard: null });
  ok(!els['cm-system'].innerHTML.includes('NINCS telepítve'), 'olvashatatlan profil-zárból „nincs telepítve” lett');
  show([M(0, 'A', 5)], { registered: null, orphans: null });
  t = els['cm-system'].innerHTML;
  ok(!t.includes('✅ Nincs árva') && !t.includes('regisztráció ép'), 'elbukott felmérésből „minden ép” jelvény lett');
  h = show([M(0, 'A', 5, { hdr: H({ wcg_supported: false, wcg_enabled: true }) })]);
  ok(/Automatikus színkezelés[\s\S]*?cm-ctl-v">BEKAPCSOLVA/.test(h), 'régebbi Windows bekapcsolt ACM-je nem látszik');

  // a megkésett előnézet nem írhat a futó visszaállítás ablakába
  V.openColorReset(); V.closeColorReset(); V.openColorReset();
  previews[1]({ files: [], associations: [] });
  await Promise.resolve(); await Promise.resolve();
  ok(els['cmr-go'].disabled === false, 'az előnézet után nem indítható');
  V.cmDoReset();
  previews[0]({ files: [], associations: [] });
  await Promise.resolve(); await Promise.resolve();
  ok(els['cmr-go'].disabled === true && els['cmr-body'].innerHTML.includes('folyamatban'), 'egy régi előnézet felülírta a futó visszaállítást');
  V.cmShowResetResult({ done: [], errors: ['x'] });
  ok(els['cmr-cancel'].disabled === false, 'az eredmény után nem zárható be');
  V.openColorReset();
  previews[2]({ error: 'bumm' });
  await Promise.resolve(); await Promise.resolve();
  ok(els['cmr-go'].disabled === true && els['cmr-body'].innerHTML.includes('bumm'), 'hibás előnézetből indítható');

  V.openColorReset();
  previews[3]({ files: [], associations: [], acm_guard: null, profile_guard: false });
  await Promise.resolve(); await Promise.resolve();
  ok(/zár[^<]*nem olvasható/.test(els['cmr-body'].innerHTML), 'az előnézet elhallgatja a nem olvasható zárat');
  V.openColorReset();
  previews[4](null);
  await Promise.resolve(); await Promise.resolve();
  ok(els['cmr-body'].innerHTML.includes('nem érkezett válasz') && els['cmr-go'].disabled === true, 'válasz nélküli előnézetnél nincs ok kiírva');

  console.log(bad ? bad + ' hiba' : 'OK');
  process.exit(bad ? 1 : 0);
})();
