    /* Mobile nav drawer — toggles `data-open` on the .nav element so CSS
       reveals/hides .nav-links + .nav-cta as a stacked drawer on small screens. */
    (function () {
      var nav = document.querySelector(".nav");
      var toggle = document.querySelector(".nav-toggle");
      if (!nav || !toggle) return;
      function setOpen(open) {
        nav.setAttribute("data-open", open ? "true" : "false");
        toggle.setAttribute("aria-expanded", open ? "true" : "false");
        toggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
      }
      toggle.addEventListener("click", function () {
        setOpen(nav.getAttribute("data-open") !== "true");
      });
      nav.querySelectorAll(".nav-links a, .nav-cta a").forEach(function (a) {
        a.addEventListener("click", function () { setOpen(false); });
      });
      // Auto-close drawer when window grows past mobile breakpoint.
      window.addEventListener("resize", function () {
        if (window.innerWidth > 768) setOpen(false);
      });
    })();

    /* Scroll-reveal: fade + lift content as it enters the viewport. */
    (function () {
      if (typeof IntersectionObserver === "undefined") return;
      if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

      var selectors = [
        ".hero > .wrap > .hero-badge",
        ".hero > .wrap > h1",
        ".hero > .wrap > p",
        ".hero > .wrap > .hero-buttons",
        ".backed-by .backed-by-label",
        ".backed-by .backed-by-row",
        ".section .section-head",
        ".section .stress-grid",
        ".section .research-grid",
        ".section .experiments-grid",
        ".section.noteweave .noteweave-row",
        ".section .agents-grid",
        ".cta > .wrap > h2",
        ".cta > .wrap > .cta-buttons"
      ].join(",");

      var els = Array.prototype.slice.call(document.querySelectorAll(selectors));
      if (!els.length) return;

      // Stagger siblings under the same parent for a cascading reveal.
      var groups = new Map();
      els.forEach(function (el) {
        var p = el.parentElement;
        if (!groups.has(p)) groups.set(p, []);
        groups.get(p).push(el);
      });
      groups.forEach(function (siblings) {
        siblings.forEach(function (el, i) {
          el.style.setProperty("--reveal-delay", Math.min(i * 90, 360) + "ms");
        });
      });

      els.forEach(function (el) { el.classList.add("reveal"); });

      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            entry.target.classList.add("is-visible");
            io.unobserve(entry.target);
          }
        });
      }, { threshold: 0.05, rootMargin: "0px 0px -60px 0px" });

      els.forEach(function (el) { io.observe(el); });
    })();

    /* Scroll-linked scale animation for the demo video.
       The card starts at scale 0.85 and grows to 1.0 as it scrolls into view —
       progress is tied to the card's vertical position in the viewport
       (reaches full size when the card center crosses the viewport center).
       Inspired by the hero card animation on cohere.com/north. */
    (function () {
      if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

      var heroImage = document.querySelector(".hero-image");
      if (!heroImage) return;

      var MIN_SCALE = 0.85;
      var MAX_SCALE = 1.0;
      var rafId = null;
      var lastScale = -1;

      function easeOutCubic(t) { return 1 - Math.pow(1 - t, 3); }

      function update() {
        rafId = null;
        var rect = heroImage.getBoundingClientRect();
        var vh = window.innerHeight || document.documentElement.clientHeight;

        // Progress: 0 when the card top is at the bottom of the viewport,
        // 1 when the card center has reached the viewport center.
        var startY = vh;
        var endY = vh * 0.5 - rect.height / 2;
        var progress;
        if (rect.top >= startY) {
          progress = 0;
        } else if (rect.top <= endY) {
          progress = 1;
        } else {
          progress = (startY - rect.top) / (startY - endY);
        }
        progress = Math.max(0, Math.min(1, progress));

        var scale = MIN_SCALE + (MAX_SCALE - MIN_SCALE) * easeOutCubic(progress);
        if (Math.abs(scale - lastScale) > 0.0005) {
          heroImage.style.setProperty("--hero-scale", scale.toFixed(4));
          lastScale = scale;
        }
      }

      function onScroll() {
        if (rafId === null) rafId = window.requestAnimationFrame(update);
      }

      window.addEventListener("scroll", onScroll, { passive: true });
      window.addEventListener("resize", onScroll, { passive: true });

      if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", update);
      } else {
        update();
      }
    })();

    /* Agents carousel — JS-driven active state.
       Up/Down arrows step backward/forward; clicking an item jumps to it.
       Auto-advances every 7s; the timer resets on any user interaction.
       Disabled entirely under prefers-reduced-motion. */
    (function () {
      var items = document.querySelectorAll(".agents-item");
      var slides = document.querySelectorAll(".agents-slide");
      var arrows = document.querySelectorAll(".agents-arrow");
      if (!items.length || !slides.length) return;

      var total = items.length;
      var activeIdx = 0;

      function setActive(idx) {
        activeIdx = ((idx % total) + total) % total;
        for (var i = 0; i < total; i++) {
          items[i].classList.toggle("is-active", i === activeIdx);
          if (slides[i]) slides[i].classList.toggle("is-active", i === activeIdx);
        }
      }

      var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      var timer = null;
      function startTimer() {
        if (reduced) return;
        stopTimer();
        timer = window.setInterval(function () { setActive(activeIdx + 1); }, 7000);
      }
      function stopTimer() {
        if (timer !== null) { window.clearInterval(timer); timer = null; }
      }
      function bump(delta) {
        setActive(activeIdx + delta);
        startTimer();
      }

      arrows.forEach(function (btn) {
        btn.addEventListener("click", function () {
          bump(btn.getAttribute("data-direction") === "up" ? -1 : 1);
        });
      });
      items.forEach(function (item, i) {
        item.addEventListener("click", function () {
          setActive(i);
          startTimer();
        });
      });

      setActive(0);
      startTimer();
    })();

  

    // Get Noteweave install widget — dropdown + command copy.
    // Items declare data-mode="link" (navigate to data-href, e.g. vscode:
    // protocol) or data-mode="copy" (show a shell one-liner and prep the
    // copy button). Default copy button copies whatever .get-noteweave-cmd-text
    // currently shows.
    (function () {
      var root = document.querySelector('.get-noteweave');
      if (!root) return;

      var toggle = root.querySelector('.get-noteweave-toggle');
      var menu = root.querySelector('.get-noteweave-menu');
      var cmd = root.querySelector('.get-noteweave-cmd');
      var cmdText = root.querySelector('.get-noteweave-cmd-text');
      var copyBtn = root.querySelector('.get-noteweave-cmd-copy');
      var togglePill = toggle.querySelector('.install-card-ide-pill');
      var toggleText = toggle.querySelector('.get-noteweave-toggle-text');
      var defaultCmd = root.getAttribute('data-default-cmd') || cmdText.textContent;
      var items = Array.prototype.slice.call(menu.querySelectorAll('button[role="menuitem"]'));

      function setOpen(open) {
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
        menu.hidden = !open;
      }

      function setActiveItem(btn) {
        items.forEach(function (b) { b.removeAttribute('aria-current'); });
        if (btn) btn.setAttribute('aria-current', 'true');
      }

      function setToggleFor(item) {
        var itemIcon = item.querySelector('.install-card-ide-pill img');
        var itemLabel = item.querySelector('span:last-child');
        var ide = item.getAttribute('data-ide') || '';
        // Replace the pill's contents wholesale rather than mutating the
        // child <img>'s src attribute. setAttribute('src', ...) sporadically
        // failed to repaint in some browsers when the new src had already
        // been fetched (cached) — swapping the node forces a re-render and
        // also keeps alt text aligned with the new IDE.
        if (togglePill && itemIcon) {
          var src = itemIcon.getAttribute('src');
          togglePill.innerHTML = '';
          var img = document.createElement('img');
          img.setAttribute('src', src);
          img.setAttribute('alt', itemLabel ? (itemLabel.textContent || '') : '');
          togglePill.appendChild(img);
        }
        if (ide) toggle.setAttribute('data-active-ide', ide);
        if (toggleText && itemLabel) toggleText.textContent = itemLabel.textContent || '';
      }

      function setCommandFor(item) {
        var display = item.getAttribute('data-cmd-display') || item.getAttribute('data-href') || defaultCmd;
        cmdText.textContent = display;
        var mode = item.getAttribute('data-mode') || 'copy';
        cmd.setAttribute('data-mode', mode);
      }

      function copyText(text) {
        var done = function () {
          copyBtn.classList.add('is-copied');
          setTimeout(function () { copyBtn.classList.remove('is-copied'); }, 1500);
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(done, fallback);
        } else {
          fallback();
        }
        function fallback() {
          try {
            var ta = document.createElement('textarea');
            ta.value = text;
            ta.style.position = 'fixed';
            ta.style.opacity = '0';
            document.body.appendChild(ta);
            ta.select();
            document.execCommand('copy');
            document.body.removeChild(ta);
            done();
          } catch (_e) { /* swallow */ }
        }
      }

      toggle.addEventListener('click', function (e) {
        e.stopPropagation();
        var open = toggle.getAttribute('aria-expanded') === 'true';
        setOpen(!open);
      });

      items.forEach(function (item) {
        item.addEventListener('click', function (e) {
          e.preventDefault();
          var mode = item.getAttribute('data-mode') || 'copy';
          var href = item.getAttribute('data-href');
          setActiveItem(item);
          setToggleFor(item);
          setCommandFor(item);
          setOpen(false);

          if (mode === 'link' && href) {
            window.location.href = href;
          }
        });
      });

      document.addEventListener('click', function (e) {
        if (!root.contains(e.target)) setOpen(false);
      });
      document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && toggle.getAttribute('aria-expanded') === 'true') {
          setOpen(false);
          toggle.focus();
        }
      });

      copyBtn.addEventListener('click', function () {
        var text = cmdText.textContent || '';
        if (!text) return;
        copyText(text);
      });

      if (items[0]) {
        setActiveItem(items[0]);
        setToggleFor(items[0]);
        setCommandFor(items[0]);
      }
    })();

