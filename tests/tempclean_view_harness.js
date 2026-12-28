// A Rendszer karbantartás nézet VALÓDI JS-e DOM-csonkkal (2026-12-28): a böngészős pipák alaphelyzete,
// a figyelmeztetés a kérdésben, a méretek kiírása, a hibaágak, az újraindító bezárás-gomb.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8').replace(/\r\n/g, '\n');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
const cut = (a, b) => { const i = js.indexOf(a); if (i < 0) throw new Error('nincs: ' + a); return js.slice(i, js.indexOf(b, i)); };
const src = cut('const TC_KEYS = [', "let mpFolder = '';") + cut('function closeProgressModal() {', '\nfunction ')
  + '\nlet progressTimer = null;';
let bad = 0;
const ok = (c, msg) => { if (!c) { bad++; console.log('HIBA: ' + msg); } };
const tick = async () => { for (let i = 0; i < 15; i++) await null; };
const un = s => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');

function world(answer, confirm = true) {
  const els = {}, calls = [], toasts = [], asked = [];
  const mk = id => { const cls = new Set(); return { id, style: {}, textContent: '', innerHTML: '', disabled: false,
    classList: { add: c => cls.add(c), remove: c => cls.delete(c), contains: c => cls.has(c), toggle(c, on) { on ? cls.add(c) : cls.delete(c); } },
    set className(v) { cls.clear(); v.split(' ').forEach(c => cls.add(c)); }, get className() { return [...cls].join(' '); } }; };
  // Csak a lapon tényleg létező azonosító adható vissza: egy elírt id itt is null.
  const el = id => { if (els[id]) return els[id]; if (!html.includes(`id="${id}"`)) return null;
    const e = els[id] = mk(id); const m = html.match(new RegExp(`<(?:b|span)[^>]*id="${id}"[^>]*>([^<]*)<`));
    if (m) e.textContent = un(m[1]);
    const c = html.match(new RegExp(`<input type="checkbox" id="${id}"([^>]*)>`));
    if (c) { e.defaultChecked = / checked/.test(c[1]); e.checked = e.defaultChecked; }
    return e; };
  const api = () => new Proxy({}, { get: (_t, n) => async (...a) => { calls.push([n, ...a]); const r = answer && answer[n];
    if (r instanceof Error) throw r; return r; } });
  const w = new Function('document', 'api', 'toast', 'showConfirm', 'setTimeout', 'clearInterval',
    src + '\nreturn {loadTempClean, tcReset, renderTempSizes, tcUpdateTotal, cleanTempFiles, repairSystemFiles, checkSystemDisk,'
    + ' optimizeSystemDisk, closeProgressModal, setRestart: v => { mpRestart = v; }, KEYS: TC_KEYS, RISKY: TC_RISKY};')(
    { getElementById: el }, api, (m, t) => toasts.push([t, m]), async (t, m) => { asked.push(m); return confirm; }, f => f(), () => {});
  const box = k => el('tc-' + k.replace(/_/g, '-'));
  return { w, el, box, calls, toasts, asked, on: () => w.KEYS.filter(k => box(k).checked) };
}
const G = 1073741824;
const J = o => ({ sizes: Object.assign({ user_temp: { bytes: 2 * G, files: 1234 }, windows_temp: { bytes: null, files: null, partial: true },
  recycle_bin: { bytes: 0, files: 0 }, windows_old: { bytes: 0, files: 0, missing: true }, component_cleanup: { bytes: null },
  browser_cookies: { bytes: 5000, files: 2, apps: ['Chrome', 'Edge'] } }, o), disk: { free: 10 * G, total: 100 * G } });
const BASE = 'user_temp,windows_temp,wu_cache,recycle_bin';

(async () => {
  let x = world();
  x.w.KEYS.forEach(k => { x.box(k).checked = true; });      // előző gépről ottfelejtett pipák
  x.w.loadTempClean(); await tick();
  ok(!x.w.RISKY.some(k => x.box(k).checked), 'belépéskor a veszélyes pipák kikapcsolnak');
  ok(!x.box('browser_cookies').checked && !x.box('browser_cache').checked, 'a böngészős pipák kikapcsolnak');
  ok(x.box('wer').checked, 'az ártalmatlan pipa megmarad');
  ok(x.calls.some(c => c[0] === 'scan_temp_sizes'), 'belépéskor mér');
  x.w.tcReset(false);
  ok(x.on().join() === BASE, 'az Alapbeállítás a négy ajánlott: ' + x.on());

  x = world(); x.w.renderTempSizes(J());
  ok(x.el('tcs-user_temp').textContent === '2.0 GB' && /1\s?234 fájl/.test(x.el('tcn-user_temp').textContent), 'méret és darab');
  ok(x.el('tcs-windows_temp').textContent === 'nem mérhető', 'az olvashatatlan nem 0');
  ok(x.el('tcs-recycle_bin').textContent === 'üres' && x.el('tcs-windows_old').textContent === 'nincs ilyen', 'üres / nincs');
  ok(x.el('tcn-browser_cookies').textContent === 'Chrome, Edge', 'melyik böngésző');
  ok(x.el('tc-total').textContent === 'kb. 2.0 GB' && x.el('tc-bar-gain').style.width === '2.00%', 'összeg és sáv');
  ok(/Windows\)/.test(x.el('tc-note').textContent), 'a nem mérhetőt kimondja: ' + x.el('tc-note').textContent);
  x.box('user_temp').checked = false; x.w.tcUpdateTotal();
  ok(x.el('tc-bar-gain').style.width === '0.00%' && !x.el('tci-user_temp').classList.contains('on'), 'a pipa élőben hat');

  x.box('browser_cookies').checked = true; x.box('windows_old').checked = true;
  await x.w.cleanTempFiles();
  ok(/ÚJRA BE KELL JELENTKEZNI/.test(x.asked[0]), 'a kérdés kimondja a kijelentkezést');
  ok(!/Előző Windows/.test(x.asked[0]), 'ami nincs a gépen, azt nem ígéri: ' + x.asked[0]);
  const c = x.calls.find(q => q[0] === 'clean_temp_files');
  ok(c && Object.keys(c[1]).length === x.w.KEYS.length && c[1].browser_cookies === true && c[1].browser_cache === false, 'minden kulcs kimegy');

  x = world(null, false); x.w.renderTempSizes(J()); await x.w.cleanTempFiles();
  ok(!x.calls.some(q => q[0] === 'clean_temp_files'), 'a Mégse nem töröl');
  x = world(); x.w.KEYS.forEach(k => { x.box(k).checked = false; }); await x.w.cleanTempFiles();
  ok(!x.asked.length && x.toasts.length === 1, 'üres választás: szól, nem kérdez');

  x = world({ scan_temp_sizes: new Error('halott'), clean_temp_files: new Error('halott'), check_system_disk: new Error('halott') });
  x.w.loadTempClean(); await tick();
  ok(!x.el('btn-tc-scan').disabled && /halott/.test(x.el('tc-note').textContent), 'a mérés hibája látszik, a gomb él');
  await x.w.cleanTempFiles(); x.w.checkSystemDisk(); await tick();
  ok(x.toasts.filter(t => t[0] === 'error').length === 2, 'az indítás hibája látszik');

  x = world(); await x.w.repairSystemFiles(); x.w.checkSystemDisk(); x.w.optimizeSystemDisk(); await tick();
  ok(x.calls.map(q => q[0]).join() === 'repair_system_files,check_system_disk,optimize_system_disk', 'a három javító gomb: ' + x.calls);

  x = world({ restart_app: { success: true } }); x.w.closeProgressModal(); await tick();
  ok(!x.calls.length, 'sima bezárás nem indít újra');
  x.w.setRestart(true); x.w.closeProgressModal(); await tick();
  ok(x.calls.map(q => q[0]).join() === 'restart_app,exit_app', 'újraindítás, majd kilépés: ' + x.calls);
  x = world({ restart_app: { success: false } }); x.w.setRestart(true); x.w.closeProgressModal(); await tick();
  ok(!x.calls.some(q => q[0] === 'exit_app') && x.toasts.some(t => t[0] === 'error'), 'bukott újraindításnál nem lép ki');
  console.log(bad ? bad + ' HIBA' : 'MINDEN OK');
})().catch(e => { console.log('KIVÉTEL ' + e.stack); process.exit(1); });
