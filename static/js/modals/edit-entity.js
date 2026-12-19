(function () {
  // The arranger's rail count lives outside #arranger-content (the swap target),
  // so it is re-read after the swap, never from the hxGet promise.
  document.addEventListener('htmx:afterSwap', function (e) {
    var target = e.detail && e.detail.target;
    if (!target || target.id !== 'arranger-content') return;
    var label = document.querySelector('#modal-arranger [data-ui="arranger-count"]');
    if (!label) return;
    label.textContent = target.querySelectorAll('[data-ui="arranger-item"]').length;
  });

  window.reloadPromptArranger = function (presetId) {
    // The arranger content lives inside a stable #arranger-content wrapper
    // (header hint stays outside it), so reloading only swaps the content.
    if (!document.getElementById('arranger-content')) return Promise.resolve();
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

  window.createEditModalHandlers = function (cfg) {
    var P = cfg.dataPrefix;
    var eid = function (suf) {
      return document.getElementById(cfg.idPrefix + suf);
    };
    var mid = cfg.modalId;

    var media = window.EntityMedia.create({
      idPrefix: cfg.idPrefix,
      sectionId: cfg.mediaSectionId,
      mediaIdPrefix: cfg.mediaIdPrefix,
      apiImages: cfg.apiImages,
      apiImage: cfg.apiImage,
      apiAvatar: cfg.apiAvatar,
      onDirty: function (val) {
        if (window.ModalController) ModalController.setDirty(cfg.modalId, val);
      },
    });

    function reloadArrangerIfActive(id) {
      if (!window.StateManager || StateManager.get(cfg.stateKey) !== id || !window.reloadPromptArranger) return;
      var pid = StateManager.get('preset_id');
      if (pid) window.reloadPromptArranger(pid);
    }

    var descEl = eid('-desc');
    var descCountEl = eid('-desc-count');

    function updateDescCount() {
      if (!descEl || !descCountEl) return;
      descCountEl.textContent = window.wordCountLabel(descEl.value);
    }

    if (descEl) descEl.addEventListener('input', updateDescCount);

    window[cfg.uploadFileFn] = function (file) {
      media.stageFile(file);
    };

    window[cfg.uploadFn] = function (input) {
      if (!input.files || !input.files[0]) return;
      media.stageFile(input.files[0]);
      input.value = '';
    };

    window[cfg.deleteFn] = function (imageId) {
      media.remove(imageId);
    };

    window[cfg.avatarFn] = function (input) {
      media.avatarInput(input);
    };

    window[cfg.openFn] = function (btn) {
      var id = btn.dataset[P + 'Id'] || '';
      eid('-id').value = id;
      var name = btn.dataset[P + 'Name'] || '';
      eid('-name').value = name;
      eid('-desc').value = btn.dataset[P + 'Desc'] || '';
      updateDescCount();
      var groupInput = eid('-group');
      if (groupInput) groupInput.value = btn.dataset[P + 'Group'] || '';
      var imgPath = btn.dataset[P + 'Image'];
      var prev = eid('-image-preview');
      var ph = eid('-image-placeholder');
      if (imgPath) {
        prev.src = window.assetUrl(imgPath) + '?t=' + new Date().getTime();
        prev.style.display = 'block';
        ph.style.display = 'none';
      } else {
        prev.style.display = 'none';
        ph.innerText = name ? name.charAt(0).toUpperCase() : '?';
        ph.style.display = 'block';
      }
      media.load(btn.dataset[P + 'Media'] || '[]');
      if (cfg.onOpen) cfg.onOpen(btn, { modalId: mid, id: id, eid: eid });
      window.openModal(mid);
    };

    window[cfg.submitFn] = function (e) {
      e.preventDefault();
      var id = eid('-id').value;
      if (!id) return;
      var form = window.resolveFormFromEvent(e);
      if (!form) return;
      var data = Object.fromEntries(new FormData(form));

      var chain = media.save(id)
        .then(function () {
          return hxJson(cfg.apiGet(id), 'PATCH', data);
        })
        .then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          media.reset();
          closeModal(mid, { discard: true });
          showSuccessToast(cfg.savedToast || 'Saved');
          if (cfg.editedEvent) {
            window.dispatchEvent(new CustomEvent(cfg.editedEvent, { detail: { id: id } }));
          }
          var isActive = StateManager.get(cfg.stateKey) === id;
          var viaRefresh = !!(window.Refresh && isActive);
          if (window.Refresh) {
            if (isActive) Refresh.changed(cfg.resource);
          } else {
            reloadArrangerIfActive(id);
          }
          if (!viaRefresh && cfg.cardEndpoint && cfg.gridId) {
            var targetId = cfg.cardPrefix + '-card-' + id;
            if (document.getElementById(targetId)) {
              var currentId = StateManager.get(cfg.stateKey) || '';
              var url = cfg.cardEndpoint + id
                + '?current_' + cfg.stateKey + '=' + encodeURIComponent(currentId);
              hxGet(url, {
                target: '#' + targetId,
                swap: 'outerHTML',
              }).then(function () {
                if (cfg.sortFn && window[cfg.sortFn]) {
                  window[cfg.sortFn](listSortMode(cfg.gridId));
                }
              });
            }
          }
        })
        .catch(function (err) {
          console.error(err);
          if (window.showErrorToast) window.showErrorToast('Failed to save');
        });
      return chain;
    };

    if (cfg.dropZoneSelector) {
      window.setupDropZone(cfg.dropZoneSelector, function (files) {
        files.forEach(function (f) {
          media.stageFile(f);
        });
      });
    }
  };
})();
