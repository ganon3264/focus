(function () {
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

  window.EntityMedia = {
    create: function (opts) {
      var workingImages = [];
      var removedIds = [];
      var pendingAvatar = null;
      var tmpCounter = 0;
      var component = {};

      function section() {
        return document.getElementById(opts.sectionId);
      }

      function currentId() {
        var el = document.getElementById(opts.idPrefix + '-id');
        return el ? el.value : '';
      }

      function notifyDirty(val) {
        if (typeof opts.onDirty === 'function') opts.onDirty(val);
      }

      function render() {
        var s = section();
        if (!s) return;
        var addBtn = s.querySelector('[data-ui="block-media-btn"]');
        if (!addBtn) return;
        Array.prototype.slice.call(s.querySelectorAll('[data-image-id]')).forEach(function (el) {
          el.remove();
        });
        workingImages.forEach(function (m) {
          var div = window.buildMediaThumbnail(
            { id: m.id, image_path: m.image_path, mime_type: m.mime_type },
            function () { component.remove(m.id); },
            opts.mediaIdPrefix
          );
          s.insertBefore(div, addBtn);
        });
        var ph = s.querySelector('[data-ui="block-media-placeholder"]');
        if (ph) ph.style.display = workingImages.length ? 'none' : 'block';
      }

      component.load = function (raw) {
        revokeObjectUrl(pendingAvatar && pendingAvatar.objectUrl);
        workingImages.forEach(function (m) {
          if (m._objectUrl) revokeObjectUrl(m._objectUrl);
        });
        pendingAvatar = null;
        removedIds = [];
        workingImages = [];
        var list = raw;
        if (typeof raw === 'string') {
          try {
            list = raw ? JSON.parse(raw) : [];
          } catch (e) {
            console.error(e);
            list = [];
          }
        }
        if (!Array.isArray(list)) list = [];
        workingImages = list.map(function (img) {
          return {
            id: img.id,
            image_path: img.image_path || '',
            mime_type: img.mime_type || '',
          };
        });
        render();
      };

      component.reset = function () {
        revokeObjectUrl(pendingAvatar && pendingAvatar.objectUrl);
        workingImages.forEach(function (m) {
          if (m._objectUrl) revokeObjectUrl(m._objectUrl);
        });
        workingImages = [];
        removedIds = [];
        pendingAvatar = null;
        render();
      };

      component.stageFile = function (file) {
        if (!currentId()) return;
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
        render();
        notifyDirty(true);
      };

      component.remove = function (imageId) {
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
        render();
        notifyDirty(true);
      };

      component.avatarInput = function (input) {
        if (!input || !input.files || !input.files[0]) return;
        if (!currentId()) return;
        window.openCropModal(input.files[0], function (blob) {
          revokeObjectUrl(pendingAvatar && pendingAvatar.objectUrl);
          var objectUrl = makeObjectUrl(blob);
          pendingAvatar = { blob: blob, objectUrl: objectUrl };
          var prev = document.getElementById(opts.idPrefix + '-image-preview');
          var ph = document.getElementById(opts.idPrefix + '-image-placeholder');
          if (prev) {
            prev.src = objectUrl;
            prev.style.display = 'block';
          }
          if (ph) ph.style.display = 'none';
          notifyDirty(true);
        });
        input.value = '';
      };

      component.save = function (id) {
        var chain = Promise.resolve();
        workingImages.forEach(function (m) {
          if (!m._file) return;
          chain = chain.then(function () {
            var fd = new FormData();
            fd.append('file', m._file);
            return window.hxFetch(opts.apiImages(id), { method: 'POST', body: fd }).then(function (r) {
              if (!r.ok) throw new Error('upload');
              return r.json();
            });
          });
        });
        if (pendingAvatar) {
          chain = chain.then(function () {
            var fd = new FormData();
            fd.append('file', pendingAvatar.blob, 'avatar.webp');
            return window.hxFetch(opts.apiAvatar(id), { method: 'POST', body: fd }).then(function (r) {
              if (!r.ok) throw new Error('avatar');
              return r.json();
            });
          });
        }
        chain = chain.then(function () {
          return Promise.all(
            removedIds.map(function (imgId) {
              return window.hxJson(opts.apiImage(id, imgId), 'DELETE');
            })
          );
        });
        return chain;
      };

      component.render = render;

      return component;
    },
  };
})();
