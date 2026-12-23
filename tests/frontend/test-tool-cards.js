// Chat tool cards: chips toggle their card in place, opening order never
// reorders the stack, and the strip's collapse verb closes everything.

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
eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'messages', 'tool-cards.js'), 'utf8'));

var unpins = 0;
window.ChatScroll = { unpin: function () { unpins++; } };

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
function visibleIndexes() {
  var out = [];
  var all = group.querySelectorAll('[data-ui="tool-card"]');
  for (var i = 0; i < all.length; i++) {
    if (!all[i].classList.contains('hidden')) out.push(all[i].dataset.toolIndex);
  }
  return out.join(',');
}

(function () {
  window.actionToggleToolCard(chips[0]);
  window.actionToggleToolCard(chips[2]);
  assertEqual(visibleIndexes(), '0,2', 'first and last open and stack together');
  assertEqual(unpins, 2, 'opening cards in an older turn leaves the bottom alone');
  assert(group.classList.contains('has-open'), 'the cards region opens');
  assert(!group.querySelector('[data-ui="tool-collapse-all"]').classList.contains('hidden'),
    'collapse all appears once a card is open');
  assert(chips[0].classList.contains('active') && chips[2].classList.contains('active'),
    'open chips read as active');


  window.actionToggleToolCard(chips[1]);
  assertEqual(visibleIndexes(), '0,1,2', 'opening the middle slots it between in call order');

  window.actionToggleToolCard(chips[1]);
  assertEqual(visibleIndexes(), '0,2', 'closing the middle leaves the others in call order');

  window.actionCloseToolCard(cards[0].querySelector('[data-ui="tool-card-head"]'));
  assertEqual(visibleIndexes(), '2', 'clicking a card header closes only its card');

  var footer = group.querySelector('[data-ui="tool-footer"]');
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
  assert(!footer.querySelector('[data-ui="tool-collapse-all"]').classList.contains('hidden'),
    'the bottom close-all remains available');

  window.actionCollapseToolCards(group.querySelector('[data-ui="tool-collapse-all"]'));
  assertEqual(visibleIndexes(), '', 'collapse all closes every card');
  assert(!group.classList.contains('has-open'), 'the empty cards region folds away');
  assert(group.querySelector('[data-ui="tool-collapse-all"]').classList.contains('hidden'),
    'collapse all hides when nothing is open');
  assert(!chips[2].classList.contains('active'), 'closed chips clear their active state');
})();

h.printSummary();
