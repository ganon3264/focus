var h = require('./helpers.js');
var assert = h.assert, assertEqual = h.assertEqual;
var fs = require('fs');
var path = require('path');

global.window = global;

function makeStepper(attrs, value, disabled) {
  var events = [];
  var input = {
    value: String(value),
    disabled: !!disabled,
    _attrs: attrs || {},
    getAttribute: function (k) { return k in this._attrs ? this._attrs[k] : null; },
    dispatchEvent: function (e) { events.push(e.type); },
  };
  var root = {
    querySelector: function (sel) { return sel === 'input' ? input : null; },
  };
  var btn = {
    disabled: false,
    closest: function (sel) { return sel === '[data-ui="stepper"]' ? root : null; },
  };
  return { btn: btn, input: input, events: events };
}

global.Event = function (type, opts) { this.type = type; this.bubbles = !!(opts && opts.bubbles); };

eval(fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'ui', 'stepper.js'), 'utf8'));

(function () {
  var s = makeStepper({ min: '0', max: '10', step: '1' }, 4);
  stepStepper(s.btn, 1);
  assertEqual(s.input.value, '5', 'increments by step');
  assertEqual(s.events.join(','), 'input,change', 'dispatches input then change');
})();

(function () {
  var s = makeStepper({ min: '0', max: '10', step: '1' }, 10);
  stepStepper(s.btn, 1);
  assertEqual(s.input.value, '10', 'clamps at max');
  s.input.value = '0';
  stepStepper(s.btn, -1);
  assertEqual(s.input.value, '0', 'clamps at min');
})();

(function () {
  var s = makeStepper({ min: '0', max: '100', step: '0.5' }, 2);
  stepStepper(s.btn, 1);
  assertEqual(s.input.value, '2.5', 'supports decimal steps');
})();

(function () {
  var s = makeStepper({ min: '0', max: '131072', step: '256' }, 0);
  stepStepper(s.btn, 1);
  assertEqual(s.input.value, '256', 'uses a coarser step when specified');
})();

(function () {
  var s = makeStepper({ min: '0', max: '10', step: '1' }, 5, true);
  stepStepper(s.btn, 1);
  assertEqual(s.input.value, '5', 'disabled input does not change');
  assertEqual(s.events.length, 0, 'disabled input dispatches no events');
})();

(function () {
  var s = makeStepper({ step: '1' }, '');
  stepStepper(s.btn, 1);
  assertEqual(s.input.value, '1', 'empty input starts from zero');
})();

h.printSummary();
