// Unit tests for edit-entity.js — deferred attachments/avatar + greeting dirty
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual;
var makeElement = h.makeElement;

var path = require('path');
var fs = require('fs');

var doc = h.createMockDocument();
doc.body = doc._body;
doc.body.addEventListener = function () {};
doc._handlers = {};
doc.addEventListener = function (type, fn) {
  (doc._handlers[type] = doc._handlers[type] || []).push(fn);
};
doc.createElement = function (tag) {
  var el = h.makeElement(tag);
  el.style = {};
  el.appendChild = function (c) {
    var idx = this.children.indexOf(c); if (idx >= 0) this.children.splice(idx, 1);
    this.children.push(c); c.parent = this; return c;
  };
  return el;
};

var setDirtyCalls = [];
var sourceCalls = [];
var greetingDirtyCalls = [];
var openCalls = [];
var fetchCalls = [];
var closeHooks = [];
var thumbCount = 0;

global.window = global;
global.document = doc;
global.fetch = function (url, opts) {
  fetchCalls.push({ url: url, opts: opts });
  return Promise.resolve({ ok: true, json: function () { return Promise.resolve({ id: 'img-new' }); } });
};
global.alert = function () {};
global.htmx = { ajax: function () { return Promise.resolve(); } };
global.StateManager = { get: function () { return null; } };
global.openCropModal = function (file, cb) { cb({ blob: true }); };
global.setupDropZone = function () {};
global.buildMediaThumbnail = function (img, onDelete, idPrefix) {
  thumbCount++;
  var el = doc.createElement('div');
  el.dataset.imageId = img.id;
  return el;
};
global.openModal = function () { openCalls.push(true); };
global.closeModal = function () {};
global.showSuccessToast = function () {};
global.showInfoToast = function () {};
global.showErrorToast = function () {};
global.openConfirmModal = function (message, callback) { callback(); };
global.FormData = h.createMockFormData();
global.resolveFormFromEvent = function (e) { return e._form; };
global.ModalController = {
  setDirty: function (id, val) { setDirtyCalls.push({ id: id, val: val }); },
  setDirtySource: function (id, key, val) {
    sourceCalls.push({ id: id, key: key, val: val });
    if (key === 'greeting') greetingDirtyCalls.push({ id: id, key: key, val: val });
  },
  onClose: function (id, fn) { closeHooks.push({ id: id, fn: fn }); },
};
var CustomEventCtor = h.createMockCustomEvent();
global.CustomEvent = CustomEventCtor;
global.dispatchEvent = function (ev) { CustomEventCtor._events.push(ev); };
global.localStorage = h.createMockLocalStorage();

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'core', 'hx-queue.js'), 'utf8'));
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'modals', 'entity-media.js'), 'utf8'));
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'modals', 'greeting-editor.js'), 'utf8'));
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'modals', 'edit-entity.js'), 'utf8'));

function makeEl(tag, id, opts) {
  opts = opts || {};
  var el = makeElement(tag);
  el.id = id;
  el.style = {};
  if (opts.value !== undefined) el.value = opts.value;
  if (opts.cls) el.className = opts.cls;
  if (opts.ui) el.dataset.ui = opts.ui;
  doc._body.appendChild(el);
  return el;
}

function flush() {
  return new Promise(function (r) { setTimeout(r, 0); });
}

(async function main() {
  makeEl('input', 'edit-char-id', { value: 'c1' });
  makeEl('input', 'edit-char-name', { value: 'N' });
  makeEl('textarea', 'edit-char-desc', { value: '' });
  makeEl('img', 'edit-char-image-preview');
  makeEl('span', 'edit-char-image-placeholder');

  var media = makeEl('div', 'edit-char-media-section');
  var addBtn = makeEl('label', '', { cls: 'block-media-btn', ui: 'block-media-btn' });
  media.appendChild(addBtn);
  var ph = makeEl('span', '', { cls: 'block-media-placeholder', ui: 'block-media-placeholder' });
  media.appendChild(ph);

  var gsec = makeEl('div', 'edit-char-greeting-section');
  gsec.contains = function (el) {
    var n = el;
    while (n) {
      if (n === gsec) return true;
      n = n.parent;
    }
    return false;
  };
  var gta = makeEl('textarea', 'edit-char-greeting', { value: '' });
  gta.setAttribute('name', 'greeting');
  gsec.appendChild(gta);
  var gj = makeEl('input', '', { value: '[]' });
  gj.setAttribute('name', 'greetings_json');
  gsec.appendChild(gj);
  var gidx = makeEl('input', '', { value: '0' });
  gidx.setAttribute('name', 'greeting_idx');
  gsec.appendChild(gidx);
  var gcount = makeEl('span', 'edit-char-greeting-count', { value: '' });
  gsec.appendChild(gcount);
  var gprev = makeEl('button', 'edit-char-greeting-prev');
  gsec.appendChild(gprev);
  var gnext = makeEl('button', 'edit-char-greeting-next');
  gsec.appendChild(gnext);
  var gadd = makeEl('button', 'edit-char-greeting-add');
  gsec.appendChild(gadd);
  var gdel = makeEl('button', 'edit-char-greeting-delete');
  gsec.appendChild(gdel);

  var greeting = window.GreetingEditor.mount('edit-char-greeting-section', {
    modalId: 'modal-edit-character',
    onDirty: function (val) {
      if (window.ModalController && ModalController.setDirtySource) {
        ModalController.setDirtySource('modal-edit-character', 'greeting', val);
      }
    },
  });

  var ccfg = {
    dataPrefix: 'char',
    mediaSectionId: 'edit-char-media-section',
    idPrefix: 'edit-char',
    modalId: 'modal-edit-character',
    openFn: 'openEditChar',
    uploadFn: 'uploadCharModalMedia',
    uploadFileFn: 'uploadCharModalMediaFile',
    deleteFn: 'deleteCharModalMedia',
    avatarFn: 'uploadCharacterAvatar',
    submitFn: 'submitEditCharacter',
    apiGet: function (id) { return '/api/characters/' + id; },
    apiImages: function (id) { return '/api/characters/' + id + '/images'; },
    apiImage: function (id, imgId) { return '/api/characters/' + id + '/images/' + imgId; },
    apiAvatar: function (id) { return '/api/characters/' + id + '/avatar'; },
    mediaIdPrefix: 'char-modal-media',
    stateKey: 'character_id',
    dropZoneSelector: '#edit-char-media-section',
    resource: 'characters',
    savedToast: 'Character saved',
    cardPrefix: 'char',
    onOpen: function (btn) {
      greeting.load(btn.dataset.charGreetings || '');
    },
  };

  window.createEditModalHandlers(ccfg);

  // ── open stages existing media, does not fetch anything yet ──
  var btn = makeElement('button');
  btn.dataset.charId = 'c1';
  btn.dataset.charMedia = '[{"id":"img1","image_path":"a.png","mime_type":"image/png"}]';
  btn.dataset.charGreetings = JSON.stringify(['Hello', 'Alt A']);
  window.openEditChar(btn);

  await flush();

  assertEqual(fetchCalls.length, 0, 'open issues no attachment fetch');
  assertEqual(thumbCount, 1, 'open renders existing media thumbnail');
  assertEqual(setDirtyCalls.length, 0, 'open leaves modal clean');
  assert(greetingDirtyCalls.every(function (c) { return c.val === false; }),
    'open baselines greeting without marking dirty');
  assertEqual(openCalls.length, 1, 'open opens the modal');
  assertEqual(gta.value, 'Hello', 'open fills the greeting textarea from the card dataset');
  assertEqual(gcount.textContent, '1/2', 'open shows the greeting count');

  // ── greeting input marks dirty; revert clears ──
  greetingDirtyCalls.length = 0;
  gta.value = 'Hello world';
  window.GreetingEditor.input(gta);
  assertEqual(greetingDirtyCalls.length, 1, 'greeting edit marks dirty');
  assertEqual(greetingDirtyCalls[0].val, true, 'greeting edit dirty=true');

  greetingDirtyCalls.length = 0;
  gta.value = 'Hello';
  window.GreetingEditor.input(gta);
  assertEqual(greetingDirtyCalls[0].val, false, 'greeting revert clears dirty');

  // ── CRLF in stored greetings normalizes before comparison ──
  var crlfBtn = makeElement('button');
  crlfBtn.dataset.charId = 'c1';
  crlfBtn.dataset.charMedia = '[{"id":"img1","image_path":"a.png","mime_type":"image/png"}]';
  crlfBtn.dataset.charGreetings = JSON.stringify(['Hello', 'Alt\r\nA']);
  window.openEditChar(crlfBtn);
  await flush();
  greetingDirtyCalls.length = 0;

  window.GreetingEditor.next(gnext);
  assertEqual(gta.value, 'Alt\nA', 'CRLF greeting reaches the textarea newline-normalized');
  assert(!greetingDirtyCalls.some(function (c) { return c.val; }),
    'CRLF greeting nav does not mark dirty');
  assertEqual(gj.value, JSON.stringify(['Hello', 'Alt\r\nA']),
    'untouched CRLF entries survive in hidden greetings_json');

  // ── adding a blank variant is not dirty until text is entered ──
  greetingDirtyCalls.length = 0;
  window.GreetingEditor.add(gadd);
  assert(!greetingDirtyCalls.some(function (c) { return c.val; }),
    'adding a blank variant keeps the modal clean');
  assertEqual(JSON.parse(gj.value).length, 3, 'add appends a blank entry to the hidden list');
  assertEqual(gta.value, '', 'add selects the blank variant');

  greetingDirtyCalls.length = 0;
  gta.value = 'Fresh variant';
  window.GreetingEditor.input(gta);
  assert(greetingDirtyCalls.some(function (c) { return c.val === true; }),
    'typing into the added variant marks dirty');

  greetingDirtyCalls.length = 0;
  gta.value = '';
  window.GreetingEditor.input(gta);
  assert(greetingDirtyCalls.length > 0 && !greetingDirtyCalls.some(function (c) { return c.val; }),
    'clearing the added variant returns to the clean baseline');

  greetingDirtyCalls.length = 0;
  window.GreetingEditor.delete(gdel);
  assert(greetingDirtyCalls.length > 0 && !greetingDirtyCalls.some(function (c) { return c.val; }),
    'deleting the blank variant stays clean');
  assertEqual(gj.value, JSON.stringify(['Hello', 'Alt\r\nA']),
    'deleting the blank variant restores the hidden CRLF list');
  assertEqual(gta.value, 'Alt\nA', 'deleting the blank variant clamps to the last remaining variant');

  // ── typing then clearing on an empty baseline cleans dirty ──
  var emptyBtn = makeElement('button');
  emptyBtn.dataset.charId = 'c1';
  emptyBtn.dataset.charMedia = '[{"id":"img1","image_path":"a.png","mime_type":"image/png"}]';
  emptyBtn.dataset.charGreetings = '[]';
  window.openEditChar(emptyBtn);
  await flush();
  assertEqual(gcount.textContent, '0/0', 'empty greeting list shows no position');

  greetingDirtyCalls.length = 0;
  gta.value = 'Something';
  window.GreetingEditor.input(gta);
  assert(greetingDirtyCalls.some(function (c) { return c.val === true; }),
    'typing on an empty baseline marks dirty');

  greetingDirtyCalls.length = 0;
  gta.value = '';
  window.GreetingEditor.input(gta);
  assert(greetingDirtyCalls.length > 0 && !greetingDirtyCalls.some(function (c) { return c.val; }),
    'clearing back to the empty baseline clears dirty');

  // ── upload stages locally (no fetch), marks dirty ──
  setDirtyCalls.length = 0;
  window.uploadCharModalMediaFile({ type: 'image/png' });
  assertEqual(fetchCalls.length, 0, 'upload does not hit server immediately');
  assertEqual(setDirtyCalls.length, 1, 'upload marks dirty');
  assertEqual(setDirtyCalls[0].val, true, 'upload dirty=true');

  // ── delete stages locally (no fetch), marks dirty ──
  setDirtyCalls.length = 0;
  window.deleteCharModalMedia('img1');
  assertEqual(fetchCalls.length, 0, 'delete does not hit server immediately');
  assertEqual(setDirtyCalls.length, 1, 'delete marks dirty');
  assertEqual(setDirtyCalls[0].val, true, 'delete dirty=true');

  // ── avatar stages locally (no fetch), marks dirty ──
  setDirtyCalls.length = 0;
  window.uploadCharacterAvatar({ files: [{ type: 'image/png' }], value: '' });
  assertEqual(fetchCalls.length, 0, 'avatar does not hit server immediately');
  assertEqual(setDirtyCalls.length, 1, 'avatar marks dirty');

  // ── save commits in order: upload → delete → PATCH (fresh open clears avatar) ──
  window.openEditChar(btn);
  await flush();
  setDirtyCalls.length = 0;
  fetchCalls.length = 0;

  window.uploadCharModalMediaFile({ type: 'image/png' });
  window.deleteCharModalMedia('img1');

  var form = { _fields: { name: 'N', description: '', greeting: 'Hello', greetings_json: '["Hello","Alt A"]', greeting_idx: '0' } };
  var p = window.submitEditCharacter({ preventDefault: function () {}, _form: form });
  assert(p && typeof p.then === 'function', 'submit returns a promise');
  await flush();

  assertEqual(fetchCalls.length, 3, 'save issues upload + delete + PATCH');
  assertEqual(fetchCalls[0].url, '/api/characters/c1/images', 'save uploads staged file first');
  assertEqual(fetchCalls[0].opts.method, 'POST', 'upload uses POST');
  assertEqual(fetchCalls[1].url, '/api/characters/c1/images/img1', 'save deletes removed image');
  assertEqual(fetchCalls[1].opts.method, 'DELETE', 'delete uses DELETE');
  assertEqual(fetchCalls[2].url, '/api/characters/c1', 'save patches form last');
  assertEqual(fetchCalls[2].opts.method, 'PATCH', 'patch uses PATCH');

  // ── closing the modal drops the greeting baseline ──
  assert(closeHooks.length > 0, 'greeting editor registers a close hook');
  closeHooks.forEach(function (h) { h.fn(h.id); });
  greetingDirtyCalls.length = 0;
  gta.value = 'whatever';
  window.GreetingEditor.input(gta);
  assertEqual(greetingDirtyCalls.length, 0, 'after close, greeting input is ignored (no baseline)');

  h.printSummary();
})().catch(function (err) {
  console.error(err);
  process.exit(1);
});
