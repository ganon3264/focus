var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual;
var fs = require('fs');
var path = require('path');

global.window = global;
global.document = h.createMockDocument();

var toasts = [];
window.showErrorToast = function (message) { toasts.push({ type: 'error', message: message }); };
window.showSuccessToast = function (message) { toasts.push({ type: 'success', message: message }); };
window.showInfoToast = function (message) { toasts.push({ type: 'info', message: message }); };

var blobs = [];
global.Blob = function (parts, opts) {
  this.parts = parts;
  this.type = opts && opts.type;
  blobs.push(this);
};

var played = [];
var revoked = [];
global.URL = {
  createObjectURL: function (blob) { return 'blob:' + blob.type; },
  revokeObjectURL: function (url) { revoked.push(url); },
};
global.Audio = function (url) {
  this.src = url;
  this.played = false;
  played.push(this);
};
global.Audio.prototype.play = function () {
  this.played = true;
  return Promise.resolve();
};

function load(rel) {
  eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', rel), 'utf8'));
}

load('ui/plugin-events.js');
load('messages/stream-events.js');

(function () {
  toasts.length = 0;
  window.PluginEvents.toastLogs([
    { level: 'error', message: 'err' },
    { level: 'success', message: 'ok' },
    { level: 'warning', message: 'warn' },
    { level: 'info', message: 'info' },
  ]);
  assertEqual(toasts.map(function (t) { return t.type; }).join(','), 'error,success,info,info',
    'plugin logs dispatch by level');
  assertEqual(toasts.map(function (t) { return t.message; }).join(','), 'err,ok,warn,info',
    'plugin log messages reach their toasts');
})();

(function () {
  played.length = 0;
  blobs.length = 0;
  var audio = { name: 'sfx.wav', data: 'UklGRg==', mime: 'audio/wav' };
  var image = { name: 'shot.png', data: 'iVBORw==', mime: 'image/png' };
  window.PluginEvents.playReturnedAudio({ files: [image, audio] });
  assertEqual(played.length, 1, 'only audio files play');
  assertEqual(played[0].src, 'blob:audio/wav', 'the audio blob becomes the source');
  assert(played[0].played, 'playback starts');
  assertEqual(blobs.length, 1, 'only one blob is built');
  assertEqual(blobs[0].type, 'audio/wav', 'the blob keeps the mime');
  assertEqual(blobs[0].parts[0][0], 82, 'base64 bytes are decoded');
  played[0].onended();
  assertEqual(revoked[0], 'blob:audio/wav', 'the object URL is released when playback ends');
})();

(function () {
  toasts.length = 0;
  played.length = 0;
  window.dispatchStreamEvent({}, {
    type: 'plugin',
    logs: [{ level: 'warning', message: 'stream warn' }],
    files: [{ name: 'sfx.wav', data: 'UklGRg==', mime: 'audio/wav' }],
    status: 'error',
    error: 'plugin broke',
  });
  assertEqual(toasts.map(function (t) { return t.type; }).join(','), 'info,error',
    'stream plugin logs and errors reach toasts');
  assertEqual(toasts[0].message, 'stream warn', 'the stream log message reaches its toast');
  assertEqual(toasts[1].message, 'plugin broke', 'the stream error message reaches its toast');
  assertEqual(played.length, 1, 'stream plugin audio plays');
})();

(function () {
  toasts.length = 0;
  played.length = 0;
  global.api = {
    pluginRun: function (name) { return '/api/plugins/' + encodeURIComponent(name) + '/run'; },
  };
  global.StateManager = { get: function () { return null; } };
  var request = null;
  global.hxJson = function (url, method, body) {
    request = { url: url, method: method, body: body };
    return Promise.resolve({
      ok: true,
      json: function () {
        return Promise.resolve({
          status: 'done',
          logs: [{ level: 'success', message: 'ran' }],
          files: [{ name: 'sfx.wav', data: 'UklGRg==', mime: 'audio/wav' }],
        });
      },
    });
  };
  load('features/plugins.js');
  var el = {
    dataset: { pluginName: 'tts' },
    classList: { add: function () {}, remove: function () {} },
    closest: function () {
      return { dataset: { messageId: 'm1', chatId: 'c1' } };
    },
  };
  var done = window.actionRunPlugin(el);
  toasts.length = 0;
  done.then(function () {
    assertEqual(request.url, '/api/plugins/tts/run', 'manual run posts to the plugin run path');
    assertEqual(request.method, 'POST', 'manual run uses POST');
    assertEqual(request.body.chat_id, 'c1', 'manual run carries the chat id');
    assertEqual(request.body.message_id, 'm1', 'manual run carries the message id');
    assertEqual(toasts.map(function (t) { return t.type; }).join(','), 'success',
      'manual run logs reach toasts');
    assertEqual(toasts[0].message, 'ran', 'manual run log message reaches its toast');
    assertEqual(played.length, 1, 'manual run plugin audio plays');
    h.printSummary();
  });
})();
