// Light and dark themes for the recorder's pages (the dashboard and its playback, the full mat viewer, the live page).
// Load it in <head> before the page's own scripts, next to static/theme.css:
//   <link rel="stylesheet" href="/static/theme.css">   (after the page's <style>)
//   <script src="/static/theme.js"></script>
// It sets <html data-theme="light"> or "dark" before the page draws, so there is no flash. Dark is each page's own
// :root; static/theme.css holds the light palette. The choice is kept in this browser (localStorage 'leva-theme')
// and follows across open tabs; with nothing saved the page follows the system's appearance.
// Any element with a data-theme-toggle attribute becomes a light/dark switch. Code that paints canvases or 3D
// listens for the 'leva-theme' event on window (detail.theme is 'light' or 'dark') and repaints with the new colours;
// LevaTheme.color('text') reads a colour variable as it is now.
'use strict';
(function () {
  const KEY = 'leva-theme';
  const root = document.documentElement;
  const mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;
  const saved = () => {
    try { const v = localStorage.getItem(KEY); return v === 'light' || v === 'dark' ? v : null; } catch { return null; }
  };
  const system = () => (mq && mq.matches ? 'light' : 'dark');
  const SUN = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M5.3 18.7l1.6-1.6M17.1 6.9l1.6-1.6"/></svg>';
  const MOON = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M20.5 14.6A8.6 8.6 0 0 1 9.4 3.5a8.6 8.6 0 1 0 11.1 11.1Z"/></svg>';
  let theme = null;

  function label(b) {
    const next = theme === 'light' ? 'dark' : 'light';
    b.innerHTML = theme === 'light' ? MOON : SUN;      // the icon shows where a click goes
    b.title = `Switch to ${next} mode`;
    b.setAttribute('aria-label', b.title);
  }
  function apply(t) {
    if (t === theme) return;
    theme = t;
    root.dataset.theme = t;
    for (const b of document.querySelectorAll('[data-theme-toggle]')) label(b);
    window.dispatchEvent(new CustomEvent('leva-theme', { detail: { theme: t } }));
  }
  function set(t) {
    if (t !== 'light' && t !== 'dark') return;
    try { localStorage.setItem(KEY, t); } catch { /* storage off: this page only */ }
    apply(t);
  }
  const toggle = () => set(theme === 'light' ? 'dark' : 'light');

  apply(saved() || system());
  if (mq && mq.addEventListener) mq.addEventListener('change', () => { if (!saved()) apply(system()); });
  window.addEventListener('storage', (e) => { if (e.key === KEY) apply(saved() || system()); });   // switched in another tab

  function wire() {
    for (const b of document.querySelectorAll('[data-theme-toggle]')) {
      if (b.dataset.themeWired) continue;
      b.dataset.themeWired = '1';
      label(b);
      b.addEventListener('click', toggle);
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire); else wire();

  window.LevaTheme = {
    get: () => theme, set, toggle, wire,
    color: (name) => getComputedStyle(root).getPropertyValue(`--${name}`).trim(),
    onChange: (f) => window.addEventListener('leva-theme', (e) => f(e.detail.theme)),
  };
})();
