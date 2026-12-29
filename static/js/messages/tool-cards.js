(function () {
  var _footerSigs = new WeakMap();

  function _group(el) {
    return el.closest('[data-ui="tool-group"]');
  }

  function _strip(group) {
    return group.querySelector('[data-ui="tool-strip"]');
  }

  function _byIndex(nodes) {
    var map = {};
    for (var i = 0; i < nodes.length; i++) map[nodes[i].dataset.toolIndex] = nodes[i];
    return map;
  }

  var _argObservers = new WeakMap();

  function _syncArgs(group) {
    var strip = _strip(group);
    if (!strip) return;
    var chips = _byIndex(strip.querySelectorAll('[data-ui="tool-chip"]'));
    var cards = group.querySelectorAll('[data-ui="tool-card"]');
    for (var i = 0; i < cards.length; i++) {
      var bodyArgs = cards[i].querySelector('[data-ui="tool-call-args"]');
      if (!bodyArgs) continue;
      var chip = chips[cards[i].dataset.toolIndex];
      var chipArgs = chip ? chip.querySelector('[data-ui="tool-chip-args"]') : null;
      var truncated = !!chipArgs && chipArgs.scrollWidth > chipArgs.clientWidth + 1;
      bodyArgs.classList.toggle('hidden', !truncated);
    }
  }

  function _observeArgs(group) {
    if (typeof window.ResizeObserver !== 'function') return;
    var ro = _argObservers.get(group);
    if (!ro) {
      ro = new window.ResizeObserver(function () { _syncArgs(group); });
      _argObservers.set(group, ro);
    }
    var strip = _strip(group);
    if (strip) ro.observe(strip);
    var chips = strip ? strip.querySelectorAll('[data-ui="tool-chip"]') : [];
    for (var i = 0; i < chips.length; i++) ro.observe(chips[i]);
  }

  function _card(group, index) {
    var cards = group.querySelectorAll('[data-ui="tool-card"]');
    for (var i = 0; i < cards.length; i++) {
      if (cards[i].dataset.toolIndex === String(index)) return cards[i];
    }
    return null;
  }

  function _sync(group) {
    if (!group) return;
    _syncArgs(group);
    _observeArgs(group);
    var cards = group.querySelectorAll('[data-ui="tool-card"]');
    var strip = _strip(group);
    var chips = _byIndex(strip ? strip.querySelectorAll('[data-ui="tool-chip"]') : []);
    var footer = group.querySelector('[data-ui="tool-footer"]');
    var any = false;
    var openCount = 0;
    var closed = [];
    for (var i = 0; i < cards.length; i++) {
      var index = cards[i].dataset.toolIndex;
      var open = !cards[i].classList.contains('hidden');
      cards[i].classList.toggle('active', open);
      var chip = chips[index];
      if (chip) {
        chip.classList.toggle('active', open);
        chip.setAttribute('aria-expanded', open ? 'true' : 'false');
      }
      if (open) {
        any = true;
        openCount++;
      } else {
        closed.push(index);
      }
    }
    group.classList.toggle('has-open', any);
    var manyOpen = openCount > 1;
    var topClose = strip ? strip.querySelector('[data-ui="tool-collapse-all"]') : null;
    if (topClose) topClose.classList.toggle('hidden', !manyOpen);
    if (!footer) return;
    footer.classList.toggle('hidden', !any);
    var footerClose = footer.querySelector('[data-ui="tool-collapse-all"]');
    if (footerClose) footerClose.classList.toggle('hidden', !manyOpen);
    var sig = any ? closed.join(',') : '';
    if (_footerSigs.get(group) === sig) return;
    _footerSigs.set(group, sig);
    var oldChips = footer.querySelectorAll('[data-ui="tool-chip"]');
    for (var j = 0; j < oldChips.length; j++) oldChips[j].remove();
    if (!sig) return;
    var rule = footer.querySelector('[data-ui="tool-strip-rule"]');
    var frag = document.createDocumentFragment();
    for (var k = 0; k < closed.length; k++) {
      var source = chips[closed[k]];
      if (!source) continue;
      var clone = source.cloneNode(true);
      clone.classList.remove('active');
      clone.setAttribute('aria-expanded', 'false');
      frag.appendChild(clone);
    }
    footer.insertBefore(frag, rule || null);
  }

  function _setOpen(group, card, open) {
    card.classList.toggle('hidden', !open);
    if (open && window.ChatScroll && window.isOlderMessage) {
      if (window.isOlderMessage(card.closest('[data-ui="message"]'))) window.ChatScroll.unpin();
    }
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
