(function () {
  if (window.BackupManager) return;

  const M = {};

  function formatBytes(bytes) {
    if (!bytes) return '0 B';
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
    if (bytes < 1073741824) return (bytes / 1048576).toFixed(1) + ' MB';
    return (bytes / 1073741824).toFixed(1) + ' GB';
  }

  function formatTimestamp(ts) {
    try {
      const [datePart, timePart] = ts.split('T');
      if (!timePart) return ts;
      return new Date(datePart + 'T' + timePart.replace(/-/g, ':')).toLocaleString();
    } catch (_) {
      return ts;
    }
  }

  function setStatus(el, text, isError) {
    if (!el) return;
    el.textContent = text || '';
    el.classList.toggle('hidden', !text);
    el.classList.toggle('danger', !!isError);
  }

  function toastProgress(prefix, event) {
    const label = event.label || 'Working';
    const step = event.total ? ' ' + event.current + '/' + event.total : '';
    return prefix + ' — ' + label + step;
  }

  const COUNT_LABELS = {
    chats: 'chats deleted',
    characters: 'characters deleted',
    personas: 'personas deleted',
    block_images: 'orphaned images',
    attachments: 'detached attachments',
    compressed_purged: 'cached images purged',
    orphaned_entity_dirs: 'orphaned folders',
    orphaned_files: 'orphaned files',
    empty_dirs_removed: 'empty folders',
  };

  function describeCounts(counts) {
    const parts = [];
    if (counts) {
      Object.keys(COUNT_LABELS).forEach(function (key) {
        if (counts[key]) parts.push(counts[key] + ' ' + COUNT_LABELS[key]);
      });
    }
    return parts.length ? ': ' + parts.join(', ') : ' — nothing to remove.';
  }

  M.loadList = async function () {
    const list = document.getElementById('backups-list');
    if (!list) return;
    M.refreshPurgePreview();
    list.innerHTML = '<div class="empty"><span class="spinner"></span></div>';
    try {
      const resp = await hxFetch(window.api.backups);
      const backups = await resp.json();
      // The count lives in the rail, outside the swap target.
      const count = document.querySelector('[data-ui="backup-count"]');
      if (count) count.textContent = String(backups.length);
      if (!backups.length) {
        list.innerHTML = '<div class="empty">No backups yet. Create one to safeguard your data.</div>';
        return;
      }
      let html = '';
      backups.forEach(function (b) {
        html +=
          '<div class="row readout backup-row">' +
          '<span class="row-title">' +
          formatTimestamp(b.id) +
          '</span>' +
          '<span class="row-meta">' +
          formatBytes(b.size_bytes) +
          '</span>' +
          '<span class="row-actions">' +
          '<button class="btn sm" onclick="BackupManager.restore(\'' +
          b.id +
          '\')">Restore</button>' +
          '<button class="key sm danger" onclick="BackupManager.delete(\'' +
          b.id +
          '\')" aria-label="Delete backup">' +
          window.getSvgSprite('trash', 16) +
          '</button>' +
          '</span>' +
          '</div>';
      });
      list.innerHTML = html;
    } catch (_) {
      list.innerHTML = '<div class="note danger">Failed to load backups.</div>';
    }
  };

  M.create = function () {
    const btn = document.getElementById('btn-create-backup');
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    window.showInfoToast('Creating backup…', { id: 'backup-create', duration: 0 });
    return window
      .streamProgress(window.api.backups, {}, function (event) {
        window.showInfoToast(toastProgress('Creating backup', event), {
          id: 'backup-create',
          duration: 0,
        });
      })
      .then(function (backup) {
        window.hideToast('backup-create');
        window.showSuccessToast('Backup created (' + formatBytes(backup.size_bytes) + ')');
        return M.loadList();
      })
      .catch(function (e) {
        window.hideToast('backup-create');
        window.showErrorToast('Backup failed: ' + e.message);
      })
      .finally(function () {
        btn.disabled = false;
      });
  };

  M.restore = function (backupId) {
    window.customConfirm(
      '<div class="confirm-question"><strong>Restore this backup?</strong></div>' +
        '<div class="confirm-detail">All data from the backup will be imported. Existing data is preserved.</div>',
      function () {
        hxJson(window.api.backupRestore(backupId), 'POST')
          .then((r) => {
            if (!r.ok) throw new Error('HTTP ' + r.status);
            return r.json();
          })
          .then((d) => {
            if (!d || !d.restored) throw new Error('Restore failed');
            window.showSuccessToast('Backup restored — reloading…');
            setTimeout(() => {
              if (typeof location !== 'undefined') location.reload();
            }, 600);
          })
          .catch((err) => {
            if (window.showErrorToast) {
              window.showErrorToast('Restore failed' + (err && err.message ? ': ' + err.message : ''));
            }
          });
      },
      { html: true },
    );
  };

  M.delete = function (backupId) {
    window.customConfirm(
      '<div class="confirm-question"><strong>Delete this backup?</strong></div>' +
        '<div class="confirm-detail">This cannot be undone.</div>',
      function () {
        hxJson(window.api.backupDelete(backupId), 'DELETE')
          .then((r) => {
            if (!r.ok) {
              if (window.showErrorToast) window.showErrorToast('Failed to delete backup');
            } else {
              window.showSuccessToast('Backup deleted');
            }
            return M.loadList();
          })
          .catch(() => {
            if (window.showErrorToast) window.showErrorToast('Failed to delete backup');
            return M.loadList();
          });
      },
      { html: true },
    );
  };

  M.importFile = function (input) {
    if (!input.files || !input.files[0]) return;
    const file = input.files[0];
    if (!file.name.endsWith('.focus')) {
      if (window.showErrorToast) window.showErrorToast('Only .focus files are accepted.');
      input.value = '';
      return;
    }
    const fd = new FormData();
    fd.append('file', file);
    if (window.showInfoToast) window.showInfoToast('Importing…', { id: 'backup-import', duration: 0 });
    hxFetch(window.api.import_, { method: 'POST', body: fd })
      .then((r) => {
        if (!r.ok) {
          if (r.text) {
            return r.text().then((t) => {
              var msg = t;
              try {
                var body = JSON.parse(t);
                msg = body.detail || body.message || t;
              } catch (_) {}
              throw new Error(msg || 'HTTP ' + r.status);
            });
          }
          throw new Error('HTTP ' + r.status);
        }
        return r.json();
      })
      .then((d) => {
        if (window.hideToast) window.hideToast('backup-import');
        window.showSuccessToast('Imported ' + (d.total_entities || 0) + ' entities.');
        setTimeout(() => {
          location.reload();
        }, 800);
      })
      .catch((err) => {
        if (window.hideToast) window.hideToast('backup-import');
        if (window.showErrorToast) {
          window.showErrorToast('Import failed' + (err && err.message ? ': ' + err.message : ''));
        }
      })
      .finally(() => {
        input.value = '';
      });
  };

  // ── Stale chats → Trash ──
  M._purge = { days: 90, count: 0, reqId: 0 };

  function purgeCustomControl() {
    const input = document.getElementById('purge-days-custom');
    const stepper = input && input.closest ? input.closest('[data-ui="stepper"]') : null;
    return stepper || input;
  }

  M.setPurgeRange = function (el) {
    const value = el ? el.value : '90';
    const customInput = document.getElementById('purge-days-custom');
    const isCustom = value === 'custom';
    const customControl = purgeCustomControl();
    if (customControl) customControl.classList.toggle('hidden', !isCustom);
    M._purge.days = parseInt(isCustom ? customInput && customInput.value : value, 10) || 0;
    M.refreshPurgePreview();
  };

  M.setPurgeCustom = function (el) {
    M._purge.days = parseInt(el.value, 10) || 0;
    M.refreshPurgePreview();
  };

  M.refreshPurgePreview = function () {
    const status = document.getElementById('purge-old-chats-status');
    const btn = document.getElementById('btn-purge-old-chats');
    const days = M._purge.days;
    const reqId = ++M._purge.reqId;
    const span = days === 1 ? '1 day' : days + ' days';

    const customControl = purgeCustomControl();
    if (customControl) customControl.classList.toggle('danger', days < 1);

    if (days < 1) {
      M._purge.count = 0;
      if (btn) btn.disabled = true;
      setStatus(status, 'Enter at least 1 day.', true);
      return;
    }

    if (btn) btn.disabled = true;
    setStatus(status, 'Counting…');

    hxFetch(window.api.chatsStale + '?days=' + days)
      .then((r) => r.json())
      .then((d) => {
        if (reqId !== M._purge.reqId) return;
        M._purge.count = d.count || 0;
        if (btn) btn.disabled = M._purge.count === 0;
        setStatus(
          status,
          M._purge.count
            ? M._purge.count + ' chat' + (M._purge.count === 1 ? '' : 's') + ' older than ' + span
            : 'No chats older than ' + span + '.',
        );
      })
      .catch(() => {
        if (reqId !== M._purge.reqId) return;
        M._purge.count = 0;
        if (btn) btn.disabled = true;
        setStatus(status, 'Failed to count old chats.', true);
      });
  };

  M.purgeOldChats = function () {
    const days = M._purge.days;
    if (days < 1) return;
    const btn = document.getElementById('btn-purge-old-chats');
    if (btn && btn.disabled) return;

    const count = M._purge.count;
    const span = days === 1 ? '1 day' : days + ' days';
    window.customConfirm(
      '<div class="confirm-question"><strong>Move ' +
        count +
        ' ' +
        (count === 1 ? 'chat' : 'chats') +
        ' to Trash?</strong></div>' +
        '<div class="confirm-detail">Chats not updated in the last ' +
        span +
        ' go to the Trash Bin, where each one can be restored. Clean DB deletes them for good.</div>',
      function () {
        if (btn) btn.disabled = true;
        hxJson(window.api.chatsStale + '?days=' + days, 'DELETE')
          .then((r) => (r.ok ? r.json() : Promise.reject(new Error('Purge failed'))))
          .then((d) => {
            window.showSuccessToast(
              d.deleted + ' chat' + (d.deleted === 1 ? '' : 's') + ' moved to Trash',
            );
            const activeId = window.StateManager ? StateManager.get('chat_id') : null;
            if (activeId && (d.ids || []).indexOf(activeId) >= 0) {
              const charId = StateManager.get('character_id');
              window.location.href = charId
                ? '/chat?character_id=' + encodeURIComponent(charId)
                : '/chat';
              return;
            }
            if (window.Refresh) Refresh.changed('chats');
            else if (window._refreshChatList) window._refreshChatList(StateManager.get('chat_id'));
            M.refreshPurgePreview();
          })
          .catch(() => {
            window.showErrorToast('Failed to move old chats to Trash.');
            M.refreshPurgePreview();
          });
      },
      { html: true },
    );
  };

  M.cleanDatabase = function (el) {
    window.customConfirm(
      '<div class="confirm-question"><strong>Clean Database?</strong></div>' +
        '<div class="confirm-detail">Permanently deletes trashed characters, chats, and orphaned data. This cannot be undone.</div>',
      function () {
        const btn = el && typeof el.disabled === 'boolean' ? el : null;
        if (btn) btn.disabled = true;
        window.showInfoToast('Cleaning database…', { id: 'clean-db', duration: 0 });
        window
          .streamProgress(window.api.cleanDb, {}, function (event) {
            window.showInfoToast('Cleaning — ' + (event.label || 'working'), {
              id: 'clean-db',
              duration: 0,
            });
          })
          .then(function (counts) {
            window.hideToast('clean-db');
            const detail = describeCounts(counts);
            window.showSuccessToast('Database cleaned' + detail);
          })
          .catch(function (e) {
            window.hideToast('clean-db');
            window.showErrorToast('Clean failed: ' + e.message);
          })
          .finally(function () {
            if (btn) btn.disabled = false;
          });
      },
      { html: true },
    );
  };

  window.BackupManager = M;
})();
