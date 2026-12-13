(function () {
  // One palette resolver for the pre-paint script in <head> and the theme
  // manager, so what loads and what a slot switch paints can never drift.
  // It also declares the palette's tone: variables.css reads it to pick the
  // physics a plate needs, because a dark plate can be lit from above and a
  // light one cannot.
  var LIGHT_ABOVE = 140;

  function parseColor(value) {
    if (typeof value !== 'string') return null;
    var s = value.trim();
    var m = /^#([a-f\d]{3}|[a-f\d]{6})$/i.exec(s);
    if (m) {
      var hex = m[1].length === 3 ? m[1].replace(/./g, '$&$&') : m[1];
      return {
        r: parseInt(hex.slice(0, 2), 16),
        g: parseInt(hex.slice(2, 4), 16),
        b: parseInt(hex.slice(4, 6), 16),
      };
    }
    m = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(s);
    return m ? { r: +m[1], g: +m[2], b: +m[3] } : null;
  }

  function brightness(rgb) {
    return 0.299 * rgb.r + 0.587 * rgb.g + 0.114 * rgb.b;
  }

  function toHex(rgb) {
    return (
      '#' +
      [rgb.r, rgb.g, rgb.b]
        .map(function (c) {
          return Math.round(Math.min(255, Math.max(0, c)))
            .toString(16)
            .padStart(2, '0');
        })
        .join('')
    );
  }

  function lighten(rgb, percent) {
    var f = percent / 100;
    return toHex({
      r: rgb.r + (255 - rgb.r) * f,
      g: rgb.g + (255 - rgb.g) * f,
      b: rgb.b + (255 - rgb.b) * f,
    });
  }

  // The accent's own ink and washes. `--text-on-accent` is the one that has to
  // flip: a bright accent needs a dark glyph or the label disappears.
  function accentDerivatives(value) {
    var rgb = parseColor(value);
    if (!rgb) return {};
    return {
      '--accent-hover': lighten(rgb, 15),
      '--accent-dim': 'rgba(' + rgb.r + ',' + rgb.g + ',' + rgb.b + ',0.15)',
      '--accent-faint': 'rgba(' + rgb.r + ',' + rgb.g + ',' + rgb.b + ',0.05)',
      '--text-on-accent': brightness(rgb) > 145 ? '#16181c' : '#ffffff',
    };
  }

  function resolve(colors) {
    var palette = {};
    var key;
    for (key in colors || {}) palette[key] = colors[key];
    if (palette['--accent']) {
      var derivatives = accentDerivatives(palette['--accent']);
      for (key in derivatives) palette[key] = derivatives[key];
    }
    return palette;
  }

  function tone(colors) {
    var c = parseColor(colors && colors['--bg']) || parseColor(colors && colors['--surface']);
    if (!c) return null;
    return brightness(c) > LIGHT_ABOVE ? 'light' : 'dark';
  }

  function apply(colors) {
    var palette = resolve(colors);
    var root = document.documentElement;
    for (var key in palette) root.style.setProperty(key, palette[key]);
    var t = tone(palette);
    if (t) root.dataset.tone = t;
    return palette;
  }

  // A live colour edit paints one variable at a time, so the tone has to be
  // re-read from whatever is on :root now rather than from the saved palette.
  function refreshTone() {
    var live = getComputedStyle(document.documentElement).getPropertyValue('--bg');
    var t = tone({ '--bg': live });
    if (t) document.documentElement.dataset.tone = t;
  }

  window.ThemePalette = {
    parseColor: parseColor,
    brightness: brightness,
    tone: tone,
    resolve: resolve,
    apply: apply,
    refreshTone: refreshTone,
  };
})();
