(function () {
  var STORAGE_KEY = 'nw-theme';
  var root = document.documentElement;
  var toggle = null;

  function getStored() {
    try {
      return localStorage.getItem(STORAGE_KEY);
    } catch (e) {
      return null;
    }
  }

  function getSystem() {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }

  function getTheme() {
    var stored = getStored();
    return stored === 'dark' || stored === 'light' ? stored : getSystem();
  }

  function updateThemedImages(theme) {
    document.querySelectorAll('[data-src-dark]').forEach(function (img) {
      if (!img.dataset.srcLight) {
        img.dataset.srcLight = img.getAttribute('src');
      }
      img.src = theme === 'dark' ? img.dataset.srcDark : img.dataset.srcLight;
    });
  }

  function updateFavicon(theme) {
    var link = document.querySelector('link[data-themed-favicon]');
    if (!link) return;
    link.href = theme === 'dark' ? 'assets/favicon-dark.svg?v=2' : 'assets/favicon.svg?v=2';
  }

  function setTheme(theme, persist) {
    if (theme !== 'dark' && theme !== 'light') theme = 'light';

    if (theme === 'dark') {
      root.setAttribute('data-theme', 'dark');
    } else {
      root.removeAttribute('data-theme');
    }

    if (persist !== false) {
      try {
        localStorage.setItem(STORAGE_KEY, theme);
      } catch (e) {}
    }

    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', theme === 'dark' ? '#0f0f10' : '#f7f6f3');

    if (toggle) {
      toggle.setAttribute('aria-label', theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme');
      toggle.setAttribute('title', theme === 'dark' ? 'Light mode' : 'Dark mode');
    }

    updateThemedImages(theme);
    updateFavicon(theme);

    window.dispatchEvent(new CustomEvent('themechange', { detail: { theme: theme } }));
  }

  function toggleTheme() {
    setTheme(getTheme() === 'dark' ? 'light' : 'dark');
  }

  document.addEventListener('DOMContentLoaded', function () {
    toggle = document.getElementById('theme-toggle');
    if (toggle) toggle.addEventListener('click', toggleTheme);
    setTheme(getTheme(), false);
  });
})();
