// Single owner of the chat's scroll position: whether the reader is pinned to
// the bottom, and how the view follows a growing reply.
//
// Pinned-ness is one measurement of the scroller — the distance from the bottom
// — and pinning is its inverse, so the steady state is always "pinned" and the
// only slack is subpixel jitter in the three scroll metrics. Growth is the only
// signal: a token rendered, a reasoning block unfolded, a tool card opened, an
// image decoded, pruned rows re-inflated. All of them resize the list, so all of
// them land in onGrowth and no stream handler has to remember to scroll.
(function () {
  var SLACK = 1; // subpixel jitter in scrollHeight/scrollTop/clientHeight

  var scroller = null;
  var observedList = null;
  var observedScroller = null;
  var observer = null;
  var pinned = true;
  var landed = false; // the first layout pass owns the landing scroll
  var baseHeadroom = null;
  var messageGap = 0;
  var composerBar = null;
  var composerBase = 0;

  function distance() {
    if (!scroller) return 0;
    return scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
  }

  function measure() {
    pinned = distance() <= SLACK;
  }

  function readMetrics(list) {
    if (!window.getComputedStyle) return;
    var style = getComputedStyle(list);
    var headroom = parseFloat(style.paddingBottom);
    var gap = parseFloat(style.rowGap);
    baseHeadroom = isFinite(headroom) ? headroom : 0;
    messageGap = isFinite(gap) ? gap : 0;
  }

  function readComposerBase() {
    composerBar = document.querySelector('.input-bar');
    var composer = document.getElementById('standard-input-container');
    if (!composerBar || !composer || !window.getComputedStyle) {
      composerBar = null;
      composerBase = 0;
      return;
    }
    var barStyle = getComputedStyle(composerBar);
    var composerStyle = getComputedStyle(composer);
    var clearance = parseFloat(barStyle.paddingBottom) || 0;
    var minHeight = parseFloat(composerStyle.minHeight) || 0;
    composerBase = clearance + minHeight;
  }

  function syncHeadroom() {
    if (!scroller || !observedList || baseHeadroom == null) return;
    var growth = 0;
    if (composerBar) {
      var rect = composerBar.getBoundingClientRect ? composerBar.getBoundingClientRect() : null;
      var height = rect ? rect.height : composerBar.offsetHeight || 0;
      growth = Math.max(0, height - composerBase);
    }
    var next = Math.max(messageGap, baseHeadroom - growth) + 'px';
    if (scroller.style.setProperty) scroller.style.setProperty('--chat-headroom', next);
    else scroller.style['--chat-headroom'] = next;
  }

  function pin() {
    if (!scroller) return;
    if (typeof scroller.scrollTo === 'function') {
      scroller.scrollTo({ top: scroller.scrollHeight, behavior: 'instant' });
    } else {
      scroller.scrollTop = scroller.scrollHeight;
    }
    pinned = true;
  }

  // `always` chases the newest line even after the reader scrolled away;
  // `pinned` follows only while they are still at the bottom; `disabled` never
  // moves the view, whatever grows.
  function follows() {
    var mode = window.Prefs ? window.Prefs.get('follow_stream') : 'pinned';
    if (mode === 'always') return true;
    if (mode === 'disabled') return false;
    return pinned;
  }

  function onGrowth() {
    syncHeadroom();
    if (!landed) {
      landed = true;
      // A search hit owns the landing position: it scrolls itself after load.
      if (new URLSearchParams(window.location.search).get('at')) {
        measure();
        return;
      }
      pin();
      return;
    }
    if (follows()) pin();
    else measure();
  }

  window.ChatScroll = {
    // Idempotent — every render pass may call it. A replaced list or scroller
    // gets a fresh observer and a fresh landing pass; anything else is a no-op.
    init: function () {
      var list = document.getElementById('message-list');
      var cc = document.querySelector('[data-ui="chat-center"]');
      if (!list || !cc) return;
      if (cc !== scroller) {
        scroller = cc;
        baseHeadroom = null;
        // The reader's own scrolling: the measurement is synchronous, so a wheel
        // that leaves the bottom is recorded before the next growth can pin.
        cc.addEventListener('scroll', measure, { passive: true });
      }
      if (list === observedList && scroller === observedScroller) return;
      var freshScroller = scroller !== observedScroller;
      observedList = list;
      observedScroller = scroller;
      landed = false;
      if (freshScroller || baseHeadroom == null) readMetrics(list);
      readComposerBase();
      syncHeadroom();
      if (observer) observer.disconnect();
      observer = null;
      if (!window.ResizeObserver) return;
      observer = new ResizeObserver(onGrowth);
      observer.observe(list);
      observer.observe(scroller);
    },

    pin: pin,

    // Whether growth should move the view: the reader's choice (`always`,
    // `disabled`) gated by where they are (`pinned`). Callers other than the
    // observer — e.g. opening a reasoning block — ask this instead of pinning.
    follows: follows,

    // The reader took over: keep the view where it is, whatever grows next.
    unpin: function () { pinned = false; },

    pinned: function () { return pinned; },

    distance: distance,
  };

  document.addEventListener('DOMContentLoaded', function () { window.ChatScroll.init(); });
})();
