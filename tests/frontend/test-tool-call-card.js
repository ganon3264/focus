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

window.syncStreamingView = function () {};
window.requestAnimationFrame = function () { return 1; };
window.cancelAnimationFrame = function () {};
window._updateReasoningButton = function () {};
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'messages', 'stream-events.js'), 'utf8'));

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
  assert(card.querySelector('[data-ui="tool-args"]') === null, 'card header carries no args');
  assertEqual(card.querySelector('[data-ui="tool-call-args"]').textContent, '{"path":"README.md"}',
    'expanded card body carries the full args');
  assert(!card.classList.contains('has-open'), 'cards start folded away');
  assert(card.classList.contains('hidden'), 'card body starts hidden');

  assert(chip.textContent.indexOf('@@') === -1, 'no template placeholder is left in the chip');
  assert(card.textContent.indexOf('@@') === -1, 'no template placeholder is left in the card');
})();

(function () {
  var built = build([{ id: 'call-2', name: 'list_dir', arguments: '{}' }]);
  assert(built.chips[0].querySelector('[data-ui="tool-chip-args"]') === null, 'empty args drop the chip args');
  assert(built.cards[0].querySelector('[data-ui="tool-call-args"]') === null, 'empty args drop the full args block');
})();

(function () {
  var built = build([{ id: 'call-3', name: 'read_file', arguments: { path: 'a.txt' } }]);
  assertEqual(built.chips[0].querySelector('[data-ui="tool-chip-args"]').textContent, '{"path":"a.txt"}',
    'object args are stringified in the chip');
  assertEqual(built.cards[0].querySelector('[data-ui="tool-call-args"]').textContent, '{"path":"a.txt"}',
    'object args are stringified in the full args block');
})();

(function () {
  var built = build([{ id: 'call-4', name: 'read_file', arguments: '{"path":"a.txt"}' }]);
  window.updateToolCallCard(built.group, 'call-4', 'hello', false, null);
  var body = built.cards[0].querySelector('[data-ui="tool-result-body"]');
  var pre = body.querySelector('pre');
  assertEqual(pre.textContent, 'hello', 'the result lands in the card');
  assert(!pre.classList.contains('tool-error'), 'a successful result is not marked as an error');

  window.updateToolCallCard(built.group, 'call-4', 'oops', true, '/img/b.png');
  assertEqual(pre.textContent, '(error) oops', 'error results are marked');
  assert(pre.classList.contains('tool-error'), 'errors carry the tool-error class');
  assertEqual(pre.style.color, undefined, 'error colour is not written inline');
  var img = body.querySelector('img');
  assertEqual(img.src, '/img/b.png', 'a late image lands');
  assertEqual(img.style.display, undefined, 'image visibility is not written inline');

  window.updateToolCallCard(built.group, 'call-4', 'fixed', false, null);
  assertEqual(pre.textContent, 'fixed', 'a later success replaces the result');
  assert(!pre.classList.contains('tool-error'), 'a later success clears the error class');
})();

(function () {
  var built = build([
    {
      id: 'call-5',
      function: { name: 'read_file', arguments: '{"path":"a.txt"}' },
      result: '  hello  ',
      image_data: '/img/a.png',
    },
    {
      id: 'call-6',
      function: { name: 'grep', arguments: '{}' },
      result: 0,
      image_url: '/img/b.png',
    },
  ]);
  assertEqual(built.cards[0].dataset.callId, 'call-5', 'a segment-shaped call keeps its id');
  var body0 = built.cards[0].querySelector('[data-ui="tool-result-body"]');
  var body1 = built.cards[1].querySelector('[data-ui="tool-result-body"]');
  assertEqual(body0.querySelector('pre').textContent, 'hello',
    'a pre-recorded result is trimmed into the card');
  assertEqual(body0.querySelector('img').src, '/img/a.png', 'image_data fills the card image');
  assertEqual(body1.querySelector('pre').textContent, '0', 'a zero result is preserved as text');
  assertEqual(body1.querySelector('img').src, '/img/b.png', 'image_url fills the card image');
})();

(function () {
  var asst = h.makeElement('div');
  asst.dataset.ui = 'message';
  var body = h.makeElement('div');
  body.dataset.ui = 'message-body';
  asst.appendChild(body);
  var state = new window.StreamState('chat-1', asst, false, null, null);

  window.dispatchStreamEvent(state, {
    type: 'tool_calls',
    calls: [{ id: 'c1', name: 'read_file', arguments: '{}' }],
  });
  assertEqual(state.segments.length, 1, 'the first tool round opens one segment');
  var group = state.segments[0].el;
  assertEqual(group.querySelectorAll('[data-ui="tool-card"]').length, 1, 'the group holds the call');

  window.dispatchStreamEvent(state, {
    type: 'tool_calls',
    calls: [{ id: 'c2', name: 'list_dir', arguments: '{}' }],
  });
  assertEqual(state.segments.length, 1, 'appending to the same group adds no duplicate segment');
  assertEqual(group.querySelectorAll('[data-ui="tool-card"]').length, 2, 'the next call joins the group');

  window.dispatchStreamEvent(state, { type: 'reasoning', text: 'think' });
  assertEqual(state.segments.length, 2, 'reasoning inside a tool round gets its own segment');
  var firstReason = state.segments[1];
  assertEqual(group.querySelectorAll('[data-ui="tool-card"]').length, 3, 'the reasoning card joins the group');

  window.dispatchStreamEvent(state, {
    type: 'tool_calls',
    calls: [{ id: 'c3', name: 'grep', arguments: '{}' }],
  });
  assertEqual(state.segments.length, 2, 'a later tool round reuses the group without duplicating state');
  assertEqual(group.querySelectorAll('[data-ui="tool-card"]').length, 4, 'the first reasoning card stays put');

  window.dispatchStreamEvent(state, { type: 'reasoning', text: 'again' });
  assertEqual(state.segments.length, 3, 'reasoning after another tool round starts a new segment');
  assertEqual(firstReason.content, 'think', 'the earlier reasoning segment is not appended to');
  assertEqual(group.querySelectorAll('[data-ui="tool-card"]').length, 5, 'a second reasoning card joins the group');

  window.dispatchStreamEvent(state, { type: 'token', text: 'answer' });
  assertEqual(state.segments.length, 4, 'text after the tool group gets its own segment');
  assertEqual(body.children[body.children.length - 1], state.segments[3].el, 'the text lands after the group');

  window.dispatchStreamEvent(state, {
    type: 'tool_calls',
    calls: [{ id: 'c4', name: 'pwd', arguments: '{}' }],
  });
  assertEqual(state.segments.length, 5, 'a tool round after text opens a new group');
  assert(state.segments[4].el !== group, 'the new tool group is distinct from the earlier one');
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
