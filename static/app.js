'use strict';

/* ------------------------------------------------------------------ */
/* state + refs                                                        */
/* ------------------------------------------------------------------ */
const $ = (s) => document.querySelector(s);
const audio = $('#audio');
const tracks = new Map();          // token -> payload
let queue = [];                    // ordered tokens (play order)
let currentToken = null;
let currentMeta = { title: '', artist: '' };
let searchES = null;
let sources = [];

/* ------------------------------------------------------------------ */
/* sources / chips                                                     */
/* ------------------------------------------------------------------ */
async function loadSources() {
  sources = await fetch('/api/sources').then(r => r.json());
  const wrap = $('#chips');
  wrap.innerHTML = '';
  sources.forEach(src => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'chip' + (src.default ? ' on' : '');
    chip.dataset.id = src.id;
    chip.innerHTML = `<span class="dot"></span>${src.label}`;
    chip.onclick = () => {
      chip.classList.toggle('on');
      if (!document.querySelectorAll('.chip.on').length) chip.classList.add('on');
      saveSrcSel();
    };
    wrap.appendChild(chip);
  });
  applySrcSel();
}

function srcRememberOn() {
  try { return localStorage.getItem('rememberSrc') !== '0'; } catch (e) { return true; }
}
function saveSrcSel() {
  if (!srcRememberOn()) return;
  try { localStorage.setItem('srcSel', JSON.stringify(activeSources())); } catch (e) {}
}
function applySrcSel() {
  const box = document.getElementById('rememberSrc');
  if (box) box.checked = srcRememberOn();
  if (!srcRememberOn()) return;
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem('srcSel') || 'null'); } catch (e) { saved = null; }
  if (!Array.isArray(saved) || !saved.length) return;
  const chips = document.querySelectorAll('#chips .chip');
  let any = false;
  chips.forEach(c => { const on = saved.indexOf(c.dataset.id) >= 0; c.classList.toggle('on', on); if (on) any = true; });
  if (!any) chips.forEach(c => c.classList.add('on'));
}
const remSrcBox = document.getElementById('rememberSrc');
if (remSrcBox) remSrcBox.addEventListener('change', () => {
  try { localStorage.setItem('rememberSrc', remSrcBox.checked ? '1' : '0'); } catch (e) {}
  if (remSrcBox.checked) saveSrcSel();
});
function activeSources() {
  return [...document.querySelectorAll('.chip.on')].map(c => c.dataset.id);
}

/* ------------------------------------------------------------------ */
/* search (real-time SSE stream)                                       */
/* ------------------------------------------------------------------ */
$('#searchForm').addEventListener('submit', (e) => { e.preventDefault(); runSearch(); });

/* 搜索栏的一键清空：有字才显示，鼠标在搜索栏里点得到 */
(function initSearchClear() {
  const input = $('#searchInput');
  const btn = $('#searchClear');
  if (!input || !btn) return;
  const sync = () => btn.classList.toggle('has-text', !!input.value.trim());
  input.addEventListener('input', sync);
  btn.addEventListener('click', () => {
    input.value = '';
    sync();
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && input.value) { e.stopPropagation(); input.value = ''; sync(); }
  });
  window.syncSearchClear = sync;
  sync();
})();

function runSearch() {
  const q = $('#searchInput').value.trim();
  if (!q) return;
  if (searchES) { searchES.close(); searchES = null; }

  tracks.clear(); queue = [];
  $('#results').innerHTML = '';
  $('#placeholder').hidden = true;
  $('#resultsHead').hidden = false;
  const mh = $('#mainHead'), mt = $('#mainTitle');
  if (mh && mt) { mt.textContent = q + ' 搜索结果'; mh.hidden = false; }
  setLib(true);
  const re0 = $('#resultsEmpty');
  if (re0) { re0.hidden = true; re0.textContent = ''; }
  $('#searchBtn').disabled = true;

  const srcs = activeSources();
  const pending = new Set(srcs);
  let count = 0;
  const zeroSources = [];
  let finished = false;
  setStatus(true, '搜索中…');

  const url = `/api/search?q=${encodeURIComponent(q)}&sources=${srcs.join(',')}`;
  const es = new EventSource(url);
  searchES = es;

  es.addEventListener('result', (ev) => {
    const t = JSON.parse(ev.data);
    tracks.set(t.token, t);
    queue.push(t.token);
    addRow(t);
    count++;
    setStatus(true, `已找到 ${count} 首…`);
    scheduleSort();
  });
  es.addEventListener('source_start', () => {});
  es.addEventListener('source_done', (ev) => {
    const d = JSON.parse(ev.data);
    pending.delete(d.source);
    if (!d.count) zeroSources.push(d.source);
  });
  es.addEventListener('source_error', (ev) => {
    const d = JSON.parse(ev.data);
    pending.delete(d.source);
    zeroSources.push(d.source);
  });
  es.addEventListener('done', (ev) => {
    finished = true;
    es.close(); searchES = null;
    $('#searchBtn').disabled = false;
    hotSortResults();
    if (count === 0) {
      const re = $('#resultsEmpty');
      if (re) {
        const names = [...new Set(zeroSources)].map(sid => {
          const chip = document.querySelector(`.chip[data-id="${sid}"]`);
          return chip ? chip.textContent.trim() : sid;
        }).join('、');
        re.hidden = false;
        re.textContent = names
          ? `${names}这次没返回结果（接口偶尔抽风），再按一次回车就好`
          : '没有找到结果，换个关键词试试';
      }
      setStatus(false, '');
    } else {
      setStatus(false, `共 ${count} 首`);
    }
  });
  es.onerror = () => {
    if (finished) return;
    es.close(); searchES = null;
    $('#searchBtn').disabled = false;
    setStatus(false, count ? `共 ${count} 首` : '');
    if (count === 0) toast('搜索连接中断，请重试');
  };
}

function setStatus(busy, text) {
  const el = $('#searchStatus');
  el.innerHTML = (busy ? '<span class="spin"></span>' : '') + (text || '');
}

/* 搜索结果排序：QQ / 网易云的结果在前，其他来源在后；同一档位按各自站内名次，
   原版排在「原唱/翻唱/备注版」这类改编之前 */
function hotSortResults() {
  const list = $('#results');
  if (!list) return;
  const rows = [...list.children];
  if (rows.length < 2) return;
  const score = (r) => {
    const t = tracks.get(r.dataset.token);
    if (!t) return 0;
    return (t.tier || 1) * 1e12 + (t.cover ? 0 : 1) * 1e11 + (t.hot || 0);
  };
  const sorted = rows.slice().sort((a, b) => score(b) - score(a));
  if (sorted.every((r, i) => r === rows[i])) return;
  flipRows(list, () => { sorted.forEach(r => list.appendChild(r)); });
  const order = sorted.map(r => r.dataset.token).filter(Boolean);
  if (order.length) queue = order;
}

let sortTimer = null;
/* 边搜边排：结果还在流式进来时也保持「QQ/网易云在前、热度高的在前」的顺序 */
function scheduleSort() {
  clearTimeout(sortTimer);
  sortTimer = setTimeout(hotSortResults, 500);
}

/* ------------------------------------------------------------------ */
/* result rows                                                         */
/* ------------------------------------------------------------------ */
function addRow(t) {
  const li = document.createElement('li');
  li.className = 'row' + (t.dead ? ' dead' : '');
  li.dataset.token = t.token;
  const cover = t.cover_url
    ? `<img src="/api/cover/${t.token}" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='grid'"><span class="ph" style="display:none"></span>`
    : `<span class="ph"></span>`;
  li.innerHTML = `
    <div class="r-cover">
      ${cover}
      <span class="eq"><i></i><i></i><i></i></span>
    </div>
    <div class="r-title">
      <div class="name">${esc(t.song_name)}</div>
      <div class="artist">${esc(t.singers)}</div>
    </div>
    <div class="r-album">${esc(t.album) || '—'}</div>
    <div class="r-dur">${esc(t.duration) || '—'}</div>
    <div class="r-size ${t.lossless ? 'lossless' : ''}">${esc(t.file_size) || '—'}</div>
    <div class="r-src"><span class="tag">${esc(t.source)}</span></div>
    <div class="r-act">
      <button class="a-play" title="播放">${ICON_PLAY}</button>
      <button class="a-add" title="加入播放歌单">${ICON_ADD}</button>
      <button class="a-dl" title="下载">${ICON_DL}</button>
    </div>`;
  li.querySelector('.a-play').onclick = (e) => { e.stopPropagation(); play(t.token); };
  li.querySelector('.a-add').onclick = (e) => {
    e.stopPropagation();
    addToPlaylist(t);
    e.currentTarget.classList.toggle('on', isInPlaylist(t));
  };
  li.querySelector('.a-dl').onclick = (e) => { e.stopPropagation(); startDownload(t.token, e.currentTarget); };
  li.ondblclick = () => play(t.token);
  if (isInPlaylist(t)) li.querySelector('.a-add').classList.add('on');
  $('#results').appendChild(li);
}

const ICON_PLAY = `<svg viewBox="0 0 24 24" width="16" height="16"><path d="M8 5v14l11-7z" fill="currentColor"/></svg>`;
const ICON_ADD = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 5.5v13M5.5 12h13"/></svg>`;
const ICON_DL = `<svg viewBox="0 0 24 24" width="16" height="16"><path d="M12 3v10m0 0l-4-4m4 4l4-4M5 19h14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const ICON_DL_ARROW = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4.6v13.2"/><path d="M6.2 12 12 17.8 17.8 12"/></svg>`;
const ICON_TICK = `<svg viewBox="0 0 24 24" width="7" height="7" fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 12.6 9.6 17.7 19.5 6.6"/></svg>`;
const esc = (s) => (s || '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/* ------------------------------------------------------------------ */
/* 播放歌单（左侧栏）+ 主页 / 歌单 开关                                */
/* ------------------------------------------------------------------ */
let playlist = [];                       /* 存完整曲目对象，落盘到后端，下次打开还在 */
let playlistSaveTimer = 0;

const trackKey = (t) => `${t.source || ''}|${t.song_name || ''}|${t.singers || ''}`;
const uid = () => 'p' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);

function isInPlaylist(x) {
  if (!x) return false;
  if (typeof x === 'string') return playlist.some(p => p.token === x);
  const k = trackKey(x);
  return playlist.some(p => trackKey(p) === k);
}

function slimTrack(t, keepStale) {
  return {
    id: t.id || uid(),
    token: t.token || '',
    source: t.source || '',
    source_label: t.source_label || '',
    song_name: t.song_name || '',
    singers: t.singers || '',
    album: t.album || '',
    ext: t.ext || '',
    file_size: t.file_size || '',
    duration: t.duration || '',
    cover_url: t.cover_url || '',
    lossless: !!t.lossless,
    stale: keepStale === undefined ? !!t.stale : !!keepStale,
  };
}

/* 歌单落盘（后端 data/playlist.json），改动后 200ms 合并写一次 */
function savePlaylist() {
  clearTimeout(playlistSaveTimer);
  playlistSaveTimer = setTimeout(() => {
    fetch('/api/playlist', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items: playlist.map(t => slimTrack(t)) }),
    }).catch(() => {});
  }, 200);
}

async function loadPlaylist() {
  try {
    const data = await fetch('/api/playlist').then(r => r.json());
    const items = Array.isArray(data.items) ? data.items : [];
    playlist = items.map(it => ({ ...slimTrack(it), stale: true }));
  } catch (e) { playlist = []; }
  renderQueue();
  syncAddBtns();
  refreshDownloaded();
}

/* 启动时问后端：哪些歌已经在 E:\行星音乐\歌曲 里了 */
async function refreshDownloaded() {
  if (!playlist.length) return;
  const items = playlist.map(t => ({ id: t.id, song_name: t.song_name, singers: t.singers }));
  try {
    const r = await fetch('/api/downloaded', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items })
    }).then(x => x.json());
    const found = (r && r.found) || {};
    let changed = false;
    playlist.forEach((t) => {
      const f = found[t.id] || '';
      if ((t.file || '') !== f) { t.file = f; changed = true; }
    });
    if (changed) renderQueue();
  } catch (e) { /* 忽略 */ }
}

/* 结果行里的 ＋ 跟随歌单状态：在歌单里=灰，不在=金 */
function syncAddBtns() {
  document.querySelectorAll('#results .row').forEach((r) => {
    const b = r.querySelector('.a-add');
    const t = tracks.get(r.dataset.token);
    if (b) b.classList.toggle('on', t ? isInPlaylist(t) : false);
  });
}

function addToPlaylist(t) {
  if (t.dead) { toast('这条还没解析出播放地址，先点播放试一下'); return false; }
  if (!t) return;
  if (isInPlaylist(t)) { toast('已经在歌单里了'); return; }
  /* 新加的歌放歌单最前面；如果播放队列正好等于歌单，同步插到队首，播放顺序不错乱 */
  const mirrored = queue.length === playlist.length && queue.every(tok => playlist.some(x => x.token === tok));
  playlist.unshift(slimTrack(t, false));
  if (mirrored) queue.unshift(t.token);
  renderQueue();
  savePlaylist();
  toast('已加入播放歌单');
}

function paintQueuePlaying() {
  document.querySelectorAll('.q-row').forEach(r => {
    r.classList.toggle('playing', r.dataset.token === currentToken);
  });
}

function queueCoverSrc(t) {
  if (tracks.has(t.token)) return `/api/cover/${t.token}`;
  if (t.cover_url) return `/api/cover?u=${encodeURIComponent(t.cover_url)}`;
  return '';
}

function renderQueue() {
  const list = $('#queueList');
  if (!list) return;
  const cnt = $('#queueCount');
  if (cnt) cnt.textContent = playlist.length;
  const empty = $('#queueEmpty');
  if (empty) empty.hidden = playlist.length > 0;
  list.innerHTML = '';
  playlist.forEach((t) => {
    const li = document.createElement('li');
    li.className = 'q-row' + (t.token === currentToken ? ' playing' : '');
    li.dataset.token = t.token;
    li.dataset.id = t.id;
    li.draggable = false;
    const src = queueCoverSrc(t);
    li.innerHTML = `
      <div class="q-cover">${src ? `<img src="${src}" loading="lazy" onerror="this.style.display='none'">` : ''}</div>
      <div class="q-text">
        <div class="name">${esc(t.song_name)}</div>
        <div class="artist">${esc(t.singers)}</div>
      </div>
      <button class="q-dl${t.file ? ' on' : ''}" type="button" title="${t.file ? '已下载' : '下载'}">${ICON_DL_ARROW}<i class="dot">${ICON_TICK}</i></button>
      <button class="q-del" type="button" title="移出歌单">✕</button>`;
    const dlBtn = li.querySelector('.q-dl');
    dlBtn.onclick = async (e) => {
      e.stopPropagation();
      if (t.file) { toast('已下载：' + t.file); return; }
      await downloadFromQueue(t, dlBtn);
    };
    dlBtn.oncontextmenu = (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (!t.file) return;
      openDlMenu(e.clientX, e.clientY, t);
    };
    li.querySelector('.q-del').onclick = (e) => {
      e.stopPropagation();
      const i = playlist.findIndex(x => x.id === t.id);
      if (i > -1) playlist.splice(i, 1);
      renderQueue();
      syncAddBtns();
      savePlaylist();
    };
    li.onclick = () => {
      if (justDragged) return;
      queue = playlist.map(x => x.token);
      play(t.token);
    };
    list.appendChild(li);
  });
}

/* ---------------------------------- 拖动排序 --------------------------------- */
/* 用指针事件自己实现：不依赖 HTML5 原生 DnD（那条路会被窗口拖拽抢走，并把整个窗口搬跑） */
let dragEl = null, justDragged = false;
let dragPid = null, dragStartY = 0, dragActive = false;

function flipRows(container, mutate) {
  const rows = [...container.children];
  const before = new Map(rows.map(r => [r, r.getBoundingClientRect().top]));
  mutate();
  rows.forEach((r) => {
    const delta = before.get(r) - r.getBoundingClientRect().top;
    if (Math.abs(delta) > 0.5) {
      r.style.transition = 'none';
      r.style.transform = `translateY(${delta}px)`;
      requestAnimationFrame(() => {
        r.style.transition = 'transform .2s cubic-bezier(.2,.85,.25,1)';
        r.style.transform = '';
      });
    }
  });
}

function rowAfterPoint(container, y, exclude) {
  const rows = [...container.children].filter(r => r !== exclude);
  for (const row of rows) {
    const box = row.getBoundingClientRect();
    if (y < box.top + box.height / 2) return row;
  }
  return null;
}

function commitQueueOrder() {
  const list = $('#queueList');
  if (!list) return;
  const order = [...new Set([...list.children].map(r => r.dataset.id).filter(Boolean))];
  const next = order.map(id => playlist.find(t => t.id === id)).filter(Boolean);
  if (next.length !== playlist.length) return;
  const changed = next.some((t, i) => t !== playlist[i]);
  const queueWasPlaylist = queue.length === playlist.length && queue.every(tok => playlist.some(t => t.token === tok));
  playlist = next;
  if (!changed) return;
  if (queueWasPlaylist) queue = playlist.map(x => x.token);
  savePlaylist();
}

function initQueueDrag() {
  const list = $('#queueList');
  if (!list || list.dataset.dragReady) return;
  list.dataset.dragReady = '1';

  function resetDrag() {
    document.querySelectorAll('.q-row.dragging').forEach((r) => {
      r.classList.remove('dragging');
      r.style.transition = '';
      r.style.transform = '';
    });
    document.body.classList.remove('q-dragging');
    dragEl = null; dragPid = null; dragActive = false;
  }

  list.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    const row = e.target.closest('.q-row');
    if (!row) return;
    if (e.target.closest('button, .q-dl, .q-del')) return;  /* 行内按钮照常点 */
    resetDrag();                                            /* 上一轮没收干净的先清掉 */
    dragEl = row;
    dragPid = e.pointerId;
    dragStartY = e.clientY;
    dragActive = false;
    try { row.setPointerCapture(e.pointerId); } catch (err) {}
  });

  list.addEventListener('pointermove', (e) => {
    if (!dragEl || e.pointerId !== dragPid) return;
    if (e.buttons === 0) { endDrag(); return; }            /* 在窗口外松手了 */
    if (!dragEl.isConnected || dragEl.parentElement !== list) { resetDrag(); return; }
    if (!dragActive) {
      if (Math.abs(e.clientY - dragStartY) < 5) return;   /* 没真移动就还是点击 */
      dragActive = true;
      dragEl.classList.add('dragging');
      document.body.classList.add('q-dragging');
    }
    e.preventDefault();
    /* 拖到列表上下边缘自动滚一点，长歌单也能拖到看不见的位置 */
    const lb = list.getBoundingClientRect();
    if (e.clientY < lb.top + 40) list.scrollTop -= 14;
    else if (e.clientY > lb.bottom - 40) list.scrollTop += 14;
    const after = rowAfterPoint(list, e.clientY, dragEl);
    if (after === null) {
      if (list.lastElementChild !== dragEl) flipRows(list, () => list.appendChild(dragEl));
    } else if (after !== dragEl && after !== dragEl.nextElementSibling) {
      flipRows(list, () => list.insertBefore(dragEl, after));
    }
  });

  function endDrag() {
    if (!dragEl) return;
    const moved = dragActive;
    const row = dragEl;
    row.classList.remove('dragging');
    row.style.transition = '';
    row.style.transform = '';
    dragEl = null; dragPid = null; dragActive = false;
    document.body.classList.remove('q-dragging');
    if (moved) {
      justDragged = true;
      setTimeout(() => { justDragged = false; }, 260);
      commitQueueOrder();
    }
  }
  list.addEventListener('pointerup', endDrag);
  list.addEventListener('pointercancel', endDrag);
  window.addEventListener('blur', endDrag);
}

/* 主页 ↔ 歌单+结果 的开关 */
function setLib(on) {
  document.body.classList.toggle('lib-on', !!on);
  const ph = $('#placeholder');
  if (ph) {
    if (on) ph.hidden = true;
    else { ph.hidden = false; ph.scrollTop = 0; }
  }
  const re = $('#resultsEmpty');
  if (re && on) re.hidden = $('#results').children.length > 0;
  else if (re) re.hidden = true;
  if (window.homeChrome) window.homeChrome.restart();   /* 换了页面就重新计 3 秒 */
}

/* ------------------------------------------------------------------ */
/* playback + Web Audio visualizer                                     */
/* ------------------------------------------------------------------ */
let audioCtx = null, analyser = null, srcNode = null, vizData = null, vizRAF = null;

function ensureAudioGraph() {
  if (audioCtx) return;
  const AC = window.AudioContext || window.webkitAudioContext;
  audioCtx = new AC();
  srcNode = audioCtx.createMediaElementSource(audio);
  analyser = audioCtx.createAnalyser();
  analyser.fftSize = 128;
  analyser.smoothingTimeConstant = 0.8;
  srcNode.connect(analyser);
  analyser.connect(audioCtx.destination);
  vizData = new Uint8Array(analyser.frequencyBinCount);
  drawViz();
}

async function play(token) {
  const t = tracks.get(token) || playlist.find(x => x.token === token);
  if (!t) return;
  /* 灰色行：当场暴力解析一次，成了就播，不成就明说 */
  if (t.dead) return resolveDead(t);
  /* 本地缓存优先：有缓存就直接播本地文件，不用解析、不用等缓冲 */
  const cached = await cacheLookup(t);
  if (cached) {
    const wasStale = t.stale;
    t.stale = false;
    startPlayback(t, token, cached);
    if (wasStale) resolveFresh(t).then((ok) => { if (ok) loadLyrics(t.token); }).catch(() => {});
    return;
  }
  if (t.stale) { resolveStale(t); return; }
  startPlayback(t, token, `/api/stream/${token}`);
}

async function cacheLookup(t) {
  const qs = `name=${encodeURIComponent(t.song_name || '')}&artist=${encodeURIComponent(t.singers || '')}`;
  /* 先看自动缓存，再看已经下载到本地的文件：本地有就直接播，不用再去音源解析 */
  for (const api of ['/api/cache?', '/api/local-track?']) {
    try {
      const r = await fetch(api + qs).then(x => x.json());
      if (r && r.hit && r.url) return r.url;
    } catch (e) {}
  }
  return '';
}

/* 播到一半就把这首留一份本地副本（歌单里的歌才留），界面不显示任何标记 */
const cacheAsked = new Set();
function maybeCacheTrack() {
  const d = audio.duration, c = audio.currentTime;
  if (!d || !isFinite(d) || c / d < 0.5) return;
  const t = tracks.get(currentToken);
  if (!t || !isInPlaylist(t)) return;
  const key = trackKey(t);
  if (cacheAsked.has(key)) return;
  cacheAsked.add(key);
  fetch('/api/cache', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token: currentToken, source: t.source, name: t.song_name, artist: t.singers, ext: t.ext })
  }).catch(() => {});
}

function startPlayback(t, token, src) {
  currentToken = token;
  currentMeta = { title: t.song_name || '', artist: t.singers || '' };
  immLyOn = false;
  ensureAudioGraph();
  if (audioCtx.state === 'suspended') audioCtx.resume();

  audio.src = src;
  audio.play().catch(() => toast('无法播放该曲目'));

  // now-playing meta
  $('#player').dataset.empty = 'false';
  $('#npTitle').textContent = t.song_name;
  $('#npArtist').textContent = t.singers;
  /* 交给 Windows 媒体面板：系统那一层的歌名、封面、切歌按钮都要有东西显示 */
  updateMediaSession(t);
  setMediaState('playing');
  /* 窗口标题换成这首歌：任务栏图标悬停时浮起的那张卡片，顶部显示的就是标题 */
  const _tapi = window.pywebview && window.pywebview.api;
  if (_tapi && _tapi.set_song) {
    try { _tapi.set_song(t.song_name || ''); } catch (e) {}
  }
  // 左上角品牌区跟着显示同一首歌
  const bT = $('#brandTitle'), bA = $('#brandArtist');
  if (bT) bT.textContent = t.song_name || '';
  if (bA) bA.textContent = t.singers || '';
  const cv = $('#npCover');
  cv.innerHTML = `<div class="np-cover-fallback"></div>`;
  if (immOn) immSyncCover();
  const covImg = new Image();
  covImg.onload = () => { cv.innerHTML = ''; cv.appendChild(covImg); if (immOn) immSyncCover(); };
  covImg.src = queueCoverSrc(t) || `/api/cover/${token}`;

  document.querySelectorAll('.row.playing').forEach(r => r.classList.remove('playing'));
  const row = document.querySelector(`.row[data-token="${token}"]`);
  if (row) row.classList.add('playing');
  paintQueuePlaying();

  loadLyrics(token);
}

/* 灰色那条（搜索时没解析出地址）：现场暴力解析，成功就播，失败就说清楚 */
async function resolveDead(t) {
  if (t._resolving) return;
  t._resolving = true;
  const row = document.querySelector(`#results .row[data-token="${t.token}"]`);
  if (row) row.classList.add('busy');
  toast('正在死磕解析：' + t.song_name + '（慢的话要等半分钟）');
  try {
    const fresh = await fetch('/api/resolve/' + encodeURIComponent(t.token), { method: 'POST' })
      .then(r => r.json()).catch(() => null);
    if (!fresh || fresh.error || !fresh.token) {
      toast(fresh && fresh.error ? fresh.error : '这条真解析不出播放地址');
      return;
    }
    t.dead = false;
    t.stale = false;
    Object.assign(t, fresh);
    tracks.set(t.token, t);
    if (row) {
      row.classList.remove('dead');
      const dur = row.querySelector('.r-dur');
      if (dur) dur.textContent = t.duration || '—';
      const size = row.querySelector('.r-size');
      if (size) { size.textContent = t.file_size || '—'; size.classList.toggle('lossless', !!t.lossless); }
      const src = row.querySelector('.r-src .tag');
      if (src) src.textContent = t.source || src.textContent;
    }
    play(t.token);
  } catch (e) {
    toast('解析失败');
  } finally {
    if (row) row.classList.remove('busy');
    t._resolving = false;
  }
}

/* 歌单里的旧曲目：token 是上次启动的，按曲名+歌手再解析一次直链 */
async function resolveStale(t) {
  if (t._resolving) return;
  t._resolving = true;
  toast('正在重新解析：' + t.song_name);
  try {
    const ok = await resolveFresh(t);
    if (ok) play(t.token);
    else toast('这首歌暂时解析不了');
  } catch (e) {
    toast('重新解析失败');
  } finally {
    t._resolving = false;
  }
}

/* 只刷新直链、不播放；成功返回 true */
async function resolveFresh(t) {
  const qs = `source=${encodeURIComponent(t.source || '')}&name=${encodeURIComponent(t.song_name || '')}&artist=${encodeURIComponent(t.singers || '')}`;
  const fresh = await fetch('/api/resolve?' + qs).then(r => r.json()).catch(() => null);
  if (!fresh || !fresh.token) return false;
  t.token = fresh.token;
  t.cover_url = fresh.cover_url || t.cover_url;
  t.album = fresh.album || t.album;
  t.ext = fresh.ext || t.ext;
  t.duration = fresh.duration || t.duration;
  t.file_size = fresh.file_size || t.file_size;
  t.lossless = !!fresh.lossless;
  t.source = fresh.source || t.source;
  t.source_label = fresh.source_label || t.source_label;
  t.stale = false;
  t._resolving = false;
  tracks.set(t.token, t);
  renderQueue();
  savePlaylist();
  return true;
}

/* 下载前确保 token 在新一轮启动后仍然有效 */
async function refreshTrack(t) {
  if (!t.stale) return true;
  if (t._resolving) return false;
  t._resolving = true;
  toast('正在重新解析：' + t.song_name);
  try {
    return await resolveFresh(t);
  } catch {
    return false;
  } finally {
    t._resolving = false;
  }
}

function step(dir) {
  if (!currentToken) return;
  const i = queue.indexOf(currentToken);
  const next = queue[i + dir];
  if (next) play(next);
}

$('#playBtn').onclick = () => {
  if (!currentToken) { if (queue.length) play(queue[0]); else toast('先搜一首歌，再点播放'); return; }
  if (audio.paused) { if (audioCtx?.state === 'suspended') audioCtx.resume(); audio.play(); }
  else audio.pause();
};
/* 键盘上的媒体键（切歌旋钮 / 播放暂停键）由桌面壳转进来，页面这边只认这几件事 */
window.__media = {
  state: function () {
    return { token: currentToken || '', paused: currentToken ? audio.paused : true };
  },
  skip: function (dir) {
    dir = dir || 1;
    /* 队列里这首的下一个还认得出，就按队列走（用户自己排的顺序优先） */
    const known = (tok) => !!(tok && (tracks.get(tok) || playlist.find(x => x.token === tok)));
    const qi = currentToken ? queue.indexOf(currentToken) : -1;
    if (qi >= 0 && known(queue[qi + dir])) {
      step(dir);
      return 'queue';
    }
    /* 队列对不上（token 解析后会变、队列可能是旧的）：按歌单顺序走 */
    if (!playlist.length) return 'empty';
    const title = (currentMeta && currentMeta.title) || '';
    let pi = title ? playlist.findIndex(x => x.song_name === title) : -1;
    if (pi < 0) pi = dir > 0 ? -1 : playlist.length;
    const j = (pi + dir + playlist.length) % playlist.length;
    const t = playlist[j];
    if (!t) return 'empty';
    queue = playlist.map(x => x.token);   /* 队列和歌单对齐，之后切歌才连贯 */
    play(t.token);
    return 'playlist';
  },
  toggle: function () {
    const btn = document.getElementById('playBtn');
    if (btn) btn.click();
    return 'ok';
  },
  resume: function () {
    if (currentToken && audio.paused) {
      if (typeof audioCtx !== 'undefined' && audioCtx && audioCtx.state === 'suspended') audioCtx.resume();
      audio.play();
    }
    return 'ok';
  }
};

/* 播放模式：seq 按顺序 / one 单曲循环 / shuffle 随机（记在 localStorage 里） */
const MODE_KEY = 'playMode';
function getPlayMode() {
  const m = localStorage.getItem(MODE_KEY);
  return (m === 'one' || m === 'shuffle') ? m : 'seq';
}
function setPlayMode(m) {
  const v = (m === 'one' || m === 'shuffle') ? m : 'seq';
  try { localStorage.setItem(MODE_KEY, v); } catch (e) {}
  toast(v === 'one' ? '单曲循环' : v === 'shuffle' ? '随机播放' : '按顺序播放');
  return v;
}
function playRandom() {
  if (queue.length < 2) return;
  const pool = queue.filter(t => t !== currentToken);
  if (!pool.length) return;
  play(pool[Math.floor(Math.random() * pool.length)]);
}
window.__playMode = { get: getPlayMode, set: setPlayMode };

$('#prevBtn').onclick = () => (getPlayMode() === 'shuffle' ? playRandom() : step(-1));
$('#nextBtn').onclick = () => (getPlayMode() === 'shuffle' ? playRandom() : step(1));
audio.addEventListener('ended', () => {
  /* 只有真的放到结尾才算一曲结束；音频流中途断掉时别自作主张跳到下一首 */
  const d = audio.duration || 0, c = audio.currentTime || 0;
  if (d && isFinite(d) && c < d - 2.5) { toast('音频流中断，已停在这首'); return; }
  const m = getPlayMode();
  if (m === 'one') { audio.currentTime = 0; audio.play(); return; }
  if (m === 'shuffle') { playRandom(); return; }
  step(1);
});
audio.addEventListener('play', () => { syncPlayIcon(true); setMediaState('playing'); });
audio.addEventListener('pause', () => { syncPlayIcon(false); setMediaState('paused'); });

/* ---- 像普通音乐软件一样参与系统媒体键 ----
   把歌曲信息交给 Windows 的媒体面板，并声明「上一首 / 下一首 / 播放 / 暂停」由谁处理。
   这样键盘上的旋钮和媒体键在 Voyager 是当前播放器时，就和 QQ 音乐那些软件一样能用；
   别的软件在放的时候，按键交给它们，我们不去抢。 */
function setMediaState(state) {
  try { if ('mediaSession' in navigator) navigator.mediaSession.playbackState = state; } catch (e) {}
}

function updateMediaSession(t) {
  if (!('mediaSession' in navigator) || !t) return;
  try {
    navigator.mediaSession.metadata = new MediaMetadata({
      title: t.song_name || '',
      artist: t.singers || '',
      album: 'Voyager',
      artwork: [{ src: location.origin + '/api/cover/' + currentToken, sizes: '512x512', type: 'image/jpeg' }]
    });
  } catch (e) {}
}

(function bindMediaSession() {
  if (!('mediaSession' in navigator)) return;
  const ms = navigator.mediaSession;
  const safe = (action, fn) => { try { ms.setActionHandler(action, fn); } catch (e) {} };
  safe('play', () => { if (audio.paused && currentToken) audio.play(); });
  safe('pause', () => { if (!audio.paused) audio.pause(); });
  safe('nexttrack', () => window.__media.skip(1));
  safe('previoustrack', () => window.__media.skip(-1));
  safe('stop', () => { audio.pause(); audio.currentTime = 0; });
  safe('seekto', (d) => { if (d && d.seekTime != null) audio.currentTime = d.seekTime; });
  safe('seekbackward', (d) => { audio.currentTime = Math.max(0, audio.currentTime - ((d && d.seekOffset) || 10)); });
  safe('seekforward', (d) => {
    const max = isFinite(audio.duration) ? audio.duration : audio.currentTime + 30;
    audio.currentTime = Math.min(max, audio.currentTime + ((d && d.seekOffset) || 10));
  });
})();

/* 品牌区帧序列：直接播用户做的 GIF（158 帧，雪碧图 16 列 x 10 行）
   正放 4740ms（与 GIF 一致），退场 1700ms（收得利索）
   播放 -> 探测器落位后才把 Voyager 收成 oyager；暂停 -> 立刻倒放回起始帧
   驱动用 setInterval 而不是 rAF：WebView2 会节流/暂停 rAF，导致动画卡死不动 */
const BF_COLS = 16, BF_W = 149, BF_H = 114, BF_N = 158;
const BF_FW_MS = 4740, BF_BW_MS = 1700;
let bfPos = 0, bfTarget = 0, bfTimer = 0, bfLastT = 0, bfLoaded = false, bfLastFrame = -1;

/* 只挪内层 transform，不写 background-position：
   transform 走合成层，每帧零重绘，比改背景位置省一大截 */
function bfPaint() {
  const fr = document.getElementById('brandFrames');
  if (!fr) return;
  const i = Math.max(0, Math.min(BF_N - 1, Math.round(bfPos)));
  if (i === bfLastFrame) return;
  bfLastFrame = i;
  fr.style.transform = 'translate3d(' + (-(i % BF_COLS) * BF_W) + 'px,' +
    (-Math.floor(i / BF_COLS) * BF_H) + 'px,0)';
}

function bfStop() {
  if (bfTimer) { clearInterval(bfTimer); bfTimer = 0; }
  bfLastT = 0;
}

function bfSettle() {
  bfStop();
  bfPaint();
  const brand = document.getElementById('brandHome');
  if (!brand) return;
  if (bfTarget >= BF_N - 1) brand.classList.add('v-off', 'meta-on');
  else brand.classList.remove('v-off');
}

function bfAdvance() {
  const dist = bfTarget - bfPos, left = Math.abs(dist);
  if (left <= 0.001) { bfPos = bfTarget; bfSettle(); return; }
  const now = performance.now();
  if (!bfLastT) { bfLastT = now; return; }
  let dt = now - bfLastT;
  bfLastT = now;
  if (dt > 100) dt = 100;
  const frameMs = (dist > 0 ? BF_FW_MS : BF_BW_MS) / BF_N;
  let v = dt / frameMs;
  if (dist < 0) {
    // 退场：一按暂停立刻有明显位移（起步 2.4 倍速），中段回常速，最后 6 帧收住
    if (left > BF_N - 12) v *= 2.4;
    else if (left < 6) v *= Math.max(0.5, left / 6);
  } else if (left < 6) {
    v *= Math.max(0.5, left / 6);
  }
  if (v > left) v = left;
  bfPos += (dist > 0 ? v : -v);
  bfPaint();
  if (Math.abs(bfTarget - bfPos) <= 0.001) { bfPos = bfTarget; bfSettle(); }
}

function bfKick() {
  if (!bfTimer && Math.abs(bfTarget - bfPos) > 0.001) {
    bfLastT = performance.now();
    bfTimer = setInterval(bfAdvance, 12);
  }
}

/* 兜底：任何原因导致驱动丢了，1 秒内自动接回 */
setInterval(bfKick, 1000);
document.addEventListener('visibilitychange', bfKick);

function bfSync(playing) {
  const brand = document.getElementById('brandHome');
  if (!brand) return;
  brand.classList.toggle('is-playing', !!playing);
  if (!bfLoaded) {
    bfLoaded = true;
    new Image().src = '/static/brand_sprite.png';
  }
  if (playing) {
    bfTarget = BF_N - 1;
    if (bfPos >= BF_N - 1) { brand.classList.add('v-off', 'meta-on'); }
    else { brand.classList.remove('v-off', 'meta-on'); }
  } else {
    bfTarget = 0;
    brand.classList.remove('meta-on');
    if (bfPos <= 0) brand.classList.remove('v-off');
    if (bfPos > 3) { bfPos -= 3; bfPaint(); }   // 一按暂停先顶出去 3 帧，肉眼立刻有反应
  }
  bfKick();
}

window.__bf = () => 'pos=' + bfPos.toFixed(2) + ' target=' + bfTarget + ' timer=' + (bfTimer ? 1 : 0);

function syncPlayIcon(playing) {
  const btn = $('#playBtn');
  if (btn) btn.classList.toggle('is-playing', !!playing);
  bfSync(playing);
  /* 任务栏悬停预览里中间那颗按钮跟着换成 播放/暂停 */
  const api = window.pywebview && window.pywebview.api;
  if (api && api.set_playing) { try { api.set_playing(!!playing); } catch (e) {} }
  if (window.homeChrome) window.homeChrome.restart();   /* 开始/停下播放都重新计 3 秒 */
}

/* 点左上角标识：回到主页（搜索词和上次结果留在歌单开关背后） */
function goHome() {
  if (typeof closeImm === 'function') closeImm();
  if (typeof searchES !== 'undefined' && searchES) { searchES.close(); searchES = null; }
  const si = $('#searchInput'); if (si) si.value = '';
  const sb = $('#searchBtn'); if (sb) sb.disabled = false;
  setLib(false);
}
const brandEl = $('#brandHome');
if (brandEl) brandEl.addEventListener('click', goHome);

/* 点「正在播放：歌名 / 歌手」这一块：回到播放歌单页面（不跟整块标识一起回主页） */
const brandMetaEl = document.querySelector('#brandHome .brand-meta');
if (brandMetaEl) {
  brandMetaEl.style.cursor = 'pointer';
  brandMetaEl.addEventListener('click', (e) => {
    e.stopPropagation();
    if (typeof closeImm === 'function') closeImm();
    setLib(true);
  });
}

/* 首页大标题（播放歌单）/ 歌单栏顶部 的开关 */
const heroCopyEl = document.querySelector('#heroCopy') || document.querySelector('.hero-copy');
if (heroCopyEl) heroCopyEl.addEventListener('click', () => setLib(true));
const heroTitleEl = $('#heroLibTitle');
if (heroTitleEl) heroTitleEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setLib(true); }
});
const queuePanelEl = $('#queuePanel');
if (queuePanelEl) queuePanelEl.addEventListener('click', (e) => {
  if (e.target.closest('.q-row')) return;
  setLib(false);
});
renderQueue();
initQueueDrag();
loadPlaylist();

/* 播放栏收起后，封面上提供一个播放/暂停按钮 */
const coverEl = $('#npCover'), coverBtn = $('#coverPlay');
if (coverEl && coverBtn) {
  const paintCover = () => coverBtn.classList.toggle('is-playing', !audio.paused);
  audio.addEventListener('play', paintCover);
  audio.addEventListener('pause', paintCover);
  audio.addEventListener('ended', paintCover);
  paintCover();
  coverBtn.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    const pb = $('#playBtn');
    if (pb) pb.click();
    setTimeout(paintCover, 80);
  });
}

/* ---------------- 沉浸模式：点封面，封面+歌词放大到画面中央 ---------------- */
var immOn = false;

/* 提前预判：哪些句子轮到它唱的时候会折成两行。
   命中就把这句的格子先撑成两行的高度（还没轮到它时就已经是两行），
   等它滚到中间真正变成当前句时，高度不再变化，也就不会突然"长高"。
   只给真会折行的长句加，短句保持一行，行距不会被撑开。
   行数在一个看不见的测量块里量，绝不改动真实歌词行的样式（否则会触发一次字号闪动）。 */
function premarkWrappedLines(box, track, kids) {
  const arr = Array.from(kids);
  const boxW = box.clientWidth;
  if (!arr.length || boxW < 200) return false;
  /* 字号一律从 CSS 变量推算，别读 computed font-size：
     .im-line 有 font-size 过渡，切全屏（--im-scale 1.45）时会读到过渡中途的小字号，
     行数就会算少，等过渡结束就又要长高一次——正是全屏下"还是会变"的原因 */
  const rootEl = document.getElementById('immersive') || document.body;
  const rootCs = getComputedStyle(rootEl);
  /* --im-k 是 calc(缩放 * 字号)，直接 parseFloat 会得到 NaN 而退回默认值，
     全屏（缩放 1.45）时算出的字号就小了一截，行数算少 → 播放时又长高一次。
     所以拆开取两个原始数值相乘。 */
  const ks = parseFloat(rootCs.getPropertyValue('--im-scale'));
  const kz = parseFloat(rootCs.getPropertyValue('--im-size'));
  let k = (ks || 1) * (kz || 1);
  if (!(k > 0.2)) {
    const nums = String(rootCs.getPropertyValue('--im-k') || '').match(/[0-9.]+/g) || [];
    k = nums.length ? nums.reduce((a, b) => a * parseFloat(b), 1) : 1.55;
  }
  /* 整列同一字号、同一字重 —— 折行结果和真实排版完全一致。
     当前句只是 transform 放大，放大倍率按「这一句自己的宽度」算出上限，
     保证它放大后仍然一行、不顶出歌词列（不为了留放大余量把短句提前折断） */
  const baseFs = 21 * k;
  const baseWeight = String(rootCs.getPropertyValue('--im-w') || '400').trim() || '400';
  const sig = transWanted() ? 'T' : 'F';
  /* 宽度/译文开关/行数/字号/字重 任一变化才重算 */
  const key = boxW + '|' + sig + '|' + arr.length + '|' + k.toFixed(3) + '|' + baseWeight;
  if (track.dataset.wrapKey === key) return false;
  const probeEl = arr.filter(el => el.classList.contains('on'))[0] || arr[0];
  const probeCs = getComputedStyle(probeEl);
  const subs = arr.map(el => el.querySelector('.im-sub'));
  /* 影格测量器：位置在屏幕外、visibility:hidden，宽度与歌词列一致，样式照当前句 */
  let m = document.getElementById('imMeasure');
  if (!m) { m = document.createElement('div'); m.id = 'imMeasure'; document.body.appendChild(m); }
  m.style.cssText = 'position:absolute;left:-99999px;top:0;visibility:hidden;pointer-events:none;' +
    'white-space:normal;width:' + boxW + 'px;font-size:' + baseFs + 'px;font-weight:' + baseWeight + ';' +
    'line-height:1.5;font-family:' + probeCs.fontFamily + ';letter-spacing:' + probeCs.letterSpacing + ';' +
    'padding:8px 0';
  const lh = parseFloat(getComputedStyle(m).lineHeight) || baseFs * 1.5;
  const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  /* 量一段文本：占几行、多宽 */
  const probeSeg = (s) => {
    m.innerHTML = '<span>' + esc(s || ' ') + '</span>';
    const sp = m.firstChild;
    const r = sp.getBoundingClientRect();
    return { rows: Math.max(1, Math.round(r.height / lh)), w: r.width };
  };
  let ctx = null;
  try {
    ctx = document.createElement('canvas').getContext('2d');
    ctx.font = baseWeight + ' ' + baseFs + 'px ' + probeCs.fontFamily;
  } catch (e) { ctx = null; }
  const CJKCH = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/;
  const BRK_AFTER = /[\s、，。；：！？…·)）】》」』"'”’]/;
  /* 要两行的句子：断在最均匀的位置，别把一两个字甩到第二行 */
  const balancedPair = (text) => {
    if (!ctx || !text) return null;
    const total = ctx.measureText(text).width;
    if (!total) return null;
    const target = total / 2;
    let best = -1, bestDiff = Infinity;
    for (let i = 1; i < text.length; i++) {
      const prev = text.charAt(i - 1), cur = text.charAt(i);
      const ok = /\s/.test(cur) || /\s/.test(prev) || BRK_AFTER.test(prev) ||
                 (CJKCH.test(prev) && CJKCH.test(cur));
      if (!ok) continue;
      const w = ctx.measureText(text.slice(0, i).replace(/\s+$/, '')).width;
      /* 标点、书名号、括号的前后断最自然：给它减分，宁可稍微不齐也别把词拆开 */
      const prefer = (BRK_AFTER.test(prev) || /[《（【「『(《]/.test(cur)) ? 60 : 0;
      const diff = Math.abs(w - target) - prefer;
      if (diff < bestDiff) { bestDiff = diff; best = i; }
    }
    if (best <= 0) return null;
    const a = text.slice(0, best).trim(), b = text.slice(best).trim();
    if (!a || !b) return null;
    /* 断出来的两段必须各自只占一行，否则宁可不硬断 */
    if (probeSeg(a).rows !== 1 || probeSeg(b).rows !== 1) return null;
    return [a, b];
  };
  const rows = arr.map(el => {
    const main = el.firstChild && el.firstChild.nodeType === 3 ? el.firstChild.nodeValue : el.textContent;
    m.textContent = main && main.trim() ? main : ' ';
    const n = Math.round((m.scrollHeight - 16) / lh);
    return Math.max(1, Math.min(6, n || 0 || 1));
  });
  arr.forEach((el, i) => {
    /* 字号整列统一，折行本来就固定，不再需要预留槽位：
       行距 = 字高 × 1.5，句与句之间只多出一个统一的 padding，观感才协调 */
    const plain = String((lyricLines[i] && lyricLines[i].text) || '');
    const usedRows = rows[i];
    el.classList.add('wrap2');
    el.style.minHeight = '';
    /* 两行的句子：把均衡断点写死成 <br>，断在书名号/标点处，
       不会出现第二行只剩一两个字；而且断点固定，之后不会再重新折行 */
    let pair = null;
    if (usedRows === 2 && plain) pair = balancedPair(plain);
    if (pair) {
      const subHtml = subs[i] ? subs[i].outerHTML : '';
      el.innerHTML = esc(pair[0]) + '<br>' + esc(pair[1]) + subHtml;
    }
    /* 这一句当上当前句时能放大多少：短句放满 1.18；长到放大后会顶出列宽的，
       按列宽收着放大，始终保住一行 —— 加宽出来的空间就是用来「一句唱完一句」的。
       另外预留 4px：最粗的加粗是字形外沿各扩 1.6px，这点也要算进预算，
       否则最粗档下长句会擦到封面 */
    const w1 = pair ? Math.max(probeSeg(pair[0]).w, probeSeg(pair[1]).w) : probeSeg(plain || ' ').w;
    const maxScale = Math.min(1.18, (boxW - 4) / Math.max(1, w1));
    if (maxScale < 1.175) el.style.setProperty('--on-scale', Math.max(1, maxScale).toFixed(3));
    else el.style.removeProperty('--on-scale');
  });
  track.dataset.wrapKey = key;
  return true;
}
function renderImm(idx) {
  const box = document.getElementById('imLyrics');
  if (!box) return;
  let track = box.querySelector('.im-track');
  if (!track) { box.innerHTML = '<div class="im-track"></div>'; track = box.firstElementChild; }
  if (!lyricLines.length) {
    track.innerHTML = '<div class="im-line dim">暂无歌词</div>';
    track.style.transform = 'translateY(0px)';
    return;
  }
  /* 整首歌词只建一次，之后整列上下滚动，当前句永远停在中间 */
  let rebuilt = false;
  const sig = transWanted() ? 'T' : 'F';
  if (track.childElementCount !== lyricLines.length || track.dataset.trsig !== sig) {
    let h = '';
    for (let i = 0; i < lyricLines.length; i++) {
      const raw = String(lyricLines[i].text || '');
      const t = raw.replace(/&/g, '&amp;').replace(/</g, '&lt;');
      let inner = t || '&nbsp;';
      if (transWanted()) {
        const zh = immTr[raw.trim()];
        if (zh) inner += '<span class="im-sub">' + zh.replace(/&/g, '&amp;').replace(/</g, '&lt;') + '</span>';
      }
      h += '<div class="im-line" data-i="' + i + '">' + inner + '</div>';
    }
    track.style.transition = 'none';
    track.innerHTML = h;
    track.dataset.trsig = sig;
    rebuilt = true;
  }
  const kids = track.children;
  const ci = Math.max(0, Math.min(kids.length - 1, idx));
  for (let i = 0; i < kids.length; i++) {
    kids[i].classList.toggle('on', i === ci);
    kids[i].classList.toggle('near', i === ci + 1);
  }
  /* 提前把「会折成两行」的长句撑好，等它变成当前句时不再突变 */
  track.dataset.tr = transWanted() ? '1' : '0';
  if (rebuilt) track.dataset.wrapKey = '';
  premarkWrappedLines(box, track, kids);
  const el = kids[ci];
  let y = el.offsetTop + el.offsetHeight / 2;
  if (!y) {
    /* 还处于隐藏状态时量不到高度，按行高估算 */
    y = ci * 40 + 20;
  }
  track.style.transform = 'translateY(' + (-y) + 'px)';
  if (rebuilt) {
    void track.offsetHeight;
    requestAnimationFrame(() => { track.style.transition = 'transform .62s cubic-bezier(.25,.8,.3,1)'; });
  }
}
function immSyncCover() {
  const box = document.getElementById('imCover');
  if (!box) return;
  const img = document.querySelector('#npCover img');
  box.innerHTML = '';
  if (img) { const c = img.cloneNode(true); c.removeAttribute('style'); box.appendChild(c); }
}

function openImm() {
  const root = document.getElementById('immersive');
  const cover = document.getElementById('imCover');
  const lyrs = document.getElementById('imLyrics');
  const pl = document.getElementById('player');
  if (!root || !cover || !lyrs || immOn) return;
  if (!pl || pl.dataset.empty === 'true') return;
  /* 既没封面也没歌词就别进沉浸：那样只剩一排控件飘在暗场里，像个 bug */
  const srcImg = document.querySelector('#npCover img');
  const coverOk = !!(srcImg && srcImg.getAttribute('src'));
  const lyricOk = !!(lyricLines && lyricLines.length);
  if (!coverOk && !lyricOk) {
    if (typeof toast === 'function') toast('这首歌没有封面也没有歌词，先不进沉浸');
    return;
  }
  immOn = true;
  immSyncCover();
  renderImm(lyricActive);
  autoTranslateIfNeeded();
  document.body.classList.remove('fs-home-hide');
  const neon = document.getElementById('imNeon');
  if (neon) { neon.style.transition = 'opacity 1.1s ease'; neon.style.opacity = '0'; }
  const cFrom = document.getElementById('npCover').getBoundingClientRect();
  const lFrom = document.getElementById('npLyric').getBoundingClientRect();
  root.hidden = false;
  root.classList.remove('leaving');
  root.style.opacity = '0';
  document.body.classList.add('immersive-on');
  renderImm(lyricActive);
  const cTo = cover.getBoundingClientRect();
  const lTo = lyrs.getBoundingClientRect();
  const cs = cTo.width ? cFrom.width / cTo.width : 0.2;
  const ls = lTo.width ? Math.min(lFrom.width / lTo.width, 0.6) : 0.4;
  cover.style.transition = 'none'; lyrs.style.transition = 'none';
  cover.style.transformOrigin = 'top left'; lyrs.style.transformOrigin = 'top left';
  cover.style.transform = 'translate(' + (cFrom.left - cTo.left) + 'px,' + (cFrom.top - cTo.top) + 'px) scale(' + cs + ')';
  lyrs.style.transform = 'translate(' + (lFrom.left - lTo.left) + 'px,' + (lFrom.top - lTo.top) + 'px) scale(' + ls + ')';
  cover.style.opacity = '0.25'; lyrs.style.opacity = '0.2';
  requestAnimationFrame(() => {
    root.style.transition = 'opacity .55s ease';
    root.style.opacity = '1';
    cover.style.transition = 'transform .95s cubic-bezier(.2,.82,.24,1),opacity .55s ease';
    lyrs.style.transition = 'transform .95s cubic-bezier(.2,.82,.24,1),opacity .55s ease';
    cover.style.transform = 'none'; lyrs.style.transform = 'none';
    cover.style.opacity = '1'; lyrs.style.opacity = '1';
  });
  /* 霓虹慢慢亮起来，不是一下子糊上去 */
  if (neon) setTimeout(() => { if (immOn) neon.style.opacity = ''; }, 340);
  if (typeof imToolsShow === 'function') setTimeout(() => { if (immOn) imToolsShow(); }, 700);
}

function closeImm() {
  if (!immOn) return;
  if (immFs) setImmFullscreen(false);   /* 退出沉浸顺手退出全屏 */
  const root = document.getElementById('immersive');
  const cover = document.getElementById('imCover');
  const lyrs = document.getElementById('imLyrics');
  immOn = false;
  const cFrom = document.getElementById('npCover').getBoundingClientRect();
  const lFrom = document.getElementById('npLyric').getBoundingClientRect();
  const cTo = cover.getBoundingClientRect();
  const lTo = lyrs.getBoundingClientRect();
  const cs = cTo.width ? cFrom.width / cTo.width : 0.2;
  const ls = lTo.width ? Math.min(lFrom.width / lTo.width, 0.6) : 0.4;
  cover.style.transition = 'transform .78s cubic-bezier(.4,0,.25,1),opacity .5s ease';
  lyrs.style.transition = 'transform .78s cubic-bezier(.4,0,.25,1),opacity .5s ease';
  cover.style.transform = 'translate(' + (cFrom.left - cTo.left) + 'px,' + (cFrom.top - cTo.top) + 'px) scale(' + cs + ')';
  lyrs.style.transform = 'translate(' + (lFrom.left - lTo.left) + 'px,' + (lFrom.top - lTo.top) + 'px) scale(' + ls + ')';
  cover.style.opacity = '0'; lyrs.style.opacity = '0';
  /* 霓虹单独慢一点淡掉，整层暗场也跟着缓出，不硬切 */
  const neon = document.getElementById('imNeon');
  if (neon) { neon.style.transition = 'opacity 1.05s ease'; neon.style.opacity = '0'; }
  root.style.transition = 'opacity .95s ease';
  root.style.opacity = '0';
  if (typeof imToolsHide === 'function') imToolsHide();
  /* 立刻开始散场：结果区同步淡入，暗场单独淡掉，封面同时飞回播放栏，不留空白等待 */
  root.classList.add('leaving');
  document.body.classList.remove('immersive-on');
  immClosedAt = Date.now();
  setTimeout(() => {
    if (immOn) return;
    root.hidden = true;
    root.classList.remove('leaving');
    cover.style.transition = 'none'; lyrs.style.transition = 'none';
    cover.style.transform = 'none'; lyrs.style.transform = 'none';
  }, 980);
}

/* 兜底：退出沉浸后如果因为抢动画把遮挡层留在屏幕上（只剩一排控件那种），一秒半后强制收干净 */
let immClosedAt = 0;
setInterval(() => {
  if (immOn || !immClosedAt) return;
  if (Date.now() - immClosedAt < 1500) return;
  const r = document.getElementById('immersive');
  if (r && !r.hidden) {
    r.hidden = true;
    r.classList.remove('leaving');
    r.style.transition = '';
    r.style.opacity = '';
  }
  if (imToolsEl) imToolsEl.classList.remove('show');
}, 700);

/* ESC：全屏时先退回窗口沉浸，窗口沉浸再按一次才退出 */
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  if (immFs) { setImmFullscreen(false); return; }
  if (immOn) closeImm();
});

/* 沉浸模式下：点歌词 = 定位到该句继续播放；点歌词和播放栏以外的地方 = 退出沉浸 */
/* 区分「点一下」和「按住拖窗口」：按下的位置到松手的位置位移超过 6px 视为拖动，不触发沉浸操作 */
let imDownX = null, imDownY = null;
document.addEventListener('pointerdown', (e) => {
  imDownX = e.screenX; imDownY = e.screenY;
}, true);
function wasDragging(e) {
  if (imDownX === null) return false;
  return Math.abs(e.screenX - imDownX) + Math.abs(e.screenY - imDownY) > 6;
}
const imLyricsHit = document.getElementById('imLyrics');
if (imLyricsHit) {
  imLyricsHit.addEventListener('click', (e) => {
    e.stopPropagation();
    const el = e.target.closest('.im-line');
    if (!el) return;
    if (wasDragging(e)) return;
    const i = parseInt(el.getAttribute('data-i'), 10);
    if (isNaN(i) || !lyricLines[i]) return;
    const t = lyricLines[i].t;
    if (!isFinite(t)) return;
    audio.currentTime = Math.max(0, t - 0.15);
    if (audio.paused) { const pr = audio.play(); if (pr && pr.catch) pr.catch(() => {}); }
    syncLyric(audio.currentTime);
    renderImm(lyricActive);
  });
}
document.addEventListener('click', (e) => {
  if (!immOn) return;
  if (!e.target.closest) { closeImm(); return; }
  if (e.target.closest('#imLyrics') || e.target.closest('.player')
      || e.target.closest('.im-tools') || e.target.closest('.settings')
      || e.target.closest('.windowbar')) return;
  if (wasDragging(e)) return;   /* 刚才是拖窗口，不算点击 */
  closeImm();
}, true);
const npCoverHit = document.getElementById('npCover');
if (npCoverHit) npCoverHit.addEventListener('click', (e) => {
  if (e.target.closest && e.target.closest('#coverPlay')) return;
  openImm();
});
/* time + seek */
audio.addEventListener('loadedmetadata', () => { $('#durTime').textContent = fmt(audio.duration); });
audio.addEventListener('timeupdate', () => {
  const d = audio.duration || 0, c = audio.currentTime || 0;
  $('#curTime').textContent = fmt(c);
  const p = d ? (c / d) * 100 : 0;
  $('#seekFill').style.width = p + '%';
  $('#seekKnob').style.left = p + '%';
  syncLyric(c);
  maybeCacheTrack();
});
function fmt(s) { if (!isFinite(s)) return '0:00'; s = Math.floor(s); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; }

dragControl($('#seekTrack'), (ratio) => { if (audio.duration) audio.currentTime = ratio * audio.duration; });
try { const _sv = localStorage.getItem('vol'); audio.volume = (_sv === null || isNaN(parseFloat(_sv))) ? 0.75 : Math.max(0, Math.min(1, parseFloat(_sv))); } catch (e) { audio.volume = 0.75; }
/* 音量：喇叭旁的弧线 hover 展开成右半圆旋钮，在圆环里拖动调音量 */
const VOL_CX = 10, VOL_CY = 60, VOL_R = 44;
const ARC_LEN = VOL_R * (120 * Math.PI / 180);
const volWrap = $('#volWrap'), volArc = $('#volArc'), volKnob = $('#volKnob'), volDial = $('#volDial');
function paintVol() {
  const v = audio.muted ? 0 : audio.volume;
  try { localStorage.setItem('vol', String(audio.volume)); } catch (e) {}
  if (volWrap) volWrap.classList.toggle('is-muted', !!audio.muted);
  if (volArc) { volArc.style.strokeDasharray = (ARC_LEN * v).toFixed(2) + ' ' + (ARC_LEN * 2).toFixed(2); }
  if (volKnob) {
    const a = (60 - 120 * v) * Math.PI / 180;
    volKnob.setAttribute('cx', (VOL_CX + VOL_R * Math.cos(a)).toFixed(2));
    volKnob.setAttribute('cy', (VOL_CY + VOL_R * Math.sin(a)).toFixed(2));
  }
}
paintVol();
if (volWrap && volDial) {
  let vDrag = false;
  const setFromEvent = (e) => {
    const dr = volDial.getBoundingClientRect();
    const cx = dr.left + dr.width * (VOL_CX / 120);
    const cy = dr.top + dr.height * (VOL_CY / 120);
    const ang = Math.atan2(e.clientY - cy, e.clientX - cx);
    let v = (60 - ang * 180 / Math.PI) / 120;
    v = Math.max(0, Math.min(1, v));
    audio.muted = false;
    audio.volume = v;
    paintVol();
  };
  const openDial = () => { clearTimeout(openDial._t); volWrap.classList.add('open'); };
  const closeDial = () => { clearTimeout(openDial._t); openDial._t = setTimeout(() => { if (!vDrag) volWrap.classList.remove('open'); }, 320); };
  const onMove = (e) => { if (vDrag) setFromEvent(e); };
  const onUp = () => {
    if (!vDrag) return;
    vDrag = false;
    window.removeEventListener('pointermove', onMove);
    window.removeEventListener('pointerup', onUp);
    closeDial();
  };
  /* 喇叭本体：点它只做静音/取消静音，不调音量。
     静音时 audio.volume 原样不动，所以再点一下就是刚才那个响度。
     弧线拨盘铺在喇叭上，靠"点到的是不是喇叭中心"来分流，而不是靠点到了哪个元素。 */
  const iconEl = volWrap.querySelector('.vol-icon');
  const onIcon = (e) => {
    if (!iconEl) return true;
    const r = iconEl.getBoundingClientRect();
    const dx = e.clientX - (r.left + r.width / 2);
    const dy = e.clientY - (r.top + r.height / 2);
    return Math.hypot(dx, dy) <= Math.max(r.width, 18) / 2 + 5;
  };
  volWrap.addEventListener('pointerenter', openDial);
  volWrap.addEventListener('pointerleave', closeDial);
  volWrap.addEventListener('pointerover', openDial);
  volDial.addEventListener('pointerdown', (e) => {
    if (onIcon(e)) return;
    vDrag = true; openDial();
    setFromEvent(e); e.preventDefault(); e.stopPropagation();
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  });
  volWrap.addEventListener('click', (e) => {
    if (!onIcon(e)) return;
    audio.muted = !audio.muted;
    paintVol();
    toast(audio.muted ? '已静音' : '音量 ' + Math.round(audio.volume * 100) + '%');
  });
  volWrap.addEventListener('wheel', (e) => {
    e.preventDefault();
    audio.muted = false;
    audio.volume = Math.min(1, Math.max(0, audio.volume + (e.deltaY < 0 ? 0.05 : -0.05)));
    paintVol();
  }, { passive: false });
}

function dragControl(track, onSet) {
  const handle = (e) => {
    const rect = track.getBoundingClientRect();
    const x = (e.touches ? e.touches[0].clientX : e.clientX) - rect.left;
    onSet(Math.min(1, Math.max(0, x / rect.width)));
  };
  let dragging = false;
  const down = (e) => { dragging = true; handle(e); e.preventDefault(); };
  track.addEventListener('mousedown', down);
  track.addEventListener('touchstart', down, { passive: false });
  window.addEventListener('mousemove', (e) => dragging && handle(e));
  window.addEventListener('touchmove', (e) => dragging && handle(e), { passive: false });
  window.addEventListener('mouseup', () => dragging = false);
  window.addEventListener('touchend', () => dragging = false);
}

/* visualizer */
function drawViz() {
  const canvas = $('#viz');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const W = canvas.width = 220 * dpr, H = canvas.height = 44 * dpr;
  let vizLast = 0;
  const render = (ts) => {
    vizRAF = requestAnimationFrame(render);
    /* 30fps 封顶：高刷屏上这块每秒重画 240 次纯属浪费 */
    if (ts - vizLast < 33) return;
    vizLast = ts;
    ctx.clearRect(0, 0, W, H);
    const bars = 40;
    let data;
    if (analyser && !audio.paused) { analyser.getByteFrequencyData(vizData); data = vizData; }
    const grad = ctx.createLinearGradient(0, 0, W, 0);
    grad.addColorStop(0, '#FFB46B'); grad.addColorStop(1, '#FF6B9D');
    ctx.fillStyle = grad;
    const gap = 2 * dpr, bw = (W - gap * (bars - 1)) / bars;
    for (let i = 0; i < bars; i++) {
      let v;
      if (data) { v = (data[Math.floor(i * data.length / bars)] / 255); }
      else { v = 0.06 + 0.04 * Math.abs(Math.sin(Date.now() / 600 + i)); }
      const bh = Math.max(2 * dpr, v * H);
      const x = i * (bw + gap), y = (H - bh) / 2;
      const r = Math.min(bw / 2, 2 * dpr);
      roundRect(ctx, x, y, bw, bh, r); ctx.fill();
    }
  };
  render();
}
function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

/* ------------------------------------------------------------------ */
/* lyrics (synced LRC)                                                 */
/* ------------------------------------------------------------------ */
let lyricLines = [];   // {t, text}
let lyricActive = -1;
let lyricToken = '';   // 当前请求对应的 token，防止上一首的慢请求把新歌歌词顶掉
let lyNpT = null;      // 播放栏两行歌词的上滚动画句柄

/* 播放栏一行歌词 = 一列长车。
   animate=true 的行（正在唱的这句，亮的那行）：车头（句首）在左，极快向左开出去，
   最后框里只剩车尾（句尾）那几个字，然后停住。
   animate=false 的行（还没轮到的那句，暗的那行）：车没开动，老老实实停在车头（句首）。 */
function setLyricText(el, text, animate) {
  if (!el) return;
  let inner = el.firstElementChild;
  if (!inner || !inner.classList.contains('ly-in')) {
    el.textContent = '';
    inner = document.createElement('span');
    inner.className = 'ly-in';
    el.appendChild(inner);
  }
  inner.style.transition = 'none';
  inner.style.transform = '';
  inner.textContent = text || '';
  const over = inner.offsetWidth - el.clientWidth;
  const roll = over > 10 && animate === true;
  el.dataset.roll = roll ? '1' : '0';
  if (!roll) {
    inner.style.transform = over > 10 ? 'translateX(0px)' : '';
    return;
  }
  const dur = Math.min(2.2, Math.max(0.42, over / 700));
  inner.style.transform = 'translateX(0px)';
  void inner.offsetWidth;
  inner.style.transition = `transform ${dur.toFixed(2)}s linear`;
  inner.style.transform = `translateX(-${over}px)`;
}

/* 歌词块宽度变了（播放键起落/窗口缩放）：不重播，直接对齐到该在的位置 */
function refitLyricLine(el) {
  if (!el) return;
  const inner = el.firstElementChild;
  if (!inner || !inner.classList.contains('ly-in')) return;
  const over = inner.offsetWidth - el.clientWidth;
  inner.style.transition = 'none';
  if (over <= 10) inner.style.transform = '';
  else inner.style.transform = el.dataset.roll === '1' ? `translateX(-${over}px)` : 'translateX(0px)';
}

/* 歌词块宽度会随播放键起落变化，宽度一变就重新量一次要不要滚 */
(function watchLyricWidth() {
  const box = $('#npLyric');
  if (!box || !window.ResizeObserver) return;
  let lastW = 0;
  new ResizeObserver(() => {
    const w = box.clientWidth;
    if (!w || Math.abs(w - lastW) < 2) return;
    lastW = w;
    ['#lyLine1', '#lyLine2'].forEach((sel) => {
      const el = $(sel);
      if (!el) return;
      refitLyricLine(el);
    });
  }).observe(box);
})();

/* 切歌瞬间就把上一首的两行歌词清掉，不让它跟着新歌继续显示 */
function resetNpLyric() {
  if (lyNpT) { clearTimeout(lyNpT); lyNpT = null; }
  const l1 = $('#lyLine1'), l2 = $('#lyLine2'), box = $('#npLyric');
  [l1, l2].forEach((el) => {
    if (!el) return;
    el.style.transition = 'none';
    setLyricText(el, '');
    el.style.transform = 'translateY(0)';
    el.style.opacity = '1';
    void el.offsetHeight;
    el.style.transition = '';
  });
  if (l2) l2.classList.add('dim');
  if (box) box.dataset.empty = 'true';
}

/* 歌名归一：去掉括号里的版本说明和后缀符号，只留主标题 */
function normSongName(s) {
  return String(s || '')
    .replace(/[（(【\[].*?[)）】\]]/g, '')
    .replace(/[^\w\u4e00-\u9fff]+/g, '')
    .toLowerCase();
}
/* 两个歌名是不是同一首：完全一致，或一方含另一方且长度接近（Live/伴奏之类的尾巴不影响） */
function sameSong(a, b) {
  const x = normSongName(a), y = normSongName(b);
  if (!x || !y) return true;          /* 缺信息就不拦，交给后面的兜底逻辑 */
  if (x === y) return true;
  if (x.indexOf(y) >= 0 || y.indexOf(x) >= 0) {
    return Math.min(x.length, y.length) >= Math.max(2, Math.floor(Math.max(x.length, y.length) * 0.75));
  }
  return false;
}

async function loadLyrics(token) {
  lyricToken = token;
  lyricLines = []; lyricActive = -1;
  resetNpLyric();
  const scroll = $('#lyricsScroll');
  scroll.innerHTML = '<div class="empty">加载歌词…</div>';
  let lyric = '';
  try {
    const res = await fetch(`/api/lyric/${token}`).then(r => r.json());
    lyric = (res && res.lyric) || '';
    /* 后端这条 token 对应的歌和界面上的歌不是同一首：歌词一律不要，宁可空着 */
    if (lyric && res && res.title && !sameSong(res.title, currentMeta.title)) lyric = '';
  } catch (e) {}
  if (lyricToken !== token) return;   /* 已经切到别的歌了，这次结果丢弃 */
  lyricLines = parseLRC(lyric);
  if (!lyricLines.length) {
    /* 音源没给歌词：按歌名 + 歌手自动去网上补一次 */
    scroll.innerHTML = '<div class="empty">正在搜索歌词…</div>';
    const found = await findLyricOnline(token, false);
    if (lyricToken !== token) return;
    if (!found) scroll.innerHTML = '<div class="empty">暂无歌词</div>';
    return;
  }
  paintLyricList();
}
/* 把当前 lyricLines 铺到播放栏歌词列表 + 沉浸层 */
function paintLyricList() {
  const scroll = $('#lyricsScroll');
  if (!scroll) return;
  if (!lyricLines.length) { scroll.innerHTML = '<div class="empty">暂无歌词</div>'; return; }
  scroll.innerHTML = '';
  lyricLines.forEach((l, i) => {
    const d = document.createElement('div');
    d.className = 'lr'; d.dataset.i = i; d.textContent = l.text;
    d.onclick = () => { if (audio.duration) audio.currentTime = l.t; };
    scroll.appendChild(d);
  });
  if (immOn) renderImm(lyricActive);
  /* 外文歌且「译」开着：进来就把译文补上，不用再点按钮 */
  autoTranslateIfNeeded();
}
/* 按「歌名 + 歌手」全网找歌词；manual=true 表示是「词」按钮手动又要了一遍 */
async function findLyricOnline(token, manual) {
  const btn = document.querySelector('#imTools [data-im="lyric"]');
  if (btn) btn.classList.add('busy');
  let ok = false;
  try {
    const res = await fetch('/api/find-lyric', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token, title: currentMeta.title, artist: currentMeta.artist })
    }).then(r => r.json());
    if (lyricToken !== token) return false;
    const lines = parseLRC((res && res.lyric) || '');
    if (lines.length) {
      lyricLines = lines; lyricActive = -1;
      paintLyricList();
      ok = true;
    }
  } catch (e) {}
  if (btn) btn.classList.remove('busy');
  if (manual) {
    if (ok) {
      immLyOn = true; applyImmCfg();
      toast('已按歌名 + 歌手匹配到歌词');
    } else {
      toast('没找到这首歌的歌词');
    }
  }
  return ok;
}
/* 「词」：没手动找过就去找一遍，找过了就退回音源原本的歌词 */
async function toggleLyricSearch() {
  if (!currentToken) { toast('还没有在播放的歌曲'); return; }
  if (immLyOn) {
    immLyOn = false; applyImmCfg();
    let lyric = '';
    try { lyric = ((await fetch(`/api/lyric/${currentToken}`).then(r => r.json())) || {}).lyric || ''; } catch (e) {}
    lyricLines = parseLRC(lyric); lyricActive = -1;
    paintLyricList();
    return;
  }
  await findLyricOnline(currentToken, true);
}
function parseLRC(text) {
  if (!text) return [];
  const out = [];
  for (const line of text.split('\n')) {
    const times = [...line.matchAll(/\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]/g)];
    const content = line.replace(/\[[^\]]*\]/g, '').trim();
    if (!content) continue;
    for (const m of times) {
      const t = (+m[1]) * 60 + (+m[2]) + (m[3] ? (+('0.' + m[3])) : 0);
      out.push({ t, text: content });
    }
  }
  return out.sort((a, b) => a.t - b.t);
}
function syncLyric(c) {
  if (!lyricLines.length) return;
  let idx = -1;
  for (let i = 0; i < lyricLines.length; i++) { if (lyricLines[i].t <= c + 0.2) idx = i; else break; }
  if (idx === lyricActive) return;
  lyricActive = idx;
  if (immOn) renderImm(idx);
  /* 播放栏右侧的两行歌词：整体由下往上滚 —— 下一句从下方升到当前句的位置，
     当前句继续上移淡出，滚完再把内容往下归位，视觉上连贯不跳 */
  const l1 = $('#lyLine1'), l2 = $('#lyLine2'), box = $('#npLyric');
  if (l1 && l2) {
    const cur = idx >= 0 ? lyricLines[idx].text : '';
    const nxt = lyricLines[idx + 1] ? lyricLines[idx + 1].text : '';
    if (box) box.dataset.empty = idx >= 0 ? 'false' : 'true';
    if (lyNpT) { clearTimeout(lyNpT); lyNpT = null; }
    const STEP = 22;   /* = 行高 20 + 间隙 2，两句之间的留白与原来一致 */
    l1.style.transform = `translateY(-${STEP}px)`; l1.style.opacity = '0';
    l2.classList.remove('dim');
    l2.style.transform = `translateY(-${STEP}px)`;
    lyNpT = setTimeout(() => {
      lyNpT = null;
      l1.style.transition = 'none'; l2.style.transition = 'none';
      setLyricText(l1, cur, true); setLyricText(l2, nxt, false);
      l1.style.transform = 'translateY(0)'; l1.style.opacity = '1';
      l2.style.transform = 'translateY(0)'; l2.classList.add('dim'); l2.style.opacity = '0';
      void l1.offsetHeight;
      l1.style.transition = ''; l2.style.transition = '';
      requestAnimationFrame(() => { l2.style.opacity = ''; });
    }, 340);
  }
  const scroll = $('#lyricsScroll');
  if (!scroll) return;
  scroll.querySelectorAll('.lr.active').forEach(e => e.classList.remove('active'));
  const el = scroll.querySelector(`.lr[data-i="${idx}"]`);
  if (el) {
    el.classList.add('active');
    const panel = $('#lyricsPanel');
    if (panel && panel.classList.contains('open')) {
      const top = el.offsetTop - scroll.clientHeight / 2 + el.clientHeight / 2;
      scroll.scrollTo({ top, behavior: 'smooth' });
    }
  }
}
const _lyBtn = $('#lyricsToggle');
if (_lyBtn) {
  _lyBtn.onclick = () => {
    const p = $('#lyricsPanel');
    p.classList.toggle('open');
    _lyBtn.classList.toggle('on', p.classList.contains('open'));
    if (p.classList.contains('open')) $('#dlDrawer').classList.remove('open');
  };
}
const _lyClose = $('#lyricsClose');
if (_lyClose) _lyClose.onclick = () => { $('#lyricsPanel').classList.remove('open'); const b = $('#lyricsToggle'); if (b) b.classList.remove('on'); };

/* 播放栏：添加到歌单 / 收藏 / 评论 */
const _dlBtn = $('#dlBtn');
if (_dlBtn) _dlBtn.onclick = () => {
  if (!currentToken) { toast('先播一首歌'); return; }
  const t = playlist.find(x => x.token === currentToken) || tracks.get(currentToken);
  if (!t) { toast('先播一首歌'); return; }
  addToPlaylist(t);
};
const _likeBtn = $('#likeBtn');
if (_likeBtn) _likeBtn.onclick = () => {
  _likeBtn.classList.toggle('on');
  toast(_likeBtn.classList.contains('on') ? '已收藏' : '已取消收藏');
};
const _cmtBtn = $('#cmtBtn');
if (_cmtBtn) _cmtBtn.onclick = () => toast('评论功能暂未接入');

/* ------------------------------------------------------------------ */
/* downloads                                                           */
/* ------------------------------------------------------------------ */
let dlCount = 0;
const fab = document.createElement('button');
fab.className = 'dl-fab'; fab.title = '下载列表';
fab.innerHTML = `${ICON_DL}<span class="badge">0</span>`;
fab.onclick = () => { $('#dlDrawer').classList.toggle('open'); $('#lyricsPanel').classList.remove('open'); };
fab.style.display = 'none';
document.body.appendChild(fab);
const settingsDl = $('#settingsDl');
if (settingsDl) settingsDl.onclick = () => {
  const s = $('#settings');
  if (s) s.hidden = true;
  fab.onclick();
};
$('#dlClose').onclick = () => $('#dlDrawer').classList.remove('open');

async function startDownload(token, btn, track) {
  const t = track || tracks.get(token);
  if (!t) return;
  if (btn) btn.classList.add('busy');
  try {
    const res = await fetch('/api/download', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token })
    }).then(r => r.json());
    if (res.error) { toast(res.error); if (btn) btn.classList.remove('busy'); return; }
    const item = addDlItem(t);
    trackDownload(res.download_id, item, btn, t);
  } catch {
    toast('下载启动失败'); if (btn) btn.classList.remove('busy');
  }
}

/* 歌单行里的下载键：stale 曲目先重新解析拿新 token 再下 */
async function downloadFromQueue(t, btn) {
  if (t.stale) {
    if (btn) btn.classList.add('busy');
    const ok = await refreshTrack(t);
    if (!ok) { if (btn) btn.classList.remove('busy'); return; }
    btn = document.querySelector(`.q-row[data-id="${t.id}"] .q-dl`) || btn;
  }
  await startDownload(t.token, btn, t);
}

/* 下载完成 → 给这首歌打上已下载标记，歌单行切到金色对勾态 */
function markDownloaded(t, path) {
  if (!t) return;
  t.file = path || '';
  const q = playlist.find(x => (x.id && t.id && x.id === t.id) || trackKey(x) === trackKey(t));
  if (q) { q.file = t.file; savePlaylist(); renderQueue(); }
}

function addDlItem(t) {
  const list = $('#dlList');
  const empty = list.querySelector('.dl-empty'); if (empty) empty.remove();
  const li = document.createElement('li');
  li.className = 'dl-item';
  li.innerHTML = `
    <div class="dl-name">${esc(t.song_name)} · ${esc(t.singers)}</div>
    <div class="dl-bar"><i></i></div>
    <div class="dl-stat"><span class="prog">准备中…</span><span class="s"></span></div>`;
  list.prepend(li);
  dlCount++; fab.classList.add('has'); fab.querySelector('.badge').textContent = dlCount;
  return li;
}

function trackDownload(id, item, btn, track) {
  const es = new EventSource(`/api/download/${id}/progress`);
  es.addEventListener('progress', (ev) => {
    const d = JSON.parse(ev.data);
    const bar = item.querySelector('.dl-bar i');
    const prog = item.querySelector('.prog');
    const s = item.querySelector('.s');
    if (d.status === 'error') {
      item.classList.add('error'); prog.textContent = '失败';
      s.textContent = (d.message || '').slice(0, 24);
      es.close(); if (btn) btn.classList.remove('busy'); return;
    }
    const total = d.total || 0, done = d.downloaded || 0;
    const pct = total ? Math.min(100, done / total * 100) : 0;
    bar.style.width = (total ? pct : 8) + '%';
    prog.textContent = mb(done) + (total ? ' / ' + mb(total) : '');
    if (d.status === 'downloading' && d.speed) s.textContent = mb(d.speed) + '/s';
    if (d.status === 'done') {
      item.classList.add('done');
      bar.style.width = '100%';
      prog.textContent = mb(d.total || done);
      s.textContent = '完成';
      const a = document.createElement('a');
      a.className = 'dl-save'; a.href = `/api/file/${id}`; a.textContent = '↓ 另存一份';
      a.setAttribute('download', '');
      item.appendChild(a);
      es.close(); if (btn) btn.classList.remove('busy');
      markDownloaded(track, d.path);
      toast('已保存到 ' + (d.dir || '音乐目录') + '：' + (d.name || ''));
    }
  });
  es.onerror = () => { es.close(); if (btn) btn.classList.remove('busy'); };
}
function mb(b) { return (b / 1048576).toFixed(1) + 'MB'; }

/* ------------------------------------------------------------------ */
/* 已下载文件：右键菜单（查看位置 / 删除）                             */
/* ------------------------------------------------------------------ */
let dlMenuTarget = null;
function openDlMenu(x, y, t) {
  const m = $('#dlMenu');
  dlMenuTarget = t;
  m.hidden = false;
  m.style.left = '0px'; m.style.top = '0px';
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(6, Math.min(x, innerWidth - w - 8)) + 'px';
  m.style.top = Math.max(6, Math.min(y, innerHeight - h - 8)) + 'px';
}
function closeDlMenu() { const m = $('#dlMenu'); if (m) m.hidden = true; dlMenuTarget = null; }
$('#dlMenu').addEventListener('click', async (e) => {
  const btn = e.target.closest('button'); if (!btn) return;
  const t = dlMenuTarget; const act = btn.dataset.act;
  closeDlMenu();
  if (!t || !t.file) return;
  if (act === 'reveal') {
    const r = await fetch('/api/reveal', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: t.file })
    }).then(r => r.json()).catch(() => null);
    if (!r || r.error) toast((r && r.error) || '文件不在了');
  } else if (act === 'delete') {
    const r = await fetch('/api/delete-download', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: t.file })
    }).then(r => r.json()).catch(() => null);
    if (!r || r.error) { toast((r && r.error) || '删除失败'); return; }
    t.file = '';
    const q = playlist.find(x => (x.id && t.id && x.id === t.id) || trackKey(x) === trackKey(t));
    if (q) { q.file = ''; savePlaylist(); renderQueue(); }
    toast('已删除下载文件');
  }
});
/* 抓 capture 阶段：行内的 stopPropagation 挡不住，点哪儿都关 */
document.addEventListener('pointerdown', (e) => {
  if (!e.target.closest || !e.target.closest('.dl-menu')) closeDlMenu();
}, true);
document.addEventListener('contextmenu', (e) => { if (!e.target.closest('.q-dl')) closeDlMenu(); }, true);
window.addEventListener('blur', closeDlMenu);

/* ------------------------------------------------------------------ */
/* misc                                                                */
/* ------------------------------------------------------------------ */
let toastTimer = null;
function toast(msg) {
  const el = $('#toast'); el.textContent = msg; el.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}
document.addEventListener('keydown', (e) => {
  if (e.target.tagName === 'INPUT') return;
  if (e.code === 'Space') { e.preventDefault(); $('#playBtn').click(); }
  if (e.code === 'ArrowRight' && e.altKey) step(1);
  if (e.code === 'ArrowLeft' && e.altKey) step(-1);
});

loadSources();

/* --------------------------------------------------------------------------
   沉浸模式：字号 / 字重 / 颜色 / 对齐 / 虚化 / 动态效果，全部记在本地
   -------------------------------------------------------------------------- */
const IMM_KEY = 'immCfg';
const IMM_DEFAULTS = { size: 1, weight: 700, color: 'white', align: 'center',
                       blur: 'normal', cover: 'on', effect: 'none', glow: 'off', translate: false };
let immCfg = Object.assign({}, IMM_DEFAULTS);
let immFs = false;
let immTrOn = false;            /* 是否正在显示译文 */
const immTr = {};               /* 原句 -> 译文（内存缓存） */
let immLyOn = false;            /* 「词」：当前用的是手动搜来的歌词 */
let immWeight = 700;            /* 歌词字重 300–900 */

const IMM_COLORS = [
  ['white', '白', '#ffffff'], ['red', '红', '#ff5757'], ['orange', '橙', '#ff9a3d'],
  ['yellow', '黄', '#ffd83d'], ['green', '绿', '#57e08a'], ['cyan', '青', '#3fe0e0'],
  ['blue', '蓝', '#66a9ff'], ['purple', '紫', '#b98cff'],
  ['rainbow', '渐变', 'linear-gradient(90deg,#ff6b6b,#ffd93d,#57e08a,#3fe0e0,#66a9ff,#b98cff)']
];
const IMM_ALIGN = [['left', '左对齐'], ['center', '居中'], ['right', '右对齐']];
const IMM_BLUR = [['strong', '增强'], ['normal', '标准'], ['reduce', '减弱'], ['off', '关闭']];
const IMM_COVER = [['on', '显示'], ['off', '隐藏']];
const IMM_EFFECT = [['none', '无'], ['neon', '霓虹'], ['aurora', '极光']];
const IMM_GLOW = [['off', '关'], ['on', '发光']];

function applyImmCfg() {
  const root = document.getElementById('immersive');
  if (!root) return;
  root.dataset.color = immCfg.color;
  root.dataset.align = immCfg.align;
  root.dataset.blur = immCfg.blur;
  root.dataset.cover = immCfg.cover;
  root.dataset.effect = immCfg.effect;
  root.dataset.glow = immCfg.glow === 'on' ? 'on' : 'off';
  applyGlowVars();
  root.style.setProperty('--im-size', String(immCfg.size));
  /* 字号变了，哪些句子会折行要重新预判 */
  const wTrack = document.querySelector('#imLyrics .im-track');
  if (wTrack) wTrack.dataset.wrapKey = '';
  immWeight = immWeightFromCfg();
  applyWeightVars();
  immTrOn = !!immCfg.translate;
  const trBtn = document.querySelector('#imTools [data-im="translate"]');
  if (trBtn) trBtn.classList.toggle('on', immTrOn);
  const lyBtn = document.querySelector('#imTools [data-im="lyric"]');
  if (lyBtn) lyBtn.classList.toggle('on', immLyOn);
  syncWeightUi();
  syncImChips();
}
function saveImmCfg() { try { localStorage.setItem(IMM_KEY, JSON.stringify(immCfg)); } catch (e) {} }
/* 旧版只存了 'bold'/'normal'，迁移成 300–900 的数值 */
function immWeightFromCfg() {
  const w = immCfg.weight;
  if (typeof w === 'number' && isFinite(w)) return Math.min(900, Math.max(300, w));
  if (w === 'bold') return 750;
  return 500;
}
function setImmWeight(v) {
  const step = Math.round(Math.min(900, Math.max(300, v)) / 10) * 10;
  if (step === immWeight) return;
  immWeight = step;
  immCfg.weight = step;
  saveImmCfg();
  applyWeightVars();
  syncWeightUi();
}
/* 粗细：中文字体只有 300 / 400 / 700 三个真字重，用 font-weight 调「粗细」会先不动、
   到 700 突然变粗，而且字重一变字宽也变、折行跟着跳。所以字重固定 400。
   加粗不用 -webkit-text-stroke：Chrome 对网页文字总是把描边画在填充上面
   （paint-order 对 HTML 文字无效），等于在字芯边缘盖一圈硬白边——
   关掉发光后看着就像「镶了框」。改成同色多层外扩：每层都是一份当前色的字形轮廓，
   只落在字外面、颜色就是这句歌词自己的颜色（彩色歌词也自动跟随），不覆盖字芯、不占布局 */
function applyWeightVars() {
  const root = document.getElementById('immersive');
  if (!root) return;
  const t = Math.min(1, Math.max(0, (immWeight - 300) / 600));   /* 300→0，900→1 */
  const rainbow = !!(immCfg && immCfg.color === 'rainbow');
  /* 粗度分两段接力，视觉厚度在接缝处连续：
     ① 主体是字体自身的轮廓膨胀（font-weight:700 → 浏览器合成加粗），它不改变字宽，
        所以加粗绝不会动断行和行距，边缘也是原生抗锯齿；
     ② 再用一根与文字同色的极细描边补足连续区间（描边同色，等于把笔画本身加厚，
        不会出现第二种颜色的「框」）。不再叠多层偏移——那会在边缘堆出毛刺。 */
  const bold = !rainbow && t >= 0.5;
  const seg = bold ? (t - 0.5) / 0.5 : t / 0.5;      /* 0 → 1 */
  const strokePx = rainbow ? 0 : seg * 0.7;          /* 0 → 0.7px（视觉外扩约 0.35px） */
  const ink = [];
  root.style.setProperty('--im-w', '400');
  root.style.setProperty('--im-w-on', bold ? '700' : '400');
  root.style.setProperty('--im-w-near', bold ? '700' : '400');
  root.style.setProperty('--im-ink', '0 0 0 currentColor');
  root.style.setProperty('--im-stroke', strokePx > 0.02 ? strokePx.toFixed(2) + 'px' : '0px');
  root.style.setProperty('--im-stroke-other', '0px');
}
function syncWeightUi() {
  const fill = document.getElementById('wFill');
  const pct = (immWeight - 300) / 600;          /* 0（细）→ 1（粗），扇形条里金色涨到哪儿就是多粗 */
  if (fill) fill.style.height = Math.round(pct * 100) + '%';
}
function loadImmCfg() {
  try {
    const raw = localStorage.getItem(IMM_KEY);
    if (raw) immCfg = Object.assign({}, IMM_DEFAULTS, JSON.parse(raw));
  } catch (e) {}
  applyImmCfg();
}

function buildImChip(wrapId, list, key, opt) {
  const wrap = document.getElementById(wrapId);
  if (!wrap) return;
  wrap.innerHTML = '';
  list.forEach(item => {
    const [val, label, sw] = item;
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip';
    b.dataset.val = val;
    b.innerHTML = (sw ? '<span class="dot" style="background:' + sw + '"></span>' : '') + label;
    if (val === 'aurora') { b.disabled = true; b.style.opacity = '.45'; b.style.cursor = 'default'; b.title = '暂未开放'; }
    b.onclick = () => {
      if (val === 'aurora') return;
      immCfg[key] = val;
      saveImmCfg(); applyImmCfg();
      if (immOn) renderImm(lyricActive);
    };
    wrap.appendChild(b);
  });
  syncImChips();
}
function syncImChips() {
  const mark = (wrapId, val) => {
    const wrap = document.getElementById(wrapId);
    if (!wrap) return;
    wrap.querySelectorAll('.chip').forEach(c => c.classList.toggle('on', c.dataset.val === val));
  };
  mark('immColors', immCfg.color);
  mark('immAlign', immCfg.align);
  mark('immBlur', immCfg.blur);
  mark('immCover', immCfg.cover);
  mark('immEffect', immCfg.effect);
  mark('immGlow', immCfg.glow);
}
/* 发光的颜色跟着歌词颜色走（渐变就用白光） */
function applyGlowVars() {
  const root = document.getElementById('immersive');
  if (!root) return;
  const hit = IMM_COLORS.find(c => c[0] === immCfg.color);
  const hex = hit && hit[2] && hit[2][0] === '#' ? hit[2] : '#ffffff';
  const rgb = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16));
  /* 比字色再亮一档，才看得出是往外发的光，而不是跟字色糊在一起 */
  const lite = rgb.map(v => Math.round(v + (255 - v) * 0.62));
  root.style.setProperty('--im-glow-1', 'rgba(' + lite.join(',') + ',.92)');
  root.style.setProperty('--im-glow-2', 'rgba(' + lite.join(',') + ',.5)');
}
buildImChip('immColors', IMM_COLORS, 'color');
buildImChip('immAlign', IMM_ALIGN, 'align');
buildImChip('immBlur', IMM_BLUR, 'blur');
buildImChip('immCover', IMM_COVER, 'cover');
buildImChip('immEffect', IMM_EFFECT, 'effect');
buildImChip('immGlow', IMM_GLOW, 'glow');
loadImmCfg();

function openImmSettings() {
  if (typeof window.openSettings === 'function') window.openSettings('immSectionTitle');
}

/* 右下角控件里的圆框/方框高度 = 左边 T、I 的实际字高，保证一排看起来一样高 */
function measureToolBox() {
  /* 量 T 的实心字高（不是行高），方框/圆框按这个高度做，才和左边的字母一样高 */
  let ink = 11.5;
  try {
    const ctx = document.createElement('canvas').getContext('2d');
    ctx.font = '20px Georgia,"Times New Roman","Songti SC",serif';
    const m = ctx.measureText('T');
    ink = (m.actualBoundingBoxAscent || 12.5) + (m.actualBoundingBoxDescent || 0);
  } catch (e) {}
  const box = Math.max(13, Math.round(ink) + 2);
  document.documentElement.style.setProperty('--im-box', box + 'px');
}
measureToolBox();
window.addEventListener('resize', measureToolBox);

/* ---------------- 右下角控件：字号 T±、字重 I、译、⋯ ---------------- */
const imToolsEl = document.getElementById('imTools');
const HAS_CJK = /[\u3400-\u9fff\uf900-\ufaff]/;

/* 把还没有中文的句子送去翻译（后端先 gtx 再 mymemory） */
async function ensureTranslations(onBatch) {
  const need = [];
  const near = lyricActive >= 0 ? lyricActive : 0;
  lyricLines.forEach((l, i) => {
    const t = String(l.text || '').trim();
    if (!t || HAS_CJK.test(t)) return;
    if (!(t in immTr) && need.indexOf(t) < 0) need.push({ t, d: Math.abs(i - near) });
  });
  if (!need.length) return true;
  /* 先翻眼前这一句附近的，远处慢慢补：用户不用等整首翻完才看到译文 */
  need.sort((a, b) => a.d - b.d);
  const list = need.map(x => x.t);
  let hitTotal = 0;
  for (let i = 0; i < list.length; i += 25) {
    const chunk = list.slice(i, i + 25);
    let hit = 0;
    try {
      const res = await fetch('/api/translate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ texts: chunk })
      });
      const data = await res.json();
      (data.texts || []).forEach((zh, k) => {
        const src = chunk[k];
        if (zh && src) { immTr[src] = zh; hit++; }
      });
    } catch (err) { /* 这一批失败就跳过去，别拖住整首 */ }
    hitTotal += hit;
    /* 翻完一批就先把它显示出来，不用等整首翻完 */
    if (hit && typeof onBatch === 'function') onBatch();
  }
  return hitTotal > 0;
}

/* 整首歌是不是中文：过半句子带中文就算中文歌，中文歌不翻译、也不显示译文 */
function lyricIsChinese() {
  const rows = (lyricLines || []).filter(l => String(l.text || '').trim());
  if (!rows.length) return true;
  let cjk = 0;
  rows.forEach(l => { if (HAS_CJK.test(l.text)) cjk++; });
  return cjk / rows.length >= 0.5;
}
function transWanted() { return immTrOn && !lyricIsChinese(); }

/* 「译」开着的时候，换到一首外文歌就自己翻，不用再点一次按钮 */
let autoTrToken = '';
async function autoTranslateIfNeeded() {
  if (!immCfg.translate || !currentToken) return;
  if (autoTrToken === currentToken) return;      /* 这首已经跑过 */
  if (lyricIsChinese()) return;
  const pending = (lyricLines || []).some(l => {
    const t = String(l.text || '').trim();
    return t && !HAS_CJK.test(t) && !(t in immTr);
  });
  if (!pending) return;
  const tok = currentToken;
  autoTrToken = tok;
  const btn = document.querySelector('#imTools [data-im="translate"]');
  if (btn) btn.classList.add('busy');
  const paint = () => {
    const trk = document.querySelector('#imLyrics .im-track');
    if (trk) trk.dataset.trsig = '';        /* 让它按新译文重建一次 */
    if (immOn) renderImm(lyricActive);
  };
  const ok = await ensureTranslations(paint);
  if (btn) btn.classList.remove('busy');
  if (lyricToken !== tok || !ok) return;
  paint();
}

let trBusy = false;
async function toggleTranslate() {
  if (trBusy) return;
  if (immCfg.translate) {                 /* 再点一下 = 关掉译文 */
    immCfg.translate = false;
    saveImmCfg(); applyImmCfg();
    if (immOn) renderImm(lyricActive);
    return;
  }
  /* 中文歌不需要译文：不点亮按钮，也不去打翻译接口 */
  if (lyricIsChinese()) {
    if (typeof toast === 'function') toast('这首是中文歌词，不用翻译');
    return;
  }
  trBusy = true;
  const trBtn = document.querySelector('#imTools [data-im="translate"]');
  if (trBtn) trBtn.classList.add('busy');
  immCfg.translate = true;
  saveImmCfg(); applyImmCfg();
  const ok = await ensureTranslations(() => {
    const trk = document.querySelector('#imLyrics .im-track');
    if (trk) trk.dataset.trsig = '';
    if (immOn) renderImm(lyricActive);
  });
  trBusy = false;
  if (trBtn) trBtn.classList.remove('busy');
  if (immOn) renderImm(lyricActive);
  if (!ok && !Object.keys(immTr).length) toast('翻译服务暂时不可用');
}

/* 控件平时藏着，鼠标在歌词附近晃才浮出来 */
let imToolsTimer = null;
function imToolsShow() {
  if (!imToolsEl) return;
  imToolsEl.classList.add('show');
  clearTimeout(imToolsTimer);
  imToolsTimer = setTimeout(() => {
    if (!immOn) return;
    imToolsEl.classList.remove('show');
  }, 2600);
}
function imToolsHide() {
  if (!imToolsEl) return;
  clearTimeout(imToolsTimer);
  imToolsEl.classList.remove('show');
}
function inRect(r, x, y, pad) {
  return !!r && x >= r.left - pad && x <= r.right + pad
              && y >= r.top - pad && y <= r.bottom + pad;
}
document.addEventListener('mousemove', (e) => {
  if (!immOn || !imToolsEl) return;
  const lyr = document.getElementById('imLyrics');
  const near = inRect(lyr && lyr.getBoundingClientRect(), e.clientX, e.clientY, 90)
            || inRect(imToolsEl.getBoundingClientRect(), e.clientX, e.clientY, 28);
  if (near) imToolsShow();
}, { passive: true });

if (imToolsEl) {
  imToolsEl.addEventListener('mouseenter', () => {
    clearTimeout(imToolsTimer); imToolsEl.classList.add('show');
  });
  imToolsEl.addEventListener('mouseleave', () => { if (immOn) imToolsShow(); });
  imToolsEl.addEventListener('click', (e) => {
    const b = e.target.closest('.im-tool');
    if (!b) return;
    e.stopPropagation();
    const k = b.dataset.im;
    if (k === 'plus' || k === 'minus') {
      const step = k === 'plus' ? 0.1 : -0.1;
      immCfg.size = Math.min(1.9, Math.max(0.75, Math.round((immCfg.size + step) * 100) / 100));
    } else if (k === 'weight') {
      return;                       /* 字重靠悬停出来的竖条拖，不做开关 */
    } else if (k === 'translate') {
      toggleTranslate(); return;
    } else if (k === 'lyric') {
      toggleLyricSearch(); return;
    } else if (k === 'more') {
      openImmSettings(); return;
    }
    saveImmCfg(); applyImmCfg();
    if (immOn) renderImm(lyricActive);
    imToolsShow();
  });
}

/* 「I」悬停出来的喇叭口扇形条：条本身下细上粗，金色涨到哪儿就是多粗 */
(function initWeightSlider() {
  const rail = document.getElementById('wRail');
  const panel = document.getElementById('wInner');
  const pop = document.getElementById('imWpop');
  if (!rail || !pop) return;
  let dragging = false;
  const apply = (y) => {
    const r = rail.getBoundingClientRect();
    const p = 1 - Math.min(1, Math.max(0, (y - r.top) / Math.max(1, r.height)));
    setImmWeight(300 + p * 600);
  };
  const start = (e) => {
    e.preventDefault(); e.stopPropagation();
    dragging = true; pop.classList.add('hold');
    try { rail.setPointerCapture(e.pointerId); } catch (err) {}
    apply(e.clientY);
  };
  rail.addEventListener('pointerdown', start);
  if (panel) panel.addEventListener('pointerdown', start);
  rail.addEventListener('pointermove', (e) => { if (dragging) apply(e.clientY); });
  window.addEventListener('pointerup', () => {
    if (!dragging) return;
    dragging = false; pop.classList.remove('hold');
  });
  /* 鼠标滚轮也能微调 */
  if (panel) panel.addEventListener('wheel', (e) => {
    e.preventDefault();
    setImmWeight(immWeight + (e.deltaY < 0 ? 50 : -50));
  }, { passive: false });
})();

/* ---------------- 全屏：全局可用 ---------------- */
let fsHideTimer = null;
let fsChromeTimer = null;
/* 全屏里右上角那排窗口键也是 3 秒后自己收，鼠标碰到屏幕上沿再出来 */
function fsChromeRestart() {
  clearTimeout(fsChromeTimer);
  if (!immFs) return;
  fsChromeTimer = setTimeout(() => {
    if (immFs) document.body.classList.add('fs-chrome-hide');
  }, 3000);
}
document.addEventListener('mousemove', (e) => {
  if (!immFs) return;
  if (!document.body.classList.contains('fs-chrome-hide')) { fsChromeRestart(); return; }
  if (e.clientY <= 84) {                       /* 顶上那条感应带 */
    document.body.classList.remove('fs-chrome-hide');
    fsChromeRestart();
  }
}, { passive: true });

/* 全屏 / 退出全屏：窗口尺寸是系统一下切过去的，封面和歌词用 FLIP 自己滑过去，看着才连贯 */
function captureImmLayout() {
  const root = document.getElementById('immersive');
  const out = [];
  if (!root) return out;
  ['.im-cover', '.im-lyrics'].forEach((sel) => {
    const el = root.querySelector(sel);
    if (!el) return;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return;
    out.push({ el, r: { left: r.left, top: r.top, width: r.width, height: r.height } });
  });
  return out;
}

function playImmFlip(snaps) {
  let moved = false;
  snaps.forEach(({ el, r }) => {
    const now = el.getBoundingClientRect();
    if (now.width < 2 || now.height < 2) return;
    const sx = r.width / now.width;
    const sy = r.height / now.height;
    const dx = r.left - now.left;
    const dy = r.top - now.top;
    /* 窗口挪个几像素不算数（进出全屏时高度是样式先变的），等真正换尺寸那一下再动 */
    if (Math.abs(dx) < 12 && Math.abs(sx - 1) < 0.04) return;
    moved = true;
    el.style.transition = 'none';
    el.style.transformOrigin = 'top left';
    el.style.transform = `translate(${dx}px,${dy}px) scale(${sx},${sy})`;
    requestAnimationFrame(() => {
      el.style.transition = 'transform .44s cubic-bezier(.22,.86,.24,1)';
      el.style.transform = '';
      setTimeout(() => {
        el.style.transition = '';
        el.style.transformOrigin = '';
        el.style.transform = '';
      }, 480);
    });
  });
  return moved;
}

/* 等窗口真的换了尺寸再补动画（系统的全屏是瞬间切过去的，得抓 resize 那一刻）。
   进出全屏系统会连发两次 resize，位置真的动了才算数，没动就继续等下一次 */
function armFsFlip() {
  const snaps = captureImmLayout();
  if (!snaps.length) return;
  let done = false;
  const stop = () => {
    done = true;
    window.removeEventListener('resize', onResize);
  };
  const onResize = () => {
    if (done) return;
    if (playImmFlip(snaps)) stop();
  };
  window.addEventListener('resize', onResize);
  setTimeout(() => { if (!done) stop(); }, 900);
}

async function setImmFullscreen(on) {
  const api = window.pywebview && window.pywebview.api;
  const root = document.getElementById('immersive');
  const stage = root && root.querySelector('.im-stage');
  const oldW = window.innerWidth, oldH = window.innerHeight;
  immFs = !!on;
  /* 窗口换尺寸那一帧 WebView2 会顿一下（实测 60~100ms），
     用一层极淡的遮罩把这一帧盖住，再让内容从「原来的大小」缩放长到满屏——
     缩放走 transform（合成器，不重排），所以是 60fps 的顺滑，不是逐个元素跳 */
  /* 切换瞬间主页照片墙会闪一下（它靠 100vh 定位，窗口一变大就露出来），先藏 0.8 秒 */
  document.body.classList.add('fs-nasa-off');
  clearTimeout(window.__nasaT);
  window.__nasaT = setTimeout(() => document.body.classList.remove('fs-nasa-off'), 800);
  const veil = document.getElementById('fsVeil');
  if (veil) {
    veil.classList.remove('out');
    veil.classList.add('on');
    clearTimeout(window.__veilT);
    window.__veilT = setTimeout(() => { veil.classList.remove('on'); }, 900);
  }
  document.body.classList.toggle('immersive-fs', immFs);
  document.body.classList.toggle('fs-mode', immFs);
  /* 全屏会放大歌词字号（--im-scale 1.45），折行行数随之变化 —— 立刻作废缓存并重算，
     不要等下一句歌词，否则这一句会先按老行数显示、再突然长高 */
  const wTrackNow = document.querySelector('#imLyrics .im-track');
  if (wTrackNow) { wTrackNow.dataset.wrapKey = ''; renderImm(lyricActive); }
  clearTimeout(fsHideTimer);
  clearTimeout(fsChromeTimer);
  if (!immFs) {
    document.body.classList.remove('fs-home-hide');
    document.body.classList.remove('fs-chrome-hide');
  }

  let scaled = false;
  const settle = () => {
    if (scaled) return;
    scaled = true;
    const sx = oldW / window.innerWidth;
    const sy = oldH / window.innerHeight;
    if (stage && Math.abs(sx - 1) > 0.03) {
      stage.style.transition = 'none';
      stage.style.transformOrigin = 'center center';
      stage.style.transform = `scale(${sx},${sy})`;
      requestAnimationFrame(() => {
        stage.style.transition = 'transform .46s cubic-bezier(.18,.82,.22,1)';
        stage.style.transform = '';
        setTimeout(() => {
          stage.style.transition = '';
          stage.style.transformOrigin = '';
          stage.style.transform = '';
        }, 520);
      });
    }
    /* 换完尺寸还会再顿一帧重排，遮罩等这一帧过去再淡掉 */
    if (veil) {
      clearTimeout(window.__veilT);
      setTimeout(() => {
        veil.classList.add('out');
        veil.classList.remove('on');
      }, 120);
      window.__veilT = setTimeout(() => { veil.classList.remove('out'); }, 800);
    }
  };
  const onR = () => {
    if (Math.abs(window.innerWidth - oldW) > 12 ||
        Math.abs(window.innerHeight - oldH) > 12) {
      window.removeEventListener('resize', onR);
      settle();
    }
  };
  window.addEventListener('resize', onR);
  setTimeout(() => { window.removeEventListener('resize', onR); settle(); }, 260);

  /* 不 await：等后端会把界面卡住 */
  if (api && api.set_fullscreen) {
    try { api.set_fullscreen(immFs).catch(() => {}); } catch (e) {}
  }
  if (immFs) {
    document.body.classList.remove('fs-home-hide');
    document.body.classList.remove('fs-chrome-hide');
    fsChromeRestart();
    /* 主页进全屏：搜索栏和左上角标志先留 3 秒，还在全屏就自动让位 */
    if (!immOn) {
      fsHideTimer = setTimeout(() => {
        if (immFs && !immOn) document.body.classList.add('fs-home-hide');
      }, 3000);
    }
  }
  setTimeout(() => { if (immOn) renderImm(lyricActive); }, 560);
}
const fsBtnEl = document.getElementById('fsBtn');
if (fsBtnEl) fsBtnEl.addEventListener('click', () => { setImmFullscreen(!immFs); });

/* ---------------- 窗口模式主页：3 秒不动，搜索栏上收、左上角左收 ---------------- */
(function () {
  let timer = null, last = 0;

  function blocked() {
    if (immFs || immOn) return true;                              /* 全屏/沉浸有自己那套 */
    if (document.body.classList.contains('lib-on')) return true;  /* 只管主页 */
    if (!currentToken || audio.paused) return true;               /* 没在放歌就不收 */
    const st = document.getElementById('settings');
    if (st && !st.hidden) return true;                            /* 设置开着不收 */
    const si = document.getElementById('searchInput');
    if (si && (si.value || '').trim()) return true;               /* 有没提交的词就留着 */
    if (dragEl) return true;
    return false;
  }

  function restart() {
    clearTimeout(timer);
    document.body.classList.remove('home-idle');
    timer = setTimeout(() => {
      if (!blocked()) document.body.classList.add('home-idle');
    }, 3000);
  }

  function wake() {
    const now = Date.now();
    if (now - last < 90) return;
    last = now;
    restart();
  }

  document.addEventListener('mousemove', () => {
    if (document.body.classList.contains('home-idle')) { last = Date.now(); restart(); return; }
    wake();
  }, { passive: true });
  ['pointerdown', 'wheel', 'keydown', 'focusin'].forEach((ev) => {
    document.addEventListener(ev, () => { last = Date.now(); restart(); }, { passive: true });
  });
  window.addEventListener('blur', () => {
    clearTimeout(timer);
    document.body.classList.remove('home-idle');
  });

  window.homeChrome = { restart: restart };
  restart();
})();
