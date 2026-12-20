// The shared trash modal: chat and entity rows render through `.row`
// primitives, images go through assetUrl, and restore/purge refresh their
// owning surface.
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual, assertIncludes = h.assertIncludes;
var fs = require('fs');
var path = require('path');

var doc = h.createMockDocument();
var bodyEl = h.makeElement('div');
bodyEl.id = 'modal-trash-body';
doc._body.appendChild(bodyEl);
var countEl = h.makeElement('span');
countEl.setAttribute('data-ui', 'trash-count');
doc._body.appendChild(countEl);

var baseQuerySelector = doc.querySelector.bind(doc);
doc.querySelector = function (sel) {
  if (sel.indexOf('trash-count') !== -1) return countEl;
  return baseQuerySelector(sel);
};

global.window = global;
global.document = doc;
global.navigator = {};
global.Element = function () {};
global.escapeHtml = function (text) {
  return String(text == null ? '' : text);
};
global.getSvgSprite = function () { return '<svg data-icon="trash"></svg>'; };

var openedModals = [];
var closedModals = [];
var toasts = [];
var confirms = [];
var changedResources = [];

global.openModal = function (id) { openedModals.push(id); };
global.closeModal = function (id, opts) { closedModals.push({ id: id, opts: opts }); };
global.showSuccessToast = function (msg) { toasts.push({ type: 'success', msg: msg }); };
global.showErrorToast = function (msg) { toasts.push({ type: 'error', msg: msg }); };
global.showInfoToast = function (msg) { toasts.push({ type: 'info', msg: msg }); };
global.customConfirm = function (message, cb, opts) { confirms.push({ message: message, cb: cb, opts: opts }); };
global.Refresh = {
  changed: function () {
    changedResources.push(Array.prototype.slice.call(arguments).join(','));
    return Promise.resolve();
  },
};
global.StateManager = {
  _state: {},
  get: function (key) { return this._state[key] == null ? null : this._state[key]; },
};
global.htmx = { ajax: function () { return Promise.resolve(); } };

var requests = [];
var trashPayload = [];
var responseOk = true;
global.fetch = function (url, opts) {
  requests.push({ url: url, method: (opts && opts.method) || 'GET' });
  if (url.indexOf('/trash') !== -1) {
    return Promise.resolve({
      ok: responseOk,
      json: function () { return Promise.resolve(trashPayload); },
    });
  }
  return Promise.resolve({
    ok: responseOk,
    json: function () { return Promise.resolve({}); },
  });
};
h.installRequestPrimitives(global);

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'ui', 'media-utils.js'), 'utf8'));
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'modals', 'shared-entity-modal.js'), 'utf8'));

global.setupTrashModal({
  entity: 'Character',
  entityLower: 'character',
  apiBase: '/api/characters',
  imageField: 'image_path',
  openFn: 'openEntityTrash',
  restoreFn: 'restoreEntity',
  hardDeleteFn: 'hardDeleteEntity',
  hasRestoreDialog: true,
  onRestored: function () { return Refresh.changed('characters'); },
});

function reset() {
  bodyEl.innerHTML = '';
  bodyEl.children = [];
  bodyEl._innerHTML = '';
  countEl.textContent = '';
  openedModals.length = 0;
  closedModals.length = 0;
  toasts.length = 0;
  confirms.length = 0;
  changedResources.length = 0;
  requests.length = 0;
  trashPayload = [];
  responseOk = true;
}

function tick() {
  return new Promise(function (resolve) { setImmediate(resolve); });
}

function textOf(el) {
  if (!el) return '';
  var out = el._textContent || '';
  (el.children || []).forEach(function (child) { out += textOf(child); });
  return out;
}

function rows() {
  return h.parseHtmlTree(bodyEl.innerHTML).querySelectorAll('.row');
}

function buttonNamed(row, label) {
  var buttons = row.querySelectorAll('button');
  var wanted = label.toLowerCase();
  for (var i = 0; i < buttons.length; i++) {
    var name = textOf(buttons[i]) || buttons[i].getAttribute('aria-label') || '';
    if (name.toLowerCase().indexOf(wanted) !== -1) return buttons[i];
  }
  return null;
}

async function chatTrashRendersRowsAndAssetUrls() {
  reset();
  trashPayload = [
    {
      id: 'chat-1',
      character_name: 'Alice',
      character_image: '/old/machine/assets/characters/alice.png',
      last_message: 'Hello there',
      updated_at: '2024-02-03T10:00:00',
      persona_name: 'Narrator',
    },
    {
      id: 'chat-2',
      character_name: '',
      character_image: '',
      last_message: '',
      updated_at: null,
      persona_name: null,
    },
  ];

  await window.openChatTrashModal();

  assertEqual(requests[0].url, '/api/chats/trash', 'chat trash asks the chats trash endpoint');
  assertEqual(openedModals[openedModals.length - 1], 'modal-trash', 'the trash modal opens');
  var rendered = rows();
  assertEqual(rendered.length, 2, 'one row per trashed chat');

  var img = rendered[0].querySelector('img');
  assertEqual(img.getAttribute('src'), '/assets/characters/alice.png',
    'chat thumbnail resolves through assetUrl');
  assertEqual(textOf(rendered[0].querySelector('.row-title')), 'Alice', 'the row names the chat');
  assertIncludes(textOf(rendered[0].querySelector('.row-meta')), 'Hello there', 'the preview is shown');
  assertIncludes(textOf(rendered[0].querySelector('.row-meta')), '2024-02-03', 'the date is shown');
  assertIncludes(textOf(rendered[0].querySelector('.row-meta')), 'Narrator', 'the persona is shown');
  assert(!!buttonNamed(rendered[0], 'Restore'), 'each row can be restored');
  var purge = buttonNamed(rendered[0], 'Delete forever');
  assert(!!purge, 'each row can be purged');
  assert(!!purge.querySelector('svg'), 'chat purge uses the trash icon');

  assertEqual(textOf(rendered[1].querySelector('.row-title')), 'General', 'a nameless chat has a title');
  assertEqual(rendered[1].querySelector('img'), null, 'no image means no img node');
  assertEqual(textOf(rendered[1].querySelector('.avatar')), 'G', 'the avatar initial is used');
  assertEqual(textOf(countEl), '2 items', 'the count shows how many chats are trashed');
}

async function chatTrashEmptyState() {
  reset();
  await window.openChatTrashModal();
  var empty = h.parseHtmlTree(bodyEl.innerHTML).querySelector('.empty');
  assert(!!empty, 'an empty trash renders the empty state');
  assertEqual(textOf(empty), 'Trash is empty.', 'the empty state says the trash is empty');
  assertEqual(textOf(countEl), 'Trash', 'the count falls back to Trash');
  assertEqual(openedModals[openedModals.length - 1], 'modal-trash', 'the modal still opens');
}

async function chatRestoreRefreshesChatList() {
  reset();
  await window.restoreChat({ dataset: { id: 'chat-1' } });

  var post = requests.filter(function (r) {
    return r.url === '/api/chats/chat-1/restore' && r.method === 'POST';
  });
  assertEqual(post.length, 1, 'restore sends one POST to the chat restore endpoint');
  assertEqual(confirms.length, 0, 'chat restore is immediate, no confirm dialog');
  assert(closedModals.some(function (m) { return m.id === 'modal-trash' && m.opts.discard; }),
    'the trash modal closes');
  assert(toasts.some(function (t) { return t.type === 'success'; }), 'the reader is told it restored');
  assertIncludes(changedResources.join(','), 'chats', 'the chat surfaces are invalidated');
}

async function chatHardDeleteConfirmsThenReloads() {
  reset();
  trashPayload = [{ id: 'chat-1', character_name: 'Alice', character_image: '' }];
  await window.openChatTrashModal();
  requests.length = 0;

  window.hardDeleteChat({ dataset: { id: 'chat-1', name: 'Alice' } });
  assertEqual(confirms.length, 1, 'hard delete asks for confirmation');
  assertEqual(requests.filter(function (r) { return r.method === 'DELETE'; }).length, 0,
    'nothing is deleted before the confirm');

  confirms[0].cb();
  await tick();
  await tick();

  var del = requests.filter(function (r) {
    return r.url === '/api/chats/chat-1?hard=true' && r.method === 'DELETE';
  });
  assertEqual(del.length, 1, 'confirming hard deletes the chat');
  assert(closedModals.some(function (m) { return m.id === 'modal-trash' && m.opts.discard; }),
    'the trash modal closes on hard delete');
  assertEqual(requests.filter(function (r) { return r.url === '/api/chats/trash'; }).length, 1,
    'the trash list reloads after a purge');
}

async function entityTrashUsesAssetUrlAndRestoreDialog() {
  reset();
  trashPayload = [{
    id: 'char-1',
    name: 'Alice',
    image_path: '/srv/focus/assets/characters/alice.png',
  }];

  await window.openEntityTrash();

  assertEqual(requests[0].url, '/api/characters/trash', 'entity trash asks its own endpoint');
  var rendered = rows();
  assertEqual(rendered.length, 1, 'the trashed character is listed');
  assertEqual(rendered[0].querySelector('img').getAttribute('src'), '/assets/characters/alice.png',
    'entity thumbnail resolves through assetUrl');
  assertEqual(textOf(rendered[0].querySelector('.row-title')), 'Alice', 'the character is named');
  assert(!rendered[0].querySelector('.row-meta'), 'a character row has no extra meta');
  var purge = buttonNamed(rendered[0], 'Delete forever');
  assert(!!purge, 'the character row can be purged');
  assert(!!purge.querySelector('svg'), 'character purge uses the trash icon');

  var checkbox = h.makeElement('input');
  checkbox.id = 'restore_chats_cb';
  checkbox.checked = true;
  doc._body.appendChild(checkbox);

  window.restoreEntity({ dataset: { id: 'char-1' } });
  assertEqual(confirms.length, 1, 'character restore opens the restore dialog');
  confirms[0].cb();
  await tick();
  await tick();

  var post = requests.filter(function (r) {
    return r.url === '/api/characters/char-1/restore?restore_chats=true' && r.method === 'POST';
  });
  assertEqual(post.length, 1, 'the dialog choice reaches the restore endpoint');
  assertIncludes(changedResources.join(','), 'characters', 'the character surfaces are invalidated');
  checkbox.remove();
}

(async function () {
  var steps = [
    chatTrashRendersRowsAndAssetUrls,
    chatTrashEmptyState,
    chatRestoreRefreshesChatList,
    chatHardDeleteConfirmsThenReloads,
    entityTrashUsesAssetUrlAndRestoreDialog,
  ];
  for (var i = 0; i < steps.length; i++) {
    try {
      await steps[i]();
    } catch (e) {
      assert(false, steps[i].name + ' threw: ' + e.stack);
    }
  }
  h.printSummary();
})();
