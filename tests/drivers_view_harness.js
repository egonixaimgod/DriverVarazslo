// A Driverek kezelése nézet VALÓDI JS-e DOM-csonkkal (2026-12-28): kijelölés, nyomtató-szűrő, fülek,
// üres állapotok, törlés-megerősítő, újratöltés feladat után, duplikátum-panel, újrakötés gombja.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8').replace(/\r\n/g, '\n');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
const cut = (a, b) => { const i = js.indexOf(a); if (i < 0) throw new Error('nincs meg: ' + a); return js.slice(i, js.indexOf(b, i + 1)); };
const src = cut('/* ========== STATE', '/* ========== PYWEBVIEW BRIDGE') + '\nlet isResumeLeg = false;\n'
  + cut('/* ========== EVENTS FROM PYTHON', '/* ========== NAVIGATION')
  + cut('/* ========== MELYIK WINDOWS?', '/* ========== HARDWARE SCAN')
  + cut('async function rebindDrivers', '\nfunction showProgressModal');
const esc = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');

let bad = 0;
const ok = (c, msg) => { if (!c) { bad++; console.log('HIBA: ' + msg); } };
const tick = async () => { for (let i = 0; i < 15; i++) await null; };

function world() {
  const els = {}, calls = [], wait = {}, toasts = [], confirms = [], modals = [];
  const mk = id => {
    const cls = new Set();
    return {
      id, style: {}, hidden: false, disabled: false, checked: id === 'hide-printer-drivers', value: '', title: '', dataset: {},
      children: [], _h: '',
      classList: { toggle(c, on) { (on === undefined ? !cls.has(c) : on) ? cls.add(c) : cls.delete(c); }, add: c => cls.add(c),
                   remove: c => cls.delete(c), contains: c => cls.has(c) },
      set className(v) { cls.clear(); String(v).split(/\s+/).filter(Boolean).forEach(c => cls.add(c)); }, get className() { return [...cls].join(' '); },
      setAttribute() {}, getAttribute() { return ''; }, removeAttribute() {}, addEventListener() {},
      appendChild(c) { this.children.push(c); }, querySelector() { return null; }, querySelectorAll() { return []; },
      getBoundingClientRect() { return { width: 0, height: 0, top: 0, left: 0, right: 0, bottom: 0 }; }, scrollIntoView() {},
      set innerHTML(v) { this._h = String(v); this.children = []; }, get innerHTML() { return this._h; },
      set textContent(v) { this._h = esc(v); this.children = []; }, get textContent() { return this._h; } };
  };
  const el = id => els[id] || (els[id] = mk(id));
  const document = { getElementById: el, createElement: () => mk(''), querySelector: () => null, addEventListener() {},
    querySelectorAll: q => /^\.dup-check/.test(q)
      ? [...el('dup-results').innerHTML.matchAll(/class="dup-check" data-pub="([^"]+)" checked/g)].map(m => ({ checked: true, dataset: { pub: m[1] } })) : [] };
  const api = () => new Proxy({}, { get: (_t, n) => n === 'js_log' ? () => {} : (...a) => new Promise((res, rej) => {
    calls.push([n, ...a]); (wait[n] = wait[n] || []).push({ res, rej }); }) });
  let answer = true;
  const window = { addEventListener() {}, innerHeight: 800 };
  const names = ['document', 'window', 'api', 'toast', 'esc', 'showConfirm', 'onTaskComplete', 'syncStickyHead', 'getComputedStyle',
                 'setTimeout', 'clearTimeout', 'showProgressModal'];
  const w = new Function(...names, src + '\nreturn {handle: window.handlePyEvent, togglePrinterFilter, selectUnusedDrivers, setDrvTab,'
    + ' deleteSelected, toggleDriverSel, filterDrivers, drvSysPick, scanDupDrivers, onDupDriversLoaded, deleteDupDrivers, rebindDrivers, renderDriverTable,'
    + ' sel: () => [...selectedDrivers].map(i => drivers[i].published).sort(), tab: () => drvTab, view: v => { currentView = v; },'
    + ' visible: () => getFilteredDriverIndices().map(i => drivers[i].published)};')(
    document, window, api, (m, t) => toasts.push([t, m]), esc, async (t, m) => { confirms.push(m); return answer; }, () => {}, () => {},
    () => ({ display: 'block', lineHeight: '20px' }), () => 0, () => {}, (...a) => modals.push(a));
  w.view('drivers');
  const reply = async (n, v) => { const p = (wait[n] || []).shift(); if (!p) throw new Error('nem hívta: ' + n); v instanceof Error ? p.rej(v) : p.res(v); await tick(); };
  const count = n => calls.filter(c => c[0] === n).length;
  return { w, el, calls, reply, toasts, confirms, modals, count, table: () => el('driver-tbody').children.map(c => c.innerHTML).join('\n'),
           last: n => calls.filter(c => c[0] === n).pop(), setAnswer: v => { answer = v; } };
}
const drv = (n, orig, cls) => ({ published: 'oem' + n + '.inf', original: orig, provider: 'P', class: cls || 'Net', version: '1.' + n });
const LIST = [drv(1, 'wifi.inf'), drv(2, 'old.inf', 'System'), drv(3, 'hpprn.inf', 'Printer'), drv(4, 'vpn.inf')];
const USAGE = { usage: { 'oem1.inf': { state: 'active', summary: 'Wi-Fi' }, 'oem2.inf': { state: 'unused' }, 'oem3.inf': { state: 'standby' }, 'oem4.inf': { state: 'idle' } }, counts: {} };
const load = (x, o) => x.w.handle({ event: 'drivers_loaded', data: Object.assign({ drivers: LIST.map(d => ({ ...d })), elapsed: 1, target: '', store_gen: 1 }, o) });

(async () => {
  // 1. a nyomtató-felismerés vége csak a nyomtató-sorok kijelölését veszi el
  let x = world(); load(x); await tick();
  x.w.toggleDriverSel(0); x.w.toggleDriverSel(2);
  await x.reply('get_printer_driver_infs', { published: ['oem3.inf'], count: 1 });
  ok(JSON.stringify(x.w.sel()) === '["oem1.inf"]', 'a technikus kijelölése megmarad, csak a nyomtató esik ki: ' + x.w.sel());
  await x.reply('get_driver_usage', USAGE);

  // 2. a kapcsoló nem dobja el a másik fülön / keresésen kívül lévő kijelölést
  x.w.setDrvTab('unused'); x.w.togglePrinterFilter();
  ok(JSON.stringify(x.w.sel()) === '["oem1.inf"]', 'a másik fülön lévő kijelölés megmarad: ' + x.w.sel());

  // 3. a törlés-megerősítő: a nem látható kijelölt sor, a használatban lévő, és a kimenő hívás
  x.setAnswer(false); await x.w.deleteSelected();
  ok(/NEM látszik/.test(x.confirms[0]) && /wifi\.inf/.test(x.confirms[0]) && /MOST IS HASZNÁL/.test(x.confirms[0]), 'a megerősítő kimondja: ' + x.confirms[0]);
  ok(/visszaállítási pontot készít/.test(x.confirms[0]) && !x.count('delete_drivers'), 'Mégse után nincs törlés');
  x.setAnswer(true); x.w.deleteSelected(); await tick();
  ok(JSON.stringify(x.last('delete_drivers')) === '["delete_drivers",["oem1.inf"],false,""]', 'kimenő hívás: ' + JSON.stringify(x.last('delete_drivers')));

  // 4. „Csak a nem használtak” a Használatban fülön állva is működik, és látszik, mit jelölt ki
  x.w.setDrvTab('active'); x.w.selectUnusedDrivers();
  ok(JSON.stringify(x.w.sel()) === '["oem2.inf"]' && x.w.visible().includes('oem2.inf'), 'nem használtak: ' + x.w.sel() + ' / ' + x.w.visible());

  // 5. üres táblázat: magyarázat, és a kiválasztott fül nem tűnik el
  x.w.setDrvTab('idle'); x.el('driver-search').value = 'nincsilyen<b>'; x.w.filterDrivers();
  ok(/Nincs a szűrésnek megfelelő/.test(x.table()) && /a keresés/.test(x.table()) && /a kiválasztott fül/.test(x.table()), 'üres keresés: ' + x.table());
  ok(/tab-todo active/.test(x.el('drv-tabs').innerHTML), 'a kiválasztott fül 0 elemmel is látszik');
  ok(/nyomtató-szűrő \(1 db\)/.test(x.table()), 'a nyomtató-szűrő is ok');

  // 6. törlés után PONTOSAN egy újratöltés; változatlan tárnál más feladat után nincs
  let n = x.count('load_drivers');
  x.w.handle({ event: 'task_complete', data: { task: 'delete' } }); await tick(); await x.reply('driver_store_gen', 1);
  ok(x.count('load_drivers') === n + 1, 'törlés után egy újratöltés');
  load(x); await tick(); n = x.count('load_drivers');
  x.w.handle({ event: 'task_complete', data: { task: 'benchmark' } }); await tick(); await x.reply('driver_store_gen', 1);
  ok(x.count('load_drivers') === n, 'változatlan driver-tárnál nincs újratöltés');
  x.w.handle({ event: 'task_complete', data: { task: 'rebind', reboot: true } }); await tick();
  ok(x.count('load_drivers') === n && x.count('driver_store_gen') === 2, 'újraindítás előtt nem kérdez semmit');

  // 7. elbukott lista és elbukott nyomtató-felismerés: nem „nincs driver”, nem „nincs nyomtató”
  x = world(); load(x, { drivers: [], error: 'DISM 1726' }); await tick();
  ok(/nem kérdezhető le/.test(x.table()) && /DISM 1726/.test(x.table()) && /nem kérdezhető le/.test(x.el('driver-count-badge').textContent), 'elbukott lista: ' + x.table());
  load(x, { drivers: [] }); await tick();
  ok(/Nincs harmadik féltől származó driver/.test(x.table()), 'tényleg üres lista');
  load(x); await tick(); await x.reply('get_printer_driver_infs', { published: [], count: 0, error: 'INF nem olvasható' });
  ok(x.toasts.some(t => t[0] === 'warning' && /INF nem olvasható/.test(t[1])), 'a bukott felismerés kiírva');
  x.w.toggleDriverSel(0); x.w.deleteSelected(); await tick();
  ok(/nyomtató-driver is lehet/.test(x.confirms[0]) && /még nem végzett/.test(x.confirms[0]), 'a megerősítő kimondja, mit nem tudunk: ' + x.confirms[0]);

  // 8. másik Windows: a felismerés és a törlés is a lista lemezével megy, visszaállítási pontot nem ígér
  x = world(); x.w.drvSysPick(true); await tick(); await x.reply('check_restore_target', { ok: true, root: 'D:\\', label: 'W10' });
  load(x, { target: 'D:\\' }); await tick();
  ok(x.last('get_printer_driver_infs')[2] === 'D:\\', 'a nyomtató-felismerés a lista lemezéről megy');
  await x.reply('get_driver_usage', { usage: {}, offline: true });
  x.w.toggleDriverSel(1); x.w.deleteSelected(); await tick();
  ok(/D:\\/.test(x.confirms[0]) && /nem készíthető/.test(x.confirms[0]) && !/visszaállítási pontot készít/.test(x.confirms[0]), 'offline megerősítő: ' + x.confirms[0]);
  ok(x.last('delete_drivers')[3] === 'D:\\', 'a törlés a lista lemezére megy');

  // 9. duplikátumok: ha nem tudjuk, mi aktív, nem állítjuk; bukott keresés nem „nincs duplikátum”
  const g = (a) => [{ original: 'a.inf', provider: 'P', class: 'Net', keep: { published: 'oem9.inf', version: '2' }, dups: [{ published: 'oem8.inf', version: '1', active: a }] }];
  x = world(); x.w.onDupDriversLoaded({ groups: g(true), deletable: 0, active_unknown: true });
  ok(/nem állapítható meg/.test(x.el('dup-results').innerHTML) && !/ÉPP HASZNÁLJA|HASZNÁLATBAN/.test(x.el('dup-results').innerHTML), 'ismeretlen aktív-lista');
  x.w.onDupDriversLoaded({ groups: g(true), deletable: 0 });
  ok(/ÉPP HASZNÁLJA/.test(x.el('dup-results').innerHTML), 'ismert aktív-lista');
  x.w.onDupDriversLoaded({ groups: [], error: 'DISM' });
  ok(/nem sikerült/.test(x.el('dup-results').innerHTML), 'a bukott keresés a panelen is látszik');
  x.w.onDupDriversLoaded({ groups: g(false), deletable: 1 }); load(x); await tick();
  x.w.handle({ event: 'task_complete', data: { task: 'delete' } }); await tick(); await x.reply('driver_store_gen', 2);
  ok(/indíts új keresést/.test(x.el('dup-results').innerHTML) && x.el('btn-dup-delete').style.display === 'none', 'törlés után az elavult találat eltűnik');

  // 10. újrakötés: a folyamat-ablakot a backend nyitja (foglalt programnál nem ragadhat ott), a gomb felirata marad
  x = world(); x.el('btn-rebind').textContent = 'EREDETI'; x.w.rebindDrivers(true); await tick(); await x.reply('rescan_and_rebind_drivers', null);
  ok(!x.modals.length && x.el('btn-rebind').textContent === 'EREDETI' && !x.el('btn-rebind').disabled, 'újrakötés gomb: ' + x.el('btn-rebind').textContent);

  console.log(bad ? bad + ' HIBA' : 'OK');
  process.exit(bad ? 1 : 0);
})().catch(e => { console.log('KIVÉTEL: ' + e.stack); process.exit(1); });
