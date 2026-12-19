// Unit tests for edit-entity.js — modal handler factory
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual, assertDeepEqual = h.assertDeepEqual;
var makeElement = h.makeElement;

var path = require('path');
var fs = require('fs');

var doc = h.createMockDocument();
doc.body = doc._body;
doc.body.addEventListener = function () {};
doc.addEventListener = function () {};
doc.createElement = function (tag) {
  var el = h.makeElement(tag);
  el.style = {};
  el.appendChild = function (c) {
    var idx = this.children.indexOf(c); if (idx >= 0) this.children.splice(idx, 1);
    this.children.push(c); c.parent = this; return c;
  };
  return el;
};

global.window = global;
global.document = doc;
global.fetch = function () { return Promise.resolve({ ok: true, json: function () { return {}; } }); };
global.alert = function () {};
global.htmx = { ajax: function () {} };
global.StateManager = { get: function () { return null; } };
global.openCropModal = function () {};
global.setupDropZone = function () {};
global.buildMediaThumbnail = function () {
  var el = doc.createElement('div');
  el.addEventListener = function () {};
  return el;
};
global.openModal = function () {};
global.closeModal = function () {};
global.showSuccessToast = function () {};
global.showInfoToast = function () {};
global.showErrorToast = function () {};
global.openConfirmModal = function (message, callback) { callback(); };
global.FormData = function (form) {
  this._fields = {};
  this.append = function (k, v) { this._fields[k] = v; };
};
var setDirtyCalls = [];
var sourceCalls = [];
var closeHooks = [];
global.ModalController = {
  setDirty: function (id, val) { setDirtyCalls.push({ id: id, val: val }); },
  setDirtySource: function (id, key, val) {
    sourceCalls.push({ id: id, key: key, val: val });
  },
  onClose: function (id, fn) { closeHooks.push({ id: id, fn: fn }); },
};
var CustomEventCtor = h.createMockCustomEvent();
global.CustomEvent = CustomEventCtor;
global.dispatchEvent = function (ev) { CustomEventCtor._events.push(ev); };
global.localStorage = h.createMockLocalStorage();
var submitPromise = null;
var submitFetchFn = null;

// Load queue (reloadPromptArranger now goes through hxGet)
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'core', 'hx-queue.js'), 'utf8'));
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'modals', 'entity-media.js'), 'utf8'));
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'modals', 'greeting-editor.js'), 'utf8'));

// Load module
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'modals', 'edit-entity.js'), 'utf8'));

// ── reloadPromptArranger reloads #arranger-content with query params ──
(function () {
  var captured = null;
  var oldHxGet = window.hxGet;
  window.hxGet = function (url, opts) {
    captured = { url: url, opts: opts };
    return Promise.resolve();
  };

  // reloadPromptArranger guards on #arranger-content
  var targetEl = makeElement('div');
  targetEl.id = 'arranger-content';
  doc._body.appendChild(targetEl);
  var origGet = doc.getElementById;
  doc.getElementById = function (id) {
    if (id === 'arranger-content') return targetEl;
    return origGet ? origGet(id) : null;
  };

  window.reloadPromptArranger('preset-1');
  assert(!!captured, 'hxGet called');
  assertEqual(captured.url, '/partials/prompt-arranger/preset-1', 'arranger URL without params');
  assertEqual(captured.opts.target, '#arranger-content', 'arranger target');

  doc.getElementById = origGet;
  window.hxGet = oldHxGet;
})();

// ── createEditModalHandlers creates named functions ──
(function () {
  var cfg = {
    dataPrefix: 'char',
    mediaSectionId: 'media-section',
    idPrefix: 'edit-char',
    modalId: 'modal-edit-character',
    openFn: 'openEditChar',
    uploadFn: 'uploadCharMedia',
    uploadFileFn: 'uploadCharFile',
    deleteFn: 'deleteCharImage',
    avatarFn: 'uploadCharAvatar',
    submitFn: 'submitEditChar',
    apiImages: function (id) { return '/api/characters/' + id + '/images'; },
    apiImage: function (id, imgId) { return '/api/characters/' + id + '/images/' + imgId; },
    apiAvatar: function (id) { return '/api/characters/' + id + '/avatar'; },
    apiGet: function (id) { return '/api/characters/' + id; },
    mediaIdPrefix: 'char-img',
    stateKey: 'character_id',
    dropZoneSelector: '#edit-char-dropzone',
    resource: 'characters',
    savedToast: 'Character saved',
    cardPrefix: 'char',
  };

  window.createEditModalHandlers(cfg);
})();

// ── Greeting editor: local state populated from the card dataset ──
(function () {
  function makeEl(tag, id, opts) {
    opts = opts || {};
    var el = makeElement(tag);
    el.id = id;
    el.style = {};
    if (opts.value !== undefined) el.value = opts.value;
    doc._body.appendChild(el);
    return el;
  }

  makeEl('input', 'edit-g2-id', { value: 'c1' });
  makeEl('input', 'edit-g2-name', { value: 'N' });
  makeEl('input', 'edit-g2-group', { value: '' });
  makeEl('textarea', 'edit-g2-desc', { value: '' });
  makeEl('img', 'edit-g2-image-preview');
  makeEl('span', 'edit-g2-image-placeholder');
  makeEl('div', 'media-section-g2');
  makeEl('div', 'modal-edit-g2');

  var section = makeEl('div', 'edit-g2-greeting-section');
  section.contains = function (el) {
    var n = el;
    while (n) {
      if (n === section) return true;
      n = n.parent;
    }
    return false;
  };
  var gta = makeElement('textarea');
  gta.id = 'edit-g2-greeting';
  gta.setAttribute('name', 'greeting');
  gta.value = '';
  var focusCalls = 0;
  gta.focus = function () { focusCalls++; };
  section.appendChild(gta);
  var gj = makeElement('input');
  gj.setAttribute('name', 'greetings_json');
  gj.value = '[]';
  section.appendChild(gj);
  var gidx = makeElement('input');
  gidx.setAttribute('name', 'greeting_idx');
  gidx.value = '0';
  section.appendChild(gidx);
  var gcount = makeElement('span');
  gcount.id = 'edit-g2-greeting-count';
  gcount.textContent = '0/0';
  section.appendChild(gcount);
  var gprev = makeElement('button');
  gprev.id = 'edit-g2-greeting-prev';
  gprev.disabled = true;
  section.appendChild(gprev);
  var gnext = makeElement('button');
  gnext.id = 'edit-g2-greeting-next';
  gnext.disabled = true;
  section.appendChild(gnext);
  var gadd = makeElement('button');
  gadd.id = 'edit-g2-greeting-add';
  section.appendChild(gadd);
  var gdel = makeElement('button');
  gdel.id = 'edit-g2-greeting-delete';
  gdel.disabled = true;
  section.appendChild(gdel);

  var refreshCalls = [];
  global.EditorHighlight = {
    refresh: function (el) { refreshCalls.push(el); },
  };

  var greeting = window.GreetingEditor.mount('edit-g2-greeting-section', {
    modalId: 'modal-edit-g2',
    onDirty: function (val) {
      if (window.ModalController && ModalController.setDirtySource) {
        ModalController.setDirtySource('modal-edit-g2', 'greeting', val);
      }
    },
  });

  var cfg = {
    dataPrefix: 'char',
    mediaSectionId: 'media-section-g2',
    idPrefix: 'edit-g2',
    modalId: 'modal-edit-g2',
    openFn: 'openEditG2',
    uploadFn: 'uploadG2',
    uploadFileFn: 'uploadG2File',
    deleteFn: 'deleteG2Image',
    avatarFn: 'uploadG2Avatar',
    submitFn: 'submitEditG2',
    apiGet: function (id) { return '/api/characters/' + id; },
    apiImages: function (id) { return '/api/characters/' + id + '/images'; },
    apiImage: function (id, imgId) { return '/api/characters/' + id + '/images/' + imgId; },
    apiAvatar: function (id) { return '/api/characters/' + id + '/avatar'; },
    mediaIdPrefix: 'g2-img',
    stateKey: 'character_id',
    dropZoneSelector: '#g2-dropzone',
    resource: 'characters',
    cardPrefix: 'char',
    savedToast: 'Character saved',
    onOpen: function (btn) {
      greeting.load(btn.dataset.charGreetings || '');
    },
  };

  window.createEditModalHandlers(cfg);

  var origGet = doc.getElementById;
  doc.getElementById = function (id) { return doc.querySelector('#' + id); };

  var hxPostCalls = 0;
  var oldHxPost = window.hxPost;
  window.hxPost = function () { hxPostCalls++; return Promise.resolve(); };

  var btn = makeElement('button');
  btn.dataset.charId = 'c1';
  btn.dataset.charName = 'N';
  btn.dataset.charDesc = 'A rainy night';
  btn.dataset.charGroup = 'G';
  btn.dataset.charMedia = '[]';
  btn.dataset.charGreetings = JSON.stringify(['Hello', 'Alt A', 'Alt B']);
  window.openEditG2(btn);

  var $ = function (id) { return doc.getElementById(id); };
  assertEqual($('edit-g2-name').value, 'N', 'open fills name');
  assertEqual($('edit-g2-desc').value, 'A rainy night', 'open fills description');
  assertEqual($('edit-g2-group').value, 'G', 'open fills group');

  assertEqual(hxPostCalls, 0, 'open does not fetch greeting markup');
  assertEqual(gta.value, 'Hello', 'open shows the first greeting variant');
  assertEqual(gcount.textContent, '1/3', 'open shows the greeting position');
  assertEqual(gj.value, JSON.stringify(['Hello', 'Alt A', 'Alt B']), 'open seeds the hidden greeting list');
  assertEqual(gidx.value, '0', 'open seeds the hidden greeting index');
  assert(gprev.disabled, 'open disables prev on the first variant');
  assert(!gnext.disabled, 'open enables next when more variants exist');
  assert(!gdel.disabled, 'open enables delete when variants exist');
  assert(refreshCalls.indexOf(gta) !== -1, 'open highlights the greeting textarea');

  // ── navigation preserves edits and does not lose state ──
  gta.value = 'Hello, edited';
  window.GreetingEditor.input(gta);
  assertEqual(JSON.parse(gj.value)[0], 'Hello, edited', 'input syncs the working list');
  refreshCalls.length = 0;
  window.GreetingEditor.next(gnext);
  assertEqual(gta.value, 'Alt A', 'next swaps the textarea to the next variant');
  assertEqual(gcount.textContent, '2/3', 'next updates the count readout');
  assertEqual(gidx.value, '1', 'next updates the hidden index');
  assert(!gprev.disabled && !gnext.disabled, 'a middle variant enables both pager verbs');
  assert(refreshCalls.indexOf(gta) !== -1, 'switching variants re-highlights the textarea');
  window.GreetingEditor.prev(gprev);
  assertEqual(gta.value, 'Hello, edited', 'prev keeps the edit made to the previous variant');
  assertEqual(gcount.textContent, '1/3', 'prev updates the count readout');
  assert(gprev.disabled, 'prev disables itself on the first variant');

  // ── add appends a blank variant, focuses and highlights ──
  focusCalls = 0;
  refreshCalls.length = 0;
  window.GreetingEditor.add(gadd);
  assertEqual(gcount.textContent, '4/4', 'add appends and selects a blank variant');
  assertEqual(gta.value, '', 'add leaves the new variant blank');
  assertEqual(focusCalls, 1, 'add focuses the textarea');
  assertEqual(gidx.value, '3', 'add updates the hidden index');
  assertEqual(JSON.parse(gj.value).length, 4, 'add updates the hidden list');
  assert(gnext.disabled, 'next is disabled on the last variant');
  assert(refreshCalls.indexOf(gta) !== -1, 'add re-highlights the textarea');
  gta.value = 'Fresh variant';
  window.GreetingEditor.input(gta);
  assertEqual(JSON.parse(gj.value)[3], 'Fresh variant', 'typing updates the added variant');

  // ── delete confirms through the shared confirm modal before removing ──
  var confirmCalls = [];
  var oldConfirm = global.openConfirmModal;
  global.openConfirmModal = function (message, callback) {
    confirmCalls.push({ message: message, callback: callback });
  };
  window.GreetingEditor.delete(gdel);
  assertEqual(confirmCalls.length, 1, 'delete asks for confirmation first');
  assertEqual(gcount.textContent, '4/4', 'delete waits for the confirmation');
  confirmCalls[0].callback();
  assertEqual(gcount.textContent, '3/3', 'confirmed delete removes the current variant');
  assertEqual(gta.value, 'Alt B', 'confirmed delete falls back to the last remaining variant');
  assertEqual(JSON.stringify(JSON.parse(gj.value)), JSON.stringify(['Hello, edited', 'Alt A', 'Alt B']),
    'confirmed delete drops the variant from the hidden list');
  assertEqual(gidx.value, '2', 'confirmed delete clamps the hidden index');
  global.openConfirmModal = oldConfirm;
  window.hxPost = oldHxPost;

  // ── submit forwards the current greeting fields untouched ──
  submitFetchFn = h.createMockFetch({ ok: true, json: function () { return {}; } });
  global.fetch = submitFetchFn;
  global.FormData = h.createMockFormData();
  global.resolveFormFromEvent = function (e) { return e._form; };

  var form = {
    _fields: {
      name: 'N',
      greeting: gta.value,
      greetings_json: gj.value,
      greeting_idx: gidx.value,
    },
  };
  submitPromise = window.submitEditG2({ preventDefault: function () {}, _form: form });

  doc.getElementById = origGet;

  // ── persona factory without a greeting editor leaves it out of scope ──
  var pcfg = {
    dataPrefix: 'persona',
    mediaSectionId: 'media-section-p',
    idPrefix: 'edit-p1',
    modalId: 'modal-edit-p1',
    openFn: 'openEditP1',
    uploadFn: 'uploadP1',
    uploadFileFn: 'uploadP1File',
    deleteFn: 'deleteP1Image',
    avatarFn: 'uploadP1Avatar',
    submitFn: 'submitEditP1',
    apiGet: function (id) { return '/api/personas/' + id; },
    apiImages: function (id) { return '/api/personas/' + id + '/images'; },
    apiImage: function (id, imgId) { return '/api/personas/' + id + '/images/' + imgId; },
    apiAvatar: function (id) { return '/api/personas/' + id + '/avatar'; },
    mediaIdPrefix: 'p1-img',
    stateKey: 'persona_id',
    dropZoneSelector: '#p1-dropzone',
    resource: 'personas',
    savedToast: 'Persona saved',
    cardPrefix: 'persona',
  };
  window.createEditModalHandlers(pcfg);

  // ── persona open does not touch a greeting editor ──
  doc.getElementById = function (id) { return doc.querySelector('#' + id); };
  makeEl('input', 'edit-p1-id', { value: 'p1' });
  makeEl('input', 'edit-p1-name', { value: 'P' });
  makeEl('textarea', 'edit-p1-desc', { value: '' });
  makeEl('img', 'edit-p1-image-preview');
  makeEl('span', 'edit-p1-image-placeholder');
  makeEl('div', 'media-section-p');
  makeEl('div', 'modal-edit-p1');
  var pbtn = makeElement('button');
  pbtn.dataset.personaId = 'p1';
  pbtn.dataset.personaName = 'P';
  pbtn.dataset.personaMedia = '[]';
  sourceCalls.length = 0;
  window.openEditP1(pbtn);
  assertEqual(hxPostCalls, 0, 'persona open does not fetch a greeting section');
  assertEqual(sourceCalls.filter(function (c) { return c.id === 'modal-edit-p1'; }).length, 0,
    'persona open leaves the greeting dirty source untouched');
})();

// ── Result ──
submitPromise.then(function () {
  var body = JSON.parse(submitFetchFn._last().opts.body);
  assertEqual(body.greeting, 'Alt B', 'submit sends current greeting value');
  assertEqual(body.greetings_json, JSON.stringify(['Hello, edited', 'Alt A', 'Alt B']),
    'submit sends working greeting list');
  assertEqual(body.greeting_idx, '2', 'submit sends greeting index');
  assertEqual(body.first_mes, undefined, 'submit does not map first_mes client-side');
  h.printSummary();
}).catch(function (err) {
  console.error(err);
  process.exit(1);
});
