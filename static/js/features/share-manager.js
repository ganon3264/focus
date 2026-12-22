(function () {
  if (window.ShareManager) return;

  var M = { _current: null, _info: null };

  function esc(value) {
    if (window.escapeHtml) return window.escapeHtml(String(value == null ? '' : value));
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function infoUrl(type, id) {
    return (
      window.api.shareInfo +
      '?entity_type=' +
      encodeURIComponent(type) +
      '&entity_id=' +
      encodeURIComponent(id)
    );
  }

  function ui(name) {
    return document.querySelector('#modal-share [data-ui="' + name + '"]');
  }

  function setModalTitle(text) {
    var title = ui('modal-title');
    if (title) title.textContent = text || 'Share';
  }

  function responseError(res) {
    return res.text().then(function (text) {
      var msg = text;
      try {
        var parsed = JSON.parse(text);
        msg = parsed.detail || parsed.message || text;
      } catch (_) {}
      throw new Error(msg || 'HTTP ' + res.status);
    });
  }

  function uploadFile(url, field, file) {
    var fd = new FormData();
    fd.append(field, file);
    return hxFetch(url, { method: 'POST', body: fd }).then(function (res) {
      if (!res.ok) return responseError(res);
      return res.json();
    });
  }

  function downloadButton() {
    return document.getElementById('share-download-btn');
  }

  var SWATCH_KEYS = ['--bg', '--surface', '--accent', '--text'];
  var SWATCH_FALLBACKS = ['#000000', '#000000', '#000000', '#ffffff'];

  function swatches(colors) {
    colors = colors || {};
    return SWATCH_KEYS.map(function (key, i) {
      return (
        '<span class="theme-swatch" style="background:' +
        esc(colors[key] || SWATCH_FALLBACKS[i]) +
        '"></span>'
      );
    }).join('');
  }

  function renderIdentity(info) {
    var nameEl = ui('share-name');
    if (nameEl) nameEl.textContent = info.name || '';
    var kindEl = ui('share-kind');
    if (kindEl) {
      var meta = [info.group || '']
        .concat(info.stats || [])
        .filter(Boolean);
      kindEl.textContent = meta.join(' · ');
    }
    var avatarEl = ui('share-avatar');
    if (!avatarEl) return;
    avatarEl.className = 'avatar lg';
    if (info.type === 'theme' && info.colors && Object.keys(info.colors).length) {
      avatarEl.className = 'theme-thumb share-theme-swatches';
      avatarEl.innerHTML = swatches(info.colors);
    } else if (info.image_url) {
      avatarEl.innerHTML =
        '<img src="' + esc(info.image_url) + '" alt="' + esc(info.name || '') + '" />';
    } else if (info.type === 'preset') {
      avatarEl.innerHTML =
        '<svg aria-hidden="true" viewBox="0 0 24 24" width="16" height="16" fill="none" ' +
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
        '<use href="#i-stack"/></svg>';
    } else {
      avatarEl.innerHTML =
        '<span>' + esc(info.initial || (info.name || '').slice(0, 1).toUpperCase()) + '</span>';
    }
  }

  function renderTheme(theme) {
    var options = ui('share-options');
    if (!options) return;
    if (!theme) {
      options.innerHTML = '';
      return;
    }
    var note = theme.note
      ? '<span class="share-theme-note">' + esc(theme.note) + '</span>'
      : '';
    var body =
      '<span class="theme-thumb share-theme-swatches">' +
      swatches(theme.colors) +
      '</span>' +
      '<span class="share-theme-text">' +
      '<span class="share-theme-name">' +
      esc(theme.name || '') +
      '</span>' +
      note +
      '</span>';
    var tail = '';
    if (theme.can_include) {
      tail =
        '<span class="share-theme-include">' +
        '<span class="row-label">Include</span>' +
        '<input type="checkbox" class="check" id="share-include-theme" data-ui="share-include-theme"' +
        (theme.include ? ' checked' : '') +
        ' />' +
        '</span>';
    }
    options.innerHTML =
      '<div class="well share-theme-option">' + body + tail + '</div>';
  }

  M.render = function (info) {
    setModalTitle(info.title || 'Share');
    renderIdentity(info);
    renderTheme(info.theme);
    var btn = downloadButton();
    if (btn) {
      btn.disabled = false;
      btn.textContent = 'Download ZIP';
    }
  };

  M.open = function (type, id) {
    M._current = { type: type, id: id };
    M._info = null;
    setModalTitle('Share');
    var nameEl = ui('share-name');
    if (nameEl) nameEl.textContent = 'Preparing…';
    var kindEl = ui('share-kind');
    if (kindEl) kindEl.textContent = '';
    var avatarEl = ui('share-avatar');
    if (avatarEl) {
      avatarEl.className = 'avatar lg';
      avatarEl.innerHTML = '';
    }
    var options = ui('share-options');
    if (options) options.innerHTML = '';
    var btn = downloadButton();
    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Download ZIP';
    }
    openModal('modal-share');
    return hxFetch(infoUrl(type, id))
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      })
      .then(function (info) {
        if (!M._current || M._current.id !== id || M._current.type !== type) return;
        M._info = info;
        M.render(info);
      })
      .catch(function () {
        if (M._current && M._current.id === id) closeModal('modal-share', { discard: true });
        if (window.showErrorToast) window.showErrorToast('Could not prepare share pack');
      });
  };

  M.openFromButton = function (el) {
    return M.open(el.dataset.shareType, el.dataset.shareId);
  };

  M.download = function () {
    var info = M._info;
    var btn = downloadButton();
    if (!info || !btn || btn.disabled) return;
    btn.disabled = true;
    btn.textContent = 'Preparing…';

    var includeTheme = true;
    if (info.theme && info.theme.can_include) {
      var cb = document.getElementById('share-include-theme');
      includeTheme = cb ? !!cb.checked : !!info.theme.include;
    }
    var body = {
      entity_type: info.type,
      entity_id: info.id,
      include_theme: includeTheme,
    };

    fetch(window.api.shareExport, jsonOpts('POST', body)) // raw: binary download
      .then(function (r) {
        if (!r.ok) return responseError(r);
        return r.blob();
      })
      .then(function (blob) {
        var u = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = u;
        a.download = info.filename || 'share.zip';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(u);
        closeModal('modal-share', { discard: true });
        if (window.showSuccessToast) window.showSuccessToast('Share pack ready');
      })
      .catch(function (err) {
        if (window.showErrorToast) {
          window.showErrorToast(
            'Share failed' + (err && err.message ? ': ' + err.message : ''),
          );
        }
      })
      .finally(function () {
        btn.disabled = false;
        btn.textContent = 'Download ZIP';
      });
  };

  var IMPORT_LABELS = {
    characters: 'character',
    personas: 'persona',
    presets: 'preset',
    themes: 'theme',
  };

  function describeImport(result) {
    var counts = (result && result.imported) || {};
    var parts = [];
    Object.keys(IMPORT_LABELS).forEach(function (key) {
      var count = counts[key] || 0;
      if (!count) return;
      parts.push(count + ' ' + IMPORT_LABELS[key] + (count === 1 ? '' : 's'));
    });
    if (!parts.length) {
      var total = (result && result.total_entities) || 0;
      parts.push(total + ' item' + (total === 1 ? '' : 's'));
    }
    return 'Imported ' + parts.join(', ');
  }

  function refreshImported(result) {
    var counts = (result && result.imported) || {};
    var resources = [];
    ['characters', 'personas', 'presets', 'themes'].forEach(function (key) {
      if (counts[key]) resources.push(key);
    });
    if (counts.regex_scripts) resources.push('regex_scripts');
    if (window.Refresh && resources.length) return Refresh.changed.apply(null, resources);
    return Promise.resolve();
  }

  function hideImportToast() {
    if (window.hideToast) window.hideToast('share-import');
  }

  function importZip(file, expectedType) {
    if (window.showInfoToast) {
      window.showInfoToast('Importing…', { id: 'share-import', duration: 0 });
    }
    return uploadFile(window.api.shareImport, 'file', file)
      .then(function (result) {
        hideImportToast();
        if (window.showSuccessToast) window.showSuccessToast(describeImport(result));
        var primary = result && result.primary;
        var refreshed = refreshImported(result);
        if (primary && primary.type === expectedType) {
          if (expectedType === 'preset' && window.applyPreset) {
            window.applyPreset(primary.id, primary.name || null);
          } else if (expectedType === 'theme' && window.dispatchEvent) {
            return refreshed.then(function () {
              window.dispatchEvent(new CustomEvent('theme-created', { detail: primary.id }));
              return result;
            });
          }
        }
        return result;
      })
      .catch(function (err) {
        hideImportToast();
        if (window.showErrorToast) {
          window.showErrorToast(
            'Import failed' + (err && err.message ? ': ' + err.message : ''),
          );
        }
      });
  }

  function importLegacy(file, entityType) {
    if (entityType === 'character') {
      return uploadFile(window.api.characterImport, 'files', file)
        .then(function (data) {
          if (window.showImportToast) window.showImportToast(data, 'characters');
          if (window.Refresh && data && data.imported && data.imported.length) {
            Refresh.changed('characters');
          }
        })
        .catch(function () {
          if (window.showErrorToast) window.showErrorToast('Import failed');
        });
    }
    if (entityType === 'preset') {
      return uploadFile(window.api.presetImport, 'file', file)
        .then(function (data) {
          if (!data || !data.id) return;
          if (window.applyPreset) window.applyPreset(data.id, data.name || null);
          if (window.showSuccessToast) window.showSuccessToast('Preset imported');
        })
        .catch(function () {
          if (window.showErrorToast) {
            window.showErrorToast('Import failed — is this a preset file?');
          }
        });
    }
    if (window.showErrorToast) {
      window.showErrorToast('Only .zip share packs are accepted.');
    }
    return Promise.resolve();
  }

  M.importFiles = function (e, entityType) {
    e.preventDefault();
    var form = e.target;
    var input = form && form.querySelector ? form.querySelector('input[type="file"]') : null;
    if (!input || !input.files || !input.files.length) return Promise.resolve();
    var files = Array.prototype.slice.call(input.files);
    var jobs = files.map(function (file) {
      if (/\.zip$/i.test(file.name || '')) return importZip(file, entityType);
      return importLegacy(file, entityType);
    });
    return Promise.all(jobs).finally(function () {
      input.value = '';
    });
  };

  window.ShareManager = M;
})();
