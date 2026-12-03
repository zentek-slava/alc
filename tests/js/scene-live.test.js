// The live refresh of a scene (static/js/scene.js, Scene.render(state, { keep: true })):
// what is already moving keeps moving. Runs scene.js against a small stand-in for the DOM
// (elements that remember attributes, classes and children), so no browser and no
// dependency is needed: `node --test tests/js`.
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const STATIC = path.join(__dirname, '../../src/alc/web/static/js');

function element(tag) {
  const classes = new Set();
  const node = {
    tag, attrs: {}, children: [], parent: null, clientWidth: 900, clientHeight: 560,
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
      toggle: (c, on) => { if (on === undefined ? !classes.has(c) : on) classes.add(c); else classes.delete(c); }
    },
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === 'class') { classes.clear(); String(v).split(/\s+/).filter(Boolean).forEach((c) => classes.add(c)); }
    },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    appendChild(child) { child.parent = this; this.children.push(child); return child; },
    remove() {
      if (!this.parent) return;
      const i = this.parent.children.indexOf(this);
      if (i >= 0) this.parent.children.splice(i, 1);
      this.parent = null;
    },
    querySelector(selector) {
      const wanted = selector.replace(/[^a-z]/g, '');
      const walk = (n) => { for (const c of n.children) { if (c.tag === wanted) return c; const d = walk(c); if (d) return d; } return null; };
      return walk(this);
    },
    addEventListener() {},
    getTotalLength: () => 200,
    getPointAtLength: (d) => ({ x: d, y: d / 2 })
  };
  let text = '';
  Object.defineProperty(node, 'textContent', {
    get: () => text,
    set: (v) => { text = String(v); if (v === '') node.children.length = 0; }
  });
  return node;
}

// one manual frame clock for the whole file
const frames = [];
let now = 0;
function tick(ms) {
  now += ms;
  const due = frames.splice(0, frames.length);
  due.forEach((f) => f(now));
}

global.window = { matchMedia: () => ({ matches: false }) };
global.location = { search: '' };
global.document = {
  documentElement: element('html'),
  createElementNS: (ns, tag) => element(tag),
  createElement: (tag) => element(tag)
};
global.getComputedStyle = () => ({ getPropertyValue: () => '' });
global.requestAnimationFrame = (f) => { frames.push(f); return frames.length; };
global.window.ALCSceneCore = require(path.join(STATIC, 'scene-core.js'));
require(path.join(STATIC, 'scene.js'));
const A = global.window.ALC;

const OBJECTS = [
  { id: 'a', kind: 'box', x: 0, y: 0, pal: 'green', label: 'A', status: true },
  { id: 'b', kind: 'box', x: 4, y: 0, pal: 'green', label: 'B' },
  { id: 'c', kind: 'queue', x: 4, y: -4, pal: 'paper', label: 'C', slots: 5 },
  { id: 'w1', kind: 'tile', x: 8, y: -4, pal: 'green', lift: 6 }
];
const EDGES = [{ id: 'a>b', from: 'a', to: 'b' }, { id: 'b>c', from: 'b', to: 'c' }];

function state(extra) {
  return Object.assign({
    show: ['a', 'b', 'c'], edges: { 'a>b': 'active', 'b>c': 'active' }, slots: { c: 1 },
    status: { a: 'online' }, callouts: [{ on: 'c', text: '3 waiting', pal: 'amber', key: 'depth' }],
    packets: [{ edge: 'a>b', kind: 'mail', gap: 1200 }, { edge: 'b>c', kind: 'mail', gap: 1200 }]
  }, extra || {});
}
function scene() {
  const svg = element('svg');
  const s = new A.Scene(svg, { objects: OBJECTS, edges: EDGES });
  s.render(state(), { animate: false });
  for (let i = 0; i < 20; i++) tick(100);   // the packets are under way
  return { s, svg };
}
function layer(svg, name) { return svg.children.find((n) => n.attrs['class'] === 'layer-' + name); }

test('a live refresh keeps running packets, their elements and the camera', () => {
  const { s, svg } = scene();
  const tweens = s._packetTweens.slice();
  const nodes = layer(svg, 'packets').children.slice();
  const started = tweens.map((t) => t.start);
  const view = svg.attrs.viewBox;
  assert.equal(tweens.length, 2);
  assert.equal(nodes.length, 2);

  // new numbers, same traffic: status, queue depth, a callout's words
  s.render(state({ status: { a: 'degraded' }, slots: { c: 3 }, callouts: [{ on: 'c', text: '9 waiting', pal: 'amber', key: 'depth' }] }), { animate: true, keep: true });
  assert.deepEqual(tweens.map((t) => t.start), started, 'none was restarted');
  for (let i = 0; i < 5; i++) tick(100);

  assert.deepEqual(s._packetTweens, tweens, 'the same packet tweens');
  assert.ok(tweens.every((t) => !t.dead), 'none was stopped');
  assert.deepEqual(layer(svg, 'packets').children, nodes, 'the same packet elements');
  assert.equal(svg.attrs.viewBox, view, 'the camera did not move');
  // … while what changed is shown
  const bubble = layer(svg, 'bubbles').children[0];
  assert.equal(bubble.querySelector('text').textContent, '9 waiting');
  assert.equal(s.objects.a.dot.attrs['class'], 'tag__status st-degraded');
});

test('a live refresh with nothing new touches nothing', () => {
  const { s, svg } = scene();
  const bubbles = layer(svg, 'bubbles').children.slice();
  const tweens = s._packetTweens.slice();
  s.render(state(), { animate: true, keep: true });
  assert.deepEqual(layer(svg, 'bubbles').children, bubbles, 'the callouts are the same elements');
  assert.deepEqual(s._packetTweens, tweens);
});

test('a live refresh replaces packets only when the traffic changed', () => {
  const { s, svg } = scene();
  const old = s._packetTweens.slice();
  s.render(state({ packets: [{ edge: 'a>b', kind: 'mail', gap: 450 }] }), { animate: true, keep: true });
  for (let i = 0; i < 3; i++) tick(100);
  assert.ok(old.every((t) => t.dead), 'the old packets were stopped');
  assert.equal(s._packetTweens.length, 1);
  assert.equal(layer(svg, 'packets').children.length, 1);
});

test('a live refresh shows a replica that appeared and recolours one that is starting', () => {
  const { s } = scene();
  const tweens = s._packetTweens.slice();
  s.render(state({ show: ['a', 'b', 'c', 'w1'], pal: { w1: 'amber' } }), { animate: true, keep: true });
  assert.equal(s.objects.w1.outer.attrs.display, undefined, 'the block is shown');
  assert.ok(s.objects.w1.outer.classList.contains('pal-amber'));
  assert.ok(s.objects.a.outer.classList.contains('pal-green'), 'others keep theirs');
  assert.ok(!s.objects.w1.outer.classList.contains('pal-green'));
  assert.ok(tweens.every((t) => !t.dead), 'and the packets kept running');
  s.render(state({ show: ['a', 'b', 'c', 'w1'] }), { animate: true, keep: true });
  assert.ok(s.objects.w1.outer.classList.contains('pal-green'), 'back to its own palette');
});

test('a step change (no keep) starts over: that is what a refresh must not do', () => {
  const { s } = scene();
  const old = s._packetTweens.slice();
  s.render(state(), { animate: true });
  assert.ok(old.every((t) => t.dead));
  assert.notDeepEqual(s._packetTweens, old);
});
