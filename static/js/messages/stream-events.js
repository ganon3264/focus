// Pure SSE event layer: StreamState, HANDLERS table, dispatch, finalize.
// Lifecycle (fetch, stop escalation) lives in core/generation-session.js;
// this module never touches fetch/abort state. Handlers record outcomes on
// the state object instead of throwing — the session loop decides what to do.
(function () {
  var dbg = function () {};
  if (window.DEBUG) {
    dbg = function () { console.log('[stream]', Array.prototype.slice.call(arguments)); };
  }

  function _lastSegment(state) {
    return state.segments.length > 0 ? state.segments[state.segments.length - 1] : null;
  }

  function _topLevelEl(seg) {
    if (!seg) return null;
    if (seg.group && seg.group.parentNode) return seg.group;
    return seg.el;
  }

  function _appendSegment(state, type, el) {
    var prev = _lastSegment(state);
    var anchor = _topLevelEl(prev);
    if (anchor && anchor.parentNode) {
      anchor.parentNode.insertBefore(el, anchor.nextSibling);
    } else {
      var bodyEl = state.asstDiv.querySelector('[data-ui="message-body"]');
      if (bodyEl) bodyEl.appendChild(el);
    }
    state.segments.push({ type: type, el: el });
    window.syncStreamingView(state.asstDiv);
  }

  function _findOrCreateSegment(state, type, createFn) {
    var last = _lastSegment(state);
    if (last && last.type === type) return last;
    var el = createFn();
    _appendSegment(state, type, el);
    return state.segments[state.segments.length - 1];
  }

  function _currentToolGroup(state) {
    var last = _lastSegment(state);
    if (!last) return null;
    if (last.type === 'tool_calls') return last.el;
    return last.group || null;
  }

  // Mutable state container for one generation
  window.StreamState = function (chatId, asstDiv, isRegen, continueText, continueReasoning) {
    this.chatId = chatId;
    this.asstDiv = asstDiv;
    this.isRegen = isRegen;
    this.continueText = continueText || null;
    this.continueReasoning = continueReasoning || null;
    this.fullText = '';
    this.messageId = null;
    this.userMessageId = null;
    this.done = false;
    this.errorMsg = null;
    this.stopRequested = false;
    this.retryCount = 0;
    this.segments = [];
    this.controller = new AbortController();
  };

  // ── Identity adoption (shared by stream and non-stream paths) ──

  window.adoptUserMessageId = function (state) {
    if (!state.userMessageId || state.isRegen) return;
    var tempUserMsg = document.getElementById('temp-user-msg');
    if (tempUserMsg) {
      tempUserMsg.id = MessageIdentity.domId(state.userMessageId);
      tempUserMsg.dataset.messageId = state.userMessageId;
    }
  };

  window.bindAssistantIdentity = function (state) {
    if (!state.messageId) return;
    var known = state.asstDiv.dataset.messageId;
    // Reusing an existing node (regenerate/continue/swipe) that already belongs
    // to another message: the server answered for a row the DOM did not expect,
    // so a single-node refresh would not be enough to resynchronise.
    if (known && known !== String(state.messageId)) state.identityChanged = true;
    state.asstDiv.id = MessageIdentity.domId(state.messageId);
    state.asstDiv.dataset.messageId = state.messageId;
  };

  // ── Render coalescing: at most one markdown pass per frame ──
  var _rafId = null;

  // Every pass re-parses the whole accumulated segment, so a long reply costs
  // O(n²). Past a few KB, render on a cadence instead of every frame; the
  // forced pass in finalizeStreamRender leaves the last frame complete.
  function renderInterval(length) {
    return length < 4000 ? 0 : Math.min(120, Math.floor(length / 400));
  }

  function renderSegment(seg) {
    if (seg.type === 'reasoning') {
      var rc = seg.el.querySelector('[data-ui~="reasoning-content"]');
      if (!rc) return false;
      rc.innerHTML = window.renderMessage(seg.content);
      rc.classList.add('processed');
      return true;
    }
    if (seg.type === 'text') {
      window.preserveOpenStates(seg.el, function () { return window.renderMessage(seg.content); });
      return true;
    }
    return false;
  }

  function flushRenders(state) {
    _rafId = null;
    var firstRendered = null;
    var now = Date.now();
    for (var i = 0; i < state.segments.length; i++) {
      var seg = state.segments[i];
      if ((seg.type === 'text' || seg.type === 'reasoning') && seg.dirty) {
        if (now - (seg.renderedAt || 0) < renderInterval(seg.content.length)) continue;
        renderSegment(seg);
        seg.renderedAt = now;
        seg.dirty = false;
        if (seg.type === 'text' && !firstRendered) firstRendered = seg.el;
      }
    }
    if (firstRendered && window._updateReasoningButton) window._updateReasoningButton(firstRendered);
    window.syncStreamingView(state.asstDiv);
  }

  function scheduleFlush(state) {
    if (_rafId !== null) return;
    _rafId = requestAnimationFrame(function () { flushRenders(state); });
  }

  // ── Transparent-retry feedback ──
  // The server tells us how long it will wait before the next attempt; show
  // that as one live info toast (attempt, countdown, reason) rather than a
  // generic message that vanishes the moment the retry succeeds.
  var RETRY_TOAST_ID = 'gen-retry';
  var RETRY_KIND_LABELS = {
    rate_limit: 'Rate limit',
    server: 'Server error',
    timeout: 'Timeout / connection',
    auth: 'Authentication',
    bad_request: 'Bad request',
    payment: 'Payment required',
  };
  var _retry = null; // { deadline, attempt, max, kind, status, reason, timer }

  function _retryCodeLine() {
    var label = RETRY_KIND_LABELS[_retry.kind] || '';
    if (label && _retry.status) return 'HTTP ' + _retry.status + ' \u00b7 ' + label;
    if (label) return label;
    if (_retry.status) return 'HTTP ' + _retry.status;
    return '';
  }

  function _retryText() {
    if (!_retry) return '';
    var seconds = Math.max(0, Math.ceil((_retry.deadline - Date.now()) / 1000));
    var head = 'Retrying (' + _retry.attempt + '/' + _retry.max + ')';
    head += seconds > 0 ? ' in ' + seconds + 's' : ' in \u2026';
    var lines = [head];
    var code = _retryCodeLine();
    if (code) lines.push(code);
    if (_retry.reason) lines.push(_retry.reason);
    return lines.join('\n');
  }

  function _renderRetry() {
    if (_retry && window.showInfoToast) {
      window.showInfoToast(_retryText(), { id: RETRY_TOAST_ID, duration: 0, maxChars: 200 });
    }
  }

  function _stopRetryFeedback() {
    if (_retry && _retry.timer) clearInterval(_retry.timer);
    _retry = null;
  }

  // Dismiss the retry toast and stop its countdown. Safe to call at any point
  // (done/error/truncated stream/abort) so the timer can't outlive the run.
  window.resetRetryFeedback = function () {
    _stopRetryFeedback();
    if (window.hideToast) window.hideToast(RETRY_TOAST_ID);
  };

  function _startRetryFeedback(data) {
    _stopRetryFeedback();
    _retry = {
      deadline: Date.now() + (Math.max(0, Number(data.delay) || 0) * 1000),
      attempt: data.attempt || 1,
      max: data.max || 1,
      kind: data.kind || '',
      status: data.status != null ? data.status : null,
      reason: String(data.reason || '').split('\n')[0],
      timer: null,
    };
    _renderRetry();
    _retry.timer = setInterval(_renderRetry, 500);
  }

  // Exposed so non-generation flows (summarization) can reuse the same retry
  // feedback toast without going through a generation state object.
  window.startRetryFeedback = _startRetryFeedback;

  // ── Handlers ──
  var HANDLERS = {};

  HANDLERS.start = function (state, data) {
    state.messageId = data.message_id;
    state.userMessageId = data.user_message_id;

    dbg('SSE start: message_id=%s, user_message_id=%s', data.message_id, data.user_message_id);

    window.adoptUserMessageId(state);
  };

  HANDLERS.tool_calls = function (state, data) {
    var group = _currentToolGroup(state);
    if (!group) {
      group = window.segmentBuilders.tool_calls(data.calls);
      _appendSegment(state, 'tool_calls', group);
    } else {
      var prev = _lastSegment(state);
      if (prev && prev.type === 'reasoning') prev.closed = true;
      for (var i = 0; i < data.calls.length; i++) {
        window.appendToolCallToGroup(group, data.calls[i]);
      }
      window.syncStreamingView(state.asstDiv);
    }
    var last = _lastSegment(state);
    if (last) last.group = group;
  };

  HANDLERS.tool_result = function (state, data) {
    var group = _currentToolGroup(state);
    if (!group) return;
    window.updateToolCallCard(group, data.call_id, data.result, data.is_error, data.image_url);
  };

  HANDLERS.reasoning = function (state, data) {
    var last = _lastSegment(state);
    var seg;
    var fresh = false;
    if (last && last.type === 'reasoning' && !last.closed) {
      seg = last;
    } else {
      var rcCount = 0;
      for (var i = 0; i < state.segments.length; i++) {
        if (state.segments[i].type === 'reasoning') rcCount++;
      }
      // index 0 is reserved for reasoning that arrived before any text or
      // tool call (header-controlled). Anything else gets an inline toggle
      // with a unique index (1, 2, ...).
      var hasPrecedingContent = rcCount === 0 && state.segments.some(function (s) { return s.type !== 'reasoning'; });
      var idx = (rcCount === 0 && !hasPrecedingContent) ? 0 : rcCount + 1;
      if (last && last.group) {
        var built = window.appendToolReasoningToGroup(last.group, idx);
        seg = { type: 'reasoning', el: built.card, group: last.group, headless: false, content: '' };
        state.segments.push(seg);
        window.syncStreamingView(state.asstDiv);
      } else {
        var el = window.segmentBuilders.reasoning(idx);
        _appendSegment(state, 'reasoning', el);
        seg = _lastSegment(state);
        seg.headless = idx === 0;
      }
      fresh = true;
    }
    seg.content = (seg.content || '') + (data.text || '');
    seg.dirty = true;
    scheduleFlush(state);
    if (window._updateReasoningButton) window._updateReasoningButton(state.asstDiv);
    // The preference decides the opening state once, when the block appears;
    // from then on the reader's own fold is theirs (it is not re-opened on the
    // next token). Only the headless first block has a header toggle to fold it
    // with, so a later block is left alone.
    if (fresh && seg.headless && window.reasoningOpensOnStream && window.reasoningOpensOnStream()) {
      window.setReasoningOpen(state.asstDiv, true);
    }
  };

  // Only fields with stream_to_sse reach the wire; currently that's reasoning.
  HANDLERS.meta = function (state, data) {
    if (data.field === 'reasoning') HANDLERS.reasoning(state, data);
  };

  // OpenRouter debug echo (sampler toggle `echo_upstream_body`): the
  // transformed upstream request body, or streaming timing milestones.
  HANDLERS.debug = function (state, data) {
    console.log('[OpenRouter] upstream debug:', data.debug);
  };

  HANDLERS.token = function (state, data) {
    state.fullText += data.text;
    var seg = _findOrCreateSegment(state, 'text', function () {
      return window.segmentBuilders.text();
    });
    seg.content = (seg.content || '') + data.text;
    seg.dirty = true;
    scheduleFlush(state);
  };

  HANDLERS.done = function (state, data) {
    state.done = true;
    state.messageId = data.message_id;
    if (data.finish_reason === 'length') {
      window.showInfoToast('Reply cut off at the token limit — raise Max Tokens in the sampler.', {
        duration: 8000,
      });
    }
    if (state.retryCount) {
      window.resetRetryFeedback();
      // A stopped run can land here via the server's stop terminal event; it is
      // not a recovery, so do not claim one.
      if (!state.stopRequested && window.showSuccessToast) {
        var attempts = state.retryCount;
        window.showSuccessToast(
          'Recovered after ' + attempts + ' retr' + (attempts === 1 ? 'y' : 'ies'),
          { duration: 2500 },
        );
      }
    }
    dbg('SSE done: message_id=%s', data.message_id);
  };

  HANDLERS.plugin = function (state, data) {
    (data.logs || []).forEach(function (log) {
      var msg = log.message || '';
      if (log.level === 'error') { if (window.showErrorToast) window.showErrorToast(msg); }
      else if (log.level === 'success') { if (window.showSuccessToast) window.showSuccessToast(msg); }
      else { if (window.showInfoToast) window.showInfoToast(msg); }
    });
    (data.files || []).forEach(function (f) {
      if (!f || !f.data || !f.mime || f.mime.indexOf('audio/') !== 0) return;
      try {
        var bin = atob(f.data);
        var bytes = new Uint8Array(bin.length);
        for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        var url = URL.createObjectURL(new Blob([bytes], { type: f.mime }));
        var audio = new Audio(url);
        audio.onended = function () { URL.revokeObjectURL(url); };
        audio.play().catch(function () {});
      } catch (e) {}
    });
    if (data.status === 'error') {
      if (window.showErrorToast) window.showErrorToast(data.error || (data.name + ' failed'));
    }
  };

  HANDLERS.error = function (state, data) {
    state.errorMsg = data.error;
    if (state.retryCount) window.resetRetryFeedback();
  };

  // The server is transparently retrying a failed provider request; one live
  // toast is refreshed (not stacked) across attempts by its stable id.
  HANDLERS.retry = function (state, data) {
    state.retryCount++;
    _startRetryFeedback(data);
  };

  window.dispatchStreamEvent = function (state, json) {
    var handler = HANDLERS[json.type];
    if (!handler) {
      console.warn('[stream] unknown SSE event type:', json.type, json);
      return;
    }
    handler(state, json);
  };

  window.finalizeStreamRender = function (state) {
    // Retry feedback must never outlive the run (a truncated stream never
    // dispatches `done`, so this is the only cleanup point).
    window.resetRetryFeedback();
    // Cancel a pending frame and render everything left dirty right now —
    // the DOM must be complete before the post-stream server refresh.
    if (_rafId !== null) {
      cancelAnimationFrame(_rafId);
      _rafId = null;
    }
    var firstRendered = null;
    for (var si = 0; si < state.segments.length; si++) {
      var seg = state.segments[si];
      if ((seg.type === 'text' || seg.type === 'reasoning') && seg.dirty) {
        renderSegment(seg);
        seg.dirty = false;
        if (seg.type === 'text' && !firstRendered) firstRendered = seg.el;
      }
    }
    if (window._updateReasoningButton) {
      var firstText = null;
      for (var sj = 0; sj < state.segments.length; sj++) {
        if (state.segments[sj].type === 'text') { firstText = state.segments[sj].el; break; }
      }
      window._updateReasoningButton(firstText || state.asstDiv);
    }
    // A buffered reply's single token lands in the same tick as `done`, so the
    // frame that would have unhidden the body is cancelled above: the body is
    // display:none while it has nothing to show, and only this pass can bring the
    // reply on screen before the post-stream refresh replaces the node.
    window.syncStreamingView(state.asstDiv);
    // Generation is over: the pending rail state must not depend on the post-stream
    // refresh finding this node (it does not, if the row has nothing stored).
    window.hideMessagePending(state.asstDiv);
    window.bindAssistantIdentity(state);
  };
})();
