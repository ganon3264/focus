(function () {
  var GreetingEditor = {};

  function normalizeNewlines(s) {
    return typeof s === 'string' ? s.replace(/\r\n?/g, '\n') : s;
  }

  function canonical(list) {
    return list
      .filter(function (s) { return typeof s === 'string' && s.trim(); })
      .map(normalizeNewlines);
  }

  function metaFor(section) {
    var base = (section.id || '').replace(/-section$/, '');
    function control(suffix) {
      if (!base) return null;
      var el = document.getElementById(base + suffix);
      return el && section.contains(el) ? el : null;
    }
    return {
      section: section,
      ta: section.querySelector('textarea[name="greeting"]'),
      json: section.querySelector('input[name="greetings_json"]'),
      idx: section.querySelector('input[name="greeting_idx"]'),
      count: control('-count'),
      prev: control('-prev'),
      next: control('-next'),
      del: control('-delete'),
    };
  }

  GreetingEditor.mount = function (sectionId, opts) {
    var section = document.getElementById(sectionId);
    if (!section) return null;
    opts = opts || {};
    var modalId = opts.modalId;
    var onDirty = typeof opts.onDirty === 'function' ? opts.onDirty : null;

    var list = [];
    var idx = 0;
    var baseline = [];
    var active = false;

    section.setAttribute('data-greeting-editor', '');

    function notifyDirty() {
      if (onDirty) onDirty(controller.isDirty());
    }

    function updateControls(meta) {
      meta = meta || metaFor(section);
      var len = list.length;
      if (meta.json) meta.json.value = JSON.stringify(list);
      if (meta.idx) meta.idx.value = String(idx);
      if (meta.count) meta.count.textContent = len ? (idx + 1) + '/' + len : '0/0';
      if (meta.prev) meta.prev.disabled = !len || idx <= 0;
      if (meta.next) meta.next.disabled = !len || idx >= len - 1;
      if (meta.del) meta.del.disabled = !len;
    }

    function syncFromTextarea(ta) {
      if (!ta) return;
      var value = normalizeNewlines(ta.value);
      if (!list.length) {
        if (value) list = [value];
        return;
      }
      if (idx >= 0 && idx < list.length) {
        if (normalizeNewlines(list[idx]) !== value) {
          list[idx] = value;
        }
      }
    }

    function render() {
      if (!active) return;
      if (!list.length) {
        idx = 0;
      } else if (idx >= list.length) {
        idx = list.length - 1;
      } else if (idx < 0) {
        idx = 0;
      }
      var meta = metaFor(section);
      if (meta.ta) {
        meta.ta.value = list.length ? normalizeNewlines(list[idx] || '') : '';
        if (window.EditorHighlight && typeof window.EditorHighlight.refresh === 'function') {
          window.EditorHighlight.refresh(meta.ta);
        }
      }
      updateControls(meta);
      notifyDirty();
    }

    function step(delta) {
      if (!active) return;
      var meta = metaFor(section);
      syncFromTextarea(meta.ta);
      if (list.length) {
        idx = Math.min(Math.max(idx + delta, 0), list.length - 1);
      }
      render();
    }

    var controller = {
      load: function (raw) {
        var parsed = raw;
        if (typeof raw === 'string') {
          if (raw) {
            try { parsed = JSON.parse(raw); } catch (e) { parsed = []; }
          } else {
            parsed = [];
          }
        }
        if (!Array.isArray(parsed)) parsed = [];
        list = parsed.filter(function (g) { return typeof g === 'string'; });
        baseline = list.slice();
        idx = 0;
        active = true;
        render();
      },

      reset: function () {
        active = false;
        list = [];
        idx = 0;
        baseline = [];
        var meta = metaFor(section);
        if (meta.ta) meta.ta.value = '';
        updateControls(meta);
      },

      isDirty: function () {
        return active && JSON.stringify(canonical(list)) !== JSON.stringify(canonical(baseline));
      },

      input: function () {
        if (!active) return;
        var meta = metaFor(section);
        syncFromTextarea(meta.ta);
        updateControls(meta);
        notifyDirty();
      },

      prev: function () { step(-1); },

      next: function () { step(1); },

      add: function () {
        if (!active) return;
        var meta = metaFor(section);
        syncFromTextarea(meta.ta);
        list.push('');
        idx = list.length - 1;
        render();
        if (meta.ta && typeof meta.ta.focus === 'function') meta.ta.focus();
      },

      delete: function () {
        if (!active || !list.length) return;
        window.openConfirmModal('Delete this greeting variant?', function () {
          if (!active || !list.length) return;
          var meta = metaFor(section);
          syncFromTextarea(meta.ta);
          list.splice(Math.min(idx, list.length - 1), 1);
          idx = Math.min(idx, list.length - 1);
          if (idx < 0) idx = 0;
          render();
        });
      },
    };

    section.__greetingEditor = controller;

    if (modalId && window.ModalController && typeof window.ModalController.onClose === 'function') {
      window.ModalController.onClose(modalId, function () {
        controller.reset();
      });
    }

    return controller;
  };

  function controllerFor(el) {
    if (!el || typeof el.closest !== 'function') return null;
    var section = el.closest('[data-greeting-editor]');
    return section ? section.__greetingEditor || null : null;
  }

  ['input', 'prev', 'next', 'add', 'delete'].forEach(function (name) {
    GreetingEditor[name] = function (el) {
      var c = controllerFor(el);
      if (c) c[name]();
    };
  });

  window.GreetingEditor = GreetingEditor;
})();
