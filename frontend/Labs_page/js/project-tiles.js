(function () {
  var root = document.getElementById('project-grid');
  if (!root || !window.PROJECTS || !window.PROJECT_ORDER) return;

  var READ_MORE_THRESHOLD = 100;

  function escapeHtml(text) {
    return text
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function truncateSummary(text, max) {
    if (text.length <= max) return text;
    var cut = text.slice(0, max);
    var lastSpace = cut.lastIndexOf(' ');
    if (lastSpace > max * 0.6) cut = cut.slice(0, lastSpace);
    return cut.trimEnd() + '\u2026';
  }

  function summaryBlock(text) {
    var safe = escapeHtml(text);
    if (text.length <= READ_MORE_THRESHOLD) {
      return '<p class="body project-card__summary">' + safe + '</p>';
    }
    var preview = escapeHtml(truncateSummary(text, READ_MORE_THRESHOLD));
    return (
      '<div class="project-card__summary-wrap">' +
        '<p class="body project-card__summary project-card__summary--preview">' + preview + '</p>' +
        '<p class="body project-card__summary project-card__summary--full" hidden>' + safe + '</p>' +
        '<button type="button" class="project-card__read-more" aria-expanded="false">Read more</button>' +
      '</div>'
    );
  }

  function stackChip(item) {
    var src = item.icon || (item.id ? 'assets/stack/' + item.id + '.svg' : '');
    var icon = src
      ? '<img class="stack-chip__icon" src="' + src + '" alt="" width="18" height="18" loading="lazy">'
      : '';
    return (
      '<span class="stack-chip' + (src ? '' : ' stack-chip--text') + '">' +
        icon +
        '<span class="stack-chip__label">' + item.label + '</span>' +
      '</span>'
    );
  }

  root.innerHTML = window.PROJECT_ORDER.map(function (id) {
    var p = window.PROJECTS[id];
    if (!p) return '';

    var stacks = (p.stackItems || []).map(stackChip).join('');

    var video = '<video data-src="' + p.video + '" preload="none" loop muted playsinline></video>';
    var media = p.link
      ? '<a class="project-card__media-link" href="' + p.link + '" target="_blank" rel="noopener">' + video + '</a>'
      : video;
    var title = p.link
      ? '<h3 class="project-card__title"><a href="' + p.link + '" target="_blank" rel="noopener">' + p.title + '</a></h3>'
      : '<h3 class="project-card__title">' + p.title + '</h3>';

    return (
      '<article class="project-card">' +
        '<div class="project-card__media">' +
          media +
        '</div>' +
        '<div class="project-card__body">' +
          '<span class="project-card__tag">' + p.category + '</span>' +
          title +
          summaryBlock(p.summary) +
          '<div class="project-card__stack">' + stacks + '</div>' +
        '</div>' +
      '</article>'
    );
  }).join('');

  function projectsPanelActive() {
    var panel = document.getElementById('panel-projects');
    return panel && !panel.hidden;
  }

  function pauseAllVideos() {
    root.querySelectorAll('video').forEach(function (video) {
      video.pause();
    });
  }

  function syncVideo(video) {
    if (!projectsPanelActive()) {
      video.pause();
      return;
    }

    if (!video.dataset.src) return;

    if (!video.getAttribute('src')) {
      video.setAttribute('src', video.dataset.src);
    }

    if (video.paused) {
      video.play().catch(function () {});
    }
  }

  var videos = root.querySelectorAll('video');
  if ('IntersectionObserver' in window) {
    var videoIo = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            syncVideo(entry.target);
          } else {
            entry.target.pause();
          }
        });
      },
      { threshold: 0.35, rootMargin: '80px 0px' }
    );
    videos.forEach(function (video) { videoIo.observe(video); });
  }

  function refreshVisibleVideos() {
    if (!projectsPanelActive()) return;
    videos.forEach(function (video) {
      var rect = video.getBoundingClientRect();
      var visible = rect.top < window.innerHeight && rect.bottom > 0;
      if (visible) syncVideo(video);
    });
  }

  var projectsPanel = document.getElementById('panel-projects');
  if (projectsPanel && 'MutationObserver' in window) {
    var panelObserver = new MutationObserver(function () {
      if (projectsPanelActive()) refreshVisibleVideos();
      else pauseAllVideos();
    });
    panelObserver.observe(projectsPanel, { attributes: true, attributeFilter: ['hidden'] });
  }

  if (projectsPanelActive()) {
    requestAnimationFrame(refreshVisibleVideos);
  }

  root.addEventListener('click', function (event) {
    var btn = event.target.closest('.project-card__read-more');
    if (!btn) return;

    var wrap = btn.closest('.project-card__summary-wrap');
    if (!wrap) return;

    var preview = wrap.querySelector('.project-card__summary--preview');
    var full = wrap.querySelector('.project-card__summary--full');
    var expanded = btn.getAttribute('aria-expanded') === 'true';

    if (expanded) {
      preview.hidden = false;
      full.hidden = true;
      btn.textContent = 'Read more';
      btn.setAttribute('aria-expanded', 'false');
    } else {
      preview.hidden = true;
      full.hidden = false;
      btn.textContent = 'Read less';
      btn.setAttribute('aria-expanded', 'true');
    }
  });
})();
