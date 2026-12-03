/* The isometric scene kit, part 2: drawing and motion (docs/ui-guidelines.md
   "Illustration system", "Motion"). Needs scene-core.js. No dependencies, no build step.

   Safe under the app's Content-Security-Policy: the scene is built with DOM calls and
   SVG attributes, colours come from classes (components.css), movement from the Web
   Animations API and from one requestAnimationFrame clock that writes attributes. It
   never writes a style attribute, never uses innerHTML and never evaluates text.

   window.ALC = { Scene, Stepper, Tiles, Clock, sparkline, tick, reducedMotion, core }. */
(function () {
  'use strict';

  var C = window.ALCSceneCore;
  var NS = 'http://www.w3.org/2000/svg';
  var P = C.project, r1 = C.r1, pts = C.pts, roundPath = C.roundPath, U = C.U, CX = C.CX, CY = C.CY;

  // --- motion preferences -------------------------------------------------------------
  var query = new URLSearchParams(location.search);
  var mq = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
  /* True when nothing may move: the system setting, or ?motion=reduce (for testing). */
  function reducedMotion() {
    if (query.get('motion') === 'reduce') return true;
    if (query.get('motion') === 'full') return false;
    return mq.matches;
  }

  // Durations and easings are tokens (tokens.css), read once.
  var css = getComputedStyle(document.documentElement);
  function ms(name, fallback) {
    var v = parseFloat(css.getPropertyValue(name));
    return isNaN(v) ? fallback : v;
  }
  var T = {
    pop: ms('--dur-pop', 450), camera: ms('--dur-camera', 620), draw: ms('--dur-draw', 520),
    enter: ms('--dur-enter', 360)
  };
  var EASE_POP = (css.getPropertyValue('--ease-pop') || 'cubic-bezier(0.3,1.45,0.5,1)').trim();
  var EASE_OUT = (css.getPropertyValue('--ease-out') || 'cubic-bezier(0.22,0.9,0.3,1)').trim();
  var EASE_INOUT = (css.getPropertyValue('--ease-inout') || 'cubic-bezier(0.6,0,0.3,1)').trim();
  var TL = C.TIMELINE;

  // --- helpers ------------------------------------------------------------------------
  function el(name, attrs, parent) {
    var e = document.createElementNS(NS, name);
    for (var k in attrs) if (attrs[k] != null) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function html(name, cls, text, parent) {
    var e = document.createElement(name);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }
  function setShown(node, on) { if (on) node.removeAttribute('display'); else node.setAttribute('display', 'none'); }
  /* A Web Animations API animation owned by a clock (so Pause reaches it). */
  function animate(clock, node, frames, opts) {
    if (!node.animate) return null;
    var o = { fill: 'backwards', easing: EASE_OUT, duration: T.pop };
    for (var k in opts) o[k] = opts[k];
    return clock.track(node.animate(frames, o));
  }

  // --- icons: drawn for ALC, upright, in an 18px box around 0,0 ----------------------------
  var ICONS = {
    mail: 'M-8,-5.5h16v11h-16z M-8,-5l8,6 8,-6',
    find: 'M-2,-2m-5,0a5,5 0 1,0 10,0a5,5 0 1,0 -10,0 M2,2l6,6',
    list: 'M-3,-5h10 M-3,0h10 M-3,5h10 M-7.5,-5h.5 M-7.5,0h.5 M-7.5,5h.5',
    send: 'M-8,-1l16,-6 -5,14 -4,-5z M-1,2l9,-9',
    wait: 'M-5,-8h10 M-5,8h10 M-4,-8c0,6 8,10 8,16 M4,-8c0,6 -8,10 -8,16',
    answer: 'M-8,-7h16v10h-8l-4,4v-4h-4z M-3.5,-2.5l2.5,2.5 4.5,-4.5',
    record: 'M-6,-6h12v14h-12z M-3,-8h6v4h-6z M-3,2l2.5,2.5 4,-4.5',
    check: 'M-6,0l4,4 8,-9',
    cross: 'M-5,-5l10,10 M5,-5l-10,10',
    person: 'M0,-4m-3.5,0a3.5,3.5 0 1,0 7,0a3.5,3.5 0 1,0 -7,0 M-7,8c0,-5 3,-7 7,-7s7,2 7,7',
    clock: 'M0,0m-8,0a8,8 0 1,0 16,0a8,8 0 1,0 -16,0 M0,-4.5v4.5l3.5,2',
    spark: 'M0,-8c1,5 3,7 8,8c-5,1 -7,3 -8,8c-1,-5 -3,-7 -8,-8c5,-1 7,-3 8,-8z',
    history: 'M-7,-6h14v12h-14z M-7,-2h14 M-7,2h14 M-2,-6v12',
    leaf: 'M-6,7c-2,-9 4,-14 13,-14c1,9 -4,15 -13,14z M-6,7l8,-8',
    link: 'M-2,2l4,-4 M-3,-3l-2,2a3.5,3.5 0 0,0 5,5l2,-2 M3,3l2,-2a3.5,3.5 0 0,0 -5,-5l-2,2',
    'case': 'M-8,-4h16v11h-16z M-3,-4v-3h6v3 M-8,1h16',
    gear: 'M0,0m-3,0a3,3 0 1,0 6,0a3,3 0 1,0 -6,0 M0,-8v3 M0,5v3 M-8,0h3 M5,0h3 M-5.7,-5.7l2.1,2.1 M3.6,3.6l2.1,2.1 M5.7,-5.7l-2.1,2.1 M-3.6,3.6l-2.1,2.1',
    poll: 'M0,-8v9 M-4,-3l4,4 4,-4 M-8,3v5h16v-5',
    queue: 'M-8,-6h16 M-8,0h16 M-8,6h16',
    burst: 'M-7,-3h8 M-7,3h8 M2,-7l6,7 -6,7'
  };
  function icon(name, x, y, parent) {
    return el('path', { d: ICONS[name] || '', transform: 'translate(' + r1(x) + ',' + r1(y) + ')', 'class': 'o-icon' }, parent);
  }

  // --- the object kit ----------------------------------------------------------------------
  var uid = 0;

  /* A block with three visible faces (top lightest, left mid, right strongest) and a
     softly rounded silhouette. o.a / o.b: half extents on the two grid axes, o.h: height
     in px, o.lift: px above the ground. A new shape is one function built from this. */
  function prism(g, o, cls) {
    var x = o.x, y = o.y, a = o.a, b = o.b, h = o.h, lift = o.lift || 0;
    var N = P(x - a, y - b, lift), E = P(x + a, y - b, lift), S = P(x + a, y + b, lift), W = P(x - a, y + b, lift);
    var up = function (p) { return [p[0], p[1] - h]; };
    var sil = [up(N), up(E), E, S, W, up(W)];
    var rad = Math.min(o.round == null ? 7 : o.round, Math.max(1.5, h * 0.6));
    var d = roundPath(sil, rad, true);
    var id = 'scene-clip-' + (++uid);
    var clip = el('clipPath', { id: id }, g);
    el('path', { d: d }, clip);
    var faces = el('g', { 'clip-path': 'url(#' + id + ')', 'class': cls || null }, g);
    el('polygon', { points: pts([up(W), up(S), S, W]), 'class': 'o-left' }, faces);
    el('polygon', { points: pts([up(S), up(E), E, S]), 'class': 'o-right' }, faces);
    el('polygon', { points: pts([up(N), up(E), up(S), up(W)]), 'class': 'o-top' }, faces);
    if (h > 3) {
      el('path', { d: 'M' + pts([up(W), up(S), up(E)]).replace(/ /g, 'L') + ' M' + pts([up(S), [S[0], S[1] - 2]]).replace(/ /g, 'L'), 'class': 'o-edge' }, g);
    }
    el('path', { d: d, 'class': 'o-outline' }, g);
    return { top: P(x, y, lift + h) };
  }
  /* The hard footprint shadow: a flat ink-tinted copy of the footprint, shifted 5px/6px. */
  function shadow(g, o) {
    var q = [P(o.x - o.a, o.y - o.b), P(o.x + o.a, o.y - o.b), P(o.x + o.a, o.y + o.b), P(o.x - o.a, o.y + o.b)]
      .map(function (p) { return [p[0] + 5, p[1] + 6]; });
    el('path', { d: roundPath(q, 6, true), 'class': 'o-shadow' }, g);
  }

  var KINDS = {
    /* a service or a step: one block, an upright line icon on its top face */
    box: function (g, o) {
      shadow(g, o);
      var f = prism(g, o);
      if (o.icon) icon(o.icon, f.top[0], f.top[1], g);
    },
    /* a system outside ALC: a smaller block on a low dashed platform */
    external: function (g, o) {
      prism(g, { x: o.x, y: o.y, a: o.a + 0.28, b: o.b + 0.28, h: 5, round: 5 }, 'o-platform');
      var f = prism(g, { x: o.x, y: o.y, a: o.a, b: o.b, h: o.h, lift: 5 });
      if (o.icon) icon(o.icon, f.top[0], f.top[1], g);
    },
    /* a flat tile: a waiting point, an end state, the Worker's base plate */
    pad: function (g, o) {
      shadow(g, o);
      var f = prism(g, o);
      if (o.icon) icon(o.icon, f.top[0], f.top[1], g);
    },
    /* a store: an upright cylinder with two bands */
    cyl: function (g, o) {
      var c = P(o.x, o.y), rx = o.a * U * 1.2247, ry = o.a * U * 0.7071, h = o.h;
      el('ellipse', { cx: r1(c[0] + 5), cy: r1(c[1] + 6), rx: r1(rx), ry: r1(ry), 'class': 'o-shadow' }, g);
      var body = 'M' + r1(c[0] - rx) + ',' + r1(c[1] - h) + 'V' + r1(c[1]) +
        'A' + r1(rx) + ',' + r1(ry) + ' 0 0,0 ' + r1(c[0] + rx) + ',' + r1(c[1]) + 'V' + r1(c[1] - h) + 'Z';
      el('path', { d: body, 'class': 'o-left o-stroke' }, g);
      [0.36, 0.7].forEach(function (k) {
        var yy = c[1] - h * k;
        el('path', { d: 'M' + r1(c[0] - rx) + ',' + r1(yy) + 'A' + r1(rx) + ',' + r1(ry) + ' 0 0,0 ' + r1(c[0] + rx) + ',' + r1(yy), 'class': 'o-edge' }, g);
      });
      el('ellipse', { cx: r1(c[0]), cy: r1(c[1] - h), rx: r1(rx), ry: r1(ry), 'class': 'o-top o-stroke' }, g);
      el('ellipse', { cx: r1(c[0]), cy: r1(c[1] - h), rx: r1(rx * 0.55), ry: r1(ry * 0.55), 'class': 'o-edge' }, g);
    },
    /* the queue: a long low block with places that fill with small mail tiles */
    queue: function (g, o, rec) {
      shadow(g, o);
      prism(g, o);
      rec.slots = [];
      var n = o.slots || 5;
      for (var i = 0; i < n; i++) {
        var gx = o.x - o.a + (o.a * 2) * ((i + 0.5) / n);
        var s = el('g', { 'class': 'o-slot pop-origin' }, g);
        prism(s, { x: gx, y: o.y, a: (o.a / n) * 0.62, b: o.b * 0.62, h: 5, lift: o.h, round: 2 });
        s.setAttribute('display', 'none');
        rec.slots.push(s);
      }
    },
    /* a person: a pawn on a round mat */
    person: function (g, o) {
      var c = P(o.x, o.y);
      el('ellipse', { cx: r1(c[0] + 4), cy: r1(c[1] + 5), rx: 22, ry: 12.5, 'class': 'o-shadow' }, g);
      el('ellipse', { cx: r1(c[0]), cy: r1(c[1]), rx: 22, ry: 12.5, 'class': 'o-top o-stroke' }, g);
      el('path', { d: 'M' + r1(c[0] - 9) + ',' + r1(c[1] - 2) + 'v-14a9,9 0 0,1 18,0v14a9,4.5 0 0,1 -18,0z', 'class': 'o-left o-stroke' }, g);
      el('circle', { cx: r1(c[0]), cy: r1(c[1] - 33), r: 7.5, 'class': 'o-right o-stroke' }, g);
    },
    /* the Web interface: a window standing on a low base */
    screen: function (g, o) {
      shadow(g, o);
      prism(g, { x: o.x, y: o.y, a: o.a, b: o.b, h: 6, round: 3 }, 'o-platform');
      var w = o.a * 0.86, z0 = 6, z1 = 6 + o.h;
      var B1 = P(o.x - w, o.y, z0), B2 = P(o.x + w, o.y, z0), T1 = P(o.x - w, o.y, z1), T2 = P(o.x + w, o.y, z1);
      el('path', { d: roundPath([T1, T2, B2, B1].map(function (p) { return [p[0] + 3, p[1] + 3]; }), 4, true), 'class': 'o-shadow' }, g);
      el('path', { d: roundPath([T1, T2, B2, B1], 4, true), 'class': 'o-top o-stroke' }, g);
      var bar = function (z, x0, x1, cls) {
        var p = P(o.x - w + (2 * w) * x0, o.y, z), q = P(o.x - w + (2 * w) * x1, o.y, z);
        el('path', { d: 'M' + pts([p, q]).replace(' ', 'L'), 'class': cls }, g);
      };
      bar(z1 - 9, 0, 1, 'o-edge');
      bar(z1 - 18, 0.12, 0.6, 'o-rule');
      bar(z1 - 25, 0.12, 0.85, 'o-rule');
      bar(z1 - 32, 0.12, 0.72, 'o-rule');
    }
  };
  KINDS.tile = KINDS.box;   // one Worker replica: a small block, usually lifted onto a pad

  /* A scene: every object and edge of `def` is built once (hidden); render(state) shows a
     state and, with { animate: true }, plays the difference to the previous one.
     def: { objects, edges, clock, maxZoom, pad, minScale, followBelow, inset: {top, bottom} } */
  function Scene(svg, def) {
    this.svg = svg;
    this.clock = def.clock || new C.Clock();
    this.objects = {};
    this.edges = {};
    this.state = null;
    this.maxZoom = def.maxZoom || 1.35;
    this.pad = def.pad == null ? 44 : def.pad;
    this.minScale = def.minScale || 0.72;      // scale used when following the focus
    this.followBelow = def.followBelow == null ? 0.5 : def.followBelow; // below this the whole scene is unreadable
    this.inset = def.inset || { top: 0, bottom: 0 };
    this.followMode = null;   // null: decide by size; true/false: the person chose
    this.following = false;
    this.view = null;
    this.onFollow = null;
    var self = this;

    svg.textContent = '';
    var defs = el('defs', {}, svg);
    var gridId = 'scene-grid-' + (++uid);
    var pat = el('pattern', { id: gridId, width: r1(2 * CX), height: r1(2 * CY), patternUnits: 'userSpaceOnUse' }, defs);
    el('path', { d: 'M0,' + CY + 'L' + r1(CX) + ',0L' + r1(2 * CX) + ',' + CY + 'L' + r1(CX) + ',' + (2 * CY) + 'Z', 'class': 'grid-line' }, pat);
    el('rect', { x: -6000, y: -6000, width: 12000, height: 12000, fill: 'url(#' + gridId + ')', 'class': 'grid' }, svg);
    this.layers = {};
    ['rings', 'edges', 'objects', 'packets', 'tags', 'bubbles'].forEach(function (n) {
      self.layers[n] = el('g', { 'class': 'layer-' + n }, svg);
    });

    C.paintOrder(def.objects.map(C.withDefaults)).forEach(function (o) {
      var rec = { def: o, pal: o.pal };
      var outer = el('g', { 'class': 'o o--' + o.kind + ' pal-' + o.pal + (o.dashed ? ' is-dashed' : ''), 'data-id': o.id, display: 'none' }, self.layers.objects);
      rec.g = el('g', { 'class': 'pop-origin' }, outer);
      rec.outer = outer;
      KINDS[o.kind](rec.g, o, rec);
      var ext = C.extent(o);
      rec.c = ext.c; rec.footY = ext.footY; rec.box = ext.box;
      // the focus ring on the ground
      var ra = o.a + 0.36, rb = o.b + 0.36;
      rec.ring = el('path', {
        d: roundPath([P(o.x - ra, o.y - rb), P(o.x + ra, o.y - rb), P(o.x + ra, o.y + rb), P(o.x - ra, o.y + rb)], 8, true),
        'class': 'ring pop-center', display: 'none'
      }, self.layers.rings);
      if (o.label) self._tag(rec, o, ext);
      self.objects[o.id] = rec;
    });

    (def.edges || []).forEach(function (e) {
      var a = self.objects[e.from], b = self.objects[e.to];
      if (!a || !b) return;
      var screen = C.route(a.def, b.def, e.via).map(function (p) { return P(p[0], p[1]); });
      var base = 'edge' + (e.kind ? ' edge--' + e.kind : '');
      var g = el('g', { 'class': base, 'data-id': e.id, display: 'none' }, self.layers.edges);
      var path = el('path', { d: roundPath(screen, 12, false), 'class': 'edge__line' }, g);
      var end = screen[screen.length - 1];
      var head = el('path', { d: 'M0,0l-9,-4.4v8.8z', transform: 'translate(' + r1(end[0]) + ',' + r1(end[1]) + ') rotate(' + r1(C.headAngle(screen)) + ')', 'class': 'edge__head' }, g);
      var rec = { def: e, g: g, base: base, path: path, head: head, len: path.getTotalLength ? path.getTotalLength() : 0, mode: 'hidden', screen: screen };
      if (e.label) {
        var mid = path.getPointAtLength(rec.len * (e.labelAt == null ? 0.5 : e.labelAt));
        var lw = C.edgeLabelWidth(e.label);
        var lg = el('g', { transform: 'translate(' + r1(mid.x) + ',' + r1(mid.y) + ')', 'class': 'edge__label' }, g);
        el('rect', { x: -lw / 2, y: -9, width: lw, height: 18, rx: 9 }, lg);
        el('text', { x: 0, y: 3.8, 'text-anchor': 'middle' }, lg).textContent = e.label;
      }
      self.edges[e.id] = rec;
    });

    this._bubbleEls = [];
    this._packetEls = [];
    this._packetTweens = [];
    this._ro = window.ResizeObserver ? new ResizeObserver(function () { if (!self.dead) self.refit(false); }) : null;
    if (this._ro) this._ro.observe(svg);
  }

  /* The nameplate at the object's front corner: one or two centred lines, optional marks
     (small coloured dots with a tooltip) and, when o.status is set, a status shape. */
  Scene.prototype._tag = function (rec, o, ext) {
    var marks = o.marks || [], lay = C.tagLayout(o.label, marks.length, !!o.status);
    var w = lay.width, th = lay.height;
    var tx = ext.c[0] + (o.tagDx || 0), ty = ext.footY - 7 + (o.tagDy || 0);
    var outer = el('g', { transform: 'translate(' + r1(tx) + ',' + r1(ty) + ')', 'class': 'tag', display: 'none' }, this.layers.tags);
    var tag = el('g', { 'class': 'pop-center' }, outer);
    el('rect', { x: -w / 2 + 1.5, y: 2, width: w, height: th, rx: 12, 'class': 'tag__shadow' }, tag);
    el('rect', { x: -w / 2, y: 0, width: w, height: th, rx: 12, 'class': 'tag__box' }, tag);
    lay.lines.forEach(function (t, i) {
      var cursor = -lay.widths[i] / 2, base = 16.6 + i * 16;
      if (i === 0 && o.status) {
        rec.dot = el('path', { d: '', transform: 'translate(' + r1(cursor + 5) + ',' + (base - 4.4) + ')', 'class': 'tag__status' }, tag);
        rec.dotTitle = el('title', {}, rec.dot);
        cursor += 15;
      }
      el('text', { x: r1(cursor), y: base, 'class': 'tag__text' }, tag).textContent = t;
      cursor += t.length * C.CHAR_W + 7;
      if (i === lay.lines.length - 1) marks.forEach(function (m) {
        var mk = el('circle', { cx: r1(cursor + 3), cy: base - 4.4, r: 3.8, 'class': 'tag__mark mark-' + m.kind }, tag);
        el('title', {}, mk).textContent = m.title;
        cursor += 11;
      });
    });
    rec.tag = outer; rec.tagInner = tag;
    rec.tagBox = { x0: tx - w / 2 - 2, x1: tx + w / 2 + 4, y1: ty + th + 6 };
  };

  /* The box around what `state` shows (or only around the objects in `only`). */
  Scene.prototype._bbox = function (state, only) {
    var self = this, ids = only || state.fit || state.show, b = null;
    ids.forEach(function (id) {
      var r = self.objects[id]; if (!r) return;
      b = C.grow(b, r.box.x0, r.box.y0, r.box.x1, r.box.y1);
      if (r.tagBox) b = C.grow(b, r.tagBox.x0, r.box.y1, r.tagBox.x1, r.tagBox.y1);
    });
    state.callouts.forEach(function (c) {
      var r = self.objects[c.on]; if (!r || (only && only.indexOf(c.on) < 0)) return;
      var w = C.calloutWidth(c.text) + 2, cx = r.c[0] + (c.dx || 0);
      if (c.below && r.tagBox) b = C.grow(b, cx - w / 2, r.tagBox.y1, cx + w / 2, r.tagBox.y1 + 30);
      else b = C.grow(b, cx - w / 2, r.box.y0 - 34 + (c.dy || 0), cx + w / 2, r.box.y0);
    });
    if (!only) Object.keys(state.edges).forEach(function (id) {
      var e = self.edges[id]; if (!e || state.edges[id] === 'hidden') return;
      e.screen.forEach(function (p) { b = C.grow(b, p[0] - 8, p[1] - 8, p[0] + 8, p[1] + 8); });
    });
    return b;
  };
  Scene.prototype._target = function (state) {
    // room taken by what lies over the stage (metric tiles above, legend below)
    var stage = this.svg.closest ? this.svg.closest('.stage') : null;
    var bar = stage && stage.querySelector('.stage__bar'), legend = stage && stage.querySelector('.stage__legend');
    // on a phone a live scene has them above and below the picture, not over it
    function over(node) { return !!node && (!window.getComputedStyle || window.getComputedStyle(node).position === 'absolute'); }
    var near = state.focus.concat(state.near);
    var fit = C.fitView({
      bbox: this._bbox(state), near: near.length ? this._bbox(state, near) : null,
      focus: state.focus.length ? this._bbox(state, state.focus) : null,
      width: this.svg.clientWidth || 800, height: this.svg.clientHeight || 500,
      top: over(bar) ? bar.offsetHeight + 6 : (bar ? 8 : this.inset.top), bottom: over(legend) ? legend.offsetHeight + 4 : (legend ? 8 : this.inset.bottom),
      pad: this.pad, maxZoom: this.maxZoom, minScale: this.minScale, followBelow: this.followBelow, followMode: this.followMode
    });
    var was = this.following;
    this.following = fit.following;
    if (was !== this.following && this.onFollow) this.onFollow(this.following);
    return fit.view;
  };
  Scene.prototype._setView = function (v) {
    this.view = v;
    this.svg.setAttribute('viewBox', v.map(r1).join(' '));
  };
  /* Re-frames the stage for the current state; `animate` glides there. */
  Scene.prototype.refit = function (animate) {
    if (!this.state) return;
    var to = this._target(this.state), self = this;
    if (this._cam) this._cam.dead = true;
    if (!animate || !this.view || reducedMotion()) { this._setView(to); return; }
    var from = this.view.slice();
    this._cam = this.clock.tween({
      dur: T.camera, ease: C.easeInOut,
      update: function (k) { self._setView(C.lerpView(from, to, k)); }
    });
  };

  /* Draws `state` (see src/alc/web/scene.py SceneState). opts.animate plays the
     differences to the previous state in the order of the choreography; under reduced
     motion the state is shown at once and no packet is created. opts.packets === false
     draws the state without packets. opts.keep is a live refresh: what is already moving
     keeps moving (packets whose description did not change, the camera, running
     animations); only what differs from the previous state is touched. */
  Scene.prototype.render = function (state, opts) {
    opts = opts || {};
    state = C.fullState(state);
    var animated = !!opts.animate && !reducedMotion();
    var self = this, clock = this.clock, prev = this.state || C.fullState(null);
    var keep = !!opts.keep && !!this.state;
    var sig = function (v) { return JSON.stringify(v); };
    var samePackets = keep && sig(state.packets) === sig(prev.packets);
    var sameCallouts = keep && sig(state.callouts) === sig(prev.callouts);
    if (!keep) {
      clock.clear();
      this._packetEls.forEach(function (n) { n.remove(); });
      this._packetEls = []; this._packetTweens = [];
    } else if (!samePackets) {
      (this._packetTweens || []).forEach(function (t) { t.dead = true; if (t.cancel) t.cancel(); });
      this._packetTweens = [];
    }
    if (!sameCallouts) {
      this._bubbleEls.forEach(function (n) { n.remove(); });
      this._bubbleEls = [];
    }
    var wasFocus = {};
    prev.focus.forEach(function (id) { wasFocus[id] = true; });

    var show = {}, ghost = {}, focus = {}, wasShown = {};
    state.show.forEach(function (id) { show[id] = true; });
    state.ghost.forEach(function (id) { ghost[id] = true; });
    state.focus.forEach(function (id) { focus[id] = true; });
    prev.show.forEach(function (id) { wasShown[id] = true; });

    var order = 0;
    Object.keys(this.objects).forEach(function (id) {
      var r = self.objects[id], on = !!show[id], was = !!wasShown[id];
      r.outer.classList.toggle('is-ghost', !!ghost[id]);
      r.outer.classList.toggle('is-focus', !!focus[id]);
      if (r.tag) { r.tag.classList.toggle('is-ghost', !!ghost[id]); r.tag.classList.toggle('is-focus', !!focus[id]); }
      if (on && !was && animated) {
        var delay = TL.objects + (order++) * TL.objectGap;
        setShown(r.outer, true);
        animate(clock, r.g, [{ opacity: 0, transform: 'translateY(-18px) scale(0.86)' }, { opacity: 1, transform: 'none' }], { duration: T.pop, delay: delay, easing: EASE_POP });
        if (r.tag) {
          setShown(r.tag, true);
          animate(clock, r.tagInner, [{ opacity: 0, transform: 'scale(0.8)' }, { opacity: 1, transform: 'none' }], { duration: T.enter, delay: delay + TL.tagAfter });
        }
      } else if (!on && was && animated) {
        var a = animate(clock, r.g, [{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(8px) scale(0.9)' }], { duration: 300, fill: 'both', easing: 'ease-in' });
        if (r.tag) setShown(r.tag, false);
        if (a) a.finished.then(function () { setShown(r.outer, false); a.cancel(); }, function () { setShown(r.outer, !!(self.state && self.state.show.indexOf(id) >= 0)); });
        else setShown(r.outer, false);
      } else {
        setShown(r.outer, on);
        if (r.tag) setShown(r.tag, on);
      }
      setShown(r.ring, on && !!focus[id]);
      if (on && focus[id] && animated && !(keep && wasFocus[id])) {
        animate(clock, r.ring, [{ opacity: 0, transform: 'scale(0.7)' }, { opacity: 1, transform: 'scale(1.06)', offset: 0.6 }, { opacity: 1, transform: 'none' }], { duration: 560, delay: was ? TL.ringMoved : TL.ring });
      }
      if (r.dot) {
        var st = C.STATUS_SHAPES[state.status[id]] ? state.status[id] : 'unknown';
        r.dot.setAttribute('d', C.STATUS_SHAPES[st]);
        r.dot.setAttribute('class', 'tag__status st-' + st);
        r.dotTitle.textContent = C.STATUS_WORDS[st];
      }
      var pal = C.PALETTES.indexOf(state.pal[id]) >= 0 ? state.pal[id] : r.def.pal;
      if (pal !== r.pal) { r.outer.classList.remove('pal-' + r.pal); r.outer.classList.add('pal-' + pal); r.pal = pal; }
      if (r.slots) self._slots(r, state.slots[id] || 0, animated);
    });

    var drawDelay = animated ? TL.lines : 0;
    Object.keys(this.edges).forEach(function (id) {
      var e = self.edges[id], mode = state.edges[id] || 'hidden', was = e.mode;
      e.g.setAttribute('class', e.base + ' is-' + mode);
      setShown(e.g, mode !== 'hidden');
      if (animated && mode === 'active' && was !== 'active') {
        animate(clock, e.path, [{ strokeDasharray: e.len + ' ' + e.len, strokeDashoffset: e.len }, { strokeDasharray: e.len + ' ' + e.len, strokeDashoffset: 0 }], { duration: T.draw, delay: drawDelay, easing: EASE_INOUT });
        animate(clock, e.head, [{ opacity: 0 }, { opacity: 1 }], { duration: 140, delay: drawDelay + T.draw - 80 });
      } else if (animated && mode !== 'hidden' && was === 'hidden') {
        animate(clock, e.g, [{ opacity: 0 }, { opacity: 1 }], { duration: 320, delay: 200 });
      }
      e.mode = mode;
    });

    // callouts: one small rectangular note per object, above it (or below its tag)
    (sameCallouts ? [] : state.callouts).forEach(function (c, i) {
      var r = self.objects[c.on]; if (!r) return;
      var w = C.calloutWidth(c.text);
      var x = r.c[0] + (c.dx || 0), y = (c.below && r.tagBox ? r.tagBox.y1 - 1 : r.box.y0 - 32) + (c.dy || 0);
      var outer = el('g', { transform: 'translate(' + r1(x) + ',' + r1(y) + ')', 'class': 'bubble pal-' + (C.PALETTES.indexOf(c.pal) >= 0 ? c.pal : 'sand') }, self.layers.bubbles);
      var g = el('g', { 'class': 'pop-center' }, outer);
      el('rect', { x: -w / 2 + 1.5, y: 2, width: w, height: 24, rx: 7, 'class': 'bubble__shadow' }, g);
      el('rect', { x: -w / 2, y: 0, width: w, height: 24, rx: 7, 'class': 'bubble__box' }, g);
      el('text', { x: 0, y: 16.6, 'text-anchor': 'middle', 'class': 'bubble__text' }, g).textContent = c.text;
      if (c.key) outer.setAttribute('data-key', c.key);
      self._bubbleEls.push(outer);
      if (animated && !keep) animate(clock, g, [{ opacity: 0, transform: 'translateY(6px) scale(0.9)' }, { opacity: 1, transform: 'none' }], { duration: T.enter, delay: TL.callout + i * TL.calloutGap, easing: EASE_POP });
    });

    // packets keep looping while the step is shown (never under reduced motion)
    if (!reducedMotion() && opts.packets !== false && !samePackets) {
      state.packets.forEach(function (p, i) {
        var tw = self.packet({ edge: p.edge, kind: p.kind, shape: p.shape, reverse: p.reverse, loop: p.loop !== false, gap: p.gap == null ? 900 : p.gap },
          keep ? i * TL.packetsStillGap : animated ? TL.packets + i * TL.packetGap : TL.packetsStill + i * TL.packetsStillGap);
        if (tw) self._packetTweens.push(tw);
      });
    }

    this.state = state;
    if (keep && sig([state.show, state.focus, state.near]) === sig([prev.show, prev.focus, prev.near]) && sameCallouts) return;
    this.refit(animated && !!prev.show.length);
  };

  Scene.prototype._slots = function (rec, n, animated) {
    var clock = this.clock;
    rec.slots.forEach(function (s, i) {
      var on = i < n, was = s.getAttribute('display') !== 'none';
      if (on === was) return;
      setShown(s, on);
      if (on && animated) animate(clock, s, [{ opacity: 0, transform: 'translateY(-12px)' }, { opacity: 1, transform: 'none' }], { duration: 260, delay: 60 * i, easing: EASE_POP });
    });
  };
  /* Shows `n` waiting places on a queue without re-rendering the scene. */
  Scene.prototype.setSlots = function (id, n, animated) {
    var r = this.objects[id];
    if (r && r.slots) this._slots(r, n, animated && !reducedMotion());
  };
  /* Changes the text of a callout that was given a `key`. */
  Scene.prototype.setCallout = function (key, text) {
    var found = null;
    this._bubbleEls.forEach(function (n) { if (n.getAttribute('data-key') === key) found = n; });
    var t = found && found.querySelector('text');
    if (t) t.textContent = text;
  };

  /* One packet on an edge: an envelope for mail, a dot for a lookup.
     p: { edge, kind, shape: 'dot', loop, reverse, dur, gap, done } */
  Scene.prototype.packet = function (p, delay) {
    var e = this.edges[p.edge];
    if (!e || reducedMotion()) return null;
    var outer = el('g', { 'class': 'packet packet--' + (p.kind || 'mail'), display: 'none' }, this.layers.packets);
    if (p.shape === 'dot') {
      el('circle', { r: 5, 'class': 'packet__body' }, outer);
    } else {
      el('rect', { x: -6.5, y: -3, width: 16, height: 11, rx: 2.5, 'class': 'packet__shadow' }, outer);
      el('rect', { x: -8, y: -5.5, width: 16, height: 11, rx: 2.5, 'class': 'packet__body' }, outer);
      el('path', { d: 'M-8,-4.5l8,5.5 8,-5.5', 'class': 'packet__flap' }, outer);
    }
    var list = this._packetEls;
    list.push(outer);
    var len = e.len, drop = function () { outer.remove(); var i = list.indexOf(outer); if (i >= 0) list.splice(i, 1); };
    var place = function (k) {
      var pt = e.path.getPointAtLength(len * (p.reverse ? 1 - k : k));
      outer.setAttribute('transform', 'translate(' + r1(pt.x) + ',' + r1(pt.y) + ')');
      outer.setAttribute('opacity', r1(Math.max(0, Math.min(1, k / 0.08, (1 - k) / 0.08))));
      outer.removeAttribute('display');
    };
    return this.clock.tween({
      dur: p.dur || C.travelTime(len), delay: delay || 0, ease: C.easeInOut, loop: !!p.loop, gap: p.gap == null ? 500 : p.gap,
      update: place,
      done: function () { drop(); if (p.done) p.done(); },
      cancel: drop
    });
  };
  /* Stops everything the scene started and stops watching the element's size. */
  Scene.prototype.destroy = function () {
    this.dead = true;
    this.clock.clear();
    if (this._ro) this._ro.disconnect();
  };

  // --- numbers that tick -----------------------------------------------------------------
  function tick(clock, node, from, to, format, dur) {
    format = format || function (v) { return String(Math.round(v)); };
    if (reducedMotion() || from === to || from == null) { node.textContent = format(to); return null; }
    return clock.tween({
      dur: dur || 700, ease: C.easeOut,
      update: function (k) { node.textContent = format(from + (to - from) * k); },
      cancel: function () { node.textContent = format(to); }
    });
  }

  /* Metric tiles above the stage. spec: [{ key, label, tone, format }];
     set({ key: number | string | null }, animate): a changed number ticks and its tile
     flashes once. */
  function Tiles(root, spec, clock) {
    this.root = root; this.clock = clock; this.values = {}; this.nodes = {};
    var self = this;
    root.textContent = '';
    spec.forEach(function (s) {
      var d = html('div', 'tile' + (s.tone ? ' tile--' + s.tone : ''), null, root);
      html('span', 'tile__label', s.label, d);
      self.nodes[s.key] = { tile: d, value: html('span', 'tile__value', '–', d), spec: s };
    });
  }
  Tiles.prototype.set = function (values, animated) {
    var self = this;
    Object.keys(this.nodes).forEach(function (key) {
      var n = self.nodes[key], to = values[key], from = self.values[key];
      var fmt = typeof n.spec.format === 'function' ? n.spec.format : function (v) { return C.formatValue(n.spec.format, v); };
      if (to == null) { n.value.textContent = '–'; self.values[key] = null; return; }
      if (typeof to === 'number' && typeof from === 'number' && animated) tick(self.clock, n.value, from, to, fmt, 700);
      else n.value.textContent = typeof to === 'number' ? fmt(to) : String(to);
      if (animated && from !== to && !reducedMotion()) {
        n.tile.classList.remove('is-changed');
        void n.tile.offsetWidth;
        n.tile.classList.add('is-changed');
      }
      self.values[key] = to;
    });
  };

  // --- the step controller ---------------------------------------------------------------
  /* Back / Next / Replay / Pause, the rail, the keys (← → Home End R Space F) and the
     location hash.
     opts: { steps: [{ short, title, tone }], rail, panel, back, next, replay, pause,
             overview, count, stage, clock, scene, hashKey,
             renderPanel(i, panel)  fills the (emptied) step panel,
             onStep(i, from, animate, replay)  draws the step } */
  function Stepper(opts) {
    this.o = opts; this.i = -1; this.clock = opts.clock; this.disabled = false;
    var self = this;
    this.buildRail();
    this._listen(opts.back, 'click', function () { self.go(self.i - 1); });
    this._listen(opts.next, 'click', function () { self.go(self.i + 1 >= self.o.steps.length ? 0 : self.i + 1); });
    this._listen(opts.replay, 'click', function () { self.replay(); });
    this._listen(opts.pause, 'click', function () { self.togglePause(); });
    if (opts.overview && opts.scene) {
      opts.scene.onFollow = function (on) { opts.overview.setAttribute('aria-pressed', String(on)); };
      this._listen(opts.overview, 'click', function () {
        opts.scene.followMode = !opts.scene.following;
        opts.scene.refit(true);
      });
    }
    this._onKey = function (ev) {
      if (self.disabled || ev.defaultPrevented) return;
      if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
      var t = ev.target, tag = t && t.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (t && t.isContentEditable)) return;
      if (document.documentElement.classList.contains('has-overlay')) return;
      if (ev.key === 'ArrowRight') { self.go(self.i + 1); ev.preventDefault(); }
      else if (ev.key === 'ArrowLeft') { self.go(self.i - 1); ev.preventDefault(); }
      else if (ev.key === 'r' || ev.key === 'R') { self.replay(); }
      else if ((ev.key === 'f' || ev.key === 'F') && self.o.overview) { self.o.overview.click(); }
      else if (ev.key === ' ' && tag !== 'BUTTON' && tag !== 'A' && tag !== 'SUMMARY') { self.togglePause(); ev.preventDefault(); }
      else if (ev.key === 'Home') { self.go(0); ev.preventDefault(); }
      else if (ev.key === 'End') { self.go(self.o.steps.length - 1); ev.preventDefault(); }
    };
    document.addEventListener('keydown', this._onKey);
  }
  Stepper.prototype._listen = function (node, type, fn) { if (node) node.addEventListener(type, fn); };
  Stepper.prototype.buildRail = function () {
    var self = this, rail = this.o.rail;
    rail.textContent = '';
    rail.classList.toggle('rail--dense', this.o.steps.length > 10);
    this.o.steps.forEach(function (s, i) {
      var li = html('li', 'rail__item' + (s.tone ? ' rail__item--' + s.tone : ''), null, rail);
      var b = html('button', 'rail__step', null, li);
      b.type = 'button';
      b.setAttribute('aria-label', 'Step ' + (i + 1) + ': ' + s.title);
      html('span', 'rail__num', String(i + 1), b);
      html('span', 'rail__label', s.short || s.title, b);
      b.addEventListener('click', function () { self.go(i); });
    });
  };
  Stepper.prototype.setSteps = function (steps) { this.o.steps = steps; this.i = -1; this.buildRail(); };
  /* opts: { instant: no animation, force: also when it is the current step, silent: keep the hash } */
  Stepper.prototype.go = function (i, opts) {
    var n = this.o.steps.length;
    if (i < 0 || i >= n) return;
    var from = this.i;
    if (i === from && !(opts && opts.force)) return;
    var animated = !(opts && opts.instant);
    this.i = i;
    if (this.clock.paused) this.setPaused(false);
    this.paint(animated);
    this.o.onStep(i, from, animated, false);
    if (this.o.hashKey && !(opts && opts.silent)) {
      try { history.replaceState(null, '', '#' + this.o.hashKey + '=' + (i + 1)); } catch (e) { /* not allowed here */ }
    }
  };
  Stepper.prototype.paint = function (animated) {
    var i = this.i, o = this.o, n = o.steps.length;
    [].forEach.call(o.rail.children, function (li, k) {
      li.classList.toggle('is-done', k < i);
      li.classList.toggle('is-current', k === i);
      var b = li.firstChild;
      if (k === i) b.setAttribute('aria-current', 'step'); else b.removeAttribute('aria-current');
    });
    if (o.count) o.count.textContent = 'Step ' + (i + 1) + ' of ' + n;
    if (o.back) o.back.disabled = i === 0;
    var nextText = o.next && o.next.querySelector('.button__label');
    if (nextText) nextText.textContent = C.nextLabel(o.steps, i);
    o.panel.textContent = '';
    o.renderPanel(i, o.panel);
    o.panel.classList.remove('is-entering');
    if (animated && !reducedMotion()) {
      void o.panel.offsetWidth;
      o.panel.classList.add('is-entering');
    }
    var cur = o.rail.children[i];
    if (cur && o.rail.scrollWidth > o.rail.clientWidth) {
      o.rail.scrollLeft = cur.offsetLeft - o.rail.clientWidth / 2 + cur.clientWidth / 2;
    }
  };
  /* Snaps back to the previous step's state and plays the current step again. */
  Stepper.prototype.replay = function () {
    if (this.i < 0) return;
    if (this.clock.paused) this.setPaused(false);
    this.o.onStep(this.i, this.i - 1, true, true);
    this.paint(true);
  };
  Stepper.prototype.setPaused = function (p) {
    this.clock.setPaused(p);
    var b = this.o.pause;
    if (b) {
      b.setAttribute('aria-pressed', p ? 'true' : 'false');
      var label = b.querySelector('.button__label');
      if (label) label.textContent = p ? 'Resume' : 'Pause';
    }
    if (this.o.stage) this.o.stage.classList.toggle('is-paused', p);
  };
  Stepper.prototype.togglePause = function () { this.setPaused(!this.clock.paused); };
  Stepper.prototype.fromHash = function () {
    this.go(C.stepFromHash(location.hash, this.o.hashKey, this.o.steps.length), { instant: true, force: true, silent: true });
  };
  Stepper.prototype.destroy = function () { document.removeEventListener('keydown', this._onKey); };

  // --- a single-series line chart with a hover readout --------------------------------------
  /* svg: an <svg class="spark__chart">; points: [[t, v], …];
     opts: { max, upTo, step, guide, timeLabel(t) } */
  function sparkline(svg, points, opts) {
    opts = opts || {};
    svg.textContent = '';
    if (!points || !points.length) return;
    var g = C.sparkGeometry(points, opts);
    svg.setAttribute('viewBox', '0 0 ' + g.width + ' ' + g.height);
    el('path', { d: g.base, 'class': 'spark__base' }, svg);
    if (g.guide) el('path', { d: g.guide, 'class': 'spark__guide' }, svg);
    el('path', { d: g.area, 'class': 'spark__area' }, svg);
    el('path', { d: g.line, 'class': 'spark__line' }, svg);
    el('circle', { cx: r1(g.x(g.last[0])), cy: r1(g.y(g.last[1])), r: 4, 'class': 'spark__dot' }, svg);
    var label = el('text', { x: r1(g.x(g.last[0]) + 8), y: r1(Math.max(11, g.y(g.last[1]) + 4)), 'class': 'spark__value' }, svg);
    label.textContent = String(g.last[1]);
    var hit = el('rect', { x: 0, y: 0, width: g.width, height: g.height, 'class': 'spark__hit' }, svg);
    var mark = el('circle', { r: 3.5, 'class': 'spark__probe', display: 'none' }, svg);
    var tip = el('text', { y: 9, 'class': 'spark__tip', display: 'none' }, svg);
    hit.addEventListener('pointermove', function (ev) {
      var box = svg.getBoundingClientRect(), best = C.nearestPoint(g, (ev.clientX - box.left) / box.width * g.width);
      mark.setAttribute('cx', r1(g.x(best[0]))); mark.setAttribute('cy', r1(g.y(best[1])));
      tip.textContent = (opts.timeLabel ? opts.timeLabel(best[0]) : best[0]) + ' · ' + best[1];
      var anchorEnd = g.x(best[0]) > g.width / 2;
      tip.setAttribute('x', r1(g.x(best[0]) + (anchorEnd ? -6 : 6)));
      tip.setAttribute('text-anchor', anchorEnd ? 'end' : 'start');
      mark.removeAttribute('display'); tip.removeAttribute('display'); label.setAttribute('display', 'none');
    });
    hit.addEventListener('pointerleave', function () {
      mark.setAttribute('display', 'none'); tip.setAttribute('display', 'none'); label.removeAttribute('display');
    });
  }

  window.ALC = window.ALC || {};
  window.ALC.core = C;
  window.ALC.Scene = Scene;
  window.ALC.Stepper = Stepper;
  window.ALC.Clock = C.Clock;
  window.ALC.Tiles = Tiles;
  window.ALC.tick = tick;
  window.ALC.sparkline = sparkline;
  window.ALC.reducedMotion = reducedMotion;
  window.ALC.icons = Object.keys(ICONS);
  window.ALC.html = html;
})();
