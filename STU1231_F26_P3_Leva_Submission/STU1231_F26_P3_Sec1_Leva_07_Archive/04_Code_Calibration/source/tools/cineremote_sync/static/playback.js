// Playback of a past take: both clips, the 3D skeleton, the mat, heart rate and room, on one clock (t_ns).
// Opened from Recent takes (▶). Data comes from playback.py (/api/playback/<take>/...). Uses the dashboard's
// globals ($, el, post, banner, isNum, fmtClock, mat, plot, MONO, COL) and the shared 3D view (MDE3D).
'use strict';
(function () {
  const CSS = `
  .pbk-back { position: fixed; inset: 0; z-index: 40; background: rgba(5, 7, 10, 0.72); display: flex; align-items: center; justify-content: center; }
  .pbk { width: min(1500px, 96vw); height: min(940px, 94vh); background: var(--bg); border: 1px solid #343b4c; border-radius: 12px;
         box-shadow: 0 18px 50px rgba(0, 0, 0, 0.6); display: flex; flex-direction: column; overflow: hidden; outline: none; }
  .pbk-head { display: flex; align-items: center; gap: 10px; padding: 8px 12px; border-bottom: 1px solid var(--line); background: var(--panel); }
  .pbk-head b { font-family: var(--mono); font-size: 13px; }
  .pbk-head .muted { font-size: 12px; }
  .pbk-grid { flex: 1; min-height: 0; display: grid; gap: 8px; padding: 8px 10px;
              grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1.25fr); grid-template-rows: minmax(0, 1.9fr) minmax(0, 1fr);
              grid-template-areas: "va vb v3" "mat mat side"; }
  .pbk-box { position: relative; background: #07090c; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; min-height: 0; }
  .pbk-vid video { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%); width: 100%; height: 100%; object-fit: contain; background: #000; }
  .pbk-vid.outside video { opacity: 0.25; }
  .pbk-tag { position: absolute; left: 8px; top: 6px; font: 11px var(--mono); color: var(--text); background: rgba(13, 15, 19, 0.75);
             border-radius: 6px; padding: 1px 6px; pointer-events: none; z-index: 2; }
  .pbk-tr { position: absolute; right: 6px; top: 4px; display: flex; gap: 4px; z-index: 2; }
  .pbk-tr button { font-size: 11px; padding: 0 6px; border-radius: 5px; background: rgba(34, 39, 52, 0.85); }
  .pbk-msg { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px;
             text-align: center; padding: 14px; color: var(--muted); font-size: 12px; z-index: 1; }
  .pbk-msg b { color: var(--text); font-size: 13px; }
  .pbk-3d { grid-area: v3; }
  .pbk-3db { grid-area: v3b; display: none; }
  /* Side by side: the cameras' skeleton and the model's in two views (one camera for both). Each video column
     is as wide as its clip at full height (set from the clip's shape: --pbk-va / --pbk-vb), the rest is 3D. */
  .pbk-grid.split { grid-template-columns: var(--pbk-va, minmax(0, 0.6fr)) var(--pbk-vb, minmax(0, 0.6fr)) minmax(0, 1fr) minmax(0, 1fr);
                    grid-template-areas: "va vb v3 v3b" "mat mat mat side"; }
  .pbk-grid.split .pbk-3db { display: block; }
  .pbk-seg { display: inline-flex; border: 1px solid var(--line); border-radius: 7px; overflow: hidden; }
  .pbk-seg button { font-size: 12px; padding: 2px 8px; border: 0; border-radius: 0; background: transparent; color: var(--muted); }
  .pbk-seg button[aria-pressed="true"] { background: #2a3040; color: var(--text); }
  .pbk-seg button:disabled { opacity: 0.45; }
  .pbk-pred { position: absolute; right: 8px; bottom: 6px; font: 11px var(--mono); color: #e3d0ff; background: rgba(13, 15, 19, 0.75);
              border-radius: 6px; padding: 1px 6px; z-index: 2; }
  .pbk-labels { position: absolute; right: 8px; top: 24px; display: flex; flex-direction: column; align-items: flex-end; gap: 4px;
             width: min(70%, 420px); pointer-events: none; z-index: 2; }
  .pbk-label { font: 11px var(--mono); color: #e8ecf2; background: rgba(13, 15, 19, 0.82); border-radius: 6px; padding: 2px 7px;
            border-left: 3px solid var(--ev, #e8ecf2); text-align: left; line-height: 1.35; white-space: normal;
            max-width: 100%; overflow-wrap: anywhere; }
  .pbk-grid:not(.split) .pbk-labels { top: 40px; }          /* overlaid: under the two-line legend */
  .pbk-labelset { display: contents; }
  .pbk-label b { font-weight: 600; }
  .pbk-label.state { background: rgba(13, 15, 19, 0.9); border-left-width: 6px; font-size: 12px; }
  .pbk-label.note { color: #9aa3b2; border-left-color: #4b5263; }
  .pbk-label.model { color: #e3d0ff; }
  .pbk-head select { max-width: 360px; font-size: 12px; }
  .pbk-mat { grid-area: mat; display: flex; flex-direction: column; padding: 6px 8px; }
  .pbk-mat canvas { flex: 1; min-height: 0; width: 100%; display: block; }
  .pbk-matinfo, .pbk-envrow { font: 11px var(--mono); color: var(--muted); margin-top: 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .pbk-matinfo b, .pbk-envrow b { color: var(--text); font-weight: 500; }
  .pbk-side { grid-area: side; display: flex; flex-direction: column; padding: 6px 8px; }
  .pbk-bpm { font: 30px var(--mono); color: var(--hr); line-height: 1; }
  .pbk-bpm small { font-size: 12px; color: var(--muted); margin-left: 4px; }
  .pbk-side canvas { flex: 1; min-height: 50px; width: 100%; display: block; margin-top: 4px; }
  .pbk-tl { height: 72px; margin: 0 10px; position: relative; }
  .pbk-tl canvas { width: 100%; height: 100%; display: block; cursor: pointer; touch-action: none; }
  .pbk-ctl { display: flex; align-items: center; gap: 8px; padding: 6px 12px 10px; flex-wrap: wrap; }
  .pbk-ctl button { min-width: 34px; }
  .pbk-ctl .play { min-width: 64px; font-weight: 600; }
  .pbk-time { font: 13px var(--mono); }
  .pbk-ev { font-size: 12px; color: var(--mark); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 40vw; }
  .pbk-hint { margin-left: auto; font-size: 11px; color: var(--muted); }
  @media (max-width: 1000px) { .pbk-grid { grid-template-columns: 1fr 1fr; grid-template-rows: 30vh 30vh 22vh 18vh;
    grid-template-areas: "va vb" "v3 v3" "mat mat" "side side"; overflow: auto; }
    .pbk-grid.split { grid-template-columns: 1fr 1fr; grid-template-areas: "va vb" "v3 v3b" "mat mat" "side side"; } }`;
  // Heart rate is hidden while the dashboard hides it (SHOW_HR in dashboard.html): no bpm chart, no heart-rate events.
  const SHOW_HR = window.MDE_SHOW_HR !== false;
  const SPEEDS = [0.25, 0.5, 1, 2, 4];
  const POSE_GAP_S = 0.25;            // no skeleton when the nearest 3D frame is further than this
  const PRED_GAP_S = 0.15;            // no predicted skeleton when the nearest predicted frame is further than this
  const DRIFT_SEEK_S = 0.15;
  const COMPARE_KEY = 'mde-playback-compare';      // 'split' (default) or 'overlay', remembered in this browser
  function comparePref() { try { return localStorage.getItem(COMPARE_KEY) === 'overlay' ? 'overlay' : 'split'; } catch { return 'split'; } }
  let S = null;                       // the open playback (one at a time)

  function css() {
    if (document.getElementById('pbk-css')) return;
    const s = document.createElement('style');
    s.id = 'pbk-css';
    s.textContent = CSS;
    document.head.append(s);
  }
  const fmtT = (s) => {
    if (!isNum(s)) return '--:--';
    const neg = s < 0; s = Math.abs(s);
    const m = Math.floor(s / 60), r = s - 60 * m;
    return `${neg ? '-' : ''}${m}:${r.toFixed(2).padStart(5, '0')}`;
  };
  function lowerBound(arr, t) {      // last index with arr[i] <= t, or -1
    let lo = 0, hi = arr.length - 1, ans = -1;
    while (lo <= hi) { const mid = (lo + hi) >> 1; if (arr[mid] <= t) { ans = mid; lo = mid + 1; } else hi = mid - 1; }
    return ans;
  }
  function nearest(arr, t) {
    const i = lowerBound(arr, t);
    if (i < 0) return arr.length ? 0 : -1;
    if (i + 1 < arr.length && arr[i + 1] - t < t - arr[i]) return i + 1;
    return i;
  }
  async function getJson(url) {
    const r = await fetch(url, { cache: 'no-store' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw Error(j.message || `HTTP ${r.status}`);
    return j;
  }
  async function getBuf(url, range) {
    const r = await fetch(url, { cache: 'no-store', headers: range ? { Range: range } : {} });
    if (!r.ok) throw Error(`HTTP ${r.status}`);
    return r.arrayBuffer();
  }

  // ---- data -------------------------------------------------------------------------------------
  function parsePose3d(buf) {
    const dv = new DataView(buf);
    const magic = new TextDecoder().decode(new Uint8Array(buf, 0, 7));
    if (magic !== 'MDEP3D1' && magic !== 'MDEP3D2') throw Error('unexpected pose3d.bin');
    const n = dv.getUint32(8, true), m = dv.getUint32(12, true);
    const t = new Float64Array(buf.slice(16, 16 + 8 * n));
    const xyz = new Float32Array(buf.slice(16 + 8 * n, 16 + 8 * n + 12 * n * m));
    const err = new Float32Array(buf.slice(16 + 8 * n + 12 * n * m, 16 + 8 * n + 16 * n * m));
    // version 2 adds how each point was placed (2 two cameras, 1 one camera, 0 interpolated) and its confidence
    const src = magic === 'MDEP3D2' ? new Uint8Array(buf.slice(16 + 8 * n + 16 * n * m, 16 + 8 * n + 17 * n * m)) : null;
    const pconf = magic === 'MDEP3D2' ? new Float32Array(buf.slice(16 + 8 * n + 17 * n * m, 16 + 8 * n + 21 * n * m)) : null;
    return { n, m, t, xyz, err, src, conf: pconf };
  }
  // A model's predictions (ml/mat2pose/predictions.py): "MDEPRD1\0", n, j, t_s[n], xyz[n][j][3], err_mm[n].
  // Joint k is landmark idx[k] of the camera skeleton, so the 3D view draws it with the same bones.
  function parsePred(buf, joints, landmarks) {
    const magic = new TextDecoder().decode(new Uint8Array(buf, 0, 7));
    if (magic !== 'MDEPRD1') throw Error('unexpected prediction file');
    const dv = new DataView(buf);
    const n = dv.getUint32(8, true), j = dv.getUint32(12, true);
    const t = new Float64Array(buf.slice(16, 16 + 8 * n));
    const xyz = new Float32Array(buf.slice(16 + 8 * n, 16 + 8 * n + 12 * n * j));
    const err = new Float32Array(buf.slice(16 + 8 * n + 12 * n * j, 16 + 8 * n + 12 * n * j + 4 * n));
    const names = landmarks.length ? landmarks : joints;
    return { n, j, t, xyz, err, m: names.length, idx: joints.map((name) => names.indexOf(name)) };
  }
  const fmtMm = (v) => (isNum(v) ? `${Math.round(v)} mm` : '—');
  const errColor = (e) => (!Number.isFinite(e) ? '#4b5263' : e < 100 ? '#3ccf91' : e < 200 ? '#f2b84b' : '#f25f5c');
  // Is t (s) in a stretch with nobody on the mat (the model's contact gate, ml/mat2pose/contact.py)?
  const offMat = (t) => ((S.predMeta && S.predMeta.off_mat_s) || []).some(([a, b]) => t >= a - PRED_GAP_S && t <= b + PRED_GAP_S);
  function predLabel(p) {
    return `Model ${p.run} · ${fmtMm(p.mpjpe_mm)}${p.in_training ? ' · trained on this take' : ' · held out'}`;
  }
  async function selectPrediction(p) {
    const sess = S;
    S.pred = null;
    S.predPosture = null;
    S.evKey = null;
    S.predMeta = p;
    S.skel = null;                    // the skeleton row counts the model's joints
    S.dirty = true;
    if (S.view) S.view.setGhost(null);
    if (S.view2) S.view2.setGhost(null);
    S.predInfo.hidden = !p;
    applyCompare();
    if (!p) return;
    S.predInfo.textContent = 'loading the model\'s predictions…';
    try {
      const buf = await getBuf(p.url);
      if (S !== sess || S.predMeta !== p) return;
      S.pred = parsePred(buf, p.joints || [], (S.sum.pose3d && S.sum.pose3d.landmarks) || []);
      S.dirty = true;
      if (p.posture_url) {
        getJson(p.posture_url).then((d) => { if (S === sess && S.predMeta === p) { S.predPosture = d; S.dirty = true; } })
          .catch(() => {});
      }
    } catch (e) {
      if (S === sess) S.predInfo.textContent = `model: ${e.message}`;
    }
  }

  function beatsOf(hr) {                // estimated beat times, like the dashboard: the last interval ends at receipt
    const out = [];
    for (const r of hr || []) {
      let end = r.t_s;
      for (let k = r.rr_ms.length - 1; k >= 0; k--) {
        out.push({ t: end, rr: r.rr_ms[k], bad: !!r.rr_rejected[k] });
        end -= r.rr_ms[k] / 1000;
      }
    }
    return out.sort((a, b) => a.t - b.t);
  }

  // pressure: records fetched by Range in ~1 MB chunks around the playhead
  function pressureFor(rec) {
    const p = S.sum.pressure;
    if (!p || !S.pIndex || rec < 0 || rec >= S.pIndex.length) return null;
    const per = Math.max(1, Math.floor((1 << 20) / p.record_bytes));
    const k = Math.floor(rec / per);
    const chunk = S.pChunks.get(k);
    if (chunk instanceof ArrayBuffer) {
      S.pChunks.delete(k); S.pChunks.set(k, chunk);          // LRU order
      const off = (rec - k * per) * p.record_bytes + 8;
      return new Uint16Array(chunk.slice(off, off + 2 * p.rows * p.cols));
    }
    fetchChunk(k, per);
    return undefined;                  // loading
  }
  function fetchChunk(k, per) {
    const p = S.sum.pressure;
    if (S.pChunks.has(k) || k < 0 || k * per >= S.pIndex.length) return;
    const first = k * per, last = Math.min(S.pIndex.length, first + per) - 1;
    S.pChunks.set(k, 'loading');
    const sess = S;
    getBuf(p.url, `bytes=${first * p.record_bytes}-${(last + 1) * p.record_bytes - 1}`).then((buf) => {
      if (S !== sess) return;
      sess.pChunks.set(k, buf);
      while (sess.pChunks.size > 24) sess.pChunks.delete(sess.pChunks.keys().next().value);
      sess.dirty = true;
    }).catch(() => { if (S === sess) sess.pChunks.delete(k); });
  }

  // ---- open / close -----------------------------------------------------------------------------
  // opt.t: start there (seconds into the take), paused
  async function open(takeId, opt = {}) {
    if (S) close();
    css();
    const root = $('playbackRoot');
    const back = el('div', { class: 'pbk-back' });
    const box = el('div', { class: 'pbk', role: 'dialog', 'aria-modal': 'true', 'aria-label': `Playback of ${takeId}`, tabindex: '-1' });
    back.append(box);
    root.replaceChildren(back);
    S = { takeId, back, box, clock: { t: 0, playing: false, speed: 1, last: performance.now() }, pChunks: new Map(),
      dirty: true, raf: 0, videos: [], prevFocus: document.activeElement, matRec: -2, view: null };
    back.addEventListener('mousedown', (e) => { if (e.target === back) close(); });
    document.addEventListener('keydown', onKey, true);
    const closeBtn = el('button', { type: 'button', class: 'link', text: '✕', 'aria-label': 'Close playback', title: 'Close (Esc)' });
    closeBtn.addEventListener('click', close);
    box.append(el('div', { class: 'pbk-head' }, el('b', { text: `▶ ${takeId}` }), el('span', { class: 'muted', text: 'loading…' }),
      el('span', { class: 'spacer' }), closeBtn));
    box.focus();
    const sess = S;
    let sum;
    try {
      sum = await getJson(`/api/playback/${encodeURIComponent(takeId)}/summary`);
    } catch (e) {
      if (S !== sess) return;
      box.append(el('div', { class: 'pbk-msg', style: 'position:static;flex:1' }, el('b', { text: 'Could not load this take' }), el('span', { text: e.message })));
      return;
    }
    if (S !== sess) return;
    S.sum = sum;
    build(sum);
    if (isNum(opt && opt.t)) seek(opt.t);
    const loads = [];
    if (sum.pose3d) loads.push(getBuf(sum.pose3d.url).then((b) => { if (S === sess) { sess.pose = parsePose3d(b); sess.dirty = true; } })
      .catch((e) => { if (S === sess) sess.view && sess.view.setLabel(`3D: ${e.message}`); }));
    if (sum.pressure && sum.pressure.count) loads.push(getBuf(sum.pressure.index_url).then((b) => { if (S === sess) { sess.pIndex = new Float64Array(b); sess.dirty = true; } }));
    S.beats = beatsOf(sum.hr);
    S.clock.last = performance.now();
    S.raf = requestAnimationFrame(tick);
    await Promise.allSettled(loads);
  }

  function close() {
    if (!S) return;
    const s = S;
    S = null;
    cancelAnimationFrame(s.raf);
    document.removeEventListener('keydown', onKey, true);
    for (const v of s.videos) { try { v.el.pause(); v.el.removeAttribute('src'); v.el.load(); } catch { /* gone */ } }
    if (s.view2) s.view2.destroy();
    if (s.view) s.view.destroy();
    if (s.gridRO) s.gridRO.disconnect();
    $('playbackRoot').replaceChildren();
    if (s.prevFocus && typeof s.prevFocus.focus === 'function') s.prevFocus.focus();
  }

  // ---- layout -----------------------------------------------------------------------------------
  function build(sum) {
    const { box } = S;
    const head = box.firstChild;
    head.children[1].textContent = `${fmtClock(sum.started_at)} · ${fmtT(sum.duration_s)}${sum.complete ? '' : ' · incomplete'}${sum.record_source ? ` · ${sum.record_source}` : ''}`;
    const finder = el('button', { type: 'button', class: 'small', text: 'Show in Finder', title: 'Open the take folder' });
    finder.addEventListener('click', () => post(sum.reveal_url, { source: 'playback' }));
    head.insertBefore(finder, head.lastChild);
    const preds = sum.predictions || [];
    let predSel = null;
    if (preds.length) {
      predSel = el('select', { 'aria-label': 'Model predictions to compare with the camera skeleton',
        title: 'A trained model (ml/runs): its predicted skeleton is drawn in violet over the camera one. "held out" = the model never saw this take.' },
      el('option', { value: '', text: 'Model: none' }), ...preds.map((p, k) => el('option', { value: String(k), text: predLabel(p) })));
      predSel.addEventListener('change', () => selectPrediction(predSel.value === '' ? null : preds[Number(predSel.value)]));
      head.insertBefore(predSel, finder);
      // how to compare: two views side by side (default) or the model drawn over the cameras' skeleton
      S.compare = comparePref();
      const seg = el('span', { class: 'pbk-seg', role: 'group', 'aria-label': 'Compare the model with the cameras' });
      S.compareBtns = [['split', 'Side by side', 'The cameras\' skeleton (left) and the model\'s (right) in two views that turn together'],
        ['overlay', 'Overlay', 'The model\'s skeleton (violet) drawn over the cameras\' skeleton in one view']].map(([mode, text, title]) => {
        const b = el('button', { type: 'button', text, title });
        b.addEventListener('click', () => setCompare(mode));
        seg.append(b);
        return [mode, b];
      });
      head.insertBefore(seg, finder);
    }
    const grid = el('div', { class: 'pbk-grid' });
    S.grid = grid;
    S.vidBoxes = {};
    // videos
    for (const slot of ['camA', 'camB']) {
      const info = (sum.videos || []).find((v) => v.slot === slot);
      const area = slot === 'camA' ? 'va' : 'vb';
      const vb = el('div', { class: 'pbk-box pbk-vid', style: `grid-area:${area}` });
      grid.append(vb);
      S.vidBoxes[slot] = vb;
      buildVideo(vb, slot, info);
    }
    // 3D
    const v3 = el('div', { class: 'pbk-box pbk-3d' });
    grid.append(v3);
    if (window.MDE3D && sum.scene) {
      S.view = MDE3D.create(v3, { ariaLabel: `3D skeleton of ${sum.take_id}` });
      S.view.setScene(sum.scene);
      S.view.setLabel(sum.pose3d ? `world: tag ${sum.scene.world_tag ?? '?'}` : 'no 3D skeleton for this take');
    } else if (window.MDE3D && sum.pose3d) {
      S.view = MDE3D.create(v3);
      S.view.setScene({ cameras: [], tags: [], mat: null });
    } else {
      v3.append(el('div', { class: 'pbk-msg' }, el('b', { text: 'No 3D skeleton in this take' }),
        el('span', { text: sum.pose ? `3D processing: ${sum.pose.status}${sum.pose.status === 'done' ? ', without a skeleton file (both cameras and a shared tag are needed)' : ''}`
          : 'It is made after both clips are copied (see Clips & 3D).' })));
    }
    // the model's skeleton on its own, for side by side (same camera as the view above: drag either)
    S.v3 = v3;
    S.v3b = el('div', { class: 'pbk-box pbk-3d pbk-3db' });
    grid.append(S.v3b);
    if (S.view && preds.length) {
      S.view2 = MDE3D.create(S.v3b, { linkTo: S.view, ariaLabel: `The model's 3D skeleton for ${sum.take_id}` });
      S.view2.setScene(sum.scene || { cameras: [], tags: [], mat: null });
    }
    S.worldLabel = sum.pose3d && sum.scene ? `world: tag ${sum.scene.world_tag ?? '?'}` : '';
    // movement events (ml/mat2pose/posture.py) as labels while they happen: the camera's in its view, the model's
    // in the model's view (or both in the one view when overlaid)
    S.lblA = el('div', { class: 'pbk-labels', 'aria-live': 'polite' });
    S.lblB = el('div', { class: 'pbk-labels', 'aria-live': 'polite' });
    S.evCam = el('div', { class: 'pbk-labelset' });
    S.evModel = el('div', { class: 'pbk-labelset' });
    S.lblA.append(S.evCam);
    S.lblB.append(S.evModel);
    v3.append(S.lblA);
    S.v3b.append(S.lblB);
    S.predInfo = el('div', { class: 'pbk-pred', hidden: true,
      title: 'Mean joint error of the model against the camera skeleton at the playhead (over the joints the cameras have), and over the whole take (frames with someone on the mat and at least 80% of the joints, as in training). Timeline rows: posture = what the camera skeleton shows the person doing (blue back, green left side, ochre right side, violet stomach, grey reclined, orange sitting in bed, pink sitting at the edge, cream standing; white ticks: sit-ups and stand-ups, grey: sitting back down, red: failed rise attempts, amber: possible attempts); model pos = the same from the model\'s skeleton; error = the model\'s error per moment, green < 10 cm, amber < 20 cm, red above. Hover for details.' });
    v3.append(S.predInfo);
    if (predSel && S.view) {
      const first = preds.findIndex((p) => !p.in_training);
      if (first >= 0) { predSel.value = String(first); selectPrediction(preds[first]); }
    }
    // mat
    const mb = el('div', { class: 'pbk-box pbk-mat' });
    S.matCanvas = el('canvas', { 'aria-label': 'Mat heat map at the playhead' });
    S.matInfo = el('div', { class: 'pbk-matinfo' });
    mb.append(S.matCanvas, S.matInfo);
    if (!sum.pressure || !sum.pressure.count) S.matInfo.textContent = 'No mat frames in this take.';
    grid.append(mb);
    // heart rate + room (the bpm and its chart only while heart rate is shown, SHOW_HR)
    const side = el('div', { class: 'pbk-box pbk-side' });
    S.envRow = el('div', { class: 'pbk-envrow' });
    if (SHOW_HR) {
      S.bpm = el('div', { class: 'pbk-bpm' }, '--', el('small', { text: 'bpm' }));
      S.hrCanvas = el('canvas', { 'aria-label': 'Heart rate around the playhead' });
      side.append(S.bpm, S.hrCanvas);
    }
    side.append(S.envRow);
    grid.append(side);
    box.append(grid);
    applyCompare();
    if (typeof ResizeObserver === 'function') {
      S.gridRO = new ResizeObserver(() => sizeVideoColumns());
      S.gridRO.observe(grid);
    }
    // timeline + controls
    const tl = el('div', { class: 'pbk-tl' });
    S.tlBox = tl;
    S.tl = el('canvas', { 'aria-label': 'Timeline: click or drag to move the playhead. Rows: postures from the camera skeleton and from the model, and the model\'s error' });
    tl.append(S.tl);
    box.append(tl);
    S.t0 = Math.min(0, ...(sum.videos || []).map((v) => (isNum(v.start_t_s) ? v.start_t_s : 0)));
    S.t1 = Math.max(sum.end_t_s || 0, S.t0 + 1);
    bindTimeline();
    const btn = (text, title, fn, cls) => { const b = el('button', { type: 'button', text, title, class: cls || '' }); b.addEventListener('click', fn); return b; };
    S.playBtn = btn('▶ Play', 'Play / pause (space)', togglePlay, 'play');
    S.timeEl = el('span', { class: 'pbk-time' });
    S.speedSel = el('select', { title: 'Speed (+ / −)', 'aria-label': 'Playback speed' }, ...SPEEDS.map((v) => el('option', { value: String(v), text: `${v}×`, selected: v === 1 })));
    S.speedSel.addEventListener('change', () => { S.clock.speed = Number(S.speedSel.value); });
    S.evEl = el('span', { class: 'pbk-ev' });
    box.append(el('div', { class: 'pbk-ctl' },
      btn('⏮', 'Start (Home)', () => seek(S.t0)), btn('◀', 'Back one frame (←)', () => step(-1)), S.playBtn,
      btn('▶|', 'Forward one frame (→)', () => step(1)), S.timeEl, S.speedSel, S.evEl,
      el('span', { class: 'pbk-hint', text: 'space play · ←/→ frame · shift ←/→ 5 s · +/− speed · Esc close' })));
    const warns = (sum.warnings || []).filter(Boolean);
    if (warns.length) S.evEl.title = warns.join('\n');
  }

  function buildVideo(vb, slot, info) {
    const letter = slot === 'camA' ? 'A' : 'B';
    const label = el('span', { class: 'pbk-tag', text: `${letter}${info && info.device_name ? ` · ${info.device_name}` : ''}` });
    vb.append(label);
    const msg = (title, text, withFinder) => {
      const m = el('div', { class: 'pbk-msg' }, el('b', { text: title }), text ? el('span', { text }) : null);
      if (withFinder) {
        const b = el('button', { type: 'button', class: 'small', text: 'Show in Finder' });
        b.addEventListener('click', () => post(S.sum.reveal_url, { source: 'playback' }));
        m.append(b);
      }
      vb.append(m);
      return m;
    };
    if (!info || !info.present) {
      msg(`No clip for camera ${letter}`, info ? 'Not copied (see Clips & 3D).' : 'This camera was not used in this take.');
      return;
    }
    const v = document.createElement('video');
    v.muted = true; v.playsInline = true; v.preload = 'auto'; v.disablePictureInPicture = true;
    // Try it whatever canPlayType says (a clip may be H.264); explain HEVC only if it then fails.
    const hevc = !!(v.canPlayType('video/mp4; codecs="hvc1"') || v.canPlayType('video/mp4; codecs="hev1"'));
    const rec = { slot, el: v, box: vb, info, start: info.start_t_s, ok: true, rot: 0, auto: true };
    S.videos.push(rec);
    if (!isNum(info.start_t_s)) label.textContent += ' · start time unknown';
    v.addEventListener('error', () => {
      rec.ok = false;
      v.remove();
      msg("This browser can't play the clip",
        hevc ? `${info.file}: ${v.error ? `media error ${v.error.code}` : 'unsupported'}. Open it in QuickTime instead.`
          : 'The phones record HEVC (H.265), which this browser can\'t decode: use Chrome or Safari on macOS, or open the clip in QuickTime.', true);
      S.dirty = true;
    });
    v.addEventListener('loadedmetadata', () => {
      // The phones' clips are coded upright with a −90° display flag; a browser that applies it shows them
      // sideways, so turn them back. ⟳ cycles the rotation if it's still wrong.
      const W = info.width, H = info.height;
      if (rec.auto && W && H && v.videoWidth && ((W < H) !== (v.videoWidth < v.videoHeight))) {
        rec.rot = ((info.display_rotation_deg ?? -90) + 360) % 360;
      }
      layoutVideo(rec);
      sizeVideoColumns();
      S.dirty = true;
    });
    v.addEventListener('waiting', () => { S && (S.dirty = true); });
    const rot = el('button', { type: 'button', text: '⟳', title: 'Rotate this clip by 90°', 'aria-label': `Rotate camera ${letter}` });
    rot.addEventListener('click', () => { rec.auto = false; rec.rot = (rec.rot + 90) % 360; layoutVideo(rec); });
    vb.append(v, el('div', { class: 'pbk-tr' }, rot));
    v.src = info.url;
    new ResizeObserver(() => layoutVideo(rec)).observe(vb);
  }

  function layoutVideo(rec) {
    const v = rec.el, b = rec.box;
    const side = rec.rot === 90 || rec.rot === 270;
    v.style.width = side ? `${b.clientHeight}px` : '100%';
    v.style.height = side ? `${b.clientWidth}px` : '100%';
    v.style.transform = `translate(-50%, -50%) rotate(${rec.rot}deg)`;
  }

  // Side by side or overlay (only matters while a model is picked).
  function setCompare(mode) {
    S.compare = mode;
    try { localStorage.setItem(COMPARE_KEY, mode); } catch { /* storage off */ }
    applyCompare();
  }
  function applyCompare() {
    if (!S || !S.grid) return;
    const split = !!(S.view2 && S.predMeta && S.compare === 'split');
    const was = S.grid.classList.contains('split');
    S.grid.classList.toggle('split', split);
    for (const [mode, b] of S.compareBtns || []) {
      b.setAttribute('aria-pressed', String(mode === (S.compare || 'split')));
      b.disabled = !S.predMeta;
    }
    if (S.view) S.view.setLabel(split ? `actual: cameras${S.worldLabel ? ` · ${S.worldLabel}` : ''}` : S.worldLabel || (S.sum.pose3d ? '' : 'no 3D skeleton for this take'));
    if (S.view2) S.view2.setLabel(split ? 'predicted: model' : '');
    if (S.predInfo) (split ? S.v3b : S.v3).append(S.predInfo);
    if (S.evModel) { (split ? S.lblB : S.lblA).append(S.evModel); S.evKey = null; }   // overlaid: under the camera's
    if (S.view) S.view.setGhost(null);
    if (S.view2) S.view2.setGhost(null);
    sizeVideoColumns();
    if (was !== split) {                                    // refit to the new shape (resize() measures it now)
      for (const v of [S.view, S.view2]) if (v) v.resize();
      if (S.view) S.view.resetView();
    }
    S.dirty = true;
  }
  // Side by side: each video column exactly as wide as its clip shown at the row's full height.
  function sizeVideoColumns() {
    if (!S || !S.grid) return;
    for (const slot of ['camA', 'camB']) {
      const name = slot === 'camA' ? '--pbk-va' : '--pbk-vb';
      const box = (S.vidBoxes || {})[slot];
      const rec = S.videos.find((v) => v.slot === slot && v.ok);
      let aspect = 9 / 16;                                   // the phones film upright
      if (rec && rec.el.videoWidth && rec.el.videoHeight) {
        const side = rec.rot === 90 || rec.rot === 270;
        aspect = side ? rec.el.videoHeight / rec.el.videoWidth : rec.el.videoWidth / rec.el.videoHeight;
      }
      const h = box ? box.clientHeight : 0;
      if (h > 0) S.grid.style.setProperty(name, `${Math.round(Math.min(h * aspect + 2, S.grid.clientWidth * 0.3))}px`);
    }
    for (const rec of S.videos) if (rec.ok) layoutVideo(rec);
  }

  // ---- clock ------------------------------------------------------------------------------------
  function frameStep() {
    const v = S.videos.find((x) => x.ok && isNum(x.info.fps));
    if (v) return 1 / v.info.fps;
    if (S.pose && S.pose.n > 2) return (S.pose.t[S.pose.n - 1] - S.pose.t[0]) / (S.pose.n - 1);
    return 1 / 14;
  }
  function seek(t) {
    S.clock.t = Math.max(S.t0, Math.min(S.t1, t));
    S.dirty = true;
  }
  function step(n) { pause(); seek(S.clock.t + n * frameStep()); }
  function play() {
    if (S.clock.t >= S.t1 - 1e-3) S.clock.t = S.t0;
    S.clock.playing = true; S.clock.last = performance.now();
    S.playBtn.textContent = '❚❚ Pause';
  }
  function pause() {
    S.clock.playing = false;
    S.playBtn.textContent = '▶ Play';
    S.dirty = true;
  }
  function togglePlay() { if (S.clock.playing) pause(); else play(); }

  function onKey(e) {
    if (!S) return;
    const sel = S.speedSel;
    const k = e.key;
    let handled = true;
    if (k === 'Escape') close();
    else if (k === ' ' || k === 'k') togglePlay();
    else if (k === 'ArrowLeft') { if (e.shiftKey) seek(S.clock.t - 5); else step(-1); }
    else if (k === 'ArrowRight') { if (e.shiftKey) seek(S.clock.t + 5); else step(1); }
    else if (k === 'Home') seek(S.t0);
    else if (k === 'End') seek(S.t1);
    else if (k === '+' || k === '=' || k === '-' || k === '_') {
      const i = SPEEDS.indexOf(S.clock.speed) + (k === '+' || k === '=' ? 1 : -1);
      S.clock.speed = SPEEDS[Math.max(0, Math.min(SPEEDS.length - 1, i))];
      S.speedSel.value = String(S.clock.speed);
    } else handled = false;
    if (handled) e.preventDefault();
    if (e.target !== sel || handled) e.stopPropagation();   // keep the dashboard's shortcuts (M) away
  }

  function tick(now) {
    if (!S) return;
    const c = S.clock;
    const hold = c.playing && S.videos.some((v) => v.ok && v.inside && v.el.readyState < 3 && !v.el.ended);
    if (c.playing && !hold) {
      c.t += ((now - c.last) / 1000) * c.speed;
      if (c.t >= S.t1) { c.t = S.t1; pause(); }
      S.dirty = true;
    }
    c.last = now;
    for (const v of S.videos) syncVideo(v);
    if (S.dirty) { S.dirty = false; render(); }
    S.raf = requestAnimationFrame(tick);
  }

  function syncVideo(v) {
    if (!v.ok || !v.el.src) return;
    const el = v.el, start = isNum(v.start) ? v.start : 0;
    const target = S.clock.t - start;
    const dur = Number.isFinite(el.duration) ? el.duration : (v.info.duration_s || Infinity);
    v.inside = target >= 0 && target <= dur;
    v.box.classList.toggle('outside', !v.inside);
    if (!v.inside) {
      if (!el.paused) el.pause();
      const c = Math.max(0, Math.min(Number.isFinite(dur) ? dur : 0, target));
      if (Math.abs(el.currentTime - c) > 0.05 && !el.seeking && el.readyState >= 1) el.currentTime = c;
      return;
    }
    if (el.readyState < 1) return;
    const drift = el.currentTime - target;
    if (S.clock.playing) {
      if (Math.abs(drift) > DRIFT_SEEK_S) {
        if (!el.seeking) el.currentTime = target;
        el.playbackRate = S.clock.speed;
      } else {
        el.playbackRate = Math.max(0.0625, Math.min(16, S.clock.speed * (1 - drift * 2)));
      }
      if (el.paused) el.play().catch(() => { /* not ready yet */ });
    } else {
      if (!el.paused) el.pause();
      if (Math.abs(drift) > 0.01 && !el.seeking) el.currentTime = target;
    }
  }

  // ---- drawing ----------------------------------------------------------------------------------
  function render() {
    const t = S.clock.t;
    S.timeEl.textContent = `${fmtT(t)} / ${fmtT(S.t1)}`;
    // the 3D skeleton
    if (S.view && S.pose && S.pose.n) {
      const i = nearest(S.pose.t, t);
      const m = S.pose.m;
      if (i >= 0 && Math.abs(S.pose.t[i] - t) <= POSE_GAP_S) {
        const pts = [], conf = [], src = [];
        for (let k = 0; k < m; k++) {
          const o = (i * m + k) * 3;
          const p = [S.pose.xyz[o], S.pose.xyz[o + 1], S.pose.xyz[o + 2]];
          const ok = p.every(Number.isFinite);
          pts.push(ok ? p : null);
          const c = S.pose.conf ? S.pose.conf[i * m + k] : NaN;
          const e = S.pose.err[i * m + k];
          conf.push(!ok ? 0 : Number.isFinite(c) ? c : Math.max(0.15, 1 - (Number.isFinite(e) ? e : 20) / 25));
          const sv = S.pose.src ? S.pose.src[i * m + k] : 255;
          src.push(sv <= 2 ? sv : 2);
        }
        S.view.setSkeleton(pts, conf, src);
      } else S.view.setSkeleton(null);
    }
    // a model's predicted skeleton, over the camera one
    if (S.view && S.pred && S.pred.n) {
      const P = S.pred, i = nearest(P.t, t);
      if (i >= 0 && Math.abs(P.t[i] - t) <= PRED_GAP_S) {
        const pts = new Array(P.m).fill(null);
        for (let k = 0; k < P.j; k++) {
          if (P.idx[k] < 0) continue;
          const o = (i * P.j + k) * 3;
          const p = [P.xyz[o], P.xyz[o + 1], P.xyz[o + 2]];
          if (p.every(Number.isFinite)) pts[P.idx[k]] = p;
        }
        const split = S.grid.classList.contains('split');
        (split ? S.view2 : S.view).setGhost(pts, 'model');
        const sk = skelAt(t);
        const seen = sk && sk.have && sk.have < sk.of ? ` (${sk.have} of ${sk.of} joints seen)` : '';
        S.predInfo.textContent = `model ${fmtMm(P.err[i])} now${seen} · ${fmtMm(S.predMeta.mpjpe_mm)} over the take`;
      } else {
        S.view.setGhost(null);
        if (S.view2) S.view2.setGhost(null);
        S.predInfo.textContent = `model: ${noPredictionWhy(t)}`;
      }
    }
    renderEventLabels(t);
    renderMat(t);
    renderHr(t);
    renderTimeline(t);
    // the latest event / marker near the playhead
    const ev = shownEvents().filter((e) => Math.abs(e.t_s - t) < 0.6 && e.event !== 'camera_recording');
    S.evEl.textContent = ev.length ? `${ev[ev.length - 1].event}${ev[ev.length - 1].label ? `: ${ev[ev.length - 1].label}` : ''}` : '';
  }

  // The take's events, minus the heart-rate ones (hr_connected, hr_battery, ...) while heart rate is hidden.
  function shownEvents() {
    return (S.sum.events || []).filter((e) => SHOW_HR || !(String(e.event || '').startsWith('hr') || e.source === 'hr'));
  }

  function renderMat(t) {
    const p = S.sum.pressure;
    if (!p || !p.count || !S.pIndex) return;
    const rec = lowerBound(S.pIndex, t);
    const cv = S.matCanvas, { rows, cols } = p;
    const dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth, h = cv.clientHeight;
    if (!w || !h) return;
    const cell = Math.max(2, Math.floor(Math.min(w / cols, h / rows)));
    const W = cell * cols, H = cell * rows;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); S.matRec = -2; }
    const vals = rec >= 0 ? pressureFor(rec) : null;
    if (vals === undefined) { S.matInfo.textContent = 'loading mat frames…'; return; }
    if (rec === S.matRec && vals) return;
    S.matRec = vals ? rec : -2;
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    const ox = Math.floor((w - W) / 2), oy = Math.floor((h - H) / 2);
    const scale = p.units === 'raw_adc' ? 3100 / 4095 : 1;
    const fs = (typeof mat !== 'undefined' && isNum(mat.fullScaleMv)) ? mat.fullScaleMv : 1000;   // the dashboard's Full scale
    const floor = (typeof mat !== 'undefined' && isNum(mat.floorMv)) ? mat.floorMv : 40;
    const sat = isNum(p.saturation_mv) ? p.saturation_mv : Infinity;
    const shown = new Float32Array(rows * cols);
    let total = 0, contact = 0, peak = -1, peakAt = 0, satN = 0;
    const gap = cell > 6 ? 1 : 0;
    for (let i = 0; i < rows * cols; i++) {
      let v = vals ? vals[i] * scale : 0;
      if (vals && vals[i] * scale >= sat - 5) satN++;
      if (v < floor) v = 0;
      shown[i] = v;
      if (v > 0) { contact++; total += v; if (v > peak) { peak = v; peakAt = i; } }
      const [r, g, b] = MDE3D_ramp(vals ? Math.min(1, v / fs) : 0);
      ctx.fillStyle = `rgb(${r},${g},${b})`;      // without a frame: the scale's 'no load'
      ctx.fillRect(ox + (i % cols) * cell, oy + Math.floor(i / cols) * cell, cell - gap, cell - gap);
    }
    if (S.view && S.sum.scene && S.sum.scene.mat) S.view.setMat(vals ? shown : null, fs);
    if (S.view2 && S.sum.scene && S.sum.scene.mat) S.view2.setMat(vals ? shown : null, fs);
    if (!vals) { S.matInfo.textContent = rec < 0 ? 'before the first mat frame' : 'no mat frame'; return; }
    const lbl = (i) => `R${Math.floor(i / cols) + 1}×C${(i % cols) + 1}`;
    S.matInfo.replaceChildren(...[el('span', { text: `frame ${rec + 1}/${S.pIndex.length} · ` }), el('b', { text: `${Math.round(total).toLocaleString('en-US')} mV` }),
      el('span', { text: ` total · ${contact} cells` }), peak > 0 ? el('span', { text: ` · peak ${lbl(peakAt)} ${Math.round(peak)} mV` }) : null,
      satN ? el('span', { class: 'warn-t', text: ` · ${satN} at the ADC ceiling` }) : null,
      // frames are placed by their sample times; say so when those are estimates (takes before board timing)
      p.time_quality && p.time_quality !== 'precise' ? el('span', { class: 'warn-t', text: ` · ${p.time_quality} timing`, title: p.time_summary || '' }) : null].filter(Boolean));
  }
  const MDE3D_ramp = (t) => (window.MDE3D ? MDE3D.ramp(t) : ramp(t));

  function renderHr(t) {
    const hr = S.sum.hr;
    if (!S.bpm) {
      // heart rate hidden (SHOW_HR): only the room line below
    } else if (!hr || !hr.length) {
      S.bpm.firstChild.textContent = '--';
      S.bpm.title = 'No heart rate in this take';
    } else {
      const i = lowerBound(hr.map((r) => r.t_s), t);
      const live = i >= 0 && t - hr[i].t_s < 5;
      S.bpm.firstChild.textContent = live ? String(hr[i].bpm) : '--';
      if (S.hrCanvas.clientWidth && typeof plot === 'function') {
        const x0 = -60, x1 = 10;
        const vis = hr.filter((r) => r.t_s - t >= x0 - 2 && r.t_s - t <= x1 + 2);
        const bv = S.beats.filter((b) => b.t - t >= x0 && b.t - t <= x1);
        const vals = vis.map((r) => r.bpm).concat(bv.filter((b) => !b.bad).map((b) => 60000 / b.rr));
        const lo = vals.length ? Math.min(...vals) - 4 : 50, hi = vals.length ? Math.max(...vals) + 4 : 90;
        const [y0, y1] = hi - lo < 20 ? [(hi + lo) / 2 - 10, (hi + lo) / 2 + 10] : [lo, hi];
        plot(S.hrCanvas, x0, x1, y0, y1, (v) => v.toFixed(0), (ctx, X, Y) => {
          for (const b of bv) {
            const v = 60000 / b.rr;
            ctx.beginPath(); ctx.arc(X(b.t - t), Y(Math.max(y0, Math.min(y1, v))), b.bad ? 3 : 2.2, 0, 2 * Math.PI);
            if (b.bad) { ctx.strokeStyle = COL.bad; ctx.lineWidth = 1.5; ctx.stroke(); } else { ctx.fillStyle = COL.beat; ctx.fill(); }
          }
          ctx.strokeStyle = COL.hr; ctx.lineWidth = 2; ctx.beginPath();
          vis.forEach((r, k) => { const x = X(r.t_s - t), y = Y(r.bpm); if (k) ctx.lineTo(x, y); else ctx.moveTo(x, y); });
          ctx.stroke();
          ctx.strokeStyle = COL.text; ctx.lineWidth = 1; ctx.setLineDash([3, 3]);
          ctx.beginPath(); ctx.moveTo(X(0) + 0.5, 0); ctx.lineTo(X(0) + 0.5, 1000); ctx.stroke(); ctx.setLineDash([]);
        }, { yTicks: 2 });
      }
    }
    const env = S.sum.env || [];
    let temp = null, hum = null;
    for (const r of env) { if (r.t_s > t) break; if (isNum(r.temp_c)) temp = r.temp_c; if (isNum(r.humidity_pct)) hum = r.humidity_pct; }
    S.envRow.replaceChildren(el('span', { text: 'Room ' }), el('b', { text: isNum(temp) ? `${temp.toFixed(1)} °C` : '—' }),
      el('span', { text: ' · ' }), el('b', { text: isNum(hum) ? `${Math.round(hum)}% RH` : '—' }));
  }

  // ---- timeline ---------------------------------------------------------------------------------
  // Rows, top to bottom, each named in the left gutter:
  //   posture       what the camera skeleton shows the person doing, with ticks for movement events
  //   model pos     the same from the model's skeleton (when the model has a posture.json)
  //   error         the model against the camera skeleton: mean over the joints the cameras have, one bar per
  //                 pixel column (height and colour), lines at 10 and 20 cm
  // The rows are drawn once into an offscreen canvas (per size and data), the playhead on top every frame.
  // Hovering still says how complete the camera skeleton is, where the mat skipped frames and why the model has no
  // prediction.
  const TL_L = 58, TL_R = 38, LANE_GAP = 4, ERR_H = 36, ERR_CAP_MM = 300;
  const FULL_FRAC = 0.8;
  const BODY17 = ['nose', 'left_shoulder', 'right_shoulder', 'left_elbow', 'right_elbow', 'left_wrist', 'right_wrist',
    'left_hip', 'right_hip', 'left_knee', 'right_knee', 'left_ankle', 'right_ankle', 'left_heel', 'right_heel',
    'left_foot_index', 'right_foot_index'];
  function tlX(t, w) { return TL_L + ((t - S.t0) / (S.t1 - S.t0)) * (w - TL_L - TL_R); }
  function tlT(x, w) { return S.t0 + ((x - TL_L) / (w - TL_L - TL_R)) * (S.t1 - S.t0); }

  // Which camera-skeleton landmarks count: the model's joints when a prediction is shown, else the 17 body joints.
  function skelJoints() {
    if (S.pred && S.pred.idx) return S.pred.idx.filter((k) => k >= 0);
    const names = (S.sum.pose3d && S.sum.pose3d.landmarks) || [];
    return BODY17.map((n) => names.indexOf(n)).filter((k) => k >= 0);
  }
  // Per 3D frame: how many of those joints the cameras have.
  function skelCounts() {
    const idx = skelJoints(), key = `${S.pose ? S.pose.n : 0}:${idx.join(',')}`;
    if (S.skel && S.skel.key === key) return S.skel;
    const P = S.pose, n = P ? P.n : 0, have = new Uint8Array(n);
    for (let i = 0; i < n; i++) {
      let c = 0;
      for (const k of idx) if (Number.isFinite(P.xyz[(i * P.m + k) * 3])) c++;
      have[i] = c;
    }
    S.skel = { key, have, of: idx.length };
    return S.skel;
  }
  // Mat frames the board skipped: [[from, to], ...] s, where consecutive frames are over 1.6 frame periods apart.
  function matGaps() {
    const p = S.pIndex, out = [];
    if (S.matGapList && S.matGapList.n === (p ? p.length : 0)) return S.matGapList.gaps;
    if (p && p.length > 2) {
      const d = [];
      for (let i = 1; i < p.length; i += Math.max(1, Math.floor(p.length / 2000))) d.push(p[i] - p[i - 1]);
      d.sort((a, b) => a - b);
      const lim = 1.6 * d[d.length >> 1];
      for (let i = 1; i < p.length; i++) if (p[i] - p[i - 1] > lim) out.push([p[i - 1], p[i]]);
    }
    S.matGapList = { n: p ? p.length : 0, gaps: out };
    return out;
  }
  function timelineRows() {
    const rows = [];
    if (S.sum.posture) rows.push({ name: 'posture', h: POSTURE_H, posture: S.sum.posture, draw: (c, w, y) => drawPostureRow(c, w, y, S.sum.posture) });
    if (S.pred && S.pred.n) {
      if (S.predPosture) rows.push({ name: 'model pos', h: POSTURE_H, posture: S.predPosture, draw: (c, w, y) => drawPostureRow(c, w, y, S.predPosture) });
      rows.push({ name: 'error', h: ERR_H, draw: drawErrorRow });
    }
    return rows;
  }
  function bar(c, w, y, a, b, col, h, alpha) {
    c.globalAlpha = alpha; c.fillStyle = col;
    c.fillRect(tlX(a, w), y, Math.max(1, tlX(b, w) - tlX(a, w)), h);
    c.globalAlpha = 1;
  }
  // Postures (ml/mat2pose/posture.py): one colour per posture; ticks for the movement events that matter most
  const POSTURE_H = 11;
  const EVENT_TICK = { stand_up: '#ffffff', sit_up: '#ffffff', sit_down: '#9aa3b2', rise_attempt: '#f25f5c',
    rise_attempt_possible: '#f2b84b', sit_up_attempt: '#f2b84b', turn: '#111418' };
  const EVENT_NAME = { stand_up: 'stand-up', sit_up: 'sit-up', rise_attempt: 'failed rise attempt',
    rise_attempt_possible: 'possible rise attempt', sit_up_attempt: 'sit-up attempt', turn: 'turn', lie_down: 'lie-down',
    exit: 'left the mat', return: 'back on the mat', edge_sit: 'sitting at the edge', sit_down: 'sat back down' };
  // A posture's colour (posture.json); in the light theme, standing's cream would vanish on the page, so it is slate.
  const POSTURE_LIGHT = { standing: '#3b4a6b' };
  const postureCol = (d, name) => (document.documentElement.dataset.theme === 'light' && POSTURE_LIGHT[name])
    || ((d && d.colors) || {})[name] || '#888';
  function drawPostureRow(c, w, y, d) {
    for (const [a, b, name] of d.segments || []) bar(c, w, y, a, b, postureCol(d, name), POSTURE_H, 0.9);
    for (const e of d.events || []) {
      const col = EVENT_TICK[e.type];
      if (!col || !isNum(e.t)) continue;
      c.fillStyle = col; c.globalAlpha = 0.95;
      c.fillRect(Math.round(tlX(e.t, w)), y - 1, e.type.startsWith('rise_attempt') ? 2 : 1, POSTURE_H + 2);
      c.globalAlpha = 1;
    }
  }
  // An event's label shows from its start (a stand-up: the forward lean's onset) to its end, then EVENT_HOLD_S more.
  const EVENT_HOLD_S = 2.5;
  const EVENT_CHIP = { stand_up: '#e9e4d8', sit_up: '#e9e4d8', lie_down: '#7d8a99', turn: '#33b38a', edge_sit: '#e0457b',
    rise_attempt: '#f25f5c', rise_attempt_possible: '#f2b84b', sit_up_attempt: '#f2b84b', exit: '#8b5cf6', return: '#8b5cf6',
    sit_down: '#9aa3b2' };
  function activeEvents(d, t) {
    const out = [];
    for (const e of (d && d.events) || []) {
      if (!EVENT_CHIP[e.type] || !isNum(e.t)) continue;
      const a = isNum(e.onset) ? Math.min(e.onset, e.t) : e.t;
      const b = (e.type === 'edge_sit' || !isNum(e.end) ? e.t : Math.max(e.end, e.t)) + EVENT_HOLD_S;
      if (t >= a && t <= b) out.push([a, e]);
    }
    return out.sort((x, y) => x[0] - y[0]).map((x) => x[1]).slice(-3);
  }
  // The posture at t and how long it has lasted: [name, seconds so far] or null.
  function stateAt(d, t) {
    for (const [a, b, name] of (d && d.segments) || []) if (t >= a && t <= b) return [name, t - a];
    return null;
  }
  function renderEventLabels(t) {
    if (!S.evCam) return;
    const split = S.grid && S.grid.classList.contains('split');
    const showModel = !!(S.pred && S.pred.n);
    const cam = activeEvents(S.sum.posture, t), camSt = stateAt(S.sum.posture, t);
    const mod = showModel ? activeEvents(S.predPosture, t) : [];
    const modSt = showModel ? stateAt(S.predPosture, t) : null;
    const noLabels = showModel && S.predMeta && !S.predMeta.posture_url;
    const st = (x) => (x ? `${x[0]}${Math.floor(x[1] * 10)}` : '-');
    const key = `${document.documentElement.dataset.theme}|${split}|${st(camSt)}|${st(modSt)}|${noLabels}|${cam.map((e) => e.type + e.t).join(',')}|${mod.map((e) => e.type + e.t).join(',')}`;
    if (key === S.evKey) return;
    S.evKey = key;
    const stateChip = (x, d, who) => {
      const c = el('div', { class: `pbk-label state${who === 'model' ? ' model' : ''}` });
      c.style.setProperty('--ev', postureCol(d, x[0]));
      c.append(el('b', { text: `${who && !split ? `${who} · ` : ''}${x[0]}` }), document.createTextNode(` for ${x[1].toFixed(1)} s`));
      return c;
    };
    const chip = (e, who) => {
      const d = el('div', { class: `pbk-label${who ? ' model' : ''}` });
      d.style.setProperty('--ev', EVENT_CHIP[e.type]);
      const txt = postureEventText(e), cut = txt.indexOf(' (');
      d.append(el('b', { text: `${who ? `${who} · ` : ''}${cut > 0 ? txt.slice(0, cut) : txt}` }));
      if (cut > 0) d.append(document.createTextNode(` ${txt.slice(cut + 2, -1)}`));
      return d;
    };
    const camWho = split || !showModel ? '' : 'cameras';
    S.evCam.replaceChildren(...(camSt ? [stateChip(camSt, S.sum.posture, camWho)] : []), ...cam.map((e) => chip(e, camWho)));
    const modelChips = mod.map((e) => chip(e, split ? '' : 'model'));
    if (modSt) modelChips.unshift(stateChip(modSt, S.predPosture, 'model'));
    if (noLabels) modelChips.unshift(el('div', { class: 'pbk-label note', text: 'no posture labels for this model yet (python -m mat2pose.posture --run)' }));
    S.evModel.replaceChildren(...modelChips);
  }
  function postureAt(d, t) {
    for (const [a, b, name] of d.segments || []) if (t >= a && t <= b) return name;
    return null;
  }
  function postureEventText(e) {
    const f = (v, u) => (isNum(v) ? `${Math.round(v * 10) / 10}${u}` : null);
    const bits = [];
    // hands pushing on the mattress and forearms pressed into it, each 'both' / 'left' / 'right' / 'none'
    // (older files: arms, or arms_used true / false)
    const armsTxt = (x) => {
      const one = (v, what) => (v === 'both' ? `both ${what}s` : v === 'left' || v === 'right' ? `${v} ${what}` : null);
      const h = x.hands || x.arms || (x.arms_used === true ? 'used' : x.arms_used === false ? 'none' : null);
      if (h === 'used') return 'arms used';
      const parts = [one(h, 'hand'), one(x.forearms, 'forearm')].filter(Boolean);
      return parts.length ? parts.join(' + ') : h === 'none' ? 'no hands' : null;
    };
    if (e.type === 'stand_up') bits.push(`from ${e.before}`, f(e.lean_phase_s, ' s lean'), f(e.rise_phase_s, ' s rise'), f(e.peak_lean_deg, '° forward'), armsTxt(e));
    else if (e.type === 'sit_up') bits.push(`${e.from} → ${e.to}`, f(e.duration_s, ' s trunk up'), f(e.to_edge_s, ' s to the edge'), e.rolled_first ? 'rolled first' : null, armsTxt(e) === 'no hands' ? null : armsTxt(e));
    else if (e.type.startsWith('rise_attempt')) bits.push(f(e.hip_lift_cm, ' cm hip lift'), isNum(e.unload) ? `mat unloaded ${Math.round(e.unload * 100)}%` : null, f(e.lean_deg, '° lean'), `by ${e.by}`);
    else if (e.type === 'turn') bits.push(`${e.from} → ${e.to}`);
    else if (e.type === 'edge_sit') bits.push(f(e.duration_s, ' s'), f(e.sway_cm, ' cm sway'));
    else if (e.type === 'lie_down') bits.push(`to ${e.to}`, f(e.duration_s, ' s'));
    else if (e.type === 'exit') bits.push(f(e.away_s, ' s away'));
    else if (e.type === 'sit_down') bits.push(`after standing ${f(e.stood_s, ' s')}`, e.to ? `to ${e.to}` : null, f(e.descent_s, ' s descent'),
      f(e.load_rise_s, ' s to take the weight'), f(e.lean_deg, '° forward'), armsTxt(e));
    else if (e.type === 'return' && e.to && e.to !== 'unknown') bits.push(e.to);
    else if (e.type === 'sit_up_attempt') bits.push(f(e.peak_trunk_deg, '° trunk at most'));
    return `${EVENT_NAME[e.type] || e.type}${bits.filter(Boolean).length ? ` (${bits.filter(Boolean).join(', ')})` : ''}`;
  }
  function postureHover(d, t, w, label) {
    const name = postureAt(d, t);
    const ev = (d.events || []).find((e) => EVENT_TICK[e.type] && isNum(e.t) && Math.abs(tlX(e.t, w) - tlX(t, w)) < 4);
    return `${label}: ${name || 'unknown'}${ev ? ` · ${postureEventText(ev)}` : ''}`;
  }
  function drawErrorRow(c, w, y) {
    const P = S.pred, cols = new Map();
    for (let i = 0; i < P.n; i++) {
      const e = P.err[i];
      if (!Number.isFinite(e)) continue;
      const x = Math.round(tlX(P.t[i], w)), s = cols.get(x) || [0, 0];
      s[0] += e; s[1] += 1;
      cols.set(x, s);
    }
    c.fillStyle = COL.grid; c.globalAlpha = 0.35;
    c.fillRect(TL_L, y, w - TL_L - TL_R, ERR_H);
    c.globalAlpha = 0.95;
    for (const [x, [sum, n]] of cols) {
      const e = sum / n, hgt = Math.max(1, (Math.min(e, ERR_CAP_MM) / ERR_CAP_MM) * ERR_H);
      c.fillStyle = errColor(e);
      c.fillRect(x, y + ERR_H - hgt, 1, hgt);
    }
    c.globalAlpha = 1;
    c.font = `9px ${MONO}`; c.textAlign = 'left'; c.textBaseline = 'middle';
    for (const mm of [100, 200, 300]) {             // scale on the right: 10, 20 and 30+ cm
      const ly = Math.round(y + ERR_H - (mm / ERR_CAP_MM) * ERR_H) + 0.5;
      if (mm < ERR_CAP_MM) {
        c.strokeStyle = COL.muted; c.globalAlpha = 0.6; c.setLineDash([2, 3]);
        c.beginPath(); c.moveTo(TL_L, ly); c.lineTo(w - TL_R, ly); c.stroke();
        c.setLineDash([]); c.globalAlpha = 1;
      }
      c.fillStyle = COL.muted; c.fillText(mm < ERR_CAP_MM ? `${mm / 10} cm` : `${mm / 10}+`, w - TL_R + 4, ly);
    }
  }
  function timelineLayout(rows) {
    let y = 4;
    const at = rows.map((r) => { const top = y; y += r.h + LANE_GAP; return top; });
    const base = y + 3;
    return { at, base, height: base + 28 };
  }
  function renderTimeline(t) {
    const cv = S.tl, dpr = window.devicePixelRatio || 1;
    const rows = timelineRows(), lay = timelineLayout(rows);
    if (S.tlBox && S.tlBox.style.height !== `${lay.height}px`) {
      S.tlBox.style.height = `${lay.height}px`;
      S.dirty = true;                  // draw again at the new size on the next frame
    }
    const w = cv.clientWidth, h = cv.clientHeight;
    if (!w) return;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    const key = [w, h, dpr, rows.map((r) => r.name).join('|'), S.pred ? S.pred.n : 0, S.predMeta && S.predMeta.url,
      S.predPosture ? (S.predPosture.segments || []).length : 0, S.sum.posture ? (S.sum.posture.segments || []).length : 0,
      S.pose ? S.pose.n : 0, S.pIndex ? S.pIndex.length : 0, S.videos.map((v) => v.el.duration).join(','),
      document.documentElement.dataset.theme].join(';');   // light / dark: the rows are drawn in its colours
    if (!S.tlCache || S.tlCache.key !== key) {
      const off = document.createElement('canvas');
      off.width = cv.width; off.height = cv.height;
      const c = off.getContext('2d');
      c.setTransform(dpr, 0, 0, dpr, 0, 0);
      c.font = `10px ${MONO}`;
      rows.forEach((r, k) => {
        r.draw(c, w, lay.at[k]);
        c.font = `10px ${MONO}`; c.fillStyle = COL.muted; c.textAlign = 'right'; c.textBaseline = 'middle';
        c.fillText(r.name, TL_L - 6, lay.at[k] + r.h / 2);
      });
      const base = lay.base;
      c.strokeStyle = COL.line; c.beginPath(); c.moveTo(TL_L, base + 0.5); c.lineTo(w - TL_R, base + 0.5); c.stroke();
      // events: markers tall, take start/stop medium, the rest short
      for (const e of shownEvents()) {
        const x = Math.round(tlX(e.t_s, w)) + 0.5;
        const marker = e.event === 'marker', edge = e.event === 'start' || e.event === 'stop';
        c.strokeStyle = marker ? COL.mark : edge ? COL.text : e.event.startsWith('hr') ? COL.hr : COL.muted;
        c.lineWidth = marker ? 2 : 1;
        c.beginPath(); c.moveTo(x, base - (marker ? 6 : 3)); c.lineTo(x, base + (marker ? 12 : edge ? 9 : 5)); c.stroke();
      }
      c.lineWidth = 1;
      const span = S.t1 - S.t0;
      const stepS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600].find((s) => span / s <= 10) || 7200;
      c.fillStyle = COL.muted; c.textAlign = 'center'; c.textBaseline = 'top';
      for (let s = Math.ceil(S.t0 / stepS) * stepS; s <= S.t1; s += stepS) c.fillText(fmtDur(s), tlX(s, w), base + 14);
      S.tlCache = { key, off };
    }
    const ctx = cv.getContext('2d');
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, cv.width, cv.height);
    ctx.drawImage(S.tlCache.off, 0, 0);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const px = Math.round(tlX(t, w)) + 0.5;
    ctx.strokeStyle = COL.rec; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(px, 0); ctx.lineTo(px, h); ctx.stroke();
    ctx.lineWidth = 1;
  }
  // What the rows say at time t, for the hover and the readout under the 3D view.
  function skelAt(t) {
    if (!S.pose || !S.pose.n) return null;
    const i = nearest(S.pose.t, t);
    if (i < 0 || Math.abs(S.pose.t[i] - t) > POSE_GAP_S) return { have: 0, of: skelCounts().of };
    const sk = skelCounts();
    return { have: sk.have[i], of: sk.of };
  }
  const nearMatGap = (t) => matGaps().some(([a, b]) => t >= a - 0.9 && t <= b + 0.9);   // within a model window
  function noPredictionWhy(t) {
    if (offMat(t)) return 'off the mat (no contact, so no prediction)';
    if (nearMatGap(t)) return 'no prediction: the mat skipped a frame here';
    return 'no prediction here';
  }
  function bindTimeline() {
    const cv = S.tl;
    let drag = false, wasPlaying = false;
    const at = (e) => { const r = cv.getBoundingClientRect(); return tlT(e.clientX - r.left, r.width); };
    cv.addEventListener('pointerdown', (e) => { drag = true; wasPlaying = S.clock.playing; pause(); cv.setPointerCapture(e.pointerId); seek(at(e)); });
    cv.addEventListener('pointermove', (e) => {
      if (drag) { seek(at(e)); return; }
      const t = at(e), w = cv.clientWidth;
      const ev = shownEvents().find((x) => Math.abs(tlX(x.t_s, w) - tlX(t, w)) < 4);
      const parts = [ev ? `${fmtT(ev.t_s)} ${ev.event}${ev.label ? `: ${ev.label}` : ''} (${ev.source})` : fmtT(t)];
      const sk = skelAt(t);
      if (sk) parts.push(sk.have ? `skeleton ${sk.have}/${sk.of} joints${sk.have < FULL_FRAC * sk.of ? ' (partial)' : ''}` : 'no skeleton');
      if (S.pIndex && S.pIndex.length && matGaps().some(([a, b]) => t >= a && t <= b)) parts.push('mat skipped a frame');
      if (S.sum.posture) parts.push(postureHover(S.sum.posture, t, w, 'posture'));
      if (S.predPosture) parts.push(postureHover(S.predPosture, t, w, 'model posture'));
      if (S.pred && S.pred.n) {
        const i = nearest(S.pred.t, t);
        if (i >= 0 && Math.abs(S.pred.t[i] - t) <= PRED_GAP_S) parts.push(`model error ${fmtMm(S.pred.err[i])}`);
        else parts.push(`model: ${noPredictionWhy(t)}`);
      }
      cv.title = parts.join(' · ');
    });
    const end = () => { if (drag) { drag = false; if (wasPlaying) play(); } };
    cv.addEventListener('pointerup', end);
    cv.addEventListener('pointercancel', end);
  }

  // a new colour scale: repaint the mat at the playhead (renderMat also recolours the 3D views' mat)
  if (window.MDEHeat) MDEHeat.onChange(() => { if (S) { S.matRec = -2; S.dirty = true; } });
  // light / dark switched (static/theme.js): the timeline and the side chart repaint (the dashboard re-reads COL first)
  window.addEventListener('leva-theme', () => { if (S) { S.matRec = -2; S.dirty = true; } });

  window.MDEPlayback = { open, close, isOpen: () => !!S };
  // /#play=<take>&t=<seconds>: open that take there (the Live page's replays link here when a take was recording)
  function openFromHash() {
    const m = /^#play=([^&]+)(?:&t=([\d.]+))?$/.exec(location.hash);
    if (!m) return;
    history.replaceState(null, '', location.pathname + location.search);
    open(decodeURIComponent(m[1]), { t: m[2] ? Number(m[2]) : null });
  }
  window.addEventListener('hashchange', openFromHash);
  openFromHash();
})();
