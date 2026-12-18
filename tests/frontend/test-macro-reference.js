// Tests for the Macro Reference modal script: data mapping, filtering,
// clipboard copy with fallback, openMacroHelp safety and idempotent reload.
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual, assertDeepEqual = h.assertDeepEqual;

var path = require('path');
var fs = require('fs');

var partialPath = path.join(__dirname, '..', '..', 'partials', 'modals', 'macro-reference.html');
var partial = fs.readFileSync(partialPath, 'utf8');

function extractScript(html) {
  var match = html.match(/<script>([\s\S]*?)<\/script>/);
  assert(!!match, 'the partial ships its inline script');
  return match[1];
}

function bindData(script, macros, tokens) {
  return script
    .replace(/\{\{\s*macro_definitions\s*\|\s*tojson\s*\}\}/, JSON.stringify(macros))
    .replace(/\{\{\s*special_tokens\s*\|\s*tojson\s*\}\}/, JSON.stringify(tokens));
}

var baseMacros = {
  char: { description: 'Display name', source: 'character card' },
  user: { description: 'Your display name', source: 'persona' },
};
var baseTokens = [
  { syntax: '{{if condition}}...{{else}}...{{/if}}', description: 'Branch on a condition' },
  { syntax: '{{trim}}', description: 'Remove this line' },
];

var doc = h.createMockDocument();
var copiedFallback = [];
var execCopyResult = true;
doc.execCommand = function () {
  copiedFallback.push(doc.body.children[doc.body.children.length - 1].value);
  return execCopyResult;
};
var realCreateElement = doc.createElement;
doc.createElement = function (tag) {
  var el = realCreateElement(tag);
  el.select = function () {};
  return el;
};
doc.body.removeChild = function (child) { child.remove(); return child; };

global.window = global;
global.document = doc;
global.setTimeout = function (fn) { fn(); return 0; };

var openedModal = null;
global.openModal = function (id) { openedModal = id; };

var toasts = [];
global.showInfoToast = function (msg) { toasts.push({ kind: 'info', msg: msg }); };
global.showErrorToast = function (msg) { toasts.push({ kind: 'error', msg: msg }); };

var clipboardCalls = [];
var clipboardShouldFail = false;
Object.defineProperty(global, 'navigator', {
  configurable: true,
  value: {
    clipboard: {
      writeText: function (text) {
        clipboardCalls.push(text);
        return clipboardShouldFail ? Promise.reject(new Error('denied')) : Promise.resolve();
      },
    },
  },
});

var script = extractScript(partial);
var bindable = bindData(script, baseMacros, baseTokens);
eval(bindable);

// ── data mapping builds copyable syntax and readable source badges ──
(function () {
  var state = window.macroHelp();
  assertEqual(state.macros.length, 2, 'every macro definition becomes a row');
  assertEqual(state.macros[0].syntax, '{{char}}', 'macro syntax is wrapped in braces');
  assertEqual(state.macros[0].source, 'character card', 'raw source is kept for filtering');
  assertEqual(state.macros[0].badge, 'character', 'character card source gets a compact badge');
  assertEqual(state.macros[1].badge, 'persona', 'persona source gets its own badge');
  assertEqual(state.tokens.length, 2, 'every special token becomes a row');
  assertEqual(state.tokens[0].badge, 'token', 'special tokens carry a token badge');
  assertEqual(state.totalCount, 4, 'the total count covers macros and tokens');
  assertEqual(state.matchCount, 4, 'an empty query matches everything');
})();

// ── filtering searches syntax, description and source ──
(function () {
  var state = window.macroHelp();
  state.query = 'card';
  assertDeepEqual(
    state.filteredMacros.map(function (m) { return m.syntax; }),
    ['{{char}}'],
    'source text is searchable',
  );
  assertEqual(state.filteredTokens.length, 0, 'source filtering drops non-matching tokens');
  assertEqual(state.matchCount, 1, 'match count follows the filter');

  state.query = '{{trim}}';
  assertDeepEqual(
    state.filteredTokens.map(function (t) { return t.syntax; }),
    ['{{trim}}'],
    'syntax is searchable',
  );
  assertEqual(state.filteredMacros.length, 0, 'syntax filter drops non-matching macros');

  state.query = 'condition';
  assertEqual(state.filteredTokens.length, 1, 'description is searchable');
  assertEqual(state.matchCount, 1, 'match count counts only matching tokens');

  state.query = 'nothing-here';
  assertEqual(state.matchCount, 0, 'a miss reports zero matches');
})();

// ── copying uses the clipboard and confirms with an info toast ──
(function () {
  var state = window.macroHelp();
  state.copy('{{char}}');
  return Promise.resolve().then(function () {
    assertDeepEqual(clipboardCalls, ['{{char}}'], 'the clicked syntax goes to the clipboard');
    assertEqual(toasts.length, 1, 'copy fires one confirmation toast');
    assertEqual(toasts[0].kind, 'info', 'the confirmation is an info toast');
  });
})().then(function () {
  // ── clipboard rejection falls back to execCommand ──
  clipboardShouldFail = true;
  execCopyResult = true;
  clipboardCalls.length = 0;
  toasts.length = 0;
  var state = window.macroHelp();
  state.copy('{{trim}}');
  return Promise.resolve().then(function () { return Promise.resolve(); }).then(function () {
    assertEqual(clipboardCalls.length, 1, 'clipboard rejection is observed');
    assertDeepEqual(copiedFallback, ['{{trim}}'], 'fallback copies the syntax through a textarea');
    assertEqual(toasts.length, 1, 'fallback success still confirms');
  });
}).then(function () {
  // ── fallback failure reports an error toast ──
  clipboardShouldFail = false;
  execCopyResult = false;
  copiedFallback.length = 0;
  toasts.length = 0;
  delete navigator.clipboard;
  var state = window.macroHelp();
  state.copy('{{user}}');
  assertDeepEqual(copiedFallback, ['{{user}}'], 'fallback attempts the copy without clipboard');
  assertEqual(toasts.length, 1, 'failed copy fires an error toast');
  assertEqual(toasts[0].kind, 'error', 'the failed copy is reported as an error');
  return true;
}).then(function () {
  // ── openMacroHelp opens the modal and focuses the search field ──
  var focused = false;
  var input = { focus: function () { focused = true; } };
  var realQuery = doc.querySelector;
  doc.querySelector = function (sel) {
    if (sel === '#macro-help-modal input') return input;
    return realQuery.call(doc, sel);
  };
  window.openMacroHelp();
  assertEqual(openedModal, 'macro-help-modal', 'openMacroHelp opens the macro reference modal');
  assert(focused, 'openMacroHelp focuses the search field');

  // Missing modal: neither openModal nor querySelector finds anything, no throw.
  openedModal = null;
  doc.querySelector = function () { return null; };
  window.openMacroHelp();
  assertEqual(openedModal, 'macro-help-modal', 'openMacroHelp still asks to open the modal');
  doc.querySelector = realQuery;
  return true;
}).then(function () {
  // ── re-running the partial refreshes data without reinstalling globals ──
  var helpRef = window.macroHelp;
  var openRef = window.openMacroHelp;
  var updatedTokens = baseTokens.concat({ syntax: '{{#if x}}...{{/if}}', description: 'Verbatim branch' });
  eval(bindData(script, baseMacros, updatedTokens));
  assert(window.macroHelp === helpRef, 'reloading the partial reuses the installed helpers');
  assert(window.openMacroHelp === openRef, 'reloading the partial reuses openMacroHelp');
  assertEqual(window.macroHelp().tokens.length, 3, 'reloaded data reaches the modal state');
  h.printSummary();
}).catch(function (err) {
  console.error(err);
  process.exit(1);
});
