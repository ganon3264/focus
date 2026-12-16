(function () {
  function _resolveAction(name) {
    if (name.indexOf(".") > -1) {
      var parts = name.split(".");
      var fn = window;
      for (var i = 0; i < parts.length; i++) {
        fn = fn[parts[i]];
        if (!fn) return null;
      }
      return typeof fn === "function" ? fn : null;
    }
    return typeof window[name] === "function" ? window[name] : null;
  }

  document.addEventListener("click", function (e) {
    var el = e.target.closest("[data-action]");
    if (!el) return;
    if (el.tagName === 'FORM') return;
    var fn = _resolveAction(el.dataset.action);
    if (fn) fn(el, e);
  });

  window.resolveFormFromEvent = function (e) {
    return e.target.tagName === 'FORM' ? e.target : (e.target.form || e.target.closest('form'));
  };

  document.addEventListener("submit", function (e) {
    var el = e.target.closest("[data-action]");
    if (!el) return;
    var fn = _resolveAction(el.dataset.action);
    if (fn) fn(el, e);
  });

  document.addEventListener("change", function (e) {
    var el = e.target.closest("[data-action]");
    if (!el) return;
    if (el.tagName === 'FORM') return;
    var fn = _resolveAction(el.dataset.action);
    if (fn) fn(el, e);
  });

  document.addEventListener("keydown", function (e) {
    if (e.key !== " " && e.key !== "Enter") return;
    var el = e.target.closest('[role="switch"], [role="button"]');
    if (!el) return;
    if (e.target.closest('input, textarea, select, [contenteditable="true"]')) return;
    if (/^(BUTTON|A|INPUT|SELECT|TEXTAREA)$/.test(el.tagName)) return;
    e.preventDefault();
    el.click();
  });

  document.addEventListener("input", function (e) {
    var el = e.target.closest("[data-action]");
    if (!el) return;
    if (el.tagName === 'FORM') return;
    var fn = _resolveAction(el.dataset.action);
    if (fn) fn(el, e);
  });
})();

/* Action wrappers called from data-action attributes.
   They must NOT shadow the original functions
   (which may be called directly from JS with different signatures). */

window.actionOpenProviderCreateModal = function () {
  openProviderCreateModal();
};

window.actionSubmitProviderForm = function (el, e) {
  submitProviderForm(el, e);
};

window.actionRefreshModels = function () {
  forceFetchModels(true);
};

window.actionSetActiveProvider = function (el) {
  setActiveProvider(el.dataset.provId, el.dataset.provName, el.dataset.provType);
};

window.actionOpenThemeModal = function () {
  openModal("modal-themes");
};

window.actionCloseModal = function (el, e) {
  if (el.matches('[data-ui="modal-overlay"]') && e.target !== el) return;
  closeModal(el.dataset.modalId || el.id);
};

window.actionTriggerFileUpload = function (el) {
  document.getElementById(el.dataset.target).click();
};

window.actionOpenTextExpander = function (el) {
  openTextExpander(document.getElementById(el.dataset.targetId), el.dataset.expanderTitle);
};

window.actionCloseExportModal = function () {
  closeModal("modal-export");
};

window.actionCloseEntitySelect = function () {
  closeModal("modal-entity-select");
};

window.actionSetExportType = function (el) {
  if (window.BackupManager) BackupManager.setExportType(el.dataset.etype, el.dataset.exportVal);
};

window.actionToggleExportFlag = function (el) {
  if (window.BackupManager) BackupManager.toggleExportFlag(el.dataset.exportFlag);
};

window.actionImportBackupFile = function (el) {
  if (window.BackupManager) BackupManager.importFile(el);
};

window.actionFilterEntityList = function (el) {
  if (window.BackupManager) BackupManager.filterExportEntities(BackupManager._entitySelectType, el.value);
};

/* Entity edit modal action adapters — bridge between data-action
   and createEditModalHandlers-registered functions. */

window.actionSubmitEditCharacter = function (el, e) {
  e.preventDefault();
  submitEditCharacter(e);
};

window.actionSubmitEditPersona = function (el, e) {
  e.preventDefault();
  submitEditPersona(e);
};

window.actionUploadCharAvatar = function (el) {
  uploadCharacterAvatar(el);
};

window.actionUploadPersonaAvatar = function (el) {
  uploadPersonaAvatar(el);
};

window.actionUploadCharMedia = function (el) {
  uploadCharModalMedia(el);
};

window.actionUploadPersonaMedia = function (el) {
  uploadPersonaMedia(el);
};

/* Message toolbar action adapters — bridge between data-action
   and message-level generation/branch/edit/delete functions. */ 

window.actionTriggerRegeneration = function (el) {
  var msg = el.closest('[data-ui="message"]');
  var chatId = msg.dataset.chatId;
  window.Generation.begin(chatId, msg, { isRegen: true });
};

window.actionContinueGeneration = function (el) {
  var msg = el.closest('[data-ui="message"]');
  var chatId = msg.dataset.chatId;
  window.Generation.begin(chatId, msg, {
    isRegen: true,
    continueText: msg.dataset.rawContent || '',
    continueReasoning: msg.dataset.rawReasoning || '',
  });
};

window.actionSummarizeMessage = function (el) {
  var msg = el.closest('[data-ui="message"]');
  window.summarizeChat(msg.dataset.chatId, msg.dataset.messageId, el);
};

window.actionOpenSummary = function () {
  window.openModal('modal-summary');
  window.dispatchEvent(new CustomEvent('summary-open'));
};

window.actionToggleMessagePin = function (el) {
  var msg = el.closest('[data-ui="message"]');
  var chatId = msg.dataset.chatId;
  var messageId = msg.dataset.messageId;
  var pinned = el.dataset.pinned !== '1';
  hxJson(window.api.messagePin(chatId, messageId), 'PUT', { pinned: pinned })
    .then(function (r) {
      if (!r.ok) throw new Error('Pin failed');
      return window.refreshSingleMessage(chatId, messageId);
    })
    .then(function () {
      window.showSuccessToast(pinned ? 'Message pinned' : 'Message unpinned');
    })
    .catch(function (e) { window.showErrorToast(e.message); });
};

window.actionOpenMessageUsage = function (el) {
  var msg = el.closest('[data-ui="message"]');
  var body = document.getElementById('message-usage-body');
  if (!msg || !body) return;
  body.innerHTML = '<div class="empty">Loading…</div>';
  window.openModal('modal-message-usage');
  window.hxGet(window.api.partials.messageUsage(msg.dataset.chatId, msg.dataset.messageId), {
    target: '#message-usage-body',
    swap: 'innerHTML',
  }).catch(function (e) { window.showErrorToast(e.message || 'Could not load usage'); });
};

window.actionBranchMessage = function (el) {
  var msg = el.closest('[data-ui="message"]');
  var messageId = msg.dataset.messageId;
  var chatId = msg.dataset.chatId;
  hxJson(window.api.chatBranch(chatId, messageId), 'POST')
    .then(function (r) {
      if (!r.ok) throw new Error('Branch failed');
      return r.json();
    })
    .then(function (d) { window.location.href = '/chat/' + d.id; })
    .catch(function (e) { window.showErrorToast(e.message); });
};

window.actionEditMessage = function (el) {
  var msg = el.closest('[data-ui="message"]');
  window.editMessage(msg.dataset.messageId, msg.dataset.chatId);
};

window.actionEnterDeleteMode = function (el) {
  var msg = el.closest('[data-ui="message"]');
  window.enterDeleteMode(msg.dataset.messageId);
};

window.actionToggleReasoning = function (el) {
  window.toggleReasoning(el);
};

window.actionUpdateDeleteSelection = function (el) {
  updateDeleteSelection(el);
};

window.actionSwipePrev = function (event, el) {
  var msg = el.closest('[data-ui="message"]');
  window.refreshSingleMessage(msg.dataset.chatId, msg.dataset.messageId);
};

window.actionSwipeNext = function (event, el) {
  var msgId = el.closest('[data-message-id]').dataset.messageId;
  try {
    var res = JSON.parse(event.detail.xhr.response);
    var sb = MessageIdentity.node(msgId);
    var chatId = sb && sb.closest('[data-chat-id]') ? sb.closest('[data-chat-id]').dataset.chatId : '';
    if (res.needs_generation) {
      var ct = sb.querySelector('[data-ui="swipe-counter"]');
      if (ct) ct.textContent = (res.next_variant_index + 1) + '/' + (res.next_variant_index + 1);
      window.Generation.begin(chatId, sb, { isRegen: true });
    } else {
      window.refreshSingleMessage(chatId, msgId);
    }
  } catch (e) {
    var sb2 = MessageIdentity.node(msgId);
    var chatId2 = sb2 && sb2.closest('[data-chat-id]') ? sb2.closest('[data-chat-id]').dataset.chatId : '';
    window.refreshSingleMessage(chatId2, msgId);
  }
};
