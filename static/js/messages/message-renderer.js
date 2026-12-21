window.escapeHtml = function (text) {
  // Escape for both text and (double-quoted) attribute contexts: & < > " '
  return String(text == null ? '' : text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
};

window.extractThoughtsSafely = function (text) {
  text = (text || '').replace(/<thought_signature>[\s\S]*?(?:<\/thought_signature>|$)/g, '');
  return { thoughts: [], processed: text };
};

window.closeMarkdown = function (text) {
  if (!text) return text;
  var result = remend(text, {
    links: false,
    images: false,
    katex: false,
    inlineKatex: false,
    setextHeadings: false,
    singleTilde: false,
    bold: false,
    italic: false,
    boldItalic: false,
    inlineCode: true,
    strikethrough: true,
  });
  var fences = result.match(/```/g);
  if (fences && fences.length % 2 === 1) {
    result += '\n```';
  }
  return result;
};

marked.use({ breaks: true });

window.renderMessage = function (text) {
  if (!text) return '';

  text = window.closeMarkdown(text);
  const processed = window.extractThoughtsSafely(text).processed;

  let html = DOMPurify.sanitize(marked.parse(processed));

  // Replace externally-sourced <img> tags with click-to-load placeholders.
  // Matches src="http://...", src="https://...", src="//...".
  // data: and embeded:// URIs are left alone.
  html = html.replace(
    /<img\s[^>]*?src\s*=\s*"((?:https?:)?\/\/[^"]*)"([^>]*?)(\/?\s*>)/gi,
    function (match, src, rest, closing) {
      var alt = (match.match(/alt\s*=\s*"([^"]*)"/i) || [])[1] || '';
      return '<span class="external-media-placeholder" data-ui="external-media-placeholder" data-src="' + src.replace(/"/g, '&quot;') + '" data-alt="' + alt.replace(/"/g, '&quot;') + '"><span class="external-media-label">External media</span><button class="btn sm" data-action="loadExternalMedia">Load</button></span>';
    }
  );

  const codeStash = [];
  let tokenPrefix = '\uE000';
  while (html.indexOf(tokenPrefix) !== -1) tokenPrefix += '\uE000';
  html = html.replace(/<(code|pre)\b[^>]*>[\s\S]*?<\/\1>/g, (m) => {
    codeStash.push(m);
    return tokenPrefix + (codeStash.length - 1) + '\uE001';
  });

  {
    let result = '';
    const tagStack = [];
    for (let pos = 0; pos < html.length; pos++) {
      const ch = html[pos];
      if (ch === '<') {
        const tagEnd = html.indexOf('>', pos);
        if (tagEnd === -1) {
          result += ch;
          continue;
        }
        const tag = html.slice(pos, tagEnd + 1);

        if (tag.startsWith('</')) {
          const tagName = tag.match(/<\/(\w+)/)?.[1];
          if (tagName) {
            for (let j = tagStack.length - 1; j >= 0; j--) {
              if (tagStack[j].name === tagName) {
                tagStack.splice(j);
                break;
              }
            }
          }
        } else if (
          !tag.endsWith('/>') &&
          !tag.match(/<(area|base|br|col|embed|hr|img|input|link|meta|param|source|track|wbr)\b/i)
        ) {
          const tagName = tag.match(/<(\w+)/)?.[1];
          if (tagName) {
            tagStack.push({ name: tagName, styled: /style\s*=/i.test(tag) });
          }
        }

        result += tag;
        pos = tagEnd;
      } else if (ch === '"' && !tagStack.some((t) => t.styled)) {
        let end = pos + 1;
        while (end < html.length && html[end] !== '"') {
          if (html[end] === '<') {
            const tagEnd = html.indexOf('>', end);
            if (tagEnd === -1) break;
            end = tagEnd;
          }
          end++;
        }
        if (end < html.length && html[end] === '"') {
          result += '<span class="accent-quote">"' + html.slice(pos + 1, end) + '"</span>';
          pos = end;
        } else {
          result += ch;
        }
      } else {
        result += ch;
      }
    }
    html = result;
  }
  for (let i = 0; i < codeStash.length; i++) {
    const stashed = codeStash[i];
    let replacement = stashed;
    if (stashed.startsWith('<pre')) {
      replacement = stashed.replace(
        '</pre>',
        `<button class="copy-btn key sm raised" data-ui="copy-btn" title="Copy code">${window.getSvgSprite('copy', 14)}</button></pre>`,
      );
    }
    html = html.split(tokenPrefix + i + '\uE001').join(replacement);
  }

  return html;
};

// A chat row's preview: the message render, flattened onto the single line the
// row has room for. Images and code blocks go; block boxes unwrap to their
// words so inline marks (bold, colour spans) survive the collapse.
var CHAT_PREVIEW_CHARS = 400;
var PREVIEW_DROP = 'img, input, pre, svg, video, audio, iframe, object, embed, figure, hr, [data-ui="external-media-placeholder"]';
var PREVIEW_UNWRAP =
  'a, p, div, li, ul, ol, blockquote, h1, h2, h3, h4, h5, h6, table, thead, tbody, tr, td, th, dl, dt, dd, figcaption, section';

window.renderChatPreview = function (text) {
  if (!text) return '';

  var tpl = document.createElement('template');
  tpl.innerHTML = window.renderMessage(text.slice(0, CHAT_PREVIEW_CHARS));
  var root = tpl.content;

  function unwrap(el) {
    el.replaceWith.apply(el, Array.prototype.slice.call(el.childNodes));
  }

  root.querySelectorAll(PREVIEW_DROP).forEach(function (el) {
    el.remove();
  });
  root.querySelectorAll('br').forEach(function (el) {
    el.replaceWith(' ');
  });
  root.querySelectorAll(PREVIEW_UNWRAP).forEach(unwrap);

  return tpl.innerHTML;
};

window.loadExternalMedia = function (el) {
  var placeholder = el.closest('[data-ui="external-media-placeholder"]');
  if (!placeholder) return;
  var img = document.createElement('img');
  img.src = placeholder.dataset.src;
  if (placeholder.dataset.alt) img.alt = placeholder.dataset.alt;
  img.loading = 'lazy';
  placeholder.replaceWith(img);
};

document.addEventListener('click', function (e) {
  const btn = e.target.closest('[data-ui="copy-btn"]');
  if (!btn) return;
  const pre = btn.closest('pre');
  const code = pre && pre.querySelector('code');
  if (!code) return;
  navigator.clipboard.writeText(code.textContent);
  btn.innerHTML = window.getSvgSprite('check', 14);
  btn.classList.add('copied');
  setTimeout(() => {
    btn.innerHTML = window.getSvgSprite('copy', 14);
    btn.classList.remove('copied');
  }, 2000);
});

window.renderMarkdownEl = function (el) {
  if (!el || el.classList.contains('processed')) return;
  el.innerHTML = window.renderMessage(el.textContent || '');
  el.classList.add('processed');
};

// Initial render for server-side markdown that ships unprocessed. The newest
// messages are rendered synchronously so the landing view is complete; older
// ones are processed in short chunks after paint.
document.addEventListener('DOMContentLoaded', function () {
  var els = Array.prototype.slice.call(
    document.querySelectorAll('[data-ui~="markdown-content"]:not(.processed)'),
  );
  var ml = document.getElementById('message-list');
  if (ml) ml.classList.add('ready');

  var INITIAL = 24;
  if (els.length <= INITIAL) {
    for (var i = 0; i < els.length; i++) window.renderMarkdownEl(els[i]);
    if (window.syncReasoningButtons) window.syncReasoningButtons(document);
    return;
  }

  window._markdownRendering = true;
  var split = els.length - INITIAL;
  for (var j = split; j < els.length; j++) window.renderMarkdownEl(els[j]);
  if (window.syncReasoningButtons) window.syncReasoningButtons(document);

  var queue = els.slice(0, split);
  function step() {
    var deadline = Date.now() + 8;
    while (queue.length && Date.now() < deadline) {
      window.renderMarkdownEl(queue.pop());
    }
    if (queue.length) {
      setTimeout(step, 0);
      return;
    }
    window._markdownRendering = false;
    if (window.syncReasoningButtons) window.syncReasoningButtons(document);
    if (window.pruneMessages) window.pruneMessages();
  }
  setTimeout(step, 0);
});
