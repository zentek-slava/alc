/* The Scaling demo (templates/architecture_scaling.html): the two charts under the stage,
   and, after real burst mail was sent, moving on to the step whose stage is observed.

   The page's data block (#scaling-data) holds { series, live, phase }:
   series  { depth: [[t, v], …], replicas: [[t, v], …], times: [t per step], max_depth,
             max_replicas, floor } — the recorded sequence, or the observed samples;
   live    the numbers are observed (a live refresh then brings new series and phase);
   phase   the step (0-based) the observed numbers correspond to. */
(function () {
  'use strict';
  var A = window.ALC, page = A && A.page;
  var block = document.getElementById('scaling-data');
  var depth = document.getElementById('spark-depth'), replicas = document.getElementById('spark-replicas');
  if (!page || !page.stepper || !block || !depth || !replicas) return;
  var data = null;
  try { data = JSON.parse(block.textContent); } catch (e) { data = null; }
  if (!data || !data.series) return;
  var series = data.series, phase = data.phase;

  function clockLabel(t) {
    t = Math.round(t);
    return t < 60 ? t + ' s' : Math.floor(t / 60) + ' min' + (t % 60 ? ' ' + (t % 60) + ' s' : '');
  }
  function draw() {
    var upTo = data.live || !series.times ? null : series.times[Math.max(0, page.stepper.i)];
    A.sparkline(depth, series.depth, { width: Math.max(280, depth.clientWidth), height: 52, max: Math.max(1, series.max_depth), upTo: upTo, timeLabel: clockLabel });
    A.sparkline(replicas, series.replicas, { width: Math.max(280, replicas.clientWidth), height: 52, max: series.max_replicas + 0.5, upTo: upTo, step: true, guide: series.floor, timeLabel: clockLabel });
  }

  /* The burst controls belong to step 2 ("Send a burst"): shown there, out of the way
     elsewhere. Without this script they are always shown. */
  var burst = document.getElementById('burst');
  function tools() { if (burst) burst.hidden = page.stepper.i !== 1; }

  var onStep = page.stepper.o.onStep;
  page.stepper.o.onStep = function () { onStep.apply(this, arguments); draw(); tools(); };
  draw(); tools();
  window.addEventListener('resize', draw);

  if (!data.live) return;
  if (phase != null && phase > page.stepper.i) page.stepper.go(phase, { silent: true });
  document.addEventListener('alc:scene-update', function (ev) {
    var u = ev.detail || {};
    if (u.series) { series = u.series; draw(); }
    // move on only when what is observed moved on; Back and Next stay with the person
    if (u.phase != null && phase != null && u.phase > phase && u.phase > page.stepper.i && !page.clock.paused) {
      page.stepper.go(u.phase, { silent: true });
    }
    if (u.phase != null) phase = u.phase;
  });
})();
