var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual, assertDeepEqual = h.assertDeepEqual;

var path = require('path');
var fs = require('fs');

var env = h.setupBrowserGlobals(global);
var doc = env.document;
var body = doc.body;

function add(html) {
  var tree = h.parseHtmlTree(html);
  while (tree.children.length) body.appendChild(tree.children[0]);
}

add(
  '<div id="block-edit-modal" class="modal-overlay hidden">' +
    '<span data-ui="modal-title">Edit Block Content</span>' +
    '<span data-ui="block-index"></span>' +
    '<button data-ui="block-modal-prev"></button>' +
    '<button data-ui="block-modal-next"></button>' +
    '<section id="block-modal-content-block">' +
      '<span data-ui="block-role-tag">System</span>' +
      '<span data-ui="block-count"></span>' +
      '<span data-ui="block-sep">·</span>' +
      '<textarea id="block-modal-textarea"></textarea>' +
    '</section>' +
    '<section id="block-modal-reasoning-block" class="hidden">' +
      '<span data-ui="block-role-tag">System</span>' +
      '<span data-ui="block-count"></span>' +
      '<span data-ui="block-sep">·</span>' +
      '<textarea id="block-modal-reasoning"></textarea>' +
    '</section>' +
  '</div>'
);

var contentTa = doc.getElementById('block-modal-textarea');
var reasoningTa = doc.getElementById('block-modal-reasoning');
contentTa.parentElement = doc.getElementById('block-modal-content-block');
reasoningTa.parentElement = doc.getElementById('block-modal-reasoning-block');
var modal = doc.getElementById('block-edit-modal');
var title = modal.querySelector('[data-ui="modal-title"]');
var indexEl = modal.querySelector('[data-ui="block-index"]');
var prevBtn = modal.querySelector('[data-ui="block-modal-prev"]');
var nextBtn = modal.querySelector('[data-ui="block-modal-next"]');

function assertVisibleRole(role, msg) {
  var contentHidden = doc.getElementById('block-modal-content-block').classList.contains('hidden');
  var section = doc.getElementById(contentHidden ? 'block-modal-reasoning-block' : 'block-modal-content-block');
  var tag = section.querySelector('[data-ui="block-role-tag"]');
  assert(tag, msg + ': role tag present');
  assertEqual(tag.textContent, role.charAt(0).toUpperCase() + role.slice(1), msg);
  var applied = ['system', 'user', 'assistant'].filter(function (r) {
    return tag.classList.contains('role-' + r);
  });
  assertDeepEqual(applied, [role], msg + ': role colour follows the role');
}

function makeItem(id, preset, name, type, role, content, reasoning) {
  var el = h.makeElement('div');
  el.dataset.ui = 'arranger-item';
  el.dataset.blockId = id;
  el.dataset.presetId = preset;
  el.dataset.blockName = name;
  el.dataset.blockType = type;
  el.dataset.blockRole = role;
  el.dataset.blockContent = content;
  el.dataset.blockReasoning = reasoning;
  body.appendChild(el);
  return el;
}

var a = makeItem('a', 'p1', 'Alpha', 'text', 'system', 'A content', '');
var b = makeItem('b', 'p1', 'Beta', 'text', 'assistant', 'B content', 'B reasoning');
var c = makeItem('c', 'p1', 'Gamma', 'text', 'user', 'C content', '');
var d = makeItem('d', 'p1', 'Summary', 'summary', 'system', 'D content', '');
var ignored = makeItem('x', 'p1', 'History', 'chat_history', 'system', '', '');

var modalOpen = false;
var dirtyCalls = [];
var openCalls = 0;
var closeCalls = 0;
var recaptureCalls = 0;
global.ModalController = {
  isOpen: function (id) { return modalOpen && id === 'block-edit-modal'; },
  refresh: function () {},
  recapture: function (id) { if (id === 'block-edit-modal') recaptureCalls++; },
  setDirty: function (id, val) { dirtyCalls.push({ id: id, val: val }); },
};
global.openModal = function (id) {
  if (id !== 'block-edit-modal') return;
  openCalls++;
  modalOpen = true;
  modal.classList.remove('hidden');
};
global.closeModal = function (id, opts) {
  if (id !== 'block-edit-modal') return;
  closeCalls++;
  modalOpen = false;
  modal.classList.add('hidden');
};
global.wordCountLabel = function (v) {
  var n = String(v || '').trim() ? String(v).trim().split(/\s+/).length : 0;
  return n ? n + ' words' : '';
};

var patches = [];
global.api = {
  presetBlock: function (pid, id) { return '/api/presets/' + pid + '/blocks/' + id; },
};
global.hxJson = function (url, method, payload) {
  patches.push({ url: url, method: method, payload: payload });
  return Promise.resolve({ ok: true });
};
var refreshed = [];
global.refreshSingleBlock = function (pid, id) { refreshed.push(pid + ':' + id); };

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'modals', 'block-editor.js'), 'utf8'));

function input(ta, value) {
  ta.value = value;
  if (ta.oninput) ta.oninput();
}
function flush() { return new Promise(function (r) { setImmediate(r); }); }

async function main() {
  window.openBlockModal(a, 'content');
  assert(modalOpen, 'open: modal shown');
  assertEqual(title.textContent, 'Edit Block Content · Alpha', 'open: title names the block');
  assertEqual(contentTa.value, 'A content', 'open: content loaded');
  assertEqual(indexEl.textContent, '1/5', 'open: index counts editable stops, skipping empty reasoning');
  assert(!doc.getElementById('block-modal-content-block').classList.contains('hidden'), 'open: content visible');
  assert(doc.getElementById('block-modal-reasoning-block').classList.contains('hidden'), 'open: reasoning hidden');
  assertVisibleRole('system', 'open: role tag names the block role');

  window.switchBlockModal(1);
  assertEqual(title.textContent, 'Edit Block Content · Beta', 'next: moves to next block content');
  assertEqual(contentTa.value, 'B content', 'next: content loaded');
  assertVisibleRole('assistant', 'next: role tag follows the block role');

  window.switchBlockModal(1);
  assertEqual(title.textContent, 'Edit Block Content · Beta', 'next: stays on same block for reasoning');
  assertEqual(reasoningTa.value, 'B reasoning', 'next: reasoning loaded');
  assertEqual(indexEl.textContent, '3/5', 'next: reasoning is its own stop');
  assert(!doc.getElementById('block-modal-reasoning-block').classList.contains('hidden'), 'next: reasoning visible');
  assertVisibleRole('assistant', 'next: reasoning rail carries the role tag');

  window.switchBlockModal(1);
  assertEqual(title.textContent, 'Edit Block Content · Gamma', 'next: skips empty reasoning');
  assertEqual(contentTa.value, 'C content', 'next: gamma content loaded');
  assertEqual(indexEl.textContent, '4/5', 'next: gamma index');
  assertVisibleRole('user', 'next: role tag switches to user');

  window.switchBlockModal(1);
  assertEqual(title.textContent, 'Edit Block Content · Summary', 'next: summary block editable');
  assertEqual(contentTa.value, 'D content', 'next: summary content loaded');
  assertEqual(indexEl.textContent, '5/5', 'next: summary index');
  assertVisibleRole('system', 'next: role tag switches back to system');

  window.switchBlockModal(1);
  assertEqual(title.textContent, 'Edit Block Content · Alpha', 'next: wraps to first stop');
  assertEqual(indexEl.textContent, '1/5', 'next: wrap index');
  assertVisibleRole('system', 'next: role tag follows the wrapped block');

  window.switchBlockModal(-1);
  assertEqual(title.textContent, 'Edit Block Content · Summary', 'prev: wraps to last stop');
  assertEqual(indexEl.textContent, '5/5', 'prev: wrap index');
  assertEqual(openCalls, 1, 'switch: keeps the modal open instead of reopening it');
  assertEqual(closeCalls, 0, 'switch: never closes the modal');
  assert(recaptureCalls > 0, 'switch: resets the dirty baseline for the new block');

  // Drafts survive switching and saving commits each changed block once.
  window.openBlockModal(a, 'content');
  input(contentTa, 'A edited');
  window.switchBlockModal(1);
  input(contentTa, 'B edited');
  window.switchBlockModal(-1);
  assertEqual(contentTa.value, 'A edited', 'draft: restored when returning to block');
  window.switchBlockModal(1);
  assertEqual(contentTa.value, 'B edited', 'draft: restored for next block');

  window.saveBlockModal();
  await flush();
  assertEqual(patches.length, 2, 'save: one patch per edited block');
  var byUrl = {};
  patches.forEach(function (p) { byUrl[p.url] = p; });
  assertEqual(byUrl['/api/presets/p1/blocks/a'].method, 'PATCH', 'save: block A PATCH');
  assertEqual(byUrl['/api/presets/p1/blocks/a'].payload.content, 'A edited', 'save: block A content');
  assertEqual(byUrl['/api/presets/p1/blocks/b'].payload.content, 'B edited', 'save: block B content');
  assert(!('reasoning' in byUrl['/api/presets/p1/blocks/b'].payload), 'save: unchanged reasoning omitted');
  assert(!modalOpen, 'save: modal closes');
  assertDeepEqual(refreshed, ['p1:a', 'p1:b'], 'save: refreshes each edited row');

  // Undoing a draft clears it; saving does not send the reverted block.
  patches.length = 0;
  window.openBlockModal(a, 'content');
  input(contentTa, 'Temp');
  input(contentTa, 'A content');
  window.saveBlockModal();
  await flush();
  assertEqual(patches.length, 0, 'revert: clean block is not patched');

  h.printSummary();
}

main().catch(function (err) {
  console.error(err);
  process.exit(1);
});
