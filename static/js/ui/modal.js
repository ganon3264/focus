(function () {
  // Modal lifecycle controller — single owner of open/close/stack/ESC/dirty.
  // Dirty tracking is opt-in per modal via data attributes on the overlay:
  //   data-dirty-fields="sel1, sel2"   fields to compare (snapshot on open)
  //   data-dirty-label="this message"  or "#selector" resolved at confirm time
  // UI elements inside the overlay:
  //   [data-dirty-hint]  toggles .hidden
  //   [data-dirty-save]  toggles .disabled + .opacity-50
  // State changes dispatch `dirty-changed` CustomEvent on window: {id, dirty}.

  var stack = [];
  var registry = {};
  var dirtyStates = {};
  var openHooks = {};
  var closeHooks = {};

  function overlay(id) {
    return document.getElementById(id);
  }

  function ensureRegistered(id, ov) {
    var cfg = registry[id];
    if (cfg && cfg.ov === ov) return;
    // Overlays can be recreated by htmx swaps (e.g. providers modal body),
    // so always re-attach to the current node.
    var fieldsAttr = (ov.getAttribute('data-dirty-fields') || '').trim();
    cfg = {
      ov: ov,
      fields: fieldsAttr
        ? fieldsAttr.split(',').map(function (s) { return s.trim(); }).filter(Boolean)
        : [],
      label: ov.getAttribute('data-dirty-label') || null,
    };
    registry[id] = cfg;
    if (cfg.fields.length) {
      ov.addEventListener('input', function () { ModalController.refresh(id); });
      ov.addEventListener('change', function () { ModalController.refresh(id); });
    }
  }

  function fieldsOf(id) {
    var cfg = registry[id];
    if (!cfg || !cfg.fields.length) return [];
    var ov = overlay(id);
    if (!ov) return [];
    var out = [];
    var seen = {};
    cfg.fields.forEach(function (sel) {
      var nodes = ov.querySelectorAll(sel);
      for (var i = 0; i < nodes.length; i++) {
        var f = nodes[i];
        var key = f.id || f.name || ('f' + out.length);
        if (seen[key]) continue;
        seen[key] = true;
        out.push({ key: key, el: f });
      }
    });
    return out;
  }

  function setDirtyUI(id, d) {
    var ov = overlay(id);
    if (!ov) return;
    ov.querySelectorAll('[data-dirty-hint]').forEach(function (el) {
      el.classList.toggle('hidden', !d);
    });
    ov.querySelectorAll('[data-dirty-save]').forEach(function (el) {
      el.disabled = !d;
      el.classList.toggle('opacity-50', !d);
    });
  }

  function emitDirty(id, d) {
    if (window.dispatchEvent) {
      window.dispatchEvent(new CustomEvent('dirty-changed', { detail: { id: id, dirty: d } }));
    }
  }

  function applyState(id, d) {
    setDirtyUI(id, d);
    emitDirty(id, d);
  }

  // Checkboxes/radios carry their state on .checked; their .value is a fixed
  // token ("on" or the radio's own value) that never changes, so comparing
  // .value would silently ignore those fields.
  function fieldValue(el) {
    if (el.type === 'checkbox' || el.type === 'radio') return el.checked ? '1' : '0';
    return el.value || '';
  }

  function capture(id) {
    var snap = {};
    fieldsOf(id).forEach(function (f) { snap[f.key] = fieldValue(f.el); });
    dirtyStates[id] = { snapshot: snap, dirty: false, sources: {} };
    applyState(id, false);
  }

  function recompute(id) {
    var st = dirtyStates[id];
    if (!st) return;
    var d = false;
    Object.keys(st.sources).forEach(function (k) {
      if (st.sources[k]) d = true;
    });
    fieldsOf(id).forEach(function (f) {
      var base = st.snapshot[f.key];
      if (base === undefined) {
        st.snapshot[f.key] = fieldValue(f.el);
        return;
      }
      if (fieldValue(f.el) !== base) d = true;
    });
    if (st.dirty !== d) {
      st.dirty = d;
      applyState(id, d);
    }
  }

  function labelOf(id) {
    var cfg = registry[id];
    if (!cfg || !cfg.label) return null;
    var l = cfg.label;
    if (l.indexOf('#') === 0) {
      var ov = overlay(id);
      if (!ov) return null;
      var el = ov.querySelector(l);
      return el ? (el.value || el.textContent || '').trim() || null : null;
    }
    return l;
  }

  function forceClose(id) {
    var ov = overlay(id);
    var wasOpen = !!ov && !ov.classList.contains('hidden');
    if (ov) ov.classList.add('hidden');
    var idx = stack.indexOf(id);
    if (idx >= 0) stack.splice(idx, 1);
    delete dirtyStates[id];
    if (wasOpen && closeHooks[id]) {
      closeHooks[id].forEach(function (fn) { fn(id); });
    }
  }

  var ModalController = {
    open: function (id) {
      var ov = overlay(id);
      if (!ov) return;
      ensureRegistered(id, ov);
      var wasHidden = ov.classList.contains('hidden');
      ov.classList.remove('hidden');
      var idx = stack.indexOf(id);
      if (idx >= 0) stack.splice(idx, 1);
      stack.push(id);
      if (wasHidden && openHooks[id]) {
        openHooks[id].forEach(function (fn) { fn(id); });
      }
      if (wasHidden || !dirtyStates[id]) capture(id);
    },

    close: function (id, opts) {
      opts = opts || {};
      if (!opts.discard && ModalController.isDirty(id)) {
        var label = labelOf(id);
        window.openConfirmModal(
          'Discard unsaved changes' + (label ? ' to "' + label + '"' : '') + '?',
          function () { forceClose(id); },
          { text: true },
        );
        return;
      }
      forceClose(id);
    },

    closeTop: function () {
      if (!stack.length) return;
      ModalController.close(stack[stack.length - 1]);
    },

    isOpen: function (id) {
      return stack.indexOf(id) !== -1;
    },

    isDirty: function (id) {
      var st = dirtyStates[id];
      return !!(st && st.dirty);
    },

    setDirty: function (id, val) {
      ModalController.setDirtySource(id, 'extra', val);
    },

    setDirtySource: function (id, key, val) {
      var st = dirtyStates[id];
      if (!st) return;
      st.sources[key] = !!val;
      recompute(id);
    },

    refresh: function (id) {
      recompute(id);
    },

    recapture: function (id) {
      if (!overlay(id)) return;
      capture(id);
    },

    onOpen: function (id, fn) {
      (openHooks[id] = openHooks[id] || []).push(fn);
    },

    onClose: function (id, fn) {
      (closeHooks[id] = closeHooks[id] || []).push(fn);
    },
  };

  window.ModalController = ModalController;

  window.openModal = function (id) {
    ModalController.open(id);
  };

  window.closeModal = function (id, opts) {
    ModalController.close(id, opts);
  };

  // ESC: confirm modal first (it is Cancel for whatever it is asking about and
  // is itself on the stack), then topmost modal.
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' && e.keyCode !== 27) return;
    if (window.closeConfirmModal && ModalController.isOpen('global-confirm-modal')) {
      window.closeConfirmModal();
      return;
    }
    if (stack.length) {
      ModalController.closeTop();
    }
  });

  // Programmatic pickers (option picker, custom selects) don't fire input events.
  document.addEventListener('option-selected', recomputeOpen);
  document.addEventListener('custom-select:set', recomputeOpen);

  function recomputeOpen() {
    stack.slice().forEach(function (id) { recompute(id); });
  }

  // Register overlays present at load (overlays are static in the DOM).
  function registerStatic() {
    var ovs = document.querySelectorAll('[data-ui="modal-overlay"]');
    for (var i = 0; i < ovs.length; i++) {
      ensureRegistered(ovs[i].id, ovs[i]);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', registerStatic);
  } else {
    registerStatic();
  }

  // Always-refresh loaders for the entity modal grids. Exposed so the Refresh
  // registry can re-render an open grid when its resource changes; the onOpen
  // hooks call them too. Mirrors modal-providers (unconditional refetch).
  window.reloadCharacterCards = function () {
    return hxGet(window.api.partials.charactersModal + '?current_character_id=' + (StateManager.get('character_id') || ''), { target: '#characters-modal-body-inner', swap: 'innerHTML' })
      .then(function () {
        if (window.syncCardHighlight)
          window.syncCardHighlight({ gridId: 'char-modal-grid', stateKey: 'character_id', cardPrefix: 'char-card-' });
      });
  };

  window.reloadPersonaCards = function () {
    return hxGet(window.api.partials.personasModal + '?current_persona_id=' + (StateManager.get('persona_id') || ''), { target: '#personas-modal-body-inner', swap: 'innerHTML' })
      .then(function () {
        if (window.syncCardHighlight)
          window.syncCardHighlight({ gridId: 'persona-modal-grid', stateKey: 'persona_id', cardPrefix: 'persona-card-' });
      });
  };

  ModalController.onOpen('modal-characters', function () {
    window.reloadCharacterCards();
  });

  ModalController.onOpen('modal-personas', function () {
    window.reloadPersonaCards();
  });

  ModalController.onOpen('modal-presets', function () {
    window.reloadPresetsModal();
  });

  ModalController.onOpen('modal-providers', function () {
    hxGet(window.api.partials.providersModal, { target: '#providers-modal-body-inner', swap: 'innerHTML' })
      .then(function () {
        if (window.syncProviderHighlight) window.syncProviderHighlight(StateManager.get('provider_id'));
      });
  });

  ModalController.onOpen('modal-system', function () {
    if (window.Refresh) {
      Refresh.load('regexList');
      Refresh.load('tools');
      Refresh.load('extensions');
      Refresh.load('backups');
      Refresh.load('usageStats');
      return;
    }
    if (window.reloadRegexScripts) window.reloadRegexScripts();
    if (window.reloadToolsState) window.reloadToolsState();
    if (window.reloadExtensionsState) window.reloadExtensionsState();
    if (window.BackupManager) BackupManager.loadList();
  });

  ModalController.onOpen('modal-arranger', function () {
    var pid = StateManager.get('preset_id');
    var body = document.getElementById('arranger-modal-body');
    if (!body) return;
    if (!pid) {
      if (document.querySelector('#arranger-modal-body [data-preset-id]')) {
        body.innerHTML = '<div class="text-muted text-center mt-4">Select a preset first.</div>';
      }
      return;
    }
    var current = document.querySelector('#arranger-modal-body [data-preset-id]');
    if (!current || current.dataset.presetId !== pid) {
      window.reloadPromptArranger(pid);
    }
  });
})();
