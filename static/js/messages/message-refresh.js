(function () {
  function _replaceMessageNode(doc, msgId) {
    var id = MessageIdentity.bare(msgId);
    var newMsg = doc.getElementById(MessageIdentity.domId(id));
    if (!newMsg) return;

    var oldMsg = MessageIdentity.node(id) || MessageIdentity.placeholder(id);
    if (!oldMsg) return;

    newMsg.style.setProperty('animation', 'none', 'important');
    oldMsg.replaceWith(newMsg);
    if (window._forgetPruned) window._forgetPruned(id);
  }

  function _findLiveNode(container, id) {
    var node = MessageIdentity.node(id);
    if (node && node.parentNode === container) return node;
    return MessageIdentity.placeholder(id, container);
  }

  // Reorder the container's message nodes to match *orderedIds* (the server's
  // position order): reuse live nodes, insert missing ones via *createNode*, and
  // drop nodes the server no longer has. Returns the freshly inserted nodes so
  // the caller can post-process them.
  function _reconcileOrder(container, orderedIds, dataDiv, getNode, createNode) {
    var inserted = [];
    var cursor = dataDiv ? dataDiv.nextElementSibling : container.firstElementChild;

    orderedIds.forEach(function (id) {
      var node = getNode(id);
      var isNew = false;
      if (!node) {
        node = createNode(id);
        isNew = true;
      }
      if (!node) return;
      if (node !== cursor) container.insertBefore(node, cursor);
      if (isNew) inserted.push(node);
      cursor = node.nextElementSibling;
    });

    var wanted = {};
    orderedIds.forEach(function (id) { wanted[id] = true; });

    var extras = container.querySelectorAll('[data-ui="message"]');
    for (var i = extras.length - 1; i >= 0; i--) {
      if (!wanted[extras[i].id]) extras[i].remove();
    }
    var placeholders = container.querySelectorAll('[data-ui="message-placeholder"]');
    for (var j = placeholders.length - 1; j >= 0; j--) {
      var ph = placeholders[j];
      if (!wanted[MessageIdentity.domId(ph.dataset.msgId)]) {
        if (window._forgetPruned) window._forgetPruned(ph.dataset.msgId);
        ph.remove();
      }
    }

    return inserted;
  }
  window._reconcileOrder = _reconcileOrder;

  // The one full-list renderer. Fetches the server-rendered partial and
  // rearranges the DOM to match it in place, so scroll position, open reasoning
  // toggles, and pruned stubs survive. *changedIds* are re-rendered from the
  // server — and only those nodes are asked for; the response still carries the
  // full position order, so the reconcile below is the same either way. Pass
  // null to re-render every message.
  async function refreshMessageList(chatId, changedIds) {
    var container = document.getElementById('message-list');
    if (!container) return;

    var resp = await window.hxFetch(window.api.partials.messageList(chatId, changedIds));
    if (!resp.ok) return;
    var doc = new DOMParser().parseFromString(await resp.text(), 'text/html');

    var newData = doc.getElementById('message-list-data');
    var order = newData && newData.dataset.order
      ? newData.dataset.order.split(',').filter(Boolean)
      : Array.prototype.map.call(doc.querySelectorAll('[data-ui="message"]'), function (n) { return n.id; });
    var orderedIds = order.map(MessageIdentity.domId);

    // A node the client never saw has no rendered HTML in a narrowed response;
    // only the full partial carries it. Check before touching the DOM.
    var missing = orderedIds.some(function (id) { return !_findLiveNode(container, id); });
    if (changedIds != null && missing) {
      await refreshMessageList(chatId, null);
      return;
    }

    var oldData = container.querySelector('#message-list-data');
    if (newData && oldData) oldData.replaceWith(newData);

    // Nodes the server no longer has are dropped by the reconcile below, and
    // every node's index comes from the server's own enumeration, so only the
    // changed nodes need replacing.
    var toReplace = changedIds == null
      ? orderedIds.map(function (id) { return MessageIdentity.bare(id); })
      : changedIds;
    for (var i = 0; i < toReplace.length; i++) {
      _replaceMessageNode(doc, toReplace[i]);
    }

    var inserted = _reconcileOrder(
      container,
      orderedIds,
      container.querySelector('#message-list-data'),
      function (id) { return _findLiveNode(container, id); },
      function (id) { return doc.getElementById(id); },
    );

    for (var k = 0; k < inserted.length; k++) {
      inserted[k].style.setProperty('animation', 'none', 'important');
    }

    if (window.processMessageList) window.processMessageList(container);
    if (window.reapplyDeleteMode) window.reapplyDeleteMode();

    _refreshChatList(chatId);
    if (window.pruneMessages) window.pruneMessages();
  }
  window.refreshMessageList = refreshMessageList;

  function _isReasoningOpen(id) {
    var node = MessageIdentity.node(id);
    return !!(node && node.classList.contains('reasoning-open'));
  }

  async function refreshMessagesAfterStream(chatId, userMsgId, asstMsgId) {
    var ids = [userMsgId, asstMsgId].filter(Boolean);
    if (!ids.length) return refreshMessageList(chatId, null);
    // The replacement is server-rendered folded (a fresh node starts collapsed by
    // design). A reply leaving the wire is the one case where the open state is
    // the reader's live view rather than history, so `reasoning_open: keep`
    // carries it across the swap.
    var reopen = asstMsgId && window.reasoningStaysOpen && window.reasoningStaysOpen()
      && _isReasoningOpen(asstMsgId);
    // Appending a turn takes `is_latest` off the message above it, and that flag
    // owns the regenerate/continue keys — so the previous node is stale too.
    var previous = _previousMessageId(ids);
    await refreshMessageList(chatId, previous ? ids.concat(previous) : ids);
    var fresh = reopen ? MessageIdentity.node(asstMsgId) : null;
    if (fresh && window.setReasoningOpen) window.setReasoningOpen(fresh, true);
  }
  window.refreshMessagesAfterStream = refreshMessagesAfterStream;

  function _previousMessageId(changedIds) {
    var container = document.getElementById('message-list');
    if (!container) return null;
    var nodes = container.querySelectorAll(
      '[data-ui="message"], [data-ui="message-placeholder"]',
    );
    for (var i = nodes.length - 1; i >= 0; i--) {
      var id = MessageIdentity.bare(nodes[i]);
      if (id && changedIds.indexOf(id) === -1) return id;
    }
    return null;
  }

  // ── Chat list pagination sizing ────────────────────────────────────────
  // Page size is however many rows actually fit the sidebar, so a page never
  // needs its own scrollbar. It is persisted in a cookie so the server renders
  // the right count next time; if the current render disagrees (first visit,
  // resize, new device) we refetch once to correct it.
  var CHAT_PAGE_SIZE_COOKIE = 'focus_chat_page_size';
  var CHAT_PAGE_SIZE_MIN = 4;
  var CHAT_PAGE_SIZE_MAX = 30;
  var CHAT_ITEM_FALLBACK_HEIGHT = 59;

  function _chatListScroll() {
    return document.querySelector('#chat-list [data-chat-list-scroll]');
  }

  function _chatListAttr(name) {
    var scroll = _chatListScroll();
    return scroll ? scroll.getAttribute(name) : null;
  }

  function _storedChatPageSize() {
    if (!document.cookie) return null;
    var match = document.cookie.match(new RegExp('(?:^|;\\s*)' + CHAT_PAGE_SIZE_COOKIE + '=(\\d+)'));
    return match ? parseInt(match[1], 10) : null;
  }

  function _fittedChatPageSize() {
    var scroll = _chatListScroll();
    if (!scroll || parseInt(_chatListAttr('data-chat-total'), 10) === 0) return null;
    var item = scroll.querySelector('[data-ui="sidebar-item"]');
    var itemHeight = item ? item.getBoundingClientRect().height : CHAT_ITEM_FALLBACK_HEIGHT;
    if (!itemHeight || !scroll.clientHeight) return null;
    var size = Math.floor(scroll.clientHeight / itemHeight);
    return Math.max(CHAT_PAGE_SIZE_MIN, Math.min(CHAT_PAGE_SIZE_MAX, size));
  }

  function syncChatPageSize() {
    var size = _fittedChatPageSize();
    if (!size) return;
    document.cookie = CHAT_PAGE_SIZE_COOKIE + '=' + size + '; path=/; max-age=31536000; SameSite=Lax';
    if (parseInt(_chatListAttr('data-chat-page-size'), 10) !== size) {
      window._refreshChatList(StateManager.get('chat_id'), null, size);
    }
  }
  window.syncChatPageSize = syncChatPageSize;

  function initChatPageSize() {
    if (_chatListScroll()) syncChatPageSize();
  }

  window._refreshChatList = function (chatId, page, pageSize) {
    if (page == null) {
      page = parseInt(_chatListAttr('data-chat-page'), 10);
      if (!page || page < 1) page = 1;
    }
    if (pageSize == null) {
      pageSize = _storedChatPageSize() || parseInt(_chatListAttr('data-chat-page-size'), 10);
    }
    var params = '?page=' + page;
    if (pageSize) params += '&page_size=' + pageSize;
    if (chatId) params += '&current_chat_id=' + encodeURIComponent(chatId);
    var charId = StateManager.get('character_id');
    if (charId) params += '&character_id=' + encodeURIComponent(charId);
    return hxGet(window.api.partials.chatList + params, {
      target: '#chat-list',
      swap: 'innerHTML',
    });
  };

  window.goToChatPage = function (page) {
    window._refreshChatList(StateManager.get('chat_id'), page);
  };

  function updateTrashCount(count) {
    var el = document.querySelector('#modal-trash [data-ui="trash-count"]');
    if (!el) return;
    el.textContent = count === 0 ? 'Trash' : count + (count === 1 ? ' item' : ' items');
  }

  function _chatTrashId(el) {
    if (!el) return '';
    return el.dataset ? (el.dataset.chatId || el.dataset.id || '') : el;
  }

  window.openChatTrashModal = function () {
    return hxFetch(api.chatTrash)
      .then(function (r) {
        if (!r.ok) throw new Error('Failed to load trash');
        return r.json();
      })
      .then(function (chats) {
        var esc = window.escapeHtml || function (v) { return v == null ? '' : String(v); };
        var html = '<div class="flex flex-col gap-2 max-h-[60vh] overflow-y-auto pr-1">';
        if (!chats || chats.length === 0) {
          html += '<div class="text-muted text-center py-6 border border-dashed border-(--border) rounded-lg">Trash is empty.</div>';
        } else {
          chats.forEach(function (c) {
            var initial = esc((c.character_name || '?')[0]);
            var img = c.character_image ? esc(c.character_image) : '';
            var preview = esc(c.last_message || 'New chat');
            var name = esc(c.character_name || 'General');
            var date = c.updated_at ? esc(c.updated_at.slice(0, 10)) : '';
            var persona = c.persona_name ? ' · ' + esc(c.persona_name) : '';
            var chatId = esc(c.id);
            html +=
              '<div class="flex items-center gap-3 p-3 border border-(--border) rounded-lg bg-(--surface-2)">' +
              '<div class="w-10 h-10 rounded-sm overflow-hidden shrink-0 border border-(--border) flex items-center justify-center" style="background: var(--surface-3);">' +
              (img
                ? '<img src="/' + img + '" class="w-full h-full object-cover" loading="lazy" alt="" />'
                : '<span class="text-sm font-bold text-muted">' + initial + '</span>') +
              '</div>' +
              '<div class="flex-1 min-w-0">' +
              '<div class="font-bold text-sm truncate">' + name + '</div>' +
              '<div class="text-xs truncate text-muted">' + preview + '</div>' +
              '<div class="text-xs text-muted">' + date + persona + '</div>' +
              '</div>' +
              '<div class="flex gap-2 shrink-0">' +
              '<button class="btn sm" data-chat-id="' + chatId + '" onclick="restoreChat(this)">Restore</button>' +
              '<button class="btn sm danger" data-chat-id="' + chatId + '" onclick="hardDeleteChat(this)">Delete Forever</button>' +
              '</div></div>';
          });
        }
        html += '</div>';
        var body = document.getElementById('modal-trash-body');
        if (body) body.innerHTML = html;
        updateTrashCount(chats ? chats.length : 0);
        window.openModal('modal-trash');
      })
      .catch(function () {
        if (window.showErrorToast) window.showErrorToast('Could not load trashed chats');
      });
  };

  window.deleteChat = function (btn) {
    var chatId = btn.dataset.chatId;
    window.customConfirm('Delete this chat?', function () {
      hxJson(api.chat(chatId), 'DELETE')
        .then(function (r) {
          if (!r.ok) throw new Error('Failed to delete chat');
          var row = btn.closest('[data-ui="sidebar-item"]');
          if (row) row.remove();
          window.showSuccessToast('Chat deleted');
          var currentChatId = window.StateManager ? StateManager.get('chat_id') : null;
          if (chatId === currentChatId) {
            var cid = StateManager.get('character_id');
            window.location.href = cid ? '/chat?character_id=' + encodeURIComponent(cid) : '/chat';
          } else {
            window._refreshChatList(StateManager.get('chat_id'));
          }
        })
        .catch(function (e) {
          window.showErrorToast((e && e.message) || 'Failed to delete chat');
        });
    });
  };

  window.restoreChat = function (el) {
    var chatId = _chatTrashId(el);
    if (!chatId) return;
    hxJson(api.chatRestore(chatId), 'POST')
      .then(function (r) {
        if (!r.ok) throw new Error('Failed to restore chat');
        closeModal('modal-trash', { discard: true });
        window.showSuccessToast('Chat restored');
        window._refreshChatList(StateManager.get('chat_id'));
      })
      .catch(function (e) {
        window.showErrorToast((e && e.message) || 'Failed to restore chat');
      });
  };

  window.hardDeleteChat = function (el) {
    var chatId = _chatTrashId(el);
    if (!chatId) return;
    window.customConfirm('Permanently delete this chat? This cannot be undone.', function () {
      hxJson(api.chat(chatId) + '?hard=true', 'DELETE')
        .then(function (r) {
          if (!r.ok) throw new Error('Failed to delete chat');
          closeModal('modal-trash', { discard: true });
          window.showSuccessToast('Chat permanently deleted');
          window.openChatTrashModal();
        })
        .catch(function (e) {
          window.showErrorToast((e && e.message) || 'Failed to delete chat');
        });
    });
  };

  // Swipe/edit/extension updates never change order, so they keep the cheaper
  // single-node endpoint. A node that is gone (pruned away) falls back to the
  // full reconcile.
  async function refreshSingleMessage(chatId, messageId) {
    var existingMsg = MessageIdentity.node(messageId);
    if (!existingMsg) {
      await refreshMessageList(chatId, [messageId]);
      return;
    }

    var msgIndex = parseInt(existingMsg.getAttribute('data-msg-index')) || 1;
    var msgList = document.getElementById('message-list');
    var msgs = msgList ? msgList.querySelectorAll('[data-ui="message"]') : [];
    var isLatest = msgs.length > 0 ? existingMsg === msgs[msgs.length - 1] : false;
    var url = '/partials/message/' + chatId + '/' + messageId
      + '?msg_index=' + msgIndex + '&is_latest=' + isLatest;
    var resp = await window.hxFetch(url);
    if (!resp.ok) return;

    var doc = new DOMParser().parseFromString(await resp.text(), 'text/html');
    _replaceMessageNode(doc, messageId);
    if (window.processMessageList) window.processMessageList(document.getElementById('message-list'));
    _refreshChatList(chatId);
  }
  window.refreshSingleMessage = refreshSingleMessage;

  // Extensions only change the per-message toolbars (they render no message
  // content), so patch just the .toolbar in place instead of swapping whole
  // message nodes — a server swap would collapse every open reasoning block.
  // Pruned rows are skipped: they have no live node and re-render on scroll-back.
  async function refreshMessageToolbars(chatId) {
    var resp = await window.hxFetch(window.api.partials.messageToolbars(chatId));
    if (!resp.ok) return;
    var doc = new DOMParser().parseFromString(await resp.text(), 'text/html');
    var root = doc.querySelector('[data-ui="message-toolbars"]');
    if (!root) return;

    var wrappers = root.querySelectorAll('[data-message-id]');
    var touched = [];
    for (var i = 0; i < wrappers.length; i++) {
      var node = MessageIdentity.node(wrappers[i]);
      if (!node) continue;
      var liveToolbar = node.querySelector('[data-ui="toolbar"]');
      var freshToolbar = wrappers[i].querySelector('[data-ui="toolbar"]');
      if (liveToolbar && freshToolbar) {
        liveToolbar.outerHTML = freshToolbar.outerHTML;
        touched.push(node);
      }
    }
    // The swapped nodes carry hx-post swipe buttons; htmx must re-bind them.
    if (window.htmx && window.htmx.process) {
      for (var j = 0; j < touched.length; j++) window.htmx.process(touched[j]);
    }
    if (window.reapplyDeleteMode) window.reapplyDeleteMode();
  }
  window.refreshMessageToolbars = refreshMessageToolbars;

  // Full re-render of the message list. Use this whenever client and server may
  // disagree about *which* messages exist (or their order) — a single-node
  // refresh only patches content of nodes both sides already have.
  window.refreshChatMessages = function (chatId) {
    return refreshMessageList(chatId, null);
  };

  // Rows ship the raw last message; render each into the same markup the
  // message list shows, flattened to the row's one line.
  function renderChatPreviews() {
    if (!window.renderChatPreview) return;
    var titles = document.querySelectorAll('#chat-list [data-ui="sidebar-item"] .row-title');
    for (var i = 0; i < titles.length; i++) {
      var el = titles[i];
      if (el.hasAttribute('data-preview-ready')) continue;
      el.innerHTML = window.renderChatPreview(el.textContent || '');
      el.setAttribute('data-preview-ready', '');
    }
  }
  window.renderChatPreviews = renderChatPreviews;

  function initChatList() {
    renderChatPreviews();
    syncChatPageSize();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initChatList);
  } else {
    initChatList();
  }
  window.addEventListener('load', initChatList);

  document.body.addEventListener('htmx:afterSwap', function (evt) {
    if (!evt.detail.target || evt.detail.target.id !== 'chat-list') return;
    renderChatPreviews();
    syncChatPageSize();
  });

  var _chatResizeTimer = null;
  window.addEventListener('resize', function () {
    clearTimeout(_chatResizeTimer);
    _chatResizeTimer = setTimeout(syncChatPageSize, 200);
  });
})();
