    /* Mobile nav drawer */
    (function(){var nav=document.querySelector(".nav");var toggle=document.querySelector(".nav-toggle");if(!nav||!toggle)return;function setOpen(o){nav.setAttribute("data-open",o?"true":"false");toggle.setAttribute("aria-expanded",o?"true":"false");toggle.setAttribute("aria-label",o?"Close menu":"Open menu")}toggle.addEventListener("click",function(){setOpen(nav.getAttribute("data-open")!=="true")});nav.querySelectorAll(".nav-links a, .nav-cta a").forEach(function(a){a.addEventListener("click",function(){setOpen(false)})});window.addEventListener("resize",function(){if(window.innerWidth>768)setOpen(false)})})();
    (function(){if(typeof IntersectionObserver==="undefined")return;if(window.matchMedia&&window.matchMedia("(prefers-reduced-motion: reduce)").matches)return;var selectors=[".hero > .wrap > h1",".hero > .wrap > p",".hero > .wrap > .hero-buttons",".section .section-head",".section .contact-grid",".cta > .wrap > h2",".cta > .wrap > p",".cta > .wrap > .cta-buttons"].join(",");var els=Array.prototype.slice.call(document.querySelectorAll(selectors));if(!els.length)return;var groups=new Map();els.forEach(function(el){var p=el.parentElement;if(!groups.has(p))groups.set(p,[]);groups.get(p).push(el)});groups.forEach(function(siblings){siblings.forEach(function(el,i){el.style.setProperty("--reveal-delay",Math.min(i*90,360)+"ms")})});els.forEach(function(el){el.classList.add("reveal")});var io=new IntersectionObserver(function(entries){entries.forEach(function(entry){if(entry.isIntersecting){entry.target.classList.add("is-visible");io.unobserve(entry.target)}})},{threshold:.05,rootMargin:"0px 0px -60px 0px"});els.forEach(function(el){io.observe(el)})})();

    /* Contact form → Gmail compose (web). Opens a new tab with Gmail's
       compose UI pre-filled. We use Gmail directly instead of mailto: because
       mailto: launches the OS mail client (Mail.app on macOS, Outlook on
       Windows) which most users don't use — Gmail web works for everyone
       signed into a Google account. */
    (function () {
      var form = document.querySelector(".query-form");
      if (!form) return;
      form.addEventListener("submit", function (e) {
        e.preventDefault();
        var name = (form.elements.name.value || "").trim();
        var email = (form.elements.email.value || "").trim();
        var queryType = (form.elements["query-type"].value || "").trim();
        var message = (form.elements.message.value || "").trim();
        var subject = queryType
          ? "[Noteweave] " + queryType
          : "[Noteweave] Query from " + (name || "site visitor");
        var body =
          "Name: " + name + "\n" +
          "Email: " + email + "\n" +
          "Topic: " + (queryType || "(unspecified)") + "\n\n" +
          "Message:\n" + message + "\n";
        var href =
          "https://mail.google.com/mail/?view=cm&fs=1" +
          "&to=" + encodeURIComponent("contact@noteweave.io") +
          "&su=" + encodeURIComponent(subject) +
          "&body=" + encodeURIComponent(body);
        window.open(href, "_blank", "noopener,noreferrer");
      });
    })();
  
