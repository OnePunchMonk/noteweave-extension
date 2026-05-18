/**
 * webapp-urls.js — Rewrite hardcoded apps.noteweave.io links to the
 * right environment.
 *
 * Marketing HTML embeds production URLs (https://apps.noteweave.io/login,
 * /signup, /dashboard, /download). When the site is served from
 * localhost in dev, those links would send the user to prod instead of
 * the local webapp on :3000. This script swaps the host on load.
 *
 * Idempotent + cheap: walks all `<a href*="apps.noteweave.io">` once at
 * DOMContentLoaded and patches the href. Skips entirely in prod
 * (location.hostname === 'noteweave.io').
 */
(function () {
  'use strict';

  var host = location.hostname;
  // Decide target webapp URL by serving host. Skip when we're already
  // on a noteweave.io host — links should stay as prod.
  var targetWebapp = null;
  if (host === 'localhost' || host === '127.0.0.1') {
    targetWebapp = 'http://localhost:3000';
  }
  if (!targetWebapp) return;  // prod or unknown → don't touch

  function rewrite() {
    var anchors = document.querySelectorAll('a[href^="https://apps.noteweave.io"]');
    for (var i = 0; i < anchors.length; i++) {
      var a = anchors[i];
      var href = a.getAttribute('href');
      a.setAttribute(
        'href',
        href.replace('https://apps.noteweave.io', targetWebapp),
      );
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', rewrite);
  } else {
    rewrite();
  }
})();
