// A Bolti tábla nézet VALÓDI JS-e DOM-csonkkal (2026-12-28): betöltés, elbukott lekérdezés, gépelés közbeni
// válasz, nyomtatás eredménye, beragadt sor, az előnézet százaléka.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8').replace(/\r\n/g, '\n');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
const i0 = js.indexOf('let slInfo = null;'), src = js.slice(i0, js.indexOf('\nfunction switchView', i0));
const esc = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
const un = s => s.replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&amp;/g, '&');
let bad = 0;
const ok = (c, msg) => { if (!c) { bad++; console.log('HIBA: ' + msg); } };
const tick = async () => { for (let i = 0; i < 15; i++) await null; };

const PR = [{ name: 'WEBSHOP', default: false, offline: false, stuck: 7 }, { name: 'BOLT', default: true, offline: true, stuck: 0 }];
const info = o => Object.assign({ printers: PR.map(p => ({ ...p })), printers_error: false, last_printer: 'WEBSHOP', word_installed: true,
  template_found: true, slot: '|', windows_fee_default: '15000',
  fields: [{ key: 'ram', label: 'Memória', laptop_only: false, example: '', prefill: '|GB DDR4', presets: [], unfilled: ['GB DDR4'] }] }, o);

function world() {
  const els = {}, calls = [], wait = [], toasts = [], timers = [];
  let renders = 0;
  const document = { activeElement: null };
  const mk = id => { const cls = new Set(); let h = ''; return { id, style: {}, disabled: false, value: '',
    classList: { add: c => cls.add(c), remove: c => cls.delete(c), contains: c => cls.has(c), toggle(c, on) { on ? cls.add(c) : cls.delete(c); } },
    set className(v) { cls.clear(); v.split(' ').forEach(c => cls.add(c)); }, get className() { return [...cls].join(' '); },
    set textContent(v) { h = esc(v); }, get textContent() { return un(h); },
    set innerHTML(v) {
      h = v;
      if (id === 'sl-printer') { const m = v.match(/value="([^"]*)" selected/); this.value = m ? un(m[1]) : ''; }
      if (/^sl-card-/.test(id)) {
        renders++;
        this.inputs = [...v.matchAll(/<input class="sl-input[^>]*data-sl="([^"]+)"[^>]*>/g)].map(m => {
          const e = mk(''); const val = m[0].match(/ value="([^"]*)"/); e.value = val ? un(val[1]) : ''; e.key = m[1];
          e.disabled = / disabled/.test(m[0]); e.selectionStart = 0;
          e.getAttribute = () => m[1]; e.focus = () => { document.activeElement = e; };
          e.setSelectionRange = p => { e.selectionStart = p; }; e.parentNode = { querySelector: () => null }; return e; });
        if (document.activeElement) document.activeElement = null;   // a böngésző is elveszti a fókuszt
      } }, get innerHTML() { return h; } }; };
  const el = id => els[id] || (els[id] = mk(id));
  const inputs = () => [0, 1].flatMap(i => el('sl-card-' + i).inputs || []);
  Object.assign(document, { getElementById: el, querySelectorAll: () => inputs(),
    querySelector: q => { const m = q.match(/data-sl="([^"]+)"/); return m ? inputs().find(e => e.key === m[1]) || null : null; } });
  el('sl-result').style.display = 'none';
  const api = () => new Proxy({}, { get: (_t, n) => (...a) => new Promise((res, rej) => { calls.push([n, ...a]); wait.push({ n, res, rej }); }) });
  const w = new Function('document', 'api', 'esc', 'toast', 'setTimeout', src + '\nreturn {loadShopLabelView, slSetKind, slInput, slPrint, slClearAll,'
    + ' onShopLabelResult, onShopLabelQueue: typeof onShopLabelQueue === "function" ? onShopLabelQueue : () => {},'
    + ' slClearQueue: typeof slClearQueue === "function" ? slClearQueue : () => {}, slPrinterChanged, slSalePct, slPriceNum, state: () => slState, busy: () => slBusy};')(
    document, api, esc, (m, t) => toasts.push([t, m]), f => { timers.push(f); f(); });
  const reply = async (n, v) => { const i = wait.findIndex(x => x.n === n); if (i < 0) throw new Error('nem hívta: ' + n);
    const [p] = wait.splice(i, 1); v instanceof Error ? p.rej(v) : p.res(v); await tick(); };
  const type = (key, v) => { const e = inputs().find(x => x.key === key); e.focus(); e.value = v; e.selectionStart = v.length; w.slInput(e); return e; };
  return { w, el, calls, reply, toasts, type, inputs, renders: () => renders, active: () => document.activeElement };
}
async function filled() {
  const x = world(); x.w.loadShopLabelView(); await x.reply('get_shop_label_info', info());
  [0, 1].forEach(i => { x.w.slSetKind(i, 'desktop'); x.type(i + '|name', 'Gép ' + i); x.type(i + '|v:ram', '16GB DDR4'); x.type(i + '|price', '140000'); });
  return x;
}

(async () => {
  let x = world();
  x.w.loadShopLabelView();
  await x.reply('get_shop_label_info', new Error('halott'));
  ok(/nem sikerült/.test(x.el('sl-warn').innerHTML), 'az elbukott betöltést kiírja');
  x.w.slSetKind(0, 'laptop');
  ok(!/Betöltés\.\.\./.test(x.el('sl-card-0').innerHTML), 'nem áll örökké „Betöltés...”-en');

  x = world(); x.w.loadShopLabelView();
  await x.reply('get_shop_label_info', info({ printers: [], printers_error: true }));
  ok(/lekérdezése nem sikerült/.test(x.el('sl-printer').innerHTML), 'elbukott nyomtató-lekérdezés nem „nincs nyomtató”');

  x = await filled();
  ok(x.el('sl-printer').value === 'WEBSHOP', 'a legutóbbi nyomtató van kiválasztva');
  x.w.loadShopLabelView();                         // visszalépés a nézetbe: a válasz gépelés közben jön
  const f = x.type('0|name', 'Dell La');
  const n = x.renders();
  await x.reply('get_shop_label_info', info());
  ok(x.active() === f && x.renders() === n, 'a késő válasz nem veszi el a kurzort');
  x.w.loadShopLabelView(true);
  await x.reply('get_shop_label_info', info({ printers: [], printers_error: true }));
  ok(x.el('sl-printer').value === 'WEBSHOP', 'elbukott frissítés után a régi lista és a választás marad');
  ok(!x.toasts.some(t => /frissítve/.test(t[1])), 'elbukott frissítés nem „frissítve”');
  x.w.loadShopLabelView(true);
  await x.reply('get_shop_label_info', new Error('halott'));
  ok(x.el('sl-printer').value === 'WEBSHOP' && x.inputs().length > 0, 'kivétel után is marad minden');

  x = await filled();                              // a későn érkező régi válasz nem írja felül az újat
  x.w.loadShopLabelView(true); x.w.loadShopLabelView(true);
  await x.reply('get_shop_label_info', info({ printers: [] }));
  ok(/WEBSHOP/.test(x.el('sl-printer').innerHTML), 'az elavult válasz eldobva');
  await x.reply('get_shop_label_info', info());

  x = await filled();
  x.w.slPrint(); await x.reply('print_shop_labels', { started: true });
  x.w.slClearAll();
  ok(x.toasts.some(t => /Épp nyomtatok/.test(t[1])), 'nyomtatás közben az ürítés nem néma');
  const g = x.type('1|price', '99'), r0 = x.renders();
  x.w.onShopLabelResult({ ok: true, message: 'Elküldve' });
  ok(x.active() === g && x.renders() === r0, 'az eredmény nem veszi el a kurzort');
  ok(/Elküldve/.test(x.el('sl-result').textContent) && x.el('sl-result').style.display === 'block', 'az eredmény látszik');
  x.w.onShopLabelQueue({ message: 'A tábla a sorban áll: a(z) WEBSHOP nyomtató kifogyott a papír.' });
  ok(/Elküldve[\s\S]*sorban áll/.test(x.el('sl-result').textContent), 'az elakadás az eredmény alá kerül');
  x.type('1|price', ''); x.w.slPrint(); await tick();
  ok(x.el('sl-result').style.display === 'none', 'hiányzó mezőnél a régi „✅” eltűnik');
  x.type('1|price', '140000'); x.w.slPrint();
  ok(x.el('sl-result').style.display === 'none', 'új nyomtatásnál sincs ott a régi „✅”');
  await x.reply('print_shop_labels', { started: true });
  x.type('0|name', 'Hosszú név'); const r1 = x.renders();
  x.w.onShopLabelResult({ ok: false, message: 'x', long_fields: [{ machine: 1, key: 'name', length: 10, max: 5 }] });
  ok(x.renders() > r1 && /kb\. 5/.test(x.el('sl-card-0').innerHTML), 'a hosszú sor ki van jelölve');
  ok(x.active() && x.active().key === '0|name' && x.active().selectionStart === 10, 'újrarajzolás után a kurzor a helyén');

  x = await filled();
  ok(x.el('sl-queue').style.display === 'flex' && /^7 kész/.test(x.el('sl-queue-text').textContent), 'a 7 beragadt feladat látszik');
  ok(!x.calls.some(c => c[0] === 'clear_print_queue'), 'magától nem töröl');
  x.w.slClearQueue(); x.w.slClearQueue();
  ok(x.calls.filter(c => c[0] === 'clear_print_queue').length === 1, 'dupla kattintás egy törlés');
  await x.reply('clear_print_queue', { ok: false, left: 2, message: '5 törölve, 2 nem törölhető' });
  ok(/^2 kész/.test(x.el('sl-queue-text').textContent) && x.toasts.some(t => t[0] === 'warning'), 'a bent maradt 2 látszik');
  x.el('sl-printer').value = 'BOLT'; x.w.slPrinterChanged();
  ok(x.el('sl-queue').style.display === 'none', 'másik nyomtatónál nincs sáv');

  const P = JSON.parse(process.argv[3]);           // ugyanazok a számok, mint a Pythonban
  P.pct.forEach(([o, s, want]) => { const got = x.w.slSalePct({ price: o, sale_price: s }); ok(got === want, `százalék ${o}/${s}: ${got} != ${want}`); });
  P.num.forEach(([s, want]) => { const got = x.w.slPriceNum(s); ok(got === want, `ár '${s}': ${got} != ${want}`); });
  console.log(bad ? bad + ' hiba' : 'MINDEN OK');
  process.exit(bad ? 1 : 0);
})().catch(e => { console.log('KIVÉTEL: ' + e.stack); process.exit(1); });
