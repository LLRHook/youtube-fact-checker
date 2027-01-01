/* YouTube Fact Checker — Public Video Listing */

let allVideos = [];
let totalVideos = 0;
let currentPage = 1;
let totalPages = 1;
const pageLimit = 50;
let searchTimer = null;
let _fetchController = null;

const pickLimit = 20;
let picked = readSelection();

function readSelection() {
  const params = new URLSearchParams(location.search);
  return new Set(params.getAll('pick').filter(id => /^[a-zA-Z0-9_-]{11}$/.test(id)).slice(0,pickLimit));
}

function listingUrl(page) {
  const url = new URL(location.pathname,location.origin);
  if (page>1) url.searchParams.set('page',page);
  for(const id of picked) url.searchParams.append('pick',id);
  return url.pathname + url.search;
}

function updateComparison(writeUrl = false) {
  const link = document.getElementById('compare-open');
  const label = document.getElementById('picked-count');
  label.textContent = picked.size + ' of ' + pickLimit + ' selected';
  link.hidden = !picked.size;
  document.getElementById('clear-picks').hidden = !picked.size;
  const params = new URLSearchParams([...picked].map(id=>['video',id]));
  link.href = '/compare?' + params;
  for(const box of document.querySelectorAll('input[data-pick]')){
    box.checked = picked.has(box.dataset.pick);
    box.disabled = !box.checked && picked.size >= pickLimit;
  }
  if(writeUrl) history.replaceState({page:currentPage},'',listingUrl(currentPage));
}

function debouncedApplyFilters() {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(applyFilters, 200);
}

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('search-input').addEventListener('input', () => { debouncedApplyFilters(); toggleClearBtn(); });
  document.getElementById('sort-select').addEventListener('change', applyFilters);
  document.getElementById('video-grid').addEventListener('change', e => {
    const box=e.target.closest('input[data-pick]');
    if (!box) return;
    if(box.checked && picked.size<pickLimit) picked.add(box.dataset.pick);
    if(!box.checked) picked.delete(box.dataset.pick);
    updateComparison(true);
  });
  document.getElementById('clear-picks').addEventListener('click', () => {
    picked.clear();
    updateComparison(true);
    document.getElementById('search-input').focus();
  });
  updateComparison();
  const params = new URLSearchParams(window.location.search);
  const initialPage = Math.max(1, parseInt(params.get('page'), 10) || 1);
  loadVideos(initialPage);
});

window.addEventListener('popstate', (e) => {
  picked = readSelection();
  updateComparison();
  const page = Number(new URLSearchParams(location.search).get("page")) || 1;
  const skel = document.getElementById('videos-skeleton');
  if (skel) skel.style.display = '';
  document.getElementById('video-grid').innerHTML = '';
  const searchInput = document.getElementById('search-input');
  if (searchInput) { searchInput.value = ''; toggleClearBtn(); }
  loadVideos(page);
});

async function loadVideos(page) {
  if (_fetchController) _fetchController.abort();
  _fetchController = new AbortController();
  const myController = _fetchController;
  let timedOut = false;
  const timeoutId = setTimeout(() => { timedOut = true; myController.abort(); }, 15000);
  try {
    const resp = await fetch(`/api/videos?page=${page}&limit=${pageLimit}`, { signal: myController.signal });
    if (!resp.ok) throw new Error('Failed to load videos');
    const data = await resp.json();
    if (_fetchController !== myController) return;
    allVideos = data.items;
    totalVideos = data.total;
    currentPage = data.page;
    totalPages = data.pages;
    // Sync URL if backend clamped the page number
    const expectedUrl = listingUrl(currentPage);
    if (page !== currentPage) {
      history.replaceState({ page: currentPage }, '', expectedUrl);
    }
    document.title = `${totalVideos} Videos — YouTube Fact Checker`;
    applyFilters();
    renderPagination();
  } catch (err) {
    if (err.name === 'AbortError' && !timedOut) return;
    const msg = timedOut
      ? 'Request timed out. The server may be busy — please try again.'
      : 'Error loading videos.';
    document.getElementById('empty').textContent = msg;
    document.getElementById('empty').style.display = 'block';
    const pag = document.getElementById('pagination');
    if (pag) pag.innerHTML = '';
  } finally {
    clearTimeout(timeoutId);
    if (_fetchController === myController) {
      const skel = document.getElementById('videos-skeleton');
      if (skel) skel.style.display = 'none';
    }
  }
}

function applyFilters() {
  const query = document.getElementById('search-input').value.toLowerCase().trim();
  const sort = document.getElementById('sort-select').value;

  let filtered = allVideos;

  if (query) {
    filtered = filtered.filter(v =>
      (v.title || '').toLowerCase().includes(query) ||
      (v.channel || '').toLowerCase().includes(query)
    );
  }

  filtered = [...filtered].sort((a, b) => {
    switch (sort) {
      case 'date-desc': return (b.created_at || '').localeCompare(a.created_at || '');
      case 'date-asc': return (a.created_at || '').localeCompare(b.created_at || '');
      case 'score-desc': return b.public_score - a.public_score;
      case 'score-asc': return a.public_score - b.public_score;
      case 'claims-desc': return b.claim_count - a.claim_count;
      default: return 0;
    }
  });

  const countEl = document.getElementById('results-count');
  if (query) {
    countEl.textContent = `Showing ${filtered.length} of ${allVideos.length} on this page`;
  } else {
    countEl.textContent = `${totalVideos} video${totalVideos !== 1 ? 's' : ''} checked`;
  }

  renderGrid(filtered);
}

function renderGrid(videos) {
  const grid = document.getElementById('video-grid');
  const empty = document.getElementById('empty');

  if (videos.length === 0) {
    grid.innerHTML = '';
    if (allVideos.length === 0 && totalVideos === 0) {
      empty.style.display = 'block';
    } else {
      empty.style.display = 'none';
      grid.innerHTML = '<div class="no-results"><p>No matching videos found.</p><button class="clear-search-btn" data-action="clear-search">Clear search</button></div>';
    }
    return;
  }
  empty.style.display = 'none';

  const query = document.getElementById('search-input').value.toLowerCase().trim();
  grid.innerHTML = videos.map(v => `<div class="pickable">
    ${buildVideoCardHtml(v, {query,showChannel:true})}
    <label class="pick-video">
      <input type="checkbox" data-pick="${escapeHtml(v.id)}" aria-label="Compare ${escapeHtml(v.title||v.id)}">
      Include in comparison
    </label>
  </div>`).join('');
  updateComparison();
  addThumbErrorHandlers(grid);
}

function renderPagination() {
  const container = document.getElementById('pagination');
  if (!container) return;

  if (totalPages <= 1) {
    container.innerHTML = '';
    return;
  }

  let html = '';
  html += `<button class="page-btn" ${currentPage <= 1 ? 'disabled' : ''} data-page="${currentPage - 1}" aria-label="Previous page">&laquo; Previous</button>`;

  const maxButtons = 5;
  let startPage = Math.max(1, currentPage - Math.floor(maxButtons / 2));
  let endPage = Math.min(totalPages, startPage + maxButtons - 1);
  if (endPage - startPage < maxButtons - 1) {
    startPage = Math.max(1, endPage - maxButtons + 1);
  }

  if (startPage > 1) {
    html += `<button class="page-btn" data-page="1">1</button>`;
    if (startPage > 2) html += `<span class="page-ellipsis">&hellip;</span>`;
  }

  for (let i = startPage; i <= endPage; i++) {
    html += `<button class="page-btn ${i === currentPage ? 'active' : ''}" data-page="${i}" aria-label="Page ${i}"${i === currentPage ? ' aria-current="page"' : ''}>${i}</button>`;
  }

  if (endPage < totalPages) {
    if (endPage < totalPages - 1) html += `<span class="page-ellipsis">&hellip;</span>`;
    html += `<button class="page-btn" data-page="${totalPages}">${totalPages}</button>`;
  }

  html += `<button class="page-btn" ${currentPage >= totalPages ? 'disabled' : ''} data-page="${currentPage + 1}" aria-label="Next page">Next &raquo;</button>`;

  container.innerHTML = html;
}

function goToPage(page) {
  if (!page || page < 1 || page > totalPages || page === currentPage) return;
  window.scrollTo({ top: 0, behavior: _prefersReducedMotion.matches ? 'auto' : 'smooth' });
  const skel = document.getElementById('videos-skeleton');
  if (skel) skel.style.display = '';
  document.getElementById('video-grid').innerHTML = '';
  const searchInput = document.getElementById('search-input');
  if (searchInput && searchInput.value) {
    searchInput.value = '';
    toggleClearBtn();
  }
  const url = listingUrl(page);
  history.pushState({ page }, '', url);
  loadVideos(page);
}


function toggleClearBtn() {
  const btn = document.getElementById('search-clear');
  if (btn) btn.style.display = document.getElementById('search-input').value ? 'block' : 'none';
}

document.addEventListener('click', (e) => {
  if (e.target.closest('[data-action="clear-search"]')) {
    document.getElementById('search-input').value = '';
    applyFilters();
    toggleClearBtn();
    return;
  }
  const pageBtn = e.target.closest('.page-btn[data-page]');
  if (pageBtn && !pageBtn.disabled) {
    goToPage(parseInt(pageBtn.dataset.page, 10));
  }
});

document.addEventListener('keydown', (e) => {
  if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey) {
    const active = document.activeElement;
    if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.tagName === 'SELECT')) return;
    e.preventDefault();
    document.getElementById('search-input').focus();
  }
  if (e.key === 'Escape') {
    const input = document.getElementById('search-input');
    if (input.value) {
      input.value = '';
      applyFilters();
      toggleClearBtn();
      input.focus();
    } else {
      input.blur();
    }
  }
});
