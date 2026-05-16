// Pings the Noteweave backend health endpoint every 30s and updates
// the `#nw-health-pill` element with a dot + label. Two states:
//   • green dot + "All Noteweave systems are online"  (health.status === "ok")
//   • red dot   + "Noteweave systems are offline"      (otherwise)
//
// Drops in silently when the element isn't present (e.g. a page without
// a footer). The endpoint is hard-coded to prod since the marketing
// site is static — local dev sees prod health, which is correct.

(function () {
  const HEALTH_URL = 'https://api.noteweave.io/health';
  const POLL_MS = 30_000;

  function render(el, state) {
    const dot = el.querySelector('.nw-health-dot');
    const label = el.querySelector('.nw-health-label');
    if (!dot || !label) return;

    if (state === 'live') {
      dot.style.background = '#22c55e';
      dot.style.boxShadow = '0 0 6px rgba(34, 197, 94, 0.55)';
      label.textContent = 'All Noteweave systems are online';
      el.setAttribute('data-state', 'live');
    } else if (state === 'down') {
      dot.style.background = '#ef4444';
      dot.style.boxShadow = '0 0 6px rgba(239, 68, 68, 0.55)';
      label.textContent = 'Noteweave systems are offline';
      el.setAttribute('data-state', 'down');
    } else {
      dot.style.background = '#a8a8a8';
      dot.style.boxShadow = 'none';
      label.textContent = 'Checking status…';
      el.setAttribute('data-state', 'loading');
    }
  }

  async function check(el) {
    try {
      const res = await fetch(HEALTH_URL, { cache: 'no-store' });
      if (!res.ok) {
        render(el, 'down');
        return;
      }
      const data = await res.json();
      render(el, data && data.status === 'ok' ? 'live' : 'down');
    } catch (_e) {
      render(el, 'down');
    }
  }

  function init() {
    const el = document.getElementById('nw-health-pill');
    if (!el) return;
    render(el, 'loading');
    check(el);
    setInterval(() => check(el), POLL_MS);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
