// Tests for editor-highlight.js — pure highlighter output, escaping, macro
// balance, XML tag validation, line-end markers and textarea attachment.

var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual;
var fs = require('fs');
var path = require('path');

var env = h.setupBrowserGlobals(global);
var doc = env.document;
var body = doc.body;

var earlyParent = h.makeElement('div');
var earlyTa = h.makeElement('textarea');
earlyTa.id = 'block-modal-textarea';
earlyTa.classList.add('field');
earlyTa.classList.add('sized');
earlyTa.classList.add('msg-block-text');
earlyParent.appendChild(earlyTa);
body.appendChild(earlyParent);

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'utils', 'editor-highlight.js'), 'utf8'));

var EH = window.EditorHighlight;

function hasClass(html, cls) {
  var tree = h.parseHtmlTree(html);
  return tree.querySelectorAll('.' + cls).length > 0;
}

function countClass(html, cls) {
  var tree = h.parseHtmlTree(html);
  return tree.querySelectorAll('.' + cls).length;
}

// ── Markdown ──

assert(hasClass(EH.highlight('# Heading'), 'ed-heading'), 'heading marker highlighted');
assert(hasClass(EH.highlight('## Sub'), 'ed-heading'), 'level-two heading highlighted');
assert(hasClass(EH.highlight('**bold**'), 'ed-bold'), 'bold emphasis highlighted');
assert(hasClass(EH.highlight('__bold__'), 'ed-bold'), 'underscore bold highlighted');
assert(hasClass(EH.highlight('*italic*'), 'ed-italic'), 'italic emphasis highlighted');
assert(hasClass(EH.highlight('_italic_'), 'ed-italic'), 'underscore italic highlighted');
assert(!hasClass(EH.highlight('foo_bar_baz'), 'ed-emphasis'), 'intraword underscores stay text');
assert(hasClass(EH.highlight('`inline <code>`'), 'ed-inline'), 'inline code highlighted');
assert(!hasClass(EH.highlight('`<div>`'), 'ed-tag'), 'markup inside inline code is not a tag');
assert(hasClass(EH.highlight('```js\n<div>x</div>\n```'), 'ed-fenced'), 'fenced code highlighted');
assert(!hasClass(EH.highlight('```js\n<div>x</div>\n```'), 'ed-tag'), 'markup inside fenced code is not a tag');
assert(hasClass(EH.highlight('> quoted'), 'ed-quote'), 'blockquote marker highlighted');
assert(hasClass(EH.highlight('- item'), 'ed-list'), 'unordered list marker highlighted');
assert(hasClass(EH.highlight('1. item'), 'ed-list'), 'ordered list marker highlighted');
assert(hasClass(EH.highlight('[label](https://example.com)'), 'ed-link'), 'link highlighted');

// ── XML / HTML ──

var xmlSample = '<div class="a">hi</div><br/><!-- note --><![CDATA[raw]]><?xml version="1.0"?>';
assert(hasClass(EH.highlight(xmlSample), 'ed-tag'), 'real tags highlighted');
assert(hasClass(EH.highlight(xmlSample), 'ed-comment'), 'XML comment highlighted');
assert(hasClass(EH.highlight(xmlSample), 'ed-cdata'), 'CDATA highlighted');
assert(hasClass(EH.highlight(xmlSample), 'ed-pi'), 'processing instruction highlighted');

assert(!hasClass(EH.highlight('HP < 10'), 'ed-tag'), 'less-than number is not a tag');
assert(!hasClass(EH.highlight('a <b and c > d'), 'ed-tag'), 'prose with angle brackets is not a tag');
assert(!hasClass(EH.highlight('x < 3 and y > 4'), 'ed-tag'), 'comparisons are not tags');
assert(hasClass(EH.highlight('<b>bold</b>'), 'ed-tag'), 'real inline tag still highlighted');

// ── Macros ──

assert(hasClass(EH.highlight('{{getvar::x}}'), 'ed-macro'), 'macro highlighted');
assertEqual(countClass(EH.highlight('{{getvar::x}}'), 'ed-macro'), 1, 'simple macro is one token');
assertEqual(countClass(EH.highlight('{{if {{getvar::x}}}}'), 'ed-macro'), 1, 'nested macro is one balanced token');
assertEqual(countClass(EH.highlight('{{if {{getvar::x}}}}'), 'ed-macro-unclosed'), 0, 'balanced nested macro is not danger');
assert(countClass(EH.highlight('{{if {{getvar::x}}'), 'ed-macro-unclosed') > 0, 'unbalanced nested macro is danger');
assert(hasClass(EH.highlight('hello {{unclosed'), 'ed-macro-unclosed'), 'unclosed macro is danger');
assertEqual(countClass(EH.highlight('hello {{unclosed'), 'ed-macro'), 0, 'unclosed macro is not accent');

// ── Escaping ──

var xss = EH.highlight('<script>alert(1)</script>');
assert(xss.indexOf('<script') === -1, 'tag markup is escaped, not raw HTML');
assert(xss.indexOf('&lt;script&gt;') !== -1, 'escaped tag text is present');
var img = EH.highlight('<img src=x onerror=alert(1)>');
assert(img.indexOf('<img') === -1, 'void tag markup is escaped');
assert(img.indexOf('&lt;img') !== -1, 'void tag text is escaped');
var macroXss = EH.highlight('{{<script>}}');
assert(macroXss.indexOf('<script') === -1, 'macro content is escaped');
assert(macroXss.indexOf('&lt;script&gt;') !== -1, 'macro content is present escaped');
var amp = EH.highlight('a & b');
assert(amp.indexOf('a &amp; b') !== -1, 'plain ampersands are escaped');

// ── End-of-line markers ──

assertEqual(EH.highlight(''), '', 'empty text has no mirror content');
assertEqual(countClass(EH.highlight('one\ntwo'), 'ed-eol'), 2, 'one marker per line');
assertEqual(countClass(EH.highlight('one\n'), 'ed-eol'), 2, 'trailing newline gets an empty line marker');
assert(EH.highlight('one\ntwo').indexOf('↵') !== -1, 'marker glyph present');

// ── Textarea attachment ──

assertEqual(doc.querySelectorAll('.editor-mirror').length, 1, 'static textarea auto-attached once');
assert(earlyTa.classList.contains('editor-input'), 'textarea marked as editor input');
assert(earlyParent.classList.contains('editor-host'), 'parent becomes positioning host');
var earlyMirror = doc.querySelectorAll('.editor-mirror')[0];
assertEqual(earlyMirror.getAttribute('aria-hidden'), 'true', 'mirror is hidden from assistive tech');
assert(earlyMirror.parentNode === earlyParent, 'mirror is a sibling in the same parent');
assert(earlyParent.children.indexOf(earlyMirror) === earlyParent.children.indexOf(earlyTa) + 1, 'mirror follows textarea');

EH.attach(earlyTa);
assertEqual(doc.querySelectorAll('.editor-mirror').length, 1, 're-attaching does not duplicate the mirror');

earlyTa.value = 'Hi {{name}}';
EH.refresh(earlyTa);
assertEqual(countClass(earlyMirror.innerHTML, 'ed-macro'), 1, 'refresh mirrors highlighted value');
assert(earlyMirror.innerHTML.indexOf('ed-eol') !== -1, 'mirror includes line-end marker');

earlyTa.value = '<script>alert(1)</script>';
EH.refresh(earlyTa);
assert(earlyMirror.innerHTML.indexOf('<script') === -1, 'mirrored value is escaped');

var dynParent = h.makeElement('div');
var dynTa = h.makeElement('textarea');
dynTa.classList.add('field');
dynTa.classList.add('msg-block-text');
dynParent.appendChild(dynTa);
body.appendChild(dynParent);
EH.attachAll();
assertEqual(doc.querySelectorAll('.editor-mirror').length, 2, 'attachAll picks up a dynamically added textarea');
assert(dynTa.classList.contains('editor-input'), 'dynamic textarea marked');

var charParent = h.makeElement('div');
var charTa = h.makeElement('textarea');
charTa.dataset.ui = 'char-block-content';
charParent.appendChild(charTa);
body.appendChild(charParent);
EH.attachAll();
assertEqual(doc.querySelectorAll('.editor-mirror').length, 3, 'char-block textarea auto-attaches');
assert(charTa.classList.contains('editor-input'), 'char-block textarea marked');

EH.attachAll();
assertEqual(doc.querySelectorAll('.editor-mirror').length, 3, 'attachAll is idempotent');

// ── Offsets and cosmetic spellcheck masking ──

var offsetTree = h.parseHtmlTree(EH.highlight('Hi {{name}} and <b>x</b>'));
var macroSpan = offsetTree.querySelector('.ed-macro');
assertEqual(macroSpan.getAttribute('data-start'), '3', 'macro span carries raw start offset');
assertEqual(macroSpan.getAttribute('data-end'), '11', 'macro span carries raw end offset');
var tagSpan = offsetTree.querySelector('.ed-tag');
assertEqual(tagSpan.getAttribute('data-start'), '16', 'tag span carries raw start offset');
assertEqual(tagSpan.getAttribute('data-end'), '19', 'tag span carries raw end offset');

var multilineTree = h.parseHtmlTree(EH.highlight('<!-- line1\nline2 -->'));
var commentSpans = multilineTree.querySelectorAll('.ed-comment');
assertEqual(commentSpans.length, 2, 'multiline comment renders one fragment per line');
assertEqual(commentSpans[0].getAttribute('data-start'), '0', 'first line fragment start offset');
assertEqual(commentSpans[0].getAttribute('data-end'), '10', 'first line fragment end offset');
assertEqual(commentSpans[1].getAttribute('data-start'), '11', 'second line fragment start offset');
assertEqual(commentSpans[1].getAttribute('data-end'), '20', 'second line fragment end offset');

var xmlTree = h.parseHtmlTree(EH.highlight('<div class="a">hi</div><!-- note --><![CDATA[raw]]><?xml version="1.0"?>'));
assert(xmlTree.querySelector('.ed-tag') && xmlTree.querySelector('.ed-comment') &&
  xmlTree.querySelector('.ed-cdata') && xmlTree.querySelector('.ed-pi'), 'XML tokens rendered');
assertEqual(xmlTree.querySelectorAll('.ed-markup').length, xmlTree.querySelectorAll('.ed-tag').length + xmlTree.querySelectorAll('.ed-comment').length + xmlTree.querySelectorAll('.ed-cdata').length + xmlTree.querySelectorAll('.ed-pi').length, 'XML spans are marked for masking');

var plainMarkupTree = h.parseHtmlTree(EH.highlight('plain text'));
assertEqual(plainMarkupTree.querySelectorAll('.ed-markup').length, 0, 'prose is not masked');

var markdownTree = h.parseHtmlTree(EH.highlight('# Head **bold** `code` [x](http://e.co)'));
assertEqual(markdownTree.querySelectorAll('.ed-markup').length, 0, 'markdown tokens are not masked');

earlyTa.value = 'Hi {{name}} and <b>x</b>';
earlyTa.selectionStart = undefined;
earlyTa.selectionEnd = undefined;
EH.refresh(earlyTa);
var freshSpans = function (cls) { return earlyMirror.querySelectorAll(cls); };
var macroSpans = freshSpans('.ed-macro');
var allTagSpans = freshSpans('.ed-tag');
assert(macroSpans.length === 1 && allTagSpans.length === 2, 'mirror renders macro and tags');
assert(macroSpans[0].classList.contains('ed-markup'), 'macro span marked for masking');
assert(!macroSpans[0].classList.contains('ed-unmasked'), 'macro masked by default');
assert(allTagSpans[0].classList.contains('ed-markup') && !allTagSpans[0].classList.contains('ed-unmasked'), 'XML masked by default');

earlyTa.selectionStart = 4;
earlyTa.selectionEnd = 4;
EH.syncSelection(earlyTa);
assert(macroSpans[0].classList.contains('ed-unmasked'), 'caret inside macro unmasks only that span');
assert(!allTagSpans[0].classList.contains('ed-unmasked'), 'XML span stays masked when caret is elsewhere');

earlyTa.selectionStart = 0;
earlyTa.selectionEnd = 12;
EH.syncSelection(earlyTa);
assert(macroSpans[0].classList.contains('ed-unmasked'), 'drag selection overlapping macro unmasks it');
assert(!allTagSpans[0].classList.contains('ed-unmasked'), 'drag selection not overlapping XML keeps it masked');

earlyTa.selectionStart = 1;
earlyTa.selectionEnd = 1;
EH.syncSelection(earlyTa);
assert(!macroSpans[0].classList.contains('ed-unmasked'), 'moving caret away masks macro again');

doc.activeElement = earlyTa;
earlyTa.selectionStart = 4;
earlyTa.selectionEnd = 4;
EH.syncSelection(earlyTa);
assert(macroSpans[0].classList.contains('ed-unmasked'), 'focused editor unmasks the token under the caret');
doc.activeElement = null;
EH.syncSelection(earlyTa);
assert(!macroSpans[0].classList.contains('ed-unmasked'), 'blurred editor masks every token again');
delete doc.activeElement;

assert(earlyTa.getAttribute('spellcheck') !== 'false', 'spellcheck attribute is not disabled on the textarea');
assert(dynTa.getAttribute('spellcheck') !== 'false', 'dynamic textarea keeps native spellcheck');

h.printSummary();
