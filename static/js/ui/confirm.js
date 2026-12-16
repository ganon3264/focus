(function () {
  var CONFIRM_ID = 'global-confirm-modal';
  var pendingConfirmCallback = null;

  function escapeHtml(text) {
    return String(text == null ? '' : text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function renderSafeBasicHtml(message) {
    var safeTags = { b: true, strong: true, i: true, em: true, br: true };
    var out = '';
    var pos = 0;
    while (pos < message.length) {
      var lt = message.indexOf('<', pos);
      if (lt === -1) {
        out += escapeHtml(message.slice(pos));
        break;
      }
      out += escapeHtml(message.slice(pos, lt));
      var match = /^<(\/?)(b|strong|i|em|br)\s*>/.exec(message.slice(lt));
      if (match) {
        var name = match[2].toLowerCase();
        if (name === 'br') out += '<br>';
        else if (safeTags[name]) out += '<' + match[1] + name + '>';
        pos = lt + match[0].length;
      } else {
        out += '&lt;';
        pos = lt + 1;
      }
    }
    return out;
  }

  window.closeConfirmModal = function () {
    pendingConfirmCallback = null;
    if (!window.ModalController.isOpen(CONFIRM_ID)) return;
    window.ModalController.close(CONFIRM_ID, { discard: true });
  };

  window.openConfirmModal = function (message, callback, opts) {
    var msgEl = document.getElementById('global-confirm-message');
    if (!msgEl) return;
    opts = opts || {};
    if (!message) {
      msgEl.textContent = 'Are you sure?';
    } else if (typeof message === 'object' && message.nodeType) {
      msgEl.textContent = '';
      msgEl.appendChild(message);
    } else if (opts.html) {
      msgEl.innerHTML = String(message);
    } else if (opts.text) {
      msgEl.textContent = String(message);
    } else if (String(message).indexOf('<') === -1) {
      msgEl.textContent = String(message);
    } else {
      msgEl.innerHTML = renderSafeBasicHtml(String(message));
    }
    pendingConfirmCallback = callback;
    window.ModalController.open(CONFIRM_ID);
  };

  window.customConfirm = function (message, callback, opts) {
    window.openConfirmModal(message, callback, opts);
  };

  var confirmBtn = document.getElementById('global-confirm-btn');
  if (confirmBtn) {
    confirmBtn.addEventListener('click', function () {
      if (pendingConfirmCallback) {
        pendingConfirmCallback();
      }
      window.closeConfirmModal();
    });
  }

  document.addEventListener('htmx:confirm', function (e) {
    var message = e.detail.question;
    // No question means htmx would issue the request on its own; preventing the
    // default would resolve its promise without sending anything, and the
    // re-entrant issueRequest then races htmx's per-source "last wins" queue
    // (a queued reload is silently dropped).
    if (!message) return;
    e.preventDefault();
    window.openConfirmModal(message, function () {
      e.detail.issueRequest(true);
    });
  });
})();
