// MDE3D: a small, self-contained 3D view for the dashboard (live 3D) and take playback.
// Canvas 2D, no libraries (the tool may run offline). Draws the tag world frame: a ground grid, the AprilTags,
// the mat (if registered: an opaque slab that hides skeleton parts behind it, with the pressure on top), the two
// cameras as frustums, and the skeleton (33 MediaPipe landmarks) coloured
// by confidence; joints placed from one camera are dashed and dimmer, filled ones dotted and fainter (a key
// appears while any are shown). Drag = orbit, wheel / pinch = zoom, shift-drag or right-drag = pan, double-click = reset.
//
//   const view = MDE3D.create(container);
//   view.setScene({cameras: [{name, position, R /* world->camera */, K: {fx, fy, cx, cy}, size: [w, h], color}],
//                  tags: [{id, R /* tag->world */, centre, size_m}],
//                  mat: {corners: [r1c1, r1cN, rRcN, rRc1] /* top surface */, rows, cols, source} | null});
//   view.setSkeleton(points /* 33 x ([x,y,z] | null) */, conf /* 33 x 0..1 | null */,
//                    src /* 33 x (2 two cameras | 1 one camera | 0 interpolated) | null */);
//   Joints placed from one camera are drawn dimmer with dashed bones, interpolated ones fainter and dotted.
//   view.setGhost(points /* 33 x ([x,y,z] | null) */ | null, label);  a second skeleton in one colour (playback:
//                    a model's prediction drawn over the camera skeleton), with a key naming both
//   view.setMat(values /* rows*cols, row-major */, fullScale);
//   view.setLabel(text); view.resize(); view.destroy();
//   MDE3D.create(other, {linkTo: view}): a second view sharing the first one's camera (dragging, zooming or
//                    resetting either moves both), e.g. the camera skeleton and a model's side by side.
//   MDE3D.create(el, {fit: 'mat', matLabel: false, axes: false}): frame the mat alone, close up, without the mat's
//                    corner label or the world axes (the Live page); scene.viewFrom
//                    ([x, y, z], optional) is where to look from, e.g. between the cameras, without drawing them.
//   MDE3D.create(el, {skeletonScale: 2}): both skeletons' bones and joints drawn that many times thicker (default 1).
'use strict';
(function () {
  // MediaPipe pose landmark connections.
  const BONES = [[0, 1], [1, 2], [2, 3], [3, 7], [0, 4], [4, 5], [5, 6], [6, 8], [9, 10], [11, 12], [11, 13],
    [13, 15], [15, 17], [15, 19], [15, 21], [17, 19], [12, 14], [14, 16], [16, 18], [16, 20], [16, 22], [18, 20],
    [11, 23], [12, 24], [23, 24], [23, 25], [24, 26], [25, 27], [26, 28], [27, 29], [28, 30], [29, 31], [30, 32],
    [27, 31], [28, 32]];
  // Fallback mat colour scale, used only when static/heatscale.js (the scales picked on the dashboard) isn't loaded:
  // the Leva scale (no load -> full weight: the dark grey of the empty mat, then navy -> slate -> salmon -> pale yellow).
  const RAMP = [[0.00, 27, 31, 40], [0.06, 21, 45, 79], [0.15, 22, 55, 100], [0.22, 35, 64, 111], [0.30, 82, 82, 123],
    [0.37, 114, 98, 113], [0.44, 178, 124, 116], [0.52, 225, 154, 121], [0.64, 235, 191, 127], [1.00, 246, 226, 186]];
  function ramp(t) {
    if (window.MDEHeat) return MDEHeat.ramp(t);      // the scale picked on the dashboard (static/heatscale.js)
    t = Math.max(0, Math.min(1, t || 0));
    for (let i = 1; i < RAMP.length; i++) {
      const [t1, r1, g1, b1] = RAMP[i];
      if (t <= t1) {
        const [t0, r0, g0, b0] = RAMP[i - 1];
        const k = (t - t0) / (t1 - t0);
        return [r0 + (r1 - r0) * k, g0 + (g1 - g0) * k, b0 + (b1 - b0) * k].map(Math.round);
      }
    }
    return RAMP[RAMP.length - 1].slice(1);
  }

  // ---- small vector helpers ----
  const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const mul = (a, s) => [a[0] * s, a[1] * s, a[2] * s];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const norm = (a) => Math.hypot(a[0], a[1], a[2]);
  const unit = (a) => { const n = norm(a) || 1; return [a[0] / n, a[1] / n, a[2] / n]; };
  const matT = (R) => [[R[0][0], R[1][0], R[2][0]], [R[0][1], R[1][1], R[2][1]], [R[0][2], R[1][2], R[2][2]]];
  const mv = (R, v) => [dot(R[0], v), dot(R[1], v), dot(R[2], v)];
  const finite = (p) => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite);
  // Scene colours for the dark and light themes (static/theme.js sets <html data-theme>); every view repaints when
  // the theme changes. The mat's empty surface is the mat colour scale's 'no load' (static/heatscale.js).
  const SCHEME = {
    dark: { bg: '#0f1218', grid: '#262b36', tagFill: '#e6e8ee', tagEdge: '#8b93a7', tagInk: '#151820', tagText: '#c7ccd8',
      side: '#2c3240', bottom: '#20242e', edge: '#4b5468', text: '#8b93a7', keyText: '#c9cfdc', ink: '#e6e8ee',
      good: '#3ccf91', mid: '#f2b84b', low: '#f25f5c', ghost: '#c77dff', z: '#4cc9f0', camA: '#fca50a', camB: '#4cc9f0' },
    light: { bg: '#f5f0ec', grid: '#ddd3c9', tagFill: '#ffffff', tagEdge: '#8a93a6', tagInk: '#14203e', tagText: '#586278',
      side: '#d8cec4', bottom: '#e6ded6', edge: '#b3a89c', text: '#586278', keyText: '#14203e', ink: '#14203e',
      good: '#169a64', mid: '#c98508', low: '#d0423a', ghost: '#8a3fd1', z: '#2e7fc4', camA: '#e08a00', camB: '#1f8fc0' },
  };
  const scheme = () => SCHEME[document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'];

  function create(container, opts = {}) {
    const canvas = document.createElement('canvas');
    canvas.className = 'mde3d';
    canvas.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;display:block;touch-action:none;cursor:grab;';
    canvas.setAttribute('role', 'img');
    canvas.setAttribute('aria-label', opts.ariaLabel || '3D view of the skeleton, cameras and tags');
    if (getComputedStyle(container).position === 'static') container.style.position = 'relative';
    container.append(canvas);
    const ctx = canvas.getContext('2d');
    let pc = scheme();                         // this frame's colours
    const st = {
      scene: { cameras: [], tags: [], mat: null }, skel: null, conf: null, src: null, ghost: null, ghostLabel: '',
      mat: null, fullScale: 1, label: '',
      up: [0, 0, 1], dirty: true, raf: 0,
      w: 0, h: 0, dpr: 1, empty: opts.emptyText || '',
    };
    // The camera (orbit target, angles, distance, the fitted 'home'), shared with the views linked to this one.
    // Only the view that owns it fits it to the scene; the others follow.
    const linked = !!(opts.linkTo && opts.linkTo._cam);
    const cam = linked ? opts.linkTo._cam : { target: [0, 0, 0], yaw: -0.8, pitch: 0.45, dist: 6, home: null, views: new Set() };
    function camMoved() { for (const r of cam.views) r(); }

    // "Up" in the world: a registered mat says it outright (mat.up, the bed's normal). Otherwise: tags lie in all
    // orientations, but phones usually film upright, so their image "down" axes (camera +y in world coordinates)
    // point at the floor. Without cameras, the world tag's z. A tag lying flat (its normal within 25 degrees of
    // that estimate) then gives the exact floor normal.
    function estimateUp(cams, tags, mat) {
      if (mat && finite(mat.up) && norm(mat.up) > 0) return unit(mat.up);
      let g = [0, 0, 0];
      for (const c of cams) if (c.R) g = add(g, matT(c.R)[1]);
      const est = norm(g) > 0.3 ? unit(mul(g, -1)) : [0, 0, 1];
      let flat = [0, 0, 0];
      for (const t of tags || []) {
        if (!t.R) continue;
        const n = [t.R[0][2], t.R[1][2], t.R[2][2]];          // the tag's z axis in the world
        const c = dot(n, est);
        if (Math.abs(c) > Math.cos(25 * Math.PI / 180)) flat = add(flat, mul(n, Math.sign(c)));
      }
      return norm(flat) > 0.5 ? unit(flat) : est;
    }
    function sceneBounds() {
      const pts = [];
      for (const c of st.scene.cameras) if (finite(c.position)) pts.push(c.position);
      for (const t of st.scene.tags) if (finite(t.centre)) pts.push(t.centre);
      if (st.scene.mat) pts.push(...st.scene.mat.corners);
      if (st.skel) for (const p of st.skel) if (finite(p)) pts.push(p);
      if (!pts.length) pts.push([0, 0, 0]);
      const c = mul(pts.reduce(add, [0, 0, 0]), 1 / pts.length);
      const r = Math.max(1, ...pts.map((p) => norm(sub(p, c))));
      return { c, r };
    }
    // The room a person on the mat takes up: the mat, 25 cm past each end (feet), and 0.9 m above it (sitting up).
    function matRoom(C) {
      if (!C.every(finite)) return C;
      const along = unit(sub(C[1], C[0]));
      const ends = [[C[0], -1], [C[3], -1], [C[1], 1], [C[2], 1]].map(([p, s]) => add(p, mul(along, 0.25 * s)));
      return [...ends, ...ends.map((p) => add(p, mul(st.up, 0.9)))];
    }
    function fit() {
      if (linked) { redraw(); return; }       // the owning view fits the shared camera
      // Aim at the middle of the tags / mat (where the person is), from between the cameras, looking down a bit.
      const matOnly = opts.fit === 'mat' && !!st.scene.mat;
      const focus = matOnly ? st.scene.mat.corners.filter(finite)
        : [...st.scene.tags.map((t) => t.centre), ...(st.scene.mat ? st.scene.mat.corners : [])].filter(finite);
      const b = sceneBounds();
      cam.target = focus.length ? mul(focus.reduce(add, [0, 0, 0]), 1 / focus.length) : b.c;
      cam.target = add(cam.target, mul(st.up, matOnly ? 0.3 : 0.5));
      const from = finite(st.scene.viewFrom) ? [st.scene.viewFrom] : st.scene.cameras.filter((c) => finite(c.position)).map((c) => c.position);
      if (from.length) {
        const mid = mul(from.reduce((a, c) => add(a, c), [0, 0, 0]), 1 / from.length);
        const d = sub(mid, cam.target);
        const [e1, e2] = basis();
        cam.yaw = Math.atan2(dot(d, e2), dot(d, e1));
      }
      cam.pitch = matOnly ? 0.6 : 0.5;
      // Back off until everything (cameras, tags, mat, skeleton) is inside the view, with a margin.
      const pts = (matOnly ? matRoom(st.scene.mat.corners)
        : [...st.scene.cameras.map((c) => c.position), ...st.scene.tags.map((t) => t.centre),
          ...(st.scene.mat ? st.scene.mat.corners : []), ...(st.skel || [])]).filter(finite);
      cam.dist = matOnly ? 0.6 : Math.max(1.5, b.r * 0.8);
      if (st.w > 1 && st.h > 1 && pts.length) {
        for (let k = 0; k < 40; k++) {
          setupProjection();
          const inside = pts.every((q) => {
            const s2 = project(q);
            return s2 && s2[0] > st.w * 0.08 && s2[0] < st.w * 0.92 && s2[1] > st.h * 0.1 && s2[1] < st.h * 0.92;
          });
          if (inside) break;
          cam.dist *= matOnly ? 1.06 : 1.12;
        }
      } else {
        cam.dist = Math.max(2.5, b.r * 2.2);
      }
      cam.home = { target: cam.target.slice(), yaw: cam.yaw, pitch: cam.pitch, dist: cam.dist };
      camMoved();
    }
    function basis() {                       // two horizontal axes perpendicular to "up"
      const a = Math.abs(st.up[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
      const e1 = unit(cross(a, st.up));
      return [e1, cross(st.up, e1)];
    }
    function eye() {
      const [e1, e2] = basis();
      const h = Math.cos(cam.pitch), v = Math.sin(cam.pitch);
      const dir = add(add(mul(e1, Math.cos(cam.yaw) * h), mul(e2, Math.sin(cam.yaw) * h)), mul(st.up, v));
      return add(cam.target, mul(dir, cam.dist));
    }
    let P = null;                            // projection of the current frame
    function setupProjection() {
      const E = eye();
      const f = unit(sub(cam.target, E));
      const r = unit(cross(f, st.up));
      const u = cross(r, f);
      const focal = 0.5 * st.h / Math.tan((opts.fovDeg || 45) * Math.PI / 360);
      P = { E, f, r, u, focal, cx: st.w / 2, cy: st.h / 2 };
    }
    function project(p) {                    // -> [x, y, depth] or null behind the eye
      const d = sub(p, P.E);
      const z = dot(d, P.f);
      if (z < 0.05) return null;
      return [P.cx + P.focal * dot(d, P.r) / z, P.cy - P.focal * dot(d, P.u) / z, z];
    }
    // The mat as an opaque slab: its top surface is the registered rectangle, MAT_T thick below it.
    const MAT_T = 0.015;
    let slab = null;                         // this frame's slab, from setupSlab()
    function setupSlab() {
      const m = st.scene.mat;
      slab = null;
      if (!m || !m.corners || m.corners.length !== 4 || !m.corners.every(finite)) return;
      const c = m.corners, ex = sub(c[1], c[0]), ey = sub(c[3], c[0]);
      let n = unit(cross(ex, ey));
      if (dot(n, st.up) < 0) n = mul(n, -1);                     // the top faces up
      const lx = norm(ex), ly = norm(ey);
      slab = { c, n, o: c[0], ux: mul(ex, 1 / lx), uy: mul(ey, 1 / ly), lx, ly,
        bottom: c.map((q) => sub(q, mul(n, MAT_T))) };
    }
    // Is p hidden from the eye by the mat? Only when the sight line crosses the mat's plane inside the mat and p
    // is clearly on the far side (a joint resting on or just under the surface stays visible).
    function hidden(p) {
      if (!slab) return false;
      const hE = dot(sub(P.E, slab.o), slab.n), hP = dot(sub(p, slab.o), slab.n);
      const far = hE > 0 ? hP < -MAT_T - 0.03 : hP > 0.03;
      if (!far || Math.abs(hE - hP) < 1e-9) return false;
      const t = hE / (hE - hP);
      const q = add(P.E, mul(sub(p, P.E), t));
      const d = sub(q, slab.o), x = dot(d, slab.ux), y = dot(d, slab.uy);
      return x >= 0 && x <= slab.lx && y >= 0 && y <= slab.ly;
    }
    function line(a, b, color, width = 1, alpha = 1, dash = null, occlude = false) {
      if (occlude && slab && (hidden(a) || hidden(b) || hidden(mul(add(a, b), 0.5)))) {
        const k = 12;                                            // draw only the visible pieces
        for (let i = 0; i < k; i++) {
          const p0 = add(a, mul(sub(b, a), i / k)), p1 = add(a, mul(sub(b, a), (i + 1) / k));
          if (!hidden(add(p0, mul(sub(p1, p0), 0.5)))) line(p0, p1, color, width, alpha, dash);
        }
        return;
      }
      const pa = project(a), pb = project(b);
      if (!pa || !pb) return;
      ctx.globalAlpha = alpha;
      ctx.strokeStyle = color; ctx.lineWidth = width;
      if (dash) ctx.setLineDash(dash);
      ctx.beginPath(); ctx.moveTo(pa[0], pa[1]); ctx.lineTo(pb[0], pb[1]); ctx.stroke();
      if (dash) ctx.setLineDash([]);
      ctx.globalAlpha = 1;
    }
    function poly(pts, fill, stroke, alpha = 1) {
      const pp = pts.map(project);
      if (pp.some((p) => !p)) return;
      ctx.globalAlpha = alpha;
      ctx.beginPath();
      pp.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
      ctx.closePath();
      if (fill) { ctx.fillStyle = fill; ctx.fill(); }
      if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = 1; ctx.stroke(); }
      ctx.globalAlpha = 1;
    }
    function text(p, s, color, dx = 4, dy = -4) {
      const q = project(p);
      if (!q) return;
      ctx.fillStyle = color; ctx.font = '11px ui-monospace, "SF Mono", Menlo, monospace';
      ctx.fillText(s, q[0] + dx, q[1] + dy);
    }

    function drawGrid() {
      // A 0.5 m grid on the floor plane: through the lowest tag or mat corner, perpendicular to "up".
      const pts = [...st.scene.tags.map((t) => t.centre), ...(st.scene.mat ? st.scene.mat.corners : [])].filter(finite);
      const h = pts.length ? Math.min(...pts.map((p) => dot(p, st.up))) : 0;
      const [e1, e2] = basis();
      const c0 = add(sub(cam.target, mul(st.up, dot(cam.target, st.up))), mul(st.up, h));
      const n = 8, s = 0.5;
      for (let i = -n; i <= n; i++) {
        const major = i % 2 === 0;
        line(add(c0, add(mul(e1, i * s), mul(e2, -n * s))), add(c0, add(mul(e1, i * s), mul(e2, n * s))), pc.grid, 1, major ? 0.9 : 0.5);
        line(add(c0, add(mul(e2, i * s), mul(e1, -n * s))), add(c0, add(mul(e2, i * s), mul(e1, n * s))), pc.grid, 1, major ? 0.9 : 0.5);
      }
    }
    function drawAxes() {
      if (opts.axes === false) return;                 // the world origin's x / y / z (off on the Live page)
      const o = [0, 0, 0];
      line(o, [0.3, 0, 0], pc.low, 2); line(o, [0, 0.3, 0], pc.good, 2); line(o, [0, 0, 0.3], pc.z, 2);
    }
    function tagCorners(t) {
      const s = (t.size_m || 0.1) / 2;
      return [[-s, s, 0], [s, s, 0], [s, -s, 0], [-s, -s, 0]].map((c) => add(mv(t.R, c), t.centre));
    }
    function drawTags() {
      for (const t of st.scene.tags) {
        if (!t.R || !finite(t.centre)) continue;
        const c = tagCorners(t);
        poly(c, pc.tagFill, pc.tagEdge, 0.85);
        const s = (t.size_m || 0.1) * 0.3;     // an inner black square, like a printed tag
        poly([[-s, s, 0], [s, s, 0], [s, -s, 0], [-s, -s, 0]].map((q) => add(mv(t.R, q), t.centre)), pc.tagInk, null, 0.9);
        text(c[1], `tag ${t.id}`, pc.tagText);
      }
    }
    function matPoint(c, u, v) {
      const [a, b, d, e] = c;   // r1c1, r1cN, rRcN, rRc1; u along columns, v along rows
      return [0, 1, 2].map((k) => (1 - u) * (1 - v) * a[k] + u * (1 - v) * b[k] + u * v * d[k] + (1 - u) * v * e[k]);
    }
    function drawMat() {
      const m = st.scene.mat;
      if (!slab) return;
      // faces of the slab that face the eye (a convex box: those never overlap each other)
      const { c, bottom, n } = slab;
      const sides = [0, 1, 2, 3].map((i) => [c[i], c[(i + 1) % 4], bottom[(i + 1) % 4], bottom[i]]);
      const centre = mul(c.reduce(add), 0.25);
      for (const f of sides) {
        const fc = mul(f.reduce(add), 0.25), out = sub(fc, add(centre, mul(n, -MAT_T / 2)));
        if (dot(out, sub(P.E, fc)) > 0) poly(f, pc.side, pc.edge, 1);
      }
      const above = dot(sub(P.E, c[0]), n) > 0;
      if (!above) { poly(bottom, pc.bottom, pc.edge, 1); return; }
      const z0 = ramp(0);                      // the empty mat: the colour scale's 'no load'
      poly(c, `rgb(${z0[0]},${z0[1]},${z0[2]})`, pc.edge, 1);
      const vals = st.mat, R = m.rows || 18, C = m.cols || 64;
      if (vals && vals.length === R * C) {
        const fs = st.fullScale || 1;
        for (let r = 0; r < R; r++) {
          for (let c = 0; c < C; c++) {
            const t = vals[r * C + c] / fs;
            if (!(t > 0.02)) continue;
            const [cr, cg, cb] = ramp(t);
            poly([matPoint(m.corners, c / C, r / R), matPoint(m.corners, (c + 1) / C, r / R),
              matPoint(m.corners, (c + 1) / C, (r + 1) / R), matPoint(m.corners, c / C, (r + 1) / R)],
            `rgb(${cr},${cg},${cb})`, null, 1);
          }
        }
      }
      if (opts.matLabel !== false) text(m.corners[0], m.source === 'fit' ? 'mat r1c1 (fitted)' : 'mat r1c1', pc.text);
    }
    function drawCameras() {
      for (const cam of st.scene.cameras) {
        if (!cam.R || !finite(cam.position)) continue;
        const color = cam.color || ({ camA: pc.camA, camB: pc.camB })[cam.name] || pc.ink;
        const Rt = matT(cam.R), C = cam.position, K = cam.K || {};
        const [w, h] = cam.size || [1, 1];
        const d = 0.35;
        const corners = [[0, 0], [w, 0], [w, h], [0, h]].map(([u, v]) => {
          const x = K.fx ? ((u - K.cx) / K.fx) * d : (u / w - 0.5) * d;
          const y = K.fy ? ((v - K.cy) / K.fy) * d : (v / h - 0.5) * d;
          return add(mv(Rt, [x, y, d]), C);
        });
        for (const c of corners) line(C, c, color, 1.2, 0.9);
        poly(corners, null, color, 0.9);
        line(corners[0], corners[1], color, 2.5, 0.9);           // the image's top edge
        const q = project(C);
        if (q) { ctx.fillStyle = color; ctx.beginPath(); ctx.arc(q[0], q[1], 3, 0, 2 * Math.PI); ctx.fill(); }
        text(C, cam.name, color, 6, -6);
      }
    }
    function confColor(c) {
      if (c == null) return pc.ink;
      return c >= 0.7 ? pc.good : c >= 0.4 ? pc.mid : pc.low;
    }
    // How a joint was placed: 2 = both cameras (solid), 1 = one camera (dimmer, dashed), 0 = interpolated (faint, dotted).
    const SRC_STYLE = { 2: { alpha: 0.95, dash: null, r: 3 }, 1: { alpha: 0.6, dash: [6, 4], r: 2.5 }, 0: { alpha: 0.35, dash: [2, 4], r: 2 } };
    const SK = opts.skeletonScale > 0 ? opts.skeletonScale : 1;   // bone width and joint size, x this
    function srcOf(i) {
      const v = st.src ? st.src[i] : 2;
      return v === 0 || v === 1 ? v : 2;
    }
    function drawSkeleton() {
      const pts = st.skel;
      if (!pts) return;
      const conf = st.conf;
      ctx.lineCap = 'round';
      for (const [i, j] of BONES) {
        const a = pts[i], b = pts[j];
        if (!finite(a) || !finite(b)) continue;
        const c = conf ? Math.min(conf[i] ?? 1, conf[j] ?? 1) : null;
        const sty = SRC_STYLE[Math.min(srcOf(i), srcOf(j))];
        line(a, b, confColor(c), 3 * SK, sty.alpha, sty.dash && sty.dash.map((d) => d * SK), true);
      }
      const order = pts.map((p, i) => [p, i]).filter(([p]) => finite(p) && !hidden(p))
        .map(([p, i]) => [project(p), i]).filter(([q]) => q).sort((x, y) => y[0][2] - x[0][2]);
      for (const [q, i] of order) {
        const sty = SRC_STYLE[srcOf(i)];
        ctx.globalAlpha = sty.alpha;
        ctx.fillStyle = confColor(conf ? conf[i] : null);
        ctx.beginPath(); ctx.arc(q[0], q[1], (i === 0 ? sty.r + 1 : sty.r) * SK, 0, 2 * Math.PI); ctx.fill();
        ctx.globalAlpha = 1;
      }
    }
    function drawGhost() {
      const pts = st.ghost;
      if (!pts) return;
      const GHOST = pc.ghost;
      ctx.lineCap = 'round';
      for (const [i, j] of BONES) if (finite(pts[i]) && finite(pts[j])) line(pts[i], pts[j], GHOST, 3 * SK, 0.9, null, true);
      // a model's 17 joints have no eyes or ears: join the nose to the middle of the shoulders, so the head reads
      if (finite(pts[0]) && finite(pts[11]) && finite(pts[12]) && ![1, 2, 3, 4, 5, 6, 7, 8].some((k) => finite(pts[k]))) {
        line(pts[0], mul(add(pts[11], pts[12]), 0.5), GHOST, 3 * SK, 0.9, null, true);
      }
      ctx.fillStyle = GHOST;
      for (const p of pts) {
        const q = finite(p) && !hidden(p) ? project(p) : null;
        if (q) { ctx.beginPath(); ctx.arc(q[0], q[1], 3 * SK, 0, 2 * Math.PI); ctx.fill(); }
      }
      // key, top right: which skeleton is which
      ctx.font = '11px ui-monospace, "SF Mono", Menlo, monospace';
      const items = [...(st.skel ? [[pc.good, 'cameras']] : []), [GHOST, st.ghostLabel || 'model']];
      let y = 15;
      for (const [col, text] of items) {
        const w = ctx.measureText(text).width;
        const x = st.w - 8 - w;
        ctx.fillStyle = col; ctx.fillRect(x - 16, y - 7, 11, 3);
        ctx.fillStyle = pc.keyText; ctx.fillText(text, x, y);
        y += 15;
      }
    }
    // A key for the line styles, shown only while some joint was placed from one camera or filled.
    function drawSourceKey() {
      const pts = st.skel, src = st.src;
      if (!pts || !src) return;
      let seen = 0;
      for (let i = 0; i < pts.length; i++) if (finite(pts[i]) && (src[i] === 0 || src[i] === 1)) { seen = 1; break; }
      if (!seen) return;
      const items = [[2, 'both cameras'], [1, 'one camera'], [0, 'filled']];
      ctx.font = '10px ui-monospace, "SF Mono", Menlo, monospace';
      let x = 8;
      const y = st.h - 9;
      for (const [k, text] of items) {
        const sty = SRC_STYLE[k];
        ctx.globalAlpha = sty.alpha; ctx.strokeStyle = pc.ink; ctx.lineWidth = 2;
        if (sty.dash) ctx.setLineDash(sty.dash);
        ctx.beginPath(); ctx.moveTo(x, y - 3); ctx.lineTo(x + 18, y - 3); ctx.stroke();
        ctx.setLineDash([]); ctx.globalAlpha = 1;
        ctx.fillStyle = pc.text; ctx.fillText(text, x + 22, y);
        x += 22 + ctx.measureText(text).width + 12;
      }
    }
    function draw() {
      st.raf = 0;
      if (!st.dirty) return;
      st.dirty = false;
      pc = scheme();
      ctx.setTransform(st.dpr, 0, 0, st.dpr, 0, 0);
      ctx.fillStyle = opts.background || pc.bg;
      ctx.fillRect(0, 0, st.w, st.h);
      if (!st.w || !st.h) return;
      setupProjection();
      setupSlab();
      drawGrid();
      drawMat();
      drawTags();
      drawAxes();
      drawCameras();
      drawSkeleton();
      drawGhost();
      drawSourceKey();
      ctx.fillStyle = pc.text; ctx.font = '11px ui-monospace, "SF Mono", Menlo, monospace';
      if (st.label) ctx.fillText(st.label, 8, 15);
      if (!st.scene.cameras.length && !st.scene.tags.length && !st.skel && st.empty) {
        ctx.textAlign = 'center'; ctx.fillText(st.empty, st.w / 2, st.h / 2); ctx.textAlign = 'left';
      }
    }
    function redraw() {
      st.dirty = true;
      if (!st.raf) st.raf = requestAnimationFrame(draw);
    }
    function resize() {
      const r = canvas.getBoundingClientRect();
      const first = st.w <= 1 || st.h <= 1;
      st.dpr = window.devicePixelRatio || 1;
      st.w = Math.max(1, r.width); st.h = Math.max(1, r.height);
      canvas.width = Math.round(st.w * st.dpr); canvas.height = Math.round(st.h * st.dpr);
      if (first && cam.home && st.w > 1) fit();      // the first fit had no size to work with
      redraw();
    }

    // ---- interaction ----
    let drag = null;
    canvas.addEventListener('contextmenu', (e) => e.preventDefault());
    canvas.addEventListener('pointerdown', (e) => {
      drag = { x: e.clientX, y: e.clientY, pan: e.shiftKey || e.button === 1 || e.button === 2 };
      canvas.setPointerCapture(e.pointerId);
      canvas.style.cursor = 'grabbing';
    });
    canvas.addEventListener('pointermove', (e) => {
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      drag.x = e.clientX; drag.y = e.clientY;
      if (drag.pan) {
        setupProjection();
        const k = cam.dist / P.focal;
        cam.target = add(cam.target, add(mul(P.r, -dx * k), mul(P.u, dy * k)));
      } else {
        cam.yaw -= dx * 0.008;
        cam.pitch = Math.max(-1.45, Math.min(1.45, cam.pitch + dy * 0.008));
      }
      camMoved();
    });
    const end = () => { drag = null; canvas.style.cursor = 'grab'; };
    canvas.addEventListener('pointerup', end);
    canvas.addEventListener('pointercancel', end);
    canvas.addEventListener('wheel', (e) => {
      e.preventDefault();
      cam.dist = Math.max(0.5, Math.min(60, cam.dist * Math.exp(e.deltaY * (e.ctrlKey ? 0.01 : 0.0015))));
      camMoved();
    }, { passive: false });
    canvas.addEventListener('dblclick', () => { if (cam.home) Object.assign(cam, structuredClone(cam.home)); else fit(); camMoved(); });
    const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(resize) : null;
    if (ro) ro.observe(container); else window.addEventListener('resize', resize);
    cam.views.add(redraw);
    window.addEventListener('leva-theme', redraw);   // light / dark switched (static/theme.js): repaint
    resize();

    const view = {
      canvas,
      _cam: cam,
      setScene(scene) {
        const had = st.scene.cameras.length || st.scene.tags.length;
        st.scene = { cameras: (scene && scene.cameras) || [], tags: (scene && scene.tags) || [], mat: (scene && scene.mat) || null,
          viewFrom: (scene && scene.viewFrom) || null };
        st.up = scene && Array.isArray(scene.up) ? unit(scene.up) : estimateUp(st.scene.cameras, st.scene.tags, st.scene.mat);
        if (!had || (scene && scene.refit)) fit();
        redraw();
      },
      setSkeleton(points, conf, src) {
        st.skel = Array.isArray(points) ? points : null;
        st.conf = Array.isArray(conf) ? conf : null;
        st.src = Array.isArray(src) || ArrayBuffer.isView(src) ? src : null;
        if (!cam.home && st.skel) fit();
        redraw();
      },
      setGhost(points, label) {
        st.ghost = Array.isArray(points) ? points : null;
        st.ghostLabel = label || '';
        redraw();
      },
      setMat(values, fullScale) { st.mat = values || null; st.fullScale = fullScale || 1; if (st.scene.mat) redraw(); },
      setLabel(t) { st.label = t || ''; redraw(); },
      resetView() { if (linked && opts.linkTo.resetView) opts.linkTo.resetView(); else fit(); },
      resize,
      destroy() { cam.views.delete(redraw); window.removeEventListener('leva-theme', redraw); if (ro) ro.disconnect(); else window.removeEventListener('resize', resize); if (st.raf) cancelAnimationFrame(st.raf); canvas.remove(); },
    };
    return view;
  }

  window.MDE3D = { create, BONES, ramp };
})();
