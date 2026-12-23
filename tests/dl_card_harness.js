// A letöltés-kártya (ui.html: onDlProgress) meghajtása DOM-csonkkal, álórával: a VALÓDI függvények futnak.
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
class El {
  constructor(id) { this.id = id || ''; this.children = []; this.style = {}; this.parentNode = null; this.textContent = ''; this._c = new Set(); }
  set className(v) { this._c = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get className() { return [...this._c].join(' '); }
  get classList() { const c = this._c; return { contains: x => c.has(x), add: x => c.add(x), remove: x => c.delete(x), toggle: (x, on) => { on ? c.add(x) : c.delete(x); } }; }
  get text() { return [this.textContent, ...this.children.map(c => c.text)].filter(Boolean).join(' '); }
  find(cls) { return this._c.has(cls) ? this : this.children.map(c => c.find(cls)).find(Boolean); }
  appendChild(c) { if (c.parentNode) c.remove(); this.children.push(c); c.parentNode = this; return c; }
  remove() { if (this.parentNode) { this.parentNode.children = this.parentNode.children.filter(x => x !== this); this.parentNode = null; } }
}
const els = { 'dl-cards': new El('dl-cards'), 'mp-dl': new El('mp-dl'), 'modal-progress': new El('modal-progress') };
const document = { getElementById: id => els[id] || null, createElement: () => new El() };
let ora = 1000, timers = [];
const performance = { now: () => ora };
const setInterval = (fn, ms) => { timers.push({ fn, ms }); return timers.length; };
const clearInterval = n => { if (timers[n - 1]) timers[n - 1].fn = null; };
const wait = ms => { ora += ms; timers.forEach(t => t.fn && t.fn()); };
const src = js.match(/const dlCards = .*;/)[0] + '\n' + js.match(/const DL_STALL_MS = .*;/)[0] + '\n'
  + js.match(/const DL_PHASE = \{[\s\S]*?\};/)[0] + '\n'
  + ['mpFmtSecs', 'dlStallText', 'dlCardCreate', 'dlCardDraw', 'onDlProgress'].map(grab).join('\n') + '\nreturn {onDlProgress};';
const { onDlProgress } = new Function('document', 'performance', 'setInterval', 'clearInterval', src)(document, performance, setInterval, clearInterval);

let bad = 0;
const ok = (c, msg) => { if (!c) { bad++; console.log('HIBA: ' + msg); } };
const MB = 1048576;
const p = o => Object.assign({ active: true, id: 1, name: 'MiniTool <b>', phase: 'download', done: 12 * MB, total: 47 * MB, percent: 25, speed: 8.4 * MB, eta: 4, idx: 0, count: 0 }, o);
const corner = els['dl-cards'], inModal = els['mp-dl'];

// 1. egy pillanat alatt kész letöltés (már megvan a gépen) nem villan fel
onDlProgress(p({ phase: 'check', done: 0, total: 0, percent: null })); wait(200); onDlProgress({ active: false, id: 1 });
wait(2000); ok(corner.children.length === 0, 'a pár tized mp-es ellenőrzés nem villanthat kártyát');

// 2. mit, mennyit, mennyivel, meddig
onDlProgress(p()); wait(1000);
ok(corner.children.length === 1, 'a kártya a sarokban van');
let t = corner.children[0].text;
ok(corner.children[0].find('dl-name').textContent === 'MiniTool <b>', 'a név szövegként megy ki: ' + t);
ok(/25%/.test(t) && /12,0 \/ 47,0 MB/.test(t) && /8,4 MB\/s/.test(t) && /4 mp/.test(t), 'mit/mennyit/mennyivel/meddig: ' + t);
ok(corner.children[0].find('progress-fill').style.width === '25%', 'a sáv szélessége');

// 3. két program egyszerre: két kártya, a zárás csak a sajátját viszi el
onDlProgress(p({ id: 2, name: 'Macrium', phase: 'wait', done: 0, total: 0, percent: null })); wait(1000);
ok(corner.children.length === 2, 'két letöltés = két kártya');
ok(/Várakozás/.test(corner.children[1].text), 'a várakozás ki van írva: ' + corner.children[1].text);
onDlProgress({ active: false, id: 2 }); ok(corner.children.length === 1, 'csak a lezárt kártya tűnik el');

// 4. megakadt: kiírja, mióta nem jön adat; ha megindul, eltűnik
wait(25000); t = corner.children[0].text;
ok(/2\d mp-e nem jön új adat/.test(t) && corner.children[0].classList.contains('stall'), 'a megakadás látszik: ' + t);
onDlProgress(p({ done: 13 * MB, percent: 27 })); t = corner.children[0].text;
ok(!/nem jön új adat/.test(t) && !corner.children[0].classList.contains('stall'), 'megindult: a figyelmeztetés eltűnik');

// 5. minden szakasznak van felirata, és nincs „undefined”/„NaN”
for (const phase of ['check', 'wait', 'connect', 'download', 'extract', 'verify']) {
  onDlProgress(p({ phase, done: 3, total: phase === 'extract' ? 9 : 0, percent: null, speed: null, eta: null }));
  t = corner.children[0].text;
  ok(t.length > 15 && !/undefined|NaN|null/.test(t), phase + ': ' + t);
}

// 6. nyitott folyamatablaknál a kártya az ablakban van
els['modal-progress'].classList.add('active'); wait(500);
ok(corner.children.length === 0 && inModal.children.length === 1, 'a folyamatablakba kerül');
onDlProgress({ active: false, id: 1 });
ok(inModal.children.length === 0 && timers.every(x => !x.fn), 'a zárás után nem marad se kártya, se időzítő');

console.log(bad ? bad + ' HIBA' : 'MIND RENDBEN');
process.exit(bad ? 1 : 0);
