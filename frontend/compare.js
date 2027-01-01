/* This module runs unchanged in the app and in exported offline reports. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const snapshot = $('snapshot').textContent.trim();
  const offline = snapshot.startsWith('{');
  const requested = new URLSearchParams(location.search).getAll('video');
  const pageSize = 10;
  const state = { data:null, videos:new Map(), groups:[], shown:[], page:0, selected:null, pinned:null };
  const flags = {
    missing_text:'Missing wording', unclear:'Unclear', incomplete_assessment:'Incomplete assessment',
    low_confidence:'Low confidence', missing_source_links:'No source links',
  };
  const size = (n, singular, plural=singular+'s') => n + ' ' + (n===1 ? singular : plural);
  const percent = x => Number.isFinite(x) ? Math.round(x)+'%' : 'Unknown';
  const original = item => item.text?.trim() ? item.text : 'Wording unavailable';
  const title = v => v.title || v.video_id;
  const date = stamp => stamp ? stamp.slice(0,10) : 'Date unavailable';
  const byDate = (a,b) => (a.claim_created_at || '\uffff').localeCompare(b.claim_created_at || '\uffff');
  const clean = s => s.toLowerCase().replace(/\s+/g,' ').trim();

  function node(tag, text, style='') {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    el.className = style;
    return el;
  }

  function changeTheme(value) {
    document.documentElement.dataset.theme = value;
    $('theme').textContent = value==='dark' ? 'Light theme' : 'Dark theme';
  }

  let theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  try {
    if (!offline) theme = localStorage.getItem('theme') || theme;
  } catch { /* session-only view */ }
  changeTheme(theme);
  $('theme').addEventListener('click', () => {
    const next = document.documentElement.dataset.theme==='dark' ? 'light' : 'dark';
    changeTheme(next);
    try { if (!offline) localStorage.setItem('theme',next); } catch { /* optional */ }
  });

  function internalLink(v) {
    if (offline) return node('span', title(v));
    const a = node('a', title(v));
    a.href = '/video/' + encodeURIComponent(v.video_id);
    return a;
  }

  function moment(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return 'Time unavailable';
    const total = Math.floor(seconds);
    return Math.floor(total/60) + ':' + String(total%60).padStart(2, '0');
  }

  function notice(message, edit=false) {
    $('notice').hidden = !message;
    $('notice').textContent = message;
    if (edit && !offline) {
      const a = node('a','Choose videos');
      a.href = '/videos';
      $('notice').append(a);
    }
  }

  function prepare(data) {
    state.data = data;
    state.videos = new Map(data.videos.map(v=>[v.video_id,v]));
    const counts = new Map();
    let total = 0;
    // A URL repeated inside one occurrence still represents one citation.
    for (const group of data.groups) {
      for (const item of group.occurrences) {
        total++;
        for (const url of new Set(item.sources.map(s=>s.url))) {
          counts.set(url,(counts.get(url)||0)+1);
        }
      }
    }
    state.shared = new Set([...counts].filter(([,uses])=>uses>1).map(([url])=>url));
    state.groups = data.groups.map(g=>{
      const items = [...g.occurrences].sort(byDate);
      const index = items.map(item=>{
        const v = state.videos.get(item.video_id);
        return [item.text,v.title,v.channel,item.video_id,...item.sources.flatMap(s=>[s.title,s.url])].join(' ');
      }).join(' ');
      return {
        items, label:original(items[0]), count:g.video_count, search:clean(index),
        many:g.video_count>1,
        review:items.some(i=>i.flags.length || i.omitted_links),
        unlinked:items.some(i=>!i.sources.length),
        shared:items.some(i=>i.sources.some(s=>state.shared.has(s.url))),
      };
    });
    $('coverage').textContent = [
      size(data.videos.length,'video'), size(total,'claim'),
      size(counts.size,'distinct link'), size(state.shared.size,'reused link'),
    ].join('  ·  ');
    $('videos').replaceChildren(...data.videos.map(v=>{
      const li = node('li');
      li.append(internalLink(v), node('small',' — '+[v.channel,date(v.video_created_at),size(v.claim_count,'claim')].filter(Boolean).join(' · ')));
      return li;
    }));
    $('reader').hidden = false;
    $('save').hidden = false;
    const missing = [...new Set(requested)].filter(id=>!state.videos.has(id));
    if (offline) notice('');
    else if (missing.length) notice(size(missing.length,'video is','videos are')+' unavailable or unfinished. Showing saved results only.',true);
    else notice('');
    if (!data.groups.length) $('set').open = true;
    filter(true);
  }

  function filter(reset=false) {
    const q = clean($('find').value);
    const key = $('filter').value;
    state.shown = state.groups.filter(g=>(key==='all' || g[key]) && g.search.includes(q));
    $('clear').hidden = !q && key==='all';
    if (reset || !state.shown.includes(state.selected)) state.selected = state.shown[0] || null;
    state.page = Math.max(0,Math.floor(state.shown.indexOf(state.selected)/pageSize));
    list();
    detail();
  }

  function list() {
    const start = state.page*pageSize;
    const pages = Math.ceil(state.shown.length/pageSize);
    $('count').textContent = state.shown.length + ' of ' + state.groups.length;
    $('paging').hidden = pages<=1;
    $('page').textContent = (state.page+1) + ' / ' + pages;
    $('prev').disabled = !state.page;
    $('next').disabled = state.page+1 >= pages;
    $('choices').replaceChildren(...state.shown.slice(start,start+pageSize).map(g=>{
      const li = node('li');
      const button = node('button',undefined,'choice');
      button.type = 'button';
      button.setAttribute('aria-current',String(state.selected===g));
      const meta = [size(g.count,'video')];
      if (g.shared) meta.push('Reused link');
      if (g.review) meta.push('Needs review');
      if (g===state.pinned) meta.push('Pinned');
      button.append(node('span',g.label,'title'),node('span',meta.join(' · '),'meta'));
      button.addEventListener('click',()=>{
        for (const candidate of $('choices').querySelectorAll('button')) {
          candidate.setAttribute('aria-current',String(candidate===button));
        }
        state.selected = g;
        detail();
        focusPane('evidence');
      });
      li.append(button);
      return li;
    }));
    $('choices').scrollTop=0;
  }

  function focusPane(id) {
    $(id).focus({preventScroll:true});
    const rect = $(id).getBoundingClientRect();
    if (rect.top<0 || rect.top>window.innerHeight/2) $(id).scrollIntoView({block:'start'});
  }

  function turn(change) {
    state.page += change;
    state.selected = state.shown[state.page*pageSize];
    list();
    detail();
    focusPane('list-title');
  }

  // A bounded word alignment shows edits without inferring semantic similarity.
  // Preserve exact case, punctuation and spacing in both original texts.
  function align(a,b) {
    const tokenize = s=>s.match(/[\p{L}\p{N}\p{M}]+|[^\s]/gu)||[];
    const left=tokenize(a), right=tokenize(b);
    const m=left.length, n=right.length;
    if (m>200 || n>200) return null;
    const lcs = Array.from({length:m+1},()=>new Uint16Array(n+1));
    for(let i=m-1;i>=0;i--){
      for(let j=n-1;j>=0;j--){
        lcs[i][j] = left[i]===right[j] ? 1+lcs[i+1][j+1] : Math.max(lcs[i+1][j],lcs[i][j+1]);
      }
    }
    const same=[new Set(),new Set()];
    let i=0,j=0;
    while(i<m && j<n) {
      if (left[i]===right[j]) {
        same[0].add(i++); same[1].add(j++);
      } else if (lcs[i+1][j]>=lcs[i][j+1]) i++;
      else j++;
    }
    return same;
  }

  function pair(pinned,selected) {
    const wrap = node('div',undefined,'pair');
    const same = align(pinned.label,selected.label);
    [pinned,selected].forEach((g,side)=>{
      const pane = node('div');
      const quote = node('blockquote');
      let pos=0;
      for (const word of g.label.match(/[\p{L}\p{N}\p{M}]+|\s+|[^\s]/gu)||[]) {
        if (/\s/.test(word) || !same || same[side].has(pos++)) quote.append(word);
        else quote.append(node('mark',word));
      }
      const first=g.items[0];
      const video=state.videos.get(first.video_id);
      const caption = node('p');
      caption.append(internalLink(video),' · '+date(first.claim_created_at)+' · '+moment(first.timestamp_seconds));
      pane.append(node('div',side?'Selected':'Pinned','label'),quote,caption);
      wrap.append(pane);
    });
    const note = same
      ? 'Underlined words differ in the first saved occurrences. Compare the sources before drawing conclusions.'
      : 'These passages are too long for highlighting. Both originals are shown.';
    return [wrap,node('p',note,'explain')];
  }

  function sourcesFor(item) {
    const section = node('div',undefined,'row');
    // Retain each source as recorded, including repeated URLs and differing titles.
    section.append(node('strong',size(item.sources.length,'source link')));
    const links = node('ul',undefined,'sources');
    let rendered = 0;
    const more = node('button','Show more links','more-records');
    more.type='button';
    function extend() {
      const next = item.sources.slice(rendered,rendered+5);
      for (const source of next) {
        const li = node('li');
        let url;
        try { url = new URL(source.url); } catch { url = null; }
        if (url && ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) {
          const link = node('a',source.title || url.hostname);
          link.href = url.href;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.title = source.url;
          link.setAttribute('aria-label',(source.title||url.hostname)+' · '+url.hostname+' (opens in a new tab)');
          li.append(link,node('small',url.hostname));
          if(state.shared.has(source.url)) li.append(node('span','Reused link','tag warn'));
        } else {
          li.append(node('small','Link unavailable'));
        }
        links.append(li);
      }
      rendered+=next.length;
      more.hidden=rendered>=item.sources.length;
    }
    more.addEventListener('click',extend);
    extend();
    section.append(links,more);
    if (item.omitted_links) section.append(node('p',size(item.omitted_links,'unusable link')+' omitted.'));
    return section;
  }

  function record(item, group) {
    const v = state.videos.get(item.video_id);
    const article = node('article',undefined,'record');
    const meta = node('div',undefined,'byline');
    meta.append(node('span','Saved '+date(item.claim_created_at)),node('span',moment(item.timestamp_seconds),'mono'));
    const h = node('h3');
    h.append(internalLink(v));
    article.append(meta,h,node('small',v.channel || 'Unknown channel'));
    if (item.text && item.text!==group.label) article.append(node('blockquote',item.text,'raw'));
    const fields = node('dl');
    for(const [k,val] of [['Type',item.category||'Unknown'],['Score',percent(item.truth_percentage)],
      ['Confidence',Number.isFinite(item.confidence) ? percent(item.confidence*100) : 'Unknown']]) {
      const cell=node('div');
      cell.append(node('dt',k),node('dd',val));
      fields.append(cell);
    }
    article.append(fields);
    if (item.flags.length) {
      const warnings=node('div',undefined,'tags');
      for(const f of item.flags) warnings.append(node('span',flags[f]||f,'tag warn'));
      article.append(warnings);
    }
    article.append(sourcesFor(item));
    return article;
  }

  function detail() {
    const g = state.selected;
    $('detail').replaceChildren();
    $('pin-bar').hidden=!state.pinned;
    $('pin-description').textContent = state.pinned ? 'Pinned · ' + state.pinned.label : '';
    if (!g) {
      $('detail-title').textContent = 'Evidence';
      $('detail').append(node('p',state.groups.length
        ? 'No groups match. Clear the filters or try another phrase.'
        : 'No claims were saved for these videos.'));
      return;
    }
    const paired = state.pinned && state.pinned!==g;
    $('detail-title').textContent = paired ? 'Wording comparison' : 'Saved wording';
    if (paired) $('detail').append(...pair(state.pinned,g));
    const intro=node('article',undefined,'statement');
    const tags=node('div',undefined,'tags');
    tags.append(node('span',size(g.items.length,'occurrence'),'tag'),node('span',size(g.count,'video'),'tag'));
    if(g.shared) tags.append(node('span','Reused link','tag warn'));
    if(g.review) tags.append(node('span','Needs review','tag warn'));
    intro.append(tags);
    if(!paired) intro.append(node('blockquote',g.label));
    const line=node('div',undefined,'line');
    if (state.pinned===g) {
      line.append(node('p','Now choose a different claim group to compare its wording.'));
    } else {
      const pin=node('button',paired?'Pin selected':'Pin wording');
      pin.type='button';
      pin.disabled = !g.items[0].text?.trim() || state.groups.length<2;
      pin.addEventListener('click',()=>{
        state.pinned=g;
        list();detail();
        focusPane('list-title');
      });
      line.append(node('p',paired?'The source records below belong to the selected group.':
        'Pin this wording to compare it with another group.'),pin);
    }
    intro.append(line);
    $('detail').append(intro);
    const records=node('div',undefined,'records');
    const more=node('button','Show more occurrences','more-records');
    more.type='button';
    let shown=0;
    function extend(){
      for(const item of g.items.slice(shown,shown+6)){
        records.append(record(item,g));
        shown++;
      }
      more.hidden = shown>=g.items.length;
    }
    more.addEventListener('click',extend);
    extend();
    $('detail').append(records,more);
  }

  $('prev').addEventListener('click',()=>turn(-1));
  $('next').addEventListener('click',()=>turn(1));
  $('back').addEventListener('click',()=>focusPane('list-title'));
  $('find').addEventListener('input',()=>filter());
  $('filter').addEventListener('change',()=>filter());
  $('clear').addEventListener('click',()=>{
    $('find').value='';$('filter').value='all';filter(true);$('find').focus();
  });
  $('release').addEventListener('click',()=>{
    state.pinned=null;list();detail();focusPane('evidence');
  });
  $('save').addEventListener('click',()=>{
    if(!state.data) return;
    const a=node('a');
    a.download='saved-claims.json';
    a.href=URL.createObjectURL(new Blob([JSON.stringify(state.data,null,2)+'\n'],{type:'application/json'}));
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(()=>URL.revokeObjectURL(a.href),2000);
  });

  async function start() {
    if(offline) {
      $('mode').textContent='Offline copy · Saved assessments';
      prepare(JSON.parse(snapshot));
      return;
    }
    $('edit').hidden=false;
    const ids = requested.filter(id=>/^[a-zA-Z0-9_-]{11}$/.test(id));
    const selection = new URLSearchParams(ids.slice(0,20).map(id=>['pick',id]));
    if(selection.size) $('edit').href='/videos?'+selection;
    if(!requested.length) return notice('Select one to twenty videos to compare.',true);
    if(ids.length!==requested.length || ids.length>20) return notice('Choose up to twenty valid video IDs.',true);
    notice('Opening the selected archive…');
    const stop = new AbortController();
    const timer=setTimeout(()=>stop.abort(),18000);
    try {
      const query=new URLSearchParams(ids.map(id=>['video',id]));
      const r=await fetch('/api/compare?'+query,{signal:stop.signal});
      if (r.status===422) return notice('This set is too large to show in full. Select fewer videos.',true);
      if (!r.ok) throw new Error('Comparison failed');
      prepare(await r.json());
    } finally {
      clearTimeout(timer);
    }
  }
  start().catch(()=>{
    notice(offline?'Could not read this saved copy. Export it again.':'Saved results could not be loaded. Try reloading the page.',!offline);
  });
})();
