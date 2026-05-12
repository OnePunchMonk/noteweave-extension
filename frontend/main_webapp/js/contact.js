    /* Mobile nav drawer */
    (function(){var nav=document.querySelector(".nav");var toggle=document.querySelector(".nav-toggle");if(!nav||!toggle)return;function setOpen(o){nav.setAttribute("data-open",o?"true":"false");toggle.setAttribute("aria-expanded",o?"true":"false");toggle.setAttribute("aria-label",o?"Close menu":"Open menu")}toggle.addEventListener("click",function(){setOpen(nav.getAttribute("data-open")!=="true")});nav.querySelectorAll(".nav-links a, .nav-cta a").forEach(function(a){a.addEventListener("click",function(){setOpen(false)})});window.addEventListener("resize",function(){if(window.innerWidth>768)setOpen(false)})})();
    (function(){if(typeof IntersectionObserver==="undefined")return;if(window.matchMedia&&window.matchMedia("(prefers-reduced-motion: reduce)").matches)return;var selectors=[".hero > .wrap > h1",".hero > .wrap > p",".hero > .wrap > .hero-buttons",".section .section-head",".section .contact-grid",".cta > .wrap > h2",".cta > .wrap > p",".cta > .wrap > .cta-buttons"].join(",");var els=Array.prototype.slice.call(document.querySelectorAll(selectors));if(!els.length)return;var groups=new Map();els.forEach(function(el){var p=el.parentElement;if(!groups.has(p))groups.set(p,[]);groups.get(p).push(el)});groups.forEach(function(siblings){siblings.forEach(function(el,i){el.style.setProperty("--reveal-delay",Math.min(i*90,360)+"ms")})});els.forEach(function(el){el.classList.add("reveal")});var io=new IntersectionObserver(function(entries){entries.forEach(function(entry){if(entry.isIntersecting){entry.target.classList.add("is-visible");io.unobserve(entry.target)}})},{threshold:.05,rootMargin:"0px 0px -60px 0px"});els.forEach(function(el){io.observe(el)})})();

    /* Contact form → POST /contact on the Noteweave backend, which sends
       the message via SMTP and replies inline. On localhost we hit the local
       backend on 7432; everywhere else we hit api.noteweave.io. */
    (function () {
      var form = document.querySelector(".query-form");
      if (!form) return;

      var host = window.location.hostname;
      var isLocal = host === "localhost" || host === "127.0.0.1";
      var API_BASE = isLocal ? "http://localhost:7432" : "https://api.noteweave.io";

      var submitBtn = form.querySelector('button[type="submit"]');
      var originalLabel = submitBtn ? submitBtn.textContent : "Submit query";

      function showInline(kind, html) {
        var card = form.closest(".contact-card");
        if (!card) return;
        var box = document.createElement("div");
        box.className = "contact-result contact-result--" + kind;
        box.innerHTML = html;
        form.replaceWith(box);
      }

      form.addEventListener("submit", function (e) {
        e.preventDefault();
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = "Sending…";
        }

        var payload = {
          name: (form.elements.name.value || "").trim(),
          email: (form.elements.email.value || "").trim(),
          queryType: (form.elements["query-type"].value || "").trim(),
          message: (form.elements.message.value || "").trim(),
          website: "" /* honeypot — kept empty by humans */
        };

        fetch(API_BASE + "/contact", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        })
          .then(function (res) {
            if (res.ok) return res.json();
            return res.json().then(function (j) {
              throw new Error(j.detail || ("HTTP " + res.status));
            }).catch(function () { throw new Error("HTTP " + res.status); });
          })
          .then(function () {
            showInline(
              "ok",
              '<h3>Thanks — we got it.</h3>' +
              '<p>We&rsquo;ll follow up at <strong>' +
                payload.email.replace(/[<>&]/g, "") +
              '</strong> shortly.</p>'
            );
          })
          .catch(function (err) {
            if (submitBtn) {
              submitBtn.disabled = false;
              submitBtn.textContent = originalLabel;
            }
            var note = form.querySelector(".form-error");
            if (!note) {
              note = document.createElement("p");
              note.className = "form-note form-error";
              note.style.color = "#b42318";
              form.insertBefore(note, submitBtn);
            }
            note.textContent =
              "Could not send: " + (err.message || "network error") +
              ". Email contact@resxiv.com directly if this keeps happening.";
          });
      });
    })();
  
