// Unit tests for message-renderer.js — rendering pipeline
var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual;
var assertIncludes = h.assertIncludes, assertNotIncludes = h.assertNotIncludes;

var path = require('path');
var fs = require('fs');

// Browser mocks
var doc = h.createMockDocument();
// Override createElement for escapeHtml: it expects textContent setter to auto-escape
doc.createElement = function () {
  var el = h.makeElement('div');
  Object.defineProperty(el, 'textContent', {
    configurable: true,
    set: function (v) {
      el._textContent = v;
      el._innerHTML = String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    },
    get: function () { return el._textContent || ''; },
  });
  return el;
};
global.document = doc;
global.window = global;
global.navigator = { clipboard: { writeText: function () {} } };

// Simulate marked parse for common patterns
function mockMarkedParse(text) {
  if (!text) return '';
  var r = text;
  r = r.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  r = r.replace(/```(\w*)\n([\s\S]*?)```/g, '<pre><code>$2</code></pre>');
  r = r.replace(/`([^`]+)`/g, '<code>$1</code>');
  if (!r.startsWith('<')) r = '<p>' + r + '</p>';
  return r;
}
global.marked = { parse: mockMarkedParse, use: function () {} };
global.DOMPurify = { sanitize: function (h) { return h; } };
global.getSvgSprite = function (name, size) { return '<svg>' + name + '</svg>'; };

// Mock remend — identity function; remend's correctness is tested by its own suite
global.remend = function (t) { return t; };

// Load module
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'messages', 'message-renderer.js'), 'utf8'));

// ── escapeHtml ──
(function () {
  assertEqual(window.escapeHtml('<script>alert("xss")</script>'), '&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;', 'escapeHtml escapes tags and quotes');
  assertEqual(window.escapeHtml('plain text'), 'plain text', 'escapeHtml leaves plain text');
  assertEqual(window.escapeHtml(''), '', 'escapeHtml handles empty string');
  assertEqual(window.escapeHtml('a & b'), 'a &amp; b', 'escapeHtml escapes ampersands');
  assertEqual(window.escapeHtml("it's a 'test'"), 'it&#39;s a &#39;test&#39;', 'escapeHtml escapes single quotes');
  assertEqual(window.escapeHtml(null), '', 'escapeHtml handles null');
})();

// ── extractThoughtsSafely — no thoughts ──
(function () {
  var result = window.extractThoughtsSafely('Hello world');
  assertEqual(result.processed, 'Hello world', 'extractThoughts: plain text unchanged');
  assertEqual(result.thoughts.length, 0, 'extractThoughts: no thoughts extracted');
})();

// ── extractThoughtsSafely — thought_signature removal ──
(function () {
  var result = window.extractThoughtsSafely('hello <thought_signature>sig</thought_signature> world');
  assertNotIncludes(result.processed, 'sig', 'extractThoughts: thought_signature removed');
  assertNotIncludes(result.processed, '<thought_signature>', 'extractThoughts: thought_signature tag removed');
})();

// ── renderMessage — empty input ──
(function () {
  assertEqual(window.renderMessage(''), '', 'renderMessage: empty returns empty');
  assertEqual(window.renderMessage(null), '', 'renderMessage: null returns empty');
  assertEqual(window.renderMessage(undefined), '', 'renderMessage: undefined returns empty');
})();


// ── renderMessage — code block gets copy button ──
(function () {
  var html = window.renderMessage('```\ncode\n```');
  assertIncludes(html, 'copy-btn', 'renderMessage: code block gets copy-btn');
  assertIncludes(html, 'data-ui="copy-btn"', 'renderMessage: copy button carries the data-ui hook');
  assertIncludes(html, 'code', 'renderMessage: code content preserved');
})();

// ── renderMessage — external image becomes a load placeholder ──
(function () {
  var tree = h.parseHtmlTree(window.renderMessage('<img src="https://example.com/cat.png" alt="cat">'));
  var placeholder = tree.querySelectorAll('[data-ui="external-media-placeholder"]')[0];
  assert(placeholder && placeholder.dataset.src === 'https://example.com/cat.png', 'renderMessage: external image swapped for a load placeholder');
  var btn = placeholder.querySelectorAll('button')[0];
  assert(btn && btn.dataset.action === 'loadExternalMedia', 'renderMessage: placeholder carries the load action');
  assert(btn.classList.contains('btn'), 'renderMessage: load action is a button primitive');
})();

// ── Result ──
h.printSummary();
