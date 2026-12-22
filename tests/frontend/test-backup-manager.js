// Tests for backup-manager.js — purge controls and streamed backup/clean
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual, assertIncludes = h.assertIncludes;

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

['btn-create-backup', 'purge-old-chats-status', 'btn-purge-old-chats', 'purge-days-custom'].forEach(function (id) {
  reg(id, id === 'purge-days-custom' ? 'input' : 'button');
});

doc.getElementById = function (id) { return byId[id] || null; };
doc.body = doc._body;
doc.body.removeChild = function (el) { el.remove(); };

var toasts = [];
var confirms = [];
var openedModals = [];
var closedModals = [];

global.window = global;
global.document = doc;
global.openModal = function (id) { openedModals.push(id); };
global.closeModal = function (id) { closedModals.push(id); };
global.showSuccessToast = function (msg) { toasts.push({ type: 'success', msg: msg }); };
global.showErrorToast = function (msg) { toasts.push({ type: 'error', msg: msg }); };
global.showInfoToast = function (msg, opts) { toasts.push({ type: 'info', msg: msg, id: opts && opts.id }); };
global.hideToast = function (id) { toasts.push({ type: 'hide', msg: id }); };
global.customConfirm = function (msg, cb) { confirms.push({ msg: msg, cb: cb }); };
global.htmx = { ajax: function () { return Promise.resolve(); } };

var runResolve = null;
var emit = null;
global.streamProgress = function (url, opts, onEvent) {
  global._progressUrl = url;
  emit = onEvent;
  return new Promise(function (resolve) { runResolve = resolve; });
};

global.window.api = {
  backups: '/api/backups',
  cleanDb: '/api/db/clean',
  chatsStale: '/api/chats/stale',
  backupRestore: function (id) { return '/api/backups/' + id + '/restore'; },
  backupDelete: function (id) { return '/api/backups/' + id; },
};

var calls = [];
var staleCount = 0;
global.fetch = function (url, opts) {
  calls.push({ url: url, opts: opts || {} });
  if (url.indexOf('/api/chats/stale') === 0) {
    if (opts && opts.method === 'DELETE') {
      return Promise.resolve({
        ok: true,
        json: function () { return { count: staleCount, deleted: staleCount, ids: [] }; },
      });
    }
    return Promise.resolve({ ok: true, json: function () { return { count: staleCount }; } });
  }
  return Promise.resolve({
    ok: true,
    json: function () { return {}; },
    blob: function () { return Promise.resolve({}); },
  });
};

h.installRequestPrimitives(global);

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'features', 'backup-manager.js'), 'utf8'));

var BM = window.BackupManager;

function flush() { return new Promise(function (r) { setImmediate(r); }); }
function reset() {
  calls.length = 0;
  toasts.length = 0;
  confirms.length = 0;
  staleCount = 0;
}

function findCall(pred) {
  for (var i = calls.length - 1; i >= 0; i--) if (pred(calls[i])) return calls[i];
  return null;
}

async function createBackup() {
  reset();
  var created = BM.create();
  assertEqual(global._progressUrl, '/api/backups', 'create: posts to backups');
  assertEqual(byId['btn-create-backup'].disabled, true, 'create: button disabled while running');
  emit({ type: 'progress', label: 'Archiving files', current: 2, total: 5 });
  assertIncludes(toasts[toasts.length - 1].msg, 'Archiving files 2/5', 'create: progress shown');
  runResolve({ id: 'b1', size_bytes: 2048 });
  await created;
  assertEqual(toasts[toasts.length - 1].type, 'success', 'create: success toast');
}

async function purgePreviewFollowsRange() {
  reset();
  staleCount = 3;
  BM.setPurgeRange({ value: '180' });
  await flush();
  var preview = findCall(function (c) { return c.url.indexOf('/api/chats/stale') === 0; });
  assertEqual(preview.url, '/api/chats/stale?days=180', 'preview asks for chosen range');
  assertEqual(byId['purge-old-chats-status'].textContent, '3 chats older than 180 days', 'status reads count');
  assertEqual(byId['btn-purge-old-chats'].disabled, false, 'purge enabled with old chats');

  BM.setPurgeCustom({ value: '45' });
  await flush();
  preview = findCall(function (c) { return c.url.indexOf('/api/chats/stale') === 0; });
  assertEqual(preview.url, '/api/chats/stale?days=45', 'custom day count drives preview');

  staleCount = 0;
  BM.setPurgeRange({ value: '90' });
  await flush();
  assertEqual(byId['purge-old-chats-status'].textContent, 'No chats older than 90 days.', 'empty count reported');
  assertEqual(byId['btn-purge-old-chats'].disabled, true, 'purge disabled with nothing to purge');
}

async function purgeDeletesAfterConfirm() {
  reset();
  staleCount = 3;
  BM.setPurgeRange({ value: '180' });
  await flush();
  BM.purgeOldChats();
  assertEqual(confirms.length, 1, 'purge asks for confirm');
  assertIncludes(confirms[0].msg, '3 chats', 'confirm shows previewed count');
  confirms[0].cb();
  await flush();
  var del = findCall(function (c) { return c.opts.method === 'DELETE'; });
  assert(!!del, 'confirming sends delete');
  assertEqual(del.url, '/api/chats/stale?days=180', 'delete targets previewed range');
}

async function cleanDatabase() {
  reset();
  var cleanCalls = 0;
  global.streamProgress = function (url, opts, onEvent) {
    cleanCalls++;
    global._progressUrl = url;
    emit = onEvent;
    return new Promise(function (resolve) { runResolve = resolve; });
  };
  var btn = { disabled: false };
  BM.cleanDatabase(btn);
  assertEqual(cleanCalls, 0, 'clean: nothing before confirm');
  confirms[0].cb();
  assertEqual(global._progressUrl, '/api/db/clean', 'clean: posts clean endpoint');
  emit({ type: 'progress', label: 'Trashed chats' });
  runResolve({ chats: 3, characters: 0, orphaned_files: 12 });
  await flush();
  await flush();
  assertEqual(toasts[toasts.length - 1].msg, 'Database cleaned: 3 chats deleted, 12 orphaned files', 'clean: reports counts');
}

(async function () {
  var steps = [createBackup, purgePreviewFollowsRange, purgeDeletesAfterConfirm, cleanDatabase];
  for (var i = 0; i < steps.length; i++) {
    try {
      await steps[i]();
    } catch (e) {
      assert(false, steps[i].name + ' threw: ' + e.message);
    }
  }
  h.printSummary();
})();
