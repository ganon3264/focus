(function () {
  var SELECTORS = [
    'textarea.edit-text',
    'textarea.msg-block-text',
    '#block-modal-textarea',
    '#block-modal-reasoning',
    '#text-expander-input',
    '[data-ui="char-block-content"]',
    '#var-modal-content',
    '#summary-settings-instruction',
  ];

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function isWordChar(ch) {
    return !!ch && /[A-Za-z0-9_]/.test(ch);
  }

  function scanTag(text, start) {
    var n = text.length;
    var j = start + 1;
    var closing = false;
    if (text[j] === '/') {
      closing = true;
      j++;
    }
    if (!/[A-Za-z_]/.test(text[j] || '')) return null;
    j++;
    while (j < n && /[A-Za-z0-9_.:-]/.test(text[j])) j++;

    if (closing) {
      while (j < n && /\s/.test(text[j])) j++;
      if (text[j] !== '>') return null;
      return { end: j + 1, cls: 'ed-tag' };
    }

    var sawBare = false;
    while (j < n) {
      var hadSpace = false;
      while (j < n && /\s/.test(text[j])) {
        hadSpace = true;
        j++;
      }
      if (j >= n) return null;
      if (text[j] === '>') return { end: j + 1, cls: 'ed-tag' };
      if (text[j] === '/') {
        if (text[j + 1] === '>') return { end: j + 2, cls: 'ed-tag' };
        return null;
      }
      if (!hadSpace) return null;
      if (!/[A-Za-z_:]/.test(text[j])) return null;
      var attrEnd = j + 1;
      while (attrEnd < n && /[A-Za-z0-9_.:-]/.test(text[attrEnd])) attrEnd++;
      var k = attrEnd;
      while (k < n && /\s/.test(text[k])) k++;
      if (text[k] === '=') {
        j = k + 1;
        while (j < n && /\s/.test(text[j])) j++;
        if (text[j] === '"' || text[j] === "'") {
          var quote = text[j];
          j++;
          while (j < n && text[j] !== quote) j++;
          if (j >= n) return null;
          j++;
        } else {
          var valStart = j;
          while (j < n && !/[\s"'=<>`]/.test(text[j])) j++;
          if (j === valStart) return null;
        }
      } else {
        if (sawBare) return null;
        sawBare = true;
        j = attrEnd;
      }
    }
    return null;
  }

  function scanXml(text, start) {
    if (text.startsWith('<!--', start)) {
      var c = text.indexOf('-->', start + 4);
      return c === -1 ? null : { end: c + 3, cls: 'ed-comment' };
    }
    if (text.startsWith('<![CDATA[', start)) {
      var cd = text.indexOf(']]>', start + 9);
      return cd === -1 ? null : { end: cd + 3, cls: 'ed-cdata' };
    }
    if (text.startsWith('<?', start)) {
      var pi = text.indexOf('?>', start + 2);
      return pi === -1 ? null : { end: pi + 2, cls: 'ed-pi' };
    }
    if (text.startsWith('<!', start)) return null;
    return scanTag(text, start);
  }

  function scanMacro(text, start) {
    var n = text.length;
    var depth = 0;
    var j = start;
    while (j < n) {
      if (text[j] === '{' && text[j + 1] === '{') {
        depth++;
        j += 2;
      } else if (text[j] === '}' && text[j + 1] === '}') {
        depth--;
        j += 2;
        if (depth === 0) return { end: j, closed: true };
      } else {
        j++;
      }
    }
    return { end: n, closed: false };
  }

  function scanInlineCode(text, start) {
    var n = text.length;
    var run = 0;
    while (start + run < n && text[start + run] === '`') run++;
    var marker = text.slice(start, start + run);
    var j = start + run;
    while (j < n) {
      var idx = text.indexOf(marker, j);
      if (idx === -1) return null;
      var before = text[idx - 1];
      var after = text[idx + run];
      if (before !== '`' && after !== '`') {
        return { end: idx + run, cls: 'ed-code ed-inline' };
      }
      j = idx + run;
    }
    return null;
  }

  function scanEmphasis(text, start) {
    var ch = text[start];
    if (ch !== '*' && ch !== '_') return null;
    var n = text.length;
    var double = text[start + 1] === ch;

    if (double) {
      if (ch === '_' && isWordChar(text[start - 1])) return null;
      var close = text.indexOf(ch + ch, start + 2);
      if (close === -1) return null;
      var inner = text.slice(start + 2, close);
      if (!inner || inner.indexOf('\n') !== -1) return null;
      if (/^\s|\s$/.test(inner)) return null;
      if (ch === '_' && isWordChar(text[close + 2])) return null;
      return { end: close + 2, cls: 'ed-emphasis ed-bold' };
    }

    if (ch === '_' && isWordChar(text[start - 1])) return null;
    var closeSingle = text.indexOf(ch, start + 1);
    if (closeSingle === -1) return null;
    var innerSingle = text.slice(start + 1, closeSingle);
    if (!innerSingle || innerSingle.indexOf('\n') !== -1) return null;
    if (/^\s|\s$/.test(innerSingle)) return null;
    if (ch === '_' && isWordChar(text[closeSingle + 1])) return null;
    if (text[closeSingle + 1] === ch) return null;
    return { end: closeSingle + 1, cls: 'ed-emphasis ed-italic' };
  }

  function scanLink(text, start) {
    var sub = text.slice(start);
    var m = /^!?\[[^\]\n]+\]\([^)\n]+\)/.exec(sub);
    if (!m) return null;
    return { end: start + m[0].length, cls: 'ed-link' };
  }

  function scanFence(text, start) {
    var sub = text.slice(start);
    var open = /^( {0,3})(`{3,}|~{3,})[^\n]*/.exec(sub);
    if (!open) return null;
    var char = open[2][0];
    var len = open[2].length;
    var lineEnd = start + open[0].length;
    if (lineEnd >= text.length) return { end: text.length };
    if (text[lineEnd] !== '\n') return { end: text.length };
    var j = lineEnd + 1;
    while (j < text.length) {
      var nl = text.indexOf('\n', j);
      var endIdx = nl === -1 ? text.length : nl;
      var line = text.slice(j, endIdx);
      var close = /^ {0,3}(`{3,}|~{3,})\s*$/.exec(line);
      if (close && close[1][0] === char && close[1].length >= len) {
        return { end: nl === -1 ? text.length : nl + 1 };
      }
      if (nl === -1) break;
      j = nl + 1;
    }
    return { end: text.length };
  }

  function tokenize(text) {
    var tokens = [];
    var n = text.length;
    var i = 0;
    var plainStart = 0;

    function push(cls, start, end) {
      if (end <= start) return;
      tokens.push({ cls: cls, text: text.slice(start, end), start: start, end: end });
    }

    function flushPlain(until) {
      if (until > plainStart) push(null, plainStart, until);
      plainStart = until;
    }

    while (i < n) {
      var atLineStart = i === 0 || text[i - 1] === '\n';

      if (atLineStart) {
        var fence = scanFence(text, i);
        if (fence) {
          flushPlain(i);
          push('ed-code ed-fenced', i, fence.end);
          i = fence.end;
          plainStart = i;
          continue;
        }

        var rest = text.slice(i);
        var heading = /^ {0,3}(#{1,6})/.exec(rest);
        if (heading) {
          var afterHeading = rest.charAt(heading[0].length);
          if (afterHeading === '' || afterHeading === '\n' || afterHeading === ' ' || afterHeading === '\t') {
            flushPlain(i);
            push('ed-heading', i, i + heading[0].length);
            i += heading[0].length;
            plainStart = i;
            continue;
          }
        }

        var quote = /^ {0,3}>+ ?/.exec(rest);
        if (quote) {
          flushPlain(i);
          push('ed-quote', i, i + quote[0].length);
          i += quote[0].length;
          plainStart = i;
          continue;
        }

        var list = /^ {0,3}(?:[-*+]|\d+[.)])(?=[ \t])/.exec(rest);
        if (list) {
          flushPlain(i);
          push('ed-list', i, i + list[0].length);
          i += list[0].length;
          plainStart = i;
          continue;
        }
      }

      var ch = text[i];

      if (ch === '{' && text[i + 1] === '{') {
        flushPlain(i);
        var macro = scanMacro(text, i);
        if (macro.closed) {
          push('ed-macro', i, macro.end);
        } else {
          push('ed-macro-unclosed', i, macro.end);
        }
        i = macro.end;
        plainStart = i;
        if (!macro.closed) break;
        continue;
      }

      if (ch === '<') {
        var xml = scanXml(text, i);
        if (xml) {
          flushPlain(i);
          push(xml.cls, i, xml.end);
          i = xml.end;
          plainStart = i;
          continue;
        }
      }

      if (ch === '`') {
        var code = scanInlineCode(text, i);
        if (code) {
          flushPlain(i);
          push(code.cls, i, code.end);
          i = code.end;
          plainStart = i;
          continue;
        }
      }

      if (ch === '[' || (ch === '!' && text[i + 1] === '[')) {
        var link = scanLink(text, i);
        if (link) {
          flushPlain(i);
          push(link.cls, i, link.end);
          i = link.end;
          plainStart = i;
          continue;
        }
      }

      if (ch === '*' || ch === '_') {
        var em = scanEmphasis(text, i);
        if (em) {
          flushPlain(i);
          push(em.cls, i, em.end);
          i = em.end;
          plainStart = i;
          continue;
        }
      }

      i++;
    }

    flushPlain(n);
    return tokens;
  }

  var MARKUP_CLASSES = {
    'ed-macro': true,
    'ed-macro-unclosed': true,
    'ed-tag': true,
    'ed-comment': true,
    'ed-cdata': true,
    'ed-pi': true,
  };

  function isMarkupToken(tok) {
    if (!tok || !tok.cls) return false;
    var classes = String(tok.cls).split(/\s+/);
    for (var i = 0; i < classes.length; i++) {
      if (MARKUP_CLASSES[classes[i]]) return true;
    }
    return false;
  }

  function renderTokens(tokens) {
    var out = '';
    for (var t = 0; t < tokens.length; t++) {
      var tok = tokens[t];
      var markup = isMarkupToken(tok);
      var cls = tok.cls;
      if (markup) cls += ' ed-markup';
      var cursor = typeof tok.start === 'number' ? tok.start : 0;
      var parts = tok.text.split('\n');
      for (var p = 0; p < parts.length; p++) {
        var part = parts[p];
        var partStart = cursor;
        var partEnd = partStart + part.length;
        cursor = partEnd + 1;
        if (part) {
          var escaped = escapeHtml(part);
          if (cls) {
            out += '<span class="' + cls + '" data-start="' + partStart +
              '" data-end="' + partEnd + '">' + escaped + '</span>';
          } else {
            out += escaped;
          }
        }
        if (p < parts.length - 1) {
          out += '<span class="ed-eol" aria-hidden="true">↵</span>\n';
        }
      }
    }
    out += '<span class="ed-eol" aria-hidden="true">↵</span>';
    return out;
  }

  function tokenizeValue(value) {
    var text = value == null ? '' : String(value);
    return text.replace(/\r\n?/g, '\n');
  }

  function highlight(input) {
    var text = tokenizeValue(input);
    if (!text) return '';
    return renderTokens(tokenize(text));
  }

  function getComputed(el) {
    if (typeof window.getComputedStyle !== 'function') return null;
    try {
      return window.getComputedStyle(el);
    } catch (e) {
      return null;
    }
  }

  function copyMetrics(el, mirror) {
    var cs = getComputed(el);
    if (!cs) return;
    var props = [
      'fontFamily', 'fontSize', 'fontWeight', 'fontStyle', 'fontVariant',
      'lineHeight', 'letterSpacing', 'wordSpacing', 'textTransform',
      'textAlign', 'textIndent', 'paddingTop', 'paddingRight',
      'paddingBottom', 'paddingLeft', 'tabSize', 'whiteSpace',
      'overflowWrap', 'wordBreak', 'borderRadius',
    ];
    for (var i = 0; i < props.length; i++) {
      var prop = props[i];
      if (cs[prop] != null) mirror.style[prop] = cs[prop];
    }
  }

  function syncLayout(el) {
    var info = el.__editorHighlight;
    if (!info || !info.mirror) return;
    var mirror = info.mirror;
    var parent = el.parentNode;
    if (!parent || typeof el.getBoundingClientRect !== 'function') return;
    if (typeof parent.getBoundingClientRect !== 'function') return;

    copyMetrics(el, mirror);

    var tr = el.getBoundingClientRect();
    var pr = parent.getBoundingClientRect();
    var cs = getComputed(el);
    var borderLeft = cs ? parseFloat(cs.borderLeftWidth) || 0 : 0;
    var borderTop = cs ? parseFloat(cs.borderTopWidth) || 0 : 0;
    var parentLeft = typeof parent.clientLeft === 'number' ? parent.clientLeft : 0;
    var parentTop = typeof parent.clientTop === 'number' ? parent.clientTop : 0;
    var cw = typeof el.clientWidth === 'number' && el.clientWidth > 0 ? el.clientWidth : tr.width;
    var ch = typeof el.clientHeight === 'number' && el.clientHeight > 0 ? el.clientHeight : tr.height;

    mirror.style.left = (tr.left - pr.left - parentLeft + borderLeft) + 'px';
    mirror.style.top = (tr.top - pr.top - parentTop + borderTop) + 'px';
    mirror.style.width = cw + 'px';
    mirror.style.height = ch + 'px';
    mirror.scrollTop = el.scrollTop || 0;
    mirror.scrollLeft = el.scrollLeft || 0;
  }

  function selectionRange(el) {
    if (!el) return null;
    var doc = el.ownerDocument || (typeof document !== 'undefined' ? document : null);
    if (doc && doc.activeElement !== undefined && doc.activeElement !== el) return null;
    var start = el.selectionStart;
    var end = el.selectionEnd;
    if (typeof start !== 'number' || typeof end !== 'number') return null;
    if (isNaN(start) || isNaN(end)) return null;
    if (start > end) {
      var tmp = start;
      start = end;
      end = tmp;
    }
    return { start: start, end: end };
  }

  function rangeOverlapsToken(range, tokenStart, tokenEnd) {
    if (range.start === range.end) {
      return range.start >= tokenStart && range.start <= tokenEnd;
    }
    return tokenStart < range.end && tokenEnd > range.start;
  }

  function syncSelection(el) {
    var info = el && el.__editorHighlight;
    if (!info || !info.mirror) return;
    var mirror = info.mirror;
    if (typeof mirror.querySelectorAll !== 'function') return;
    var spans = mirror.querySelectorAll('.ed-markup');
    if (!spans || !spans.length) return;
    var range = selectionRange(el);
    for (var i = 0; i < spans.length; i++) {
      var span = spans[i];
      if (!span || !span.classList) continue;
      var startAttr = typeof span.getAttribute === 'function' ? span.getAttribute('data-start') : null;
      var endAttr = typeof span.getAttribute === 'function' ? span.getAttribute('data-end') : null;
      var tokenStart = startAttr == null ? null : Number(startAttr);
      var tokenEnd = endAttr == null ? null : Number(endAttr);
      var unmasked = false;
      if (range && tokenStart != null && tokenEnd != null &&
          !isNaN(tokenStart) && !isNaN(tokenEnd)) {
        unmasked = rangeOverlapsToken(range, tokenStart, tokenEnd);
      }
      if (typeof span.classList.toggle === 'function') {
        span.classList.toggle('ed-unmasked', unmasked);
      } else if (unmasked) {
        span.classList.add('ed-unmasked');
      } else {
        span.classList.remove('ed-unmasked');
      }
    }
  }

  function updateText(el) {
    var info = el.__editorHighlight;
    if (!info || !info.mirror) return;
    var text = tokenizeValue(el.value || '');
    var tokens = text ? tokenize(text) : [];
    info.mirror.innerHTML = text ? renderTokens(tokens) : '';
    syncLayout(el);
    syncSelection(el);
  }

  function hookValue(el) {
    if (el.__editorValueHooked) return;
    try {
      if (typeof window.HTMLTextAreaElement === 'undefined') return;
      var proto = window.HTMLTextAreaElement.prototype;
      var desc = Object.getOwnPropertyDescriptor(proto, 'value');
      if (!desc || typeof desc.get !== 'function' || typeof desc.set !== 'function') return;
      Object.defineProperty(el, 'value', {
        configurable: true,
        get: function () { return desc.get.call(this); },
        set: function (value) {
          desc.set.call(this, value);
          updateText(this);
        },
      });
      el.__editorValueHooked = true;
    } catch (e) {}
  }

  function attach(textarea) {
    if (!textarea || !textarea.tagName || textarea.tagName.toLowerCase() !== 'textarea') {
      return null;
    }
    var doc = textarea.ownerDocument || (typeof document !== 'undefined' ? document : null);
    if (!doc || typeof doc.createElement !== 'function') return null;
    var parent = textarea.parentNode;
    if (!parent) return null;

    var existing = textarea.__editorHighlight;
    if (existing && existing.mirror && existing.mirror.parentNode === parent) {
      updateText(textarea);
      return existing.mirror;
    }
    if (existing && existing.mirror && existing.mirror.parentNode) {
      existing.mirror.remove();
    }

    var mirror = doc.createElement('div');
    mirror.className = 'editor-mirror';
    mirror.setAttribute('aria-hidden', 'true');
    mirror.setAttribute('tabindex', '-1');

    var parentCs = getComputed(parent);
    if (!parentCs || parentCs.position === 'static') {
      parent.classList.add('editor-host');
    }
    textarea.classList.add('editor-input');

    if (typeof parent.insertBefore === 'function') {
      parent.insertBefore(mirror, textarea.nextSibling || null);
    } else {
      parent.appendChild(mirror);
    }

    textarea.__editorHighlight = { mirror: mirror };

    if (typeof textarea.addEventListener === 'function') {
      textarea.addEventListener('input', function () { updateText(textarea); });
      textarea.addEventListener('change', function () { updateText(textarea); });
      textarea.addEventListener('select', function () { syncSelection(textarea); });
      textarea.addEventListener('keyup', function () { syncSelection(textarea); });
      textarea.addEventListener('mouseup', function () { syncSelection(textarea); });
      textarea.addEventListener('click', function () { syncSelection(textarea); });
      textarea.addEventListener('scroll', function () {
        if (!textarea.__editorHighlight) return;
        mirror.scrollTop = textarea.scrollTop || 0;
        mirror.scrollLeft = textarea.scrollLeft || 0;
      });
      textarea.addEventListener('focus', function () {
        updateText(textarea);
      });
      textarea.addEventListener('blur', function () { syncSelection(textarea); });
    }

    hookValue(textarea);
    updateText(textarea);

    if (typeof window.ResizeObserver === 'function') {
      var ro = new window.ResizeObserver(function () { syncLayout(textarea); });
      ro.observe(textarea);
    }

    return mirror;
  }

  function matchesSelector(el, sel) {
    if (!el || typeof el.matches !== 'function') return false;
    try {
      return el.matches(sel);
    } catch (e) {
      return false;
    }
  }

  function attachAll(root) {
    var doc = root || (typeof document !== 'undefined' ? document : null);
    if (!doc || typeof doc.querySelectorAll !== 'function') return;
    for (var s = 0; s < SELECTORS.length; s++) {
      var nodes = doc.querySelectorAll(SELECTORS[s]);
      for (var i = 0; i < nodes.length; i++) attach(nodes[i]);
    }
  }

  function refresh(el) {
    if (!el) return;
    if (!el.__editorHighlight) {
      attach(el);
      return;
    }
    updateText(el);
  }

  function refreshAll() {
    if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return;
    for (var s = 0; s < SELECTORS.length; s++) {
      var nodes = document.querySelectorAll(SELECTORS[s]);
      for (var i = 0; i < nodes.length; i++) refresh(nodes[i]);
    }
  }

  function isEditableTarget(node) {
    if (!node || !node.tagName || node.tagName.toLowerCase() !== 'textarea') return false;
    for (var s = 0; s < SELECTORS.length; s++) {
      if (matchesSelector(node, SELECTORS[s])) return true;
    }
    return false;
  }

  function attachWithin(node) {
    if (!node || node.nodeType === 3) return;
    if (isEditableTarget(node)) attach(node);
    if (typeof node.querySelectorAll !== 'function') return;
    for (var s = 0; s < SELECTORS.length; s++) {
      if (matchesSelector(node, SELECTORS[s])) {
        attach(node);
        continue;
      }
      var nodes = node.querySelectorAll(SELECTORS[s]);
      for (var i = 0; i < nodes.length; i++) attach(nodes[i]);
    }
  }

  var observer = null;

  function observe() {
    if (observer) return;
    if (typeof MutationObserver === 'undefined') return;
    var root = document && (document.body || document.documentElement);
    if (!root) return;
    observer = new MutationObserver(function (mutations) {
      for (var m = 0; m < mutations.length; m++) {
        var added = mutations[m].addedNodes || [];
        for (var a = 0; a < added.length; a++) attachWithin(added[a]);
      }
    });
    observer.observe(root, { childList: true, subtree: true });
  }

  function onDomReady(fn) {
    if (typeof document === 'undefined') return;
    if (document.readyState === 'loading' && typeof document.addEventListener === 'function') {
      document.addEventListener('DOMContentLoaded', fn, { once: true });
    } else {
      fn();
    }
  }

  function init() {
    attachAll();
    observe();
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('htmx:afterSwap', function () { attachAll(); });
      document.addEventListener('htmx:afterSettle', function () { attachAll(); });
      document.addEventListener('focusin', function (e) {
        if (e && isEditableTarget(e.target)) refresh(e.target);
      });
      document.addEventListener('selectionchange', function () {
        var active = document.activeElement;
        if (active && isEditableTarget(active)) syncSelection(active);
      });
    }
    if (typeof window.addEventListener === 'function') {
      window.addEventListener('resize', refreshAll);
    }
    if (typeof window.openModal === 'function' && !window.__editorOpenHook) {
      window.__editorOpenHook = true;
      var openModal = window.openModal;
      window.openModal = function () {
        var result = openModal.apply(this, arguments);
        refreshAll();
        return result;
      };
    }
  }

  window.EditorHighlight = {
    SELECTORS: SELECTORS,
    highlight: highlight,
    attach: attach,
    attachAll: attachAll,
    refresh: refresh,
    refreshAll: refreshAll,
    syncSelection: syncSelection,
    updateMasks: syncSelection,
  };

  onDomReady(init);
})();
