(function () {
  // A reasoning segment is stored as escaped text, and the server escapes only
  // `& < > "` (focus/core/message_render.py::escape_html). Decoding through the
  // parser reads that form and also an older variant saved with `&#39;`, so a
  // re-edit neither shows the entity nor re-escapes it into `&amp;#39;`.
  function decodeReasoningHtml(html) {
    var el = document.createElement('textarea');
    el.innerHTML = html || '';
    return el.value;
  }

  // Same character set as the server's escape_html — an apostrophe is text, not
  // an entity, so it must survive a save untouched.
  function escapeReasoningHtml(text) {
    return String(text == null ? '' : text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function buildEditBlocks(content, segments, reasoning) {
    var blocks = [];
    if (segments && segments.length > 0) {
      for (var i = 0; i < segments.length; i++) {
        var seg = segments[i];
        if (seg.type === 'text') {
          if (seg.content && seg.content.trim()) {
            blocks.push({ type: 'text', content: seg.content });
          }
        } else if (seg.type === 'reasoning') {
          var reasoningText = decodeReasoningHtml(seg.html || '');
          if (reasoningText.trim()) {
            blocks.push({
              type: 'reasoning',
              content: reasoningText,
              index: seg.index || 0,
            });
          }
        } else if (seg.type === 'tool_boundary') {
          if (seg.tool_calls && seg.tool_calls.length > 0) {
            blocks.push({ type: 'tool_boundary', calls: seg.tool_calls });
          } else {
            blocks.push({ type: 'tool_boundary', calls: null });
          }
        }
      }
    } else {
      if (reasoning && reasoning.trim()) {
        blocks.push({ type: 'reasoning', content: reasoning.trim(), index: 0 });
      }
      if (content && content.trim()) {
        blocks.push({ type: 'text', content: content });
      }
    }

    var hasText = false;
    for (var i = 0; i < blocks.length; i++) {
      if (blocks[i].type === 'text') { hasText = true; break; }
    }
    if (!hasText) blocks.push({ type: 'text', content: '' });

    return blocks;
  }

  var editBlocks = [];
  var editFilter = 'all';

  function setActiveSequence(idx) {
    var list = document.getElementById('edit-msg-sequence');
    if (!list) return;
    var items = list.querySelectorAll('[data-ui="edit-seq-item"]');
    for (var i = 0; i < items.length; i++) {
      items[i].classList.toggle('active', String(items[i].dataset.blockIdx) === String(idx));
    }
  }

  function autoGrowTextarea(ta) {
    if (!ta || !ta.style || !ta.scrollHeight) return;
    ta.style.height = 'auto';
    ta.style.height = ta.scrollHeight + 'px';
  }

  function autoGrowEditTextareas(root) {
    if (!root || !root.querySelectorAll) return;
    var textareas = root.querySelectorAll('.msg-block-text');
    for (var i = 0; i < textareas.length; i++) autoGrowTextarea(textareas[i]);
  }

  function syncCard(section, card) {
    section.classList.toggle('collapsed', !card.open);
    var chip = card.querySelector('summary > .tool-chip');
    if (chip) chip.classList.toggle('active', card.open);
    var panel = card.querySelector('.msg-block-body');
    if (panel) panel.classList.toggle('active', card.open);
    if (card.open) autoGrowEditTextareas(section);
  }

  function setBlockOpen(section, open) {
    if (!section) return;
    var card = section.querySelector('[data-ui="edit-block-card"]');
    if (!card) return;
    card.open = !!open;
    syncCard(section, card);
  }

  function createSequenceItem(idx, name, kind, meta) {
    var item = document.createElement('button');
    item.type = 'button';
    item.className = 'row sm msg-seq-item';
    item.dataset.ui = 'edit-seq-item';
    item.dataset.action = 'actionFocusEditBlock';
    item.dataset.blockIdx = String(idx);
    item.dataset.kind = kind;

    var title = document.createElement('span');
    title.className = 'row-title';
    title.textContent = name;
    meta.className = 'row-meta';
    item.appendChild(title);
    item.appendChild(meta);
    return item;
  }

  function toolCallsLabel(calls) {
    if (!calls || !calls.length) return 'Tool calls';
    var names = [];
    for (var i = 0; i < calls.length; i++) {
      var fn = calls[i].function;
      names.push(fn && fn.name ? fn.name : 'Tool');
    }
    if (names.length === 1) return names[0];
    return names[0] + ' +' + (names.length - 1);
  }

  function createBlock(name, kind, idx, content, meta) {
    var open = kind === 'text';
    var section = document.createElement('section');
    section.className = 'msg-block' + (open ? '' : ' collapsed');
    section.id = 'edit-msg-block-' + idx;
    section.dataset.ui = 'edit-block';
    section.dataset.blockIdx = String(idx);
    section.dataset.kind = kind;

    var card = document.createElement('details');
    card.className = 'msg-block-card';
    card.dataset.ui = 'edit-block-card';
    card.open = open;

    var summary = document.createElement('summary');
    var chip = document.createElement('span');
    chip.className = 'chip tool-chip';
    chip.innerHTML = '<span class="tool-dot" aria-hidden="true"></span>';
    var label = document.createElement('span');
    label.className = 'tool-chip-name';
    label.dataset.ui = 'block-name';
    label.textContent = name;
    chip.appendChild(label);

    var count = document.createElement('span');
    count.className = 'tool-chip-args';
    count.dataset.ui = 'block-count';
    chip.appendChild(count);
    summary.appendChild(chip);

    var rule = document.createElement('span');
    rule.className = 'tool-strip-rule';
    rule.setAttribute('aria-hidden', 'true');
    summary.appendChild(rule);

    var expand = document.createElement('button');
    expand.type = 'button';
    expand.className = 'key sm msg-block-expand';
    expand.title = 'Expand editor';
    expand.setAttribute('aria-label', 'Expand editor');
    expand.dataset.ui = 'edit-block-expand';
    expand.dataset.targetId = 'edit-msg-ta-' + idx;
    expand.dataset.expanderTitle = 'Edit ' + name;
    expand.innerHTML = window.getSvgSprite('expand', 16);
    expand.addEventListener('click', function (e) {
      if (e) {
        e.preventDefault();
        e.stopPropagation();
      }
      window.actionOpenTextExpander(expand);
    });
    summary.appendChild(expand);
    card.appendChild(summary);

    var panel = document.createElement('div');
    panel.className = 'disclosure inset tool-card msg-block-body';

    var body = document.createElement('div');
    body.className = 'disclosure-body';
    var ta = document.createElement('textarea');
    ta.className = 'field sized msg-block-text';
    ta.dataset.ui = 'edit-block-ta';
    ta.id = 'edit-msg-ta-' + idx;
    ta.setAttribute('data-block-idx', idx);
    ta.value = content || '';
    function setCount(text) {
      count.textContent = text;
      if (meta) meta.textContent = text;
    }
    ta.addEventListener('input', function () {
      autoGrowTextarea(ta);
      setCount(window.wordCountLabel(ta.value));
    });
    setCount(window.wordCountLabel(ta.value));
    body.appendChild(ta);
    panel.appendChild(body);
    card.appendChild(panel);

    card.addEventListener('toggle', function () {
      syncCard(section, card);
    });

    section.appendChild(card);
    syncCard(section, card);
    section.addEventListener('focusin', function () {
      setActiveSequence(idx);
    });
    return section;
  }

  window.actionFocusEditBlock = function (el) {
    var idx = el.dataset.blockIdx;
    if (editFilter === 'text' && el.dataset.kind !== 'text') {
      setEditFilter('all');
    }
    setActiveSequence(idx);
    var block = document.getElementById('edit-msg-block-' + idx);
    if (!block) return;
    var card = block.querySelector('[data-ui="edit-block-card"]');
    if (card && card.open === false) setBlockOpen(block, true);
    if (typeof block.scrollIntoView === 'function') {
      block.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  };

  function setEditFilter(filter) {
    editFilter = filter === 'text' ? 'text' : 'all';
    var textOnly = editFilter === 'text';
    var allBtn = document.getElementById('edit-msg-filter-all');
    var textBtn = document.getElementById('edit-msg-filter-text');
    if (allBtn) allBtn.classList.toggle('active', !textOnly);
    if (textBtn) textBtn.classList.toggle('active', textOnly);

    var seq = document.getElementById('edit-msg-sequence');
    if (seq) {
      var items = seq.querySelectorAll('[data-ui="edit-seq-item"]');
      for (var i = 0; i < items.length; i++) {
        items[i].classList.toggle('dimmed', textOnly && items[i].dataset.kind !== 'text');
      }
    }

    var container = document.getElementById('edit-msg-blocks');
    if (container) {
      var blocks = container.querySelectorAll('[data-ui="edit-block"]');
      for (var j = 0; j < blocks.length; j++) {
        blocks[j].classList.toggle('hidden', textOnly && blocks[j].dataset.kind !== 'text');
      }
    }
  }

  window.actionFilterEditBlocks = function (el) {
    setEditFilter(el.dataset.filter);
  };

  function renderToolBlock(idx, calls) {
    var section = document.createElement('section');
    section.className = 'msg-block msg-block-tool';
    section.id = 'edit-msg-block-' + idx;
    section.dataset.ui = 'edit-block';
    section.dataset.blockIdx = String(idx);
    section.dataset.kind = 'tool';
    section.addEventListener('focusin', function () {
      setActiveSequence(idx);
    });
    if (!calls || !calls.length) {
      var sep = document.createElement('div');
      sep.className = 'divider';
      section.appendChild(sep);
      return section;
    }
    var group = window.buildToolCallsGroup(calls);
    section.appendChild(group);
    return section;
  }

  function renderEditBlocks(blocks) {
    var container = document.getElementById('edit-msg-blocks');
    if (!container) return;
    container.innerHTML = '';
    var seq = document.getElementById('edit-msg-sequence');
    if (seq) seq.innerHTML = '';
    setEditFilter('all');

    var activeIdx = -1;
    for (var i = 0; i < blocks.length; i++) {
      if (blocks[i].type === 'text') { activeIdx = i; break; }
    }
    if (activeIdx === -1) activeIdx = 0;

    for (var i = 0; i < blocks.length; i++) {
      var blk = blocks[i];
      if (blk.type === 'tool_boundary') {
        container.appendChild(renderToolBlock(i, blk.calls));
        if (seq) {
          var toolMeta = document.createElement('span');
          toolMeta.textContent = 'tool';
          seq.appendChild(createSequenceItem(i, toolCallsLabel(blk.calls), 'tool', toolMeta));
        }
        continue;
      }
      var kind = blk.type === 'reasoning' ? 'reasoning' : 'text';
      var name = kind === 'reasoning' ? 'Reasoning' : 'Text';
      var meta = document.createElement('span');
      meta.textContent = window.wordCountLabel(blk.content);
      container.appendChild(createBlock(name, kind, i, blk.content, meta));
      if (seq) seq.appendChild(createSequenceItem(i, name, kind, meta));
    }

    setActiveSequence(activeIdx);
  }

  window.editMessage = async function (messageId, chatId) {
    try {
      var res = await hxFetch(window.api.chatMessage(chatId, messageId));
      if (!res.ok) throw new Error('Failed to load message');
      var data = await res.json();

      var blocks = buildEditBlocks(data.content, data.segments, data.reasoning);
      editBlocks = blocks;

      document.getElementById('edit-msg-id').value = messageId;
      document.getElementById('edit-msg-chat-id').value = chatId;

      renderEditBlocks(blocks);

      window.currentEditAttachments = data.attachments || [];
      window.renderEditModalAttachments();

      var main = document.getElementById('edit-msg-main');
      if (main) main.scrollTop = 0;
      window.openModal('modal-edit-message');
      autoGrowEditTextareas(document.getElementById('edit-msg-blocks'));
    } catch (err) {
      window.showErrorToast('Error editing message: ' + err.message);
    }
  };

  window.renderEditModalAttachments = function () {
    var container = document.getElementById('edit-msg-attachments');
    if (!container) return;

    container.innerHTML = '';
    var count = window.currentEditAttachments.length;
    var countEl = document.getElementById('edit-msg-att-count');
    if (countEl) countEl.textContent = String(count);
    if (count === 0) return;

    window.currentEditAttachments.forEach(function (att, idx) {
      var thumbnail = window.createMediaThumbnail({
        src: att.url || att.file_path || '',
        mimeType: att.mime_type,
        size: 48,
        onClick: function () {
          window.openLightbox(att.url || window.assetUrl(att.file_path));
        },
        onDelete: function () {
          window.deleteModalAttachment(idx);
        },
      });

      container.appendChild(thumbnail);
    });
  };

  window.saveMessageEdit = async function () {
    var messageId = document.getElementById('edit-msg-id').value;
    var chatId = document.getElementById('edit-msg-chat-id').value;
    var blocks = editBlocks;

    var textParts = [];
    var reasoningParts = [];
    var segments = [];
    for (var i = 0; i < blocks.length; i++) {
      var blk = blocks[i];
      if (blk.type === 'reasoning' || blk.type === 'text') {
        var ta = document.getElementById('edit-msg-ta-' + i);
        var text = ta ? ta.value.trim() : '';
        if (!text) continue;
        if (blk.type === 'reasoning') {
          reasoningParts.push(text);
          segments.push({ type: 'reasoning', html: escapeReasoningHtml(text), index: blk.index || 0 });
        } else {
          textParts.push(text);
          segments.push({ type: 'text', content: text });
        }
      } else if (blk.type === 'tool_boundary') {
        if (blk.calls && blk.calls.length > 0) {
          segments.push({ type: 'tool_boundary', tool_calls: blk.calls });
        } else {
          segments.push({ type: 'tool_boundary' });
        }
      }
    }

    var content = textParts.join('\n');
    var reasoning = reasoningParts.length > 0 ? reasoningParts.join('\n') : null;

    try {
      var res = await hxJson(window.api.chatMessage(chatId, messageId), 'PATCH', {
        content: content,
        reasoning: reasoning,
        attachment_ids: window.currentEditAttachments.map(function (a) { return a.id; }),
        segments: segments,
      });
      if (!res.ok) {
        var detail = '';
        try {
          var body = await res.json();
          detail = body && (body.detail || body.message);
        } catch (_) {}
        throw new Error(detail || 'HTTP ' + res.status);
      }

      window.closeModal('modal-edit-message', { discard: true });

      if (typeof refreshSingleMessage === 'function') {
        refreshSingleMessage(chatId, messageId);
      } else if (window.refreshMessageList) {
        window.refreshMessageList(chatId, [messageId]);
      }
    } catch (err) {
      window.showErrorToast('Failed to save edit: ' + err.message);
    }
  };

  window.uploadMessageAttachment = async function (inputEl) {
    if (!inputEl.files.length) return;
    await window.uploadMessageAttachmentFiles(Array.from(inputEl.files));
    inputEl.value = '';
  };

  window.uploadMessageAttachmentFiles = async function (files) {
    if (!files.length) return;
    var chatId = document.getElementById('edit-msg-chat-id').value;
    if (!chatId) return;

    var formData = new FormData();
    files.forEach(function (f) { formData.append('files', f); });

    try {
      var res = await hxFetch(window.api.chatAttachments(chatId), {
        method: 'POST',
        body: formData,
      });
      if (res.ok) {
        var data = await res.json();
        window.currentEditAttachments.push(...data.attachments);
        window.renderEditModalAttachments();
        window.ModalController.setDirty('modal-edit-message', true);
      } else {
        window.showErrorToast('Failed to upload attachment');
      }
    } catch (err) {
      console.error(err);
    }
  };

  window.deleteModalAttachment = function (idx) {
    window.currentEditAttachments.splice(idx, 1);
    window.renderEditModalAttachments();
    window.ModalController.setDirty('modal-edit-message', true);
  };

  if (typeof window.setupDropZone === 'function') {
    window.setupDropZone('#edit-msg-media', window.uploadMessageAttachmentFiles);
  }

  if (typeof window.addEventListener === 'function') {
    window.addEventListener('resize', function () {
      autoGrowEditTextareas(document.getElementById('edit-msg-blocks'));
    });
  }

})();
