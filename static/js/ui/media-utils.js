(function () {
  function isExternalSrc(src) {
    return typeof src === 'string' && /^(blob:|data:|https?:)/.test(src);
  }

  // The client twin of `asset_url` in focus/core/media.py: stored asset paths
  // are filesystem paths, everything under ASSETS_DIR is served at /assets.
  // Server-rendered attributes and API payloads carry the URL already; this
  // only rescues raw paths (staged blobs pass straight through).
  window.assetUrl = function (stored) {
    if (!stored) return '';
    var s = String(stored).replace(/\\/g, '/');
    if (isExternalSrc(s) || s.indexOf('/assets/') === 0) return s;
    var m = s.match(/(?:^|\/)assets\/(.*)$/);
    return '/assets/' + (m ? m[1] : s.replace(/^\/+/, ''));
  };

  window.createMediaThumbnail = function (opts) {
    var div = document.createElement('div');
    div.className = 'media-thumb well relative';
    var size = opts.size || 48;
    div.style.setProperty('--thumb-size', size + 'px');
    if (opts.id) div.id = opts.id;

    var isAudio = opts.mimeType && opts.mimeType.startsWith('audio/');

    if (isAudio) {
      var audio = document.createElement('div');
      audio.className = 'media-thumb-audio';
      audio.title = 'Audio Attachment';
      audio.innerHTML = window.getSvgSprite('music', opts.iconSize || 24);
      div.appendChild(audio);
    } else {
      var imgSrc = opts.src ? (opts.url || window.assetUrl(opts.src)) : '';
      var alt = opts.alt || opts.name || 'Attachment';
      var img = document.createElement('img');
      img.setAttribute('src', imgSrc);
      img.src = imgSrc;
      img.setAttribute('alt', alt);
      img.alt = alt;
      img.setAttribute('loading', 'lazy');
      img.loading = 'lazy';
      img.className = 'media-thumb-img' + (opts.onClick ? ' cursor-pointer' : '');
      if (opts.onClick) img.addEventListener('click', opts.onClick);
      div.appendChild(img);
    }

    if (opts.onDelete) {
      var btn = document.createElement('button');
      btn.className = 'key sm danger scrim media-thumb-close z-10';
      btn.type = 'button';
      btn.title = 'Remove';
      btn.setAttribute('aria-label', 'Remove attachment');
      btn.innerHTML = window.getSvgSprite('close', 12);
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        opts.onDelete(e);
      });
      div.appendChild(btn);
    }

    if (opts.showName && opts.name) {
      var nameEl = document.createElement('span');
      nameEl.className = 'max-w-[100px] truncate text-xs ml-1';
      nameEl.title = opts.name;
      nameEl.textContent = opts.name;
      div.appendChild(nameEl);
    }

    return div;
  };

  window.buildMediaThumbnail = function (img, onDelete, idPrefix) {
    var el = window.createMediaThumbnail({
      src: img.image_path || '',
      mimeType: img.mime_type,
      size: 48,
      id: idPrefix ? idPrefix + '-' + img.id : undefined,
      url: img.url,
      onClick: function () { openLightbox(img.url || window.assetUrl(img.image_path)); },
      onDelete: function (e) {
        e.preventDefault();
        e.stopPropagation();
        onDelete(e.target);
      },
    });
    el.dataset.imageId = img.id;
    return el;
  };

  window.setupDropZone = function (el, onDrop) {
    var container = typeof el === 'string' ? document.querySelector(el) : el;
    if (!container || container.dataset.dropReady) return;
    container.dataset.dropReady = 'true';
    container.addEventListener('dragover', function (e) {
      e.preventDefault();
      e.stopPropagation();
      container.classList.add('drag-over');
    });
    container.addEventListener('dragleave', function (e) {
      e.preventDefault();
      e.stopPropagation();
      container.classList.remove('drag-over');
    });
    container.addEventListener('drop', function (e) {
      e.preventDefault();
      e.stopPropagation();
      container.classList.remove('drag-over');
      if (e.dataTransfer.files && e.dataTransfer.files.length)
        onDrop(Array.from(e.dataTransfer.files));
    });
  };
})();
