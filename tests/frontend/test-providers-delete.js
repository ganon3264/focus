// Unit tests for the providers modal delete path — the button is a normal
// action that confirms, writes through Refresh.mutate declaring the resource,
// updates the provider store, and reports failures.
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual, assertDeepEqual = h.assertDeepEqual;

var path = require('path');
var fs = require('fs');

var queries = [];
var confirmed = null;
var toasts = [];
var mutated = [];
var removed = [];
var modalRefreshes = [];

global.window = global;
global.document = {
  body: { addEventListener: function () {} },
  getElementById: function () { return null; },
  querySelector: function () { return null; },
  querySelectorAll: function () { return []; },
  createElement: function () { return {}; },
};
global.StateManager = { get: function () { return null; } };
global.api = {
  providers: '/api/providers',
  provider: function (id) { return '/api/providers/' + id; },
  partials: { providersModal: '/partials/providers-modal' },
};
global.hxGet = function (url, opts) {
  queries.push({ url: url, opts: opts });
  return Promise.resolve();
};
global.hxJson = function () { return Promise.resolve({ ok: true }); };
global.hxFetch = function () { return Promise.resolve({ ok: true }); };
global.openModal = function () {};
global.closeModal = function () {};
global.ModalController = { setDirty: function () {} };
global.ProviderStore = {
  remove: function (id) { removed.push(id); },
  get: function () { return null; },
};
global.Refresh = {
  mutate: function (url, opts, spec) {
    mutated.push({ url: url, opts: opts, spec: spec });
    return Promise.resolve({ ok: true });
  },
  changed: function () { return Promise.resolve(); },
  load: function () { return Promise.resolve(); },
};
global.customConfirm = function (message, cb, opts) {
  confirmed = { message: message, cb: cb, opts: opts };
};
global.showSuccessToast = function (message) { toasts.push({ kind: 'success', message: message }); };
global.showErrorToast = function (message) { toasts.push({ kind: 'error', message: message }); };

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'modals', 'providers.js'), 'utf8'));

function reset() {
  queries = [];
  confirmed = null;
  toasts = [];
  mutated = [];
  removed = [];
  modalRefreshes = [];
}

function rowButton(id, name) {
  var row = { dataset: { provId: id, provName: name || '' } };
  return { closest: function (sel) { return sel === '[data-ui="entity-row"]' ? row : null; } };
}

function tick() {
  return new Promise(function (resolve) { setTimeout(resolve, 0); });
}

async function main() {
  // ── reload owns the modal partial request.
  reset();
  await window.reloadProvidersModal();
  assertEqual(queries.length, 1, 'reload requests the modal partial');
  assertEqual(queries[0].url, '/partials/providers-modal', 'reload hits the providers modal partial');
  assertEqual(queries[0].opts.target, '#providers-modal-body-inner', 'reload targets the modal body');
  assertEqual(queries[0].opts.swap, 'innerHTML', 'reload swaps the body');

  // ── confirming a delete routes the write through Refresh.mutate.
  reset();
  window.actionDeleteProvider(rowButton('p1', 'One'));
  assert(confirmed, 'delete asks for confirmation first');
  assertEqual(mutated.length, 0, 'nothing is deleted before confirmation');
  confirmed.cb();
  await tick();
  assertEqual(mutated.length, 1, 'confirmed delete issues one write');
  assertEqual(mutated[0].url, '/api/providers/p1', 'delete targets the provider');
  assertEqual(mutated[0].opts.method, 'DELETE', 'delete uses DELETE');
  assertDeepEqual(mutated[0].spec, { changed: ['providers'] }, 'delete declares the providers resource');
  assertDeepEqual(removed, ['p1'], 'the deleted provider leaves the store');
  assertEqual(toasts.length, 1, 'delete reports success');
  assertEqual(toasts[0].kind, 'success', 'delete reports success');

  // ── cancelling leaves the server and store alone.
  reset();
  window.actionDeleteProvider(rowButton('p2', 'Two'));
  assert(confirmed, 'delete asks for confirmation');
  assertEqual(mutated.length, 0, 'cancelled delete makes no request');
  assertEqual(removed.length, 0, 'cancelled delete leaves the store intact');

  // ── a failed delete reports the error and leaves the store intact.
  reset();
  global.Refresh.mutate = function (url, opts, spec) {
    mutated.push({ url: url, opts: opts, spec: spec });
    return Promise.resolve({ ok: false, status: 500 });
  };
  window.actionDeleteProvider(rowButton('p3', 'Three'));
  confirmed.cb();
  await tick();
  assertEqual(mutated.length, 1, 'failed delete still attempted the request');
  assertEqual(removed.length, 0, 'failed delete keeps the provider in the store');
  assertEqual(toasts.length, 1, 'failed delete reports an error');
  assertEqual(toasts[0].kind, 'error', 'failed delete reports an error');

  h.printSummary();
}

main().catch(function (e) {
  console.error(e);
  process.exit(1);
});
