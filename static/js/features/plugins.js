(function () {
  window.actionRunPlugin = function (el) {
    var name = el.dataset.pluginName;
    if (!name) return;
    var msg = el.closest('[data-ui="message"]');
    var messageId = msg.dataset.messageId;
    var chatId = msg.dataset.chatId || StateManager.get('chat_id');
    if (!messageId || !chatId) return;

    el.classList.add('disabled', 'opacity-50');
    window.showInfoToast('Running ' + name + '…');

    return hxJson(api.pluginRun(name), 'POST', { chat_id: chatId, message_id: messageId })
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
        window.PluginEvents.toastLogs(data.logs);
        if (data.status === 'error') {
          window.showErrorToast(data.error || 'Plugin failed');
          return;
        }
        window.PluginEvents.playReturnedAudio(data);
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

  function renderDesc(s) {
    if (!s) return '';
    var esc = String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
    return esc.replace(/`([^`]+)`/g, function (_, code) {
      return '<code class="ext-param-code">' + code + '</code>';
    });
  }

  function parentData() {
    var root = document.getElementById('plugins-modal-data');
    if (!root || !window.Alpine) return null;
    try { return Alpine.$data(root); } catch (e) { return null; }
  }

  document.addEventListener('alpine:init', function () {
    Alpine.data('pluginConfigModal', function () {
      return {
        plugin: null,
        displayName: 'Plugin',
        config: {},
        testResult: null,
        testAudio: null,
        testing: false,

        get hasConfig() {
          return !!(this.plugin && this.plugin.config && this.plugin.config.length);
        },

        load: function (plugin, config) {
          this.cleanup();
          this.plugin = plugin;
          this.displayName = plugin.name;
          this.config = config || {};
          this.testResult = null;
          this.testing = false;
        },

        openEnum: function (field) {
          var self = this;
          window.openOptionPicker(
            field.enum.map(function (value) { return { value: value, label: value }; }),
            field.name,
            function (value) { self.config[field.name] = value; }
          );
        },

        renderDesc: renderDesc,

        joinList: function (list) {
          return list && list.length ? list.join(', ') : 'none';
        },

        writesBlocked: function () {
          var parent = parentData();
          return !!(this.plugin && this.plugin.tool && this.plugin.tool.writes && parent && parent.readOnly);
        },

        multimodalBlocked: function () {
          var parent = parentData();
          return !!(this.plugin && this.plugin.tool && this.plugin.tool.multimodal && parent && !parent.enableMultimodal);
        },

        testSummary: function () {
          var r = this.testResult;
          if (!r) return '';
          if (r.status === 'error') return r.error || 'Test failed';
          if (r.logs && r.logs.length) return r.logs[r.logs.length - 1].message;
          if (r.files && r.files.length) return 'Generated ' + r.files[0].name + ' (' + r.files[0].length + ' bytes)';
          return 'Test passed';
        },

        cleanup: function () {
          if (this.testAudio) {
            URL.revokeObjectURL(this.testAudio);
            this.testAudio = null;
          }
        },

        close: function () {
          this.cleanup();
          window.closeModal('modal-plugin-config', { discard: true });
        },

        save: function () {
          var self = this;
          if (!this.plugin) return;
          if (!this.hasConfig) {
            this.close();
            return;
          }
          var name = this.plugin.name;
          var cfg = Object.assign({}, this.config);
          hxJson(api.pluginConfig(name), 'PUT', cfg).then(function (r) {
            if (!r.ok) throw new Error('Save failed');
            var parent = parentData();
            if (parent && parent.configs) parent.configs[name] = cfg;
            self.close();
            window.showSuccessToast('Saved ' + name + ' config');
          }).catch(function (e) {
            window.showErrorToast(e.message || 'Save failed');
          });
        },

        test: function () {
          var self = this;
          if (!this.plugin || this.testing) return;
          var name = this.plugin.name;
          this.testing = true;
          this.testResult = null;
          this.cleanup();

          window.hxJson(api.pluginTest(name), 'POST', { config: Object.assign({}, this.config) })
            .then(function (r) {
              if (!r.ok) throw new Error('Test failed');
              return r.json();
            })
            .then(function (data) {
              self.testing = false;
              self.testResult = data;
              window.PluginEvents.toastLogs(data.logs);
              if (data.status === 'error') {
                window.showErrorToast(data.error || 'Test failed');
                return;
              }
              if (data.files && data.files.length) {
                var f = data.files[0];
                if (f.mime && f.mime.indexOf('audio/') === 0) {
                  self.testAudio = URL.createObjectURL(window.PluginEvents.base64ToBlob(f.data, f.mime));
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
              self.testing = false;
              window.showErrorToast(e.message || 'Test failed');
            });
        },
      };
    });

    Alpine.data('pluginsModal', function () {
      return {
        plugins: [],
        configs: {},
        states: {},
        openCategories: {},
        searchQuery: '',
        filterMode: 'all',
        filterOpen: false,
        filterOptions: [
          { value: 'all', label: 'All' },
          { value: 'tools', label: 'Tools' },
          { value: 'toolbar', label: 'Toolbar' },
          { value: 'triggers', label: 'Triggers' },
        ],
        sortMode: 'az',
        reloading: false,
        loaded: false,
        hasChat: false,
        openToolSettings: false,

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

        get filterLabel() {
          var found = this.filterOptions.find(function (o) { return o.value === this.filterMode; }, this);
          return found ? found.label : 'All';
        },

        get toolSettingsDisabledClass() {
          return this.hasChat ? '' : 'opacity-40 grayscale pointer-events-none';
        },

        get dependentSettingsDisabledClass() {
          return this.hasChat && this.enabled ? '' : 'opacity-40 grayscale pointer-events-none';
        },

        get toolSummary() {
          if (!this.hasChat) return 'no chat';
          if (!this.enabled) return 'off';
          var parts = [this.readOnly ? 'read-only' : 'read-write'];
          parts.push(this.maxIterations === 0 ? 'unlimited' : this.maxIterations + ' iterations');
          if (!this.providerSupportsTools) parts.push('unsupported');
          return parts.join(' · ');
        },

        get filteredPlugins() {
          var q = (this.searchQuery || '').toLowerCase();
          var mode = this.sortMode;
          var filter = this.filterMode;
          var filtered = this.plugins.filter(function (p) {
            if (filter === 'tools' && !p.tool) return false;
            var triggers = p.triggers || [];
            if (filter === 'toolbar' && triggers.indexOf('manual') === -1) return false;
            if (filter === 'triggers' && !triggers.some(function (t) { return t !== 'manual'; })) return false;
            if (!q) return true;
            var hay = [p.name, p.description, p.category, triggers.join(' '), (p.roles || []).join(' ')]
              .join(' ')
              .toLowerCase();
            return hay.indexOf(q) !== -1;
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

        toolBlocked: function (plugin) {
          return !!(plugin.tool && !this.enabled && this.isOn(plugin.name));
        },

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
            self.hasChat = false;
            self.enabled = false;
            self.readOnly = true;
            self.maxIterations = 25;
            self.states = {};
            self._expose();
            return Promise.resolve();
          }
          return hxFetch(api.chat(chatId))
            .then(function (r) { return r.json(); })
            .then(function (chat) {
              self.hasChat = true;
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
          if (!this.hasChat) return;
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

        openPlugin: function (name) {
          if (window.openPluginConfig) window.openPluginConfig(name);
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
          if (!this.hasChat) return;
          this.enabled = !this.enabled;
          this._save();
        },

        toggleReadOnly: function () {
          if (!this.hasChat || !this.enabled) return;
          this.readOnly = !this.readOnly;
          this._save();
        },

        normalizeIterations: function () {
          var v = parseInt(this.maxIterations, 10);
          if (!isFinite(v)) v = 25;
          this.maxIterations = Math.max(0, Math.min(100, v));
        },

        saveMaxIterations: function () {
          if (!this.hasChat || !this.enabled) return;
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

  window.openPluginConfig = function (name) {
    var parent = parentData();
    if (!parent) return;
    var plugin = parent.plugins.find(function (p) { return p.name === name; });
    if (!plugin) return;
    var el = document.getElementById('modal-plugin-config');
    if (!el || !window.Alpine) return;
    try {
      var data = Alpine.$data(el);
      data.load(plugin, Object.assign({}, parent.configs[name] || {}));
    } catch (e) {
      return;
    }
    window.openModal('modal-plugin-config');
  };

  window.sortPlugins = function (mode) {
    var root = document.getElementById('plugins-modal-data');
    if (root) Alpine.$data(root).sortMode = mode;
  };

  if (window.ModalController) {
    ModalController.onClose('modal-plugin-config', function () {
      var el = document.getElementById('modal-plugin-config');
      if (!el || !window.Alpine) return;
      try { Alpine.$data(el).cleanup(); } catch (e) {}
    });
  }
})();
