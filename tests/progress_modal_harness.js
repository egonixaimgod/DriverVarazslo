// A folyamat-ablak fejlécének meghajtása DOM-csonkkal: a ui.html VALÓDI függvényei futnak.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');

function grab(name) {            // egy top-level függvény forrása, kapcsos-zárójel számlálással
  const i = js.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('nincs: ' + name);
  let d = 0, j = js.indexOf('{', i);
  for (let k = j; k < js.length; k++) {
    if (js[k] === '{') d++;
    else if (js[k] === '}' && --d === 0) return js.slice(i, k + 1);
  }
}
const els = {};
function el(id) {
  if (!els[id]) {
    const cls = new Set(id === 'mp-ring' ? ['indet'] : []);
    els[id] = {
      id, _t: '', style: { display: '' }, children: [],
      get textContent() { return this._t; }, set textContent(v) { this._t = String(v); this._h = String(v); },
      get innerHTML() { return this._h || ''; },
      set innerHTML(v) { this._h = String(v); this._t = String(v).replace(/<[^>]*>/g, ''); this.children = []; },
      classList: { add: c => cls.add(c), remove: c => cls.delete(c), contains: c => cls.has(c), toggle: () => {} },
      setAttribute() {}, appendChild(c) { this.children.push(c); }, querySelectorAll: () => [],
      scrollHeight: 0, scrollTop: 0, clientHeight: 0, disabled: false,
    };
  }
  return els[id];
}
const document = { getElementById: el, createElement: () => el('tmp' + Math.random()) };
const names = ['showProgressModal', 'updateProgressModal', 'updateStoreProgress', 'mpDedup', 'mpClassify', 'appendLog', 'mpSetHead',
               'mpEtaSecs', 'dlStallText', 'mpEtaTick', 'mpFmtSecs', 'onTaskComplete', 'mpShowReport', 'mpInline'];
const consts = js.match(/const MP_KIND = \[[\s\S]*?\n\];/)[0] + '\n' + js.match(/const MP_TAG = \{[\s\S]*?\};/)[0]
  + '\n' + js.match(/const MP_PLAIN_COUNT = .*;/)[0] + '\n' + js.match(/const DL_STALL_MS = .*;/)[0];
// Álóra a performance.now() helyett (a fejléc monoton órát használ, 2026-11-29).
let ora = 1000;
const performance = { now: () => ora };
const src = `let progressStartTime = 0, progressTimer = null, mpProg = {}, currentView = '', SERVICE_TOOLS = [];
  const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;');
  const setInterval = () => 1, clearInterval = () => {}, setTimeout = () => {};
  const loadDrivers = () => {}, loadBackupView = () => {}, checkWuStatus = () => {}, refreshServiceTools = () => {};
  ${consts}\n${names.map(grab).join('\n')}
  return { showProgressModal, updateProgressModal, updateStoreProgress, onTaskComplete, mpSetHead, mpDedup, mpEtaTick, appendLog,
           getProg: () => mpProg };`;
const api = new Function('document', 'performance', src)(document, performance);

const vis = id => el(id).style.display !== 'none';
const snap = () => ({
  pct: el('mp-pct').textContent, now: el('mp-now').textContent, sub: el('mp-sub').textContent,
  step: vis('mp-st-step') ? el('mp-st-step').textContent : null,
  eta: vis('mp-st-eta') ? el('mp-st-eta').textContent : null,
  status: vis('mp-status') ? el('mp-status').textContent : null,
  counter: vis('mp-counter') ? el('mp-counter').textContent : null,
  time: vis('mp-time'),
});
let bad = 0;
function check(name, got, want) {
  for (const k of Object.keys(want)) {
    const ok = want[k] instanceof RegExp ? want[k].test(String(got[k])) : got[k] === want[k];
    if (!ok) { bad++; console.log('  ELTÉR', name, k, '=', JSON.stringify(got[k]), ' várt:', String(want[k])); }
  }
  console.log((bad ? '' : 'ok  ') + name, JSON.stringify(got));
}

// 0) A driver-alkalmazások (Microsoft Store) kis sávja, 2026-12-23
const MB = 1048576;
const store = () => ({ lathato: vis('mp-store'), app: el('mp-store-app').textContent, pct: el('mp-store-pct').textContent,
  fill: el('mp-store-fill').style.width, state: el('mp-store-state').textContent, speed: el('mp-store-speed').textContent });
api.showProgressModal('1 Kattintásos Fix', '');
check('store-rejtve', store(), { lathato: false });
api.updateStoreProgress({ pct: 0, idx: 0, total: 0 });
check('store-nincs-app', store(), { lathato: false });
api.updateStoreProgress({ pct: 1, idx: 0, total: 5, state: 'alkalmazások keresése', speed: null });
check('store-kereses', store(), { lathato: true, app: '🛍️ 5 driver-alkalmazás kell ehhez a géphez', state: 'alkalmazások keresése', speed: '' });
api.updateStoreProgress({ pct: 34, idx: 2, total: 5, name: 'Realtek Audio Control', state: 'letöltés',
  speed: 5.5 * MB, bytes: 12.4 * MB, size: 60 * MB });
check('store-letoltes', store(), { app: '🛍️ 2 / 5 alkalmazás: Realtek Audio Control', pct: '34%', fill: '34%',
  state: /^letöltés · 12[.,]4 \/ 60 MB$/, speed: /^⬇ 5[.,]5 MB\/s$/ });
api.updateStoreProgress({ pct: 40, idx: 3, total: 5, name: 'Dolby', state: 'telepítés', speed: null, bytes: 0, size: 0 });
check('store-telepites', store(), { state: 'telepítés', speed: '' });
api.updateStoreProgress({ pct: 100, idx: 5, total: 5, done: true, ok: 5, failed: [], speed: null });
check('store-kesz', store(), { app: '🛍️ Driver-alkalmazások: 5 / 5 rendben', pct: '100%', state: '✅ Mind fent van' });
api.updateStoreProgress({ pct: 100, idx: 5, total: 5, done: true, ok: 4, failed: ['Dolby Audio Premium'], speed: null });
check('store-hiany', store(), { state: '❌ Nem ment fel: Dolby Audio Premium' });
api.showProgressModal('Másik művelet', '');
check('store-uj-ablak', store(), { lathato: false });

// 1) Letöltés bájtokban (a bejelentett kép): nem "lépés: 12582912 / 32272456"
api.showProgressModal('Szervíz Programok Telepítése', '');
api.updateProgressModal({ log: '🌐 Programok előkészítése (első alkalommal letöltés)...', indeterminate: true });
check('indeterminate', snap(), { pct: '•••', step: null, status: null, time: false, now: /Programok előkészítése/ });
api.updateProgressModal({ current: 12582912, total: 32272456, unit: 'bytes', status: '🌐 Letöltés: 12 / 31 MB' });
check('bytes', snap(), { pct: '39%', step: 'letöltve: 12 / 31 MB', status: null, counter: null, now: '🌐 Letöltés: 12 / 31 MB' });
api.updateProgressModal({ current: 80, total: 157, status: '📦 Kicsomagolás: 80/157 fájl' });
check('extract', snap(), { pct: '51%', step: 'lépés: 80 / 157' });
api.onTaskComplete({ task: 'x', status: '❌ Egyetlen program telepítése sem sikerült.' });
check('fail-end', snap(), { pct: '❌', step: null, eta: null, status: null, time: true });

// 2) Az 1 kattintásos fix törlési lába: számlálós sor -> utána számláló nélküli lépés
api.showProgressModal('1 Kattintásos Fix', '');
api.updateProgressModal({ log: 'Third-party driverek összegyűjtése és törlése...', indeterminate: true });
check('fix-phase', snap(), { now: 'Third-party driverek összegyűjtése és törlése...', pct: '•••' });
api.updateProgressModal({ log: '🗑 Törlés (58/58): oem57.inf', current: 58, total: 58 });
check('fix-del', snap(), { pct: '100%', step: 'lépés: 58 / 58', now: '🗑 Törlés (58/58): oem57.inf' });
api.updateProgressModal({ log: '  ✅ oem57.inf törölve' });
check('fix-result-line', snap(), { pct: '100%', now: '🗑 Törlés (58/58): oem57.inf' });
api.updateProgressModal({ log: '🔧 Wi-Fi driver újraépítése...' });
check('fix-next-step', snap(), { pct: '•••', step: null, eta: null, now: '🔧 Wi-Fi driver újraépítése...' });

// 3) WU-telepítés: a "3/13" számláló nem áll kint kétszer
api.updateProgressModal({ log: 'Összesen 13 driver telepítése...', total: 13, current: 0, counter: '0 / 13' });
api.updateProgressModal({ log: '  ✅ Intel - Net', current: 3, total: 13, counter: '3/13', ok: 3, fail: 0 });
check('wu', snap(), { pct: '23%', step: 'lépés: 3 / 13', sub: '', counter: null, now: 'Összesen 13 driver telepítése...' });

// 4) Százalékos és másodperces egység: nincs "lépés" chip
api.updateProgressModal({ current: 42, total: 100, unit: 'percent' });
check('percent', snap(), { pct: '42%', step: null });
api.updateProgressModal({ current: 300, total: 540, unit: 'seconds', status: '🧪 y-cruncher fut - 5 / 9 perc' });
check('seconds', snap(), { pct: '56%', step: null });
api.onTaskComplete({ task: 'x', status: '✅ Kész' });
check('ok-end', snap(), { pct: '100%', step: null, time: true });

// 5) 2026-11-26 („kész van, de a kör pörög tovább”): a lezárás UTÁN jött kései sor
//    (pl. a `_reboot_or_cancel` „Megszakítva” sora, vagy egy szakasz-nyitó) nem nyitja újra a kört.
api.updateProgressModal({ log: '🔧 Kései lépés-sor a lezárás után' });
api.updateProgressModal({ log: '⏳ Még egy', indeterminate: true });
check('late-after-end', snap(), { pct: '100%', now: '✅ Kész' });
// Egy új feladat ablaka viszont újra él.
api.showProgressModal('Új feladat', '');
api.updateProgressModal({ log: '🔧 Indul...', indeterminate: true });
check('new-task-live', snap(), { pct: '•••', now: '🔧 Indul...' });

// 6) 2026-11-26: a fix záró jelentése - az ÖSSZEFOGLALÓ/KÉSZ fejléc, a TEENDŐ kiemelt doboz
//    (a „TEENDŐ:” félkövér), a ✅ sor változatlanul „ok”.
api.showProgressModal('1 Kattintásos Fix', '');
const kinds = {};
for (const l of ['\n📊 ÖSSZEFOGLALÓ: összesen 17 driver települt.', '👉 TEENDŐ: dugd be az eszközt',
                 '✅ Minden törölt csomag helyére került driver.', '\n🎉 KÉSZ! a lánc lezárul.']) {
  api.updateProgressModal({ log: l });
  const kids = el('mp-log').children, last = kids[kids.length - 1];
  kinds[[...l.trim()][0]] = { cls: last.className, html: last.innerHTML };
}
check('report-classes', {
  title: kinds['📊'].cls, todo: kinds['👉'].cls, ok: kinds['✅'].cls, done: kinds['🎉'].cls,
  bold: /<b>TEENDŐ:<\/b> dugd be/.test(kinds['👉'].html),
}, { title: 'mp-line title', todo: 'mp-line todo', ok: 'mp-line ok', done: 'mp-line title', bold: true });

// 7) 2026-11-29 („ne az legyen h csak sima plain text”): a terepi naplók sorfajtái - szó szerinti
//    sorok a letöltött naplókból.
api.showProgressModal('1 Kattintásos Fix', '');
const sorok = {
  '-1. LÉPÉS: Windows Update szüneteltetése és újraindítás...': 'mp-line phase',
  '--- KATALÓGUS-ZÁRÓKÖR: 12 eszköz keresése a Microsoft Update Catalogban (12 db)... ---': 'mp-line head',
  '[OK] SIKERES: Intel - SoftwareComponent - 2.4.10313.8': 'mp-line ok',
  '[KIHAGYVA] Downgrade-védelem: Intel Corporation - Extension - 31.0.101.5382 - WU driver dátuma régebbi': 'mp-line mute',
  '[LETOLTES] 1/3 Intel - SoftwareComponent - 2.4.10313.8': 'mp-line step',
  '🗑 Törlés (12/58): oem57.inf': 'mp-line step',
  'Third-party driverek összegyűjtése és törlése...': 'mp-line run',
  'Ez általában nem gond: ezek a driverek maradnak, a folyamat megy tovább.': 'mp-line cont',
  '-> Realtek(R) Audio letöltése...': 'mp-line sub',
  '⏳ Várakozás a hálózatra (max. 120 mp) - a driver letöltéséhez...': 'mp-line info',
  'ⓘ Realtek(R) Audio: a csomag 212 INF-jéből 1 való erre a gépre - csak azt telepítjük.': 'mp-line info',
  '⏭ oem12.inf (iigd_ext.inf Intel Corporation v31.0.101.5382 [2024-03-01]) marad': 'mp-line mute',
  '🔁 Újraindítás 10 mp múlva...': 'mp-line warn',
  'A FOLYAMAT SIKERESEN BEFEJEZŐDÖTT!': 'mp-line banner',
  '❌ HIBA: a WU-keresés elbukott': 'mp-line bad',
};
const got7 = {}, html7 = {};
for (const [l, want] of Object.entries(sorok)) {
  api.updateProgressModal({ log: l });
  const kids = el('mp-log').children, last = kids[kids.length - 1];
  got7[l] = last.className; html7[l] = last.innerHTML;
}
check('line-kinds', got7, sorok);
check('line-html', {
  phase: html7['-1. LÉPÉS: Windows Update szüneteltetése és újraindítás...'],
  head: html7['--- KATALÓGUS-ZÁRÓKÖR: 12 eszköz keresése a Microsoft Update Catalogban (12 db)... ---'],
  tag: html7['[OK] SIKERES: Intel - SoftwareComponent - 2.4.10313.8'],
  del: html7['🗑 Törlés (12/58): oem57.inf'],
}, {
  phase: /<span class="mp-phase-n">-1\. lépés<\/span>Windows Update szüneteltetése/,
  head: /<span class="mp-txt">KATALÓGUS-ZÁRÓKÖR: .*\(12 db\)\.\.\.<\/span>/,
  tag: /<span class="mp-tag t-ok">OK<\/span>SIKERES: .*<code class="mp-code">2\.4\.10313\.8<\/code>/,
  del: /<span class="mp-ico">🗑<\/span>.*<span class="mp-num">\(12\/58\)<\/span>: <code class="mp-code">oem57\.inf<\/code>/,
});
// Behúzás: a Python szóközei behúzássá válnak, a szöveg eleji szóköz eltűnik.
api.appendLog('    ✅ oem57.inf törölve');
const lastK = el('mp-log').children[el('mp-log').children.length - 1];
check('indent', { pad: lastK.style.paddingLeft, html: lastK.innerHTML }, { pad: '30px', html: /<span class="mp-txt"><code/ });

// 8) A sáv a kört követi (2026-11-29): számláló után jövő számláló nélküli lépésnél a sáv sem
//    marad 100%-on, és lezárás után (hibánál is) nem animál tovább.
api.showProgressModal('Teszt', '');
api.updateProgressModal({ log: '🗑 Törlés (5/5): oem1.inf', current: 5, total: 5 });
const s8a = { indet: el('mp-progress').classList.contains('progress-indeterminate'), w: el('mp-progress-fill').style.width };
api.updateProgressModal({ log: '🔧 Wi-Fi driver újraépítése...' });
const s8b = { indet: el('mp-progress').classList.contains('progress-indeterminate') };
api.mpSetHead({ now: '❌ Hiba történt!', pct: 100, pctText: '❌', eta: '', step: '' });   // a task_error ága
const s8c = { indet: el('mp-progress').classList.contains('progress-indeterminate'), w: el('mp-progress-fill').style.width };
check('bar-follows-ring', { a: s8a, b: s8b, c: s8c }, {});
if (s8a.indet || s8a.w !== '100%' || !s8b.indet || s8c.indet || s8c.w !== '100%') { bad++; console.log('  ELTÉR bar', JSON.stringify({ s8a, s8b, s8c })); }

// 9) A hátralévő idő egyenletesen fogy (2026-11-29), és a monoton órából jön.
ora = 1000;
api.showProgressModal('Letöltés', '');
api.updateProgressModal({ current: 0, total: 100, log: '⬇ Letöltés...' });
const etas = [];
for (let i = 1; i <= 40; i++) {
  ora += 1000;
  // Egyenetlen tempó: 2 mp-enként 5 tétel, közte semmi - a nyers becslés ugrál.
  if (i % 2 === 0) api.updateProgressModal({ current: Math.min(100, i * 2.5), total: 100 });
  api.mpEtaTick();
  const p = api.getProg().etaShown;
  if (p != null) etas.push(Math.round(p));
}
let ugras = 0;
for (let i = 1; i < etas.length; i++) if (Math.abs(etas[i] - etas[i - 1]) > 6) ugras++;
check('eta-smooth', { n: etas.length, ugras, utolso: etas[etas.length - 1] }, {});
if (etas.length < 20 || ugras > 0 || !(etas[etas.length - 1] < 15)) { bad++; console.log('  ELTÉR eta', JSON.stringify(etas)); }
// Megakadt letöltés (2026-12-23): 20 mp új bájt nélkül kiírja; ha megindul, a figyelmeztetés eltűnik.
ora = 0; api.showProgressModal('Letöltés', '');
api.updateProgressModal({ current: 1048576, total: 9437184, unit: 'bytes', status: '⬇️ FurMark letöltése' });
ora = 25000; api.mpEtaTick();
check('dl-stall', snap(), { sub: /25 mp-e nem jön új adat/, eta: null });
api.updateProgressModal({ current: 2097152, total: 9437184, unit: 'bytes', status: '⬇️ FurMark letöltése' });
check('dl-stall-end', { sub: String(/nem jön új adat/.test(snap().sub)) }, { sub: 'false' });
// Az eltelt idő a monoton órából: a rendszeróra (Date.now) ugrása nem számít.
ora = 5000; api.showProgressModal('Óra', ''); ora = 65000;
api.onTaskComplete({ task: 'x', status: '✅ Kész' });
check('monotonic-time', { t: el('mp-time').textContent }, { t: 'Teljes idő: 1 perc 0 mp' });

console.log(bad ? ('HIBA: ' + bad) : 'MIND RENDBEN');
process.exit(bad ? 1 : 0);
