/* Sign-in page: a small decorative scene, a mail on its way through ALC. No information
   lives here (the picture is aria-hidden); under reduced motion it is a still picture. */
(function () {
  'use strict';
  var A = window.ALC;
  var svg = document.getElementById('login-scene');
  if (!svg || !A || !A.Scene) return;
  var scene = new A.Scene(svg, {
    maxZoom: 1.3, pad: 24,
    objects: [
      { id: 'sender', kind: 'person', x: 0, y: 0, pal: 'amber', label: 'Sender' },
      { id: 'mailbox', kind: 'external', x: 3.6, y: 0, pal: 'amber', icon: 'mail', label: 'Shared mailbox' },
      { id: 'agent', kind: 'box', x: 3.6, y: -3.6, pal: 'green', icon: 'spark', label: 'ALC' },
      { id: 'draft', kind: 'pad', x: 7.2, y: -3.6, pal: 'blue', icon: 'record', label: 'Order Draft' },
      { id: 'done', kind: 'pad', x: 7.2, y: -7.2, pal: 'green', icon: 'check', label: 'Confirmed' }
    ],
    edges: [
      { id: 'a', from: 'sender', to: 'mailbox' }, { id: 'b', from: 'mailbox', to: 'agent' },
      { id: 'c', from: 'agent', to: 'draft' }, { id: 'd', from: 'draft', to: 'done' }
    ]
  });
  scene.render({
    show: ['sender', 'mailbox', 'agent', 'draft', 'done'], focus: ['agent'],
    edges: { a: 'active', b: 'active', c: 'active', d: 'active' },
    packets: [
      { edge: 'a', kind: 'mail', gap: 2600 }, { edge: 'b', kind: 'mail', gap: 2600 },
      { edge: 'c', kind: 'read', shape: 'dot', gap: 2600 }, { edge: 'd', kind: 'reply', gap: 2600 }
    ]
  }, { animate: true });
})();
