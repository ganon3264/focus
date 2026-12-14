// Unit tests for theme-manager.js — dark/light slots, palette resolution, CRUD
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual, assertDeepEqual = h.assertDeepEqual;

var path = require('path');
var fs = require('fs');

var globals = h.setupBrowserGlobals(global);

var SLATE = {
  '--bg': '#0b0d10',
  '--surface': '#13151a',
  '--accent': '#6366f1',
  '--text': '#f1f3f5',
};
var LIGHT = {
  '--bg': '#f8fafc',
  '--surface': '#ffffff',
  '--accent': '#4f46e5',
  '--text': '#0f172a',
};
var MIDNIGHT = {
  '--bg': '#000000',
  '--surface': '#090909',
  '--accent': '#3b82f6',
  '--text': '#ffffff',
};

global.THEMES = [
  { id: 'builtin-slate', name: 'Slate (Default)', colors: SLATE, is_system: true },
  { id: 'builtin-midnight', name: 'Midnight (OLED)', colors: MIDNIGHT, is_system: true },
  { id: 'builtin-light', name: 'Light', colors: LIGHT, is_system: true },
  { id: 'custom-1', name: 'My Theme', colors: SLATE, is_system: false },
];
global.THEME_STATE = {
  dark_theme_id: 'builtin-slate',
  light_theme_id: 'builtin-light',
  char_theme_id: null,
  char_name: null,
};

// Controllable matchMedia mock (default: dark)
var _dark = true;
global.matchMedia = function () {
  return { matches: _dark, addEventListener: function () {}, addListener: function () {} };
};

// Toast capture
var _toasts = [];
global.showToast = function (m, opts) { _toasts.push(m); };

// documentElement with style.setProperty capture and the tone attribute
var styleSet = {};
global.document.documentElement = {
  dataset: {},
  style: {
    setProperty: function (k, v) { styleSet[k] = v; },
  },
};
global.getComputedStyle = function () {
  return { getPropertyValue: function (name) { return styleSet[name] || ''; } };
};

global.document.getElementById = function () { return null; };

// Confirm modal mock
global.openConfirmModal = function () {};
global.closeModal = function () {};

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'core', 'api-paths.js'), 'utf8'));
h.installRequestPrimitives(global);
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'core', 'theme-palette.js'), 'utf8'));
// Load module — exports bare functions
var src = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'ui', 'theme-manager.js'), 'utf8');
eval(src);

// ── A palette paints itself and declares its tone ──
(function () {
  var palette = window.ThemePalette.apply(LIGHT);
  assertEqual(styleSet['--bg'], LIGHT['--bg'], 'apply: --bg painted');
  assertEqual(styleSet['--surface'], LIGHT['--surface'], 'apply: --surface painted');
  assertEqual(document.documentElement.dataset.tone, 'light', 'apply: a light background is a light tone');
  assertEqual(palette['--accent-hover'].length, 7, 'apply: accent-hover derived as hex');
  window.ThemePalette.apply(SLATE);
  assertEqual(document.documentElement.dataset.tone, 'dark', 'apply: a dark background is a dark tone');
})();

// ── A bright accent carries a dark glyph, a deep one a light glyph ──
(function () {
  var bright = window.ThemePalette.apply({ '--bg': '#000000', '--accent': '#a3e635' });
  assertEqual(bright['--text-on-accent'], '#16181c', 'apply: lime accent gets a dark glyph');
  var deep = window.ThemePalette.apply({ '--bg': '#ffffff', '--accent': '#1d4ed8' });
  assertEqual(deep['--text-on-accent'], '#ffffff', 'apply: blue accent gets a white glyph');
})();

// ── Non-hex CSS colours still resolve to RGB and a tone ──
(function () {
  var hsl = window.ThemePalette.parseColor('hsl(0, 0%, 100%)');
  assertEqual(hsl.r, 255, 'parseColor: hsl white red');
  assertEqual(hsl.g, 255, 'parseColor: hsl white green');
  assertEqual(hsl.b, 255, 'parseColor: hsl white blue');
  var alpha = window.ThemePalette.parseColor('#ffffffff');
  assertEqual(alpha.r, 255, 'parseColor: 8-digit hex red');
  var palette = window.ThemePalette.apply({ '--bg': 'hsl(0, 0%, 98%)', '--accent': '#1d4ed8' });
  assertEqual(document.documentElement.dataset.tone, 'light', 'apply: hsl background is a light tone');
  assertEqual(palette['--text-on-accent'], '#ffffff', 'apply: hsl palette still derives accent ink');
})();

// ── A live colour edit re-reads the tone from :root ──
(function () {
  window.ThemePalette.apply(LIGHT);
  styleSet['--bg'] = '#101010';
  window.ThemePalette.refreshTone();
  assertEqual(document.documentElement.dataset.tone, 'dark', 'refreshTone: follows the live --bg');
  window.ThemePalette.apply(SLATE);
})();

// ── Module load applies dark slot (dark scheme → slate) ──
(function () {
  assertEqual(styleSet['--bg'], SLATE['--bg'], 'module load: dark scheme → dark slot colors');
})();

// ── setSlot dark persists + applies ──
(function () {
  globals.fetch._reset();
  _toasts.length = 0;
  window.setSlot('dark', 'builtin-midnight');
  assertEqual(styleSet['--bg'], MIDNIGHT['--bg'], 'setSlot dark: dark scheme now midnight');
  var last = globals.fetch._last();
  assertEqual(last.url, '/api/settings/theme', 'setSlot: PUT settings/theme');
  assertDeepEqual(JSON.parse(last.opts.body), { slot: 'dark', theme_id: 'builtin-midnight' }, 'setSlot: body');
  assertEqual(_toasts.length, 1, 'setSlot: toast shown');
  window.setSlot('dark', 'builtin-slate');
})();

// ── setSlot light applies in light scheme ──
(function () {
  _dark = false;
  window.setSlot('light', 'builtin-slate');
  assertEqual(styleSet['--bg'], SLATE['--bg'], 'setSlot light + light scheme: slate applied');
  window.setSlot('light', 'builtin-light');
  _dark = true;
})();

// ── cache stores both slot palettes for pre-paint ──
(function () {
  var cached = JSON.parse(globals.localStorage.getItem('focus-theme-state'));
  assertEqual(cached.darkId, 'builtin-slate', 'cache: darkId');
  assertEqual(cached.lightId, 'builtin-light', 'cache: lightId');
  assertDeepEqual(cached.darkColors, SLATE, 'cache: darkColors');
  assertDeepEqual(cached.lightColors, LIGHT, 'cache: lightColors');
})();

// ── legacy cache key removed on apply ──
(function () {
  globals.localStorage.setItem('focus-custom-theme', '{"--bg":"#000"}');
  window.reapplyTheme();
  assertEqual(globals.localStorage.getItem('focus-custom-theme'), null, 'legacy focus-custom-theme removed');
})();

// ── effectiveThemeId follows scheme ──
(function () {
  _dark = true;
  assertEqual(window.effectiveThemeId(), 'builtin-slate', 'effective dark scheme: dark slot');
  _dark = false;
  assertEqual(window.effectiveThemeId(), 'builtin-light', 'effective light scheme: light slot');
})();

// ── effectiveThemeId: character override wins ──
(function () {
  _dark = true;
  window.THEME_STATE.char_theme_id = 'builtin-midnight';
  assertEqual(window.effectiveThemeId(), 'builtin-midnight', 'effective: char theme wins');
  window.THEME_STATE.char_theme_id = null;
})();

// ── resetTheme ──
(function () {
  var called = null;
  global.fetch = function (url, opts) {
    called = { url: url, method: opts.method };
    return Promise.resolve({ ok: true });
  };
  window.resetTheme('builtin-slate', function (ok) { assert(ok, 'resetTheme callback ok'); });
  assertEqual(called.url, '/api/themes/builtin-slate/reset', 'resetTheme: url');
  assertEqual(called.method, 'POST', 'resetTheme: method');
})();

// ── deleteTheme ──
(function () {
  var called = null;
  global.fetch = function (url, opts) {
    called = { url: url, method: opts.method };
    return Promise.resolve({ ok: true });
  };
  window.deleteTheme('custom-1', function (ok) { assert(ok, 'deleteTheme callback ok'); });
  assertEqual(called.url, '/api/themes/custom-1', 'deleteTheme: url');
  assertEqual(called.method, 'DELETE', 'deleteTheme: method');
})();

// ── themeModalState: init selects effective theme ──
(function () {
  global.fetch = function (url, opts) {
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve({ id: 'x' }); } });
  };
  var state = window.themeModalState();
  state.init();
  assertEqual(state.themes.length, 4, 'modal: themes listed');
  assertEqual(state.selectedId, 'builtin-slate', 'modal: effective theme selected');
  assertEqual(state.selectedIsSystem, true, 'modal: selected is system');
  assertEqual(state.darkId, 'builtin-slate', 'modal: darkId tracked');
  assertEqual(state.lightId, 'builtin-light', 'modal: lightId tracked');
})();

// ── themeModalState: select loads editor ──
(function () {
  var state = window.themeModalState();
  state.init();
  assertEqual(state.themes.length, 4, 'modal: themes listed');
  assertEqual(state.selectedId, 'builtin-slate', 'modal: effective theme selected');
  assertEqual(state.selectedIsSystem, true, 'modal: selected is system');
  assertEqual(state.darkId, 'builtin-slate', 'modal: darkId tracked');
  assertEqual(state.lightId, 'builtin-light', 'modal: lightId tracked');
  state.select('custom-1');
  assertEqual(state.selectedId, 'custom-1', 'modal: custom selected');
  assertEqual(state.selectedIsSystem, false, 'modal: custom not system');
  assertEqual(state.editName, 'My Theme', 'modal: name loaded');
  assertEqual(state.editColors['--accent'], '#6366f1', 'modal: draft loaded from theme colors');
})();

// ── Confirm modal capture ──
var _confirmCalls = [];
global.openConfirmModal = function (message, cb) {
  _confirmCalls.push({ message: message, cb: cb });
};

// ── themeModalState: dirty tracking ──
(function () {
  var state = window.themeModalState();
  state.init();
  state.select('custom-1');
  assertEqual(state.dirty, false, 'dirty: clean after select');
  state.setColor('--accent', '#111111');
  assertEqual(state.dirty, true, 'dirty: color change marks dirty');
  assertEqual(styleSet['--accent'], '#111111', 'dirty: color change previews live');
  state.setColor('--accent', '#6366f1');
  assertEqual(state.dirty, false, 'dirty: revert to stored color clears');
  state.editName = 'Renamed';
  state.markDirty();
  assertEqual(state.dirty, true, 'dirty: name change marks dirty');
  state.editName = 'My Theme';
  state.markDirty();
  assertEqual(state.dirty, false, 'dirty: revert name clears');
})();

// ── themeModalState: cancel discards the draft and clears dirty ──
(function () {
  var state = window.themeModalState();
  state.init();
  state.select('custom-1');
  state.editName = 'Renamed';
  state.setColor('--accent', '#111111');
  assertEqual(state.dirty, true, 'cancel: draft is dirty before cancel');
  state.cancel();
  assertEqual(state.dirty, false, 'cancel: dirty cleared');
  assertEqual(state.editName, 'My Theme', 'cancel: name restored to stored value');
  assertEqual(state.editColors['--accent'], '#6366f1', 'cancel: color draft restored');
  assertEqual(styleSet['--accent'], '#6366f1', 'cancel: preview restored');
})();

// ── themeModalState: switchTo with unsaved changes prompts ──
(function () {
  var state = window.themeModalState();
  state.init();
  state.select('custom-1');
  state.setColor('--accent', '#111111');
  _confirmCalls.length = 0;
  state.switchTo('builtin-midnight');
  assertEqual(state.selectedId, 'custom-1', 'switchTo dirty: stays on current theme');
  assertEqual(_confirmCalls.length, 1, 'switchTo dirty: confirm shown');
  assert(_confirmCalls[0].message.indexOf('custom') >= 0 || _confirmCalls[0].message.indexOf('My Theme') >= 0, 'switchTo dirty: message names theme');
  _confirmCalls[0].cb();
  assertEqual(state.selectedId, 'builtin-midnight', 'switchTo dirty: confirm discards and switches');
  assertEqual(state.dirty, false, 'switchTo dirty: clean after switch');
})();

// ── themeModalState: switchTo clean switches without prompt ──
(function () {
  var state = window.themeModalState();
  state.init();
  state.select('custom-1');
  _confirmCalls.length = 0;
  state.switchTo('builtin-midnight');
  assertEqual(_confirmCalls.length, 0, 'switchTo clean: no confirm');
  assertEqual(state.selectedId, 'builtin-midnight', 'switchTo clean: switched');
})();

// ── themeModalState: save without a name notifies instead of saving ──
(function () {
  var fetches = [];
  global.fetch = function (url, opts) {
    fetches.push({ url: url, opts: opts });
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve({ id: 'x' }); } });
  };
  _toasts.length = 0;
  var state = window.themeModalState();
  state.init();
  state.editName = '';
  state.save();
  assertEqual(fetches.length, 0, 'modal save: no request without name');
  assertEqual(_toasts.length, 1, 'modal save: toast shown');
})();

// ── themeModalState: save updates selected theme in place ──
(function () {
  var saved = null;
  global.fetch = function (url, opts) {
    if (url === '/api/themes/custom-1') saved = JSON.parse(opts.body);
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve({ id: 'custom-1' }); } });
  };
  var state = window.themeModalState();
  state.init();
  state.select('custom-1');
  state.editName = 'Renamed';
  state.setColor('--accent', '#111111');
  state.save();
  assertDeepEqual(saved, {
    name: 'Renamed',
    colors: { '--bg': '#0b0d10', '--surface': '#13151a', '--accent': '#111111', '--text': '#f1f3f5' },
  }, 'modal save update: payload keeps unexposed keys');
})();

// ── themeModalState: a created theme does not evict a dirty draft ──
(function () {
  var state = window.themeModalState();
  state.init();
  state.select('custom-1');
  state.setColor('--accent', '#111111');
  state.onThemeCreated('builtin-midnight');
  assertEqual(state.selectedId, 'custom-1', 'created: a dirty draft keeps the editor');
  assertEqual(state.dirty, true, 'created: the draft is still dirty');
  state.setColor('--accent', '#6366f1');
  state.onThemeCreated('builtin-midnight');
  assertEqual(state.selectedId, 'builtin-midnight', 'created: a clean editor opens the new theme');
})();

// ── themeModalState: the open row folds itself, keeping the draft ──
(function () {
  var state = window.themeModalState();
  state.init();
  state.select('custom-1');
  assertEqual(state.openId, 'custom-1', 'fold: selecting opens the editor');
  state.setColor('--accent', '#111111');
  state.switchTo('custom-1');
  assertEqual(state.openId, null, 'fold: clicking the open row folds it');
  assertEqual(state.selectedId, 'custom-1', 'fold: the theme stays selected');
  assertEqual(state.dirty, true, 'fold: the draft survives');
  state.switchTo('custom-1');
  assertEqual(state.openId, 'custom-1', 'fold: clicking again reopens it');
  state.setColor('--accent', '#6366f1');
})();

// ── Requests and the create/copy flows ──────────────────────────────────────
// These need a real promise turn, so they run in order after the synchronous
// assertions: each one owns the fetch mock it asserts against.
function tick() {
  return new Promise(function (resolve) {
    setImmediate(resolve);
  });
}

var BASE_THEMES = [
  { id: 'builtin-slate', name: 'Slate (Default)', colors: SLATE, is_system: true },
  { id: 'builtin-midnight', name: 'Midnight (OLED)', colors: MIDNIGHT, is_system: true },
  { id: 'builtin-light', name: 'Light', colors: LIGHT, is_system: true },
  { id: 'custom-1', name: 'My Theme', colors: SLATE, is_system: false },
];

async function asyncTests() {
  // ── saveTheme: create (POST) vs update (PATCH), no light field ──
  var calls = [];
  global.fetch = function (url, opts) {
    calls.push({ url: url, opts: opts });
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve({ id: 'new-id' }); } });
  };
  var done = null;
  window.saveTheme('New', SLATE, null, function (ok, id) { done = [ok, id]; });
  window.saveTheme('New', SLATE, 'custom-1');
  await tick();
  assertEqual(calls[0].url, '/api/themes', 'saveTheme create: POST /api/themes');
  assertEqual(calls[0].opts.method, 'POST', 'saveTheme create: method POST');
  assertDeepEqual(JSON.parse(calls[0].opts.body), { name: 'New', colors: SLATE }, 'saveTheme create: no light in body');
  assertEqual(calls[1].url, '/api/themes/custom-1', 'saveTheme update: PATCH /api/themes/custom-1');
  assertEqual(calls[1].opts.method, 'PATCH', 'saveTheme update: method PATCH');
  assertEqual(done[0], true, 'saveTheme create callback ok');
  assertEqual(done[1], 'new-id', 'saveTheme create callback id');

  // ── refreshThemes refetches list ──
  global.fetch = function () {
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve([{ id: 'only' }]); } });
  };
  await new Promise(function (resolve) { window.refreshThemes(resolve); });
  assertEqual(window.THEMES.length, 1, 'refreshThemes: THEMES replaced');

  // ── save resets dirty ──
  global.fetch = function (url, opts) {
    var body = opts && opts.method === 'PATCH' ? { id: 'custom-1' } : BASE_THEMES;
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve(body); } });
  };
  window.THEMES = BASE_THEMES;
  var state = window.themeModalState();
  state.init();
  state.select('custom-1');
  state.setColor('--accent', '#111111');
  state.save();
  await tick();
  assertEqual(state.dirty, false, 'save: dirty cleared after save');

  // ── duplicate names the copy and posts its colors ──
  var posted = null;
  global.fetch = function (url, opts) {
    if (opts && opts.method === 'POST') {
      posted = JSON.parse(opts.body);
      return Promise.resolve({ ok: true, json: function () { return Promise.resolve({ id: 'copy-1' }); } });
    }
    var list = BASE_THEMES.concat([{ id: 'copy-1', name: 'My Theme Copy', colors: SLATE, is_system: false }]);
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve(list); } });
  };
  window.THEMES = BASE_THEMES;
  state = window.themeModalState();
  state.init();
  state.duplicate('custom-1');
  await tick();
  assertDeepEqual(posted, { name: 'My Theme Copy', colors: SLATE }, 'duplicate: POST payload copies the palette');
  state.onThemeCreated('copy-1');
  assertEqual(state.selectedId, 'copy-1', 'duplicate: the copy opens in the editor');

  // ── a copy of a copy numbers the same stem ──
  var posted2 = null;
  global.fetch = function (url, opts) {
    if (opts && opts.method === 'POST') {
      posted2 = JSON.parse(opts.body);
      return Promise.resolve({ ok: true, json: function () { return Promise.resolve({ id: 'copy-2' }); } });
    }
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve(BASE_THEMES); } });
  };
  window.THEMES = BASE_THEMES.concat([{ id: 'copy-1', name: 'My Theme Copy', colors: SLATE, is_system: false }]);
  state = window.themeModalState();
  state.init();
  state.duplicate('copy-1');
  await tick();
  assertEqual(posted2.name, 'My Theme Copy 2', 'duplicate: a copy of a copy keeps numbering');
}

// ── Result ──
asyncTests()
  .then(function () {
    h.printSummary();
  })
  .catch(function (e) {
    console.error(e);
    process.exit(1);
  });
