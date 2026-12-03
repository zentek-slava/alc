// Unit tests for the scene kit's geometry, layout and clock (static/js/scene-core.js).
// No build step, no dependencies: `node --test tests/js` (tests/test_js.py runs it with
// the Python suite when Node is installed).
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const C = require(path.join(__dirname, '../../src/alc/web/static/js/scene-core.js'));

const near = (a, b, eps = 0.01) => assert.ok(Math.abs(a - b) <= eps, `${a} is not close to ${b}`);

test('the projection is true 30° isometric: x runs down-right, y down-left', () => {
  assert.deepEqual(C.project(0, 0), [0, 0]);
  const [x1, y1] = C.project(1, 0);
  near(x1, 38.1, 0.05); near(y1, 22);
  const [x2, y2] = C.project(0, 1);
  near(x2, -38.1, 0.05); near(y2, 22);
  near(Math.hypot(x1, y1), C.U);                 // one grid unit is 44px along an axis
  near(Math.atan2(y1, x1) * 180 / Math.PI, 30);
  assert.deepEqual(C.project(2, 2, 10), [0, 78]); // height is plain screen pixels upward
});

test('roundPath closes a polygon and leaves the ends of a polyline sharp', () => {
  const square = C.roundPath([[0, 0], [10, 0], [10, 10], [0, 10]], 2, true);
  assert.match(square, /^M0,2Q0,0 2,0L8,0Q10,0 10,2/);
  assert.ok(square.endsWith('Z'));
  const line = C.roundPath([[0, 0], [10, 0], [10, 10]], 3, false);
  assert.equal(line, 'M0,0L7,0Q10,0 10,3L10,10');
  // the radius never exceeds half a segment
  assert.equal(C.roundPath([[0, 0], [2, 0], [2, 2]], 50, false), 'M0,0L1,0Q2,0 2,1L2,2');
});

test('a label longer than 12 characters breaks once at the space nearest the middle', () => {
  assert.deepEqual(C.splitLabel('Poller'), ['Poller']);
  assert.deepEqual(C.splitLabel('PostgreSQL 17'), ['PostgreSQL', '17']);
  assert.deepEqual(C.splitLabel('Awaiting Confirmation'), ['Awaiting', 'Confirmation']);
  assert.deepEqual(C.splitLabel('Check the service point'), ['Check the', 'service point']);
  assert.deepEqual(C.splitLabel('Nichtumbrechbareswort'), ['Nichtumbrechbareswort']);
});

test('a tag is sized from its character count and grows for marks and a status shape', () => {
  const plain = C.tagLayout('Poller', 0, false);
  assert.equal(plain.height, 24);
  assert.equal(plain.width, Math.round(6 * C.CHAR_W + 22));
  const two = C.tagLayout('Awaiting Confirmation', 0, false);
  assert.equal(two.height, 40);
  assert.equal(two.width, Math.round(12 * C.CHAR_W + 22));  // the longer line decides
  assert.equal(C.tagLayout('Poller', 2, false).width, Math.round(6 * C.CHAR_W + 2 * 11 + 4 + 22));
  assert.equal(C.tagLayout('Poller', 0, true).width, Math.round(6 * C.CHAR_W + 15 + 22));
});

test('objects get their kind\'s defaults; unknown kinds and palettes fall back', () => {
  const box = C.withDefaults({ id: 'a', kind: 'box', x: 1, y: 2 });
  assert.deepEqual([box.a, box.b, box.h, box.pal], [0.78, 0.78, 40, 'sand']);
  const custom = C.withDefaults({ id: 'w', kind: 'pad', x: 0, y: 0, a: 1.2, b: 1.2, h: 6, pal: 'paper' });
  assert.deepEqual([custom.a, custom.h, custom.pal], [1.2, 6, 'paper']);
  const odd = C.withDefaults({ id: 'o', kind: 'hexagon', x: 0, y: 0, pal: 'pink', a: null });
  assert.deepEqual([odd.kind, odd.pal, odd.a], ['box', 'sand', 0.78]);
});

test('objects are painted back to front, a lifted tile after the pad it stands on', () => {
  const order = C.paintOrder([
    { id: 'front', x: 5, y: 5 }, { id: 'tile', x: 2, y: 2, lift: 6 }, { id: 'pad', x: 2, y: 2 }, { id: 'back', x: 0, y: 0 }
  ]).map((o) => o.id);
  assert.deepEqual(order, ['back', 'pad', 'tile', 'front']);
});

test('an edge is trimmed at both objects and keeps its corners', () => {
  const a = C.withDefaults({ kind: 'box', x: 0, y: 0 }), b = C.withDefaults({ kind: 'external', x: 4, y: -3 });
  const r = C.route(a, b, [[4, 0]]);
  assert.equal(r.length, 3);
  near(r[0][0], 0.78 + 0.24); assert.equal(r[0][1], 0);        // leaves the box along x
  assert.deepEqual(r[1], [4, 0]);
  assert.equal(r[2][0], 4); near(r[2][1], -3 + 0.6 + 0.5);      // stops before the platform, along y
  assert.ok(C.onAxes(r));
  assert.ok(!C.onAxes([[0, 0], [1, 1]]));
  // the cylinder gets a little more room
  near(C.clearance(C.withDefaults({ kind: 'cyl' }), true), 0.74 + 0.24 + 0.12);
});

test('the arrowhead points along the last segment', () => {
  near(C.headAngle([[0, 0], [10, 0]]), 0);
  near(C.headAngle([[0, 0], [0, 10]]), 90);
  near(C.headAngle([[0, 0], [10, 0], [10, -10]]), -90);
});

test('extents cover the object, taller for what stands on a platform or is lifted', () => {
  const box = C.extent(C.withDefaults({ kind: 'box', x: 0, y: 0 }));
  assert.deepEqual(box.c, [0, 0]);
  near(box.footY, (0.78 + 0.78) * C.CY);
  assert.ok(box.box.x0 < 0 && box.box.x1 > 0 && box.box.y0 < -40 && box.box.y1 > box.footY);
  const ext = C.extent(C.withDefaults({ kind: 'external', x: 0, y: 0 }));
  assert.ok(ext.box.x1 - ext.box.x0 > 2 * (0.6 + 0.6) * C.CX);  // the platform is wider than the block
  const lifted = C.extent(C.withDefaults({ kind: 'tile', x: 0, y: 0, lift: 6 }));
  const ground = C.extent(C.withDefaults({ kind: 'tile', x: 0, y: 0 }));
  near(ground.box.y0 - lifted.box.y0, 6);
});

test('the camera frames the whole scene when it stays readable', () => {
  const fit = C.fitView({ bbox: { x0: 0, y0: 0, x1: 400, y1: 200 }, width: 1000, height: 600, top: 60, bottom: 30, pad: 30, maxZoom: 1.25 });
  assert.equal(fit.following, false);
  assert.equal(fit.scale, 1.25);                         // never zooms in past maxZoom
  const [x, y, w, h] = fit.view;
  near(w, 1000 / 1.25); near(h, 600 / 1.25);
  near(x + w / 2, 200);                                  // centred horizontally
  near(y + h / 2, 100 - ((60 - 30) / 2) / 1.25);         // shifted for the tiles above and the legend below
});

test('a scene that would be unreadably small is followed step by step instead', () => {
  const o = { bbox: { x0: 0, y0: 0, x1: 2400, y1: 900 }, near: { x0: 1000, y0: 300, x1: 1300, y1: 520 }, width: 360, height: 420, top: 60, bottom: 30, pad: 30, maxZoom: 1.25 };
  const fit = C.fitView(o);
  assert.equal(fit.following, true);
  assert.ok(fit.scale >= 0.72);                          // labels stay readable
  near(fit.view[0] + fit.view[2] / 2, 1150);             // framed on the current step
  // the person can ask for the whole map, or for following on a large stage
  assert.equal(C.fitView(Object.assign({}, o, { followMode: false })).following, false);
  const big = Object.assign({}, o, { width: 1800, height: 900 });
  assert.equal(C.fitView(big).following, false);
  assert.equal(C.fitView(Object.assign({}, big, { followMode: true })).following, true);
  // nothing to follow: the whole map, however small
  assert.equal(C.fitView(Object.assign({}, o, { near: null })).following, false);
});

test('the camera glides between two views', () => {
  assert.deepEqual(C.lerpView([0, 0, 100, 50], [10, 20, 200, 100], 0.5), [5, 10, 150, 75]);
  assert.equal(C.easeInOut(0), 0); assert.equal(C.easeInOut(1), 1); assert.equal(C.easeInOut(0.5), 0.5);
  assert.equal(C.easeOut(1), 1);
});

test('a packet\'s travel time follows the line length within 0.7 to 2.2 seconds', () => {
  assert.equal(C.travelTime(10), 700);
  assert.equal(C.travelTime(300), 1500);
  assert.equal(C.travelTime(5000), 2200);
});

function fakeFrames() {
  const queue = [];
  let t = 0;
  return {
    raf: (f) => { queue.push(f); return queue.length; },
    step: (ms) => { t += ms; const f = queue.shift(); if (f) f(t); },
    pending: () => queue.length
  };
}

test('the clock runs tweens to their end and then stops asking for frames', () => {
  const frames = fakeFrames(), clock = new C.Clock({ raf: frames.raf });
  const seen = []; let done = false;
  clock.tween({ dur: 100, ease: C.linear, update: (k) => seen.push(k), done: () => { done = true; } });
  frames.step(0);                 // the first frame only sets the time base
  frames.step(40); frames.step(40); frames.step(40);
  assert.ok(done);
  assert.equal(seen[seen.length - 1], 1);
  assert.ok(seen[1] > 0 && seen[1] < 1);
  assert.equal(frames.pending(), 0);
});

test('pausing the clock freezes every tween and every tracked animation', () => {
  const frames = fakeFrames(), clock = new C.Clock({ raf: frames.raf });
  const calls = [];
  const animation = { pause: () => calls.push('pause'), play: () => calls.push('play'), cancel: () => calls.push('cancel'), finished: new Promise(() => {}) };
  clock.track(animation);
  let last = null;
  clock.tween({ dur: 100, ease: C.linear, update: (k) => { last = k; } });
  frames.step(0); frames.step(30);
  const before = last;
  clock.setPaused(true);
  frames.step(40); frames.step(40);
  assert.equal(last, before);                       // time does not pass while paused
  assert.deepEqual(calls, ['pause']);
  clock.setPaused(false);
  frames.step(40);
  assert.ok(last > before);
  assert.deepEqual(calls, ['pause', 'play']);
  // an animation started while paused starts paused
  clock.setPaused(true);
  clock.track({ pause: () => calls.push('late pause'), play() {}, cancel() {}, finished: new Promise(() => {}) });
  assert.equal(calls[calls.length - 1], 'late pause');
});

test('clearing the clock cancels what is running; a looping tween starts again after its gap', () => {
  const frames = fakeFrames(), clock = new C.Clock({ raf: frames.raf });
  let cancelled = 0, loops = 0;
  clock.tween({ dur: 50, ease: C.linear, loop: true, gap: 20, update() {}, onloop: () => { loops += 1; }, cancel: () => { cancelled += 1; } });
  frames.step(0); frames.step(50); frames.step(10);
  assert.equal(loops, 1);
  frames.step(50); frames.step(50);
  assert.ok(loops >= 2);
  const animation = { cancelled: false, pause() {}, play() {}, cancel() { this.cancelled = true; }, finished: new Promise(() => {}) };
  clock.track(animation);
  clock.clear();
  assert.equal(cancelled, 1);
  assert.ok(animation.cancelled);
  assert.equal(clock.tweens.length, 0);
});

test('a long frame gap (a hidden tab) advances the clock by at most 50ms', () => {
  const frames = fakeFrames(), clock = new C.Clock({ raf: frames.raf });
  clock.tween({ dur: 10000, update() {} });
  frames.step(0); frames.step(60000);
  assert.equal(clock.now, 50);
});

test('metric values are formatted for their tile', () => {
  assert.equal(C.formatValue('int', 1842), '1,842');
  assert.equal(C.formatValue('int', 3.6), '4');
  assert.equal(C.formatValue('usd', 0.0041), '$0.0041');
  assert.equal(C.formatValue('usd', 3.5), '$3.50');
  assert.equal(C.formatValue('text', '2 h 14 min'), '2 h 14 min');
  assert.equal(C.formatValue('int', null), '–');
});

test('a sparkline shows the points up to a time, as a line or as steps', () => {
  const points = [[0, 0], [10, 5], [20, 10], [30, 0]];
  const g = C.sparkGeometry(points, { max: 10, upTo: 20 });
  assert.deepEqual(g.shown, [[0, 0], [10, 5], [20, 10]]);
  assert.deepEqual(g.last, [20, 10]);
  near(g.y(10), 8); near(g.y(0), 58); near(g.x(0), 2); near(g.x(30), 246);
  assert.match(g.line, /^M2,58L[\d.]+,33L[\d.]+,8$/);
  assert.ok(g.area.endsWith('V58H2Z'));
  assert.equal(g.guide, null);
  const stepped = C.sparkGeometry(points, { max: 10, step: true, guide: 5 });
  assert.match(stepped.line, /^M2,58H[\d.]+V33H/);
  assert.equal(stepped.guide, 'M2,33H246');
  assert.deepEqual(C.nearestPoint(g, g.x(11)), [10, 5]);
  // one sample, or a flat series, still draws
  assert.ok(C.sparkGeometry([[5, 0]], {}).line.startsWith('M'));
});

test('a document that cannot be drawn says why', () => {
  assert.deepEqual(C.problems(null), ['no objects']);
  assert.deepEqual(C.problems({ objects: [{ id: 'a', x: 0, y: 0 }], edges: [{ id: 'e', from: 'a', to: 'a' }] }), []);
  assert.equal(C.problems({ objects: [{ id: 'a', x: 0, y: 0 }, { id: 'a', x: 1, y: 1 }] }).length, 1);
  assert.equal(C.problems({ objects: [{ id: 'a', x: 0 }] }).length, 1);
  assert.equal(C.problems({ objects: [{ id: 'a', x: 0, y: 0 }], edges: [{ id: 'e', from: 'a', to: 'gone' }] }).length, 1);
});

test('a state always has every part', () => {
  const s = C.fullState({ show: ['a'], focus: 'a' });
  assert.deepEqual(s.focus, ['a']);
  assert.deepEqual([s.ghost, s.near, s.callouts, s.packets], [[], [], [], []]);
  assert.deepEqual([s.edges, s.slots, s.status], [{}, {}, {}]);
  assert.deepEqual(C.fullState(null).show, []);
  // palette overrides (a replica that is Starting) are always there to read
  assert.deepEqual(C.fullState(null).pal, {});
  assert.deepEqual(C.fullState({ pal: { w3: 'amber' } }).pal, { w3: 'amber' });
});

test('the step controller\'s labels and the location hash', () => {
  const steps = [{ title: 'The shared mailbox', short: 'Mailbox' }, { title: 'The Poller reads the mail' }];
  assert.equal(C.nextLabel(steps, 0), 'Next: The Poller reads the mail');
  assert.equal(C.nextLabel(steps, 1), 'Start again');
  assert.equal(C.stepFromHash('#step=2', 'step', 5), 1);
  assert.equal(C.stepFromHash('#step=99', 'step', 5), 4);
  assert.equal(C.stepFromHash('#step=0', 'step', 5), 0);
  assert.equal(C.stepFromHash('', 'step', 5), 0);
  assert.equal(C.stepFromHash('#substep=3', 'step', 5), 0);
});

test('the status vocabulary: four health states and the presentation-only Stubbed', () => {
  assert.deepEqual(C.STATUSES, ['online', 'degraded', 'offline', 'unknown', 'stubbed']);
  C.STATUSES.forEach((s) => { assert.ok(C.STATUS_SHAPES[s]); assert.ok(C.STATUS_WORDS[s]); });
  assert.equal(new Set(Object.values(C.STATUS_SHAPES)).size, 5);   // one shape each, never colour alone
});

test('following frames the step alone when where it came from does not fit beside it', () => {
  const far = { x0: 0, y0: 0, x1: 900, y1: 700 };
  const focus = { x0: 700, y0: 560, x1: 900, y1: 700 };
  const fit = C.fitView({ bbox: { x0: -2000, y0: -2000, x1: 2000, y1: 2000 }, near: far, focus, width: 360, height: 300 });
  assert.equal(fit.following, true);
  const [x, y, w, h] = fit.view;
  // the focused object is inside the view, centred
  assert.ok(x <= focus.x0 && x + w >= focus.x1, 'focus is inside horizontally');
  assert.ok(Math.abs(x + w / 2 - 800) < 1);
  assert.ok(y + h / 2 > 560 && y + h / 2 < 700);
  // when both fit, both are framed
  const both = C.fitView({ bbox: { x0: -2000, y0: -2000, x1: 2000, y1: 2000 }, near: far, focus, width: 1200, height: 900 });
  assert.ok(Math.abs(both.view[0] + both.view[2] / 2 - 450) < 1);
});
