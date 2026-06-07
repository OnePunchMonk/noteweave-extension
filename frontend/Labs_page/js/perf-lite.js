window.isPerfLite = function () {
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return true;
  if (window.matchMedia('(max-width: 768px)').matches) return true;

  var conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
  if (conn && (conn.saveData || conn.effectiveType === 'slow-2g' || conn.effectiveType === '2g')) {
    return true;
  }

  if (navigator.hardwareConcurrency && navigator.hardwareConcurrency <= 4) return true;

  return false;
};
