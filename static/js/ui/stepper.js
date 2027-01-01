(function () {
  window.stepStepper = function (btn, dir) {
    var stepper = btn.closest('[data-ui="stepper"]');
    var input = stepper ? stepper.querySelector('input') : null;
    if (!input || input.disabled || btn.disabled) return;
    var step = parseFloat(input.getAttribute('step') || '1');
    if (!isFinite(step) || step <= 0) step = 1;
    var minAttr = input.getAttribute('min');
    var maxAttr = input.getAttribute('max');
    var min = minAttr !== null && minAttr !== '' ? parseFloat(minAttr) : -Infinity;
    var max = maxAttr !== null && maxAttr !== '' ? parseFloat(maxAttr) : Infinity;
    var current = parseFloat(input.value);
    if (!isFinite(current)) current = min !== -Infinity ? min : 0;
    var next = current + dir * step;
    next = Math.min(max, Math.max(min, next));
    var decimals = (String(step).split('.')[1] || '').length;
    input.value = String(Number(next.toFixed(decimals)));
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  };
})();
