/* A step-through page: reads a scene document (src/alc/web/scene.py) from the page's JSON
   data block and plays it with the scene kit (scene.js): the stage, the metric tiles, the
   step rail, the step panel, Back / Next / Replay / Pause and the keys.

   The markup comes from templates/components/stage.html; this script finds its parts by
   their `data-role`. Every string of the document is written with textContent, so a
   document can never inject markup. */
(function () {
  'use strict';

  var A = window.ALC, C = A.core, html = A.html;

  function role(root, name) { return root.querySelector('[data-role="' + name + '"]'); }

  /* Fills the step panel for step i: number and kind, title, sentences, facts, what
     changed, a note. */
  function renderPanel(steps, i, panel) {
    var s = steps[i];
    var top = html('div', 'stepper__top', null, panel);
    html('span', 'caps', 'Step ' + (i + 1) + ' / ' + steps.length, top);
    if (s.kind) html('span', 'chip chip--caps chip--' + (s.kind_tone || 'sand'), s.kind, top);
    html('h2', 'stepper__title', s.title, panel);
    (s.text || []).forEach(function (t) { html('p', 'stepper__text', t, panel); });
    if (s.facts && s.facts.length) {
      var facts = html('ul', 'facts', null, panel);
      s.facts.forEach(function (f) {
        var li = html('li', null, null, facts);
        html('span', 'facts__key', f[0], li);
        html('span', null, f[1], li);
      });
    }
    var notes = (s.note ? [s.note] : []).concat(s.notes || []);
    notes.forEach(function (n) {
      var note = html('div', 'note tone-' + (n.tone || 'sand'), null, panel);
      html('span', 'note__icon', n.mark || '!', note).setAttribute('aria-hidden', 'true');
      var words = html('div', null, null, note);
      var label = html('span', 'note__label', n.label, words);
      if (n.chip) { label.appendChild(document.createTextNode(' ')); html('span', 'chip chip--tag chip--' + (n.tone || 'sand'), n.chip, label); }
      if (n.simulated) { label.appendChild(document.createTextNode(' ')); html('span', 'chip chip--tag chip--amber', 'Simulated', label); }
      html('p', null, n.text, words);
    });
    if ((s.changes && s.changes.length) || s.unchanged) {
      var section = html('div', 'stepper__section', null, panel);
      html('span', 'caps', s.changes_label || 'What changed', section);
      if (s.changes && s.changes.length) {
        var list = html('ul', 'changes', null, section);
        s.changes.forEach(function (c) {
          var li = html('li', null, null, list);
          var mark = c.mark === '-' ? 'minus' : c.mark === '=' ? 'same' : 'plus';
          var m = html('span', 'changes__mark changes__mark--' + mark, c.mark === '-' ? '−' : c.mark === '=' ? '~' : '+', li);
          m.setAttribute('aria-hidden', 'true');
          var body = html('span', null, null, li);
          html('span', 'changes__field', c.field + ': ', body);
          if (c.old) { html('span', 'changes__old', c.old, body); body.appendChild(document.createTextNode(' → ')); }
          html('strong', null, c['new'] || 'cleared', body);
        });
      }
      if (s.unchanged) html('p', 'muted', s.unchanged, section);
    }
    if (s.links && s.links.length) {
      var row = html('p', 'stepper__links', null, panel);
      s.links.forEach(function (l) {
        if (typeof l.href !== 'string' || l.href.charAt(0) !== '/' || l.href.charAt(1) === '/') return;
        html('a', 'button button--sm', l.label, row).setAttribute('href', l.href);
      });
    }
  }

  /* A scene without steps (a live view): one state, refreshed through data. */
  function mountLive(root, doc, svg) {
    var stage = role(root, 'stage'), options = doc.options || {};
    var clock = new A.Clock();
    var scene = new A.Scene(svg, { objects: doc.objects, edges: doc.edges || [], clock: clock, maxZoom: options.maxZoom || 1.25, pad: 30, inset: { top: 64, bottom: 30 } });
    var tileRoot = role(root, 'tiles');
    var tiles = tileRoot ? new A.Tiles(tileRoot, doc.tiles || [], clock) : null;
    scene.render(doc.state, { animate: false });
    if (tiles) tiles.set(doc.tileValues || {}, false);
    var pause = role(root, 'pause');
    function setPaused(p) {
      clock.setPaused(p);
      if (pause) {
        pause.setAttribute('aria-pressed', p ? 'true' : 'false');
        var label = pause.querySelector('.button__label');
        if (label) label.textContent = p ? 'Resume' : 'Pause';
      }
      if (stage) stage.classList.toggle('is-paused', p);
    }
    if (pause) pause.addEventListener('click', function () { setPaused(!clock.paused); });
    document.addEventListener('keydown', function (ev) {
      if (ev.defaultPrevented || ev.metaKey || ev.ctrlKey || ev.altKey || ev.key !== ' ') return;
      var t = ev.target, tag = t && t.tagName;
      if (/^(INPUT|TEXTAREA|SELECT|BUTTON|A|SUMMARY)$/.test(tag || '') || (t && t.isContentEditable)) return;
      if (document.documentElement.classList.contains('has-overlay')) return;
      setPaused(!clock.paused); ev.preventDefault();
    });
    var enlarge = role(root, 'enlarge');   // phones: the whole map small, or readable and scrolling
    if (enlarge && stage) enlarge.addEventListener('click', function () {
      var on = !stage.classList.contains('is-enlarged');
      stage.classList.toggle('is-enlarged', on);
      enlarge.setAttribute('aria-pressed', on ? 'true' : 'false');
      scene.refit(false);
    });
    if (stage) stage.classList.add('is-ready');
    return {
      scene: scene, tiles: tiles, clock: clock, stepper: null,
      update: function (u) {
        if (u.state) scene.render(u.state, { animate: true, keep: true });
        if (tiles && u.tiles) tiles.set(u.tiles, true);
        (u.once || []).forEach(function (p, i) { scene.packet({ edge: p.edge, kind: p.kind, shape: p.shape, reverse: p.reverse }, i * 300); });
      }
    };
  }

  /* Builds a step-through inside `root` from `doc`. Returns { scene, stepper, tiles, clock }
     or null when the document cannot be drawn (the page then keeps its plain step list). */
  function mount(root, doc) {
    var svg = role(root, 'scene'), rail = role(root, 'rail'), panel = role(root, 'panel');
    if (!svg || C.problems(doc).length) return null;
    if (doc.state && !(doc.steps || []).length) return mountLive(root, doc, svg);
    if (!rail || !panel || !(doc.steps || []).length) return null;
    var stage = role(root, 'stage'), options = doc.options || {};
    var clock = new A.Clock();
    var scene = new A.Scene(svg, { objects: doc.objects, edges: doc.edges || [], clock: clock, maxZoom: options.maxZoom || 1.25, pad: 30, followBelow: options.followBelow, inset: { top: 64, bottom: 30 } });
    var tileRoot = role(root, 'tiles');
    var tiles = tileRoot ? new A.Tiles(tileRoot, doc.tiles || [], clock) : null;
    var steps = doc.steps;
    /* A live refresh brought the steps again (a run that grew, statuses that changed).
       The person keeps their place; someone watching the newest step follows to the new
       newest one. Nothing that is already moving restarts. */
    function update(u) {
      if (!u.steps || !u.steps.length) return;
      var i = stepper.i, grew = u.steps.length !== steps.length;
      var atEnd = i === steps.length - 1, before = JSON.stringify(steps[i] || null);
      steps = u.steps;
      stepper.o.steps = steps;
      if (grew) {
        stepper.buildRail();
        if (atEnd && !clock.paused) { stepper.i = Math.min(i, steps.length - 1); stepper.go(steps.length - 1, { silent: true }); return; }
        stepper.i = Math.min(i, steps.length - 1);
        stepper.paint(false);
      } else if (JSON.stringify(steps[i]) !== before) {
        stepper.paint(false);
      }
      scene.render(steps[stepper.i].state, { animate: true, keep: true });
      if (tiles) tiles.set(steps[stepper.i].tiles || {}, true);
    }
    var stepper = new A.Stepper({
      steps: steps, clock: clock, scene: scene, stage: stage, hashKey: options.hashKey || 'step',
      rail: rail, panel: panel, count: role(root, 'count'),
      back: role(root, 'back'), next: role(root, 'next'), replay: role(root, 'replay'), pause: role(root, 'pause'), overview: role(root, 'overview'),
      renderPanel: function (i, node) { renderPanel(steps, i, node); },
      onStep: function (i, from, animated, replay) {
        if (replay) {   // snap to the state before this step, then play the step again
          scene.render(i > 0 ? steps[i - 1].state : null, { animate: false, packets: false });
          if (tiles && i > 0) tiles.set(steps[i - 1].tiles || {}, false);
        }
        scene.render(steps[i].state, { animate: animated });
        if (tiles) tiles.set(steps[i].tiles || {}, animated);
      }
    });
    if (stage) stage.classList.add('is-ready');
    stepper.fromHash();
    return { scene: scene, stepper: stepper, tiles: tiles, clock: clock, update: update };
  }

  A.mountStepthrough = mount;
  A.renderStepPanel = renderPanel;

  var island = document.querySelector('script[type="application/json"][data-stepthrough]');
  var root = document.getElementById('main');
  if (island && root) {
    var doc = null;
    try { doc = JSON.parse(island.textContent); } catch (e) { doc = null; }
    if (doc) A.page = mount(root, doc);
    if (!A.page) { var plain = role(root, 'panel'); if (plain) plain.classList.add('is-plain'); }
  }

  /* Live refresh: htmx swaps a hidden element whose text is JSON (not a <script>: htmx
     removes scripts from what it swaps in) into the element with data-role="live";
     the page's scene is then updated through that data, never by replacing the SVG. */
  document.addEventListener('htmx:afterSwap', function (ev) {
    var target = ev.detail && ev.detail.target;
    if (!target || target.getAttribute('data-role') !== 'live' || !A.page || !A.page.update) return;
    var block = target.querySelector('[data-scene-update]');
    if (!block) return;
    var u = null;
    try { u = JSON.parse(block.textContent); } catch (e) { u = null; }
    if (u) {
      A.page.update(u);
      document.dispatchEvent(new CustomEvent('alc:scene-update', { detail: u }));
    }
  });
})();
