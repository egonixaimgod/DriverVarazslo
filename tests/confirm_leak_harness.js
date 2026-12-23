// A közös megerősítő ablak (modal-confirm) nem örökölhet sort a fix dialógusától (2026-12-22,
// terep: egy Lenovón a „Napló törlése” kérdésben ott volt a fix Wi-Fi-s sora). A ui.html
// VALÓDI függvényei futnak DOM-csonkkal; a Python-válaszokat a teszt késlelteti.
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
// Minden kezdetben rejtett elem az ablakon belül: a listát a HTML adja, nem a teszt.
const a = html.indexOf('id="modal-confirm"');
const box = html.slice(a, html.indexOf('id="mc-yes"', a));
const HIDDEN = [...box.matchAll(/<[a-z]+[^>]*\bid="(mc-[a-z-]+)"[^>]*>/g)]
  .filter(m => /display:none/.test(m[0])).map(m => m[1]);

const rows = js.match(/const MC_OPTIONAL_ROWS = \[[\s\S]*?\];/);
function world() {
  const els = {};
  const el = id => els[id] || (els[id] = {
    id, style: { display: HIDDEN.includes(id) ? 'none' : '' }, checked: false, value: '',
    textContent: '', disabled: false, focus() {}, classList: { add() {}, remove() {} } });
  const wait = {};
  const later = n => () => new Promise(r => { (wait[n] = wait[n] || []).push(r); });
  const api = () => ({ js_log() {}, get_autofix_delete_preview: later('preview'),
    get_autofix_net_state: later('net'), get_autofix_logon_state: later('logon') });
  const names = ['mcResetLayout', 'showConfirm', 'showConfirm3', 'showPasswordPrompt', 'showPromptTextarea',
    'showNamePrompt', 'showAutoFixConfirm', 'resolveConfirm', 'delSetLoading', 'mcFixReady', 'mcSyncYes', 'mcYesClick'];
  const src = `let confirmResolver = null, delLoading = false, delPreview = [], delUnchecked = new Set(),
    delBootDetected = true, delBootMode = null, delWifiAdapter = '', delTab = 'all', delMachine = null,
    delPreviewSeq = 0, driverMachine = null, drivers = [], mcFixActive = false, mcArmed = false, mcNetPending = false;
    const renderDeletePreview = () => {}, syncCatalogMode = () => {}, drvUsageEntry = () => null,
          delKeepPackages = () => [], setTimeout = f => f();
    ${rows ? rows[0] : ""}
    ${names.map(grab).join('\n')}
    return { ${names.join(', ')} };`;
  const ui = new Function('document', 'api', src)({ getElementById: el }, api);
  const tick = async () => { for (let i = 0; i < 5; i++) await null; };
  return { ui, el, tick,
    answer: async (n, v) => { (wait[n] || []).splice(0).forEach(r => r(v)); await tick(); },
    shown: () => HIDDEN.filter(id => el(id).style.display !== 'none') };
}
let fails = 0;
function eq(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g !== w) { fails++; console.log('HIBA:', name, '\n  kapott:', g, '\n  várt:  ', w); }
  else console.log('ok:', name);
}
const PREVIEW = { drivers: [], boot_detected: true };
const LOGON = { text: 'A gép jelszót kér.' };
async function late(w, net) {
  await w.answer('preview', PREVIEW);
  await w.answer('net', net || { suggest: true, ssid: 'Bolt' });
  await w.answer('logon', LOGON);
}

(async () => {
  eq('a HTML-ből kiolvasott rejtett sorok közt ott a Wi-Fi és a jelszó-doboz',
    ['mc-wifi-mode-row', 'mc-rebuild-wifi-row', 'mc-rebuild-wifi-info', 'mc-logon-warn'].every(i => HIDDEN.includes(i)), true);

  // 1) A terepi eset: Mégse az elemzés alatt, a válaszok utána futnak be, majd „Napló törlése”.
  for (const net of [{ suggest: true, ssid: 'Bolt' }, { wired: true }, {}]) {
    const w = world();
    w.ui.showAutoFixConfirm('Fix', 'x'); await w.tick();
    w.ui.resolveConfirm(null);
    await late(w, net);
    w.ui.showConfirm('Napló törlése', 'Töröljem?');
    eq('Mégse az elemzés alatt, késő válasz ' + JSON.stringify(net), w.shown(), []);
  }
  // 2) A következő kérdés már nyitva van, amikor a válaszok befutnak.
  {
    const w = world();
    w.ui.showAutoFixConfirm('Fix', 'x'); await w.tick();
    w.ui.resolveConfirm(null);
    w.ui.showConfirm('Napló törlése', 'Töröljem?');
    await late(w);
    eq('nyitott kérdés alatt befutó válasz', w.shown(), []);
  }
  // 3) Igen után késik a bejelentkezés-vizsgálat.
  {
    const w = world();
    const p = w.ui.showAutoFixConfirm('Fix', 'x');
    await w.answer('preview', PREVIEW); await w.answer('net', { suggest: true });
    w.ui.mcYesClick();
    const r = await p;
    await w.answer('logon', LOGON);
    w.ui.showConfirm('Más', '?');
    eq('Igen után késő bejelentkezés-válasz', [r.ok, r.wifiMode, w.shown()], [true, true, []]);
  }
  // 4) Egy másik kérdés a NYITOTT fix-dialógus fölé jön: egyik fajta sem örököl sort.
  const others = {
    showConfirm: [], showConfirm3: [], showPasswordPrompt: ['mc-pw-row'],
    showPromptTextarea: ['mc-note-row'], showNamePrompt: ['mc-note-row'] };
  for (const [fn, own] of Object.entries(others)) {
    const w = world();
    w.ui.showAutoFixConfirm('Fix', 'x'); await w.tick();
    w.ui[fn]('Másik', '?', 'A', 'B', 'C');
    await late(w);
    eq('nyitott fix fölött: ' + fn, w.shown().filter(i => i !== 'mc-no'), own);
  }
  // 5) A fix dialógusa újranyitva továbbra is teljes, és a régi megnyitás válasza nem hat rá.
  {
    const w = world();
    w.ui.showAutoFixConfirm('Fix', 'x'); await w.tick();
    w.ui.resolveConfirm(null);
    await late(w);
    const p = w.ui.showAutoFixConfirm('Fix', 'x'); await w.tick();
    eq('újranyitva: a Wi-Fi pipa még nem dőlt el', w.el('mc-wifi-mode').checked, false);
    await late(w);
    const s = w.shown();
    eq('újranyitva: minden sora megvan', ['mc-wifi-mode-row', 'mc-rebuild-wifi-row', 'mc-logon-warn', 'mc-use-catalog-row',
      'mc-skip-printers-row', 'mc-keep-software-row', 'mc-wu-pause-row', 'mc-del-panel'].filter(i => !s.includes(i)), []);
    eq('újranyitva: a kapcsolók élnek', ['mc-wifi-mode', 'mc-rebuild-wifi', 'mc-use-catalog'].filter(i => w.el(i).disabled), []);
    w.ui.mcYesClick();
    const r = await p;
    eq('újranyitva: indul', [r.ok, r.wifiMode, r.rebuildWifi], [true, true, true]);
  }
  // 6) Visszafelé: a RAM TEST harmadik gombja („Éjszakás”) nem maradhat ott a fix dialógusában
  //    (ott rányomva `ok='alt'`, vagyis elindította volna a fixet).
  {
    const w = world();
    w.ui.showConfirm3('RAM TEST', '?', 'Gyors', 'Normál', 'Mégse');
    w.el('mc-alt').style.display = '';
    w.ui.resolveConfirm(null);
    w.ui.showAutoFixConfirm('Fix', 'x'); await w.tick();
    eq('RAM TEST után a fixben nincs harmadik gomb', w.shown().filter(i => i === 'mc-alt' || i === 'mc-no'), []);
  }
  // 7) Minden kezdetben rejtett elemet alaphelyzetbe állít valaki (új sor se maradhasson ki).
  {
    const w = world();
    HIDDEN.forEach(id => { w.el(id).style.display = 'flex'; });
    w.ui.showConfirm('Más', '?');
    eq('minden rejtett elem eltűnik', w.shown().filter(i => i !== 'mc-del-tabs'), []);   // a tabs a mc-del-panel gyereke
  }
  console.log(fails ? 'HIBÁK: ' + fails : 'MIND RENDBEN');
  process.exit(fails ? 1 : 0);
})();
