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
    if (s.changes && s.changes.length) {
      var section = html('div', 'stepper__section', null, panel);
      html('span', 'caps', 'What changed', section);
      var list = html('ul', 'changes', null, section);
      s.changes.forEach(function (c) {
        var li = html('li', null, null, list);
        var mark = c.mark === '-' ? 'minus' : c.mark === '=' ? 'same' : 'plus';
        var m = html('span', 'changes__mark changes__mark--' + mark, c.mark === '-' ? '−' : c.mark === '=' ? '~' : '+', li);
        m.setAttribute('aria-hidden', 'true');
        var body = html('span', null, null, li);
        html('span', 'changes__field', c.field + ': ', body);
        if (c.old) { html('span', 'changes__old', c.old, body); body.appendChild(document.createTextNode(' → ')); }
        body.appendChild(document.createTextNode(c['new'] || 'cleared'));
      });
    }
    if (s.note) {
      var note = html('div', 'note tone-' + (s.note.tone || 'sand'), null, panel);
      html('span', 'note__icon', '!', note).setAttribute('aria-hidden', 'true');
      var words = html('div', null, null, note);
      html('span', 'note__label', s.note.label, words);
      html('p', null, s.note.text, words);
    }
  }

  /* Builds a step-through inside `root` from `doc`. Returns { scene, stepper, tiles, clock }
     or null when the document cannot be drawn (the page then keeps its plain step list). */
  function mount(root, doc) {
    var svg = role(root, 'scene'), rail = role(root, 'rail'), panel = role(root, 'panel');
    if (!svg || !rail || !panel || C.problems(doc).length || !(doc.steps || []).length) return null;
    var stage = role(root, 'stage'), options = doc.options || {};
    var clock = new A.Clock();
    var scene = new A.Scene(svg, { objects: doc.objects, edges: doc.edges || [], clock: clock, maxZoom: options.maxZoom || 1.25, pad: 30, inset: { top: 64, bottom: 30 } });
    var tileRoot = role(root, 'tiles');
    var tiles = tileRoot ? new A.Tiles(tileRoot, doc.tiles || [], clock) : null;
    var steps = doc.steps;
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
    return { scene: scene, stepper: stepper, tiles: tiles, clock: clock };
  }

  A.mountStepthrough = mount;
  A.renderStepPanel = renderPanel;

  var island = document.querySelector('script[type="application/json"][data-stepthrough]');
  var root = document.getElementById('main');
  if (island && root) {
    var doc = null;
    try { doc = JSON.parse(island.textContent); } catch (e) { doc = null; }
    if (doc) A.page = mount(root, doc);
  }
})();
