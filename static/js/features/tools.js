(function () {
  document.addEventListener('alpine:init', function () {
    Alpine.data('toolsModal', function () {
      return {
        enabled: false,
        readOnly: true,
        maxIterations: 25,
        enableMultimodal: StateManager.get('multimodal_enabled') !== false,
        providerType: StateManager.get('provider_type') || 'openai_compat',
        reloading: false,

        tools: [],
        toolStates: {},
        searchQuery: '',
        sortMode: 'az',
        openCategories: {},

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

        isToolOn: function (tool) {
          return this.toolStates[tool.name] === true;
        },

        writesBlocked: function (tool) {
          return tool.writes && this.readOnly && this.isToolOn(tool);
        },

        multimodalBlocked: function (tool) {
          return tool.multimodal && !this.enableMultimodal && this.isToolOn(tool);
        },

        isBlocked: function (tool) {
          return this.writesBlocked(tool) || this.multimodalBlocked(tool);
        },

        get enabledCount() {
          var states = this.toolStates || {};
          return Object.keys(states).filter(function (k) { return states[k] === true; }).length;
        },

        get filteredTools() {
          var q = (this.searchQuery || '').toLowerCase();
          var mode = this.sortMode;
          var filtered = this.tools.filter(function (t) {
            if (!q) return true;
            return t.name.toLowerCase().indexOf(q) !== -1
              || t.description.toLowerCase().indexOf(q) !== -1;
          });
          filtered.sort(function (a, b) {
            if (mode === 'az') return a.name.localeCompare(b.name);
            if (mode === 'za') return b.name.localeCompare(a.name);
            var catCmp = a.category.localeCompare(b.category);
            if (catCmp !== 0) return catCmp;
            return mode === 'oldest' ? b.name.localeCompare(a.name) : a.name.localeCompare(b.name);
          });
          var groups = {};
          filtered.forEach(function (t) {
            if (!groups[t.category]) groups[t.category] = [];
            groups[t.category].push(t);
          });
          return groups;
        },

        init: function () {
          var root = document.getElementById('tools-modal-data');
          if (root && root.getAttribute('data-sort-mode')) {
            this.sortMode = root.getAttribute('data-sort-mode');
          }
          var self = this;
          window.reloadToolsState = function () {
            return Promise.all([self._loadTools(), self._loadChatState()]).catch(function () {
              self._expose();
            });
          };
          window.reloadToolsState();
        },

        _loadTools: function () {
          var self = this;
          return hxFetch(api.tools)
            .then(function (r) { return r.json(); })
            .then(function (data) {
              self.tools = data;
              self._seedCategories();
            });
        },

        _seedCategories: function () {
          var self = this;
          self.tools.forEach(function (t) {
            if (self.openCategories[t.category] === undefined) self.openCategories[t.category] = true;
          });
        },

        _loadChatState: function () {
          var self = this;
          var chatId = StateManager.get('chat_id');
          if (!chatId) {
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
              self.toolStates = chat.tool_states || {};
              self._expose();
            })
            .catch(function () {});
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

        toggleTool: function (name) {
          var newState = this.toolStates[name] === true ? false : true;
          this.toolStates[name] = newState;
          var chatId = StateManager.get('chat_id');
          if (chatId) {
            hxJson(api.chatToolStates(chatId), 'PUT', { [name]: newState });
          }
        },

        toggleCategory: function (category) {
          this.openCategories[category] = !this.openCategories[category];
        },

        reloadTools: function () {
          var self = this;
          var loadingTimer = setTimeout(function () { self.reloading = true; }, 200);
          return hxJson(api.toolsReload, 'POST')
            .then(function () { return self._loadTools(); })
            .catch(function () {})
            .finally(function () {
              clearTimeout(loadingTimer);
              self.reloading = false;
            });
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

  window.sortTools = function (mode) {
    var root = document.getElementById('tools-modal-data');
    if (root) Alpine.$data(root).sortMode = mode;
  };
})();
