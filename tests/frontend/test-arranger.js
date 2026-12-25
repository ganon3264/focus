var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual, assertDeepEqual = h.assertDeepEqual;
var makeElement = h.makeElement;

var path = require('path');
var fs = require('fs');

var doc = h.createMockDocument();
doc.addEventListener = function (type, fn) {
  this._handlers = this._handlers || {};
  (this._handlers[type] = this._handlers[type] || []).push(fn);
};
doc.createElement = function (tag) {
  var el = makeElement(tag);
  el.style = {};
  return el;
};

global.window = global;
global.document = doc;
global.CustomEvent = h.createMockCustomEvent();
global.Event = function (name, opts) {
  this.type = name;
  this.bubbles = !!(opts && opts.bubbles);
};
global.localStorage = h.createMockLocalStorage();
global.StateManager = {
  get: function (key) {
    if (key === 'preset_id') return 'p1';
    if (key === 'character_id') return 'c1';
    if (key === 'persona_id') return 'per1';
    return null;
  },
};
global.api = {
  presetBlocks: function (id) { return '/api/presets/' + id + '/blocks'; },
  presetBlock: function (id, blockId) { return '/api/presets/' + id + '/blocks/' + blockId; },
  presetBlockImages: function (id, blockId) { return '/api/presets/' + id + '/blocks/' + blockId + '/images'; },
  presetBlockImage: function (id, blockId, imageId) { return '/api/presets/' + id + '/blocks/' + blockId + '/images/' + imageId; },
  presetSettings: function (id) { return '/api/presets/' + id + '/settings'; },
};

var hxGetCalls = [];
var hxFetchCalls = [];
var hxJsonCalls = [];
var hxResponses = {};
global.hxGet = function (url, opts) {
  hxGetCalls.push({ url: url, opts: opts });
  return Promise.resolve();
};
global.hxFetch = function (url, opts) {
  hxFetchCalls.push({ url: url, opts: opts });
  var res = hxResponses[url] || { ok: true, json: function () { return Promise.resolve({}); } };
  return Promise.resolve(res);
};
global.hxJson = function (url, method, body) {
  hxJsonCalls.push({ url: url, method: method, body: body });
  var res = hxResponses[url] || { ok: true, json: function () { return Promise.resolve({ ok: true }); } };
  return Promise.resolve(res);
};

var openCalls = [];
var closeCalls = [];
var toasts = [];
global.openModal = function (id) { openCalls.push(id); };
global.closeModal = function (id, opts) { closeCalls.push({ id: id, opts: opts }); };
global.showSuccessToast = function () { toasts.push('success'); };
global.showErrorToast = function () { toasts.push('error'); };
global.customConfirm = function (msg, cb) { cb(); };

var sortables = [];
function Sortable(el, opts) {
  this.el = el;
  this.opts = opts;
  this.destroyed = false;
  this.destroy = function () { this.destroyed = true; };
  sortables.push(this);
}
global.Sortable = Sortable;

function add(html) {
  var tree = h.parseHtmlTree(html);
  while (tree.children.length) doc.body.appendChild(tree.children[0]);
}

add(
  '<div id="modal-arranger">' +
    '<div id="arranger-modal-body" class="modal-bands">' +
      '<div class="modal-band-head"><span data-ui="arranger-count">0</span></div>' +
      '<div id="arranger-content">' +
        '<div class="arranger-list" id="arranger-list-p1" data-ui="arranger-list" data-preset-id="p1">' +
          '<div data-ui="arranger-item" data-block-id="a" data-preset-id="p1"></div>' +
          '<div data-ui="arranger-item" data-block-id="b" data-preset-id="p1"></div>' +
        '</div>' +
      '</div>' +
    '</div>' +
  '</div>' +
  '<div id="modal-summary-settings">' +
    '<div data-ui="summary-settings-form" data-default-instruction="Default instruction" data-default-template="&lt;summary&gt;{{summary}}&lt;/summary&gt;">' +
      '<input type="hidden" id="summary-settings-enabled" value="1" />' +
      '<div data-ui="summary-enabled" class="switch active" aria-checked="true"></div>' +
      '<div data-ui="summary-settings-children">' +
        '<textarea id="summary-settings-instruction"></textarea>' +
        '<input id="summary-settings-keep" />' +
        '<input id="summary-settings-max-tokens" />' +
        '<div data-ui="summary-provider-field">' +
          '<div x-data="{ selectedValue: \'\' }">' +
            '<input type="hidden" id="summary-settings-provider" />' +
            '<button type="button" id="summary-settings-provider-trigger"></button>' +
            '<div data-value="">Same as chat</div>' +
            '<div data-value="prov1">Provider One</div>' +
          '</div>' +
        '</div>' +
      '</div>' +
      '<button type="button" id="summary-settings-restore"></button>' +
    '</div>' +
  '</div>'
);

doc.querySelector('[data-ui="summary-settings-form"]').dataset.defaultTemplate = '<summary>{{summary}}</summary>';
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'features', 'prompt-arranger.js'), 'utf8'));

function flush() { return new Promise(function (r) { setImmediate(r); }); }
function emit(type, detail) {
  (doc._handlers[type] || []).forEach(function (fn) { fn({ detail: detail, target: detail && detail.target }); });
}
function setChildren(el, html) {
  el.children = [];
  var tree = h.parseHtmlTree(html);
  while (tree.children.length) el.appendChild(tree.children[0]);
}
function clearCalls() {
  hxGetCalls.length = 0;
  hxFetchCalls.length = 0;
  hxJsonCalls.length = 0;
  openCalls.length = 0;
  closeCalls.length = 0;
  toasts.length = 0;
}

async function main() {
  var list = doc.getElementById('arranger-list-p1');
  assert(list._sortable, 'initial: sortable attached to the arranger list');

  // ── content swap updates the count and re-inits sortable ──
  var content = doc.getElementById('arranger-content');
  var oldSortable = list._sortable;
  setChildren(content,
    '<div class="arranger-list" id="arranger-list-p1" data-ui="arranger-list" data-preset-id="p1">' +
      '<div data-ui="arranger-item" data-block-id="a" data-preset-id="p1"></div>' +
      '<div data-ui="arranger-item" data-block-id="b" data-preset-id="p1"></div>' +
      '<div data-ui="arranger-item" data-block-id="c" data-preset-id="p1"></div>' +
    '</div>');
  emit('htmx:afterSwap', { target: content });
  var fresh = doc.getElementById('arranger-list-p1');
  assert(fresh._sortable && fresh._sortable !== oldSortable, 'content swap: fresh sortable attached');
  assertEqual(doc.querySelector('[data-ui="arranger-count"]').textContent, 3, 'content swap: rail count re-read from the list');

  // ── OOB body swap re-inits sortable and count ──
  var body = doc.getElementById('arranger-modal-body');
  setChildren(body,
    '<div class="modal-band-head"><span data-ui="arranger-count">1</span></div>' +
    '<div id="arranger-content"><div class="arranger-list" id="arranger-list-p1" data-ui="arranger-list" data-preset-id="p1">' +
      '<div data-ui="arranger-item" data-block-id="z" data-preset-id="p1"></div>' +
    '</div></div>');
  emit('htmx:oobAfterSwap', { target: body });
  assert(doc.getElementById('arranger-list-p1')._sortable, 'OOB body swap: sortable attached');
  assertEqual(doc.querySelector('[data-ui="arranger-count"]').textContent, 1, 'OOB body swap: rail count updated');

  // ── drag reorder persists the block order then reloads the list ──
  clearCalls();
  var currentList = doc.getElementById('arranger-list-p1');
  currentList._sortable.opts.onEnd();
  await flush();
  assertEqual(hxJsonCalls.length, 1, 'reorder: one request');
  assertEqual(hxJsonCalls[0].url, '/api/presets/p1/blocks', 'reorder: block collection url');
  assertEqual(hxJsonCalls[0].method, 'PUT', 'reorder: PUT');
  assertDeepEqual(hxJsonCalls[0].body, { blocks: [{ id: 'z', position: 0 }] }, 'reorder: positions in DOM order');
  assertEqual(hxGetCalls.length, 1, 'reorder: reloads arranger content');
  assertEqual(hxGetCalls[0].opts.target, '#arranger-content', 'reorder: reload targets content lane');

  // ── reloadPromptArranger passes the active selection as query params ──
  clearCalls();
  window.reloadPromptArranger('p2');
  await flush();
  assertEqual(hxGetCalls[0].url, '/partials/prompt-arranger/p2?character_id=c1&persona_id=per1', 'reload: url carries selection');
  assertEqual(hxGetCalls[0].opts.swap, 'innerHTML', 'reload: swaps content only');

  // ── openSummarySettings loads current settings from the server ──
  clearCalls();
  hxResponses['/api/presets/p1/settings'] = {
    ok: true,
    json: function () {
      return Promise.resolve({
        summary: { active: false, instruction: 'Fresh instruction', keep: 7, max_tokens: 2048, provider_id: 'prov1' },
      });
    },
  };
  window.openSummarySettings();
  await flush();
  assertEqual(hxFetchCalls[0].url, '/api/presets/p1/settings', 'summary open: reads preset settings');
  assertEqual(doc.getElementById('summary-settings-enabled').value, '0', 'summary open: fills enabled state');
  assert(!doc.querySelector('[data-ui="summary-enabled"]').classList.contains('active'), 'summary open: toggle cleared');
  assertEqual(doc.getElementById('summary-settings-instruction').value, 'Fresh instruction', 'summary open: fills instruction');
  assertEqual(String(doc.getElementById('summary-settings-keep').value), '7', 'summary open: fills keep');
  assertEqual(String(doc.getElementById('summary-settings-max-tokens').value), '2048', 'summary open: fills max tokens');
  assertEqual(doc.getElementById('summary-settings-provider').value, 'prov1', 'summary open: fills provider');
  assertDeepEqual(openCalls, ['modal-summary-settings'], 'summary open: opens the modal');
  assert(doc.getElementById('summary-settings-instruction').disabled, 'summary open: disabled setting disables instruction');
  assert(doc.getElementById('summary-settings-keep').disabled, 'summary open: disabled setting disables keep');
  assert(doc.getElementById('summary-settings-max-tokens').disabled, 'summary open: disabled setting disables max tokens');
  assert(doc.getElementById('summary-settings-provider-trigger').disabled, 'summary open: disabled setting disables provider');
  assert(doc.getElementById('summary-settings-restore').disabled, 'summary open: disabled setting disables restore');
  assert(doc.querySelector('[data-ui="summary-settings-children"]').classList.contains('grayscale'), 'summary open: disabled setting grays out fields');

  // ── restore default wording uses the server-provided default ──
  doc.getElementById('summary-settings-instruction').value = 'changed';
  window.restoreSummaryInstruction();
  assertEqual(doc.getElementById('summary-settings-instruction').value, 'Default instruction', 'restore: default wording restored');

  // ── toggling the master switch re-enables the dependent controls ──
  window.toggleSummarySetting(doc.querySelector('[data-ui="summary-enabled"]'));
  assertEqual(doc.getElementById('summary-settings-enabled').value, '1', 'summary toggle: enabled state written');
  assert(!doc.getElementById('summary-settings-instruction').disabled, 'summary toggle: instruction enabled');
  assert(!doc.getElementById('summary-settings-keep').disabled, 'summary toggle: keep enabled');
  assert(!doc.getElementById('summary-settings-restore').disabled, 'summary toggle: restore enabled');
  assert(!doc.querySelector('[data-ui="summary-settings-children"]').classList.contains('grayscale'), 'summary toggle: fields restored');

  // ── save persists the edited settings, closes, reloads and toasts ──
  clearCalls();
  doc.getElementById('summary-settings-enabled').value = '1';
  doc.getElementById('summary-settings-instruction').value = 'Edited instruction';
  doc.getElementById('summary-settings-keep').value = '5';
  doc.getElementById('summary-settings-max-tokens').value = '4096';
  doc.getElementById('summary-settings-provider').value = 'prov1';
  hxResponses['/api/presets/p1/settings'] = { ok: true, json: function () { return Promise.resolve({ ok: true }); } };
  window.saveSummarySettings();
  await flush();
  assertEqual(hxJsonCalls[0].method, 'PUT', 'summary save: PUT');
  assertDeepEqual(hxJsonCalls[0].body, {
    summary: { enabled: true, instruction: 'Edited instruction', keep: 5, max_tokens: 4096, provider_id: 'prov1' },
  }, 'summary save: payload');
  assert(closeCalls.length && closeCalls[0].id === 'modal-summary-settings', 'summary save: closes the modal');
  assert(closeCalls[0].opts.discard === true, 'summary save: closes without discard prompt');
  assertEqual(hxGetCalls[0].opts.target, '#arranger-content', 'summary save: reloads the arranger content');
  assert(toasts.indexOf('success') !== -1, 'summary save: success toast');

  // ── addBlock creates a summary block with the default template ──
  clearCalls();
  hxResponses['/api/presets/p1/blocks'] = { ok: true, json: function () { return Promise.resolve({}); } };
  window.addBlock('p1', 'summary', 'Summary');
  await flush();
  assertEqual(hxJsonCalls[0].method, 'POST', 'addBlock: POST');
  assertEqual(hxJsonCalls[0].body.block_type, 'summary', 'addBlock: block type');
  assertEqual(hxJsonCalls[0].body.name, 'Summary', 'addBlock: name');
  assertEqual(hxJsonCalls[0].body.content, '<summary>{{summary}}</summary>', 'addBlock: summary default template');
  assertEqual(hxGetCalls[0].opts.target, '#arranger-content', 'addBlock: reloads arranger content');

  // ── block update patches then refreshes that row ──
  clearCalls();
  var item = doc.querySelector('[data-ui="arranger-item"]');
  window.handleArrangerBlockUpdate(item, { enabled: 0 });
  await flush();
  assertEqual(hxJsonCalls[0].url, '/api/presets/p1/blocks/z', 'update: block url');
  assertEqual(hxJsonCalls[0].method, 'PATCH', 'update: PATCH');
  assertEqual(hxGetCalls[0].url, '/partials/prompt-arranger/p1/block/z?character_id=c1&persona_id=per1', 'update: refreshes the row');
  assertEqual(hxGetCalls[0].opts.swap, 'outerHTML', 'update: row swap');

  // ── delete confirms through the shared confirm then reloads ──
  clearCalls();
  window.handleArrangerBlockDelete(item);
  await flush();
  assertEqual(hxJsonCalls[0].method, 'DELETE', 'delete: DELETE');
  assertEqual(hxGetCalls[0].opts.target, '#arranger-content', 'delete: reloads arranger content');

  h.printSummary();
}

main().catch(function (err) {
  console.error(err);
  process.exit(1);
});
