(function () {
  var activeSummaryPresetId = '';

  function summaryForm() {
    return document.querySelector('[data-ui="summary-settings-form"]');
  }

  function summaryDefaults() {
    var form = summaryForm();
    return {
      instruction: form ? form.dataset.defaultInstruction || '' : '',
      template: form ? form.dataset.defaultTemplate || '' : '',
    };
  }

  var defaults = summaryDefaults();
  window.SUMMARY_DEFAULT_INSTRUCTION = defaults.instruction;
  window.SUMMARY_DEFAULT_TEMPLATE = defaults.template;

  function currentPresetId() {
    if (window.StateManager) {
      var id = StateManager.get('preset_id');
      if (id) return id;
    }
    var list = document.querySelector('#modal-arranger [data-ui="arranger-list"]');
    if (list && list.dataset.presetId) return list.dataset.presetId;
    return window.ARRANGER_PRESET_ID || '';
  }

  function arrangerBlockRef(el) {
    var item = el
      ? el.matches('[data-ui="arranger-item"]')
        ? el
        : el.closest('[data-ui="arranger-item"]')
      : null;
    return {
      presetId: item ? item.dataset.presetId : '',
      blockId: item ? item.dataset.blockId : '',
    };
  }

  window.reloadPromptArranger = function (presetId) {
    if (!document.getElementById('arranger-content')) return Promise.resolve();
    window.ARRANGER_PRESET_ID = presetId;
    var url = '/partials/prompt-arranger/' + presetId;
    var params = new URLSearchParams();
    if (StateManager.get('character_id'))
      params.append('character_id', StateManager.get('character_id'));
    if (StateManager.get('persona_id'))
      params.append('persona_id', StateManager.get('persona_id'));
    var query = params.toString();
    if (query) url += '?' + query;
    return hxGet(url, { target: '#arranger-content', swap: 'innerHTML' });
  };

  window.refreshSingleBlock = function (presetId, blockId) {
    var url = '/partials/prompt-arranger/' + presetId + '/block/' + blockId;
    var params = new URLSearchParams();
    if (StateManager.get('character_id'))
      params.append('character_id', StateManager.get('character_id'));
    if (StateManager.get('persona_id'))
      params.append('persona_id', StateManager.get('persona_id'));
    var qs = params.toString();
    if (qs) url += '?' + qs;
    hxGet(url, {
      target: '[data-ui="arranger-item"][data-block-id="' + blockId + '"]',
      swap: 'outerHTML',
    });
  };

  function initArrangerSortable(list) {
    if (!list || typeof Sortable === 'undefined') return;
    if (list._sortable) list._sortable.destroy();
    var presetId = list.dataset.presetId || window.ARRANGER_PRESET_ID || '';
    if (!presetId) return;
    list._sortable = new Sortable(list, {
      animation: 150,
      ghostClass: 'sortable-ghost',
      handle: '.arranger-handle',
      onEnd: function () {
        var ids = Array.from(list.children)
          .map(function (c) {
            return c.dataset.blockId;
          })
          .filter(Boolean);
        var body = ids.map(function (id, idx) {
          return { id: id, position: idx };
        });
        hxJson(api.presetBlocks(presetId), 'PUT', { blocks: body }).then(function () {
          window.reloadPromptArranger(presetId);
        });
      },
    });
  }

  function updateArrangerReadout(scope) {
    scope = scope || document.getElementById('modal-arranger') || document;
    if (!scope.querySelectorAll) return;
    var items = scope.querySelectorAll('[data-ui="arranger-item"]');
    var words = 0;
    for (var i = 0; i < items.length; i++) {
      if (items[i].dataset.blockType !== 'text') continue;
      if (typeof window.countWords === 'function') words += window.countWords(items[i].dataset.blockContent || '');
    }
    var count = scope.querySelector('[data-ui="arranger-count"]');
    if (count) count.textContent = items.length;
    var wordEl = scope.querySelector('[data-ui="arranger-words"]');
    if (wordEl) wordEl.textContent = words.toLocaleString();
  }

  function initArranger(root) {
    if (!root) return;
    var lists = [];
    if (root.matches && root.matches('[data-ui="arranger-list"]')) lists.push(root);
    if (root.querySelectorAll) {
      lists = lists.concat(Array.prototype.slice.call(root.querySelectorAll('[data-ui="arranger-list"]')));
    }
    lists.forEach(initArrangerSortable);
    updateArrangerReadout(root.id === 'arranger-modal-body' ? root : null);
  }

  function afterSwap(e) {
    var detail = (e && e.detail) || {};
    var target = detail.target || detail.elt || (e && e.target);
    if (!target) return;
    if (
      target.id === 'arranger-content' ||
      target.id === 'arranger-modal-body' ||
      (target.querySelector && target.querySelector('[data-ui="arranger-list"]'))
    ) {
      initArranger(target);
    } else if (target.matches && target.matches('[data-ui="arranger-item"]')) {
      updateArrangerReadout();
    }
  }

  if (document.addEventListener) {
    document.addEventListener('htmx:afterSwap', afterSwap);
    document.addEventListener('htmx:oobAfterSwap', afterSwap);
  }

  window.openAddBlockPicker = function (presetId) {
    if (!presetId) return;
    window.openOptionPicker(
      [
        { value: 'text', label: 'Text (Custom Prompt)' },
        { value: 'char_description', label: 'Character Description' },
        { value: 'char_personality', label: 'Character Personality' },
        { value: 'char_blocks', label: 'Character Blocks' },
        { value: 'user_persona', label: 'User Persona' },
        { value: 'chat_history', label: 'Chat History' },
        { value: 'summary', label: 'Summary' },
      ],
      'Add Block',
      function (type) {
        window.addBlock(presetId, type, type === 'summary' ? 'Summary' : null);
      },
      { search: false },
    );
  };

  window.addBlock = function (pid, type, nameOverride = null, contentOverride) {
    if (!pid) return;
    type = type || 'text';
    if (contentOverride === undefined) {
      contentOverride = type === 'summary' ? summaryDefaults().template : '';
    }
    var name = nameOverride || type;
    hxJson(api.presetBlocks(pid), 'POST', {
      name: name,
      block_type: type,
      content: contentOverride,
      role: 'system',
    }).then(function () {
      window.reloadPromptArranger(pid);
    });
  };

  function setSummaryEnabled(enabled) {
    enabled = !!enabled;
    var hidden = document.getElementById('summary-settings-enabled');
    if (hidden) hidden.value = enabled ? '1' : '0';
    var sw = document.querySelector('[data-ui="summary-enabled"]');
    if (sw) {
      sw.classList.toggle('active', enabled);
      sw.setAttribute('aria-checked', enabled ? 'true' : 'false');
    }
    var children = document.querySelector('[data-ui="summary-settings-children"]');
    if (children) {
      children.classList.toggle('opacity-40', !enabled);
      children.classList.toggle('grayscale', !enabled);
      children.classList.toggle('pointer-events-none', !enabled);
      children.setAttribute('aria-disabled', enabled ? 'false' : 'true');
      ['textarea', 'input', 'button'].forEach(function (tag) {
        children.querySelectorAll(tag).forEach(function (el) {
          if (el.type === 'hidden' || el.getAttribute('type') === 'hidden') return;
          el.disabled = !enabled;
        });
      });
    }
    var restore = document.getElementById('summary-settings-restore');
    if (restore) restore.disabled = !enabled;
  }

  function setSummaryProvider(value) {
    var hidden = document.getElementById('summary-settings-provider');
    if (!hidden) return;
    hidden.value = value || '';
    var scope = document.querySelector('[data-ui="summary-provider-field"]');
    var label = '';
    if (scope && scope.querySelectorAll) {
      scope.querySelectorAll('[data-value]').forEach(function (opt) {
        if ((opt.dataset.value || '') === (value || '')) label = opt.textContent.trim();
      });
    }
    var root = hidden.closest ? hidden.closest('[x-data]') : null;
    if (root && root.dispatchEvent && typeof CustomEvent !== 'undefined') {
      root.dispatchEvent(new CustomEvent('custom-select:set', { detail: { value: value || '', label: label } }));
    }
  }

  function updateSummaryInstructionCount() {
    var ta = document.getElementById('summary-settings-instruction');
    var el = document.getElementById('summary-settings-instruction-count');
    if (!ta || !el) return;
    el.textContent = typeof window.wordCountLabel === 'function' ? window.wordCountLabel(ta.value) : '';
  }

  window.updateSummaryInstructionCount = updateSummaryInstructionCount;

  function fillSummarySettings(settings) {
    settings = settings || {};
    setSummaryEnabled(settings.active);
    var instruction = document.getElementById('summary-settings-instruction');
    if (instruction) instruction.value = settings.instruction || '';
    updateSummaryInstructionCount();
    var keep = document.getElementById('summary-settings-keep');
    if (keep) keep.value = settings.keep != null ? settings.keep : '';
    var maxTokens = document.getElementById('summary-settings-max-tokens');
    if (maxTokens) maxTokens.value = settings.max_tokens != null ? settings.max_tokens : '';
    setSummaryProvider(settings.provider_id || '');
  }

  window.openSummarySettings = function () {
    var presetId = currentPresetId();
    if (!presetId) return;
    activeSummaryPresetId = presetId;
    hxFetch(api.presetSettings(presetId))
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (data) {
        fillSummarySettings((data && data.summary) || {});
        window.openModal('modal-summary-settings');
      })
      .catch(function (e) {
        window.showErrorToast('Could not load summary settings: ' + e.message);
      });
  };

  window.toggleSummarySetting = function (el) {
    var hidden = document.getElementById('summary-settings-enabled');
    var next = !(hidden && hidden.value === '1');
    setSummaryEnabled(next);
    if (hidden && hidden.dispatchEvent && typeof Event !== 'undefined')
      hidden.dispatchEvent(new Event('change', { bubbles: true }));
  };

  window.restoreSummaryInstruction = function () {
    var ta = document.getElementById('summary-settings-instruction');
    if (!ta) return;
    ta.value = summaryDefaults().instruction || window.SUMMARY_DEFAULT_INSTRUCTION || '';
    updateSummaryInstructionCount();
    if (ta.dispatchEvent && typeof Event !== 'undefined')
      ta.dispatchEvent(new Event('input', { bubbles: true }));
  };

  window.saveSummarySettings = function () {
    var presetId = activeSummaryPresetId || currentPresetId();
    if (!presetId) return;
    var payload = {
      summary: {
        enabled: document.getElementById('summary-settings-enabled').value === '1',
        instruction: document.getElementById('summary-settings-instruction').value,
        keep: parseInt(document.getElementById('summary-settings-keep').value, 10) || 0,
        max_tokens: parseInt(document.getElementById('summary-settings-max-tokens').value, 10) || 0,
        provider_id: document.getElementById('summary-settings-provider').value,
      },
    };
    hxJson(api.presetSettings(presetId), 'PUT', payload)
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function () {
        window.closeModal('modal-summary-settings', { discard: true });
        window.reloadPromptArranger(presetId);
        window.showSuccessToast('Summary settings saved');
      })
      .catch(function (e) {
        window.showErrorToast('Could not save summary settings: ' + e.message);
      });
  };

  window.uploadBlockMedia = function (input) {
    const { presetId, blockId } = arrangerBlockRef(input);
    if (!presetId || !blockId || !input.files || !input.files[0]) return;
    const formData = new FormData();
    formData.append('file', input.files[0]);
    hxFetch(api.presetBlockImages(presetId, blockId), {
      method: 'POST',
      body: formData,
    }).then(function () {
      window.refreshSingleBlock(presetId, blockId);
    });
  };

  window.deleteBlockMedia = function (el) {
    const container = el.closest ? el.closest('[data-image-id]') : null;
    const imageId = container ? container.dataset.imageId : '';
    const { presetId, blockId } = arrangerBlockRef(container);
    if (!presetId || !blockId || !imageId) return;
    hxJson(api.presetBlockImage(presetId, blockId, imageId), 'DELETE').then(function () {
      window.refreshSingleBlock(presetId, blockId);
    });
  };

  window.handleArrangerBlockUpdate = function (el, payload) {
    const { presetId, blockId } = arrangerBlockRef(el);
    if (!presetId || !blockId) return;
    hxJson(api.presetBlock(presetId, blockId), 'PATCH', payload).then(function () {
      window.refreshSingleBlock(presetId, blockId);
    });
  };

  window.handleArrangerBlockDelete = function (el) {
    const { presetId, blockId } = arrangerBlockRef(el);
    if (!presetId || !blockId) return;
    window.customConfirm('Delete block?', function () {
      hxJson(api.presetBlock(presetId, blockId), 'DELETE').then(function (r) {
        if (r.ok) window.reloadPromptArranger(presetId);
      });
    });
  };

  if (document.getElementById) {
    initArranger(document.getElementById('modal-arranger'));
  }
})();
