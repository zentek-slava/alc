/* The isometric scene kit, part 1: geometry, layout and time, with no DOM in it.
   (docs/ui-guidelines.md "Illustration system", "Motion".)

   Everything here is a pure function or a small object that takes what it needs as
   arguments, so it runs in a browser (window.ALCSceneCore) and under `node --test`
   (tests/js/). static/js/scene.js draws with it. */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.ALCSceneCore = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // --- the grid --------------------------------------------------------------------------
  var U = 44;                 // one grid unit in px along an isometric axis
  var CX = U * 0.8660254;     // screen x per grid unit (cos 30°)
  var CY = U * 0.5;           // screen y per grid unit (sin 30°)
  var CHAR_W = 7.82;          // advance of the monospace face at 13px
  var LABEL_CHAR_W = 6.62;    // … at 11px (edge labels)
  var LABEL_BREAK = 12;       // a tag longer than this breaks once

  /* Ground point (x, y), z px above the ground -> screen point. x runs down-right,
     y down-left. */
  function project(x, y, z) { return [(x - y) * CX, (x + y) * CY - (z || 0)]; }
  function r1(n) { return Math.round(n * 10) / 10; }
  function pts(list) { return list.map(function (p) { return r1(p[0]) + ',' + r1(p[1]); }).join(' '); }

  /* A polygon (closed) or polyline with rounded corners, as SVG path data. */
  function roundPath(points, radius, closed) {
    var n = points.length, d = '';
    function toward(a, b, dist) {
      var dx = b[0] - a[0], dy = b[1] - a[1], len = Math.hypot(dx, dy) || 1;
      var k = Math.min(dist, len / 2) / len;
      return [a[0] + dx * k, a[1] + dy * k];
    }
    for (var i = 0; i < n; i++) {
      var cur = points[i];
      var prev = points[(i - 1 + n) % n], next = points[(i + 1) % n];
      if (!closed && (i === 0 || i === n - 1)) {
        d += (i === 0 ? 'M' : 'L') + r1(cur[0]) + ',' + r1(cur[1]);
        continue;
      }
      var a = toward(cur, prev, radius), b = toward(cur, next, radius);
      d += (i === 0 ? 'M' : 'L') + r1(a[0]) + ',' + r1(a[1]) +
        'Q' + r1(cur[0]) + ',' + r1(cur[1]) + ' ' + r1(b[0]) + ',' + r1(b[1]);
    }
    return d + (closed ? 'Z' : '');
  }

  // --- objects ---------------------------------------------------------------------------
  /* Default half extents (a, b: grid units) and height (h: px) per kind. */
  var DEFAULTS = {
    box: { a: 0.78, b: 0.78, h: 40 }, external: { a: 0.6, b: 0.6, h: 28 }, pad: { a: 0.8, b: 0.8, h: 7 },
    cyl: { a: 0.74, b: 0.74, h: 46 }, queue: { a: 1.25, b: 0.62, h: 14 }, person: { a: 0.55, b: 0.55, h: 40 },
    screen: { a: 0.85, b: 0.5, h: 46 }, tile: { a: 0.42, b: 0.42, h: 24 }
  };
  var PALETTES = ['green', 'blue', 'amber', 'peach', 'lilac', 'red', 'sand', 'paper'];
  var STATUSES = ['online', 'degraded', 'offline', 'unknown', 'stubbed'];
  var STATUS_WORDS = { online: 'Online', degraded: 'Degraded', offline: 'Offline', unknown: 'Unknown', stubbed: 'Stubbed' };
  /* One shape per status, around 0,0: circle, triangle, square, hollow ring, dashed ring. */
  var STATUS_SHAPES = {
    online: 'M-4,0a4,4 0 1,0 8,0a4,4 0 1,0 -8,0',
    degraded: 'M0,-4.6l4.8,8.4h-9.6z',
    offline: 'M-3.8,-3.8h7.6v7.6h-7.6z',
    unknown: 'M-3.4,0a3.4,3.4 0 1,0 6.8,0a3.4,3.4 0 1,0 -6.8,0',
    stubbed: 'M-3.6,0a3.6,3.6 0 1,0 7.2,0a3.6,3.6 0 1,0 -7.2,0'
  };

  /* An object description with its kind's defaults filled in. Unknown kinds draw as a box. */
  function withDefaults(src) {
    var kind = DEFAULTS[src.kind] ? src.kind : 'box', base = DEFAULTS[kind], o = {}, k;
    for (k in base) o[k] = base[k];
    for (k in src) if (src[k] != null) o[k] = src[k];
    o.kind = kind;
    if (PALETTES.indexOf(o.pal) < 0) o.pal = 'sand';
    return o;
  }

  /* Painting order: back to front (a lifted object after the pad it stands on). */
  function paintOrder(objects) {
    return objects.slice().sort(function (p, q) {
      return (p.x + p.y + (p.lift ? 3 : 0)) - (q.x + q.y + (q.lift ? 3 : 0));
    });
  }

  /* Screen-space extents of an object: its ground centre, the y of its front corner and
     the box the camera has to keep in view. */
  function extent(o) {
    var c = project(o.x, o.y), half = (o.a + o.b) * CX, foot = (o.a + o.b) * CY;
    var tall = o.h + (o.kind === 'external' ? 5 : 0) + (o.kind === 'screen' ? 8 : 0);
    if (o.kind === 'external') { half += 0.56 * CX; foot += 0.56 * CY; }
    if (o.kind === 'cyl') { half = o.a * U * 1.2247; foot = o.a * U * 0.7071; }
    if (o.kind === 'person') { half = 24; foot = 12.5; }
    var back = (o.kind === 'cyl' || o.kind === 'person') ? foot : (o.a + o.b) * CY;
    return {
      c: c, footY: c[1] + foot,
      box: { x0: c[0] - half - 6, x1: c[0] + half + 10, y0: c[1] - back - tall - (o.lift || 0) - 4, y1: c[1] + foot + 10 }
    };
  }

  /* Labels longer than 12 characters break once, at the space nearest the middle. */
  function splitLabel(label) {
    label = String(label);
    if (label.length <= LABEL_BREAK || label.indexOf(' ') < 0) return [label];
    var best = -1, mid = label.length / 2;
    for (var i = 0; i < label.length; i++) {
      if (label.charAt(i) === ' ' && (best < 0 || Math.abs(i - mid) < Math.abs(best - mid))) best = i;
    }
    return [label.slice(0, best), label.slice(best + 1)];
  }

  /* The nameplate under an object: its lines and their widths, sized from the character
     count (the face is monospace), never wider than its text needs. */
  function tagLayout(label, markCount, hasStatus) {
    var lines = splitLabel(label);
    var widths = lines.map(function (t, i) {
      return t.length * CHAR_W + (i === lines.length - 1 && markCount ? markCount * 11 + 4 : 0) + (i === 0 && hasStatus ? 15 : 0);
    });
    return { lines: lines, widths: widths, width: Math.round(Math.max.apply(null, widths) + 22), height: lines.length > 1 ? 40 : 24 };
  }
  function calloutWidth(text) { return Math.round(String(text).length * CHAR_W + 22); }
  function edgeLabelWidth(text) { return Math.round(String(text).length * LABEL_CHAR_W + 14); }

  // --- edges -----------------------------------------------------------------------------
  /* How far from an object's centre a line starts or ends, along one axis. */
  function clearance(o, alongX) {
    return (alongX ? o.a : o.b) + (o.kind === 'external' ? 0.5 : 0.24) + (o.kind === 'cyl' ? 0.12 : 0);
  }
  /* The route of an edge in grid units: from the source through `via` to the target,
     trimmed at both objects so the line starts and ends outside them. */
  function route(from, to, via) {
    var list = [[from.x, from.y]].concat(via || []).concat([[to.x, to.y]]);
    function trim(obj, p, q) {       // move p (inside obj) towards q until it leaves obj
      var alongX = Math.abs(q[0] - p[0]) > Math.abs(q[1] - p[1]);
      var s = alongX ? Math.sign(q[0] - p[0]) : Math.sign(q[1] - p[1]);
      var ext = clearance(obj, alongX);
      return alongX ? [p[0] + s * ext, p[1]] : [p[0], p[1] + s * ext];
    }
    var last = list.length - 1;
    list[0] = trim(from, list[0], list[1]);
    list[last] = trim(to, list[last], list[last - 1]);
    return list;
  }
  /* True when every segment of a route runs along one grid axis. */
  function onAxes(points) {
    for (var i = 1; i < points.length; i++) {
      if (Math.abs(points[i][0] - points[i - 1][0]) > 1e-6 && Math.abs(points[i][1] - points[i - 1][1]) > 1e-6) return false;
    }
    return true;
  }
  /* Angle (degrees) of the arrowhead at the end of a screen-space polyline. */
  function headAngle(screen) {
    var end = screen[screen.length - 1], before = screen[screen.length - 2];
    return Math.atan2(end[1] - before[1], end[0] - before[0]) * 180 / Math.PI;
  }

  // --- the camera --------------------------------------------------------------------------
  function grow(b, x0, y0, x1, y1) {
    if (!b) return { x0: x0, y0: y0, x1: x1, y1: y1 };
    return { x0: Math.min(b.x0, x0), y0: Math.min(b.y0, y0), x1: Math.max(b.x1, x1), y1: Math.max(b.y1, y1) };
  }
  var EMPTY_BOX = { x0: -200, y0: -150, x1: 200, y1: 150 };

  /* The viewBox that frames `bbox` in a stage of width × height px, leaving `top` and
     `bottom` px free for what lies over the stage (metric tiles, legend), never zooming in
     past `maxZoom`. When the whole scene would be drawn below `followBelow` (too small to
     read) and `near` is given, the camera frames `near` instead (the current step) at no
     less than `minScale`; when `near` does not fit at that scale it frames `focus` alone. followMode: null decides by size; true/false: the person chose. */
  function fitView(o) {
    var pad = Math.min(o.pad == null ? 44 : o.pad, o.width * 0.05);
    var top = o.top || 0, bottom = o.bottom || 0;
    var availW = o.width - 2 * pad, availH = Math.max(120, o.height - top - bottom - 2 * Math.min(pad, 20));
    var b = o.bbox || EMPTY_BOX;
    var s = Math.min(availW / (b.x1 - b.x0), availH / (b.y1 - b.y0), o.maxZoom || 1.35);
    var want = o.followMode == null ? s < (o.followBelow == null ? 0.5 : o.followBelow) : o.followMode;
    var following = false;
    if (want && o.near) {
      following = true;
      b = o.near;
      s = Math.max(o.minScale || 0.72, Math.min(availW / (b.x1 - b.x0), availH / (b.y1 - b.y0), 1));
      // what the step came from does not fit beside it: frame the step itself
      if (o.focus && ((b.x1 - b.x0) * s > availW || (b.y1 - b.y0) * s > availH)) b = o.focus;
    }
    s = Math.max(s, 0.2);
    var vw = o.width / s, vh = o.height / s;
    var cy = (b.y0 + b.y1) / 2 - ((top - bottom) / 2) / s;
    return { following: following, scale: s, view: [(b.x0 + b.x1) / 2 - vw / 2, cy - vh / 2, vw, vh] };
  }
  function lerpView(from, to, k) { return from.map(function (v, i) { return v + (to[i] - v) * k; }); }

  // --- time --------------------------------------------------------------------------------
  function easeOut(k) { return 1 - Math.pow(1 - k, 3); }
  function easeInOut(k) { return k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2; }
  function linear(k) { return k; }

  /* The choreography of one step, in ms after the step starts (docs/ui-guidelines.md). */
  var TIMELINE = { objects: 120, objectGap: 70, tagAfter: 160, lines: 380, ring: 420, ringMoved: 380, callout: 520, calloutGap: 90, packets: 760, packetGap: 160, packetsStill: 200, packetsStillGap: 240 };

  /* How long a packet takes to cross a line of `len` px: follows the length, 0.7–2.2 s. */
  function travelTime(len) { return Math.max(700, Math.min(2200, len / 0.2)); }

  /* One clock owns every frame-driven tween and every Web Animations API animation of a
     scene, so pausing it pauses all of them. `raf`/`caf` default to the browser's. */
  function Clock(opts) {
    opts = opts || {};
    this.tweens = [];
    this.anims = [];
    this.paused = false;
    this.now = 0;
    this._last = null;
    this._raf = null;
    this._request = opts.raf || (typeof requestAnimationFrame === 'function' ? function (f) { return requestAnimationFrame(f); } : null);
    this._frame = this._frame.bind(this);
  }
  Clock.prototype._schedule = function () {
    if (!this._raf && this._request) this._raf = this._request(this._frame);
  };
  Clock.prototype._frame = function (t) {
    this._raf = null;
    if (this._last != null && !this.paused) this.now += Math.min(t - this._last, 50);
    this._last = t;
    var list = this.tweens.slice();
    for (var i = 0; i < list.length; i++) {
      var tw = list[i];
      if (tw.dead) continue;
      var k = (this.now - tw.start) / tw.dur;
      if (k < 0) continue;
      tw.update(tw.ease(Math.min(1, k)));
      if (k >= 1) {
        if (tw.loop) { tw.start = this.now + (tw.gap || 0); if (tw.onloop) tw.onloop(); }
        else { tw.dead = true; if (tw.done) tw.done(); }
      }
    }
    this.tweens = this.tweens.filter(function (x) { return !x.dead; });
    if (this.tweens.length) this._schedule();
    else this._last = null;
  };
  /* o: { dur, delay, ease, update(k), done(), cancel(), loop, gap } */
  Clock.prototype.tween = function (o) {
    o.start = this.now + (o.delay || 0);
    o.ease = o.ease || easeOut;
    o.dur = Math.max(1, o.dur || 300);
    this.tweens.push(o);
    this._schedule();
    return o;
  };
  /* Registers a Web Animations API animation so that pause and clear reach it. */
  Clock.prototype.track = function (animation) {
    if (!animation) return null;
    var self = this;
    this.anims.push(animation);
    var drop = function () { var i = self.anims.indexOf(animation); if (i >= 0) self.anims.splice(i, 1); };
    if (animation.finished && animation.finished.then) animation.finished.then(drop, drop);
    if (this.paused) animation.pause();
    return animation;
  };
  Clock.prototype.clear = function () {
    this.tweens.forEach(function (t) { t.dead = true; if (t.cancel) t.cancel(); });
    this.tweens = [];
    this.anims.slice().forEach(function (a) { try { a.cancel(); } catch (e) { /* gone */ } });
    this.anims = [];
  };
  Clock.prototype.setPaused = function (p) {
    this.paused = !!p;
    this.anims.forEach(function (a) { try { if (p) a.pause(); else a.play(); } catch (e) { /* gone */ } });
  };

  // --- numbers and charts --------------------------------------------------------------------
  function thousands(n) { return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }
  /* Formats a metric tile's value: "int" 1,842 · "usd" $0.0041 · "text" as given. */
  function formatValue(format, v) {
    if (v == null) return '–';
    if (typeof v !== 'number') return String(v);
    if (format === 'usd') return '$' + (v < 0.1 ? v.toFixed(4) : v.toFixed(2));
    return thousands(v);
  }

  /* Path data of a single-series line chart in a w × h box. points: [[t, v], …] in time
     order; opts: { max, upTo (only points up to this t), step (a stepped line), guide }. */
  function sparkGeometry(points, opts) {
    opts = opts || {};
    var W = opts.width || 280, H = opts.height || 64, padL = 2, padR = 34, padT = 8, padB = 6;
    var t0 = points[0][0], t1 = points[points.length - 1][0];
    var max = opts.max || Math.max.apply(null, points.map(function (p) { return p[1]; })) || 1;
    var span = (t1 - t0) || 1;
    var X = function (t) { return padL + (W - padL - padR) * (t - t0) / span; };
    var Y = function (v) { return padT + (H - padT - padB) * (1 - v / max); };
    var shown = opts.upTo == null ? points : points.filter(function (p) { return p[0] <= opts.upTo + 1e-6; });
    if (!shown.length) shown = [points[0]];
    var d = '';
    shown.forEach(function (p, i) {
      var x = r1(X(p[0])), y = r1(Y(p[1]));
      if (i === 0) d += 'M' + x + ',' + y;
      else if (opts.step) d += 'H' + x + 'V' + y;
      else d += 'L' + x + ',' + y;
    });
    var last = shown[shown.length - 1];
    return {
      width: W, height: H, x: X, y: Y, shown: shown, last: last,
      base: 'M' + padL + ',' + r1(Y(0)) + 'H' + (W - padR),
      guide: opts.guide == null ? null : 'M' + padL + ',' + r1(Y(opts.guide)) + 'H' + (W - padR),
      line: d,
      area: d + 'V' + r1(Y(0)) + 'H' + r1(X(shown[0][0])) + 'Z'
    };
  }
  /* The shown point nearest to chart x (the hover readout). */
  function nearestPoint(geometry, x) {
    var best = geometry.shown[0];
    geometry.shown.forEach(function (p) { if (Math.abs(geometry.x(p[0]) - x) < Math.abs(geometry.x(best[0]) - x)) best = p; });
    return best;
  }

  // --- documents -----------------------------------------------------------------------------
  /* Why a scene document (src/alc/web/scene.py) cannot be drawn; [] when it can. The
     server validates more; this keeps a broken document from throwing half-way. */
  function problems(doc) {
    var out = [];
    if (!doc || !Array.isArray(doc.objects)) return ['no objects'];
    var ids = {};
    doc.objects.forEach(function (o) {
      if (!o.id || ids[o.id]) out.push('object id missing or repeated: ' + o.id);
      ids[o.id] = true;
      if (typeof o.x !== 'number' || typeof o.y !== 'number') out.push('object ' + o.id + ' has no position');
    });
    (doc.edges || []).forEach(function (e) {
      if (!ids[e.from] || !ids[e.to]) out.push('edge ' + e.id + ' has an unknown end');
    });
    return out;
  }
  /* A state with every optional part present, so the drawing code never has to ask. */
  function fullState(s) {
    s = s || {};
    return {
      show: s.show || [], ghost: s.ghost || [], focus: [].concat(s.focus || []), near: [].concat(s.near || []),
      edges: s.edges || {}, slots: s.slots || {}, status: s.status || {}, callouts: s.callouts || [], packets: s.packets || [],
      pal: s.pal || {}, fit: s.fit || null
    };
  }
  /* What a step's Next button says. */
  function nextLabel(steps, i) {
    if (i >= steps.length - 1) return 'Start again';
    return 'Next: ' + (steps[i + 1].short || steps[i + 1].title);
  }
  /* The step a location hash such as "#step=4" names (0-based), clamped to the steps. */
  function stepFromHash(hash, key, count) {
    var m = new RegExp('(?:^|[#&])' + key + '=(\\d+)').exec(hash || '');
    if (!m || !count) return 0;
    return Math.min(count, Math.max(1, +m[1])) - 1;
  }

  return {
    U: U, CX: CX, CY: CY, CHAR_W: CHAR_W, DEFAULTS: DEFAULTS, PALETTES: PALETTES,
    STATUSES: STATUSES, STATUS_WORDS: STATUS_WORDS, STATUS_SHAPES: STATUS_SHAPES, TIMELINE: TIMELINE,
    project: project, r1: r1, pts: pts, roundPath: roundPath,
    withDefaults: withDefaults, paintOrder: paintOrder, extent: extent,
    splitLabel: splitLabel, tagLayout: tagLayout, calloutWidth: calloutWidth, edgeLabelWidth: edgeLabelWidth,
    clearance: clearance, route: route, onAxes: onAxes, headAngle: headAngle,
    grow: grow, EMPTY_BOX: EMPTY_BOX, fitView: fitView, lerpView: lerpView,
    easeOut: easeOut, easeInOut: easeInOut, linear: linear, travelTime: travelTime, Clock: Clock,
    thousands: thousands, formatValue: formatValue, sparkGeometry: sparkGeometry, nearestPoint: nearestPoint,
    problems: problems, fullState: fullState, nextLabel: nextLabel, stepFromHash: stepFromHash
  };
});
