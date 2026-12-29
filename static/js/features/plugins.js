(function () {
  function toastLogs(logs) {
    (logs || []).forEach(function (log) {
      var msg = log.level === 'error' ? 'showErrorToast'
        : log.level === 'success' ? 'showSuccessToast'
        : log.level === 'warning' ? 'showToast'
        : 'showInfoToast';
      if (window[msg]) window[msg](log.message || '');
    });
  }

  function _playAudio(base64, mime) {
    var bin = atob(base64);
    var bytes = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    var url = URL.createObjectURL(new Blob([bytes], { type: mime }));
    var a = new Audio(url);
    a.onended = function () { URL.revokeObjectURL(url); };
    a.play().catch(function () {});
  }

  function playReturnedAudio(data) {
    var f = (data.files || []).find(function (x) {
      return x.mime && x.mime.indexOf('audio/') === 0;
    });
    if (f) _playAudio(f.data, f.mime);
  }

  window.actionRunPlugin = function (el) {
    var name = el.dataset.pluginName;
    if (!name) return;
    var msg = el.closest('[data-ui="message"]');
    var messageId = msg.dataset.messageId;
    var chatId = msg.dataset.chatId || StateManager.get('chat_id');
    if (!messageId || !chatId) return;

    el.classList.add('disabled', 'opacity-50');
    window.showInfoToast('Running ' + name + '…');

    hxJson(api.pluginRun(name), 'POST', { chat_id: chatId, message_id: messageId })
      .then(function (r) {
        if (!r.ok) {
          return r.json().then(function (d) {
            throw new Error(d.detail || d.error || 'Plugin failed');
          }).catch(function (e) {
            if (e instanceof SyntaxError) throw new Error('Plugin failed (' + r.status + ')');
            throw e;
          });
        }
        return r.json();
      })
      .then(function (data) {
        toastLogs(data.logs);
        if (data.status === 'error') {
          window.showErrorToast(data.error || 'Plugin failed');
          return;
        }
        playReturnedAudio(data);
        if (data.output && !(data.logs && data.logs.length)) {
          window.showInfoToast(String(data.output).slice(0, 200));
        }
        if (data.swipe_created || data.attachments_added > 0) {
          window.refreshSingleMessage(chatId, messageId);
        }
      })
      .catch(function (e) {
        window.showErrorToast(e.message || 'Plugin failed');
      })
      .finally(function () {
        el.classList.remove('disabled', 'opacity-50');
      });
  };

  document.addEventListener('alpine:init', function () {
    Alpine.data('pluginsModal', function () {
      return {
        plugins: [],
        configs: {},
        states: {},
        openCategories: {},
        openConfigs: {},
        searchQuery: '',
        sortMode: 'az',
        reloading: false,
        testingConfig: null,
        testResult: {},
        testAudio: {},
        loaded: false,

        enabled: false,
        readOnly: true,
        maxIterations: 25,
        enableMultimodal: StateManager.get('multimodal_enabled') !== false,
        providerType: StateManager.get('provider_type') || 'openai_compat',

        get overallCount() { return this.plugins.length; },

        get enabledCount() {
          var states = this.states || {};
          return Object.keys(states).filter(function (k) { return states[k] === true; }).length;
        },

        get providerSupportsTools() {
          return this.providerType !== 'no_provider';
        },

        get settingsDisabledClass() {
          return this.enabled ? '' : 'opacity-40 grayscale pointer-events-none';
        },

        get toolsDisabledClass() {
          return this.enabled && this.providerSupportsTools
            ? ''
            : 'opacity-40 grayscale pointer-events-none';
        },

        get filteredPlugins() {
          var q = (this.searchQuery || '').toLowerCase();
          var mode = this.sortMode;
          var filtered = this.plugins.filter(function (p) {
            if (!q) return true;
            return (p.name || '').toLowerCase().indexOf(q) !== -1
              || (p.description || '').toLowerCase().indexOf(q) !== -1;
          });
          filtered.sort(function (a, b) {
            if (mode === 'az') return a.name.localeCompare(b.name);
            if (mode === 'za') return b.name.localeCompare(a.name);
            var catCmp = (a.category || '').localeCompare(b.category || '');
            if (catCmp !== 0) return catCmp;
            return mode === 'oldest' ? b.name.localeCompare(a.name) : a.name.localeCompare(b.name);
          });
          return filtered;
        },

        get grouped() {
          var groups = {};
          this.filteredPlugins.forEach(function (p) {
            var cat = p.category || 'general';
            if (!groups[cat]) groups[cat] = [];
            groups[cat].push(p);
          });
          return groups;
        },

        isOn: function (name) { return this.states[name] === true; },

        writesBlocked: function (plugin) {
          return !!(plugin.tool && plugin.tool.writes && this.readOnly && this.isOn(plugin.name));
        },

        multimodalBlocked: function (plugin) {
          return !!(plugin.tool && plugin.tool.multimodal && !this.enableMultimodal && this.isOn(plugin.name));
        },

        isBlocked: function (plugin) {
          return this.writesBlocked(plugin) || this.multimodalBlocked(plugin);
        },

        init: function () {
          var root = document.getElementById('plugins-modal-data');
          if (root && root.getAttribute('data-sort-mode')) {
            this.sortMode = root.getAttribute('data-sort-mode');
          }
          var self = this;
          window.reloadPluginsState = function () {
            return Promise.all([self._loadPlugins(), self._loadChatState()]).then(function () {
              self.loaded = true;
            });
          };
          window.reloadPluginsState();
        },

        _loadPlugins: function () {
          var self = this;
          return hxFetch(api.plugins)
            .then(function (r) { return r.json(); })
            .then(function (data) {
              self.plugins = data || [];
              self._seedConfigs();
              return self._loadConfigs();
            });
        },

        _seedConfigs: function () {
          var self = this;
          this.plugins.forEach(function (p) {
            var defaults = {};
            (p.config || []).forEach(function (f) { defaults[f.name] = f.default; });
            self.configs[p.name] = Object.assign({}, defaults, self.configs[p.name] || {});
            if (self.openConfigs[p.name] === undefined) self.openConfigs[p.name] = false;
            var cat = p.category || 'general';
            if (self.openCategories[cat] === undefined) self.openCategories[cat] = true;
          });
        },

        _loadConfigs: function () {
          var self = this;
          return hxFetch(api.pluginsConfig)
            .then(function (r) { return r.json(); })
            .then(function (cfg) {
              self.plugins.forEach(function (p) {
                self.configs[p.name] = Object.assign({}, self.configs[p.name] || {}, cfg[p.name] || {});
              });
            })
            .catch(function () {});
        },

        _loadChatState: function () {
          var self = this;
          var chatId = StateManager.get('chat_id');
          if (!chatId) {
            self.states = {};
            self._expose();
            return Promise.resolve();
          }
          return hxFetch(api.chat(chatId))
            .then(function (r) { return r.json(); })
            .then(function (chat) {
              self.enabled = chat.tool_calls_enabled === 1 || chat.tool_calls_enabled === true;
              self.readOnly = chat.tool_read_only !== 0 && chat.tool_read_only !== false;
              if (chat.max_tool_iterations != null) self.maxIterations = chat.max_tool_iterations;
              self.normalizeIterations();
              self.states = chat.plugin_states || {};
              self._expose();
            })
            .catch(function () {});
        },

        togglePlugin: function (name) {
          var self = this;
          var next = this.states[name] !== true;
          this.states[name] = next;
          var chatId = StateManager.get('chat_id');
          if (!chatId) return;
          var body = {};
          body[name] = next;
          hxJson(api.chatPlugins(chatId), 'PUT', { states: body }).then(function (r) {
            if (!r.ok) throw new Error('Failed to update plugin state');
            if (window.Refresh) Refresh.changed('plugins');
            else if (window.refreshChatMessages) window.refreshChatMessages(chatId);
            if (window.showSuccessToast) window.showSuccessToast((next ? 'Enabled ' : 'Disabled ') + name);
          }).catch(function (e) {
            self.states[name] = !next;
            if (window.showErrorToast) window.showErrorToast(e.message || 'Failed to update plugin state');
          });
        },

        toggleCategory: function (category) {
          this.openCategories[category] = !this.openCategories[category];
        },

        toggleConfig: function (name) {
          this.openConfigs[name] = !this.openConfigs[name];
        },

        openEnum: function (pluginName, field) {
          var self = this;
          window.openOptionPicker(
            field.enum.map(function (value) { return { value: value, label: value }; }),
            field.name,
            function (value) { self.configs[pluginName][field.name] = value; }
          );
        },

        saveConfig: function (name) {
          var self = this;
          hxJson(api.pluginConfig(name), 'PUT', this.configs[name] || {}).then(function (r) {
            if (!r.ok) throw new Error('Save failed');
            window.showSuccessToast('Saved ' + name + ' config');
          }).catch(function (e) {
            window.showErrorToast(e.message);
          });
        },

        base64ToBlob: function (b64, mime) {
          var bin = atob(b64);
          var bytes = new Uint8Array(bin.length);
          for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
          return new Blob([bytes], { type: mime });
        },

        renderDesc: function (s) {
          if (!s) return '';
          var esc = String(s)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
          return esc.replace(/`([^`]+)`/g, function (_, code) {
            return '<code class="ext-param-code">' + code + '</code>';
          });
        },

        testSummary: function (name) {
          var r = this.testResult[name];
          if (!r) return '';
          if (r.status === 'error') return r.error || 'Test failed';
          if (r.logs && r.logs.length) return r.logs[r.logs.length - 1].message;
          if (r.files && r.files.length) return 'Generated ' + r.files[0].name + ' (' + r.files[0].length + ' bytes)';
          return 'Test passed';
        },

        testConfig: function (name) {
          var self = this;
          this.testingConfig = name;

          if (this.testAudio[name]) {
            URL.revokeObjectURL(this.testAudio[name]);
            this.testAudio[name] = null;
          }

          window.hxJson(api.pluginTest(name), 'POST', { config: this.configs[name] || {} })
            .then(function (r) {
              if (!r.ok) throw new Error('Test failed');
              return r.json();
            })
            .then(function (data) {
              self.testingConfig = null;
              self.testResult[name] = data;

              toastLogs(data.logs);

              if (data.status === 'error') {
                window.showErrorToast(data.error || 'Test failed');
                return;
              }
              if (data.files && data.files.length) {
                var f = data.files[0];
                if (f.mime && f.mime.indexOf('audio/') === 0) {
                  self.testAudio[name] = URL.createObjectURL(self.base64ToBlob(f.data, f.mime));
                } else {
                  window.showInfoToast('Test produced ' + f.name + ' (' + f.length + ' bytes)');
                }
              } else if (data.output) {
                window.showInfoToast('OK: ' + String(data.output).slice(0, 200));
              } else {
                window.showSuccessToast('Test passed');
              }
            })
            .catch(function (e) {
              self.testingConfig = null;
              window.showErrorToast(e.message || 'Test failed');
            });
        },

        reload: function () {
          var self = this;
          var timer = setTimeout(function () { self.reloading = true; }, 200);
          return hxJson(api.pluginsReload, 'POST')
            .then(function () { return window.reloadPluginsState(); })
            .then(function () {
              if (window.Refresh) return Refresh.changed('plugins');
            })
            .catch(function () {})
            .finally(function () {
              clearTimeout(timer);
              self.reloading = false;
            });
        },

        toggleEnabled: function () {
          this.enabled = !this.enabled;
          this._save();
        },

        toggleReadOnly: function () {
          this.readOnly = !this.readOnly;
          this._save();
        },

        normalizeIterations: function () {
          var v = parseInt(this.maxIterations, 10);
          if (!isFinite(v)) v = 25;
          this.maxIterations = Math.max(0, Math.min(100, v));
        },

        saveMaxIterations: function () {
          this.normalizeIterations();
          this._save();
        },

        _save: function () {
          var chatId = StateManager.get('chat_id');
          if (chatId) {
            hxJson(api.chat(chatId), 'PATCH', {
              tool_calls_enabled: this.enabled,
              tool_read_only: this.readOnly,
              max_tool_iterations: this.maxIterations,
            });
          }
          this._expose();
        },

        _expose: function () {
          window._toolConfig = { enabled: this.enabled, read_only: this.readOnly };
        },
      };
    });
  });

  window.sortPlugins = function (mode) {
    var root = document.getElementById('plugins-modal-data');
    if (root) Alpine.$data(root).sortMode = mode;
  };
})();
