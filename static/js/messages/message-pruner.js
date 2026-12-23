(function () {
  var BUFFER = 1.0;
  var _pruned = new Map();
  var _pending = new Set();
  var _rafId = null;
  var _observedList = null;
  var _observer = null;

  function observeList(ml) {
    if (ml === _observedList) return;
    _observedList = ml;
    if (_observer) _observer.disconnect();
    _observer = null;
    if (!window.ResizeObserver) return;
    _observer = new ResizeObserver(schedule);
    _observer.observe(ml);
  }

  function _getCC() {
    return document.querySelector('[data-ui="chat-center"]');
  }

  function pruneMessages() {
    if (window.Prefs && !window.Prefs.get('prune_messages')) return;
    if (window._markdownRendering) return;
    var cc = _getCC();
    var ml = document.getElementById('message-list');
    if (!cc || !ml) return;
    observeList(ml);

    var vh = cc.clientHeight;
    if (vh < 100) return;
    var st = cc.scrollTop;
    var range = vh * BUFFER;
    var topBound = st - range;
    var botBound = st + vh + range;

    var streamId = window.Generation ? window.Generation.streamingId() : null;

    var toPrune = [];
    var msgs = ml.querySelectorAll('[data-ui="message"]');
    for (var i = 0; i < msgs.length; i++) {
      var msg = msgs[i];
      var id = MessageIdentity.bare(msg);
      if (!id || _pruned.has(id) || id === streamId || id === 'streaming-message') continue;
      var rect = msg.getBoundingClientRect();
      var msgTop = rect.top + st;
      var msgBot = rect.bottom + st;
      if (msgBot < topBound || msgTop > botBound) {
        toPrune.push({ el: msg, id: id, height: msg.offsetHeight, html: msg.outerHTML });
      }
    }

    var toRestore = [];
    var toHydrate = [];
    var phs = ml.querySelectorAll('[data-ui="message-placeholder"]');
    for (var j = 0; j < phs.length; j++) {
      var ph = phs[j];
      var phId = ph.dataset.msgId;
      if (!phId) continue;
      var rect = ph.getBoundingClientRect();
      var phTop = rect.top + st;
      var phBot = rect.bottom + st;
      if (phBot < topBound || phTop > botBound) continue;
      if (_pruned.has(phId)) toRestore.push(phId);
      else if (!_pending.has(phId)) toHydrate.push(phId);
    }

    for (var k = 0; k < toPrune.length; k++) {
      var p = toPrune[k];
      var ph = document.createElement('div');
      ph.className = 'message-placeholder';
      ph.dataset.ui = 'message-placeholder';
      ph.dataset.msgId = p.id;
      ph.style.height = p.height + 'px';
      p.el.replaceWith(ph);
      _pruned.set(p.id, { html: p.html, height: p.height });
    }

    for (var l = 0; l < toRestore.length; l++) {
      if (window._unpruneMessage) window._unpruneMessage(toRestore[l]);
    }
    if (toHydrate.length) hydratePlaceholders(toHydrate, ml, cc);
    if (window.formatTimestamps) window.formatTimestamps();
  }

  function processNode(node) {
    node.querySelectorAll('[data-ui~="markdown-content"]:not(.processed)').forEach(function (el) {
      if (window.renderMarkdownEl) window.renderMarkdownEl(el);
    });
    if (window.htmx && window.htmx.process) window.htmx.process(node);
    if (window.syncReasoningButtons) window.syncReasoningButtons(node);
    if (window.applyDeleteModeToNode) window.applyDeleteModeToNode(node);
  }

  function hydratePlaceholders(ids, ml, cc) {
    if (!window.hxFetch) return;
    var data = document.getElementById('message-list-data');
    var chatId = (data && data.dataset.chatId)
      || (window.StateManager && window.StateManager.get('chat_id'));
    if (!chatId) return;
    var url = window.api && window.api.partials && window.api.partials.messageList
      ? window.api.partials.messageList(chatId, ids)
      : '/partials/message-list/' + chatId + '?ids=' + encodeURIComponent(ids.join(','));
    ids.forEach(function (id) { _pending.add(id); });
    window.hxFetch(url)
      .then(function (resp) { return resp.ok ? resp.text() : ''; })
      .then(function (html) {
        if (!html) return;
        var doc = new DOMParser().parseFromString(html, 'text/html');
        var ccTop = cc.getBoundingClientRect().top;
        var plan = [];
        ids.forEach(function (id) {
          var ph = MessageIdentity.placeholder(id, ml);
          var src = doc.getElementById(MessageIdentity.domId(id));
          if (!ph || !src) return;
          var rect = ph.getBoundingClientRect();
          plan.push({
            ph: ph,
            src: src,
            wasAbove: rect.top < ccTop,
            beforeHeight: rect.height,
          });
        });
        var adjust = 0;
        var fresh = [];
        plan.forEach(function (entry) {
          var node = document.importNode(entry.src, true);
          entry.ph.replaceWith(node);
          processNode(node);
          if (entry.wasAbove) adjust += node.getBoundingClientRect().height - entry.beforeHeight;
          fresh.push(node);
        });
        if (adjust) cc.scrollTop += adjust;
        if (window.formatTimestamps) window.formatTimestamps();
        if (fresh.length) schedule();
      })
      .catch(function () {})
      .then(function () {
        ids.forEach(function (id) { _pending.delete(id); });
      });
  }

  function schedule() {
    if (_rafId) return;
    _rafId = requestAnimationFrame(function () {
      _rafId = null;
      pruneMessages();
    });
  }

  window._isMessagePruned = function (msgId) {
    return _pruned.has(MessageIdentity.bare(msgId));
  };

  window._forgetPruned = function (msgId) {
    _pruned.delete(MessageIdentity.bare(msgId));
  };

  window._unpruneAllMessages = function () {
    var ids = Array.from(_pruned.keys());
    for (var i = 0; i < ids.length; i++) {
      if (window._unpruneMessage) window._unpruneMessage(ids[i]);
    }
    if (window.formatTimestamps) window.formatTimestamps();
  };

  window._unpruneMessage = function (msgId) {
    var id = MessageIdentity.bare(msgId);
    var stored = _pruned.get(id);
    if (!stored) return null;

    var ph = MessageIdentity.placeholder(id);
    if (!ph) {
      _pruned.delete(id);
      return null;
    }

    var temp = document.createElement('div');
    temp.innerHTML = stored.html;
    var msg = temp.firstElementChild;
    if (msg) {
      ph.replaceWith(msg);
      if (typeof htmx !== 'undefined') htmx.process(msg);
      if (typeof syncReasoningButtons === 'function') {
        syncReasoningButtons(msg);
      }
      if (window.applyDeleteModeToNode) window.applyDeleteModeToNode(msg);
      _pruned.delete(id);
      return msg;
    }
      _pruned.delete(id);
      return null;
  };

  window.addEventListener('prefs-changed', function (e) {
    if (e.detail.key === 'prune_messages' && !e.detail.value) window._unpruneAllMessages();
  });

  document.addEventListener('DOMContentLoaded', function () {
    var cc = _getCC();
    if (cc) {
      cc.addEventListener('scroll', schedule, { passive: true });
      function pruneWhenReady() {
        if (window._markdownRendering) {
          setTimeout(pruneWhenReady, 32);
          return;
        }
        pruneMessages();
      }
      setTimeout(function () {
        pruneWhenReady();
        window.addEventListener('load', pruneWhenReady);
      }, 150);
    }
  });

  window.pruneMessages = schedule;
})();
