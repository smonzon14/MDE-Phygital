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
  .pbk-head select { max-width: 360px; font-size: 12px; }
  .pbk-mat { grid-area: mat; display: flex; flex-direction: column; padding: 6px 8px; }
  .pbk-mat canvas { flex: 1; min-height: 0; width: 100%; display: block; }
  .pbk-matinfo, .pbk-envrow { font: 11px var(--mono); color: var(--muted); margin-top: 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .pbk-matinfo b, .pbk-envrow b { color: var(--text); font-weight: 500; }
  .pbk-side { grid-area: side; display: flex; flex-direction: column; padding: 6px 8px; }
  .pbk-bpm { font: 30px var(--mono); color: var(--hr); line-height: 1; }
  .pbk-bpm small { font-size: 12px; color: var(--muted); margin-left: 4px; }
  .pbk-side canvas { flex: 1; min-height: 50px; width: 100%; display: block; margin-top: 4px; }
  .pbk-tl { height: 58px; margin: 0 10px; position: relative; }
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
  const OFF_MAT_COL = '#2c3140';      // model lane where nobody touches the mat: no prediction, by design
  // Is t (s) in a stretch with nobody on the mat (the model's contact gate, ml/mat2pose/contact.py)?
  const offMat = (t) => ((S.predMeta && S.predMeta.off_mat_s) || []).some(([a, b]) => t >= a - PRED_GAP_S && t <= b + PRED_GAP_S);
  function predLabel(p) {
    return `Model ${p.run} · ${fmtMm(p.mpjpe_mm)}${p.in_training ? ' · trained on this take' : ' · held out'}`;
  }
  async function selectPrediction(p) {
    const sess = S;
    S.pred = null;
    S.predMeta = p;
    S.predLane = null;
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
  async function open(takeId) {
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
    S.predInfo = el('div', { class: 'pbk-pred', hidden: true,
      title: 'Mean joint error of the model against the camera skeleton at the playhead, and over the whole take (frames with someone on the mat). Timeline lane "model": green < 10 cm, amber < 20 cm, red above; dark = off the mat, where the model makes no prediction.' });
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
    // heart rate + room
    const side = el('div', { class: 'pbk-box pbk-side' });
    S.bpm = el('div', { class: 'pbk-bpm' }, '--', el('small', { text: 'bpm' }));
    S.hrCanvas = el('canvas', { 'aria-label': 'Heart rate around the playhead' });
    S.envRow = el('div', { class: 'pbk-envrow' });
    side.append(S.bpm, S.hrCanvas, S.envRow);
    grid.append(side);
    box.append(grid);
    applyCompare();
    if (typeof ResizeObserver === 'function') {
      S.gridRO = new ResizeObserver(() => sizeVideoColumns());
      S.gridRO.observe(grid);
    }
    // timeline + controls
    const tl = el('div', { class: 'pbk-tl' });
    S.tl = el('canvas', { 'aria-label': 'Timeline: click or drag to move the playhead' });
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
        S.predInfo.textContent = `model ${fmtMm(P.err[i])} now · ${fmtMm(S.predMeta.mpjpe_mm)} over the take`;
      } else {
        S.view.setGhost(null);
        if (S.view2) S.view2.setGhost(null);
        S.predInfo.textContent = offMat(t) ? 'model: off the mat (no contact, so no prediction)' : 'model: no prediction here';
      }
    }
    renderMat(t);
    renderHr(t);
    renderTimeline(t);
    // the latest event / marker near the playhead
    const ev = (S.sum.events || []).filter((e) => Math.abs(e.t_s - t) < 0.6 && e.event !== 'camera_recording');
    S.evEl.textContent = ev.length ? `${ev[ev.length - 1].event}${ev[ev.length - 1].label ? `: ${ev[ev.length - 1].label}` : ''}` : '';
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
    const fs = (typeof mat !== 'undefined' && isNum(mat.fullScaleMv)) ? mat.fullScaleMv : 3100;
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
      ctx.fillStyle = vals ? `rgb(${r},${g},${b})` : 'rgb(27,31,40)';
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
    if (!hr || !hr.length) {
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
  const TL_PAD = 16;
  function tlX(t, w) { return TL_PAD + ((t - S.t0) / (S.t1 - S.t0)) * (w - 2 * TL_PAD); }
  function renderTimeline(t) {
    const cv = S.tl, dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth, h = cv.clientHeight;
    if (!w) return;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.font = `10px ${MONO}`;
    const lanes = [];
    for (const v of S.videos) {
      if (v.ok && isNum(v.start)) lanes.push([`${v.slot === 'camA' ? 'A' : 'B'}`, v.start, v.start + (Number.isFinite(v.el.duration) ? v.el.duration : (v.info.duration_s || 0)), v.slot === 'camA' ? '#fca50a' : '#4cc9f0']);
    }
    if (S.pose && S.pose.n) lanes.push(['3D', S.pose.t[0], S.pose.t[S.pose.n - 1], COL.live]);
    if (S.pIndex && S.pIndex.length) lanes.push(['mat', S.pIndex[0], S.pIndex[S.pIndex.length - 1], '#8b5cf6']);
    if (S.pred && S.pred.n) lanes.push(['model', S.pred.t[0], S.pred.t[S.pred.n - 1], null]);
    const laneH = 5, top = 4;
    lanes.forEach(([name, a, b, col], k) => {
      if (name === 'model') { drawErrorLane(ctx, w, top + k * (laneH + 2), laneH); return; }
      ctx.fillStyle = col; ctx.globalAlpha = 0.55;
      ctx.fillRect(tlX(a, w), top + k * (laneH + 2), Math.max(1, tlX(b, w) - tlX(a, w)), laneH);
    });
    ctx.globalAlpha = 1;
    const base = top + lanes.length * (laneH + 2) + 4;
    ctx.strokeStyle = COL.line; ctx.beginPath(); ctx.moveTo(TL_PAD, base + 0.5); ctx.lineTo(w - TL_PAD, base + 0.5); ctx.stroke();
    // events: markers tall, take start/stop medium, the rest short
    for (const e of S.sum.events || []) {
      const x = Math.round(tlX(e.t_s, w)) + 0.5;
      const marker = e.event === 'marker', edge = e.event === 'start' || e.event === 'stop';
      ctx.strokeStyle = marker ? COL.mark : edge ? COL.text : e.event.startsWith('hr') ? COL.hr : COL.muted;
      ctx.lineWidth = marker ? 2 : 1;
      ctx.beginPath(); ctx.moveTo(x, base - (marker ? 6 : 3)); ctx.lineTo(x, base + (marker ? 12 : edge ? 9 : 5)); ctx.stroke();
    }
    // time labels
    const span = S.t1 - S.t0;
    const stepS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600].find((s) => span / s <= 10) || 7200;
    ctx.fillStyle = COL.muted; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
    for (let s = Math.ceil(S.t0 / stepS) * stepS; s <= S.t1; s += stepS) ctx.fillText(fmtDur(s), tlX(s, w), base + 14);
    // playhead
    const px = Math.round(tlX(t, w)) + 0.5;
    ctx.strokeStyle = COL.rec; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(px, 0); ctx.lineTo(px, h); ctx.stroke();
  }
  // The model lane: one pixel column per time slice, coloured by the model's mean error there.
  function drawErrorLane(ctx, w, y, hgt) {
    const P = S.pred;
    if (!S.predLane || S.predLane.w !== w) {
      const cols = new Map();
      for (let i = 0; i < P.n; i++) {
        const x = Math.round(tlX(P.t[i], w)), e = P.err[i];
        const c = cols.get(x) || [0, 0];
        if (Number.isFinite(e)) { c[0] += e; c[1] += 1; }
        cols.set(x, c);
      }
      S.predLane = { w, cols: [...cols].map(([x, [sum, n]]) => [x, errColor(n ? sum / n : NaN)]) };
    }
    ctx.globalAlpha = 0.9;
    ctx.fillStyle = OFF_MAT_COL;
    for (const [a, b] of (S.predMeta && S.predMeta.off_mat_s) || []) {
      ctx.fillRect(tlX(a, w), y, Math.max(1, tlX(b, w) - tlX(a, w)), hgt);
    }
    for (const [x, col] of S.predLane.cols) { ctx.fillStyle = col; ctx.fillRect(x, y, 1, hgt); }
    ctx.globalAlpha = 1;
  }
  function bindTimeline() {
    const cv = S.tl;
    let drag = false, wasPlaying = false;
    const at = (e) => { const r = cv.getBoundingClientRect(); return S.t0 + ((e.clientX - r.left - TL_PAD) / (r.width - 2 * TL_PAD)) * (S.t1 - S.t0); };
    cv.addEventListener('pointerdown', (e) => { drag = true; wasPlaying = S.clock.playing; pause(); cv.setPointerCapture(e.pointerId); seek(at(e)); });
    cv.addEventListener('pointermove', (e) => {
      if (drag) { seek(at(e)); return; }
      const t = at(e), w = cv.clientWidth;
      const ev = (S.sum.events || []).find((x) => Math.abs(tlX(x.t_s, w) - tlX(t, w)) < 4);
      let title = ev ? `${fmtT(ev.t_s)} ${ev.event}${ev.label ? `: ${ev.label}` : ''} (${ev.source})` : fmtT(t);
      if (S.pred && S.pred.n) {
        const i = nearest(S.pred.t, t);
        if (i >= 0 && Math.abs(S.pred.t[i] - t) <= PRED_GAP_S) title += ` · model ${fmtMm(S.pred.err[i])}`;
        else if (offMat(t)) title += ' · off the mat';
      }
      cv.title = title;
    });
    const end = () => { if (drag) { drag = false; if (wasPlaying) play(); } };
    cv.addEventListener('pointerup', end);
    cv.addEventListener('pointercancel', end);
  }

  window.MDEPlayback = { open, close, isOpen: () => !!S };
})();
