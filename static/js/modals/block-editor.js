(function () {
  var currentBlockId = null;
  var currentPresetId = null;
  var currentEditPart = 'content';
  var blockDrafts = {};
  var BLOCK_ROLES = ['system', 'user', 'assistant'];

  function blockCount(ta) {
    var el = ta.parentElement.querySelector('[data-ui="block-count"]');
    var label = window.wordCountLabel(ta.value);
    if (el) {
      el.textContent = label;
      el.classList.toggle('hidden', !label);
    }
    var sep = ta.parentElement.querySelector('[data-ui="block-sep"]');
    if (sep) sep.classList.toggle('hidden', !label);
  }

  function editableItems(presetId) {
    return Array.prototype.slice.call(
      document.querySelectorAll('[data-ui="arranger-item"]')
    ).filter(function (item) {
      if (item.dataset.presetId !== presetId) return false;
      var type = item.dataset.blockType;
      return type === 'text' || type === 'summary';
    });
  }

  function navEntries(presetId) {
    var entries = [];
    editableItems(presetId).forEach(function (item) {
      var base = blockData(item);
      entries.push({ item: item, part: 'content' });
      if (base.type === 'text' && base.role === 'assistant' && String(base.reasoning || '').trim()) {
        entries.push({ item: item, part: 'reasoning' });
      }
    });
    return entries;
  }

  function findBlockItem(blockId) {
    return document.querySelector(
      '[data-ui="arranger-item"][data-block-id="' + blockId + '"]'
    );
  }

  function blockData(item) {
    return {
      id: item.dataset.blockId || '',
      name: item.dataset.blockName || '',
      type: item.dataset.blockType || '',
      role: item.dataset.blockRole || '',
      content: item.dataset.blockContent || '',
      reasoning: item.dataset.blockReasoning || '',
    };
  }

  function modalTitle() {
    var modal = document.getElementById('block-edit-modal');
    return modal && modal.querySelector('[data-ui="modal-title"]');
  }

  function renderRoleTags(role) {
    var modal = document.getElementById('block-edit-modal');
    if (!modal) return;
    var known = BLOCK_ROLES.indexOf(role) >= 0 ? role : '';
    modal.querySelectorAll('[data-ui="block-role-tag"]').forEach(function (tag) {
      tag.textContent = known ? known.charAt(0).toUpperCase() + known.slice(1) : '';
      tag.classList.toggle('hidden', !known);
      BLOCK_ROLES.forEach(function (r) {
        tag.classList.toggle('role-' + r, r === known);
      });
    });
  }

  function syncCurrentDraft() {
    if (!currentBlockId) return;
    var item = findBlockItem(currentBlockId);
    if (!item) return;
    var base = blockData(item);
    var content = document.getElementById('block-modal-textarea').value;
    var reasoning = document.getElementById('block-modal-reasoning').value;
    if (content !== base.content || reasoning !== base.reasoning) {
      blockDrafts[currentBlockId] = { content: content, reasoning: reasoning };
    } else {
      delete blockDrafts[currentBlockId];
    }
  }

  function currentEntryIndex(entries) {
    var sameBlock = -1;
    for (var i = 0; i < entries.length; i++) {
      if (entries[i].item.dataset.blockId !== currentBlockId) continue;
      if (entries[i].part === currentEditPart) return i;
      if (sameBlock < 0 && entries[i].part === 'content') sameBlock = i;
    }
    return sameBlock;
  }

  function updateBlockNav() {
    var entries = navEntries(currentPresetId);
    var idx = currentEntryIndex(entries);
    var modal = document.getElementById('block-edit-modal');
    if (!modal) return;
    modal.querySelectorAll('[data-ui="block-modal-prev"]').forEach(function (btn) {
      btn.disabled = entries.length < 2 || idx < 0;
    });
    modal.querySelectorAll('[data-ui="block-modal-next"]').forEach(function (btn) {
      btn.disabled = entries.length < 2 || idx < 0;
    });
    modal.querySelectorAll('[data-ui="block-index"]').forEach(function (el) {
      el.textContent = idx >= 0 && entries.length ? idx + 1 + '/' + entries.length : '';
    });
  }

  function showBlock(item, part) {
    var contentTa = document.getElementById('block-modal-textarea');
    var reasoningTa = document.getElementById('block-modal-reasoning');
    var base = blockData(item);
    var wasOpen = window.ModalController
      ? window.ModalController.isOpen('block-edit-modal')
      : !document.getElementById('block-edit-modal').classList.contains('hidden');

    currentBlockId = base.id;
    currentPresetId = item.dataset.presetId || currentPresetId;
    currentEditPart = part || 'content';
    var displayPart = currentEditPart;
    if (displayPart === 'reasoning' && (base.type !== 'text' || base.role !== 'assistant')) {
      displayPart = 'content';
    }

    contentTa.value = base.content;
    reasoningTa.value = base.reasoning;
    contentTa.oninput = function () {
      blockCount(contentTa);
      syncCurrentDraft();
    };
    reasoningTa.oninput = function () {
      blockCount(reasoningTa);
      syncCurrentDraft();
    };

    document.getElementById('block-modal-content-block').classList.toggle('hidden', displayPart === 'reasoning');
    document.getElementById('block-modal-reasoning-block').classList.toggle('hidden', displayPart !== 'reasoning');
    renderRoleTags(base.role);

    var title = modalTitle();
    if (title) {
      title.textContent = base.name ? 'Edit Block Content · ' + base.name : 'Edit Block Content';
    }

    if (wasOpen) {
      if (window.ModalController && window.ModalController.recapture) {
        window.ModalController.recapture('block-edit-modal');
      }
    } else {
      window.openModal('block-edit-modal');
    }

    var draft = blockDrafts[currentBlockId];
    if (draft) {
      contentTa.value = draft.content;
      reasoningTa.value = draft.reasoning;
      if (window.ModalController) window.ModalController.refresh('block-edit-modal');
    }
    if (window.ModalController) {
      var otherDraft = Object.keys(blockDrafts).some(function (id) {
        return id !== currentBlockId;
      });
      window.ModalController.setDirty('block-edit-modal', otherDraft);
    }

    blockCount(contentTa);
    blockCount(reasoningTa);
    updateBlockNav();
    if (window.EditorHighlight && window.EditorHighlight.refresh) {
      window.EditorHighlight.refresh(contentTa);
      window.EditorHighlight.refresh(reasoningTa);
    }
  }

  window.switchBlockModal = function (delta) {
    if (!currentBlockId || !currentPresetId) return;
    syncCurrentDraft();
    var entries = navEntries(currentPresetId);
    var idx = currentEntryIndex(entries);
    if (idx < 0 || entries.length < 2) return;
    var next = (idx + delta + entries.length) % entries.length;
    showBlock(entries[next].item, entries[next].part);
  };

  window.openBlockModal = function (el, part) {
    part = part || 'content';
    var item = el.matches('[data-ui="arranger-item"]') ? el : el.closest('[data-ui="arranger-item"]');
    if (!item) return;
    var wasOpen = window.ModalController
      ? window.ModalController.isOpen('block-edit-modal')
      : !document.getElementById('block-edit-modal').classList.contains('hidden');
    if (!wasOpen) blockDrafts = {};
    showBlock(item, part);
  };

  window.saveBlockModal = function () {
    if (!currentBlockId || !currentPresetId) return;
    syncCurrentDraft();
    var presetId = currentPresetId;
    var ids = Object.keys(blockDrafts);
    var requests = ids.map(function (id) {
      var item = findBlockItem(id);
      if (!item) return Promise.resolve();
      var base = blockData(item);
      var draft = blockDrafts[id];
      var payload = {};
      if (draft.content !== base.content) payload.content = draft.content;
      if (draft.reasoning !== base.reasoning) payload.reasoning = draft.reasoning;
      if (!Object.keys(payload).length) return Promise.resolve();
      return hxJson(api.presetBlock(presetId, id), 'PATCH', payload);
    });
    Promise.all(requests).then(function () {
      blockDrafts = {};
      window.closeModal('block-edit-modal', { discard: true });
      ids.forEach(function (id) {
        refreshSingleBlock(presetId, id);
      });
    });
  };
})();
