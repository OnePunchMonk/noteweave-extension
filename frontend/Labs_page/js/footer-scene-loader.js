(function () {
  if (window.isPerfLite && window.isPerfLite()) return;

  var scene = document.querySelector('.humans-scene');
  if (!scene) return;

  var started = false;

  function boot() {
    if (started) return;
    started = true;
    import('./footer-scene.js');
  }

  if (!('IntersectionObserver' in window)) {
    boot();
    return;
  }

  var io = new IntersectionObserver(
    function (entries) {
      if (entries.some(function (e) { return e.isIntersecting; })) {
        io.disconnect();
        boot();
      }
    },
    { rootMargin: '240px 0px', threshold: 0.01 }
  );

  io.observe(scene);
})();
