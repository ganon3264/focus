(function () {
  // Preset variable editing: sortable option lists, the per-group refresh
  // helpers, and the option editor modal. Rendered by
  // presets/preset-variables.html, which calls initVarSortables on each swap.
  var _currentVarBlockId = null;
  var _currentPresetId = null;

  window.updateVarPositions = function (presetId) {
    let pos = -1000;
    const updates = [];
    document
      .querySelectorAll(`#preset-variables-sortable-${presetId} [data-ui="sortable-var-options"]`)
      .forEach((groupBody) => {
        groupBody.querySelectorAll('[data-ui="var-option-item"]').forEach((opt) => {
          updates.push({ id: opt.dataset.id, position: pos++ });
        });
      });

    hxJson(api.presetBlocks(presetId), 'PUT', { blocks: updates });
  };

  window.initVarSortables = function (presetId) {
    const groupContainer = document.getElementById('preset-variables-sortable-' + presetId);
    if (groupContainer) {
      if (groupContainer._sortable) groupContainer._sortable.destroy();
      groupContainer._sortable = new Sortable(groupContainer, {
        animation: 150,
        ghostClass: 'sortable-ghost',
        handle: '.grip',
        onEnd: () => window.updateVarPositions(presetId),
      });

      groupContainer.querySelectorAll('[data-ui="sortable-var-options"]').forEach((optContainer) => {
        if (optContainer._sortable) optContainer._sortable.destroy();
        optContainer._sortable = new Sortable(optContainer, {
          animation: 150,
          ghostClass: 'sortable-ghost',
          onEnd: () => window.updateVarPositions(presetId),
        });
      });
    }
  };

  window.reloadPresetVariables = function (presetId) {
    hxGet('/partials/preset-variables/' + presetId, {
      target: '#preset-variables-container-' + presetId,
      swap: 'outerHTML',
    }).then(() => setTimeout(() => window.initVarSortables(presetId), 50));
  };

  window.refreshSingleVarGroup = function (presetId, groupName) {
    var sel = '[data-ui="var-group-container"][data-group-name="' + CSS.escape(groupName) + '"]';
    if (!document.querySelector(sel)) return;
    hxGet('/partials/preset-variables/' + presetId + '/group/' + encodeURIComponent(groupName), {
      target: sel,
      swap: 'outerHTML',
    }).then(function () {
      var group = document.querySelector(sel);
      if (group && !group.querySelector('[data-ui="var-option-item"]')) {
        group.remove();
        group = null;
      }
      if (!group) {
        var outer = document.getElementById('preset-variables-container-' + presetId);
        if (outer && !outer.querySelector('[data-ui="var-group-container"]')) {
          var sortable = outer.querySelector('[data-ui~="var-groups-list"]');
          if (sortable) sortable.innerHTML = '<div class="text-muted text-sm mb-2">No variables configured.</div>';
        }
      }
      setTimeout(function () { window.initVarSortables(presetId); }, 50);
    });
  };

  function findVarGroupForBlock(blockId) {
    var groups = document.querySelectorAll('[data-ui="var-group-ids"]');
    for (var i = 0; i < groups.length; i++) {
      var ids = (groups[i].dataset.ids || '').split(',');
      for (var j = 0; j < ids.length; j++) {
        if (ids[j].trim() === String(blockId)) return groups[i];
      }
    }
    return null;
  }

  function refreshVarGroupForBlock(presetId, blockId) {
    var idsEl = findVarGroupForBlock(blockId);
    if (idsEl) {
      var container = idsEl.closest('[data-ui="var-group-container"]');
      if (container) {
        var gname = container.getAttribute('data-group-name');
        if (gname) {
          window.refreshSingleVarGroup(presetId, gname);
          return;
        }
      }
    }
    window.reloadPresetVariables(presetId);
  }

  window.handleVarUpdate = function (el) {
    const row = el.closest('[data-preset-id]');
    if (!row) return;
    const presetId = row.dataset.presetId;
    const blockId = el.dataset.varId;
    const payload = { enabled: el.classList.contains('active') ? 0 : 1 };
    hxJson(api.presetBlock(presetId, blockId), 'PATCH', payload).then(function () {
      refreshVarGroupForBlock(presetId, blockId);
    });
  };

  window.handleVarDelete = function (el) {
    const row = el.closest('[data-preset-id]');
    if (!row) return;
    const presetId = row.dataset.presetId;
    const blockId = el.dataset.varId;
    hxJson(api.presetBlock(presetId, blockId), 'DELETE').then(function () {
      refreshVarGroupForBlock(presetId, blockId);
    });
  };

  window.openVarEditModal = function (el) {
    const presetId =
      el.dataset.presetId ||
      (el.closest('[data-preset-id]') ? el.closest('[data-preset-id]').dataset.presetId : null);
    const blockId = el.dataset.varId || null;
    const groupName = el.dataset.varName || '';
    const optionLabel = el.dataset.varLabel || '';
    _currentVarBlockId = blockId;
    _currentPresetId = presetId;
    document.querySelector('#var-edit-modal [data-ui="modal-title"]').innerText = blockId
      ? 'Edit Variable Option'
      : 'Add New Variable Option';
    document.getElementById('var-modal-group').value = groupName || '';
    document.getElementById('var-modal-label').value = optionLabel || '';
    document.getElementById('var-modal-content').value = '';
    if (blockId) {
      hxFetch(api.presetBlock(presetId, blockId))
        .then(function (r) {
          return r.json();
        })
        .then(function (data) {
          document.getElementById('var-modal-content').value = data.content || '';
          window.openModal('var-edit-modal');
        });
    } else {
      window.openModal('var-edit-modal');
    }
  };

  window.saveVarModal = function () {
    if (!_currentPresetId) return;
    const group = document.getElementById('var-modal-group').value.trim() || 'Variable';
    const label = document.getElementById('var-modal-label').value.trim() || 'Option';
    const content = document.getElementById('var-modal-content').value;
    const combinedName = group + ':' + label;
    const presetId = _currentPresetId;
    const varBlockId = _currentVarBlockId;

    if (varBlockId) {
      hxJson(api.presetBlock(presetId, varBlockId), 'PATCH', { name: combinedName, content: content })
      .then(function () {
        window.closeModal('var-edit-modal', { discard: true });
        window.refreshSingleVarGroup(presetId, group);
      });
    } else {
      hxJson(api.presetBlocks(presetId), 'POST', {
        name: combinedName,
        block_type: 'variable',
        content: content,
        role: 'system',
      }).then(function () {
        window.closeModal('var-edit-modal', { discard: true });
        window.reloadPresetVariables(presetId);
      });
    }
  };
})();
