// Mat colour scales, shared by every mat view: the dashboard's mat, its 3D views and playback (static/view3d.js,
// static/playback.js) and the full viewer (original_viewer.html). The choice is kept in this browser
// (localStorage 'mde-heat-scale') and follows across open tabs of the recorder. Each scale is [t, r, g, b] stops,
// t from 0 (no load) to 1 (the Full scale setting). In the light theme (static/theme.js) each scale uses its 'light'
// stops: no load is a pale warm grey and the colours run light to dark, so more pressure stands out on a light page.
'use strict';
(function () {
  const SCALES = {
    leva: {
      label: 'Leva: navy → yellow',
      title: 'Dark grey for no load, then navy → slate → mauve → salmon → peach → pale yellow',
      // the warm half arrives early: salmon from ~0.44, orange around the middle, yellow by ~0.64
      stops: [[0.00, 27, 31, 40], [0.06, 21, 45, 79], [0.15, 22, 55, 100], [0.22, 35, 64, 111], [0.30, 82, 82, 123],
        [0.37, 114, 98, 113], [0.44, 178, 124, 116], [0.52, 225, 154, 121], [0.64, 235, 191, 127], [1.00, 246, 226, 186]],
      // light: the same colours the other way round, cream -> peach -> salmon -> mauve -> slate -> navy
      lightLabel: 'Leva: cream → navy',
      lightTitle: 'Pale warm grey for no load, then cream → peach → salmon → mauve → slate → navy',
      light: [[0.00, 236, 229, 222], [0.06, 246, 222, 178], [0.18, 236, 186, 128], [0.32, 225, 150, 118], [0.48, 178, 118, 116],
        [0.62, 114, 94, 118], [0.78, 52, 70, 116], [1.00, 20, 32, 62]],
    },
    original: {
      label: 'Original: violet → yellow',
      title: 'Dark grey for no load, then violet → red → orange → pale yellow (inferno-like)',
      stops: [[0.00, 27, 31, 40], [0.08, 40, 16, 72], [0.25, 87, 16, 110], [0.42, 140, 35, 105],
        [0.58, 199, 63, 75], [0.72, 239, 108, 35], [0.86, 252, 165, 10], [1.00, 252, 246, 176]],
      lightLabel: 'Original: yellow → violet',
      lightTitle: 'Pale warm grey for no load, then yellow → orange → red → violet (inferno-like, reversed)',
      light: [[0.00, 236, 229, 222], [0.10, 252, 226, 140], [0.25, 252, 165, 10], [0.42, 239, 108, 35], [0.58, 199, 63, 75],
        [0.75, 140, 35, 105], [0.90, 87, 16, 110], [1.00, 40, 16, 72]],
    },
  };
  const KEY = 'mde-heat-scale', DEFAULT = 'leva';
  const known = (n) => typeof n === 'string' && Object.prototype.hasOwnProperty.call(SCALES, n);
  let name = DEFAULT;
  try { const saved = localStorage.getItem(KEY); if (known(saved)) name = saved; } catch { /* storage off: the default */ }
  const subs = [];
  const notify = () => { for (const f of subs) { try { f(name); } catch (e) { console.error(e); } } };
  const light = () => document.documentElement.dataset.theme === 'light';
  const stopsOf = (scale) => (light() && scale.light) || scale.stops;
  const labelOf = (scale) => (light() && scale.lightLabel) || scale.label;
  const titleOf = (scale) => (light() && scale.lightTitle) || scale.title;
  window.addEventListener('leva-theme', notify);   // the theme changed: every mat view repaints with the other stops

  // t in [0, 1] -> [r, g, b] (integers)
  function ramp(t) {
    const S = stopsOf(SCALES[name]);
    t = Math.max(0, Math.min(1, t || 0));
    for (let i = 1; i < S.length; i++) {
      const [t1, r1, g1, b1] = S[i];
      if (t <= t1) {
        const [t0, r0, g0, b0] = S[i - 1];
        const k = (t - t0) / (t1 - t0);
        return [r0 + (r1 - r0) * k, g0 + (g1 - g0) * k, b0 + (b1 - b0) * k].map(Math.round);
      }
    }
    return S[S.length - 1].slice(1);
  }
  // the scale as a CSS gradient, for legends
  function css(direction = 'to right', scale = name) {
    const S = stopsOf(SCALES[known(scale) ? scale : name]);
    return `linear-gradient(${direction}, ${S.map(([t, r, g, b]) => `rgb(${r},${g},${b}) ${t * 100}%`).join(', ')})`;
  }
  function set(n) {
    if (!known(n) || n === name) return;
    name = n;
    try { localStorage.setItem(KEY, n); } catch { /* storage off: this page only */ }
    notify();
  }
  // a <select> listing the scales, kept in step with the current one
  function fillSelect(sel) {
    const fill = () => {
      sel.replaceChildren(...Object.entries(SCALES).map(([k, s]) => {
        const o = document.createElement('option');
        o.value = k; o.textContent = labelOf(s); o.title = titleOf(s);
        return o;
      }));
      sel.value = name;
      sel.title = titleOf(SCALES[name]);
    };
    fill();
    sel.addEventListener('change', () => set(sel.value));
    subs.push(fill);                               // a new scale, or the theme changed (the labels differ)
  }
  window.addEventListener('storage', (e) => {      // picked in another tab
    if (e.key === KEY && known(e.newValue) && e.newValue !== name) { name = e.newValue; notify(); }
  });
  window.MDEHeat = { SCALES, ramp, css, set, fillSelect, get: () => name, onChange: (f) => subs.push(f) };
})();
