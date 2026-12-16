(function () {
  // Display/input preferences. Loaded synchronously in <head> so the reading
  // width and the clock mode are in force before the first paint.
  var prefs = Object.assign({}, window.PREFS || {});
  var root = document.documentElement;

  var lastLayout = '';

  function applyWidth(width) {
    if (typeof width === 'number' && isFinite(width)) {
      root.style.setProperty('--chat-content-width', 'min(100%, ' + width + 'px)');
    }
  }

  function apply() {
    applyWidth(prefs.chat_width);
    if (prefs.clock) root.dataset.clock = prefs.clock;
    if (prefs.text_size) root.dataset.textSize = prefs.text_size;

    // A pruned row carries the pixel height it had when it was skeletonised, so
    // new geometry has to re-measure them all.
    var layout = prefs.chat_width + 'x' + prefs.text_size;
    if (lastLayout && lastLayout !== layout && window._unpruneAllMessages) window._unpruneAllMessages();
    lastLayout = layout;
  }

  function announce(keys) {
    for (var i = 0; i < keys.length; i++) {
      window.dispatchEvent(new CustomEvent('prefs-changed', {
        detail: { key: keys[i], value: prefs[keys[i]], all: Object.assign({}, prefs) },
      }));
    }
  }

  function adopt(saved, keys) {
    if (saved && typeof saved === 'object') prefs = saved;
    apply();
    announce(keys);
  }

  function failed(previous, keys) {
    prefs = previous;
    apply();
    announce(keys);
    if (window.showErrorToast) window.showErrorToast('Could not save preferences');
  }

  function set(patch) {
    var previous = prefs;
    var keys = Object.keys(patch);
    prefs = Object.assign({}, prefs, patch);
    apply();
    return window.hxJson(window.api.settingsPrefs, 'PUT', patch)
      .then(function (resp) {
        if (!resp.ok) throw new Error('save failed');
        return resp.json();
      })
      .then(function (saved) {
        adopt(saved, keys);
        return prefs;
      })
      .catch(function () {
        failed(previous, keys);
      });
  }

  // Drops the stored blob, so the server answers with its own defaults — the
  // one definition of "default" and the reason this needs no key list.
  function reset() {
    var previous = prefs;
    var keys = Object.keys(prefs);
    return window.hxJson(window.api.settingsPrefs, 'DELETE')
      .then(function (resp) {
        if (!resp.ok) throw new Error('reset failed');
        return resp.json();
      })
      .then(function (saved) {
        adopt(saved, keys);
        return prefs;
      })
      .catch(function () {
        failed(previous, keys);
      });
  }

  // Every `[data-pref]` control in `root` takes its state from `prefs`, so a
  // new preference needs a row, not a branch here.
  function syncForm(root, overrides) {
    if (!root || !root.querySelectorAll) return;

    var controls = root.querySelectorAll('[data-pref]');
    for (var i = 0; i < controls.length; i++) {
      var el = controls[i];
      var key = el.dataset.pref;
      var value = overrides && Object.prototype.hasOwnProperty.call(overrides, key)
        ? overrides[key]
        : prefs[key];
      if (el.classList.contains('chip')) {
        el.classList.toggle('active', el.dataset.value === String(value));
      } else if (el.classList.contains('switch')) {
        el.classList.toggle('active', value === true);
        if (el.getAttribute && el.getAttribute('role') === 'switch') {
          el.setAttribute('aria-checked', String(value === true));
        }
      } else if (el.value !== undefined) {
        el.value = value;
      }
    }
  }

  window.Prefs = {
    get: function (key) { return prefs[key]; },
    all: function () { return Object.assign({}, prefs); },
    set: set,
    reset: reset,
  };

  // Chips, switches, the width slider and its pixel field write through one verb.
  window.actionSetPref = function (el, e) {
    var key = el.dataset.pref;
    if (!key) return;
    var body = document.getElementById('prefs-body');

    // A drag previews live but only a release commits; the pixel field commits
    // when it changes, so a half-typed number is never sent.
    if (e) {
      if (e.type === 'input') {
        if (el.type === 'range') {
          var preview = {};
          preview[key] = Number(el.value);
          applyWidth(preview[key]);
          syncForm(body, preview);
        }
        return;
      }
      var isField = el.tagName === 'INPUT';
      if (isField !== (e.type === 'change')) return;
    }

    var current = prefs[key];
    var value = el.dataset.value !== undefined ? el.dataset.value : el.value;

    if (el.dataset.toggle !== undefined) value = !current;
    else if (typeof current === 'boolean') value = value === 'true';
    else if (typeof current === 'number') value = Number(value);

    if (typeof value === 'number' && !isFinite(value)) {
      syncForm(body);
      return;
    }

    var patch = {};
    patch[key] = value;
    var pending = set(patch);
    syncForm(body);
    pending.then(function () { syncForm(body); });
  };

  window.actionResetPrefs = function () {
    var body = document.getElementById('prefs-body');
    window.openConfirmModal('Restore every display preference to its default?', function () {
      window.Prefs.reset().then(function () { syncForm(body); });
    });
  };

  apply();
})();
