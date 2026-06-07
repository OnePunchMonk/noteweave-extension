(function () {
  var reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var cta = document.getElementById('book-call-cta');
  var ctaBase = cta ? cta.getAttribute('href') : null;

  function pointToCta(service) {
    if (!cta || !ctaBase) return;
    if (service) {
      var notes = encodeURIComponent('Interested in: ' + service);
      cta.setAttribute('href', ctaBase + '?notes=' + notes);
    }
    var rect = cta.getBoundingClientRect();
    var target = window.scrollY + rect.top - (window.innerHeight - rect.height) / 2;
    window.scrollTo({ top: target, behavior: 'smooth' });
  }

  document.querySelectorAll('.service-card').forEach(function (card) {
    var num = card.querySelector('.service-card__num');

    if (!reduceMotion && num) {
      card.addEventListener('mousemove', function (e) {
        var rect = card.getBoundingClientRect();
        var x = (e.clientX - rect.left) / rect.width;
        var y = (e.clientY - rect.top) / rect.height;
        num.style.setProperty('--lx', (x * 100).toFixed(1) + '%');
        num.style.setProperty('--ly', (y * 100).toFixed(1) + '%');
      });
      card.addEventListener('mouseleave', function () {
        num.style.removeProperty('--lx');
        num.style.removeProperty('--ly');
      });
    }

    card.addEventListener('click', function () {
      pointToCta(card.dataset.service);
    });
    card.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        pointToCta(card.dataset.service);
      }
    });
  });

  // CTA highlight: glows when scrolled into view; clears once the user
  // hovers and moves the cursor away; returns on the next scroll-in.
  if (cta && 'IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          cta.classList.add('is-highlight');
        } else {
          cta.classList.remove('is-highlight');
        }
      });
    }, { threshold: 0.6 });
    io.observe(cta);

    cta.addEventListener('mouseleave', function () {
      cta.classList.remove('is-highlight');
    });
  }
})();
