/* Client-only scene. All dimensions in metres. Nothing from a prompt becomes markup. */
(() => {
  'use strict';
  const mounted = new WeakMap();
  const tau = 2 * Math.PI;
  const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
  const size = (n, fallback) =>
    ['number', 'string'].includes(typeof n) && Number.isFinite(+n) && +n > 0 ? clamp(+n, 0.2, 60) : fallback;
  const colour = (s, fallback) => (typeof s === 'string' && /^#[0-9a-f]{6}$/i.test(s) ? s : fallback);
  const initial = () => ({ yaw: 0.65, pitch: 0.51, zoom: 1 });

  // A selected product replaces all illustrative furniture, including a bedroom's bed.
  // Never squeeze it into a smaller room, even on stale or malformed input.
  function readSofa(fit, x, z, h) {
    if (fit == null) return null;
    const cm = fit.dimensions_cm;
    const valid = Array.isArray(cm) && cm.length === 3 && cm.every((n) => Number.isFinite(n) && n > 0);
    const fits = valid && cm[0] / 100 <= x && cm[1] / 100 <= z && cm[2] / 100 <= h;
    return {
      name: fit.name || 'Диван',
      dimensions: valid ? cm : null,
      fits: fit.fits === true && fits,
      message: !fits && fit.fits !== false ? 'Перепроверьте размеры комнаты и дивана.' : fit.message,
    };
  }

  function readScene(data, alignLongWall) {
    const length = size(data.length, 5);
    const width = size(data.width, 4);
    // Keep wallpaper on the longest wall used by the shop quote.
    const flip = alignLongWall && width > length;
    const x = flip ? width : length, z = flip ? length : width, h = size(data.height, 2.7);
    const fit = readSofa(data.sofa_fit, x, z, h);
    return {
      x, z, h, fit,
      wall: colour(data.wall, '#969e7e'),
      floor: colour(data.floor, '#d7ad79'),
      sofa: colour(data.sofa, '#f3e7d5'),
      paper: data.wallpaper === true,
      bedroom: data.kind === 'bedroom',
      diagonal: data.layout === 'diagonal',
      furniture: fit ? fit.fits : data.furniture !== false,
    };
  }

  // Shared orthographic framing for both renderers, including the cutaway walls.
  function frame({ x, z, h }, { yaw, pitch, zoom }, width, height) {
    const sx = Math.sin(yaw),
      cz = Math.cos(yaw),
      up = Math.sin(pitch),
      level = Math.cos(pitch);
    const across = (x + 0.26) * Math.abs(cz) + (z + 0.26) * Math.abs(sx);
    const high = ((x + 0.26) * Math.abs(sx) + (z + 0.26) * Math.abs(cz)) * up + (h + 0.24) * level;
    const px = 0.93 * zoom * Math.min(width / across, height / high);
    return { sx, cz, up, level, px };
  }

  function bitmap(side, paint) {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = side;
    const ctx = canvas.getContext('2d');
    // Keep details stable on re-open and in the image-generation reference.
    let seed = 327;
    const random = () => (seed = (1664525 * seed + 1013904223) >>> 0) / 4294967296;
    paint(ctx, random);
    const tex = new RoomThree.CanvasTexture(canvas);
    tex.colorSpace = RoomThree.SRGBColorSpace;
    tex.wrapS = tex.wrapT = RoomThree.RepeatWrapping;
    tex.anisotropy = 4;
    return tex;
  }

  function planks(s) {
    const tex = bitmap(1024, (c, rnd) => {
      c.fillStyle = s.floor;
      c.fillRect(0, 0, 1024, 1024);
      for (let row = 0; row < 16; row++) {
        const y = row * 64;
        for (let x = -(row % 3) * 170; x < 1024; x += 512) {
          c.fillStyle = rnd() > 0.5 ? 'rgba(255,244,215,.12)' : 'rgba(83,48,13,.065)';
          c.fillRect(x, y, 512, 64);
          c.strokeStyle = 'rgba(64,37,8,.28)';
          c.lineWidth = 1.1;
          c.strokeRect(x, y, 512, 64);
          c.strokeStyle = 'rgba(91,46,16,.095)';
          c.lineWidth = 0.7;
          for (let n = 0; n < 27; n++) {
            const a = x + rnd() * 180,
              b = y + 3 + rnd() * 58;
            c.beginPath();
            c.moveTo(a, b);
            c.bezierCurveTo(x + 200, b + rnd() * 8 - 4, x + 300, b + rnd() * 8 - 4, x + 512 - rnd() * 100, b);
            c.stroke();
          }
        }
      }
    });
    // Scale UVs into metres first. Rotating unit-square UVs first would skew
    // the requested 45° on a non-square floor.
    const a = s.diagonal ? Math.PI / 4 : 0;
    const c = Math.cos(a) / 2.88,
      b = Math.sin(a) / 2.88;
    tex.matrixAutoUpdate = false;
    tex.matrix.set(c * s.x, b * s.z, 0, -b * s.x, c * s.z, 0, 0, 0, 1);
    return tex;
  }

  function leaves(c) {
    c.fillStyle = '#ede3cc';
    c.fillRect(0, 0, 512, 512);
    for (let k = 0; k < 16; k++) {
      c.save();
      c.translate(64 + 128 * (k % 4), 64 + 128 * Math.floor(k / 4));
      c.rotate(k % 2 === 0 ? -0.46 : 0.46);
      c.fillStyle = '#a8a78c';
      c.strokeStyle = '#a8a78c';
      c.lineWidth = 2;
      c.beginPath();
      c.moveTo(0, 46);
      c.quadraticCurveTo(-8, 0, 1, -45);
      c.stroke();
      for (let j = 0; j < 5; j++) {
        const sign = j % 2 === 0 ? 1 : -1;
        c.beginPath();
        c.ellipse(sign * 8 - 2, 21 - 13 * j, 6, 16, 0.66 * sign, 0, tau);
        c.fill();
      }
      c.restore();
    }
  }

  function poster(c) {
    c.fillStyle = '#fffaeb';
    c.fillRect(0, 0, 512, 512);
    c.fillStyle = '#d99554';
    c.beginPath();
    c.arc(331, 165, 84, 0, tau);
    c.fill();
    c.fillStyle = '#b76640';
    c.beginPath();
    c.ellipse(74, 392, 270, 169, 0.06, 0, tau);
    c.fill();
    c.fillStyle = '#526455';
    c.beginPath();
    c.ellipse(446, 464, 330, 146, -0.46, 0, tau);
    c.fill();
    c.strokeStyle = '#4b4332';
    c.lineWidth = 4;
    for (let i = 0; i < 5; i++) {
      c.beginPath();
      c.moveTo(46 + i * 18, 380);
      c.bezierCurveTo(85 + i * 19, 164, 50 + i * 21, 144, 238 + i * 9, 85 + i * 6);
      c.stroke();
    }
  }

  function woven(c, rnd) {
    c.fillStyle = '#dfcfaf';
    c.fillRect(0, 0, 512, 512);
    c.lineWidth = 4;
    for (let y = 0; y < 512; y += 5) {
      c.fillStyle = rnd() > 0.5 ? '#e7d9bb' : '#dac8a6';
      c.fillRect(0, y, 512, 2);
    }
    for (const x of [12, 25, 244]) {
      c.strokeStyle = x === 244 ? '#aa734f' : '#b19872';
      c.strokeRect(x, x, 512 - 2 * x, 512 - 2 * x);
    }
    c.strokeStyle = '#ad8865';
    for (let j = 0; j < 2; j++) {
      c.beginPath();
      c.moveTo(92 + 328 * j, 46);
      c.lineTo(39 + 434 * j, 256);
      c.lineTo(92 + 328 * j, 466);
      c.stroke();
    }
  }

  // The same measured envelope in both renderers. y is the base of each part.
  // z starts at the wall. Only the proportions of the upholstery are illustrative.
  function sofaParts(s) {
    const [w, d, h] = s.fit.dimensions.map((cm) => cm / 100);
    const parts = [];
    function part(x, y, z, width, height, depth, colour = s.sofa) {
      parts.push([x * w, y * h, z * d - s.z / 2, width * w, height * h, depth * d, colour]);
    }
    part(0, .13, .50, .98, .21, 1);
    part(0, .34, .09, .98, .61, .18);
    for (const sign of [-1, 1]) {
      for (const z of [.12, .88]) part(sign * .43, 0, z, .045, .13, .09, '#714529');
      part(sign * .455, .13, .51, .09, .55, .98);
      part(sign * .204, .34, .59, .405, .18, .82);
      part(sign * .204, .52, .28, .405, .48, .2);
      part(sign * .32, .52, .48, .17, .36, .19, sign > 0 ? '#546948' : '#c56d41');
    }
    return parts;
  }

  function furnish(T, add, s, floorGroup) {
    if (s.fit) {
      for (const [x, y, z, w, h, d, colour] of sofaParts(s)) {
        const radius = Math.min(.075, .38 * Math.min(w, h, d));
        add(floorGroup, new T.RoundedBoxGeometry(w, h, d, 2, radius), colour, x, y + h / 2, z);
      }
      return;
    }
    const wood = '#975d3e',
      cream = '#fff2d6',
      rust = '#c56d41',
      green = '#546948';
    const scale = Math.min(1, s.x / 4.55, s.z / 3.45, s.h / 2.55);
    const group = new T.Group();
    group.position.z = -s.z / 2;
    group.scale.setScalar(scale);
    floorGroup.add(group);
    const box = (x, y, z, w, h, d, m, r = 0.02) =>
      add(group, new T.RoundedBoxGeometry(w, h, d, 2, r), m, x, y, z);
    const cylinder = (x, y, z, rt, rb, h, m) => add(group, new T.CylinderGeometry(rt, rb, h, 32), m, x, y, z);
    const ball = (x, y, z, w, h, d, m) => {
      const o = add(group, new T.SphereGeometry(1, 16, 10), m, x, y, z);
      o.scale.set(w, h, d);
      return o;
    };
    // Contact shadows keep the furniture grounded even with a low-power GPU.
    const diffuse = new T.MeshBasicMaterial({
      map: bitmap(256, (c) => {
        const grad = c.createRadialGradient(128, 128, 20, 128, 128, 128);
        grad.addColorStop(0, 'rgba(39,24,7,.38)');
        grad.addColorStop(0.7, 'rgba(39,24,7,.15)');
        grad.addColorStop(1, 'rgba(39,24,7,0)');
        c.fillStyle = grad;
        c.fillRect(0, 0, 256, 256);
      }),
      transparent: true,
      depthWrite: false,
    });
    function contact(x, y, z, w, d) {
      const o = add(group, new T.PlaneGeometry(w, d), diffuse, x, y, z);
      o.castShadow = false;
      o.receiveShadow = false;
      o.rotation.x = -Math.PI / 2;
    }
    contact(-1.782, 0.01, 0.724, 0.97, 0.92);
    contact(1.779, 0.01, 0.65, 0.85, 0.82);
    const rug = add(group, new T.PlaneGeometry(3.43, 2.52), { map: bitmap(512, woven) }, 0, 0.018, 1.71);
    rug.rotation.x = -Math.PI / 2;
    if (s.bedroom) {
      contact(0, 0.026, 1.27, 3, 3.2);
      box(0, 0.22, 1.23, 1.96, 0.34, 2.18, wood, 0.06);
      box(0, 0.56, 0.14, 2.14, 1.08, 0.14, s.sofa, 0.07);
      box(0, 0.48, 1.27, 1.91, 0.28, 2.12, cream, 0.08);
      box(0, 0.63, 1.55, 1.97, 0.2, 1.66, '#e5dfcd', 0.09);
      box(0, 0.74, 1.87, 1.99, 0.08, 0.54, green, 0.04);
      for (const sign of [-1, 1]) {
        box(sign * 0.47, 0.73, 0.5, 0.82, 0.22, 0.46, cream, 0.11).rotation.x = 0.12;
        box(sign * 1.35, 0.27, 0.39, 0.45, 0.5, 0.46, wood);
      }
    } else {
      contact(0, 0.03, 0.77, 3.81, 1.82);
      contact(0.04, 0.03, 1.958, 1.34, 1.24);
      for (const side of [-1, 1]) {
        for (const z of [0.29, 0.99]) cylinder(1.15 * side, 0.116, z, 0.047, 0.034, 0.22, wood);
      }
      box(0, 0.277, 0.64, 2.68, 0.22, 0.95, s.sofa, 0.07);
      box(0, 0.602, 0.263, 2.67, 0.67, 0.242, s.sofa, 0.072).rotation.x = -0.1;
      for (const sign of [-1, 1]) {
        box(sign * 1.243, 0.5, 0.667, 0.215, 0.5, 0.945, s.sofa, 0.074);
        box(sign * 0.573, 0.441, 0.734, 1.13, 0.185, 0.735, s.sofa, 0.086);
        box(sign * 0.573, 0.735, 0.393, 1.13, 0.625, 0.245, s.sofa, 0.1).rotation.x = -0.18;
        const cushion = box(sign * 0.865, 0.75, 0.664, 0.445, 0.459, 0.199, sign > 0 ? green : rust, 0.092);
        cushion.rotation.set(-0.19, sign * -0.29, sign * -0.21);
      }
      // Coffee table, books, tea cup.
      cylinder(0.04, 0.211, 1.958, 0.347, 0.381, 0.36, '#865136');
      cylinder(0.04, 0.424, 1.958, 0.567, 0.567, 0.083, wood);
      box(-0.1, 0.49, 1.94, 0.34, 0.052, 0.25, '#e0c394', 0.004).rotation.y = 0.15;
      box(-0.06, 0.526, 1.948, 0.275, 0.032, 0.2, '#49685d', 0.004).rotation.y = -0.12;
      cylinder(0.285, 0.526, 2.05, 0.075, 0.054, 0.12, cream);
      cylinder(0.285, 0.586, 2.05, 0.066, 0.066, 0.003, '#624331');
    }
    // Floor lamp and ceramic planter.
    cylinder(1.779, 0.039, 0.65, 0.225, 0.245, 0.068, '#664434');
    cylinder(1.779, 0.884, 0.65, 0.021, 0.022, 1.73, '#564236');
    cylinder(1.779, 1.64, 0.65, 0.201, 0.341, 0.396, cream);
    ball(1.779, 1.857, 0.65, 0.044, 0.032, 0.044, wood);
    cylinder(-1.782, 0.273, 0.724, 0.271, 0.199, 0.52, '#cd8d63');
    cylinder(-1.782, 0.536, 0.724, 0.277, 0.277, 0.054, '#d99568');
    cylinder(-1.782, 0.564, 0.724, 0.249, 0.249, 0.01, '#5b402c');
    for (let k = 0; k < 4; k++) {
      const trunkX = -1.786 + Math.sin(k * 2) * 0.091;
      const len = 1.2 - k * 0.207;
      cylinder(trunkX, 0.55 + len / 2, 0.72, 0.01, 0.015, len, wood);
      for (let j = 0; j < 6; j++) {
        const a = (k * 2 + j) * 2.399;
        const leaf = ball(
          trunkX + Math.cos(a) * 0.144,
          0.56 + len - j * 0.087,
          0.72 + Math.sin(a) * 0.144,
          0.091,
          0.221,
          0.038,
          ['#476842', '#65804f', '#789567', '#3c5a35'][j % 4],
        );
        leaf.rotation.order = 'YXZ';
        leaf.rotation.y = Math.PI / 2 - a;
        leaf.rotation.x = 0.985;
      }
    }
  }

  function createWorld(T, s) {
    const scene = new T.Scene();
    const materials = new Map();
    function add(parent, geo, style, x, y, z) {
      if (!materials.has(style)) {
        const params = typeof style === 'string' ? { color: style } : style;
        materials.set(
          style,
          style.isMaterial ? style : new T.MeshStandardMaterial({ roughness: 0.94, ...params }),
        );
      }
      const m = new T.Mesh(geo, materials.get(style));
      m.position.set(x, y, z);
      m.castShadow = true;
      m.receiveShadow = true;
      parent.add(m);
      return m;
    }
    const box = (p, x, y, z, w, h, d, m) => add(p, new T.BoxGeometry(w, h, d), m, x, y, z);
    const floorGroup = new T.Group();
    scene.add(floorGroup);
    box(floorGroup, 0, -0.093, 0, s.x + 0.14, 0.175, s.z + 0.14, '#bfaa94');
    box(floorGroup, 0, -0.015, 0, s.x + 0.14, 0.026, s.z + 0.14, '#d7c6ae');
    const floor = add(floorGroup, new T.PlaneGeometry(s.x, s.z), { map: planks(s) }, 0, 0, 0);
    floor.rotation.x = -Math.PI / 2;
    const walls = [];
    for (let side = 0; side < 4; side++) {
      const wall = new T.Group();
      const long = side % 2 === 0 ? s.x : s.z;
      wall.rotation.y = (side * Math.PI) / 2;
      wall.translateZ(-(side % 2 === 0 ? s.z : s.x) / 2);
      scene.add(wall);
      walls.push(wall);
      // The other three walls remain painted when the feature wall has paper.
      const finish = side === 0 || s.paper ? s.wall : '#f5ecde';
      box(wall, 0, s.h / 2, -0.051, long + 0.14, s.h, 0.1, finish).castShadow = false;
      if (!s.fit?.fits) {
        box(wall, 0, 0.068, 0.015, long, 0.135, 0.034, '#fdf7eb').castShadow = false;
      }
      box(wall, 0, s.h + 0.014, -0.051, long + 0.14, 0.032, 0.11, '#fdf7eb').castShadow = false;
      if (side === 0 && s.paper) {
        const map = bitmap(512, leaves);
        map.repeat.set(s.x / 2.5, s.h / 2.5);
        add(wall, new T.PlaneGeometry(s.x, s.h), { map }, 0, s.h / 2, 0.001).castShadow = false;
      }
      const f = Math.min(1, s.h / 2.55, s.x / 3);
      if (side === 0 && s.furniture && (!s.fit || s.fit.dimensions[2] / 100 < 1.2 * f)) {
        box(wall, 0, 1.746 * f, 0.052, 1.317 * f, 0.98 * f, 0.07, '#935f40');
        add(wall, new T.PlaneGeometry(1.25 * f, 0.92 * f), { map: bitmap(512, poster) }, 0, 1.746 * f, 0.09);
      }
    }
    if (s.furniture) furnish(T, add, s, floorGroup);
    const sky = new T.HemisphereLight('#fff8e9', '#ffefe0', 1.67);
    const sun = new T.DirectionalLight('#fff3e1', 2.45);
    const radius = Math.max(s.x, s.z, s.h);
    sun.position.set(-radius * 1.1, radius * 1.67, radius * 1.02);
    sun.castShadow = true;
    sun.shadow.mapSize.set(1024, 1024);
    Object.assign(sun.shadow.camera, {
      left: -radius,
      right: radius,
      top: radius,
      bottom: -radius,
      near: 0.1,
      far: radius * 5,
    });
    sun.shadow.camera.updateProjectionMatrix();
    sun.shadow.bias = -0.0003;
    sun.shadow.normalBias = 0.012;
    const fill = new T.DirectionalLight('#dae5ff', 0.57);
    fill.position.set(1, 1, -1);
    scene.add(sky, sun, fill);

    return {
      scene,
      walls,
      dispose() {
        scene.traverse((m) => m.geometry?.dispose());
        for (const m of materials.values()) {
          m.map?.dispose();
          m.dispose();
        }
        sun.shadow.dispose();
      },
    };
  }

  function webgl(canvas, gl) {
    const T = RoomThree;
    const renderer = new T.WebGLRenderer({ canvas, context: gl, alpha: true, antialias: true });
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = T.PCFSoftShadowMap;
    renderer.shadowMap.autoUpdate = false;
    renderer.shadowMap.needsUpdate = true;
    // A card owns at most two scenes. Build the alternate only on the first comparison.
    const worlds = new Map();
    let world;
    const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 500);
    let W = 0,
      H = 0;
    return {
      draw(width, height, state, s) {
        if (!worlds.has(s)) worlds.set(s, createWorld(T, s));
        if (world !== worlds.get(s)) {
          world = worlds.get(s);
          renderer.shadowMap.needsUpdate = true;
        }
        if (width !== W || height !== H) {
          W = width;
          H = height;
          renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2, 2048 / Math.max(W, H)));
          renderer.setSize(W, H, false);
        }
        const { sx, cz, up, level, px } = frame(s, state, W, H);
        camera.left = -W / (2 * px);
        camera.right = -camera.left;
        camera.top = H / (2 * px);
        camera.bottom = -camera.top;
        camera.position.set(sx * level * 150, s.h / 2 + up * 150, cz * level * 150);
        camera.lookAt(0, s.h / 2, 0);
        camera.updateProjectionMatrix();
        // Keep only the two walls behind the objects, whichever way we orbit.
        [cz, sx, -cz, -sx].forEach((value, i) => {
          const visible = value > 0.001;
          if (world.walls[i].visible !== visible) renderer.shadowMap.needsUpdate = true;
          world.walls[i].visible = visible;
        });
        renderer.render(world.scene, camera);
      },
      dispose() {
        for (const entry of worlds.values()) entry.dispose();
        worlds.clear();
        renderer.dispose();
        if (!gl.isContextLost()) renderer.forceContextLoss();
      },
    };
  }

  // SVG is also used after a lost WebGL context. Only known numeric and colour
  // attributes are emitted. Coordinates use the same camera as the WebGL room.
  function svgView(svg) {
    function path(d, fill, stroke = '#47352840') {
      const el = document.createElementNS(svg.namespaceURI, 'polygon');
      el.setAttribute('points', d.join(' '));
      el.setAttribute('fill', fill);
      el.setAttribute('stroke', stroke);
      el.setAttribute('stroke-width', '.6');
      svg.appendChild(el);
    }
    return {
      draw(w, h, state, s) {
        svg.replaceChildren();
        const { sx, cz, up, level, px } = frame(s, state, w, h);
        function point(x, y, z) {
          return [
            w / 2 + (x * cz - z * sx) * px,
            h / 2 + ((s.h / 2 - y) * level + (x * sx + z * cz) * up) * px,
          ];
        }
        function block(x, y, z, a, b, c, fill) {
          const X = x + (Math.sign(sx) * a) / 2,
            Z = z + (Math.sign(cz) * c) / 2;
          const p = (u, v, t) => point(x + (u * a) / 2, y + v * b, z + (t * c) / 2);
          path(
            [
              point(X, y, z - c / 2),
              point(X, y, z + c / 2),
              point(X, y + b, z + c / 2),
              point(X, y + b, z - c / 2),
            ],
            fill,
          );
          path(
            [
              point(X, y, z - c / 2),
              point(X, y, z + c / 2),
              point(X, y + b, z + c / 2),
              point(X, y + b, z - c / 2),
            ],
            '#75592e35',
          );
          path(
            [
              point(x - a / 2, y, Z),
              point(x + a / 2, y, Z),
              point(x + a / 2, y + b, Z),
              point(x - a / 2, y + b, Z),
            ],
            fill,
          );
          path([p(-1, 1, -1), p(1, 1, -1), p(1, 1, 1), p(-1, 1, 1)], fill);
        }
        block(0, -0.14, 0, s.x, 0.14, s.z, s.floor);
        const X = (-Math.sign(sx) * s.x) / 2,
          Z = (-Math.sign(cz) * s.z) / 2;
        block(X, 0, 0, 0.055, s.h, s.z, s.paper ? s.wall : '#eee4d6');
        block(0, 0, Z, s.x, s.h, 0.055, s.paper ? (cz < 0 ? s.wall : '#e4d7b6') : (cz < 0 ? '#f8f2e7' : s.wall));
        const run = s.diagonal ? s.x : 0;
        const count = clamp(Math.round((s.z + run) / (s.diagonal ? 0.28 : 0.2)), 5, 75);
        for (let i = 1; i < count; i++) {
          const start = ((s.z + run) * i) / count - run;
          const a = Math.max(0, -start),
            b = Math.min(s.x, s.z - start);
          if (!s.diagonal)
            path([point(-s.x / 2, 0, start - s.z / 2), point(s.x / 2, 0, start - s.z / 2)], 'none');
          else
            path(
              [point(a - s.x / 2, 0, start + a - s.z / 2), point(b - s.x / 2, 0, start + b - s.z / 2)],
              'none',
            );
        }
        if (s.paper && cz > 0) {
          for (let i = 1; i < 12; i++) {
            const along = (i / 12 - 0.5) * s.x;
            path([point(along, 0, Z + 0.03), point(along, s.h, Z + 0.03)], 'none', '#79634460');
            for (let j = 1; j < 8; j++) {
              const y = s.h * (j / 8);
              path(
                [
                  point(along, y, Z + 0.03),
                  point(along + s.x * 0.023, y - 0.09, Z + 0.03),
                  point(along, y - 0.045, Z + 0.03),
                  point(along - s.x * 0.023, y - 0.09, Z + 0.03),
                ],
                '#a79c76',
              );
            }
          }
        }
        const depth = ([x, y, z]) => sx * x + cz * z + y * up;
        if (s.fit?.fits) {
          const parts = sofaParts(s).sort((a, b) => depth(a) - depth(b));
          for (const part of parts) block(...part);
        } else if (s.furniture) {
          const k = Math.min(1, s.x / 4.55, s.z / 3.45, s.h / 2.55);
          const items = s.bedroom
            ? [
                [0, 0, 1.23, 1.94, 0.56, 2.2, '#ede7d7'],
                [0, 0.56, 1.96, 2, 0.07, 0.63, '#7f9272'],
                [0, 0.48, 0.18, 2.15, 0.58, 0.21, s.sofa],
                [-0.48, 0.57, 0.49, 0.79, 0.18, 0.42, '#fff7ef'],
                [0.48, 0.57, 0.49, 0.79, 0.18, 0.42, '#fff7ef'],
              ]
            : [
                [0, 0.05, 0.67, 2.75, 0.47, 0.94, s.sofa],
                [0, 0.5, 0.31, 2.75, 0.48, 0.28, s.sofa],
                [0.13, 0.02, 1.96, 1.1, 0.42, 0.71, '#9b6946'],
                [0.11, 0.44, 1.97, 0.31, 0.06, 0.22, '#345e46'],
                [-0.88, 0.521, 0.65, 0.41, 0.42, 0.19, '#bf683b'],
                [0.88, 0.521, 0.65, 0.41, 0.42, 0.19, '#60856c'],
                [-1.21, 0.51, 0.73, 0.25, 0.23, 0.82, s.sofa],
                [1.21, 0.51, 0.73, 0.25, 0.23, 0.82, s.sofa],
              ];
          items.push(
            [-1.78, 0.01, 0.57, 0.45, 0.61, 0.43, '#be815d'],
            [-1.78, 0.62, 0.57, 0.48, 0.78, 0.51, '#668456'],
            [1.75, 0, 0.62, 0.04, 1.43, 0.04, '#453626'],
            [1.75, 1.43, 0.62, 0.46, 0.39, 0.46, '#fff0c1'],
          );
          if (cz > 0.01) items.push([0, 1.24, 0.05, 1.26, 0.93, 0.055, '#c79c70']);
          items.sort((a, b) => depth(a) - depth(b));
          block(0, 0.01, 1.71 * k - s.z / 2, 3.43 * k, 0.01, 2.52 * k, '#ebd7b6');
          for (const [x, y, z, a, b, c, f] of items)
            block(k * x, k * y, k * z - s.z / 2, k * a, k * b, k * c, f);
        }
      },
      dispose() {},
    };
  }

  window.mountRoom = (container, data = {}, alternate = null) => {
    mounted.get(container)?.dispose();
    // Both looks keep the same axes and camera, including a wall shared with wallpaper.
    const align = [data, alternate].some((s) => s?.wallpaper === true || s?.sofa_fit != null);
    const selected = readScene(data || {}, align);
    const comparison = data && alternate && readScene({
      ...alternate, length: data.length, width: data.width, height: data.height, kind: data.kind,
    }, align);
    let scene = selected;
    let state = initial(),
      dead = false,
      pending = 0,
      view,
      surface;
    const touch = new Map(),
      listeners = new AbortController();
    const listen = (el, name, fn, opts = {}) =>
      el.addEventListener(name, fn, { ...opts, signal: listeners.signal });
    const area = document.createElement('div');
    area.style.cssText =
      'position:relative;width:100%;height:100%;overflow:hidden;background:var(--room-stage,radial-gradient(ellipse at 50% 78%,#ddd6c9,transparent 58%),#f7f5ef);color:var(--room-text,#304135);font:13px system-ui;isolation:isolate';
    area.setAttribute('role', 'group');
    area.setAttribute(
      'aria-label',
      'Просмотр комнаты. Стрелки вращают, плюс и минус меняют масштаб. Ноль возвращает вид.',
    );
    const bar = document.createElement('div');
    bar.style.cssText =
      'position:absolute;bottom:7px;right:9px;display:flex;gap:2px;background:var(--room-controls,#ffffffed);border:1px solid var(--room-edge,#dedbd4);border-radius:20px;padding:2px';
    const mode = document.createElement('div');
    mode.style.cssText =
      'position:absolute;left:12px;bottom:16px;font:12px system-ui;color:var(--room-label,#4a514c);pointer-events:none';
    area.append(mode, bar);
    container.appendChild(area);

    function draw() {
      if (dead) return;
      const width = area.clientWidth,
        height = area.clientHeight - 39;
      mode.hidden = width < 306;
      if (width > 0 && height > 0) view.draw(width, height, state, scene);
    }
    function schedule() {
      if (!pending && !dead)
        pending = requestAnimationFrame(() => {
          pending = 0;
          draw();
        });
    }
    function mountSurface(node, isSvg) {
      surface = node;
      surface.style.cssText =
        'display:block;width:100%;height:calc(100% - 39px);touch-action:none;cursor:grab';
      surface.tabIndex = 0;
      surface.setAttribute('role', 'img');
      surface.setAttribute(
        'aria-label',
        (scene.bedroom ? 'Спальня' : 'Гостиная') +
          ' ' +
          scene.x +
          ' × ' +
          scene.z +
          ' м. Поверните мышью или стрелками.',
      );
      area.dataset.roomMode = isSvg ? 'svg' : 'webgl';
      mode.textContent = (isSvg ? 'Схема' : '3D') + ' · ' + scene.x + ' × ' + scene.z + ' м';
      area.prepend(surface);
    }
    function fallback() {
      if (dead || area.dataset.roomMode === 'svg') return;
      touch.clear();
      surface?.remove();
      view?.dispose();
      mountSurface(document.createElementNS('http://www.w3.org/2000/svg', 'svg'), true);
      view = svgView(surface);
      draw();
    }
    const canvas = document.createElement('canvas');
    try {
      const gl = window.RoomThree && canvas.getContext('webgl2', { alpha: true, antialias: true });
      if (!gl) fallback();
      else {
        view = webgl(canvas, gl);
        mountSurface(canvas, false);
        listen(canvas, 'webglcontextlost', fallback);
        draw();
      }
    } catch (error) {
      console.warn('3D недоступно, используется схема.', error.name);
      fallback();
    }
    const resize = new ResizeObserver(schedule);
    resize.observe(area);
    function rotate(dx, dy) {
      state.yaw = (state.yaw + dx) % tau;
      state.pitch = clamp(state.pitch + dy, 0.12, 1.52);
      schedule();
    }
    function zoom(factor) {
      state.zoom = clamp(state.zoom * factor, 0.48, 2.4);
      schedule();
    }
    function reset() {
      state = initial();
      schedule();
    }
    for (const [sign, label, fn] of [
      ['‹', 'Повернуть влево', () => rotate(-Math.PI / 8, 0)],
      ['›', 'Повернуть вправо', () => rotate(Math.PI / 8, 0)],
      ['−', 'Отдалить', () => zoom(1 / 1.2)],
      ['+', 'Приблизить', () => zoom(1.2)],
      ['⌂', 'Исходный ракурс', reset],
    ]) {
      const button = document.createElement('button');
      button.type = 'button';
      button.title = label;
      button.setAttribute('aria-label', label);
      button.style.cssText =
        'background:none;border:0;border-radius:50%;padding:0;width:31px;height:31px;min-height:0;min-width:0;font:19px system-ui;color:inherit;cursor:pointer;box-shadow:none';
      button.textContent = sign;
      listen(button, 'click', fn);
      bar.appendChild(button);
    }
    listen(area, 'keydown', (e) => {
      const actions = {
        ArrowLeft: () => rotate(-0.17, 0),
        ArrowRight: () => rotate(0.17, 0),
        ArrowUp: () => rotate(0, 0.1),
        ArrowDown: () => rotate(0, -0.1),
        '+': () => zoom(1.2),
        '=': () => zoom(1.2),
        '-': () => zoom(1 / 1.2),
        0: reset,
      };
      if (!e.altKey && !e.ctrlKey && !e.metaKey && Object.hasOwn(actions, e.key)) {
        actions[e.key]();
        e.preventDefault();
        e.stopPropagation();
      }
    });
    const onSurface = (e) => surface.contains(e.target);
    listen(area, 'pointerdown', (e) => {
      if (!onSurface(e) || e.button !== 0 || touch.size >= 2) return;
      surface.setPointerCapture(e.pointerId);
      surface.style.cursor = 'grabbing';
      touch.set(e.pointerId, [e.clientX, e.clientY]);
    });
    function gap() {
      const [[x, y], [a, b]] = touch.values();
      return Math.max(8, Math.hypot(x - a, y - b));
    }
    listen(area, 'pointermove', (e) => {
      if (!touch.has(e.pointerId)) return;
      const previous = touch.get(e.pointerId),
        distance = touch.size === 2 ? gap() : 0;
      touch.set(e.pointerId, [e.clientX, e.clientY]);
      if (distance) zoom(gap() / distance);
      else rotate((previous[0] - e.clientX) * 0.009, (e.clientY - previous[1]) * 0.007);
    });
    for (const event of ['pointerup', 'pointercancel', 'lostpointercapture'])
      listen(area, event, (e) => {
        touch.delete(e.pointerId);
        if (!touch.size) surface.style.cursor = 'grab';
      });
    listen(
      area,
      'wheel',
      (e) => {
        if (!onSurface(e) || e.ctrlKey || e.metaKey) return;
        e.preventDefault();
        zoom(Math.exp(-clamp(e.deltaY, -175, 175) * 0.0018));
      },
      { passive: false },
    );
    const api = {
      get sofaFit() {
        return scene.fit;
      },
      compare(preview) {
        const next = preview && comparison ? comparison : selected;
        if (dead || scene === next) return;
        scene = next;
        try {
          draw();
        } catch {
          fallback();
        }
      },
      snapshot() {
        if (dead || surface !== canvas || !area.clientWidth || area.clientHeight <= 39) return null;
        draw(); // Drawing buffer is only guaranteed during this turn.
        const png = canvas.toDataURL('image/png');
        return png.startsWith('data:image/png;base64,') ? png : null;
      },
      dispose() {
        if (dead) return;
        dead = true;
        resize.disconnect();
        listeners.abort();
        cancelAnimationFrame(pending);
        view.dispose();
        area.remove();
        touch.clear();
        mounted.delete(container);
      },
    };
    mounted.set(container, api);
    return api;
  };
})();
