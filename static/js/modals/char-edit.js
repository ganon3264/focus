(function () {
  var greetingSectionId = 'edit-char-greeting-section';
  var modalId = 'modal-edit-character';
  var greeting = window.GreetingEditor ? window.GreetingEditor.mount(greetingSectionId, {
    modalId: modalId,
    onDirty: function (val) {
      if (window.ModalController && ModalController.setDirtySource) {
        ModalController.setDirtySource(modalId, 'greeting', val);
      }
    },
  }) : null;

  function openCharExtras(btn, ctx) {
    var cardFields = [
      ['-personality', 'charPersonality'],
      ['-scenario', 'charScenario'],
      ['-mes-example', 'charMesExample'],
    ];
    cardFields.forEach(function (pair) {
      var field = ctx.eid(pair[0]);
      if (field) field.value = btn.dataset[pair[1]] || '';
    });
    var modal = document.getElementById(ctx.modalId);
    var label = modal && modal.querySelector('[data-ui="char-block-count"]');
    if (label && btn.dataset.charBlocks !== undefined) {
      label.textContent = btn.dataset.charBlocks || '0';
    }
    var themeIdInput = document.getElementById('edit-char-theme-id');
    var themeLabel = document.getElementById('edit-char-theme-label');
    if (themeIdInput && themeLabel) {
      var tid = btn.dataset.charTheme || '';
      themeIdInput.value = tid;
      var theme = window.getTheme ? window.getTheme(tid) : null;
      themeLabel.textContent = theme ? theme.name : 'Inherit (global)';
      themeLabel.classList.toggle('text-muted', !theme);
    }
    if (greeting) greeting.load(btn.dataset.charGreetings || '');
  }

  createEditModalHandlers({
    idPrefix: 'edit-char',
    mediaSectionId: 'edit-char-media-section',
    mediaIdPrefix: 'char-modal-media',
    dataPrefix: 'char',
    stateKey: 'character_id',
    apiGet: function (id) {
      return api.characters(id);
    },
    apiImages: function (id) {
      return api.charImages(id);
    },
    apiImage: function (id, imgId) {
      return api.charImage(id, imgId);
    },
    apiAvatar: function (id) {
      return api.charAvatar(id);
    },
    modalId: modalId,
    cardEndpoint: '/partials/character-card/',
    gridId: 'char-modal-grid',
    sortFn: 'sortCharacters',
    openFn: 'openEditCharacterModal',
    uploadFn: 'uploadCharModalMedia',
    uploadFileFn: 'uploadCharModalMediaFile',
    deleteFn: 'deleteCharModalMedia',
    avatarFn: 'uploadCharacterAvatar',
    submitFn: 'submitEditCharacter',
    dropZoneSelector: '#edit-char-media-section',
    resource: 'characters',
    savedToast: 'Character saved',
    editedEvent: 'character-edited',
    cardPrefix: 'char',
    onOpen: openCharExtras,
  });
})();
