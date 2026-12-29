// Draws each button symbol once with one WebGL renderer. Semantic icons remain if WebGL is unavailable.
(() => {
  if (!window.THREE) return;
  let gl;
  try { gl = new THREE.WebGLRenderer({alpha: true, antialias: true, preserveDrawingBuffer: true}); } catch (e) { return; }
  gl.setSize(192, 192);
  const scene = new THREE.Scene(), cam = new THREE.PerspectiveCamera(25, 1, 1, 200);
  cam.position.z = 52;
  // studio lighting: warm key, cool rim, soft sky fill
  const key = new THREE.DirectionalLight(0xfff2e0, .9); key.position.set(-10, 14, 18);
  const rim = new THREE.DirectionalLight(0xbcd4ff, .7); rim.position.set(14, -6, 6);
  scene.add(key, rim, new THREE.HemisphereLight(0xffffff, 0x554466, .55));

  const poly = (...p) => new THREE.Shape(p.map(([x, y]) => new THREE.Vector2(x, y)));
  const box = (x, y, w, h) => poly([x, y], [x + w, y], [x + w, y + h], [x, y + h]);
  const disc = (x, y, r, from = 0, to = Math.PI * 2) => { const s = new THREE.Shape(); s.absarc(x, y, r, from, to); return s; };
  const ring = (x, y, out, inn, a, b) => {
    const s = new THREE.Shape(); s.absarc(x, y, out, a, b, false); s.absarc(x, y, inn, b, a, true); return s;
  };
  // arrowhead on the end of a ring of radius 7, pointing anticlockwise
  const head = a => {
    const at = (r, t) => [r * Math.cos(t), r * Math.sin(t)];
    return poly(at(3.8, a), at(10.2, a), at(7, a + .75));
  };
  const hole = (s, x, y, r) => { const h = new THREE.Path(); h.absarc(x, y, r, 0, Math.PI * 2, true); s.holes.push(h); return s; };

  const shapes = {
    play: () => [poly([-6, -9], [10, 0], [-6, 9])],
    stop: () => [box(-7, -7, 14, 14)],
    redo: () => [ring(0, 0, 8.5, 5.5, 1.6, 6.3), head(6.3)],
    sync: () => [ring(0, 0, 8.5, 5.5, .5, 2.6), head(2.6), ring(0, 0, 8.5, 5.5, 3.64, 5.74), head(5.74)],
    key: () => [hole(disc(-5, 0, 5.5), -6, 0, 2), box(0, -1.5, 10, 3), box(5, -5, 2, 4), box(8, -4, 2, 3)],
    trash: () => [box(-8, 5, 16, 2.5), box(-3, 7.5, 6, 2), poly([-6, 4], [6, 4], [4.5, -9], [-4.5, -9])],
    copy: () => [box(-8, -4, 11, 13), box(-2, -9, 11, 13)],
    server: () => [box(-9, 3.5, 18, 5), box(-9, -2.5, 18, 5), box(-9, -8.5, 18, 5)],
    user: () => [disc(0, 4.5, 4.5), disc(0, -9, 8, 0, Math.PI)],
    lock: () => [box(-7, -9, 14, 11), ring(0, 2, 5.5, 3, 0, Math.PI)],
    'sign-out': () => [box(-9, -9, 3, 18), box(-9, 6, 9, 3), box(-9, -9, 9, 3), box(-3, -2, 7, 4), poly([3, -6], [10, 0], [3, 6])],
    plus: () => [poly([-2.5, 9], [-2.5, 2.5], [-9, 2.5], [-9, -2.5], [-2.5, -2.5], [-2.5, -9], [2.5, -9], [2.5, -2.5], [9, -2.5], [9, 2.5], [2.5, 2.5], [2.5, 9])],
    check: () => [poly([-10, 0], [-6.5, 3.5], [-3, 0], [6.5, 9], [10, 5.5], [-3, -7])],
  };

  Object.assign(shapes, {
    cube: () => [poly([0, 10], [9, 5], [0, 0.6], [-9, 5]), poly([-9, 3], [-1, -1.4], [-1, -10], [-9, -5.5]), poly([1, -1.4], [9, 3], [9, -5.5], [1, -10])],
    chart: () => [box(-9, -9, 5, 8), box(-2.5, -9, 5, 18), box(4, -9, 5, 12)],
    home: () => [poly([-11, 1], [0, 11], [11, 1], [7, 1], [7, -9], [2, -9], [2, -2], [-2, -2], [-2, -9], [-7, -9], [-7, 1])],
    times: () => [poly([-8, -5], [-5, -8], [0, -3], [5, -8], [8, -5], [3, 0], [8, 5], [5, 8], [0, 3], [-5, 8], [-8, 5], [-3, 0])],
    pause: () => [box(-7, -8, 5, 16), box(2, -8, 5, 16)],
    upload: () => [poly([-8, 1], [0, 10], [8, 1], [3, 1], [3, -5], [-3, -5], [-3, 1]), box(-9, -10, 18, 3)],
    terminal: () => [poly([-9, 7], [-5, 9], [3, 1], [-5, -7], [-9, -5], [-3, 1]), box(1, -9, 9, 3)],
    folder: () => [poly([-10, -8], [10, -8], [10, 5], [0, 5], [-3, 8], [-10, 8])],
    envelope: () => [box(-10, -7, 20, 12), poly([-10, 8], [10, 8], [0, 0])],
    send: () => [poly([-10, 8], [11, 0], [-10, -8], [-6, 0])],
    cog: () => [hole(poly(...Array.from({length: 32}, (_, i) => { const r = i % 4 < 2 ? 10 : 7.5, t = i * Math.PI / 16; return [r * Math.cos(t), r * Math.sin(t)]; })), 0, 0, 3.5)],
  });

  // give every text-only button and menu link a symbol
  const words = {API: 'key', 'Generate key': 'key', Revoke: 'times', 'API keys': 'key', 'API documentation': 'folder', 'Machine structure': 'server', Home: 'home', 'Sign in': 'lock', 'Create server': 'plus', 'Appearance for the whole panel': 'cog', 'Create user': 'user', Terminal: 'terminal', 'Panel settings': 'cog', 'Server requests': 'envelope', Suspensions: 'pause', Feedback: 'send', 'Request a server': 'server', Servers: 'server', Admin: 'cog', Inbox: 'envelope', Account: 'user', 'Terminal and files': 'terminal', Run: 'terminal',
    Upload: 'upload', 'Create folder': 'folder', Delete: 'trash', 'Reinstall (erases everything)': 'redo', Approve: 'check', Deny: 'times',
    Suspend: 'pause', Unsuspend: 'play', 'Send request': 'send', 'Send feedback': 'send', Continue: 'check', 'Change password': 'lock',
    'New recovery code': 'key', 'Delete account': 'trash', 'Save settings': 'check'};
  document.querySelectorAll('.ui.button, .ui.menu a.item, h3.ui.header').forEach(el => {
    const name = words[el.textContent.trim()];
    if (name && !el.querySelector('i.icon')) el.insertAdjacentHTML('afterbegin', `<i class="${name} icon"></i> `);
  });

  const cache = {};
  function picture(name, color) {
    const key = name + color;
    if (cache[key]) return cache[key];
    const group = new THREE.Group(), mat = new THREE.MeshPhysicalMaterial({color, roughness: .28, metalness: .05, clearcoat: 1, clearcoatRoughness: .2});
    shapes[name]().forEach((s, i) => {
      const geo = new THREE.ExtrudeGeometry(s, {depth: 1.2, bevelThickness: 2.2, bevelSize: 1.1, bevelOffset: -.45, bevelSegments: 10, curveSegments: 48});
      const mesh = new THREE.Mesh(geo, mat);
      mesh.position.z = name === 'copy' ? i * 4 - 4 : -.6;
      group.add(mesh);
    });
    group.rotation.set(-.25, .4, 0);
    scene.add(group); gl.render(scene, cam); scene.remove(group);
    group.children.forEach(m => m.geometry.dispose()); mat.dispose();
    return cache[key] = gl.domElement.toDataURL();
  }

  window.paintIcons = () => document.querySelectorAll('i.icon').forEach(el => {
    const name = Object.keys(shapes).find(n => el.classList.contains(n));
    if (!name) return;
    el.classList.add('three');
    el.style.backgroundImage = `url(${picture(name, getComputedStyle(el).color)})`;
  });
  paintIcons();
})();
