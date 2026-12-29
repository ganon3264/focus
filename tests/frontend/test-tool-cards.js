// Chat tool cards: chips toggle their card in place, opening order never
// reorders the stack, and the footer's collapse verb closes everything.

var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual;
var path = require('path');
var fs = require('fs');

var doc = h.createMockDocument();
doc.createDocumentFragment = function () { return h.makeElement('div'); };
global.window = global;
global.document = doc;
global.navigator = { clipboard: { writeText: function () {} } };
global.URL = { createObjectURL: function () { return 'blob:x'; } };
window.getSvgSprite = function () { return '<svg></svg>'; };
window.renderMessage = function (text) { return text; };

h.installTemplates(doc, fs.readFileSync(path.join(__dirname, 'fixtures', 'message-templates.html'), 'utf8'));

var js = function (rel) {
  return fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', rel), 'utf8');
};
eval(js('messages/message-builder.js'));
eval(js('messages/reasoning-utils.js'));
eval(js('messages/tool-cards.js'));

var unpins = 0;
window.ChatScroll = {
  unpin: function () { unpins++; },
  pin: function () {},
  follows: function () { return true; },
};

var list = doc.createElement('div');
var msg = doc.createElement('div');
msg.dataset.ui = 'message';
var next = doc.createElement('div');
next.dataset.ui = 'message';
list.appendChild(msg);
list.appendChild(next);

var group = window.buildToolCallsGroup([
  { id: 'c1', name: 'one', arguments: '{}' },
  { id: 'c2', name: 'two', arguments: '{}' },
  { id: 'c3', name: 'three', arguments: '{}' },
]);
msg.appendChild(group);

var chips = group.querySelectorAll('[data-ui="tool-chip"]');
var cards = group.querySelectorAll('[data-ui="tool-card"]');
var strip = group.querySelector('[data-ui="tool-strip"]');
var footer = group.querySelector('[data-ui="tool-footer"]');
var topClose = strip.querySelector('[data-ui="tool-collapse-all"]');
var footerClose = footer.querySelector('[data-ui="tool-collapse-all"]');

function visibleIndexes() {
  var out = [];
  var all = group.querySelectorAll('[data-ui="tool-card"]');
  for (var i = 0; i < all.length; i++) {
    if (!all[i].classList.contains('hidden')) out.push(all[i].dataset.toolIndex);
  }
  return out.join(',');
}

(function () {
  assert(topClose, 'the top strip carries a close-all control');
  assert(footerClose, 'the footer rail carries a close-all control');
  assert(topClose.classList.contains('hidden'), 'the top close-all waits hidden until a card opens');
  assert(footer.classList.contains('hidden'), 'the footer waits hidden until a card opens');

  window.actionToggleToolCard(chips[0]);
  assert(!footer.classList.contains('hidden'), 'the footer appears once a card is open');
  assert(topClose.classList.contains('hidden') && footerClose.classList.contains('hidden'),
    'close-all stays hidden while only one card is open');
  window.actionToggleToolCard(chips[2]);
  assertEqual(visibleIndexes(), '0,2', 'first and last open and stack together');
  assertEqual(unpins, 2, 'opening cards in an older turn leaves the bottom alone');
  assert(group.classList.contains('has-open'), 'the cards region opens');
  assert(!topClose.classList.contains('hidden'), 'the top close-all appears once two cards are open');
  assert(!footerClose.classList.contains('hidden'), 'the footer close-all appears once two cards are open');
  assert(chips[0].classList.contains('active') && chips[2].classList.contains('active'),
    'open chips read as active');

  window.actionToggleToolCard(chips[1]);
  assertEqual(visibleIndexes(), '0,1,2', 'opening the middle slots it between in call order');

  window.actionToggleToolCard(chips[1]);
  assertEqual(visibleIndexes(), '0,2', 'closing the middle leaves the others in call order');

  window.actionCloseToolCard(cards[0].querySelector('[data-ui="tool-card-head"]'));
  assertEqual(visibleIndexes(), '2', 'clicking a card header closes only its card');

  assert(topClose.classList.contains('hidden') && footerClose.classList.contains('hidden'),
    'close-all hides again when only one card remains open');
  assert(!footer.classList.contains('hidden'), 'the bottom rail follows the open cards');
  var footerChips = footer.querySelectorAll('[data-ui="tool-chip"]');
  assertEqual(footerChips.length, 2, 'the bottom rail lists remaining closed cards');
  assertEqual(footerChips[0].dataset.toolIndex + ',' + footerChips[1].dataset.toolIndex, '0,1',
    'remaining chips stay in call order');
  window.actionToggleToolCard(footerChips[0]);
  assertEqual(visibleIndexes(), '0,2', 'opening from the bottom rail slots the card in order');
  footerChips = footer.querySelectorAll('[data-ui="tool-chip"]');
  assertEqual(footerChips.length, 1, 'the rail drops below the last open card');
  window.actionToggleToolCard(footerChips[0]);
  assertEqual(visibleIndexes(), '0,1,2', 'the last closed card opens in order from the rail');
  assertEqual(footer.querySelectorAll('[data-ui="tool-chip"]').length, 0,
    'the rail stays under the last open card with no chips left');

  window.actionCollapseToolCards(topClose);
  assertEqual(visibleIndexes(), '', 'collapse all closes every card');
  assert(!group.classList.contains('has-open'), 'the empty cards region folds away');
  assert(topClose.classList.contains('hidden'), 'the top close-all hides when nothing is open');
  assert(footer.classList.contains('hidden'), 'the footer hides when nothing is open');
  assertEqual(footer.querySelectorAll('[data-ui="tool-chip"]').length, 0,
    'the hidden footer keeps no chips');
  assert(!chips[2].classList.contains('active'), 'closed chips clear their active state');
})();

(function () {
  var container = doc.createElement('div');
  var oldMsg = doc.createElement('div');
  oldMsg.dataset.ui = 'message';
  var stub = doc.createElement('div');
  stub.dataset.ui = 'message-placeholder';
  container.appendChild(oldMsg);
  container.appendChild(stub);

  var olderGroup = window.buildToolCallsGroup([{ id: 'p1', name: 'one', arguments: '{}' }]);
  oldMsg.appendChild(olderGroup);
  unpins = 0;
  window.actionToggleToolCard(olderGroup.querySelector('[data-ui="tool-chip"]'));
  assertEqual(unpins, 1, 'opening a card in a turn followed only by placeholders unpins');

  var msg = doc.createElement('div');
  msg.dataset.ui = 'message';
  var block = doc.createElement('div');
  block.dataset.ui = 'reasoning-block';
  var content = doc.createElement('div');
  content.dataset.ui = 'reasoning-content';
  content.classList.add('hidden');
  content.classList.add('processed');
  block.appendChild(content);
  msg.appendChild(block);
  var btn = doc.createElement('button');
  btn.dataset.ui = 'reasoning-toggle-btn';
  msg.appendChild(btn);

  var reasoningList = doc.createElement('div');
  var tailStub = doc.createElement('div');
  tailStub.dataset.ui = 'message-placeholder';
  reasoningList.appendChild(msg);
  reasoningList.appendChild(tailStub);
  unpins = 0;
  window.toggleReasoning(btn);
  assertEqual(unpins, 1, 'unfolding reasoning in a turn followed only by placeholders unpins');
})();

(function () {
  var g = window.buildToolCallsGroup([
    { id: 'short', name: 'read_file', arguments: '{"path":"a.md"}' },
    { id: 'long', name: 'sd_image_gen', arguments: '{"prompt":"a very long prompt that will not fit"}' },
  ]);
  var chips = g.querySelectorAll('[data-ui="tool-chip"]');
  var cards = g.querySelectorAll('[data-ui="tool-card"]');
  var shortArgs = chips[0].querySelector('[data-ui="tool-chip-args"]');
  shortArgs.scrollWidth = 80;
  shortArgs.clientWidth = 80;
  var longArgs = chips[1].querySelector('[data-ui="tool-chip-args"]');
  longArgs.scrollWidth = 400;
  longArgs.clientWidth = 120;

  window.actionToggleToolCard(chips[0]);
  window.actionToggleToolCard(chips[1]);
  assert(cards[0].querySelector('[data-ui="tool-call-args"]').classList.contains('hidden'),
    'body args hide when the chip already shows them whole');
  assert(!cards[1].querySelector('[data-ui="tool-call-args"]').classList.contains('hidden'),
    'body args show when the chip truncates them');
})();

h.printSummary();
