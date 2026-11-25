// Live 3D for the dashboard (static/live.js; loaded after the dashboard's own script, whose top-level helpers
// el, post, app, isNum, SLOTS are global here). Polls GET /api/live_pose about 10 times a second, but only while
// Live 3D is on, the tab is visible and the card is open (the recorder stops the pose model ~3 s after the last
// poll). Draws the 3D skeleton with the shared view (static/view3d.js, MDE3D) in #live3dBody, and the 2D
// skeletons over the camera previews; without a calibration it shows the 2D overlays only. Joints placed from one
// camera, or held across a gap, are drawn dimmer (pose3d.src); the overlays hide joints below the Pose settings'
// visibility_min.
(function () {
  'use strict';
  const body = document.getElementById('live3dBody');
  const note = document.getElementById('live3dNote');
  const controls = document.getElementById('live3dControls');
  if (!body || !note || !controls) return;
  const ON_KEY = 'mde-live3d-on';
  const COLORS = { camA: '#fca50a', camB: '#4cc9f0' };
  let on = true;
  let collapsed = false;
  try { on = localStorage.getItem(ON_KEY) !== '0'; } catch { /* storage off */ }
  try { collapsed = localStorage.getItem('mde-live3d-collapsed') === '1'; } catch { /* storage off */ }
  let view = null;
  let timer = null;
  let inflight = false;
  let sceneSig = '';
  let last = null;

  // ---- controls and messages ---------------------------------------------------------------------
  const chk = document.createElement('input');
  chk.type = 'checkbox';
  chk.checked = on;
  const lab = document.createElement('label');
  lab.className = 'note';
  lab.title = 'Run the pose model on both previews (about a quarter of one CPU core); it pauses when nobody looks';
  lab.append(chk, ' on');
  controls.append(lab);
  const msg = document.createElement('div');
  msg.setAttribute('role', 'status');
  msg.style.cssText = 'position:absolute;inset:0;display:flex;align-items:center;justify-content:center;text-align:center;'
    + 'padding:16px;color:var(--muted);font-size:13px;pointer-events:none;';
  body.append(msg);

  chk.addEventListener('change', () => {
    on = chk.checked;
    try { localStorage.setItem(ON_KEY, on ? '1' : '0'); } catch { /* storage off */ }
    post('/api/live_pose/settings', { enabled: on });
    if (!on) { clearOverlays(); showState({ state: 'off' }); }
    schedule(0);
  });
  window.addEventListener('live3d-collapsed', (e) => { collapsed = !!e.detail; if (collapsed) clearOverlays(); schedule(0); });
  document.addEventListener('visibilitychange', () => schedule(0));

  const active = () => on && !document.hidden && !collapsed;

  function ensureView() {
    if (view || !window.MDE3D) return view;
    view = window.MDE3D.create(body);
    body.append(msg);                       // keep the message above the canvas
    return view;
  }

  // ---- 2D overlays on the previews ---------------------------------------------------------------
  const overlays = {};
  function overlayFor(slot) {
    const screen = document.querySelector(`#card-${slot} .screen`);
    if (!screen) return null;
    let o = overlays[slot];
    if (!o || !o.isConnected || o.parentNode !== screen) {
      o = document.createElement('canvas');
      o.className = 'live2d';
      o.setAttribute('aria-hidden', 'true');
      o.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none;';
      const img = screen.querySelector('img');
      if (img && img.nextSibling) screen.insertBefore(o, img.nextSibling); else screen.append(o);
      overlays[slot] = o;
    }
    return o;
  }
  function clearOverlays() {
    for (const slot of Object.keys(overlays)) {
      const o = overlays[slot];
      if (o) o.getContext('2d').clearRect(0, 0, o.width, o.height);
    }
  }
  function drawOverlay(slot, f, vmin) {
    const o = overlayFor(slot);
    if (!o) return;
    const dpr = window.devicePixelRatio || 1;
    const W = o.clientWidth, H = o.clientHeight;
    if (o.width !== Math.round(W * dpr) || o.height !== Math.round(H * dpr)) {
      o.width = Math.round(W * dpr);
      o.height = Math.round(H * dpr);
    }
    const ctx = o.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    if (!f || !f.points || !f.w || !f.h || f.age_ms > 1200) return;
    const vm = isNum(vmin) ? vmin : 0.5;
    const s = Math.min(W / f.w, H / f.h);                  // the img is object-fit: contain
    const ox = (W - f.w * s) / 2, oy = (H - f.h * s) / 2;
    const P = f.points.map((p) => [ox + p[0] * s, oy + p[1] * s, p[2]]);
    const bones = (window.MDE3D && window.MDE3D.BONES) || [];
    ctx.lineWidth = 2;
    ctx.lineCap = 'round';
    ctx.strokeStyle = COLORS[slot] || '#fff';
    for (const [i, j] of bones) {
      const a = P[i], b = P[j];
      if (!a || !b) continue;
      const v = Math.min(a[2], b[2]);
      if (v < vm) continue;
      ctx.globalAlpha = 0.35 + 0.6 * v;
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
    }
    for (const p of P) {
      if (p[2] < vm) continue;
      ctx.globalAlpha = 0.4 + 0.6 * p[2];
      ctx.fillStyle = p[2] >= Math.max(0.7, vm) ? '#3ccf91' : '#f2b84b';
      ctx.beginPath(); ctx.arc(p[0], p[1], 2.4, 0, 2 * Math.PI); ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  // ---- state text ---------------------------------------------------------------------------------
  function showState(j) {
    const st = j.state;
    const parts = [];
    let message = '';
    if (st === 'off') message = 'Live 3D is off.';
    else if (st === 'idle' || st === 'starting') message = j.detail ? `Starting… (${j.detail})` : 'Starting…';
    else if (st === 'unavailable') message = `Live 3D unavailable: ${j.detail || 'the pose environment is missing'}`;
    else if (st === 'no_calibration') message = '3D needs one processed take of these two phones (copied and run through 3D). Showing the 2D skeletons on the previews.';
    else if (st === 'running' && !(j.pose3d && j.pose3d.points && j.pose3d.points.some(Boolean))) message = 'No person seen by both cameras.';
    msg.textContent = message;
    msg.style.display = message ? 'flex' : 'none';
    const set = j.settings || null;
    if (j.calibration) parts.push(j.calibration.label);
    if (set && set.model && !j.demo) parts.push(`${set.model} model${set.contrast_boost ? ' + contrast boost' : ''}`);
    if (set && set.pending && st === 'running') parts.push('applying settings…');
    if (j.fps && st === 'running') parts.push(`${isNum(j.fps.pairs) ? j.fps.pairs.toFixed(0) : '–'} fps`);
    const src = j.pose3d && j.pose3d.src;
    if (src && st === 'running') {
      const one = src.filter((v) => v === 1).length, held = src.filter((v) => v === 0).length;
      if (one) parts.push(`${one} joint${one === 1 ? '' : 's'} from one camera`);
      if (held) parts.push(`${held} held`);
    }
    if (isNum(j.cpu_pct) && !j.demo) parts.push(`CPU ${j.cpu_pct}%`);
    if (j.recording_capped && st === 'running') parts.push('reduced while recording');
    if (j.demo) parts.push('simulated');
    note.textContent = parts.join(' · ');
    const how = set ? `Pose settings in effect: ${set.model || '–'} model, up to ${set.live_fps} fps (now ${set.fps_target}), `
      + `joints from visibility ${set.visibility_min}, two-camera agreement ${set.reproj_gate_px} px, `
      + `${set.single_view ? 'completed from one camera' : 'both cameras only'}, gaps up to ${set.max_gap_s} s, `
      + `smoothing ${set.smoothing}${set.note ? '. ' + set.note : ''}` : '';
    note.title = [j.calibration && j.calibration.warning, j.detail, how].filter(Boolean).join('\n');
    note.classList.toggle('warn-t', !!(j.calibration && j.calibration.warning));
  }

  // ---- polling ------------------------------------------------------------------------------------
  function schedule(ms) {
    clearTimeout(timer);
    timer = null;
    if (!active()) return;
    timer = setTimeout(poll, ms);
  }

  async function poll() {
    if (!active() || inflight) { schedule(200); return; }
    inflight = true;
    const t0 = performance.now();
    let wait = 0;                      // ms before the next poll when the server can't give a pose (0 = normal pace)
    try {
      const r = await fetch('/api/live_pose', { cache: 'no-store' });
      if (r.status === 404) { wait = 10000; showState({ state: 'unavailable', detail: 'live.py is not running' }); return; }
      const j = await r.json();
      last = j;
      if (!active()) return;
      showState(j);
      const v = ensureView();
      if (v) {
        const sig = JSON.stringify(j.scene);
        if (sig !== sceneSig) { sceneSig = sig; v.setScene(j.scene || { cameras: [], tags: [], mat: null }); }
        const p = j.pose3d;
        if (p && p.age_ms < 1500 && j.scene) v.setSkeleton(p.points, p.conf, p.src || null); else v.setSkeleton(null);
        const lf = typeof app !== 'undefined' && app.latest ? app.latest.latest_frame : null;   // a global const, not on window
        if (j.scene && j.scene.mat && lf && Array.isArray(lf.values)) {
          const fs = (typeof mat !== 'undefined' && mat && isNum(mat.fullScaleMv)) ? mat.fullScaleMv : (lf.saturation_mv || 3000);
          v.setMat(lf.values, fs);
        }
        v.setLabel(j.calibration && j.calibration.warning ? `⚠ ${j.calibration.warning}` : '');
      }
      const vmin = j.settings ? j.settings.visibility_min : null;
      for (const slot of ['camA', 'camB']) drawOverlay(slot, j.frames ? j.frames[slot] : null, vmin);
    } catch (e) {
      wait = 2000;
      showState({ state: 'unavailable', detail: e.message });
    } finally {
      inflight = false;
      schedule(wait || Math.max(20, 100 - (performance.now() - t0)));
    }
  }

  window.addEventListener('resize', () => {
    if (!last) return;
    for (const slot of ['camA', 'camB']) drawOverlay(slot, last.frames ? last.frames[slot] : null, last.settings ? last.settings.visibility_min : null);
  });
  if (on) post('/api/live_pose/settings', { enabled: true });
  else showState({ state: 'off' });
  schedule(300);
})();
