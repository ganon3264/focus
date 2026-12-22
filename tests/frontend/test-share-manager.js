// Tests for share-manager.js — info modal, download request, share-pack import
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual, assertDeepEqual = h.assertDeepEqual;

var path = require('path');
var fs = require('fs');

var doc = h.createMockDocument();
var byId = {};
function reg(id, tag) {
  var el = h.makeElement(tag || 'div');
  el.id = id;
  el.style = {};
  doc._body.appendChild(el);
  byId[id] = el;
  return el;
}

reg('share-download-btn', 'button');
reg('share-include-theme', 'input');
var shareTitle = h.makeElement('span');
var shareName = h.makeElement('span');
var shareKind = h.makeElement('span');
var shareAvatar = h.makeElement('div');
var shareOptions = h.makeElement('div');
shareOptions.setAttribute('data-ui', 'share-options');
var modalShare = reg('modal-share', 'div');
modalShare.appendChild(shareName);
modalShare.appendChild(shareKind);
modalShare.appendChild(shareAvatar);
modalShare.appendChild(shareOptions);

var queried = {};
doc.querySelector = function (sel) {
  if (sel === '#modal-share [data-ui="modal-title"]') return shareTitle;
  if (sel === '#modal-share [data-ui="share-name"]') return shareName;
  if (sel === '#modal-share [data-ui="share-kind"]') return shareKind;
  if (sel === '#modal-share [data-ui="share-avatar"]') return shareAvatar;
  if (sel === '#modal-share [data-ui="share-options"]') return shareOptions;
  return queried[sel] || null;
};
doc.getElementById = function (id) { return byId[id] || null; };
doc.body = doc._body;
doc.body.removeChild = function (el) { el.remove(); };
var baseCreate = doc.createElement;
var anchors = [];
doc.createElement = function (tag) {
  var el = baseCreate(tag);
  if (tag === 'a') {
    anchors.push(el);
    el.click = function () { el._clicked = true; };
  }
  return el;
};

var toasts = [];
var opened = [];
var closed = [];
var calls = [];
var infoResponse = {};
var importResponse = {};

global.window = global;
global.document = doc;
global.FormData = global.FormData || function () { this._data = {}; this.append = function (k, v) { this._data[k] = v; }; };
global.openModal = function (id) { opened.push(id); };
global.closeModal = function (id) { closed.push(id); };
global.showSuccessToast = function (msg) { toasts.push({ type: 'success', msg: msg }); };
global.showErrorToast = function (msg) { toasts.push({ type: 'error', msg: msg }); };
global.showInfoToast = function (msg, opts) { toasts.push({ type: 'info', msg: msg, id: opts && opts.id }); };
global.hideToast = function (id) { toasts.push({ type: 'hide', msg: id }); };
global.showImportToast = function (data, label) { toasts.push({ type: 'import', msg: label + ':' + (data.imported || []).length }); };
global.URL = { createObjectURL: function () { return 'blob:url'; }, revokeObjectURL: function () {} };
global.Blob = function () {};
global.Refresh = { changed: function () { calls.push({ refresh: Array.prototype.slice.call(arguments) }); } };
global.applyPreset = function (id, name) { calls.push({ applyPreset: id, name: name }); };
global.CustomEvent = function (name, opts) { this.name = name; this.detail = opts && opts.detail; };
global.window.dispatchEvent = function (ev) { calls.push({ event: ev.name, detail: ev.detail }); };
global.window.api = {
  shareInfo: '/api/share/info',
  shareExport: '/api/share/export',
  shareImport: '/api/share/import',
  characterImport: '/api/characters/import',
  presetImport: '/api/presets/import',
};

global.fetch = function (url, opts) {
  calls.push({ url: url, opts: opts || {} });
  if (url === '/api/share/export') {
    return Promise.resolve({ ok: true, blob: function () { return Promise.resolve(new Blob()); } });
  }
  return Promise.resolve({ ok: true, json: function () { return Promise.resolve({}); } });
};
global.hxFetch = function (url, opts) {
  calls.push({ url: url, opts: opts || {} });
  if (url.indexOf('/api/share/info') === 0) {
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve(infoResponse); } });
  }
  if (url === '/api/share/import') {
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve(importResponse); } });
  }
  if (url === '/api/characters/import') {
    return Promise.resolve({
      ok: true,
      json: function () { return Promise.resolve({ imported: [{ id: 'c-new' }], total: 1 }); },
    });
  }
  return Promise.resolve({ ok: true, json: function () { return Promise.resolve({ id: 'p-new', name: 'P' }); } });
};
global.jsonOpts = h.jsonOpts;

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'features', 'share-manager.js'), 'utf8'));

var SM = window.ShareManager;
function flush() { return new Promise(function (r) { setImmediate(r); }); }
function reset() {
  calls.length = 0;
  toasts.length = 0;
  opened.length = 0;
  closed.length = 0;
  anchors.length = 0;
  byId['share-download-btn'].disabled = false;
  byId['share-include-theme'].checked = true;
}

async function opensAndDownloads() {
  reset();
  infoResponse = {
    type: 'character',
    id: 'c1',
    name: 'Alice',
    kind: 'Character',
    group: 'Fantasy',
    initial: 'A',
    image_url: '/assets/characters/c1/avatar.webp',
    colors: {},
    title: 'Share Character',
    filename: 'Alice.zip',
    stats: ['2 images', '1 custom block'],
    theme: {
      id: 't1',
      name: 'Neon',
      colors: { '--bg': '#000', '--surface': '#111', '--accent': '#f0f', '--text': '#fff' },
      include: true,
      can_include: true,
      note: 'Custom theme',
    },
  };
  await SM.open('character', 'c1');
  assert(opened.indexOf('modal-share') >= 0, 'info: share modal opens');
  var infoCall = calls.find(function (c) { return (c.url || '').indexOf('/api/share/info') === 0; });
  assert(!!infoCall, 'info: fetched share info');
  assert(infoCall.url.indexOf('entity_type=character') >= 0, 'info: sends entity type');
  assert(infoCall.url.indexOf('entity_id=c1') >= 0, 'info: sends entity id');
  assertEqual(shareTitle.textContent, 'Share Character', 'info: title shown');
  assertEqual(shareName.textContent, 'Alice', 'info: entity name shown');
  assertEqual(shareKind.textContent, 'Fantasy · 2 images · 1 custom block', 'info: group and counts shown under the name');
  assert(shareAvatar.innerHTML.indexOf('/assets/characters/c1/avatar.webp') >= 0, 'info: avatar image shown');
  assert(shareOptions.innerHTML.indexOf('Include') >= 0, 'info: theme option rendered');
  assert(shareOptions.innerHTML.indexOf('Neon') >= 0, 'info: theme name rendered');
  assertEqual(byId['share-download-btn'].disabled, false, 'info: download enabled');

  byId['share-include-theme'].checked = true;
  SM.download();
  await flush();
  var exportCall = calls.find(function (c) { return c.url === '/api/share/export'; });
  assert(!!exportCall, 'download: posts export');
  assertDeepEqual(JSON.parse(exportCall.opts.body), {
    entity_type: 'character', entity_id: 'c1', include_theme: true,
  }, 'download: sends include_theme true');
  assertEqual(anchors.length, 1, 'download: creates link');
  assertEqual(anchors[0].download, 'Alice.zip', 'download: uses server filename');
  assert(anchors[0]._clicked, 'download: clicks link');
  assert(closed.indexOf('modal-share') >= 0, 'download: closes modal');
}

async function uncheckedThemeSendsFalse() {
  reset();
  infoResponse = {
    type: 'character', id: 'c1', name: 'Alice', kind: 'Character', title: 'Share Character', filename: 'Alice.zip',
    theme: { id: 't1', name: 'Neon', include: true, can_include: true },
  };
  await SM.open('character', 'c1');
  byId['share-include-theme'].checked = false;
  SM.download();
  await flush();
  var exportCall = calls.find(function (c) { return c.url === '/api/share/export'; });
  assertEqual(JSON.parse(exportCall.opts.body).include_theme, false, 'download: unchecked theme sends false');
}

async function importsPack() {
  reset();
  importResponse = {
    imported: { characters: 1, themes: 1 },
    total_entities: 2,
    primary: { type: 'character', id: 'c-new', name: 'Alice' },
  };
  var input = { files: [{ name: 'Alice.zip' }], value: 'Alice.zip' };
  var form = { querySelector: function () { return input; } };
  await SM.importFiles({ preventDefault: function () {}, target: form }, 'character');
  var importCall = calls.find(function (c) { return c.url === '/api/share/import'; });
  assert(!!importCall, 'import: posts zip pack to share import');
  assertEqual(importCall.opts.method, 'POST', 'import: POST');
  var summary = toasts.filter(function (t) { return t.type === 'success'; })[0];
  assert(summary && summary.msg.indexOf('1 character') >= 0 && summary.msg.indexOf('1 theme') >= 0,
    'import: reports imported entities');
  var refresh = calls.find(function (c) { return c.refresh; });
  assert(refresh && refresh.refresh.indexOf('characters') >= 0 && refresh.refresh.indexOf('themes') >= 0,
    'import: refreshes imported resources');
  assertEqual(input.value, '', 'import: clears input');
}

async function importsLegacyCharacter() {
  reset();
  var input = { files: [{ name: 'card.png' }], value: 'card.png' };
  var form = { querySelector: function () { return input; } };
  await SM.importFiles({ preventDefault: function () {}, target: form }, 'character');
  var call = calls.find(function (c) { return c.url === '/api/characters/import'; });
  assert(!!call, 'legacy: PNG card still goes to character import');
  var refresh = calls.find(function (c) { return c.refresh; });
  assert(refresh && refresh.refresh.indexOf('characters') >= 0, 'legacy: refreshes characters');
}

(async function () {
  var steps = [opensAndDownloads, uncheckedThemeSendsFalse, importsPack, importsLegacyCharacter];
  for (var i = 0; i < steps.length; i++) {
    try { await steps[i](); } catch (e) { assert(false, steps[i].name + ' threw: ' + e.message); }
  }
  h.printSummary();
})();
