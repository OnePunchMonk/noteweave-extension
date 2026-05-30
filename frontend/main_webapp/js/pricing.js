/**
 * pricing.js — Marketing-site pricing page (anon-only).
 *
 * Renders the 4 plan tiers fetched from /billing/plans. Every CTA
 * (except Enterprise) redirects to the webapp's /signup with
 * ?next=/dashboard/billing — the actual checkout flow lives in the
 * authenticated webapp.
 *
 * Marketing site is a static site with no auth state; we don't try to
 * personalize for signed-in users here. (An earlier draft used a
 * shared-cookie scheme; rolled back due to complexity. Pricing always
 * shows all plans and pushes the user into the webapp.)
 */
(function () {
  'use strict';

  // Resolve once. Local dev → localhost; prod → noteweave.io subdomains.
  var host = location.hostname;
  var WEBAPP_URL =
    (host === 'localhost' || host === '127.0.0.1') ? 'http://localhost:3000' :
    'https://apps.noteweave.io';
  var API_URL =
    (host === 'localhost' || host === '127.0.0.1') ? 'http://localhost:7432' :
    'https://api.noteweave.io';

  var DISPLAY_ORDER = ['free', 'pro', 'premium', 'enterprise'];

  // Caches the visitor's country across renders. Set once by detectCountry()
  // on init. 'IN' → ₹ pricing; anything else (including null = detection
  // failed) → $ pricing. We default to $ on failure because non-Indian
  // visitors who see ₹ are far more confused than Indians who see $.
  var COUNTRY = null;

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  /** Detect the visitor's country via ipapi.co. Falls back to a
   *  browser-timezone hint (Asia/Kolkata → IN) only if the request
   *  fails (network error, CSP block, bad payload). Returns null if
   *  neither resolves — caller treats null as "show USD."
   *
   *  Side effects:
   *    - logs `[pricing] geo` with ip + country to console.
   *    - writes session cookie `nw_country=<XX>` (host-only, no Max-Age,
   *      SameSite=Lax) so other pages on noteweave.io can read it
   *      without re-hitting ipapi.co. Cookie is not set if detection
   *      fell back to timezone (we don't have an IP to associate). */
  function detectCountry() {
    return new Promise(function (resolve) {
      try {
        // /json/ gives ip + country_code + city + region in one call,
        // so we can log a real IP alongside the country code. Free
        // tier is 1000 req/day per IP.
        fetch('https://ipapi.co/json/', { method: 'GET' })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (data) {
            if (!data) {
              var c = tzFallback();
              console.log('[pricing] geo: ipapi.co empty body, tz fallback ->', c);
              return resolve(c);
            }
            var c = String(data.country_code || data.country || '').trim().toUpperCase();
            console.log('[pricing] geo:', {
              ip: data.ip,
              country: c || null,
              city: data.city,
              region: data.region,
              org: data.org,
              ua: navigator.userAgent,
            });
            if (/^[A-Z]{2}$/.test(c)) {
              // Session cookie — no Max-Age, host-only (no domain attr),
              // path=/ so any page on the marketing site can read it.
              try {
                document.cookie = 'nw_country=' + c + '; path=/; SameSite=Lax';
              } catch (e) { /* ignore */ }
              resolve(c);
            } else {
              var fb = tzFallback();
              console.log('[pricing] geo: bad country code from ipapi.co, tz fallback ->', fb);
              resolve(fb);
            }
          })
          .catch(function (err) {
            var c = tzFallback();
            console.log('[pricing] geo: ipapi.co fetch failed (' + (err && err.message) + '), tz fallback ->', c);
            resolve(c);
          });
      } catch (e) {
        resolve(tzFallback());
      }
    });
  }

  function tzFallback() {
    try {
      var tz = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
      // Only special-case India here; everything else falls through to
      // "non-IN", which renders as USD. We don't need a per-country
      // TZ map for marketing pricing — only IN/non-IN matters.
      if (tz === 'Asia/Kolkata' || tz === 'Asia/Calcutta') return 'IN';
    } catch (e) { /* ignore */ }
    return null;
  }

  function fmtPrice(p) {
    if (p.price_inr_per_month === null || p.price_inr_per_month === undefined) {
      return 'Contact us';
    }
    if (p.price_inr_per_month === 0) return 'Free';
    if (COUNTRY === 'IN') return '₹' + p.price_inr_per_month + '/mo';
    if (p.price_usd_per_month !== undefined && p.price_usd_per_month !== null) {
      return '$' + p.price_usd_per_month + '/mo';
    }
    return '₹' + p.price_inr_per_month + '/mo';
  }

  /** Drop marketing copy that doesn't apply to the current pricing
   *  iteration (e.g. "Up to 5 teammates" — teams haven't shipped yet). */
  function filterFeatures(features) {
    if (!Array.isArray(features)) return [];
    return features.filter(function (f) {
      var low = String(f).toLowerCase();
      if (low.indexOf('teammate') >= 0) return false;
      if (low.indexOf('team member') >= 0) return false;
      if (low.indexOf('seats') >= 0 || /\bseat\b/.test(low)) return false;
      return true;
    });
  }

  function cardHtml(slug, plan) {
    // "Most popular" highlights Pro, not Premium — Pro is the
    // expected best-fit tier for individual researchers; Premium is
    // for power users / small teams. (If we re-introduce teams later
    // and Premium becomes the default, flip the slug here.)
    var isPopular = slug === 'pro';
    var ctaLabel =
      slug === 'enterprise' ? 'Contact sales' :
      slug === 'free' ? 'Start 14-day free trial' :
      'Get started';

    // CTA variant per tier — maps to the site-wide button language:
    //   free       → outlined transparent (low-emphasis, signals "no payment")
    //   pro        → solid primary (.btn-dark) — popular tier, strongest CTA
    //   premium    → solid secondary (.btn-light)
    //   enterprise → solid secondary (.btn-light) — secondary because it
    //                routes to sales, not self-serve checkout
    var ctaVariant =
      slug === 'free' ? 'plan-cta-outline' :
      slug === 'pro' ? 'plan-cta-primary' :
      'plan-cta-secondary';

    var featuresHtml = filterFeatures(plan.features).map(function (f) {
      return '<li><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg><span>' + escapeHtml(f) + '</span></li>';
    }).join('');

    var trialSubtitle =
      (slug === 'pro' || slug === 'premium')
        ? '<p class="plan-trial">Includes 14-day free trial</p>'
        : '';

    return (
      '<div class="plan-card' + (isPopular ? ' is-popular' : '') + '" data-slug="' + slug + '">' +
        (isPopular ? '<span class="plan-badge is-popular">Most popular</span>' : '') +
        '<h3 class="plan-name">' + escapeHtml(plan.name) + '</h3>' +
        '<p class="plan-price"><strong>' + fmtPrice(plan) + '</strong></p>' +
        trialSubtitle +
        '<ul class="plan-features">' + featuresHtml + '</ul>' +
        '<button type="button" class="plan-cta ' + ctaVariant + '" data-action-slug="' + slug + '">' +
          escapeHtml(ctaLabel) +
        '</button>' +
      '</div>'
    );
  }

  function attachHandlers() {
    var btns = document.querySelectorAll('.plan-cta');
    for (var i = 0; i < btns.length; i++) {
      btns[i].addEventListener('click', function (e) {
        var slug = e.currentTarget.getAttribute('data-action-slug');
        if (slug === 'enterprise') {
          window.open('https://noteweave.io/contact-us.html#contact-form', '_blank', 'noopener,noreferrer');
          return;
        }
        // Everyone else — anon-only flow. Send to webapp signup with
        // ?next so they land on Billing after email-verify.
        window.location.href =
          WEBAPP_URL + '/signup?next=' + encodeURIComponent('/dashboard/billing');
      });
    }
  }

  async function init() {
    var statusEl = document.getElementById('pricing-status');
    var errEl = document.getElementById('pricing-error');
    var grid = document.getElementById('pricing-grid');
    if (!grid) return;
    if (statusEl) statusEl.textContent = 'Loading plans…';
    try {
      // Fire GeoIP + plans in parallel so we don't sequentially block.
      // detectCountry settles within 2s either way; plans is usually <500ms.
      var both = await Promise.all([
        detectCountry(),
        fetch(API_URL + '/billing/plans').then(function (r) {
          if (!r.ok) throw new Error('Failed to load plans (' + r.status + ')');
          return r.json();
        }),
      ]);
      COUNTRY = both[0];
      var plans = both[1].plans;
      grid.innerHTML = DISPLAY_ORDER.map(function (s) {
        return plans[s] ? cardHtml(s, plans[s]) : '';
      }).join('');
      attachHandlers();
      if (statusEl) statusEl.textContent = '';
    } catch (e) {
      if (statusEl) statusEl.textContent = '';
      if (errEl) {
        errEl.textContent = (e && e.message) || 'Failed to load pricing.';
        errEl.style.display = 'block';
      }
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
