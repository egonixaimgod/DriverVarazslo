// A Driverek nézet és a fix előnézete (2026-12-23, Dell G15): a kiegészítők a fő driverek alatt,
// a saját nevükön, külön számolva. A ui.html VALÓDI függvényei futnak, DOM-csonkkal.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
function grab(name) {
  const i = js.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('nincs: ' + name);
  let d = 0;
  for (let k = js.indexOf('{', i); k < js.length; k++) {
    if (js[k] === '{') d++;
    else if (js[k] === '}' && --d === 0) return js.slice(i, k + 1);
  }
}
let fails = 0;
function eq(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g !== w) { fails++; console.log('HIBA:', name, '\n  kapott:', g, '\n  várt:  ', w); }
  else console.log('ok:', name);
}
const mk = (published, original, cls, what, extra) =>
  ({ d: { published, original, provider: 'X', class: cls, version: '1', usage: 'active' },
     i: { slot: 'board:audio', what, extra, order: 3, what_kind: extra ? 'extension' : 'device', why: 'ok' } });
const all = [
  mk('oem39.inf', 'dax3_ext_rtk.inf', 'Extension', 'Dolby kiegészítő ehhez: Realtek(R) Audio', true),
  mk('oem11.inf', 'intcaudiobus.inf', 'System', 'Intel hangbusz', false),
  mk('oem57.inf', 'dax3_swc_aposvc.inf', 'SoftwareComponent', 'DolbyAPO SWC Device', true),
  mk('oem47.inf', 'hdxsstdell.inf', 'MEDIA', 'Realtek(R) Audio', false),
];
const slot = { key: 'board:audio', section: 'parts', icon: 'H', title: 'Hang', name: 'Realtek(R) Audio' };
const machine = { slots: [slot], packages: Object.fromEntries(all.map(x => [x.d.published, x.i])) };
const els = {};
const el = id => els[id] || (els[id] = { id, children: [], innerHTML: '', textContent: '', title: '', style: {}, value: '',
  appendChild(c) { this.children.push(c); }, querySelectorAll: () => [], classList: { toggle() {} } });
const document = { getElementById: el,
  createElement: () => ({ innerHTML: '', className: '', classList: { add() {} } }) };
const names = ['drvMachineInfo', 'drvSlotOf', 'drvMachineGrouped', 'drvSortVal', 'getFilteredDriverIndices',
  'renderDriverTable', 'drvIsExtra', 'drvCountText', 'mmGroupMeta', 'usageGroupMeta', 'drvGroupHead', 'drvDriverCellHtml',
  'whatCellHtml', 'drvWhatCell', 'delVisibleIndices', 'delMachineInfo', 'renderDeletePreview', 'delGroupKeyOf'];
const src = `let drivers = [], driverMachine = null, mmSlotByKey = {}, driverUsage = {}, drvTab = 'all', driverSortKey = 'published',
    driverSortDir = 'asc', drvSlotSel = null, driverFilterText = '', printerInfs = null, selectedDrivers = new Set(),
    driverBoot = null, driversLoadError = '', delPreview = [], delMachine = null, delTab = 'all', delGroupKeys = [], delLoading = false, delBootMode = '';
  const USAGE_ORDER = {active: 0}, USAGE_META = {unknown: {icon: '', label: '', hint: ''}, active: {icon: '', label: '', hint: ''}};
  const WHAT_KIND = {};
  const esc = s => String(s), classIcon = () => '', bootNoteHtml = () => '', drvBootOf = () => null, drvPrinterTag = () => '',
    drvUsageOf = () => 'active', drvUsageCell = () => '<td></td>', usageCellHtml = () => '<td></td>', renderDriverUsageBar = () => {},
    renderMachineMap = () => {}, updateSelectAllBtn = () => {}, updateSortHeaders = () => {}, syncStickyHead = () => {},
    getDriverIndicesBeforeTab = () => drivers.map((_, i) => i), delRowForce = () => null, delRowOn = () => true,
    delSearchIndices = () => delPreview.map((_, i) => i), renderDeleteTabs = () => {}, updateDelSummary = () => {};
  ${names.map(grab).join('\n')}
  return { drvCountText, renderDriverTable, renderDeletePreview, set: (d, m) => { drivers = d; driverMachine = m; delPreview = d; delMachine = m;
             mmSlotByKey = {}; if (m) m.slots.forEach(s => { mmSlotByKey[s.key] = s; }); },
           sort: (k, dir) => { driverSortKey = k; driverSortDir = dir; } };`;
const ui = new Function('document', 'window', src)(document, {});

eq('darabszám', [ui.drvCountText(25, 19), ui.drvCountText(6, 0), ui.drvCountText(2, 2)],
   ['6 driver + 19 kiegészítő', '6 driver', '2 kiegészítő']);

const order = s => [...s.matchAll(/drv-pub">(oem\d+)/g)].map(m => m[1]);
ui.set(all.map(x => x.d), machine);
for (const [k, dir, want] of [['published', 'asc', ['oem11', 'oem47', 'oem39', 'oem57']],
                              ['published', 'desc', ['oem47', 'oem11', 'oem57', 'oem39']],
                              ['what', 'asc', ['oem11', 'oem47', 'oem39', 'oem57']]]) {
  ui.sort(k, dir);
  el('driver-tbody').children = [];
  ui.renderDriverTable();
  const rows = el('driver-tbody').children;
  eq('sorrend: ' + k + ' ' + dir, order(rows.map(r => r.innerHTML).join('')), want);
  eq('behúzás: ' + k + ' ' + dir, rows.slice(1).map(r => /\bdrv-extra\b/.test(r.className)), [false, false, true, true]);
  eq('csoport-fejléc', /dg-count">2 driver \+ 2 kiegészítő</.test(rows[0].innerHTML), true);
}
eq('jelvény', el('driver-count-badge').textContent, '2 driver + 2 kiegészítő');

ui.renderDeletePreview();
const prev = el('mc-del-tbody').innerHTML;
eq('fix-előnézet: sorrend', order(prev), ['oem47', 'oem11', 'oem39', 'oem57']);
eq('fix-előnézet: fejléc', /dg-count">2 driver \+ 2 kiegészítő · mind törlődik</.test(prev), true);
eq('fix-előnézet: behúzás', (prev.match(/\bdrv-extra\b/g) || []).length, 2);

// Térkép nélkül (elemzés közben, hibánál) nem tudjuk, melyik a kiegészítő: sima darabszám.
ui.set(all.map(x => x.d), null);
ui.sort('published', 'asc');
el('driver-tbody').children = [];
ui.renderDriverTable();
eq('térkép nélkül', el('driver-count-badge').textContent, '4 driver');

console.log(fails ? 'HIBÁK: ' + fails : 'MIND RENDBEN');
process.exit(fails ? 1 : 0);
