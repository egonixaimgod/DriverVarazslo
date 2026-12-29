// A Kezdőlap (riport) és a Szervizprogramok könyvtára VALÓDI JS-e DOM-csonkkal (2026-12-29): a legutóbbi riport
// sora, a gombok állapota, az indítás visszajelzése, a kártyák állapotsora, a törlés pontos kérdése.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8').replace(/\r\n/g, '\n');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
const cut = (a, b) => { const i = js.indexOf(a); if (i < 0) throw new Error('nincs: ' + a); return js.slice(i, js.indexOf(b, i)); };
const src = cut('let reportDefaultsPromise = null;', '/* Office-ikonok az asztalra') + cut('const SERVICE_TOOLS = [', '// A programok SAJÁT ikonjai')
  + 'const TOOL_ICON_IMG = {};\n' + cut('function renderToolGrid() {', '// A megjegyzett Drive-jelszó állapota')
  + cut('async function refreshServiceTools() {', '/* ===== LETÖLTÉS-KÁRTYÁK');
let bad = 0;
const ok = (c, msg) => { if (!c) { bad++; console.log('HIBA: ' + msg); } };
const tick = async () => { for (let i = 0; i < 20; i++) await null; };
const part = (a, b) => html.slice(html.indexOf(a), html.indexOf(b, html.indexOf(a)));
const home = part('id="view-home"', '<!-- VIEW'), lib = part('id="view-toollib"', '<!-- VIEW: Benchmark');

function world(answer, confirm = true, choice = null) {
  const els = {}, calls = [], asked = [], toasts = [];
  let grid = '';
  const mk = id => { let h = ''; const cls = new Set(); return { id, style: {}, disabled: id.startsWith('btn-report-'), checked: false, title: '',
    classList: { toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)), contains: c => cls.has(c) },
    get innerHTML() { return h; }, set innerHTML(v) { h = String(v); if (id === 'tool-grid') grid = h; },
    get textContent() { return h.replace(/<[^>]*>/g, ''); }, set textContent(v) { h = String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;'); } }; };
  // Csak a két nézetben (vagy a kirajzolt kártyákon) létező azonosító adható vissza: egy elírt id itt is null.
  const el = id => els[id] || ((home + lib + grid).includes(`id="${id}"`) ? (els[id] = mk(id)) : null);
  const api = () => new Proxy({}, { get: (_t, n) => async (...a) => { calls.push([n, ...a]); const r = answer && answer[n];
    const v = typeof r === 'function' ? await r(...a) : r; if (v instanceof Error) throw v; return v; } });
  const w = new Function('document', 'window', 'api', 'toast', 'showConfirm', 'showConfirm3', 'showPromptTextarea', 'askToollibPassword', 'refreshToollibPassword', 'esc', 'console',
    src + '\nreturn {generateSystemReport, loadLastReport, openLastReport, printLastReport, renderToolGrid, toolPickChanged, refreshServiceTools,'
    + ' onToolStarting, installServiceTools, uninstallServiceTools, SERVICE_TOOLS};')(
    { getElementById: el }, { pywebview: {} }, api, m => toasts.push(m), async (t, m) => { asked.push(t + '\n' + m); return confirm; },
    async () => choice, async () => (answer && 'note' in answer ? answer.note : 'megjegyzés'), async () => '', () => {},
    s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;'), { log() {}, error() {} });
  const named = n => calls.filter(c => c[0] === n);
  return { w, el, calls, asked, toasts, named };
}
const LAST = { path: 'C:\\r.html', when: '2026-12-28 16:42', model: 'LENOVO <T14>' };

(async () => {
  // legutóbbi riport: van / nincs / nem olvasható
  let x = world({ get_last_report: LAST }); await x.w.loadLastReport();
  ok(/LENOVO &lt;T14>/.test(x.el('report-last').innerHTML) && /2026-12-28 16:42/.test(x.el('report-last').textContent), 'a gép és az idő: ' + x.el('report-last').innerHTML);
  ok(!x.el('btn-report-open').disabled && !x.el('btn-report-print').disabled, 'van riport: a gombok élnek');
  x.w.openLastReport(); await x.w.printLastReport();
  ok(x.named('open_file')[0][1] === LAST.path && x.named('print_via_store_printer')[0][1] === true, 'megnyitás, nyomtatás a lemezről');
  ok(/LENOVO/.test(x.asked[0]) && /16:42/.test(x.asked[0]), 'a kérdés megmondja, melyik gépé: ' + x.asked);
  x = world({ get_last_report: LAST }, false); await x.w.loadLastReport(); await x.w.printLastReport();
  ok(!x.named('print_via_store_printer').length, 'a Mégse nem nyomtat');
  for (const r of [null, new Error('halott')]) {
    x = world({ get_last_report: r }); await x.w.loadLastReport();
    ok(x.el('btn-report-open').disabled && x.el('btn-report-print').disabled && !/Betöltés/.test(x.el('report-last').textContent), 'riport nélkül: ' + x.el('report-last').textContent);
  }

  // új riport: a gomb azonnal jelez, dupla kattintás egy riport, a végén friss a sor
  let go; x = world({ get_report_defaults: () => new Promise(r => { go = r; }), generate_system_report: { success: true, path: 'P' }, get_last_report: LAST }, true, true);
  const p = x.w.generateSystemReport(); x.w.generateSystemReport();
  ok(x.el('btn-report').disabled && /⏳/.test(x.el('btn-report').textContent), 'a gomb a lemez felismerése alatt is jelez');
  go({ system_disk_usb: true, model: 'T7' }); await p; await tick();
  ok(x.named('generate_system_report').length === 1 && x.named('generate_system_report')[0][2] === true, 'egy riport, a teszt-SSD kihagyva: ' + x.named('generate_system_report'));
  ok(x.named('open_file').length === 1 && x.named('get_last_report').length === 1, 'megnyitás + a legutóbbi sor frissítve');
  ok(!x.el('btn-report').disabled && /Riport készítése/.test(x.el('btn-report').textContent), 'a gomb visszaállt');
  x = world({ generate_system_report: { success: false, cancelled: true } }, true, true); await x.w.generateSystemReport();
  ok(!x.named('open_file').length && !x.toasts.length && !x.el('btn-report').disabled, 'megszakítás után nincs megnyitás és hibaüzenet');
  x = world({ note: null }); await x.w.generateSystemReport();
  ok(!x.named('generate_system_report').length && !x.el('btn-report').disabled, 'Mégse a megjegyzésnél');

  // könyvtár: minden program egy kártyán, az állapotsor a valóságot mondja
  const st = { cpuz: { installed: true, path: 'C:\\PF\\CPU-Z', cached: false, mb: 2.9 }, furmark: { installed: true, path: 'C:\\PF\\FurMark', mb: 17.4 },
    hwinfo: { cached: true, mb: 20.9 }, gpuz: { cached: false, mb: 12.8 }, tm5: { cached: false, mb: 0.1 } };
  x = world({ get_service_tools_status: st, describe_tool_removal: ks => ({ count: ks.includes('cpuz') ? 1 : 0, text: 'PONTOS: C:\\PF\\CPU-Z' }) });
  x.w.renderToolGrid();
  const grid = x.el('tool-grid').innerHTML;
  for (const t of x.w.SERVICE_TOOLS) ok(grid.split(`id="tool-card-${t.key}"`).length === 2, t.key + ' kártyája');
  ok((grid.match(/bk-sec-head/g) || []).length === 5 && !/undefined/.test(grid), 'öt szakasz');
  await x.w.refreshServiceTools();
  const s = k => x.el('tool-state-' + k).textContent;
  ok(s('cpuz') === '✓ Telepítve' && s('hwinfo') === 'Letöltve, azonnal indul' && /~13 MB/.test(s('gpuz')) && /1 MB alatt/.test(s('tm5')) && s('occt') === 'Első indításkor letöltődik', 'állapotok: ' + ['cpuz', 'hwinfo', 'gpuz', 'tm5', 'occt'].map(s));
  ok(/telepített mappából/.test(x.el('tool-start-cpuz').title) && /letöltött csomagból/.test(x.el('tool-start-furmark').title), 'a FurMark telepítve is a csomagból indul');
  ok(/2 telepítve/.test(x.el('svc-badge').textContent), 'jelvény: ' + x.el('svc-badge').textContent);

  // indítás: a gomb foglalt, amíg a program el nem indul; egy közbeni frissítés nem oldja fel
  x.w.onToolStarting({ key: 'gpuz', busy: true }); await x.w.refreshServiceTools();
  ok(x.el('tool-start-gpuz').disabled && /Indul/.test(x.el('tool-start-gpuz').textContent), 'indulás közben');
  x.w.onToolStarting({ key: 'gpuz', busy: false }); await tick();
  ok(!x.el('tool-start-gpuz').disabled && /Indítás/.test(x.el('tool-start-gpuz').textContent), 'elindult');
  x.w.onToolStarting({ key: 'nincs_ilyen', busy: true });

  // törlés: a backend pontos listája a kérdésben; ha semmi nincs telepítve, nincs kérdés
  x.el('ti-gpuz').checked = true; x.w.toolPickChanged(); await x.w.uninstallServiceTools();
  ok(!x.asked.length && !x.named('uninstall_service_tools').length && /egyik sincs telepítve/.test(x.toasts.join()), 'nincs mit törölni: ' + x.toasts);
  x.el('ti-cpuz').checked = true; x.w.toolPickChanged(); await x.w.uninstallServiceTools();
  ok(/PONTOS: C:\\PF\\CPU-Z/.test(x.asked[0]) && x.named('uninstall_service_tools')[0][1].join() === 'cpuz,gpuz', 'törlés: ' + x.asked);
  await x.w.installServiceTools();
  ok(x.named('install_service_tools')[0][1].join() === 'cpuz,gpuz', 'telepítés');

  // a kezdőlap: négy színes nagykártya (explicit user decision, a régi kinézet), a gombok a kártyák jobb oszlopában,
  // a legutóbbi riport a riport kártyájában; a csempék létező nézetekre mutatnak, mindegyik oldal egyszer
  const cards = home.split('<div class="view-hero').slice(1);
  ok(cards.length === 4 && !/bk-sec/.test(home), 'négy nagykártya: ' + cards.length);
  ok(cards.map(c => (c.match(/data-emoji="([^"]+)"/) || [])[1]).join(' ') === '🧙‍♂️ 🚀 📊 📥', 'a kártyák sorrendje és vízjele');
  ok(/onclick="startAutoFix\(\)"/.test(cards[1]) && /switchView\('autofix'\)/.test(cards[1]) && ['btn-report', 'report-skip-sysdisk', 'report-sysdisk-hint', 'report-last', 'btn-report-open', 'btn-report-print'].every(i => cards[2].includes(`id="${i}"`))
    && ['logs-period', 'logs-password', 'btn-logs-dl', 'logs-dest'].every(i => cards[3].includes(`id="${i}"`)), 'minden gomb és mező a saját kártyájában');
  const tiles = [...cards[0].matchAll(/class="home-tile" onclick="switchView\('(\w+)'\)"/g)].map(m => m[1]);
  ok(tiles.length === 10 && new Set(tiles).size === 10, 'csempék: ' + tiles);
  for (const m of home.matchAll(/switchView\('(\w+)'\)/g)) ok(html.includes(`id="view-${m[1]}"`), 'nincs ilyen nézet: ' + m[1]);
  console.log(bad ? bad + ' HIBA' : 'MINDEN OK');
})().catch(e => { console.log('HIBA: ' + e.stack); });
