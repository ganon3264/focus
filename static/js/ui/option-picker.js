// Shared option picker — powers #modal-select-option (OpenRouter route/quant,
// theme pickers, ...). Open with window.openOptionPicker(options, title, cb, opts).
(function () {
  var _callback = null;

  window.openOptionPicker = function (options, title, callback, opts) {
    opts = opts || {};
    _callback = callback || null;
    function open() {
      var el = document.getElementById('modal-select-option');
      if (!el) return;
      try {
        var data = Alpine.$data(el);
        data.options = options || [];
        data.title = title || 'Select';
        data.search = '';
        data.searchable = opts.search !== false;
      } catch (e) {}
      window.openModal('modal-select-option');
    }
    if (!window.Alpine && window.ensureAlpine) {
      window.ensureAlpine().then(function () { setTimeout(open, 0); }, open);
      return;
    }
    open();
  };

  document.addEventListener('option-selected', function (e) {
    if (_callback) {
      var cb = _callback;
      _callback = null;
      cb(e.detail.value, e.detail.label);
    }
  });
})();
