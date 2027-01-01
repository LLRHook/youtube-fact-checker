/* YouTube Fact Checker — Public Video Detail */

let allVideoClaims = [];

document.addEventListener('DOMContentLoaded', () => {
  const parts = window.location.pathname.split('/');
  const videoId = parts[parts.length - 1];
  if (videoId && /^[a-zA-Z0-9_-]{11}$/.test(videoId)) {
    loadVideo(videoId);
  } else {
    document.getElementById('content').innerHTML = `<div class="empty-state">
      <p class="empty-heading">Video not found</p>
      <p class="empty-text">${videoId ? 'Invalid video ID.' : 'No video ID was provided.'}</p>
      <div class="empty-links">
        <a href="/" class="empty-link">Check a video</a>
        <a href="/videos" class="empty-link">Browse videos</a>
      </div>
    </div>`;
  }
});

async function loadVideo(videoId) {
  const container = document.getElementById('content');
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 15000);
  try {
    const resp = await fetch(`/api/videos/${videoId}`, { signal: controller.signal });
    if (!resp.ok) {
      container.innerHTML = `<div class="empty-state">
        <p class="empty-heading">Video not found</p>
        <p class="empty-text">This video hasn't been fact-checked yet, or the URL is invalid.</p>
        <div class="empty-links">
          <a href="/" class="empty-link">Check a video</a>
          <a href="/videos" class="empty-link">Browse videos</a>
        </div>
      </div>`;
      document.title = 'Not Found — YouTube Fact Checker';
      return;
    }
    const video = await resp.json();
    renderVideo(video);
    const comparison = document.getElementById('compare-current');
    if (comparison) {
      comparison.href = '/compare?video=' + encodeURIComponent(videoId);
      comparison.hidden = false;
    }
    const claimCount = (video.claims || []).length;
    document.title = `${video.title} (${claimCount} claim${claimCount !== 1 ? 's' : ''}) — YouTube Fact Checker`;
    setMeta('meta[property="og:title"]', `${video.title} — YouTube Fact Checker`);
    setMeta('meta[property="og:image"]', `https://img.youtube.com/vi/${videoId}/hqdefault.jpg`);
    if (video.summary) {
      setMeta('meta[property="og:description"]', video.summary);
      setMeta('meta[name="description"]', video.summary);
    }
  } catch (err) {
    const msg = err.name === 'AbortError'
      ? 'Request timed out. The server may be busy — please try again.'
      : 'Something went wrong. Please try again later.';
    container.innerHTML = `<div class="empty-state">
      <p class="empty-heading">Error loading video</p>
      <p class="empty-text">${msg}</p>
      <div class="empty-links">
        <button data-action="reload" class="empty-link">Retry</button>
        <a href="/videos" class="empty-link">Browse videos</a>
      </div>
    </div>`;
    document.title = 'Error — YouTube Fact Checker';
  } finally {
    clearTimeout(timeoutId);
  }
}

function renderVideo(video) {
  const container = document.getElementById('content');
  const safeId = escapeHtml(video.id);
  const sc = scoreColor(video.public_score);
  const circumference = 2 * Math.PI * 54;
  const offset = circumference - (video.public_score / 100) * circumference;

  allVideoClaims = (video.claims || []).map((c, i) => ({...c, _num: i + 1}));

  const claimsHtml = allVideoClaims.length > 0
    ? allVideoClaims.map((c, i) => buildClaimCardHtml(c, i, { seekable: true })).join('')
    : '<div class="empty-state">No claims for this video.</div>';

  const channelLink = _isRealChannel(video.channel)
    ? `<a href="/channel/${encodeURIComponent(video.channel)}">${escapeHtml(video.channel)}</a>`
    : '';

  container.innerHTML = `
    <div class="video-embed">
      <iframe id="yt-player"
        src="https://www.youtube-nocookie.com/embed/${safeId}?enablejsapi=1&rel=0"
        title="${escapeHtml(video.title)}"
        allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
        allowfullscreen></iframe>
    </div>

    <div class="video-info">
      <h1>${escapeHtml(video.title)}</h1>
      <div class="video-meta">
        ${channelLink}
        ${video.duration_seconds ? `<span>${formatTimestamp(video.duration_seconds)}</span>` : ''}
        ${video.processing_time_seconds ? `<span>Analyzed in ${video.processing_time_seconds}s</span>` : ''}
        <span title="${absoluteDate(video.created_at)}">${formatDate(video.created_at)}</span>
      </div>
    </div>

    <div class="overall-score">
      <div class="score-ring">
        <svg viewBox="0 0 120 120" role="img" aria-label="Accuracy score: ${video.public_score}%">
          <circle cx="60" cy="60" r="54" stroke="var(--border)" stroke-width="8" fill="none"/>
          <circle cx="60" cy="60" r="54" stroke="${sc}" stroke-width="8" fill="none"
                  id="score-ring-circle"
                  stroke-dasharray="${circumference}"
                  stroke-dashoffset="${circumference}"
                  stroke-linecap="round"
                  transform="rotate(-90 60 60)"/>
        </svg>
        <div class="score-text">
          <span class="score-value" id="score-value" style="color:${sc}">0</span>
          <span class="score-percent">%</span>
        </div>
      </div>
      <div class="score-label">
        <h3>Accuracy Score</h3>
        <p>${escapeHtml(video.summary)}</p>
      </div>
    </div>

    <div class="action-row">
      <button class="share-btn" aria-live="polite" data-action="share">Share this page</button>
      <a href="https://www.youtube.com/watch?v=${safeId}" target="_blank" rel="noopener noreferrer" class="share-btn share-btn--link">Open on YouTube</a>
    </div>

    <div id="breakdown-bar" class="breakdown-bar-container"></div>

    <h3 class="claims-heading">Claims (${allVideoClaims.length})</h3>
    <div class="filter-bar" role="toolbar" aria-label="Filter claims by category">
      <button class="filter-btn active" data-filter="all">All</button>
      <button class="filter-btn" data-filter="fact">Facts</button>
      <button class="filter-btn" data-filter="opinion">Opinions</button>
      <button id="toggle-all-btn" class="filter-btn filter-btn--end">Expand all</button>
    </div>
    <div id="claims-container" class="claims-list">${claimsHtml}</div>
  `;

  addCardClickListeners('claims-container');
  renderBreakdownBar(allVideoClaims);
  updateFilterCounts(allVideoClaims);
  animateCounter('score-value', 0, video.public_score, 800);

  requestAnimationFrame(() => {
    const ring = document.getElementById('score-ring-circle');
    if (ring) ring.setAttribute('stroke-dashoffset', offset);
  });
}

function filterVideoClaims(filter) {
  setActiveFilter(filter);

  const container = document.getElementById('claims-container');
  if (!container) return;

  const filtered = filter === 'all'
    ? allVideoClaims
    : filter === 'fact'
      ? allVideoClaims.filter(c => c.category === 'fact' || c.category === 'unclear')
      : allVideoClaims.filter(c => c.category === filter);

  if (filtered.length === 0) {
    container.innerHTML = '<div class="empty-state">No matching claims.</div>';
    const btn = document.getElementById('toggle-all-btn');
    if (btn) btn.textContent = 'Expand all';
    return;
  }

  container.innerHTML = filtered.map((c, i) => buildClaimCardHtml(c, i, { seekable: true })).join('');

  const btn = document.getElementById('toggle-all-btn');
  if (btn) btn.textContent = 'Expand all';
}

async function copyShareLink() {
  const btn = document.querySelector('[data-action="share"]');
  if (!btn) return;
  let ok = false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(window.location.href);
      ok = true;
    }
  } catch (_) {}
  if (!ok) {
    try {
      const ta = document.createElement('textarea');
      ta.value = window.location.href;
      ta.style.cssText = 'position:fixed;left:-9999px';
      document.body.appendChild(ta);
      ta.select();
      ok = document.execCommand('copy');
      document.body.removeChild(ta);
    } catch (_) {}
  }
  btn.textContent = ok ? 'Link copied!' : 'Copy failed';
  setTimeout(() => { btn.textContent = 'Share this page'; }, 2000);
}

document.addEventListener('click', (e) => {
  if (e.target.closest('[data-action="reload"]')) { location.reload(); return; }
  if (e.target.closest('[data-action="share"]')) { copyShareLink(); return; }
  const seekLink = e.target.closest('[data-seek]');
  if (seekLink) { e.preventDefault(); seekTo(parseInt(seekLink.dataset.seek, 10)); return; }
  const filterBtn = e.target.closest('.filter-btn[data-filter]');
  if (filterBtn) { filterVideoClaims(filterBtn.dataset.filter); return; }
  if (e.target.closest('#toggle-all-btn')) { toggleAllClaims('claims-container'); }
});

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    if (!collapseAllCards('claims-container')) {
      window.scrollTo({ top: 0, behavior: _prefersReducedMotion.matches ? 'auto' : 'smooth' });
    }
  }
});

function seekTo(seconds) {
  seconds = Math.max(0, Math.floor(seconds)) || 0;
  const iframe = document.getElementById('yt-player');
  if (iframe && iframe.contentWindow) {
    iframe.contentWindow.postMessage(JSON.stringify({
      event: 'command',
      func: 'seekTo',
      args: [seconds, true]
    }), 'https://www.youtube-nocookie.com');
    smoothScroll(iframe);
  }
}
