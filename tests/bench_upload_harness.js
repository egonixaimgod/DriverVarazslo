// A nem teljes értékű benchmark-eredmény nem tölthető fel (2026-12-23): a ui.html VALÓDI
// onBenchmarkAutoResult / promptAndUploadBenchResult függvényei futnak DOM-csonkkal.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');

function grab(name) {            // egy top-level függvény forrása, kapcsos-zárójel számlálással
  let i = js.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('nincs: ' + name);
  if (js.slice(i - 6, i) === 'async ') i -= 6;
  let d = 0;
  for (let k = js.indexOf('{', i); k < js.length; k++) {
    if (js[k] === '{') d++;
    else if (js[k] === '}' && --d === 0) return js.slice(i, k + 1);
  }
}
const els = {};
const el = id => els[id] || (els[id] = { id, style: {}, dataset: {}, textContent: '', innerHTML: '', disabled: false,
                                         classList: { add() {}, remove() {}, toggle() {} } });
const document = { getElementById: el, body: el('body') };
const kerdes = [], hivas = [], toastok = [];
const src = `let benchSpecs = { machine_name: 'Gép' }, lastBenchResult = null;
  const esc = s => String(s);
  const restoreBenchRunBtn = () => {};
  ${['onBenchmarkAutoResult', 'promptAndUploadBenchResult', 'onBenchmarkUploadResult'].map(grab).join('\n')}
  return { onBenchmarkAutoResult, promptAndUploadBenchResult, onBenchmarkUploadResult };`;
const ui = new Function('document', 'showNamePrompt', 'toast', 'api', src)(
  document, async (...a) => { kerdes.push(a); return 'Teszt gép'; }, (m, t) => toastok.push(t),
  () => ({ upload_benchmark_result: async (...a) => { hivas.push(a); } }));

let fails = 0;
function eq(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g !== w) { fails++; console.log('HIBA:', name, '\n  kapott:', g, '\n  várt:  ', w); }
  else console.log('ok:', name);
}
const tick = () => new Promise(r => setTimeout(r, 0));
const alap = { ok: true, cinebench: 4158, furmark: 74.2, warnings: [], upload_blocked: false };

(async () => {
  // 1) Tiltott eredmény: nincs név-kérdés, a gomb halott, az ok kint van.
  ui.onBenchmarkAutoResult({ ...alap, warnings: ['Nagyobb felbontás kell: …'], upload_blocked: true });
  await tick();
  eq('nem kér nevet, nem tölt fel', [kerdes.length, hivas.length], [0, 0]);
  eq('a gomb letiltva', el('btn-bench-upload').disabled, true);
  eq('az ok a képernyőn', [el('bench-warn').style.display, el('bench-warn').innerHTML.includes('Nagyobb felbontás kell'),
                          el('bench-warn').innerHTML.includes('nem tölthető fel')], ['block', true, true]);
  eq('a „már csak a gép nevét” sor eltűnt', el('bench-upload-hint').style.display, 'none');
  await ui.promptAndUploadBenchResult();
  eq('közvetlen hívásra sem', [kerdes.length, hivas.length, toastok.includes('error')], [0, 0, true]);
  ui.onBenchmarkUploadResult({ ok: false });
  eq('egy elutasított feltöltés sem éleszti fel a gombot', el('btn-bench-upload').disabled, true);

  // 2) Utána jó mérés: minden visszaáll, a program a saját számát küldi, a felület csak a nevet adja.
  ui.onBenchmarkAutoResult({ ...alap });
  await tick(); await tick();
  eq('kér nevet, és csak azt küldi', [kerdes.length, hivas], [1, [['Teszt gép']]]);
  eq('nincs figyelmeztetés, a sor látszik', [el('bench-warn').style.display, el('bench-upload-hint').style.display], ['none', '']);
  ui.onBenchmarkUploadResult({ ok: false });
  eq('hálózati hiba után újra nyomható', el('btn-bench-upload').disabled, false);

  // 3) Csak figyelmeztetés (lehúzott teljesítménykorlát): feltölthető.
  ui.onBenchmarkAutoResult({ ...alap, warnings: ['119 W a gyári 170 W helyett'] });
  await tick(); await tick();
  eq('figyelmeztetéssel mehet', [kerdes.length, hivas.length, el('bench-warn').innerHTML.includes('nem tölthető fel')], [2, 2, false]);

  console.log(fails ? 'HIBÁK: ' + fails : 'MIND RENDBEN');
  process.exit(fails ? 1 : 0);
})();
