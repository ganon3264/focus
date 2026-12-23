// Unit tests for message-pruner.js — DOM virtualization
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual;
var makeElement = h.makeElement;

var path = require('path');
var fs = require('fs');

var cc = makeElement('div');
cc.className = 'chat-center';
cc.clientHeight = 800;
cc.scrollTop = 0;
cc.addEventListener = function () {};

var ml = makeElement('div');
ml.id = 'message-list';

// Add messages with getBoundingClientRect that reports positions
function addMsg(id, top, height) {
  height = height || 60;
  var msg = makeElement('div');
  msg.style = {};
  msg.id = id;
  msg.dataset.ui = 'message';
  msg.getBoundingClientRect = function () {
    return { top: top, bottom: top + height, left: 0, right: 0, width: 400, height: height };
  };
  msg.offsetHeight = height;
  msg.outerHTML = '<div id="' + id + '" class="message" data-ui="message">content</div>';
  msg.replaceWith = function (newEl) {
    var parent = msg.parent;
    if (parent) {
      var idx = parent.children.indexOf(msg);
      if (idx >= 0) parent.children.splice(idx, 1, newEl);
      newEl.parent = parent;
    }
  };
  ml.appendChild(msg);
  return msg;
}
var msg1 = addMsg('msg-1', 0);    // visible (top 0-60)
var msg2 = addMsg('msg-2', 200);  // visible (200-260)
var msg3 = addMsg('msg-3', 900);  // below fold, should prune

var doc = h.createMockDocument();
// Override createElement to add missing browser APIs
doc.createElement = function (tag) {
  var el = h.makeElement(tag);
  el.style = {};
  // A browser reports the box height of a fixed-height stub; the mock has to
  // derive it from the inline style.
  Object.defineProperty(el, 'offsetHeight', {
    configurable: true,
    get: function () { return parseInt(this.style.height, 10) || 0; },
  });
  el.replaceWith = function (newEl) {
    var parent = el.parent;
    if (parent) {
      var idx = parent.children.indexOf(el);
      if (idx >= 0) parent.children.splice(idx, 1, newEl);
      newEl.parent = parent;
    }
  };
  el.outerHTML = el.innerHTML ? '<' + el.tagName.toLowerCase() + '>' + el.innerHTML + '</' + el.tagName.toLowerCase() + '>' : '<' + el.tagName.toLowerCase() + '></' + el.tagName.toLowerCase() + '>';
  return el;
};
doc._body.appendChild(cc);
cc.appendChild(ml);
var _origQuerySelector = doc.querySelector;
doc.getElementById = function (id) {
  if (id === 'message-list') return ml;
  return null;
};
doc.querySelector = function (sel) {
  if (sel === '[data-ui="chat-center"]') return cc;
  return _origQuerySelector(sel);
};
doc.body = doc._body;
doc.body.addEventListener = function () {};
doc.addEventListener = function () {};

global.window = global;
global.window.addEventListener = function () {};
global.document = doc;
global.requestAnimationFrame = function (fn) { fn(); };
global.htmx = { process: function () {} };
global.syncReasoningButtons = function () {};
global.Generation = { streamingId: function () { return global._streamingMessageId || null; } };
global.Map = Map;

var roObservers = [];
global.ResizeObserver = function (cb) {
  this.cb = cb;
  this.observe = function () {};
  this.disconnect = function () {};
  roObservers.push(this);
};

// Load identity module first — pruner routes all id translation through it.
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'messages', 'message-identity.js'), 'utf8'));

// Load module (IIFE, exports window.pruneMessages, _isMessagePruned, _unpruneMessage)
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'messages', 'message-pruner.js'), 'utf8'));

// ── schedule prunes messages outside viewport ──
(function () {
  // msg3 at top=900 is below the viewport (800 + 1*800 buffer = 1600)
  // Viewport = 0-800, buffer = 800, so everything outside -800 to 1600 is pruned
  // msg1: 0-60 (inside), msg2: 200-260 (inside), msg3: 900-960 (inside with buffer 1600)
  // Actually: topBound = 0 - 800 = -800, botBound = 0 + 800 + 800 = 1600
  // msg3 is at 900-960 which is within bounds, so nothing should be pruned
  window.pruneMessages();
  var phs = ml.querySelectorAll('[data-ui="message-placeholder"]');
  assertEqual(phs.length, 0, 'no pruning when all messages in range');
})();

// ── message far below viewport gets pruned ──
(function () {
  var msgFar = addMsg('msg-far', 5000, 137);
  window.pruneMessages();
  var ph = ml.querySelector('[data-ui="message-placeholder"][data-msg-id="msg-far"]');
  assert(!!ph, 'far message pruned to placeholder');
  assertEqual(ph.offsetHeight, msgFar.offsetHeight, 'placeholder keeps the replaced height');
})();

// ── _unpruneMessage restores a pruned message ──
(function () {
  var ph = ml.querySelector('[data-ui="message-placeholder"][data-msg-id="msg-far"]');
  assert(!!ph, 'placeholder exists before unprune');
  var restored = window._unpruneMessage('msg-far');
  assert(!!restored, '_unpruneMessage returns restored element');
  assertEqual(restored.id, 'msg-far', 'restored element has correct id');
  assert(!ml.querySelector('[data-ui="message-placeholder"][data-msg-id="msg-far"]'),
    'the placeholder is gone once the message is back');
})();

// ── streaming message excluded from pruning ──
(function () {
  var msgStream = addMsg('msg-stream', 10000, 44);
  global._streamingMessageId = 'msg-stream';
  window.pruneMessages();
  assertEqual(ml.querySelectorAll('[data-ui="message-placeholder"][data-msg-id="msg-stream"]').length, 0,
    'the streaming message is not replaced by a placeholder');
  assert(msgStream.parent === ml, 'the streaming message stays in the list');
  global._streamingMessageId = null;
  msgStream.remove();
})();

// ── _unpruneMessage with no placeholder returns null ──
(function () {
  var result = window._unpruneMessage('nonexistent');
  assertEqual(result, null, '_unpruneMessage on unknown returns null');
})();

// ── pruneMessages safe with missing DOM elements ──
(function () {
  // Remove message-list to simulate missing element
  var origGetById = doc.getElementById;
  doc.getElementById = function () { return null; };
  try {
    window.pruneMessages();
    assert(true, 'pruneMessages does not throw when message-list missing');
  } catch (e) {
    assert(false, 'pruneMessages threw: ' + e.message);
  }
  doc.getElementById = origGetById;
})();

// ── restore clears the pruned state ──
(function () {
  addMsg('msg-prune-test', 9999, 80);
  window.pruneMessages();
  assert(!!ml.querySelector('[data-ui="message-placeholder"][data-msg-id="msg-prune-test"]'),
    'the pruned message is a placeholder');
  assert(window._isMessagePruned('msg-prune-test'), 'the pruned state is recorded');
  var restored = window._unpruneMessage('msg-prune-test');
  assertEqual(restored && restored.id, 'msg-prune-test', 'restore brings the message back');
  assert(!window._isMessagePruned('msg-prune-test'), 'restore clears the pruned state');
})();

// ── placeholders use bare ids (the DOM `message-` prefix is stripped) ──
(function () {
  var msgBare = addMsg('message-bare-test', 99999);
  window.pruneMessages();
  var ph = ml.querySelector('[data-ui="message-placeholder"][data-msg-id="bare-test"]');
  assert(!!ph, 'placeholder data-msg-id is the bare message id');
  var restored = window._unpruneMessage('bare-test');
  assert(!!restored && restored.id === 'message-bare-test', 'unprune restores the prefixed DOM node');
})();

// ── _forgetPruned drops a stale entry without touching the DOM ──
(function () {
  addMsg('message-forget-test', 88888);
  window.pruneMessages();
  assert(window._isMessagePruned('forget-test'), 'forget-test is pruned');
  window._forgetPruned('forget-test');
  assert(!window._isMessagePruned('forget-test'), '_forgetPruned drops the entry');
  assert(!!ml.querySelector('[data-ui="message-placeholder"][data-msg-id="forget-test"]'),
    '_forgetPruned leaves the placeholder in the DOM');
})();

// ── restore applies delete-mode chrome through the hook ──
(function () {
  var hookedMsg = null;
  global.applyDeleteModeToNode = function (msg) { hookedMsg = msg; };

  addMsg('message-hook-test', 66666);
  window.pruneMessages();
  assert(!!ml.querySelector('[data-ui="message-placeholder"][data-msg-id="hook-test"]'),
    'hook-test is pruned');

  var restored = window._unpruneMessage('hook-test');
  assert(!!hookedMsg && hookedMsg === restored, 'restore calls applyDeleteModeToNode on the node');

  delete global.applyDeleteModeToNode;
})();

// ── resizing the list re-restores messages without a scroll ──
(function () {
  addMsg('message-resize-test', 5000, 90);
  window.pruneMessages();
  var ph = ml.querySelector('[data-ui="message-placeholder"][data-msg-id="resize-test"]');
  assert(!!ph, 'resize-test starts pruned');
  // Folding a reasoning block shrinks the list and moves this row back into view.
  ph.getBoundingClientRect = function () {
    return { top: 100, bottom: 190, left: 0, right: 0, width: 400, height: 90 };
  };
  roObservers[roObservers.length - 1].cb();
  assert(!ml.querySelector('[data-ui="message-placeholder"][data-msg-id="resize-test"]'),
    'list resize restores in-view messages without a scroll');
})();

// ── Result ──
h.printSummary();
