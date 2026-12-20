(function () {
  var TRASH_MODAL_ID = 'modal-trash';

  function trashRowHtml(item, cfg) {
    var esc = window.escapeHtml;
    var info = cfg.rowInfo
      ? cfg.rowInfo(item)
      : {
          name: item.name || '',
          image: cfg.imageField ? item[cfg.imageField] : '',
          meta: '',
        };
    var name = info.name || '';
    var initial = esc((name || '?').charAt(0));
    var imageSrc = info.image ? window.assetUrl(info.image) : '';
    var html = '<div class="row' + (info.meta ? ' entity-row trash-row' : '') + '">';
    if (imageSrc) {
      html += '<span class="avatar"><img src="' + esc(imageSrc) + '" loading="lazy" alt=""></span>';
    } else {
      html += '<span class="avatar">' + initial + '</span>';
    }
    if (info.meta) {
      html +=
        '<span class="entity-identity">' +
        '<span class="row-title">' + esc(name) + '</span>' +
        '<span class="row-meta">' + esc(info.meta) + '</span>' +
        '</span>';
    } else {
      html += '<span class="row-title">' + esc(name) + '</span>';
    }
    html +=
      '<span class="row-actions">' +
      '<button type="button" class="btn sm" data-id="' + esc(item.id) + '" onclick="' + cfg.restoreFn + '(this)">Restore</button>' +
      '<button type="button" class="btn sm danger" data-id="' + esc(item.id) + '" data-name="' + esc(name) + '" onclick="' + cfg.hardDeleteFn + '(this)" aria-label="Delete forever">' +
      window.getSvgSprite('trash', 16) +
      '</button>' +
      '</span></div>';
    return html;
  }

  function fillTrashModal(items, cfg) {
    var body = document.getElementById('modal-trash-body');
    if (body) {
      body.innerHTML = items.length === 0
        ? '<div class="empty">Trash is empty.</div>'
        : items.map(function (item) { return trashRowHtml(item, cfg); }).join('');
    }
    var count = document.querySelector('#modal-trash [data-ui="trash-count"]');
    if (count) {
      count.textContent =
        items.length === 0
          ? 'Trash'
          : items.length + (items.length === 1 ? ' item' : ' items');
    }
  }

  window.setupTrashModal = function (cfg) {
    var fnOpen = cfg.openFn;
    var fnRestore = cfg.restoreFn;
    var fnHardDelete = cfg.hardDeleteFn;

    window[fnOpen] = function () {
      return hxFetch(cfg.apiBase + '/trash')
        .then(function (r) {
          if (!r.ok) throw new Error('Failed to load trash');
          return r.json();
        })
        .then(function (items) {
          fillTrashModal(items || [], cfg);
          window.openModal(TRASH_MODAL_ID);
        })
        .catch(function () {
          if (window.showErrorToast) {
            window.showErrorToast(cfg.loadError || 'Could not load trashed ' + cfg.entityLower + 's');
          }
        });
    };

    window[fnRestore] = function (el) {
      var id = el.dataset ? el.dataset.id : el;
      function doRestore(restoreChats) {
        var url = cfg.apiBase + '/' + id + '/restore';
        if (restoreChats !== undefined) {
          url += '?restore_chats=' + restoreChats;
        }
        return hxJson(url, 'POST')
          .then(function (r) {
            if (!r.ok) throw new Error('Failed to restore ' + cfg.entityLower);
            window.closeModal(TRASH_MODAL_ID, { discard: true });
            window.showSuccessToast(cfg.entity + ' restored');
            if (cfg.onRestored) return cfg.onRestored(id, el);
          })
          .catch(function (e) {
            if (window.showErrorToast) {
              window.showErrorToast((e && e.message) || 'Failed to restore ' + cfg.entityLower);
            }
          });
      }

      if (cfg.hasRestoreDialog) {
        var html =
          '<div class="confirm-text mb-2">Restore ' + cfg.entityLower + '?</div>' +
          '<label class="row">' +
          '<input type="checkbox" id="restore_chats_cb" checked class="check">' +
          '<span class="row-title">Also restore conversations</span>' +
          '<span class="row-meta">Brings back chats deleted with it</span></label>';
        window.customConfirm(html, function () {
          doRestore(document.getElementById('restore_chats_cb').checked);
        }, { html: true });
      } else {
        doRestore();
      }
    };

    window[fnHardDelete] = function (el) {
      var id = el.dataset ? el.dataset.id : el;
      var name = el.dataset ? el.dataset.name : '';
      var message = name
        ? 'Permanently delete <strong>' + window.escapeHtml(name) + '</strong>? This cannot be undone.'
        : 'Permanently delete this ' + cfg.entityLower + '? This cannot be undone.';
      window.customConfirm(message, function () {
        hxJson(cfg.apiBase + '/' + id + '?hard=true', 'DELETE')
          .then(function (r) {
            if (!r.ok) throw new Error('Failed to delete ' + cfg.entityLower);
            if (cfg.onHardDeleted) cfg.onHardDeleted(id, el);
            window.closeModal(TRASH_MODAL_ID, { discard: true });
            window.showSuccessToast(
              cfg.hardDeleteToast ? cfg.hardDeleteToast(name) : name + ' permanently deleted',
            );
            window[fnOpen]();
          })
          .catch(function (e) {
            if (window.showErrorToast) {
              window.showErrorToast((e && e.message) || 'Failed to delete ' + cfg.entityLower);
            }
          });
      }, { html: true });
    };
  };

  window.setupEntityModal = function (cfg) {

    function resolve(name, fallback) {
      return cfg[name] || fallback;
    }

    var fnDelete = 'promptDelete' + cfg.fnEntity;
    var fnOpenTrash = resolve('openTrashFn', 'open' + cfg.fnEntity + 'TrashModal');
    var fnRestore = 'restore' + cfg.fnEntity;
    var fnHardDelete = 'hardDelete' + cfg.fnEntity;
    var fnSelect = resolve('selectFn', 'select' + cfg.fnEntity + 'Modal');
    var fnImport = resolve('importFn', 'import' + cfg.fnEntity + 'Modal');
    var resource = cfg.stateKey === 'character_id' ? 'characters' : 'personas';

    // Hard delete drops the row for good, and chats.
    // character_id/persona_id are ON DELETE SET NULL, so the client selection
    // must be cleared too. Soft delete keeps the link (restorable), so it
    // only invalidates. Falls back to StateManager when the selection entry
    // point is unavailable.
    function clearActiveSelection(id) {
      if (StateManager.get(cfg.stateKey) !== id) return;
      if (cfg.stateKey === 'character_id') {
        if (window.applyCharacter) window.applyCharacter(null);
        else StateManager.setCharacter(null);
      } else if (cfg.stateKey === 'persona_id') {
        if (window.applyPersona) window.applyPersona(null);
        else StateManager.setPersona(null);
      }
    }

    function insertEntityCards(ids) {
      if (window.Refresh) {
        Refresh.changed(resource);
        return;
      }
      var g = document.getElementById(cfg.gridId);
      if (!g) {
        hxGet(cfg.modalEndpoint, {
          target: '#' + cfg.modalBodyInnerId,
          swap: 'innerHTML',
        }).then(function () {
          if (window[cfg.sortFn]) window[cfg.sortFn](listSortMode(cfg.gridId));
        });
        return;
      }
      var cid = StateManager.get(cfg.stateKey) || '';
      var fetches = (ids || []).map(function (id) {
        return hxGet(cfg.cardEndpoint + id +
          '?current_' + cfg.stateKey + '=' + encodeURIComponent(cid),
          { target: '#' + cfg.gridId, swap: 'beforeend' });
      });
      Promise.all(fetches).then(function () {
        if (window[cfg.sortFn]) window[cfg.sortFn](listSortMode(cfg.gridId));
      });
    }

    // ----- promptDelete -----
    window[fnDelete] = function (id, name) {
      if (id instanceof Element) {
        name = id.dataset[cfg.nameAttr] || name;
        id = id.dataset[cfg.idAttr];
      }
      var html = '<div class="confirm-text mb-2">Delete ' + cfg.entityLower + ' <strong>' + window.escapeHtml(name) + '</strong>?</div>' +
        '<div class="flex flex-col">' +
        '<label class="row">' +
        '<input type="radio" name="' + cfg.entityLower + '_delete_option" value="soft" checked class="check">' +
        '<span class="row-title">Move ' + cfg.entity + ' to Trash</span>' +
        '<span class="row-meta">Restorable</span></label>';
      if (cfg.deleteWithChats) {
        html += '<label class="row">' +
          '<input type="radio" name="' + cfg.entityLower + '_delete_option" value="soft_with_chats" class="check">' +
          '<span class="row-title">Move ' + cfg.entity + ' &amp; Conversations to Trash</span>' +
          '<span class="row-meta">Hides their chats too</span></label>';
      }
      html += '<label class="row">' +
        '<input type="radio" name="' + cfg.entityLower + '_delete_option" value="hard" class="check">' +
        '<span class="row-title">Delete Forever</span>' +
        '<span class="row-meta">Cannot be undone</span></label>' +
        '</div>';
      window.customConfirm(html, function () {
        var selected = document.querySelector('input[name="' + cfg.entityLower + '_delete_option"]:checked').value;
        var isHard = selected === 'hard';
        var isWithChats = selected === 'soft_with_chats';
        var url;
        if (isHard) {
          url = cfg.apiBase + '/' + id + '?hard=true';
        } else if (isWithChats) {
          url = cfg.apiBase + '/' + id + '?delete_chats=true';
        } else {
          url = cfg.apiBase + '/' + id;
        }
        hxJson(url, 'DELETE').then(function (r) {
          if (r.ok) {
            var isActive = StateManager.get(cfg.stateKey) === id;
            if (isHard) {
              clearActiveSelection(id);
            } else if (window.Refresh && isActive) {
              Refresh.changed(resource);
            }
            // Active delete is routed through Refresh (the open grid re-renders
            // via characterCards/personaCards); a targeted inline removal would
            // duplicate it. Non-active (or no registry) still swaps the card out.
            if (!(window.Refresh && isActive)) {
              var card = document.getElementById(cfg.cardPrefix + id);
              if (card) card.remove();
              var grid = document.getElementById(cfg.gridId);
              if (grid && grid.querySelectorAll('[data-ui="entity-row"]').length === 0) {
                grid.innerHTML = '<div class="empty">' + cfg.emptyText + '</div>';
              }
            }
            if (isHard) {
              window.showSuccessToast(name + ' permanently deleted');
            } else {
              var msg = isWithChats ? name + ' & conversations moved to Trash' : name + ' moved to Trash';
              window.showInfoToast(msg);
            }
          }
        });
      }, { html: true });
    };

    // ----- trash modal -----
    window.setupTrashModal({
      entity: cfg.entity,
      entityLower: cfg.entityLower,
      apiBase: cfg.apiBase,
      imageField: cfg.imageField,
      openFn: fnOpenTrash,
      restoreFn: fnRestore,
      hardDeleteFn: fnHardDelete,
      hasRestoreDialog: cfg.hasRestoreDialog,
      onRestored: function (id) {
        insertEntityCards([id]);
      },
      onHardDeleted: clearActiveSelection,
    });

    // ----- select -----
    window[fnSelect] = function (el) {
      var id = el.dataset[cfg.idAttr] || '';
      var name = el.dataset[cfg.nameAttr] || '';
      if (cfg.selectMode === 'redirect') {
        window.location.href = (cfg.selectUrl || '/chat') + '?' + cfg.stateKey + '=' + id;
        return;
      }
      closeModal(cfg.modalId);
      if (cfg.stateKey === 'persona_id') {
        window.applyPersona(id, name);
      } else if (cfg.stateKey === 'character_id') {
        window.applyCharacter(id, name);
      } else {
        StateManager['set' + cfg.fnEntity](id);
      }
    };

    // ----- import (optional) -----
    if (cfg.hasImport) {
      window[fnImport] = function (e) {
        e.preventDefault();
        var formData = new FormData(e.target);
        hxFetch(cfg.apiBase + '/import', {
          method: 'POST',
          body: formData,
        }).then(async function (r) {
          if (r.ok) {
            var data = await r.json();
            window.showImportToast(data, cfg.entityLower + 's');
            // An import creates rows under every surface that counts them, so
            // it declares the resource like a delete does instead of patching
            // the grid by hand.
            insertEntityCards((data.imported || []).map(function (entry) { return entry.id; }));
          } else {
            r.text().then(function (t) {
              window.showErrorToast('Import failed: ' + t);
            });
          }
        });
      };
    }
  };

  window.setupTrashModal({
    entity: 'Chat',
    entityLower: 'chat',
    apiBase: '/api/chats',
    openFn: 'openChatTrashModal',
    restoreFn: 'restoreChat',
    hardDeleteFn: 'hardDeleteChat',
    loadError: 'Could not load trashed chats',
    hardDeleteToast: function () { return 'Chat permanently deleted'; },
    rowInfo: function (item) {
      var date = item.updated_at ? String(item.updated_at).slice(0, 10) : '';
      return {
        name: item.character_name || 'General',
        image: item.character_image || '',
        meta: [item.last_message || 'New chat', date, item.persona_name || ''].filter(Boolean).join(' · '),
      };
    },
    onRestored: function () {
      if (window.Refresh) return window.Refresh.changed('chats');
      if (window._refreshChatList) {
        return window._refreshChatList(window.StateManager ? StateManager.get('chat_id') : null);
      }
    },
    onHardDeleted: function (id) {
      if (!window.StateManager || StateManager.get('chat_id') !== id) return;
      var cid = StateManager.get('character_id');
      window.location.href = cid ? '/chat?character_id=' + encodeURIComponent(cid) : '/chat';
    },
  });
})();
