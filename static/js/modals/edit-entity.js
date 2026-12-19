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
    var secId = cfg.mediaSectionId;
    var sec = function () {
      return document.getElementById(secId);
    };
    var eid = function (suf) {
      return document.getElementById(cfg.idPrefix + suf);
    };
    var mid = cfg.modalId;

    // Deferred (non-destructive until Save) attachment/avatar state.
    var workingImages = []; // existing {id,image_path,mime_type} + staged {id,image_path,_file,_objectUrl}
    var removedIds = [];    // persisted image ids marked for deletion on Save
    var pendingAvatar = null; // { blob, objectUrl } staged cropped avatar
    var greetingList = [];
    var greetingIdx = 0;
    var greetingBaseline = null;
    var tmpCounter = 0;

    function makeObjectUrl(file) {
      if (typeof URL !== 'undefined' && URL.createObjectURL && file) {
        try { return URL.createObjectURL(file); } catch (e) { return ''; }
      }
      return '';
    }

    function revokeObjectUrl(url) {
      if (url && typeof URL !== 'undefined' && URL.revokeObjectURL) {
        try { URL.revokeObjectURL(url); } catch (e) {}
      }
    }

    // Browsers normalize \r\n/\r to \n in textarea values, while the stored
    // greetings_json keeps them raw — normalize before comparing so plain
    // navigation doesn't show up as an edit.
    function normalizeNewlines(s) {
      return typeof s === 'string' ? s.replace(/\r\n?/g, '\n') : s;
    }

    function setModalDirty(val) {
      if (window.ModalController) ModalController.setDirty(mid, val);
    }

    function setGreetingDirty(val) {
      if (window.ModalController && ModalController.setGreetingDirty) {
        ModalController.setGreetingDirty(mid, val);
      }
    }

    function renderMedia() {
      var s = sec();
      if (!s) return;
      Array.from(s.querySelectorAll('[data-image-id]')).forEach(function (el) {
        el.remove();
      });
      var addBtn = s.querySelector('[data-ui="block-media-btn"]');
      workingImages.forEach(function (m) {
        var div = window.buildMediaThumbnail(
          { id: m.id, image_path: m.image_path, mime_type: m.mime_type },
          function () { window[cfg.deleteFn](m.id); },
          cfg.mediaIdPrefix,
        );
        s.insertBefore(div, addBtn);
      });
      var ph = s.querySelector('[data-ui="block-media-placeholder"]');
      if (ph) ph.style.display = workingImages.length ? 'none' : 'block';
    }

    function reloadArrangerIfActive(id) {
      if (!window.StateManager || StateManager.get(cfg.stateKey) !== id || !window.reloadPromptArranger) return;
      var pid = StateManager.get('preset_id');
      if (pid) window.reloadPromptArranger(pid);
    }

    // A description is the longest thing in the form; its size is the number
    // people actually want to see while writing it.
    var descEl = eid('-desc');
    var descCountEl = eid('-desc-count');

    function updateDescCount() {
      if (!descEl || !descCountEl) return;
      descCountEl.textContent = window.wordCountLabel(descEl.value);
    }

    if (descEl) descEl.addEventListener('input', updateDescCount);

    function greetingMeta() {
      if (!cfg.greetingSectionId) return null;
      var section = document.getElementById(cfg.greetingSectionId);
      if (!section) return null;
      return {
        section: section,
        ta: section.querySelector('textarea[name="greeting"]'),
        json: section.querySelector('input[name="greetings_json"]'),
        idx: section.querySelector('input[name="greeting_idx"]'),
        count: section.querySelector('#' + cfg.idPrefix + '-greeting-count'),
        prev: section.querySelector('#' + cfg.idPrefix + '-greeting-prev'),
        next: section.querySelector('#' + cfg.idPrefix + '-greeting-next'),
        del: section.querySelector('#' + cfg.idPrefix + '-greeting-delete'),
      };
    }

    function syncGreetingFromTextarea(ta) {
      if (!ta) return;
      var value = normalizeNewlines(ta.value);
      if (!greetingList.length) {
        if (value) greetingList = [value];
      } else if (greetingIdx >= 0 && greetingIdx < greetingList.length) {
        greetingList[greetingIdx] = value;
      }
    }

    function updateGreetingControls(meta) {
      meta = meta || greetingMeta();
      if (!meta) return;
      var len = greetingList.length;
      if (meta.json) meta.json.value = JSON.stringify(greetingList);
      if (meta.idx) meta.idx.value = String(greetingIdx);
      if (meta.count) meta.count.textContent = len ? (greetingIdx + 1) + '/' + len : '0/0';
      if (meta.prev) meta.prev.disabled = !len || greetingIdx <= 0;
      if (meta.next) meta.next.disabled = !len || greetingIdx >= len - 1;
      if (meta.del) meta.del.disabled = !len;
    }

    function renderGreetingState() {
      var meta = greetingMeta();
      if (!meta) return;
      if (!greetingList.length) {
        greetingIdx = 0;
      } else if (greetingIdx >= greetingList.length) {
        greetingIdx = greetingList.length - 1;
      } else if (greetingIdx < 0) {
        greetingIdx = 0;
      }
      if (meta.ta) {
        meta.ta.value = greetingList.length ? greetingList[greetingIdx] : '';
        if (window.EditorHighlight && typeof window.EditorHighlight.refresh === 'function') {
          window.EditorHighlight.refresh(meta.ta);
        }
      }
      updateGreetingControls(meta);
    }

    function updateGreetingDirty() {
      if (greetingBaseline === null) return;
      setGreetingDirty(JSON.stringify(greetingList) !== JSON.stringify(greetingBaseline));
    }

    function loadGreetingState(btn) {
      if (!cfg.greetingSectionId) return;
      var raw = btn && btn.dataset ? btn.dataset[P + 'Greetings'] : '';
      var parsed = [];
      if (raw) {
        try { parsed = JSON.parse(raw); } catch (e) { parsed = []; }
      }
      if (!Array.isArray(parsed)) parsed = [];
      greetingList = parsed
        .filter(function (g) { return typeof g === 'string'; })
        .map(normalizeNewlines);
      greetingIdx = 0;
      greetingBaseline = greetingList.slice();
      renderGreetingState();
    }

    window[cfg.uploadFileFn] = function (file) {
      var id = eid('-id').value;
      if (!id) return;
      var tempId = 'tmp-' + (++tmpCounter);
      var objectUrl = '';
      if (file && file.type && file.type.indexOf('image/') === 0) {
        objectUrl = makeObjectUrl(file);
      }
      workingImages.push({
        id: tempId,
        image_path: objectUrl,
        mime_type: file ? file.type : '',
        _file: file,
        _objectUrl: objectUrl,
      });
      renderMedia();
      setModalDirty(true);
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
      var cardFields = {
        '-personality': 'Personality',
        '-scenario': 'Scenario',
        '-mes-example': 'MesExample',
      };
      Object.keys(cardFields).forEach(function (suffix) {
        var field = eid(suffix);
        if (field) field.value = btn.dataset[P + cardFields[suffix]] || '';
      });
      var modalEl = document.getElementById(mid);
      var blockCount = modalEl && modalEl.querySelector('[data-ui="char-block-count"]');
      if (blockCount && btn.dataset[P + 'Blocks'] !== undefined) {
        blockCount.textContent = btn.dataset[P + 'Blocks'] || '0';
      }
      var themeIdInput = eid('-theme-id');
      var themeLabel = eid('-theme-label');
      if (themeIdInput && themeLabel) {
        var tid = btn.dataset[P + 'Theme'] || '';
        themeIdInput.value = tid;
        var theme = window.getTheme ? window.getTheme(tid) : null;
        themeLabel.textContent = theme ? theme.name : 'Inherit (global)';
        themeLabel.classList.toggle('text-muted', !theme);
      }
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

      if (pendingAvatar && pendingAvatar.objectUrl) revokeObjectUrl(pendingAvatar.objectUrl);
      pendingAvatar = null;
      workingImages.forEach(function (m) {
        if (m._objectUrl) revokeObjectUrl(m._objectUrl);
      });
      workingImages = [];
      removedIds = [];
      greetingBaseline = null;
      greetingList = [];
      greetingIdx = 0;

      var list = [];
      try {
        list = JSON.parse(btn.dataset[P + 'Media'] || '[]');
      } catch (e) {
        console.error(e);
      }
      workingImages = list.map(function (img) {
        return { id: img.id, image_path: img.image_path || '', mime_type: img.mime_type || '' };
      });
      renderMedia();
      loadGreetingState(btn);
      window.openModal(mid);
      if (cfg.greetingSectionId) setGreetingDirty(false);
    };

    window[cfg.uploadFn] = function (input) {
      if (!input.files || !input.files[0]) return;
      window[cfg.uploadFileFn](input.files[0]);
      input.value = '';
    };

    window[cfg.deleteFn] = function (imageId) {
      var idx = -1;
      for (var i = 0; i < workingImages.length; i++) {
        if (workingImages[i].id === imageId) {
          idx = i;
          break;
        }
      }
      if (idx < 0) return;
      var item = workingImages[idx];
      workingImages.splice(idx, 1);
      if (item._objectUrl) revokeObjectUrl(item._objectUrl);
      else if (item.id && String(item.id).indexOf('tmp-') !== 0) removedIds.push(item.id);
      renderMedia();
      setModalDirty(true);
    };

    window[cfg.avatarFn] = function (input) {
      if (!input.files || !input.files[0]) return;
      var id = eid('-id').value;
      if (!id) return;
      openCropModal(input.files[0], function (blob) {
        if (pendingAvatar && pendingAvatar.objectUrl) revokeObjectUrl(pendingAvatar.objectUrl);
        var objectUrl = makeObjectUrl(blob);
        pendingAvatar = { blob: blob, objectUrl: objectUrl };
        var prev = eid('-image-preview');
        var ph = eid('-image-placeholder');
        prev.src = objectUrl;
        prev.style.display = 'block';
        ph.style.display = 'none';
        setModalDirty(true);
      });
      input.value = '';
    };

    window[cfg.submitFn] = function (e) {
      e.preventDefault();
      var id = eid('-id').value;
      if (!id) return;
      var form = window.resolveFormFromEvent(e);
      if (!form) return;
      var data = Object.fromEntries(new FormData(form));

      var chain = Promise.resolve();
      workingImages.forEach(function (m) {
        if (!m._file) return;
        chain = chain.then(function () {
          var fd = new FormData();
          fd.append('file', m._file);
          return hxFetch(cfg.apiImages(id), { method: 'POST', body: fd }).then(function (r) {
            if (!r.ok) throw new Error('upload');
            return r.json();
          });
        });
      });

      if (pendingAvatar) {
        chain = chain.then(function () {
          var fd = new FormData();
          fd.append('file', pendingAvatar.blob, 'avatar.webp');
          return hxFetch(cfg.apiAvatar(id), { method: 'POST', body: fd }).then(function (r) {
            if (!r.ok) throw new Error('avatar');
            return r.json();
          });
        });
      }

      chain = chain.then(function () {
        return Promise.all(
          removedIds.map(function (imgId) {
            return hxJson(cfg.apiImage(id, imgId), 'DELETE');
          }),
        );
      });

      chain = chain.then(function () {
        return hxJson(cfg.apiGet(id), 'PATCH', data);
      });

      return chain
        .then(function (r) {
          if (!r.ok) return;
          if (pendingAvatar && pendingAvatar.objectUrl) revokeObjectUrl(pendingAvatar.objectUrl);
          pendingAvatar = null;
          window.closeModal(mid, { discard: true });
          window.showSuccessToast(cfg.dataPrefix === 'char' ? 'Character saved' : 'Persona saved');
          if (cfg.dataPrefix === 'char') {
            window.dispatchEvent(new CustomEvent('character-edited', { detail: { id: id } }));
          }
          // Editing the active entity changes message/selection rendering (macros,
          // arranger sentinel); route through the registry. Fall back to the
          // narrow arranger reload when it is unavailable.
          var editedResource = cfg.dataPrefix === 'char' ? 'characters' : 'personas';
          var isActive = StateManager.get(cfg.stateKey) === id;
          // Active edit: the characterCards/personaCards surface re-renders the
          // open grid. Non-active edits (and the no-registry fallback) keep the
          // targeted per-card swap + sort re-apply.
          var viaRefresh = !!(window.Refresh && isActive);
          if (window.Refresh) {
            if (isActive) Refresh.changed(editedResource);
          } else {
            reloadArrangerIfActive(id);
          }
          if (!viaRefresh && cfg.cardEndpoint && cfg.gridId) {
            var currentId = StateManager.get(cfg.stateKey) || '';
            var url = cfg.cardEndpoint + id
              + '?current_' + cfg.stateKey + '=' + encodeURIComponent(currentId);
            hxGet(url, {
              target: '#' + (cfg.stateKey === 'character_id' ? 'char' : 'persona') + '-card-' + id,
              swap: 'outerHTML',
            }).then(function () {
              if (cfg.sortFn && window[cfg.sortFn]) {
                window[cfg.sortFn](listSortMode(cfg.gridId));
              }
            });
          }
        })
        .catch(function (err) {
          console.error(err);
          if (window.showErrorToast) window.showErrorToast('Failed to save');
        });
    };

    if (cfg.greetingSectionId) {
      function greetingMetaForInput(el) {
        var meta = greetingMeta();
        if (!meta) return null;
        if (el && el.tagName && el.tagName.toLowerCase() === 'textarea') meta.ta = el;
        return meta;
      }

      function stepGreeting(delta) {
        if (greetingBaseline === null) return;
        var meta = greetingMeta();
        if (!meta) return;
        syncGreetingFromTextarea(meta.ta);
        if (!greetingList.length) return;
        greetingIdx = Math.min(Math.max(greetingIdx + delta, 0), greetingList.length - 1);
        renderGreetingState();
        updateGreetingDirty();
      }

      window.actionGreetingInput = function (el) {
        if (greetingBaseline === null) return;
        var meta = greetingMetaForInput(el);
        if (!meta) return;
        syncGreetingFromTextarea(meta.ta);
        updateGreetingControls(meta);
        updateGreetingDirty();
      };

      window.actionGreetingPrev = function () { stepGreeting(-1); };
      window.actionGreetingNext = function () { stepGreeting(1); };

      window.actionGreetingAdd = function () {
        if (greetingBaseline === null) return;
        var meta = greetingMeta();
        if (!meta) return;
        syncGreetingFromTextarea(meta.ta);
        greetingList.push('');
        greetingIdx = greetingList.length - 1;
        renderGreetingState();
        updateGreetingDirty();
        if (meta.ta && typeof meta.ta.focus === 'function') meta.ta.focus();
      };

      window.actionGreetingDelete = function () {
        if (greetingBaseline === null || !greetingList.length) return;
        window.openConfirmModal('Delete this greeting variant?', function () {
          if (greetingBaseline === null || !greetingList.length) return;
          var meta = greetingMeta();
          if (!meta) return;
          syncGreetingFromTextarea(meta.ta);
          greetingList.splice(Math.min(greetingIdx, greetingList.length - 1), 1);
          greetingIdx = Math.min(greetingIdx, greetingList.length - 1);
          if (greetingIdx < 0) greetingIdx = 0;
          renderGreetingState();
          updateGreetingDirty();
        });
      };

      if (window.ModalController && typeof window.ModalController.onClose === 'function') {
        window.ModalController.onClose(mid, function () {
          greetingBaseline = null;
          greetingList = [];
          greetingIdx = 0;
        });
      }
    }

    window.setupDropZone(cfg.dropZoneSelector, function (files) {
      files.forEach(window[cfg.uploadFileFn]);
    });
  };
})();
