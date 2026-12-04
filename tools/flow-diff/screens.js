#!/usr/bin/env node
/* screens.js: before / after pictures of changed screens, drawn the way users see them.
 *
 * A screen in a flow file is a tree of components. This turns it into the same <descope-*> HTML
 * Descope serves (with @descope/flow-components), draws it in headless Chrome with
 * @descope/web-components-ui and the target project's theme, and compares the two renders:
 *   - if the screen looks the same before and after, no picture is written
 *   - only components that look different are boxed (orange), plus added (green) and removed (red)
 *
 * usage: node screens.js <oldFlow|-> <newFlow|-> <outDir> <changes.json> [theme.json]
 *   changes.json: { "<screenId>": {"added":[ids], "removed":[ids], "changed":[ids], "oldId": id on the old side} }
 * writes <outDir>/21-screen-<screenId>.png and <outDir>/.screens-result.json
 *   { "<screenId>": {"file": name|null, "visible": [ids that look different]} }
 * Chrome: the one installed on the machine (CHROME_PATH overrides). */
global.HTMLElement = class {};
const fs = require('fs'), path = require('path');
const React = require('react');
const { renderToString } = require('react-dom/server');
const { Editor, NodeProvider, ROOT_NODE, Canvas } = require('@craftjs/core');
const fc = require('@descope/flow-components');
const { chromium } = require('playwright-core');

const MAP = { CodeInput:'Code', PhoneInput:'Phone', '*Button':'Button', '*Input':'Input', '*Textarea':'Textarea',
  '*Loader':'Loader', '*UploadFile':'UploadFile', '*ComboBox':'ComboBox', '*Boolean':'Boolean', '*MultiSelect':'MultiSelect',
  '*SingleSelect':'SingleSelect', '*Mappings':'MappingsField', ErrorMessage:'Alert', '*UserAttribute':'UserAttribute',
  '*UserAuthMethod':'UserAuthMethod', '*Link':'Link' };
const comp = (name) => { if (name === 'Canvas') return Canvas; if (fc[name]) return fc[name];
  for (const [k, v] of Object.entries(MAP)) if (k[0] === '*' ? name.endsWith(k.slice(1)) : name === k) return fc[v];
  return null; };
const el = (d) => { const C = d.type && d.type.resolvedName ? comp(d.type.resolvedName) : (typeof d.type === 'string' ? d.type : null);
  if (!C) return undefined; const p = {};
  for (const [k, v] of Object.entries(d.props || {})) p[k] = v == null ? null : (typeof v === 'object' && v.resolvedName) ? el(v)
    : (k === 'children' && Array.isArray(v)) ? v.map(c => typeof c === 'string' ? c : el(c)) : v;
  return React.createElement(C, p); };
function screenHtml(screen) {
  const nodes = JSON.parse(JSON.stringify(screen.contents || {})); if (!nodes[ROOT_NODE]) return '';
  for (const n of Object.values(nodes)) if (n.type?.resolvedName?.endsWith('Container') && /^\d+(\.\d+)?$/.test(String(n.props?.width ?? ''))) n.props.width += '%';
  const tree = (id) => { const n = nodes[id], kids = (n.nodes || []).filter(k => nodes[k]).map(tree);
    return { type: n.type, props: { children: kids.length ? kids : undefined, ...n.props } }; };
  return renderToString(React.createElement(Editor, null, React.createElement(NodeProvider, { id: '' }, el(tree(ROOT_NODE)))));
}
// a flow is one JSON file (flows/<env>/<id>.json) or a snapshot folder with screen-*.json files
const screensOf = (p) => { const m = {}; if (!p || p === '-' || !fs.existsSync(p)) return m;
  if (fs.statSync(p).isFile()) { for (const s of JSON.parse(fs.readFileSync(p)).screens || []) m[s.screenId] = s; return m; }
  for (const f of fs.readdirSync(p)) if (/^screen-.*\.json$/.test(f)) { const s = JSON.parse(fs.readFileSync(path.join(p, f))); m[s.screenId] = s; }
  return m; };
const HL = { added: '#1a7f37', removed: '#cf222e', changed: '#bf8700' };
const sel = (side, ids) => ids.map(i => `#${side} [id="${String(i).replace(/"/g, '\\"')}"]`).join(',');

(async () => {
  const [oldDir, newDir, outDir, changesPath, themePath] = process.argv.slice(2);
  const changes = JSON.parse(fs.readFileSync(changesPath)); const O = screensOf(oldDir), N = screensOf(newDir);
  const theme = themePath && fs.existsSync(themePath) ? JSON.parse(fs.readFileSync(themePath)) : null;
  const wcu = path.join(path.dirname(require.resolve('@descope/web-components-ui/package.json')), 'dist');
  // CI runners do not allow Chrome's own sandbox; the pages drawn here are built from the repo's flow files
  const opts = { args: process.env.CI ? ['--no-sandbox'] : [] };
  const browser = await chromium.launch(process.env.CHROME_PATH ? { ...opts, executablePath: process.env.CHROME_PATH } : { ...opts, channel: 'chrome' });
  const page = await browser.newPage({ viewport: { width: 1000, height: 700 }, deviceScaleFactor: 2 });
  let html = '';
  await page.route('http://flowdiff.local/**', (r) => { const u = new URL(r.request().url());
    if (u.pathname === '/page.html') return r.fulfill({ contentType: 'text/html', body: html });
    const f = path.join(wcu, u.pathname); return fs.existsSync(f) ? r.fulfill({ path: f }) : r.fulfill({ status: 404, body: '' }); });
  const result = {};
  for (const [sid, ch] of Object.entries(changes)) {
    const sides = [['old', 'BEFORE', O[ch.oldId || sid], [['removed', ch.removed], ['changed', ch.changed]]],
                   ['new', 'AFTER', N[sid], [['added', ch.added], ['changed', ch.changed]]]].filter(s => s[2]);
    if (!sides.length) continue;
    const css = '' && sides.flatMap(([side, , , hl]) => hl.filter(([, ids]) => ids && ids.length)
      .map(([k, ids]) => `${sel(side, ids)}{outline:3px ${k === 'removed' ? 'dashed' : 'solid'} ${HL[k]};outline-offset:3px;border-radius:4px}`)).join('\n');
    html = `<!doctype html><meta charset="utf-8"><style>
      body{margin:0;background:#fff;font-family:Helvetica,Arial,sans-serif} #wrap{display:inline-flex;gap:20px;padding:16px;background:#eef1f4}
      .col{width:440px} .lbl{font:700 13px Helvetica;letter-spacing:.06em;margin:0 0 8px 4px} .card{background:#fff;border-radius:12px;box-shadow:0 1px 3px #0003;padding:6px;min-height:120px}
      ${theme ? theme.light.globals : ''}\n${css}</style>
      <div id="wrap">${sides.map(([side, lbl, s]) => `<div class="col"><div class="lbl" style="color:${side === 'old' ? '#cf222e' : '#1a7f37'}">${sides.length === 1 ? (side === 'old' ? 'REMOVED SCREEN' : 'NEW SCREEN') : lbl}</div><div class="card" data-theme="light" id="${side}">${screenHtml(s)}</div></div>`).join('')}</div>
      <script src="/umd/index.js"></script>`;
    await page.goto('http://flowdiff.local/page.html');
    await page.evaluate(async (t) => { const UI = window.DescopeUI;
      if (t) { UI.componentsThemeManager.themes = { light: t.light.components, dark: t.dark.components }; UI.componentsThemeManager.currentThemeName = 'light'; }
      const tags = [...new Set([...document.querySelectorAll('*')].map(e => e.localName).filter(n => n.startsWith('descope-')))];
      await Promise.all(tags.map(n => customElements.get(n) || (UI[n] ? UI[n]().catch(() => {}) : null))); }, theme);
    await page.waitForLoadState('networkidle').catch(() => {}); await page.waitForTimeout(400);
    const two = sides.length === 2; let shots = null;
    if (two) { const [a, b] = await Promise.all(['#old', '#new'].map(async q => (await (await page.$(q)).screenshot()).toString('base64'))); shots = { old: a, new: b }; }
    // compare the two renders: is the screen visibly different at all, and which changed components look different?
    const cmp = await page.evaluate(async ({ shots, ch, HL, two }) => {
      const wrap = document.getElementById('wrap'); wrap.style.position = 'relative';
      const rectOf = (side, id) => { const el = document.querySelector(`#${side} [id="${id}"]`); if (!el) return null; let r = null;
        const add = (b) => { if (!b.width || !b.height) return; r = r ? { l: Math.min(r.l, b.left), t: Math.min(r.t, b.top), r: Math.max(r.r, b.right), b: Math.max(r.b, b.bottom) } : { l: b.left, t: b.top, r: b.right, b: b.bottom }; };
        const walk = (n) => { add(n.getBoundingClientRect()); for (const c of n.children) walk(c); if (n.shadowRoot) for (const c of n.shadowRoot.children) walk(c); }; walk(el); return r; };
      const box = (side, id, kind) => { const r = rectOf(side, id); if (!r) return; const W = wrap.getBoundingClientRect(); const d = document.createElement('div');
        d.style.cssText = `position:absolute;left:${r.l - W.left - 6}px;top:${r.t - W.top - 6}px;width:${r.r - r.l + 12}px;height:${r.b - r.t + 12}px;border:3px ${kind === 'removed' ? 'dashed' : 'solid'} ${HL[kind]};border-radius:8px;pointer-events:none;box-sizing:border-box`; wrap.append(d); };
      let same = false; const visible = [];
      if (two) {
        const load = (d) => new Promise(r => { const i = new Image(); i.onload = () => r(i); i.src = 'data:image/png;base64,' + d; });
        const [io, inw] = await Promise.all([load(shots.old), load(shots.new)]);
        const ctx = (i) => { const c = document.createElement('canvas'); c.width = i.width; c.height = i.height; const g = c.getContext('2d', { willReadFrequently: true }); g.drawImage(i, 0, 0); return g; };
        const go = ctx(io), gn = ctx(inw); const differs = (p, q) => { let n = 0; for (let k = 0; k < p.length; k += 4) if (Math.abs(p[k] - q[k]) + Math.abs(p[k + 1] - q[k + 1]) + Math.abs(p[k + 2] - q[k + 2]) > 24) n++; return n / (p.length / 4); };
        same = io.width === inw.width && io.height === inw.height && differs(go.getImageData(0, 0, io.width, io.height).data, gn.getImageData(0, 0, inw.width, inw.height).data) < 0.0005;
        const co = document.getElementById('old').getBoundingClientRect(), cn = document.getElementById('new').getBoundingClientRect(), sx = io.width / co.width;
        for (const id of ch.changed || []) { const a = rectOf('old', id), b = rectOf('new', id); if (!a || !b) { if (a || b) visible.push(id); continue; }
          const wa = Math.round((a.r - a.l) * sx), ha = Math.round((a.b - a.t) * sx), wb = Math.round((b.r - b.l) * sx), hb = Math.round((b.b - b.t) * sx);
          if (Math.abs(wa - wb) > 2 || Math.abs(ha - hb) > 2 || wa < 2 || ha < 2) { visible.push(id); continue; }
          const w = Math.min(wa, wb), h = Math.min(ha, hb);
          if (differs(go.getImageData(Math.round((a.l - co.left) * sx), Math.round((a.t - co.top) * sx), w, h).data, gn.getImageData(Math.round((b.l - cn.left) * sx), Math.round((b.t - cn.top) * sx), w, h).data) > 0.001) visible.push(id); }
        for (const id of visible) { box('old', id, 'changed'); box('new', id, 'changed'); }
        for (const id of ch.removed || []) box('old', id, 'removed');
        for (const id of ch.added || []) box('new', id, 'added');
      }
      return { same, visible };
    }, { shots, ch, HL, two });
    const out = `21-screen-${sid}.png`;
    if (two && cmp.same) { result[sid] = { file: null, visible: [] }; continue; }
    await (await page.$('#wrap')).screenshot({ path: path.join(outDir, out) }); console.log(out);
    result[sid] = { file: out, visible: cmp.visible };
  }
  fs.writeFileSync(path.join(outDir, '.screens-result.json'), JSON.stringify(result));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
