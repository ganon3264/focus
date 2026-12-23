// Unit tests for the message tool group: chips in one strip, cards stacked in
// call order beneath it. The markup comes from the server-rendered fixture
// (fixtures/message-templates.html); builders only clone and fill.

var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual;
var path = require('path');
var fs = require('fs');

var doc = h.createMockDocument();
global.window = global;
global.document = doc;
global.navigator = { clipboard: { writeText: function () {} } };
global.URL = { createObjectURL: function () { return 'blob:x'; } };
window.getSvgSprite = function () { return '<svg></svg>'; };
window.renderMessage = function (text) { return text; };

h.installTemplates(doc, fs.readFileSync(path.join(__dirname, 'fixtures', 'message-templates.html'), 'utf8'));

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'messages', 'message-builder.js'), 'utf8'));

function build(calls) {
  var group = window.segmentBuilders.tool_calls(calls);
  return {
    group: group,
    chips: group.querySelectorAll('[data-ui="tool-chip"]'),
    cards: group.querySelectorAll('[data-ui="tool-card"]'),
  };
}

(function () {
  var built = build([
    { id: 'call-1', name: 'read_file', arguments: '{"path":"README.md"}' },
    { name: 'list_dir', arguments: '{}' },
  ]);
  assert(built.group && built.group.dataset.ui === 'tool-group', 'a tool group is built');
  assertEqual(built.chips.length, 2, 'one chip per call');
  assertEqual(built.cards.length, 2, 'one card per call');

  var chip = built.chips[0];
  var card = built.cards[0];
  assertEqual(chip.dataset.toolIndex, card.dataset.toolIndex, 'chip and card share an index');
  assertEqual(chip.querySelector('[data-ui="tool-chip-name"]').textContent, 'read_file', 'chip takes the name');
  assertEqual(chip.querySelector('[data-ui="tool-chip-args"]').textContent, '{"path":"README.md"}', 'chip takes the args');
  assertEqual(card.querySelector('[data-ui="tool-name"]').textContent, 'read_file', 'card takes the name');
  assertEqual(card.querySelector('[data-ui="tool-args"]').textContent, '{"path":"README.md"}', 'card takes the args');
  assert(!card.classList.contains('has-open'), 'cards start folded away');
  assert(card.classList.contains('hidden'), 'card body starts hidden');

  assert(chip.textContent.indexOf('@@') === -1, 'no template placeholder is left in the chip');
  assert(card.textContent.indexOf('@@') === -1, 'no template placeholder is left in the card');
})();

(function () {
  var built = build([{ id: 'call-2', name: 'list_dir', arguments: '{}' }]);
  assert(built.chips[0].querySelector('[data-ui="tool-chip-args"]') === null, 'empty args drop the chip args');
  assert(built.cards[0].querySelector('[data-ui="tool-args"]') === null, 'empty args drop the card args');
})();

(function () {
  var built = build([{ id: 'call-3', name: 'read_file', arguments: { path: 'a.txt' } }]);
  assertEqual(built.chips[0].querySelector('[data-ui="tool-chip-args"]').textContent, '{"path":"a.txt"}',
    'object args are stringified in the chip');
  assertEqual(built.cards[0].querySelector('[data-ui="tool-args"]').textContent, '{"path":"a.txt"}',
    'object args are stringified in the card');
})();

(function () {
  var built = build([{ id: 'call-4', name: 'read_file', arguments: '{"path":"a.txt"}' }]);
  window.updateToolCallCard(built.group, 'call-4', 'hello', false, null);
  var body = built.cards[0].querySelector('[data-ui="tool-result-body"]');
  assertEqual(body.querySelector('pre').textContent, 'hello', 'the result lands in the card');

  window.updateToolCallCard(built.group, 'call-4', 'oops', true, '/img/b.png');
  assertEqual(body.querySelector('pre').textContent, '(error) oops', 'error results are marked');
  assertEqual(body.querySelector('img').src, '/img/b.png', 'a late image lands');
})();

(function () {
  var group = window.buildToolGroup();
  var result = window.appendToolReasoningToGroup(group, 2);
  assert(result && result.card, 'a reasoning card is appended to the group');
  assertEqual(group.querySelectorAll('[data-ui="tool-chip"]').length, 1, 'reasoning gets a chip');
  assertEqual(result.card.getAttribute('data-think-id'), '2', 'the card keeps its think id');
  assert(result.card.querySelector('[data-ui~="reasoning-content"]') === result.content,
    'the reasoning body hook is exposed for streaming');
})();

h.printSummary();
