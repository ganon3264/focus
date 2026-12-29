(function () {
  function toastLogs(logs) {
    (logs || []).forEach(function (log) {
      var msg = log.message || '';
      if (log.level === 'error') {
        if (window.showErrorToast) window.showErrorToast(msg);
      } else if (log.level === 'success') {
        if (window.showSuccessToast) window.showSuccessToast(msg);
      } else if (window.showInfoToast) {
        window.showInfoToast(msg);
      }
    });
  }

  function base64ToBlob(b64, mime) {
    var bin = atob(b64);
    var bytes = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Blob([bytes], { type: mime });
  }

  function playAudioFile(file) {
    if (!file || !file.data || !file.mime || file.mime.indexOf('audio/') !== 0) return;
    try {
      var url = URL.createObjectURL(base64ToBlob(file.data, file.mime));
      var audio = new Audio(url);
      audio.onended = function () { URL.revokeObjectURL(url); };
      audio.play().catch(function () {});
    } catch (e) {}
  }

  function playReturnedAudio(data) {
    ((data && data.files) || []).forEach(playAudioFile);
  }

  window.PluginEvents = {
    toastLogs: toastLogs,
    base64ToBlob: base64ToBlob,
    playReturnedAudio: playReturnedAudio,
  };
})();
