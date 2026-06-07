(function () {
  var root = document.documentElement;
  var hero = document.querySelector('.hero');
  if (!hero) return;

  var ticking = false;

  function update() {
    var heroH = hero.offsetHeight;
    var start = heroH * 0.2;
    var end = heroH * 1.8;
    var t = (window.scrollY - start) / (end - start);
    t = Math.min(0.85, Math.max(0, t));
    root.style.setProperty('--glass', t.toFixed(3));
    ticking = false;
  }

  function onScroll() {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(update);
  }

  update();
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll);
})();
