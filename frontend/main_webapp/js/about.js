    /* Mobile nav drawer — toggles `data-open` on the .nav element. */
    (function () {
      var nav = document.querySelector(".nav");
      var toggle = document.querySelector(".nav-toggle");
      if (!nav || !toggle) return;
      function setOpen(open) {
        nav.setAttribute("data-open", open ? "true" : "false");
        toggle.setAttribute("aria-expanded", open ? "true" : "false");
        toggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
      }
      toggle.addEventListener("click", function () { setOpen(nav.getAttribute("data-open") !== "true"); });
      nav.querySelectorAll(".nav-links a, .nav-cta a").forEach(function (a) {
        a.addEventListener("click", function () { setOpen(false); });
      });
      window.addEventListener("resize", function () { if (window.innerWidth > 768) setOpen(false); });
    })();

    (function () {
      if (typeof IntersectionObserver === "undefined") return;
      if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      var selectors = [
        ".hero > .wrap > h1",
        ".hero > .wrap > p",
        ".hero > .wrap > .hero-buttons",
        ".section .section-head",
        ".section .section-copy",
        ".section .team-grid",
        ".cta > .wrap > h2",
        ".cta > .wrap > p",
        ".cta > .wrap > .cta-buttons"
      ].join(",");
      var els = Array.prototype.slice.call(document.querySelectorAll(selectors));
      if (!els.length) return;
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
  
