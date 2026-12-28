// A Mentés és Visszaállítás nézet VALÓDI JS-e DOM-csonkkal (2026-12-28): sorrend (hova, melyikből,
// mit), későn jövő válaszok, a „csak ami hiányzik”, és hogy a Python milyen argumentumokat kap.
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
const from = js.indexOf('/* ========== MENTÉS ÉS VISSZAÁLLÍTÁS');
const src = js.slice(from, js.indexOf('async function createRestorePoint()', from));
const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');

let bad = 0;
const ok = (c, msg) => { if (!c) { bad++; console.log('HIBA: ' + msg); } };
const tick = async () => { for (let i = 0; i < 12; i++) await null; };

function world(winpe) {
  const els = {}, calls = [], wait = {}, toasts = [];
  const el = id => els[id] || (els[id] = {
    id, style: {}, hidden: false, disabled: false, checked: id === 'bk-win', title: '', className: '', _h: '', _attr: {}, cbs: [],
    classList: { toggle() {} }, setAttribute(k, v) { this._attr[k] = v; },
    set innerHTML(v) {
      this._h = String(v);
      this.cbs = [...this._h.matchAll(/class="bk-pk" data-i="(\d+)" checked/g)].map(m => ({ dataset: { i: m[1] }, checked: true }));
    },
    get innerHTML() { return this._h; },
    set textContent(v) { this._h = esc(v); this.cbs = []; }, get textContent() { return this._h; } });
  const document = {
    getElementById: el,
    querySelectorAll: q => q === '#bk-pkgs .bk-pk' ? el('bk-pkgs').cbs : [],
    querySelector: q => { const m = q.match(/^#bk-pkgs \.bk-pk\[data-i="(\d+)"\]$/); return m ? el('bk-pkgs').cbs.find(c => c.dataset.i === m[1]) : null; } };
  const api = () => new Proxy({}, { get: (_t, n) => n === 'js_log' ? () => {} : (...a) => new Promise((res, rej) => {
    calls.push([n, ...a]); (wait[n] = wait[n] || []).push({ a, res, rej }); }) });
  let answer = true, lastConfirm = '';
  const w = new Function('document', 'api', 'toast', 'esc', 'isWinPE', 'renderSysPick', 'sysPickOther', 'showConfirm',
    src + '\nreturn {loadBackupView, bkSetTarget, bkPickOfflineTarget, bkPickBackup, bkPickAuto, bkPickFound, bkCheckMissing,'
    + ' bkCheckAll, bkToggleRow, bkStartRestore, bkStartBackup, bkSelectMode, bkSrcPick};')(
    document, api, (m, t) => toasts.push([t, m]), esc, () => winpe, () => {}, async () => ({ root: 'E:\\', label: 'x' }),
    async (t, m) => { lastConfirm = m; return answer; });
  const reply = async (n, v, i) => { const p = wait[n].splice(i || 0, 1)[0]; if (v instanceof Error) p.rej(v); else p.res(v); await tick(); return p.a; };
  return { w, el, calls, wait, reply, toasts, confirmText: () => lastConfirm, setAnswer: v => { answer = v; } };
}
const pkg = (n, extra) => Object.assign({ dir: 'P:\\m\\' + n, rel: n, inf: n + '.inf', name: '', provider: '', cls: '', version: '', date: '' }, extra);
const backup = o => Object.assign({ ok: true, path: 'P:\\m', kind: 'Teljes mentés', created: '2026-12-28', warning: '', win_label: '',
  packages: [pkg('a'), pkg('b'), pkg('c')], windows: null, choices: [] }, o);

(async () => {
  // 1. nem induló Windows: a cél kiválasztása hozza az OTTANI automatikus mentéseket
  let x = world(false);
  x.w.loadBackupView(); await tick();
  ok(x.calls.some(c => c[0] === 'list_auto_backups' && c[1] === null), 'alapból ennek a gépnek a mentései');
  x.w.bkSetTarget('offline'); await tick();
  ok(/„A” lépésben/.test(x.el('bk-auto').innerHTML), 'cél nélkül azt kéri, hogy válassz meghajtót');
  ok(x.el('bk-boot').checked === false && x.el('bk-boot-host').hidden === false, 'élő Windowsból a BCD-javítás alapból ki, a figyelmeztetés látszik');
  x.w.bkPickOfflineTarget(); await tick();
  await x.reply('check_restore_target', { ok: true, root: 'D:\\', label: 'Windows 10' });
  ok(x.wait.list_auto_backups.some(p => p.a[0] === 'D:\\'), 'a cél lemezének automatikus mentései');
  // a RÉGI (ennek a gépnek szóló) válasz később jön meg, mint a váltás: nem írhatja felül
  await x.reply('list_auto_backups', [{ path: 'C:\\x', kind: 'Kézi törlés előtt', created: 'C-GEP', count: 1 }], 0);
  ok(!/C-GEP/.test(x.el('bk-auto').innerHTML), 'egy elavult válasz nem kerül a képernyőre');
  await x.reply('list_auto_backups', [{ path: 'D:\\y', kind: 'Kézi törlés előtt', created: 'D-GEP', count: 4, warning: 'HIÁNYOS MENTÉS' }]);
  ok(/D-GEP/.test(x.el('bk-auto').innerHTML) && /hiányos/.test(x.el('bk-auto').innerHTML), 'a cél mentése látszik, hiányosként jelölve');

  // 2. a kiválasztott mentés összevetése a céllal, „csak ami hiányzik”
  ok(x.el('btn-bk-restore').disabled === true, 'mentés nélkül nem indítható');
  x.w.bkPickAuto(0); await tick();
  await x.reply('inspect_backup_folder', backup({ path: 'D:\\y', warning: 'HIÁNYOS MENTÉS: b' }));
  let a = await x.reply('compare_backup', { present: { 'P:\\m\\a': true, 'P:\\m\\b': false, 'P:\\m\\c': true }, version_warning: 'más Windows <b>' });
  ok(a[0] === 'D:\\y' && a[1] === 'D:\\', 'a célhoz hasonlít: ' + a);
  ok(/fent van/.test(x.el('bk-st-0').textContent) && x.el('bk-st-1').textContent === 'hiányzik', 'soronként látszik, mi hiányzik');
  ok(!x.el('bk-warn').hidden && /HIÁNYOS/.test(x.el('bk-warn').innerHTML) && /&lt;b>/.test(x.el('bk-warn').innerHTML), 'a figyelmeztetések, szövegként');
  ok(x.el('bk-only-missing').hidden === false && /\(1\)/.test(x.el('bk-only-missing').textContent), 'a gomb a darabszámmal');
  x.w.bkCheckMissing(); await tick();
  ok(/1 \/ 3/.test(x.el('bk-pkg-n').textContent), 'egy van kijelölve: ' + x.el('bk-pkg-n').textContent);
  x.w.bkStartRestore(); await tick();
  let c = x.calls.find(q => q[0] === 'restore_drivers');
  ok(c && JSON.stringify(c.slice(1)) === JSON.stringify(['D:\\y', 'D:\\', ['P:\\m\\b'], false, false]), 'a kimenő hívás: ' + JSON.stringify(c));
  ok(/D:\\/.test(x.confirmText()) && /nem induló/.test(x.confirmText()), 'a megerősítő a célt is kiírja');

  // 3. minden kijelölve = null (egy parancs), Mégse = nincs hívás
  x = world(false); x.w.loadBackupView(); await tick();
  x.w.bkPickBackup('P:\\m'); await tick();
  await x.reply('inspect_backup_folder', backup({ windows: { count: 9 } }));
  await x.reply('compare_backup', null);
  ok(x.el('bk-st-0').textContent === '—' && x.el('bk-only-missing').hidden, 'ha nem olvasható, nem állít semmit');
  x.setAnswer(false); x.w.bkStartRestore(); await tick();
  ok(!x.calls.some(q => q[0] === 'restore_drivers'), 'Mégse után nem indul');
  x.setAnswer(true); x.w.bkStartRestore(); await tick();
  c = x.calls.find(q => q[0] === 'restore_drivers');
  ok(JSON.stringify(c.slice(1)) === JSON.stringify(['P:\\m', null, null, true, false]), 'erre a gépre, mind: ' + JSON.stringify(c));
  // más Windowsról készült: a Windows-rész alapból ki, de a kézi visszakapcsolást egy frissítés nem veszi el
  x.w.bkPickBackup('P:\\m'); await tick();
  await x.reply('inspect_backup_folder', backup({ windows: { count: 9 } }));
  await x.reply('compare_backup', { present: null, version_warning: 'más Windows' });
  ok(x.el('bk-win').checked === false && !/Windows hiányzó/.test(x.el('bk-restore-sum').innerHTML), 'eltérő verziónál alapból ki');
  x.el('bk-win').checked = true; x.w.loadBackupView(); await tick();
  await x.reply('compare_backup', { present: null, version_warning: 'más Windows' });
  ok(x.el('bk-win').checked === true, 'a kézi döntés megmarad');
  x.w.bkCheckAll(false); x.el('bk-win').checked = false; x.w.bkToggleRow({ target: { tagName: 'TD' } }, 1); await tick();
  ok(x.el('btn-bk-restore').disabled === false, 'a sorra kattintás is kijelöl');
  x.w.bkToggleRow({ target: { tagName: 'TD' } }, 1);
  ok(x.el('btn-bk-restore').disabled === true && /\(C\)/.test(x.el('bk-restore-sum').textContent), 'semmi sincs kijelölve: kimondja');

  // 4. két gyors kattintás: a később kiválasztott nyer, akkor is, ha az előbbi válasza jön meg utoljára
  x = world(false); x.w.bkPickBackup('elso'); x.w.bkPickBackup('masodik'); await tick();
  await x.reply('inspect_backup_folder', backup({ path: 'masodik', kind: 'MASODIK' }), 1);
  await x.reply('inspect_backup_folder', backup({ path: 'elso', kind: 'ELSO' }), 0);
  ok(/MASODIK/.test(x.el('bk-content-t').innerHTML), 'a később választott mentés marad: ' + x.el('bk-content-t').innerHTML);

  // 5. több mentés egy mappában: választó, nem hibaüzenet
  x = world(false); x.w.bkPickBackup(); await tick();
  await x.reply('inspect_backup_folder', { ok: false, error: '2 külön mentés', path: 'P:\\', packages: [],
    choices: [{ path: 'P:\\1', kind: 'A', created: '1', count: 1 }, { path: 'P:\\2', kind: 'B', created: '2', count: 2 }] });
  ok(!x.el('bk-found').hidden && /bkPickFound\(1\)/.test(x.el('bk-found').innerHTML) && !x.toasts.length, 'a választó megjelenik');
  x.w.bkPickFound(1); await tick();
  ok((await x.reply('inspect_backup_folder', backup({ path: 'P:\\2' })))[0] === 'P:\\2', 'a kiválasztott nyílik meg');
  ok(!x.el('bk-found').hidden, 'a lista megmarad, hogy másikra lehessen váltani');

  // 6. nem olvasható lista ≠ nincs mentés
  x = world(false); x.w.loadBackupView(); await tick();
  await x.reply('list_auto_backups', null);
  ok(/nem olvasható/.test(x.el('bk-auto').innerHTML), 'a hiba nem „még nincs mentés”');
  await x.reply('get_backup_overview', { sizes: { thirdparty: { count: 0, mb: 0 }, windows: { count: 600, mb: 380 } } });
  ok(/nincs third-party/.test(x.el('bk-meta-thirdparty').textContent), 'nulla csomag kimondva');

  // 7. WinPE: csak másik Windows, BCD-javítás alapból be
  x = world(true); x.w.loadBackupView(); await tick();
  ok(x.el('btn-bk-backup').disabled && x.el('btn-bk-rp').disabled && x.el('bk-t-live').disabled, 'WinPE alatt a futó rendszer nem választható');
  ok(x.el('bk-boot').checked === true && x.el('bk-boot-host').hidden === true, 'WinPE alatt a BCD-javítás alapból be');
  ok(!x.calls.some(q => q[0] === 'list_auto_backups'), 'a WinPE saját mentéseit nem keresi');
  x.w.bkSrcPick(true); await tick();
  ok(x.calls.some(q => q[0] === 'get_backup_overview' && q[1] === 'E:\\'), 'a kiválasztott lemez méretei');
  x.w.bkSelectMode('all'); x.w.bkStartBackup(); await tick();
  ok(JSON.stringify(x.calls.find(q => q[0] === 'backup_drivers').slice(1)) === JSON.stringify(['all', null, 'E:\\']), 'a mentés a kiválasztott lemezről megy');

  console.log(bad ? bad + ' hiba' : 'OK');
  process.exit(bad ? 1 : 0);
})().catch(e => { console.log('HIBA: ' + e.stack); process.exit(1); });
