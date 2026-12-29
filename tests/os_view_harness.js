// Az Operációs rendszer nézet VALÓDI JS-e DOM-csonkkal (2026-12-29): csempék, megkésett válaszok, BitLocker
// meghajtónként és magától frissülve, nem olvasható állapotok, a kérdések szövege, block.bat eredménye.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8').replace(/\r\n/g, '\n');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
const cut = (a, b) => { const i = js.indexOf(a); if (i < 0) throw new Error('nincs: ' + a); return js.slice(i, js.indexOf(b, i)); };
const src = cut('const osSeq = {', '/* ========== MELYIK WINDOWS?') + cut('function checkWuStatus() {', 'async function startAutoFix(')
  + cut('async function downloadBlockScript() {', '\n/* ====') + cut('let winActState = null;', 'async function activateOffice()')
  + cut('async function activateWindows() {', '\n/* ====');
let bad = 0;
const ok = (c, msg) => { if (!c) { bad++; console.log('HIBA: ' + msg); } };
const tick = async () => { for (let i = 0; i < 20; i++) await null; };
const view = html.slice(html.indexOf('id="view-os"'), html.indexOf('<!-- VIEW: Hardware Info -->'));

function world(answer, confirm = true) {
  const els = {}, calls = [], asked = [], timers = [];
  const mk = id => { let h = ''; const e = { id, style: {}, className: '', disabled: false, checked: false, onclick: null,
    get innerHTML() { return h; }, set innerHTML(v) { h = String(v); }, get textContent() { return h.replace(/<[^>]*>/g, ''); },
    set textContent(v) { h = String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;'); }, querySelector: () => els['q:' + id] = els['q:' + id] || mk('q:' + id) };
    if (id.startsWith('ost-')) e.children = [mk('l'), mk('v'), mk('s')]; return e; };
  // Csak a nézetben tényleg létező azonosító adható vissza: egy elírt id itt is null.
  const el = id => els[id] || (view.includes(`id="${id}"`) ? (els[id] = mk(id)) : null);
  const api = () => new Proxy({}, { get: (_t, n) => async (...a) => { calls.push([n, ...a]); const r = answer && answer[n];
    const v = typeof r === 'function' ? await r() : r; if (v instanceof Error) throw v; return v; } });
  const w = new Function('document', 'api', 'toast', 'showConfirm', 'setTimeout', 'clearTimeout', 'esc',
    'let currentView = "os";' + src + '\nreturn {refreshOsView, checkBitlockerStatus, renderBitlocker, checkPowerPlanStatus, renderPowerPlanStatus,'
    + ' applyBalancedMode, disableBitlocker, checkWuStatus, updateWuStatus, loadWinActView, renderActivationStatus, osPush, activateWindows,'
    + ' downloadBlockScript, leave: () => { currentView = "home"; }};')(
    { getElementById: el }, api, () => {}, async (t, m) => { asked.push(t + '\n' + m); return confirm; },
    (f, ms) => { timers.push([f, ms]); return timers.length; }, () => {}, s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;'));
  const tile = k => [el('ost-' + k).className.replace('os-tile ', ''), el('ost-' + k).children[1].textContent, el('ost-' + k).children[2].textContent];
  return { w, el, calls, asked, timers, tile };
}
const vol = o => Object.assign({ mount: 'C:', system: true, state: 'on', color: 'warning', text: 'Titkosítva, a védelem aktív',
  size_gb: 476, can_disable: true, blocked: '', note: '' }, o);
const WIN = o => ({ windows: Object.assign({ activated: true, status_text: 'Aktiválva', status_color: 'ok', os_caption: 'Microsoft Windows 11 Pro',
  oem_key: 'AAAAA-1', oem_known: true }, o), office: { products: [] }, plan: { ready: true }, office_plan: { ready: true } });

(async () => {
  // minden lekérdezés elhasal: sehol nem maradhat „lekérdezése...” és nem állíthat semmit
  const dead = new Error('halott');
  let x = world({ check_wu_status: dead, get_activation_status: dead, get_bitlocker_status: dead, get_power_plan_status: dead });
  x.w.refreshOsView(); await tick();
  for (const k of ['wu', 'drv', 'win', 'office', 'bl', 'pp']) ok(x.tile(k)[0] === 'unknown' && x.tile(k)[1] === 'Nem olvasható', k + ' csempe hibánál: ' + x.tile(k));
  for (const id of ['wu-status', 'winact-windows', 'winact-office', 'bl-status', 'pp-status']) ok(!/lekérdezése/.test(x.el(id).textContent), id + ' ott ragadt: ' + x.el(id).textContent);

  // a WU: a csempék, és lent csak a többlet
  x = world(); x.w.updateWuStatus({ status: 'S', color: 'warning', pause: 'Szüneteltetve', pause_sub: '2036.12.26-ig', paused: true, drivers: 'Letiltva', drivers_sub: 'd', drivers_off: true, notes: ['ℹ️ <vár>'] });
  ok(x.tile('wu').join() === 'ok,Szüneteltetve,2036.12.26-ig' && x.tile('drv')[0] === 'ok', 'WU-csempék: ' + x.tile('wu'));
  ok(x.el('wu-status-lines').innerHTML === '<div>ℹ️ &lt;vár></div>', 'a megjegyzés: ' + x.el('wu-status-lines').innerHTML);

  // megkésett régi válasz nem írhatja felül az újabbat
  const wait = []; x = world({ get_bitlocker_status: () => new Promise(r => wait.push(r)) });
  x.w.checkBitlockerStatus(); x.w.checkBitlockerStatus(); await tick();
  wait[1]({ volumes: [vol({ state: 'off', color: 'enabled', text: 'Nincs titkosítva', can_disable: false })], color: 'enabled' }); await tick();
  wait[0]({ volumes: [vol()], color: 'warning' }); await tick();
  ok(x.tile('bl')[1] === 'Nincs titkosítva', 'a régi válasz felülírta: ' + x.tile('bl'));
  x.w.checkBitlockerStatus(); await tick(); x.w.osPush('bl', x.w.renderBitlocker, { volumes: [vol()], color: 'warning' });
  wait[2]({ volumes: [], color: 'unknown' }); await tick();
  ok(x.tile('bl')[1] === 'Titkosítva', 'a Python eseménye az újabb');

  // BitLocker: soronként gomb, tiltás okkal, a kérdés a jó meghajtóról szól
  x = world(); x.w.renderBitlocker({ color: 'warning', volumes: [vol({ blocked: 'Előbb a D:' }), vol({ mount: 'D:', system: false, note: 'kulcsot fog kérni' }), vol({ mount: 'E:', system: false, state: 'locked', text: 'Zárolva', can_disable: false })] });
  const h = x.el('bl-vols').innerHTML;
  ok((h.match(/<button/g) || []).length === 2 && /disabled onclick="disableBitlocker\(0\)"/.test(h) && !/disabled onclick="disableBitlocker\(1\)"/.test(h), 'gombok: ' + h);
  ok(/Előbb a D:/.test(h) && x.el('bl-status').style.display === 'none' && x.tile('bl')[2] === 'C:, D:, E:', 'ok kiírva, összegző elrejtve');
  await x.w.disableBitlocker(1);
  ok(/D:/.test(x.asked[0]) && /kulcsot fog kérni/.test(x.asked[0]) && x.calls.some(c => c[0] === 'disable_bitlocker' && c[1] === 'D:'), 'D: kikapcsolása: ' + x.asked);
  x = world(null, false); x.w.renderBitlocker({ volumes: [vol()] }); await x.w.disableBitlocker(0);
  ok(!x.calls.length, 'a Mégse nem kapcsol ki semmit');

  // visszafejtés közben percenként frissül, de csak nyitott nézetnél
  const dec = { busy: true, percent: 63, color: 'working', volumes: [vol({ state: 'decrypting', color: 'working', text: 'még 63%', can_disable: false })] };
  x = world({ get_bitlocker_status: dec }); x.w.renderBitlocker(dec);
  ok(x.tile('bl').join() === 'busy,Kikapcsolás folyamatban,63% titkosítva' && x.timers.length === 1 && x.timers[0][1] === 60000, 'folyamat: ' + x.tile('bl'));
  x.timers[0][0](); ok(!/lekérdezés/.test(x.tile('bl')[2]), 'a háttér-frissítés nem villogtat'); await tick();
  ok(x.calls.length === 1 && x.timers.length === 2, 'újrakérdez és újra időzít');
  x.w.leave(); x.timers[1][0](); await tick(); ok(x.calls.length === 1, 'más nézetnél leáll');

  // energiaséma
  x = world(); x.w.renderPowerPlanStatus({ kind: 'balanced', name: 'Kiegyensúlyozott' });
  ok(x.el('btn-balanced').disabled && x.tile('pp')[1] === 'Kiegyensúlyozott', 'kiegyensúlyozottnál nincs mit visszaállítani');
  x.w.renderPowerPlanStatus({ kind: 'performance', name: 'Telj' }); ok(!x.el('btn-balanced').disabled && x.tile('pp')[0] === 'ok', 'teljesítmény');
  x.w.applyBalancedMode(); ok(x.calls[0][0] === 'apply_balanced_mode', 'vissza-gomb');

  // licenc
  x = world(); x.w.renderActivationStatus(WIN());
  ok(x.tile('win').join() === 'ok,Aktiválva,Windows 11 Pro' && x.tile('office')[1] === 'Nem látszik licenc', 'licenc-csempék: ' + x.tile('win') + ' / ' + x.tile('office'));
  await x.w.activateWindows();
  ok(/AAAAA-1/.test(x.asked[0]) && !/MINDIG/.test(x.asked[0]) && x.calls.some(c => c[0] === 'activate_windows'), 'az aktiválás kérdése: ' + x.asked[0]);
  x = world(); x.w.renderActivationStatus(Object.assign(WIN({ oem_key: '', oem_known: false, status_text: 'Nem olvasható', status_color: 'unknown' }), { plan: { ready: false, text: 'próbáld újra' }, office: { products: [], error: 'x' } }));
  ok(!/nincs gyári kulcs/.test(x.el('winact-windows').innerHTML) && x.el('btn-winact').disabled && /próbáld újra/.test(x.el('winact-plan').innerHTML), 'a nem olvasható kulcs nem „nincs”');
  ok(!/Nem található/.test(x.el('winact-office').innerHTML) && x.tile('office')[0] === 'unknown', 'a nem olvasható Office nem „nincs”');

  // block.bat
  x = world({ download_block_script: { success: true, path: 'C:\\DriverVarazslo\\block.bat' } }); await x.w.downloadBlockScript();
  ok(/C:\\DriverVarazslo\\block\.bat/.test(x.el('block-result').innerHTML), 'az útvonal kint marad');
  x.el('block-result').querySelector().onclick(); ok(x.calls.some(c => c[0] === 'open_file' && c[1] === 'C:\\DriverVarazslo'), 'mappa megnyitása');
  x = world({ download_block_script: { success: false, error: 'nincs net' } }); await x.w.downloadBlockScript();
  ok(/❌.*nincs net/.test(x.el('block-result').textContent) && !x.el('btn-blockscript').disabled, 'a hiba a kártyán marad');

  // minden onclick létező függvényre mutat, és nincs natív confirm()
  for (const m of view.matchAll(/onclick="([a-zA-Z0-9_]+)\(/g)) ok(m[1] === 'api' || new RegExp('function ' + m[1] + '\\(').test(js), 'nincs ilyen függvény: ' + m[1]);
  for (const m of view.matchAll(/osJump\('([^']+)'\)/g)) ok(view.includes(`id="${m[1]}"`), 'nincs ilyen szakasz: ' + m[1]);
  ok(!/[^a-zA-Z.]confirm\(/.test(src), 'natív confirm()');
  console.log(bad ? bad + ' hiba' : 'MINDEN OK');
})();
