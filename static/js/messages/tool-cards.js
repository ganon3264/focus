(function () {
  function _group(el) {
    return el.closest('[data-ui="tool-group"]');
  }

  function _strip(group) {
    return group.querySelector('[data-ui="tool-strip"]');
  }

  function _card(group, index) {
    var cards = group.querySelectorAll('[data-ui="tool-card"]');
    for (var i = 0; i < cards.length; i++) {
      if (cards[i].dataset.toolIndex === String(index)) return cards[i];
    }
    return null;
  }

  function _chip(group, index) {
    var strip = _strip(group);
    var chips = strip ? strip.querySelectorAll('[data-ui="tool-chip"]') : [];
    for (var i = 0; i < chips.length; i++) {
      if (chips[i].dataset.toolIndex === String(index)) return chips[i];
    }
    return null;
  }

  function _sync(group) {
    if (!group) return;
    var cards = group.querySelectorAll('[data-ui="tool-card"]');
    var footer = group.querySelector('[data-ui="tool-footer"]');
    var topClose = _strip(group).querySelector('[data-ui="tool-collapse-all"]');
    var any = false;
    for (var i = 0; i < cards.length; i++) {
      var open = !cards[i].classList.contains('hidden');
      cards[i].classList.toggle('active', open);
      var chip = _chip(group, cards[i].dataset.toolIndex);
      if (chip) {
        chip.classList.toggle('active', open);
        chip.setAttribute('aria-expanded', open ? 'true' : 'false');
      }
      if (open) any = true;
    }
    group.classList.toggle('has-open', any);
    if (topClose) topClose.classList.toggle('hidden', !any);
    if (footer) {
      footer.classList.toggle('hidden', !any);
      var rule = footer.querySelector('[data-ui="tool-strip-rule"]');
      var oldChips = footer.querySelectorAll('[data-ui="tool-chip"]');
      for (var j = 0; j < oldChips.length; j++) oldChips[j].remove();
      if (any) {
        for (var k = 0; k < cards.length; k++) {
          if (!cards[k].classList.contains('hidden')) continue;
          var source = _chip(group, cards[k].dataset.toolIndex);
          if (!source) continue;
          var clone = source.cloneNode(true);
          clone.classList.remove('active');
          clone.setAttribute('aria-expanded', 'false');
          footer.insertBefore(clone, rule || null);
        }
      }
    }
  }

  function _isOlderMessage(card) {
    var msg = card.closest('[data-ui="message"]');
    if (!msg || !msg.parentNode) return false;
    var messages = msg.parentNode.querySelectorAll('[data-ui="message"]');
    return messages.length > 0 && messages[messages.length - 1] !== msg;
  }

  function _setOpen(group, card, open) {
    card.classList.toggle('hidden', !open);
    if (open && _isOlderMessage(card) && window.ChatScroll) window.ChatScroll.unpin();
    _sync(group);
  }

  window.ToolCards = {
    toggle: function (chip) {
      var group = _group(chip);
      if (!group) return;
      var card = _card(group, chip.dataset.toolIndex);
      if (!card) return;
      _setOpen(group, card, card.classList.contains('hidden'));
    },
    close: function (button) {
      var card = button.closest('[data-ui="tool-card"]');
      if (!card) return;
      _setOpen(_group(card), card, false);
    },
    collapseAll: function (button) {
      var group = _group(button);
      if (!group) return;
      var cards = group.querySelectorAll('[data-ui="tool-card"]');
      for (var i = 0; i < cards.length; i++) cards[i].classList.add('hidden');
      _sync(group);
    },
    sync: function (group) { _sync(group); },
  };

  window.actionToggleToolCard = function (el) { window.ToolCards.toggle(el); };
  window.actionCloseToolCard = function (el) { window.ToolCards.close(el); };
  window.actionCollapseToolCards = function (el) { window.ToolCards.collapseAll(el); };
})();
